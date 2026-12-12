"""BOOBA STEP update service. No server/UI imports and no writes to sources.

Public integration contract (all returned values are JSON serializable):
    BoobaManager(root, workspace=None)
    bootstrap() -> {schema, revision, parts: [...]}
    config(sources=None) -> {sources: [{path, group, recursive}]}
    scan(source=None) -> {revision, rows: [...], warnings: [...]}
    source_bytes(source) -> bytes
    cache_preview(source, preview, *, orientation=None, dimensions, meshes,
                  expected_sha256=None) -> dict
    apply(selected, *, expected_revision=None) -> dict

Register folders or individual STEP files with config(sources=[...]). scan's
optional source must be registered or inside a registered folder. Select rows
by their scan id, with preview_key and optional title/filename/group/version/
date/orientation edits; confirm=True is required for absent versions and changed
bytes at the same version. Versions may never decrease. Dates are ISO dates,
defaulting to the source's local mtime date. Orientation is XYZ Euler radians.
cache_preview accepts PNG bytes or a data URL, dimensions={width,height,x,y,z},
and meshes=<positive count>, as returned by renderStepPreview. Cache keys include
model bytes, orientation, and RENDERER_VERSION. Model geometry is never AI-made.
Pass the scanned/downloaded expected_sha256 when caching to reject sources that
changed while the browser was importing/rendering them. Scan preview_key and
preview_cached describe the default [0,0,0] orientation.

The parent's Workspace is supported through its guarded Storage interface.
Alternatively a workspace implements commit_files({relative_posix_path: bytes},
*, message), atomically or raising without writes. Otherwise local commits use
an exclusive lock, atomic per-file replacements, rollback, and a transaction
journal with before-images under data/editor/booba-history. A prepared journal
left by process termination requires operator recovery before further commits.
publish_plan lists public changed files only, never local config/history. The
parent owns authentication, its update record, and deployment.
"""

from __future__ import annotations

import base64
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from datetime import date, datetime, timezone
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import struct
import tempfile
from urllib.parse import quote, unquote
import uuid
import zipfile
import zlib


RENDERER_VERSION = "booba-occt-four-view-v1"
ARTICLE = "articles/02-BOOBA/00-links.md"
BASE = "articles/02-BOOBA"
REGISTRY = "data/editor/booba-registry.json"
CONFIG = "data/editor/booba-config.json"
GROUPS = ("modified", "original")
ARCHIVES = {"modified": "booba-548-modified-parts.zip", "original": "booba-original-parts.zip"}
SEMVER = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)\Z")
SUFFIX = re.compile(r"_(\d+\.\d+\.\d+)\Z")
LINK = re.compile(r"\]\(([^)]+)\)")
SAFE_FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.(?:stp|step)\Z", re.I)


def _json(value):
    return (json.dumps(value, ensure_ascii=True, indent=2, sort_keys=True) + "\n").encode()


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _version(value):
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not SEMVER.fullmatch(value):
        raise ValueError("Version must be x.y.z or null")
    return tuple(map(int, value.split(".")))


def split_version(stem):
    """Only _x.y.z is a version; original _1/_2 variants remain identity."""
    match = SUFFIX.search(stem)
    return (stem[:match.start()], match[1]) if match else (stem, None)


def _identity(value):
    return re.sub(r"[\s_-]+", "-", value.strip()).casefold()


def _safe(value):
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", value).strip("-.") or "part"


def _pose(value):
    values = [0, 0, 0] if value is None else value
    if (not isinstance(values, (list, tuple)) or len(values) != 3
            or any(isinstance(v, bool) or not isinstance(v, (int, float))
                   or not math.isfinite(v) for v in values)):
        raise ValueError("Orientation must be three finite XYZ radians")
    return [float(v) + 0.0 for v in values]


def preview_key(model_hash, orientation=None):
    return _hash(_json([model_hash, _pose(orientation), RENDERER_VERSION]))


def _png(data):
    """Validate PNG integrity and nonblank pixels in every rendered quadrant."""
    if not isinstance(data, bytes) or not 64 <= len(data) <= 8 * 1024 * 1024:
        raise ValueError("Preview must be a nonempty PNG (maximum 8 MiB)")
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("Preview must be PNG")
    offset, compressed, header, ended = 8, bytearray(), None, False
    while offset + 12 <= len(data):
        size = struct.unpack_from(">I", data, offset)[0]
        kind = data[offset + 4:offset + 8]
        chunk = data[offset + 8:offset + 8 + size]
        end = offset + size + 12
        if end > len(data) or zlib.crc32(kind + chunk) != struct.unpack_from(">I", data, end - 4)[0]:
            raise ValueError("Corrupt PNG")
        if header is None and kind != b"IHDR":
            raise ValueError("PNG header required")
        if kind == b"IHDR":
            if header is not None or size != 13:
                raise ValueError("Invalid PNG header")
            header = struct.unpack(">IIBBBBB", chunk)
        elif kind == b"IDAT":
            compressed.extend(chunk)
        elif kind == b"IEND":
            ended = size == 0 and end == len(data)
            break
        offset = end
    if not ended or header not in ((1024, 768, 8, 2, 0, 0, 0), (1024, 768, 8, 6, 0, 0, 0)):
        raise ValueError("Preview must be a noninterlaced 1024x768 RGB/RGBA PNG")
    channels = 3 if header[3] == 2 else 4
    stride = 1024 * channels
    decoder = zlib.decompressobj()
    expected = (stride + 1) * 768
    try:
        raw = decoder.decompress(bytes(compressed), expected + 1)
    except zlib.error as exc:
        raise ValueError("Corrupt PNG compression") from exc
    if len(raw) != expected or not decoder.eof or decoder.unused_data:
        raise ValueError("Invalid PNG pixels")
    previous = bytearray(stride)
    # Count visible dark pixels in each view's inner region, excluding labels.
    visible = [0, 0, 0, 0]
    background = [0, 0, 0, 0]
    for y in range(768):
        filter_type = raw[y * (stride + 1)]
        row = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        if filter_type > 4:
            raise ValueError("Invalid PNG filter")
        for i in range(stride) if filter_type else ():
            left = row[i - channels] if i >= channels else 0
            up = previous[i]
            corner = previous[i - channels] if i >= channels else 0
            if filter_type == 1:
                row[i] = (row[i] + left) & 255
            elif filter_type == 2:
                row[i] = (row[i] + up) & 255
            elif filter_type == 3:
                row[i] = (row[i] + (left + up) // 2) & 255
            elif filter_type == 4:
                p = left + up - corner
                distances = [abs(p - left), abs(p - up), abs(p - corner)]
                row[i] = (row[i] + (left, up, corner)[distances.index(min(distances))]) & 255
        if 70 < y % 384 < 350:
            for x in range(60, 965, 4):
                if 60 < x % 512 < 452:
                    i = x * channels
                    if max(row[i:i + 3]) < 220 and (channels == 3 or row[i + 3] > 128):
                        visible[(y // 384) * 2 + x // 512] += 1
                    elif min(row[i:i + 3]) > 230:
                        background[(y // 384) * 2 + x // 512] += 1
        previous = row
    if min(visible) < 16 or min(background) < 16:
        raise ValueError("Each of the four preview views must contain visible geometry")


class BoobaManager:
    def __init__(self, root, workspace=None):
        self.root = Path(root).resolve()
        self.workspace = workspace
        self._storage = getattr(workspace, "_storage", None)
        if self._storage is not None and self._storage.root.resolve() != self.root:
            raise ValueError("Workspace root does not match BOOBA root")

    def _path(self, relative):
        if self._storage is not None:
            return self._storage.path(relative)
        path = (self.root / relative).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError("Managed path escapes workspace")
        return path

    def _load(self, relative, default=None):
        path = self._path(relative)
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else deepcopy(default)

    @contextmanager
    def _lock(self):
        with self._storage.locked() if self._storage is not None else nullcontext():
            if self._storage is not None:
                self._storage.recover()
            directory = self._path("data/editor")
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / "booba.lock"
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError as exc:
                raise ValueError("BOOBA is busy; inspect a stale lock before removing it") from exc
            try:
                os.close(fd)
                yield
            finally:
                path.unlink()

    def _replace(self, relative, data):
        path = self._path(relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".booba-")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, path)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)

    def _commit(self, files, message, expected=None):
        for journal in self._path("data/editor/booba-history").glob("*/transaction.json"):
            if json.loads(journal.read_text())["state"] == "prepared":
                raise ValueError("An interrupted BOOBA transaction needs recovery: " + str(journal))
        files = {p: b for p, b in files.items()
                 if not self._path(p).exists() or self._path(p).read_bytes() != b}
        transaction = uuid.uuid4().hex
        history = f"data/editor/booba-history/{transaction}"
        before = {p: self._path(p).read_bytes() if self._path(p).exists() else None for p in files}
        for p, digest in (expected or {}).items():
            actual = _hash(self._path(p).read_bytes()) if self._path(p).exists() else None
            if actual != digest:
                raise ValueError("Workspace file changed during apply: " + p)
        journal = {"id": transaction, "message": message, "state": "prepared",
                   "created_at": datetime.now(timezone.utc).isoformat(),
                   "files": {p: {"before": _hash(b) if b is not None else None,
                                  "after": _hash(files[p])} for p, b in before.items()}}
        for p, data in before.items():
            if data is not None:
                self._replace(f"{history}/before/{p}", data)
        self._replace(f"{history}/transaction.json", _json(journal))
        try:
            if self._storage is not None:
                self._storage.commit(files, expected={p: _hash(b) if b is not None else None for p, b in before.items()})
            elif self.workspace is not None:
                self.workspace.commit_files(files, message=message)
            else:
                for p, data in files.items():
                    self._replace(p, data)
        except Exception:
            if self.workspace is None:
                for p, data in before.items():
                    if data is None:
                        self._path(p).unlink(missing_ok=True)
                    else:
                        self._replace(p, data)
            journal["state"] = "rolled_back"
            self._replace(f"{history}/transaction.json", _json(journal))
            raise
        journal["state"] = "committed"
        self._replace(f"{history}/transaction.json", _json(journal))
        return transaction, sorted(files)

    def config(self, sources=None):
        """Read config, or replace registered read-only sources (not their files)."""
        if sources is None:
            return self._load(CONFIG, {"sources": []})
        registered = []
        for item in sources:
            path = Path(item["path"]).expanduser().resolve()
            group = item.get("group", "modified")
            if group not in GROUPS or not path.exists():
                raise ValueError("Source must exist and have a valid group")
            if not path.is_dir() and path.suffix.lower() not in (".stp", ".step"):
                raise ValueError("Individual sources must be STEP files")
            for managed in (self._path(BASE), self._path("data/editor")):
                if path.is_relative_to(managed) or managed.is_relative_to(path):
                    raise ValueError("Read-only sources must not overlap managed output directories")
            entry = {"path": str(path), "group": group, "recursive": bool(item.get("recursive", False))}
            if any(e["path"] == entry["path"] for e in registered):
                raise ValueError("Duplicate source registration")
            registered.append(entry)
        with self._lock():
            self._replace(CONFIG, _json({"sources": registered}))
        return {"sources": registered}

    def bootstrap(self):
        """Seed identities/hashes from the two existing STEP download tables once."""
        registry = self._load(REGISTRY)
        if registry is not None:
            return registry
        with self._lock():
            registry = self._load(REGISTRY)
            if registry is not None:
                return registry
            article = self._path(ARTICLE).read_text(encoding="utf-8")
            parts, table = [], []
            tables = []
            for line in article.splitlines() + [""]:
                if line.startswith("|"):
                    table.append(line)
                elif table:
                    if any(re.search(r"\]\(files/[^)]+\.(?:stp|step)\)", row, re.I) for row in table):
                        tables.append(table)
                    table = []
            if len(tables) != 2:
                raise ValueError("Expected exactly two BOOBA STEP tables")
            for group, lines in zip(GROUPS, tables):
                for line in lines[2:]:
                    cells = [c.strip() for c in line.strip("|").split("|")]
                    links = [unquote(m) for m in LINK.findall(line)]
                    downloads = [p for p in links if p.startswith("files/") and Path(p).suffix.lower() in (".stp", ".step")]
                    if len(downloads) != 1:
                        raise ValueError("Each BOOBA row must have one STEP download")
                    model = downloads[0]
                    stem, version = split_version(Path(model).stem)
                    _version(version)
                    part_id = _identity(stem)
                    if any(p["id"] == part_id for p in parts):
                        raise ValueError("Duplicate BOOBA identity: " + part_id)
                    images = [p for p in links if p.startswith("media/")]
                    if len(images) != 1:
                        raise ValueError("Each BOOBA row must have one preview")
                    aliases = [stem, cells[0]]
                    if part_id == "wheel":
                        aliases.append("wheel unpolygonized")
                    if part_id == "vertical-mg996r-holder":
                        # The original, different MG996 mount is deliberately NOT an alias.
                        aliases.append("vertical MG996R holder")
                    mdate = re.search(r"\((\d{2}\.\d{2}\.\d{4})\)", line)
                    path = self._path(f"{BASE}/{model}")
                    parts.append({"id": part_id, "title": cells[0], "group": group,
                                  "version": version, "date": datetime.strptime(mdate[1], "%d.%m.%Y").date().isoformat() if mdate else datetime.fromtimestamp(path.stat().st_mtime).date().isoformat(),
                                  "filename": Path(model).name, "model": model,
                                  "preview": images[0], "sha256": _hash(path.read_bytes()),
                                  "aliases": sorted(set(aliases)), "orientation": [0.0, 0.0, 0.0]})
            registry = {"schema": 1, "revision": 1, "parts": parts}
            self._replace(REGISTRY, _json(registry))
            return registry

    def _sources(self, source=None):
        config = self.config()
        requested = Path(source).expanduser().resolve() if source is not None else None
        result = {}
        matched = False
        for entry in config["sources"]:
            registered = Path(entry["path"]).resolve()
            target = registered
            if requested is not None:
                if requested == registered:
                    target = requested
                elif registered.is_dir() and requested.is_relative_to(registered):
                    if not entry["recursive"] and (requested.parent != registered or requested.is_dir()):
                        continue
                    target = requested
                else:
                    continue
                matched = True
            if not target.exists():
                continue
            paths = (target.rglob("*") if entry["recursive"] else target.iterdir()) if target.is_dir() else [target]
            for path in paths:
                if path.suffix.lower() not in (".stp", ".step") or not path.is_file():
                    continue
                resolved = path.resolve()
                if target.is_dir() and not resolved.is_relative_to(target):
                    raise ValueError("Source symlink escapes registered folder")
                if resolved in result and result[resolved] != entry["group"]:
                    raise ValueError("Overlapping registrations disagree about group")
                result[resolved] = entry["group"]
        if requested is not None and (not matched or not requested.exists()):
            raise ValueError("Source is missing or not registered")
        return sorted(result.items(), key=lambda item: str(item[0]).casefold())

    def _warnings(self, parts):
        path = self._path(f"{BASE}/01-production.md")
        if not path.exists():
            return []
        text = path.read_text(encoding="utf-8")
        warnings = []
        for part in parts:
            stem, _ = split_version(Path(part["filename"]).stem)
            names = set(part["aliases"] + [part["title"], stem])
            for name in names:
                for match in re.finditer(re.escape(name) + r"[ _]+(\d+\.\d+\.\d+)(?![\d.])", text, re.I):
                    if match[1] != part["version"]:
                        warnings.append({"file": f"{BASE}/01-production.md", "part_id": part["id"],
                                         "mention": match[0], "current_version": part["version"],
                                         "message": "Production prose mentions a noncurrent version; review manually"})
        return list({json.dumps(w, sort_keys=True): w for w in warnings}.values())

    def source_bytes(self, source):
        """Read one whitelisted STEP source for the parent's binary endpoint."""
        paths = self._sources(source)
        requested = Path(source).expanduser().resolve()
        if len(paths) != 1 or paths[0][0] != requested:
            raise ValueError("Source must be one registered STEP file")
        return requested.read_bytes()

    def scan(self, source=None):
        """Hash registered STEP sources; never downgrade, delete, or write them."""
        registry = self.bootstrap()
        aliases = {}
        for part in registry["parts"]:
            for alias in part["aliases"] + [part["id"]]:
                aliases.setdefault(_identity(alias), set()).add(part["id"])
        parts = {p["id"]: p for p in registry["parts"]}
        rows, seen = [], set()
        for path, group in self._sources(source):
            stem, version = split_version(path.stem)
            _version(version)
            ids = aliases.get(_identity(stem), set())
            part_id = next(iter(ids)) if len(ids) == 1 else _identity(stem)
            part = parts.get(part_id)
            data = path.read_bytes()
            digest = _hash(data)
            status = "new"
            if part:
                seen.add(part_id)
                old, new = _version(part["version"]), _version(version)
                if old is not None and new is not None and new < old:
                    status = "old"
                elif digest == part["sha256"] and version == part["version"]:
                    status = "unchanged"
                else:
                    status = "changed"
                group = part["group"]
            title = part["title"] if part else stem
            name = _safe(split_version(Path(part["filename"]).stem)[0] if part else stem)
            filename = name + ("_" + version if version else "") + path.suffix.lower()
            required = version is None or bool(part and version == part["version"] and digest != part["sha256"])
            row_id = _hash(_json([str(path), digest, part_id, version]))
            key = preview_key(digest)
            cached = self._load(f"data/editor/booba-previews/{key}.json")
            cached_png = self._path(f"data/editor/booba-previews/{key}.png")
            rows.append({"id": row_id, "part_id": part_id, "source": str(path), "sha256": digest,
                         "status": "conflict" if len(ids) > 1 else status, "title": title,
                         "filename": filename, "group": group, "version": version,
                         "date": datetime.fromtimestamp(path.stat().st_mtime).date().isoformat(),
                         "preview_key": key, "preview_cached": bool(cached and cached_png.exists()
                             and cached.get("sha256") == digest and cached.get("renderer") == RENDERER_VERSION
                             and cached.get("png_sha256") == _hash(cached_png.read_bytes())),
                         "requires_confirmation": required, "current": deepcopy(part)})
        # Competing bytes for one identity/version must be resolved by the operator.
        buckets = {}
        for row in rows:
            buckets.setdefault((row["part_id"], row["version"]), []).append(row)
        for candidates in buckets.values():
            if len({r["sha256"] for r in candidates}) > 1:
                for row in candidates:
                    row["status"] = "conflict"
                    row["conflict"] = "Different source bytes share identity and version"
        for part_id in sorted(set(parts) - seen):
            rows.append({"id": "missing:" + part_id, "part_id": part_id, "status": "missing",
                         "current": deepcopy(parts[part_id]), "requires_confirmation": False})
        return {"revision": registry["revision"], "rows": rows, "warnings": self._warnings(registry["parts"])}

    def cache_preview(self, source, preview, *, orientation=None, dimensions, meshes, expected_sha256=None):
        """Accept a local renderer PNG only for a currently registered STEP file."""
        paths = self._sources(source)
        if len(paths) != 1 or paths[0][0] != Path(source).resolve():
            raise ValueError("Preview source must be one registered STEP file")
        if isinstance(preview, str):
            if not preview.startswith("data:image/png;base64,") or len(preview) > 12 * 1024 * 1024:
                raise ValueError("Expected a PNG data URL")
            try:
                preview = base64.b64decode(preview.split(",", 1)[1], validate=True)
            except ValueError as exc:
                raise ValueError("Invalid PNG base64") from exc
        _png(preview)
        if isinstance(meshes, bool) or not isinstance(meshes, int) or meshes <= 0:
            raise ValueError("Preview must contain meshes")
        if (dimensions.get("width") != 1024 or dimensions.get("height") != 768
                or any(isinstance(dimensions.get(a), bool) or not isinstance(dimensions.get(a), (int, float))
                       or not math.isfinite(dimensions[a]) or dimensions[a] < 0 for a in "xyz")
                or max(dimensions[a] for a in "xyz") <= 0):
            raise ValueError("Preview dimensions must include image and nonzero model extents")
        digest = _hash(paths[0][0].read_bytes())
        if expected_sha256 is not None and expected_sha256 != digest:
            raise ValueError("Source changed after download; rescan and render again")
        key = preview_key(digest, orientation)
        metadata = {"key": key, "sha256": digest, "png_sha256": _hash(preview),
                    "orientation": _pose(orientation), "renderer": RENDERER_VERSION,
                    "dimensions": dimensions, "meshes": meshes}
        with self._lock():
            self._replace(f"data/editor/booba-previews/{key}.png", preview)
            self._replace(f"data/editor/booba-previews/{key}.json", _json(metadata))
        return metadata

    def _article(self, text, parts):
        for group in GROUPS:
            start, end = f"<!-- booba:{group}:start -->", f"<!-- booba:{group}:end -->"
            rows = (["| \u041d\u0430\u0437\u0432\u0430\u043d\u0438\u0435 | \u0412\u0435\u0440\u0441\u0438\u044f (\u0434\u0430\u0442\u0430 \u0438\u0437\u043c\u0435\u043d\u0435\u043d\u0438\u044f) | \u0424\u043e\u0442\u043e | \u0421\u0441\u044b\u043b\u043a\u0430 |", "| --- | --- | --- | --- |"]
                    if group == "modified" else ["| \u041d\u0430\u0437\u0432\u0430\u043d\u0438\u0435 | \u0424\u043e\u0442\u043e | \u0421\u043a\u0430\u0447\u0430\u0442\u044c |", "| --- | --- | --- |"])
            for part in parts:
                if part["group"] != group:
                    continue
                title = part["title"]
                version = part["version"] or "\u0411\u0435\u0437 \u043d\u043e\u043c\u0435\u0440\u0430"
                metadata_cell = f"{version} ({date.fromisoformat(part['date']).strftime('%d.%m.%Y')}) | " if group == "modified" else ""
                rows.append(f"| {title} | {metadata_cell}"
                            f"![{title}]({quote(part['preview'], safe='/._-')}){{width=180}} | "
                            f"[\u0421\u043a\u0430\u0447\u0430\u0442\u044c STP]({quote(part['model'], safe='/._-')}){{.download}} |")
            rendered = start + "\n" + "\n".join(rows) + "\n" + end
            if start in text or end in text:
                if text.count(start) != 1 or text.count(end) != 1:
                    raise ValueError("Invalid managed article markers")
                text, count = re.subn(re.escape(start) + r".*?" + re.escape(end), lambda _: rendered, text, flags=re.S)
            else:
                pattern = r"(?m)^\|[^\n]*\n\|[ \t:|\-]+\n(?:\|[^\n]*\n?)+"
                archive_position = text.find("](files/" + ARCHIVES[group] + ")")
                matches = [m for m in re.finditer(pattern, text)
                           if m.end() <= archive_position and re.search(r"\]\(files/[^)]+\.(?:stp|step)\)", m[0], re.I)]
                if not matches:
                    raise ValueError("Cannot locate existing BOOBA table: " + group)
                match = matches[-1]
                text = text[:match.start()] + rendered + "\n" + text[match.end():]
                count = 1
            if count != 1:
                raise ValueError("Invalid managed BOOBA table")
            archive = ARCHIVES[group]
            count = sum(p["group"] == group for p in parts)
            pattern = r"(?m)^\[[^\n]*\]\(files/" + re.escape(archive) + r"\)\{\.download\}"
            label = ("\u0421\u043a\u0430\u0447\u0430\u0442\u044c \u0430\u0434\u0430\u043f\u0442\u0438\u0440\u043e\u0432\u0430\u043d\u043d\u044b\u0435 \u0434\u0435\u0442\u0430\u043b\u0438 \u043e\u0434\u043d\u0438\u043c \u0430\u0440\u0445\u0438\u0432\u043e\u043c" if group == "modified" else
                     "\u0421\u043a\u0430\u0447\u0430\u0442\u044c \u043e\u0440\u0438\u0433\u0438\u043d\u0430\u043b\u044c\u043d\u044b\u0435 \u043c\u043e\u0434\u0435\u043b\u0438 \u043f\u043e\u0441\u043b\u0435 \u043a\u043e\u043d\u0432\u0435\u0440\u0442\u0430\u0446\u0438\u0438 \u043e\u0434\u043d\u0438\u043c \u0430\u0440\u0445\u0438\u0432\u043e\u043c")
            text, changed = re.subn(pattern, lambda _: f"[{label} ({count} STP)](files/{archive}){{.download}}", text)
            if changed != 1:
                raise ValueError("Cannot locate BOOBA archive link")
        return text

    def apply(self, selected, *, expected_revision=None):
        """Apply selected scan IDs after preview; return a deployable changed-file plan.

        Example selection: {id, preview_key, confirm: True, title, filename,
        group, version, date, orientation: [x,y,z]}. Conflicts cannot be applied;
        narrow scan/config to one source first. Missing/old rows never delete or
        replace current models. Unselected sources are never copied.
        """
        if not isinstance(selected, list) or not selected:
            raise ValueError("Select at least one row")
        # Bootstrap takes its own lock; initialize before entering the apply lock.
        self.bootstrap()
        with self._lock():
            snapshot = self.scan()
            registry = self._load(REGISTRY)
            registry_hash = _hash(self._path(REGISTRY).read_bytes())
            if expected_revision is not None and expected_revision != registry["revision"]:
                raise ValueError("Registry revision changed; rescan")
            by_id = {r["id"]: r for r in snapshot["rows"]}
            parts = deepcopy(registry["parts"])
            indices = {p["id"]: i for i, p in enumerate(parts)}
            touched, files = set(), {}
            for edit in selected:
                row = by_id.get(edit.get("id"))
                if row is None:
                    raise ValueError("Source changed since scan; rescan and render again")
                if row["status"] in ("missing", "old", "conflict"):
                    raise ValueError("Cannot apply " + row["status"] + " row")
                part_id = row["part_id"]
                if part_id in touched:
                    raise ValueError("Select only one current version per part")
                touched.add(part_id)
                current = row["current"]
                version = edit.get("version", row["version"])
                version = version or None
                new_version = _version(version)
                old_version = _version(current["version"]) if current else None
                if old_version is not None and new_version is not None and new_version < old_version:
                    raise ValueError("Downgrades are not allowed")
                if old_version is not None and new_version is None:
                    raise ValueError("Cannot remove a published version")
                confirmation = row["requires_confirmation"] or version is None or bool(current and version == current["version"] and row["sha256"] != current["sha256"])
                if confirmation and edit.get("confirm") is not True:
                    raise ValueError("Explicit confirmation required")
                title = edit.get("title", row["title"])
                if not isinstance(title, str) or not title.strip() or len(title) > 200 or any(c in title for c in "|\r\n[]<>\\"):
                    raise ValueError("Title must be nonempty plain table text")
                group = edit.get("group", row["group"])
                if group not in GROUPS or (part_id == "u-frame-support" and group != "modified"):
                    raise ValueError("Invalid part group; u-frame-support belongs to modified")
                filename = edit.get("filename", row["filename"])
                if not isinstance(filename, str) or not SAFE_FILE.fullmatch(filename) or ".." in filename:
                    raise ValueError("Filename must be an English safe STEP basename")
                if split_version(Path(filename).stem)[1] != version:
                    raise ValueError("Filename semver suffix must match version metadata")
                if filename.split(".", 1)[0].upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
                    raise ValueError("Reserved filename")
                model = "files/" + filename
                for part in parts:
                    if part["id"] != part_id and part["model"].casefold() == model.casefold():
                        raise ValueError("Filename collides with another part")
                orientation = _pose(edit.get("orientation"))
                key = preview_key(row["sha256"], orientation)
                if edit.get("preview_key") != key:
                    raise ValueError("A preview of the current model and orientation is required")
                metadata = self._load(f"data/editor/booba-previews/{key}.json")
                png_path = self._path(f"data/editor/booba-previews/{key}.png")
                if not metadata or not png_path.exists():
                    raise ValueError("Render a nonempty preview before applying")
                preview = png_path.read_bytes()
                if metadata["sha256"] != row["sha256"] or metadata["renderer"] != RENDERER_VERSION or metadata["png_sha256"] != _hash(preview):
                    raise ValueError("Preview cache is stale or corrupt")
                mdate = edit.get("date", row["date"])
                try:
                    if date.fromisoformat(mdate).isoformat() != mdate:
                        raise ValueError()
                except (ValueError, TypeError):
                    raise ValueError("Date must be YYYY-MM-DD") from None
                data = Path(row["source"]).read_bytes()
                if _hash(data) != row["sha256"]:
                    raise ValueError("Source changed during apply")
                target = f"{BASE}/{model}"
                if self._path(target).exists() and (not current or current["model"].casefold() != model.casefold()) and self._path(target).read_bytes() != data:
                    raise ValueError("Refusing to overwrite a different historical model")
                image = f"media/booba-{part_id.encode().hex()[:80]}-{key}.png"
                aliases = list(current["aliases"]) if current else []
                aliases.extend([split_version(Path(row["source"]).stem)[0], split_version(Path(filename).stem)[0]])
                part = {"id": part_id, "title": title.strip(), "filename": filename, "model": model,
                        "preview": image, "version": version, "group": group, "date": mdate,
                        "sha256": row["sha256"], "source": row["source"], "orientation": orientation,
                        "preview_key": key, "aliases": sorted(set(aliases))}
                if part_id in indices:
                    parts[indices[part_id]] = part
                else:
                    indices[part_id] = len(parts)
                    parts.append(part)
                files[target] = data
                files[f"{BASE}/{image}"] = preview
            article_bytes = self._path(ARTICLE).read_bytes()
            article = article_bytes.decode("utf-8").replace("\r\n", "\n")
            rendered_article = self._article(article, parts)
            if b"\r\n" in article_bytes:
                rendered_article = rendered_article.replace("\n", "\r\n")
            files[ARTICLE] = rendered_article.encode("utf-8")
            for group in GROUPS:
                stream = io.BytesIO()
                with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
                    for part in parts:
                        if part["group"] != group:
                            continue
                        path = f"{BASE}/{part['model']}"
                        data = files[path] if path in files else self._path(path).read_bytes()
                        if _hash(data) != part["sha256"]:
                            raise ValueError("Published model changed outside registry; rebootstrap/review")
                        info = zipfile.ZipInfo(part["filename"], (2020, 1, 1, 0, 0, 0))
                        info.compress_type = zipfile.ZIP_DEFLATED
                        archive.writestr(info, data)
                files[f"{BASE}/files/{ARCHIVES[group]}"] = stream.getvalue()
            registry["parts"] = parts
            registry["revision"] += 1
            files[REGISTRY] = _json(registry)
            transaction, changed = self._commit(files, "Update selected BOOBA parts",
                                                expected={ARTICLE: _hash(article_bytes), REGISTRY: registry_hash})
            public = [p for p in changed if p.startswith(BASE + "/")]
            return {"revision": registry["revision"], "transaction_id": transaction,
                    "changed_files": changed, "warnings": self._warnings(parts),
                    "publish_plan": {"changed_files": public, "deleted_files": []}}
