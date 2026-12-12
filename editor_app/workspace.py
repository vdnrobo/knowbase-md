"""Local editor backend. Paths are project-relative; reads never change content.

Article dictionaries contain source (exact UTF-8 text), editable_source (stable
heading IDs), revision (SHA256 of on-disk bytes), metadata, title, url and headings.
Only explicit mutators write, using recoverable before-image transactions.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import PurePosixPath
import posixpath
import re
import uuid
from difflib import SequenceMatcher
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

from . import links
from .workspace_storage import Conflict, Storage, WorkspaceError, json_bytes, revision


def _now():
    return datetime.now(timezone.utc).isoformat()


def _slug(value):
    if not isinstance(value, str) or not re.fullmatch(r"[\w-]+", value):
        raise WorkspaceError("Slug must contain only letters, digits, underscores or hyphens")
    return value


def _decode(data):
    try:
        return data.decode("utf-8")
    except UnicodeError as error:
        raise WorkspaceError("Content is not UTF-8") from error


class Workspace:
    def __init__(self, root, *, site_origins=None):
        self._storage = Storage(root)
        self.root = self._storage.root
        self.recovered_transactions = []
        self.site_origins = site_origins
        self._document_cache = {}
        self._check_cache = None
        if self.safe_path("data/editor/transactions").exists():
            with self._storage.locked():
                self.recovered_transactions = self._storage.recover()

    def safe_path(self, path):
        """Guard a project-relative path, rejecting symlinks, junctions and traversal.

        The returned Path is checked at call time, not an open file capability.
        Use write_asset rather than writing through this helper for uploads.
        """
        return self._storage.path(path)

    @contextmanager
    def _edit(self):
        with self._storage.locked():
            self._storage.recover()
            yield

    def recover(self):
        with self._storage.locked():
            return self._storage.recover()

    def _article_path(self, path):
        target = self.safe_path(path)
        name = self._storage.relative(target)
        parts = PurePosixPath(name).parts
        if len(parts) != 3 or parts[0] != "articles" or not parts[2].endswith(".md"):
            raise WorkspaceError("Expected articles/<category>/<article>.md")
        return name

    def _require(self, path):
        data = self._storage.read(path)
        if data is None:
            raise WorkspaceError("File does not exist: " + str(path))
        return data

    def _text(self, path, default=""):
        data = self._storage.read(path)
        return default if data is None else _decode(data)

    @staticmethod
    def _url(path):
        parts = PurePosixPath(path).parts
        if len(parts) == 3 and parts[0] == "articles" and parts[-1].endswith(".md"):
            return "/" + quote(parts[1], safe="") + "/" + quote(PurePosixPath(parts[2]).stem, safe="")
        if parts[0] == "articles" and parts[-1] == "description.txt":
            return "/categories/" + quote(parts[1], safe="")
        if parts[0] == "authors":
            return "/authors/" + quote(parts[1], safe="")
        if parts[0] in ("learning-paths", "learningpaths"):
            return "/paths/" + quote(PurePosixPath(parts[-1]).stem, safe="")
        return "/"

    def _walk(self, directory):
        root = self.safe_path(directory)
        if not root.exists():
            return
        for child in sorted(root.iterdir(), key=lambda p: p.name.casefold()):
            name = self._storage.relative(child)
            self.safe_path(name)
            if child.is_dir():
                yield from self._walk(name)
            elif child.is_file():
                yield name

    def _article_names(self):
        return [name for name in self._walk("articles") if len(PurePosixPath(name).parts) == 3 and name.endswith(".md")]

    def _summary(self, path):
        import main
        data = self._require(path)
        source = _decode(data)
        metadata, body = main.parse_article_metadata(source)
        headings = links.heading_catalog(body)
        title = next((h["text"] for h in headings if h["level"] == 1), PurePosixPath(path).stem)
        return {"path": path, "title": title, "url": self._url(path), "protected": metadata["protected"], "revision": revision(data), "metadata": metadata}

    def _category(self, slug, articles=None):
        prefix = "articles/" + slug + "/"
        return {
            "slug": slug, "title": self._text(prefix + "category.txt", slug).strip(),
            "description": self._text(prefix + "description.txt"), "sections": self._text(prefix + "sections.txt"),
            "revisions": {name: revision(self._storage.read(prefix + name)) for name in ("category.txt", "description.txt", "sections.txt")},
            "articles": [a for a in (articles if articles is not None else self.catalog()["articles"]) if a["path"].startswith(prefix)],
        }

    def load_article(self, path):
        path = self._article_path(path)
        result = self._summary(path)
        source = _decode(self._require(path))
        result.update(source=source, editable_source=links.anchor_headings(source), headings=links.heading_catalog(source))
        return result

    def catalog(self):
        articles = [self._summary(path) for path in self._article_names()]
        categories = []
        directory = self.safe_path("articles")
        if directory.exists():
            for category in sorted(directory.iterdir(), key=lambda p: p.name.casefold()):
                self.safe_path(self._storage.relative(category))
                if category.is_dir():
                    categories.append(self._category(category.name, articles))
        authors = []
        for name in self._walk("authors"):
            parts = PurePosixPath(name).parts
            if len(parts) == 3 and parts[-1] == "profile.md":
                source = self._text(name)
                headings = links.heading_catalog(source)
                authors.append({"slug": parts[1], "title": next((h["text"] for h in headings if h["level"] == 1), parts[1]), "path": name, "url": self._url(name), "source": source})
        return {"categories": categories, "articles": articles, "authors": authors}

    @staticmethod
    def _key(path):
        return hashlib.sha256(path.encode("utf-8")).hexdigest()

    def _snapshots(self, kind, path):
        directory = f"data/editor/{kind}/{self._key(path)}"
        return sorted((p for p in self._walk(directory) if p.endswith(".json")), reverse=True)

    def _snapshot_changes(self, kind, path, source, base_revision=None):
        identifier = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f") + "-" + uuid.uuid4().hex
        snapshot = {"id": identifier, "path": path, "source": source, "revision": revision(source.encode("utf-8")), "base_revision": base_revision, "created_at": _now()}
        name = f"data/editor/{kind}/{self._key(path)}/{identifier}.json"
        changes = {name: json_bytes(snapshot)}
        for old in self._snapshots(kind, path)[19:]:
            changes[old] = None
        return changes, snapshot

    def _commit(self, changes, expected=None):
        # Snapshot every changed text source, not just the article initiating a move.
        changes = dict(changes)
        for path, data in list(changes.items()):
            if path.startswith("data/editor/") or PurePosixPath(path).suffix not in (".md", ".txt", ".json"):
                continue
            before = self._storage.read(path)
            if before is not None and before != data:
                history, _ = self._snapshot_changes("history", path, _decode(before))
                changes.update(history)
        return self._storage.commit(changes, expected=expected)

    @staticmethod
    def _expected(path, expected_revision):
        if not isinstance(expected_revision, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_revision):
            raise WorkspaceError("An explicit SHA256 expected_revision is required")
        return {path: expected_revision}

    def save_article(self, path, content, expected_revision):
        path = self._article_path(path)
        expected = self._expected(path, expected_revision)
        with self._edit():
            previous = _decode(self._require(path))
            if revision(previous.encode("utf-8")) != expected_revision:
                raise Conflict("Revision conflict", path=path, expected_revision=expected_revision, actual_revision=revision(previous.encode("utf-8")))
            source = links.anchor_headings(content, previous=previous)
            old_headings, new_headings = links.heading_catalog(previous), links.heading_catalog(source)
            mapping = {}
            matcher = SequenceMatcher(a=[(h["level"], h["text"]) for h in old_headings], b=[(h["level"], h["text"]) for h in new_headings], autojunk=False)
            for tag, i, end_i, j, end_j in matcher.get_opcodes():
                if tag == "equal" or tag == "replace" and end_i - i == end_j - j:
                    for old, new in zip(old_headings[i:end_i], new_headings[j:end_j]):
                        if old["id"] and new["id"] and old["id"] != new["id"]:
                            for alias in (unquote(self._url(path)), unquote(self._url(path)) + ".md", "/articles" + unquote(self._url(path)) + ".md"):
                                mapping[alias + "#" + old["id"]] = alias + "#" + new["id"]
            changes, reference_expected = self._reference_changes(mapping) if mapping else ({}, {})
            expected.update(reference_expected)
            base = self._url(path)
            source = links.rewrite_links(source, lambda value: self._rewrite_destination(value, base, base, mapping)) if mapping else source
            changes[path] = source.encode("utf-8")
            for draft in self._snapshots("drafts", path):
                changes[draft] = None
            self._commit(changes, expected)
            result = self.load_article(path)
            result.update(affected_paths=sorted(changes), changed_files=sorted(changes))
            return result

    def create_category(self, slug, title, description="", sections=""):
        slug = _slug(slug)
        prefix = "articles/" + slug
        with self._edit():
            if self.safe_path(prefix).exists():
                raise Conflict("Category already exists", path=prefix)
            changes = {prefix + "/category.txt": title.encode("utf-8"), prefix + "/description.txt": description.encode("utf-8"), prefix + "/sections.txt": sections.encode("utf-8")}
            self._commit(changes, {name: None for name in changes})
            return next(c for c in self.catalog()["categories"] if c["slug"] == slug)

    def save_category(self, slug, title, description="", sections="", expected=None):
        """Save category metadata. expected maps filenames to revisions (or None).

        Omitted expected snapshots revisions inside the lock for legacy callers;
        interactive clients should pass catalog()['categories'][i]['revisions'].
        """
        slug = _slug(slug)
        prefix = "articles/" + slug + "/"
        with self._edit():
            if not self.safe_path(prefix.rstrip("/")).is_dir():
                raise WorkspaceError("Category does not exist")
            values = {"category.txt": title, "description.txt": description, "sections.txt": sections}
            current = {name: revision(self._storage.read(prefix + name)) for name in values}
            if expected is not None and (not isinstance(expected, dict) or set(expected) != set(values)):
                raise WorkspaceError("Expected category revisions for category.txt, description.txt and sections.txt")
            wanted = current if expected is None else expected
            self._commit({prefix + name: value.encode("utf-8") for name, value in values.items()}, {prefix + name: wanted[name] for name in values})
            return self._category(slug)

    def _destination(self, category, slug):
        category, slug = _slug(category), _slug(slug)
        directory = "articles/" + category
        if not self.safe_path(directory).is_dir():
            raise WorkspaceError("Destination category does not exist")
        path = self._article_path(directory + "/" + slug + ".md")
        if self.safe_path(path).exists():
            raise Conflict("Destination already exists", path=path)
        return path

    def create_article(self, category, slug, content=""):
        with self._edit():
            path = self._destination(category, slug)
            source = links.anchor_headings(content, previous="")
            self._commit({path: source.encode("utf-8")}, {path: None})
            return self.load_article(path)

    def save_draft(self, path, content, base_revision=None):
        path = self._article_path(path)
        with self._edit():
            changes, snapshot = self._snapshot_changes("drafts", path, content, base_revision)
            self._storage.commit(changes)
            return snapshot

    def load_draft(self, path):
        names = self._snapshots("drafts", self._article_path(path))
        return json.loads(self._text(names[0])) if names else None

    def delete_draft(self, path):
        path = self._article_path(path)
        with self._edit():
            self._storage.commit({name: None for name in self._snapshots("drafts", path)})

    def history(self, path):
        path = self._article_path(path)
        return [json.loads(self._text(name)) for name in self._snapshots("history", path)]

    def load_history(self, path, history_id):
        for snapshot in self.history(path):
            if snapshot["id"] == history_id:
                return snapshot
        raise WorkspaceError("History entry not found")

    def restore_history(self, path, history_id, expected_revision):
        return self.save_article(path, self.load_history(path, history_id)["source"], expected_revision)

    def _reference_names(self):
        for directory in ("articles", "authors", "learning-paths", "learningpaths"):
            for name in self._walk(directory):
                parts = PurePosixPath(name).parts
                if ((directory == "articles" and len(parts) == 3 and (name.endswith(".md") or parts[-1] == "description.txt")) or
                        (directory == "authors" and len(parts) == 3 and parts[-1] == "profile.md") or
                        (directory in ("learning-paths", "learningpaths") and name.endswith(".md"))):
                    yield name
        if self.safe_path("announcement.md").exists():
            yield "announcement.md"

    def _is_local(self, parsed):
        if not parsed.scheme and not parsed.netloc:
            return True
        if parsed.scheme and parsed.scheme.lower() not in ("http", "https"):
            return False
        origins = self.site_origins
        if origins is None:
            settings = json.loads(self._text("data/editor/settings.json", "{}"))
            origins = (settings.get("public_url", "https://vdn.robo548.ru"),)
        return parsed.netloc.casefold() in {urlsplit(value).netloc.casefold() for value in origins}

    def _rewrite_destination(self, value, old_base, new_base, mapping):
        parsed = urlsplit(value)
        if not self._is_local(parsed):
            return value
        target = unquote(urlsplit(urljoin(old_base, value)).path)
        new_target, fragment = mapping.get(target, target), parsed.fragment
        fragment_key = target + "#" + unquote(fragment)
        if fragment and fragment_key in mapping:
            new_target, new_fragment = mapping[fragment_key].split("#", 1)
            fragment = quote(new_fragment, safe="")
        if new_target == target and fragment == parsed.fragment and (old_base == new_base or not parsed.path):
            return value
        if not parsed.path and new_target == unquote(urlsplit(new_base).path):
            path = ""
        elif parsed.path.startswith("/") or parsed.netloc:
            path = new_target
        else:
            path = posixpath.relpath(new_target, posixpath.dirname(unquote(new_base)))
        path = quote(path, safe="/:@!$&'()*+,;=-._~%")
        return urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, fragment))

    def _reference_changes(self, mapping, skip=()):
        changes, expected = {}, {}
        for reference in self._reference_names():
            if reference in skip:
                continue
            before = self._require(reference)
            base = self._url(reference)
            updated = links.rewrite_links(_decode(before), lambda value: self._rewrite_destination(value, base, base, mapping))
            if updated.encode("utf-8") != before:
                changes[reference] = updated.encode("utf-8")
                expected[reference] = revision(before)
        glossary = "articles/glossary.json"
        if self.safe_path(glossary).exists():
            before = self._require(glossary)
            entries = json.loads(_decode(before))
            changed = False
            if not isinstance(entries, dict):
                raise WorkspaceError("Glossary must be a JSON object")
            for entry in entries.values():
                if isinstance(entry, dict) and isinstance(entry.get("url"), str):
                    updated = self._rewrite_destination(entry["url"], "/", "/", mapping)
                    if updated != entry["url"]:
                        entry["url"] = updated
                        changed = True
            if changed:
                changes[glossary] = json_bytes(entries)
                expected[glossary] = revision(before)
        return changes, expected

    def _relocate_source(self, source, old_path, new_path, mapping, changes, expected):
        old_base, new_base = self._url(old_path), self._url(new_path)
        old_category = PurePosixPath(old_path).parts[1]
        new_category = PurePosixPath(new_path).parts[1]
        assets = {}

        def transform(value):
            parsed = urlsplit(value)
            if not parsed.scheme and not parsed.netloc and parsed.path and not parsed.path.startswith("/") and old_category != new_category:
                target = unquote(urlsplit(urljoin(old_base, value)).path)
                prefix = "/" + old_category + "/"
                if target.startswith(prefix):
                    suffix = target[len(prefix):]
                    source_asset = "articles/" + old_category + "/" + suffix
                    source_file = self.safe_path(source_asset)
                    # Never treat article links or category metadata as attachments.
                    if source_file.is_file() and (suffix.startswith("files/") or source_file.suffix.lower() in {".avif", ".gif", ".ico", ".jpeg", ".jpg", ".png", ".svg", ".webp", ".mp4", ".webm", ".pdf"}):
                        if target not in assets:
                            data = self._require(source_asset)
                            expected[source_asset] = revision(data)
                            destination = "articles/" + new_category + "/" + suffix
                            candidate, number = destination, 2
                            while self.safe_path(candidate).exists() or candidate in changes:
                                if self._storage.read(candidate) == data or changes.get(candidate) == data:
                                    break
                                base = PurePosixPath(destination)
                                candidate = str(base.with_name(f"{base.stem}-{number}{base.suffix}"))
                                number += 1
                            if not self.safe_path(candidate).exists():
                                changes[candidate] = data
                                expected[candidate] = None
                            else:
                                expected[candidate] = revision(data)
                            assets[target] = "/" + candidate[len("articles/"):]
                        return self._rewrite_destination(value, old_base, new_base, {**mapping, **assets})
            return self._rewrite_destination(value, old_base, new_base, mapping)

        return links.rewrite_links(source, transform)

    def _relocate(self, path, category, slug, expected_revision=None, *, duplicate=False):
        path = self._article_path(path)
        with self._edit():
            data = self._require(path)
            expected = {path: revision(data)} if duplicate else self._expected(path, expected_revision)
            if expected[path] != revision(data):
                raise Conflict("Revision conflict", path=path, expected_revision=expected[path], actual_revision=revision(data))
            target = self._destination(category, slug)
            old_url, new_url = unquote(self._url(path)), unquote(self._url(target))
            mapping = {old_url: new_url, old_url + ".md": new_url + ".md", "/articles" + old_url + ".md": "/articles" + new_url + ".md"}
            changes = {}
            source = links.anchor_headings(_decode(data))
            moved_source = self._relocate_source(source, path, target, mapping, changes, expected)
            changes[target] = moved_source.encode("utf-8")
            expected[target] = None
            if not duplicate:
                changes[path] = None
                references, reference_expected = self._reference_changes(mapping, skip=(path,))
                changes.update(references)
                expected.update(reference_expected)
                draft = self.load_draft(path)
                if draft:
                    draft_source = self._relocate_source(draft["source"], path, target, mapping, changes, expected)
                    draft_changes, _ = self._snapshot_changes("drafts", target, draft_source, revision(changes[target]))
                    changes.update(draft_changes)
                    changes.update({name: None for name in self._snapshots("drafts", path)})
            self._commit(changes, expected)
            result = self.load_article(target)
            result["affected_paths"] = sorted(changes)
            result["changed_files"] = sorted(changes)
            return result

    def move_article(self, path, category, slug, expected_revision):
        return self._relocate(path, category, slug, expected_revision)

    def rename_article(self, path, slug, expected_revision):
        path = self._article_path(path)
        return self.move_article(path, PurePosixPath(path).parts[1], slug, expected_revision)

    def duplicate_article(self, path, category, slug):
        return self._relocate(path, category, slug, duplicate=True)

    def trash_article(self, path, expected_revision):
        path = self._article_path(path)
        with self._edit():
            data = self._require(path)
            snapshot = {"id": uuid.uuid4().hex, "path": path, "source": _decode(data), "revision": revision(data), "created_at": _now()}
            self._commit({path: None, "data/editor/trash/" + snapshot["id"] + ".json": json_bytes(snapshot)}, self._expected(path, expected_revision))
            return snapshot

    def list_trash(self):
        return [json.loads(self._text(name)) for name in self._walk("data/editor/trash") if name.endswith(".json")]

    def restore_article(self, trash_id):
        if not re.fullmatch(r"[a-f0-9]{32}", trash_id):
            raise WorkspaceError("Invalid trash ID")
        with self._edit():
            name = "data/editor/trash/" + trash_id + ".json"
            snapshot = json.loads(_decode(self._require(name)))
            path = self._article_path(snapshot["path"])
            self._commit({path: snapshot["source"].encode("utf-8"), name: None}, {path: None})
            return self.load_article(path)

    def write_asset(self, path, data):
        target = self.safe_path(path)
        path = self._storage.relative(target)
        parts = PurePosixPath(path).parts
        allowed = (len(parts) >= 4 and parts[0] == "articles" and parts[2] in ("files", "media", "images")) or (len(parts) >= 2 and parts[0] == "static" and target.suffix.lower() not in (".js", ".html", ".css", ".py"))
        if not allowed or not isinstance(data, bytes):
            raise WorkspaceError("Assets must be bytes in articles/<category>/{files,media,images}/ or static/")
        if parts[0] == "articles" and not self.safe_path("/".join(parts[:2])).is_dir():
            raise WorkspaceError("Asset category does not exist")
        with self._edit():
            self._storage.commit({path: data}, expected={path: None})
        return {"path": path, "url": "/" + quote(path[len("articles/"):] if parts[0] == "articles" else path, safe="/"), "revision": revision(data)}

    def headings(self, path, content=None):
        path = self._article_path(path)
        return links.heading_catalog(self._text(path) if content is None else content)

    @staticmethod
    def insert_link(label, destination, image=False):
        return links.insert_link(label, destination, image=image)

    def _route_files(self):
        result = {unquote(self._url(name)): name for name in self._article_names()}
        for name in self._reference_names():
            if not name.startswith("articles/") or name.endswith("/description.txt"):
                result[unquote(self._url(name))] = name
        return result

    def check_links(self, path, content=None):
        path = self._article_path(path)
        source = _decode(self._require(path)) if content is None else content
        from .workspace_checks import check_source
        return check_source(self, path, source)

    def check_all(self):
        """Read-only global diagnostics, cached by content hashes and asset state."""
        from .workspace_checks import check_all
        return check_all(self)
