"""Cached, read-only diagnostics without changing the public server's globals."""

from collections import Counter
import copy
import json
from pathlib import PurePosixPath
import re
from urllib.parse import unquote, urljoin, urlsplit

import knowledge
import main
import motor_research

from . import links
from .workspace_storage import revision, WorkspaceError


def _glossary(workspace):
    data = workspace._text("articles/glossary.json", "{}")
    try:
        raw = json.loads(data)
    except ValueError:
        return {}, [{"path": "articles/glossary.json", "url": "", "level": "error", "message": "Invalid glossary JSON"}]
    issues, glossary = [], {}
    if not isinstance(raw, dict):
        return {}, [{"path": "articles/glossary.json", "url": "", "level": "error", "message": "Glossary must be an object"}]
    for key, entry in raw.items():
        if not isinstance(entry, dict) or not all(isinstance(entry.get(field), str) and entry[field].strip() for field in ("title", "definition")):
            issues.append({"path": "articles/glossary.json", "url": "", "level": "error", "message": "Invalid glossary entry: " + key})
        else:
            value = entry.get("url", "")
            if not isinstance(value, str) or value and not knowledge.safe_link(value):
                issues.append({"path": "articles/glossary.json", "url": str(value), "level": "error", "message": "Unsafe glossary URL: " + key})
                value = ""
            glossary[key] = {"title": entry["title"], "definition": entry["definition"], "url": value}
    return glossary, issues


def _document(workspace, source, glossary):
    key = (revision(source.encode("utf-8")), revision(json.dumps(glossary, sort_keys=True).encode("utf-8")))
    if key not in workspace._document_cache:
        workspace._document_cache[key] = links.render_document(source, glossary)
        if len(workspace._document_cache) > 1024:
            oldest = next(iter(workspace._document_cache))
            del workspace._document_cache[oldest]
    return workspace._document_cache[key]


def _index(workspace):
    glossary, issues = _glossary(workspace)
    routes = workspace._route_files()
    documents = {name: _document(workspace, workspace._text(name), glossary) for name in set(routes.values())}
    known = {"/", "/authors", "/bookmarks", "/updates", "/paths", motor_research.ROUTE}
    directory = workspace.safe_path("articles")
    if directory.exists():
        for child in directory.iterdir():
            workspace.safe_path(workspace._storage.relative(child))
            if child.is_dir():
                known.add("/categories/" + child.name)
    # Main creates placeholder profiles for contributors without a profile file.
    for name in workspace._article_names():
        metadata, _ = main.parse_article_metadata(workspace._text(name))
        for slug in metadata["author_slugs"] + metadata["editor_slugs"]:
            known.add("/authors/" + slug)
    return {"glossary": glossary, "issues": issues, "routes": routes, "documents": documents, "known": known}


def _validate(workspace, path, value, image, index, current):
    parsed = urlsplit(value)
    if any(ord(c) < 32 for c in value) or "\\" in value:
        return "Unsafe link destination"
    if not workspace._is_local(parsed):
        if parsed.scheme.lower() not in ("http", "https", "mailto", "tel") and not (image and parsed.scheme.lower() == "data") and not parsed.netloc:
            return "Unsafe link scheme"
        return None
    target = urlsplit(urljoin(workspace._url(path), value))
    target_path = unquote(target.path)
    target_source = index["routes"].get(target_path)
    if target_source and not image:
        document = current if target_source == path else index["documents"][target_source]
        if target.fragment and unquote(target.fragment) not in document.ids:
            return "Unknown heading"
        return None
    if target_path in index["known"] and not image:
        return None
    name = target_path.lstrip("/")
    if not target_path.startswith(("/static/", "/authors/")):
        name = "articles/" + name
    if not workspace.safe_path(name).is_file():
        return "Missing image" if image else "Missing link or attachment"
    return None


def check_source(workspace, path, source, index=None):
    index = index or _index(workspace)
    document = _document(workspace, source, index["glossary"])
    issues, seen = [], set()

    def report(message, url="", level="error"):
        issues.append({"path": path, "url": url, "level": level, "message": message})

    values = list(document.links)
    values.extend({"url": item["url"], "image": False} for item in links.destinations(source) if item["kind"] == "metadata")
    for item in values:
        value = item["url"]
        if (value, item["image"]) in seen:
            continue
        seen.add((value, item["image"]))
        try:
            message = _validate(workspace, path, value, item["image"], index, document)
        except (ValueError, OSError) as error:
            message = "Unsafe or invalid link: " + str(error)
        if message:
            report(message, value)
    for term in sorted(document.unknown_terms):
        report("Unknown glossary term: " + term)
    visible = links._mask_code(source)
    definitions = Counter(re.findall(r"(?m)^ {0,3}\[\^([^\]\n]+)\]:", visible))
    references = set(re.findall(r"(?<!\\)\[\^([^\]\n]+)\](?!:)", visible))
    for key in sorted(references - set(definitions)):
        report("Unknown footnote: " + key)
    for key, count in definitions.items():
        if count > 1:
            report("Duplicate footnote: " + key)
    metadata, body = main.parse_article_metadata(source)
    if metadata.get("updated") and not knowledge.valid_date(metadata["updated"]):
        report("Invalid updated date (expected YYYY-MM-DD)")
    if metadata.get("update_note") and not metadata.get("updated"):
        report("Update note has no updated date", level="warning")
    for slug in metadata["author_slugs"] + metadata["editor_slugs"]:
        try:
            present = workspace.safe_path("authors/" + slug + "/profile.md").is_file()
        except WorkspaceError:
            present = False
        if not present:
            report("Unknown contributor: " + slug, level="warning")
    duplicates = Counter(heading["text"] for heading in document.headings)
    for text, count in duplicates.items():
        if count > 1:
            report("Duplicate heading: " + text, level="warning")
    checklist_ids = set()
    lines = body.splitlines()
    for start, end, payload in knowledge.quiz_fences(lines):
        try:
            if end >= len(lines):
                raise ValueError("Unclosed quiz fence")
            config = knowledge.validate_quiz(json.loads(payload))
            if config["type"] == "checklist":
                if config["id"] in checklist_ids:
                    raise ValueError("Duplicate checklist ID")
                checklist_ids.add(config["id"])
        except (ValueError, TypeError, RecursionError) as error:
            report(f"Invalid quiz near line {start + 1}: {error}")
    return issues


def check_all(workspace):
    fingerprint = []
    names = set(workspace._reference_names()) | {"articles/glossary.json", "data/editor/settings.json"}
    for name in sorted(names):
        fingerprint.append((name, revision(workspace._storage.read(name))))
    # Asset presence and category names affect diagnostics, including external changes.
    for directory in ("articles", "authors", "static", "learning-paths", "learningpaths"):
        root = workspace.safe_path(directory)
        if root.exists():
            for child in root.iterdir():
                workspace.safe_path(workspace._storage.relative(child))
                if child.is_dir():
                    fingerprint.append((workspace._storage.relative(child), "directory"))
        for name in workspace._walk(directory):
            if name not in names:
                info = workspace.safe_path(name).stat()
                fingerprint.append((name, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    fingerprint = tuple(fingerprint)
    if workspace._check_cache and workspace._check_cache[0] == fingerprint:
        return copy.deepcopy(workspace._check_cache[1])
    index = _index(workspace)
    issues = list(index["issues"])
    for name in sorted(workspace._reference_names()):
        issues.extend(check_source(workspace, name, workspace._text(name), index))
    for key, entry in index["glossary"].items():
        if entry["url"]:
            try:
                message = _validate(workspace, "articles/glossary.json", entry["url"], False, index, _document(workspace, "", index["glossary"]))
            except (ValueError, OSError) as error:
                message = str(error)
            if message:
                issues.append({"path": "articles/glossary.json", "url": entry["url"], "level": "error", "message": message + ": " + key})
    workspace._check_cache = (fingerprint, issues)
    return copy.deepcopy(issues)
