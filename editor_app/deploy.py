"""Explicit, content-only SFTP publishing. No server imports or remote commands.

Public methods return JSON-safe dictionaries. ``connect`` and ``plan`` are
synchronous; ``start(..., background=False)`` can run in an HTTP worker, or the
default background worker can be polled with ``status``. Only ``start`` with
``confirm=True`` publishes. Passwords are used only by ``connect``, never stored.

Paths are repository-relative POSIX paths. The editor supplies saved selections,
changed cross-reference files, and explicit persisted delete/rename event IDs.
Unknown remote content is a conflict, including on the first deployment.
"""

import base64
import copy
import errno
import hashlib
from html.parser import HTMLParser
import importlib
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import secrets
import stat
import threading
import time
from urllib.parse import unquote, urlsplit
import uuid


CHUNK_SIZE = 128 * 1024
CONTENT_ROOTS = {"articles", "authors", "learning-paths"}
CATEGORY_FILES = ("category.txt", "description.txt", "sections.txt")
CODE_SUFFIXES = {".py", ".pyc", ".pyo", ".sh", ".ps1", ".bat", ".cmd",
                 ".exe", ".dll", ".so", ".php", ".js"}
_DEFAULT = object()


class DeployError(RuntimeError):
    """A safe-to-display deployment failure."""

    def __init__(self, message, code="deploy_error"):
        super().__init__(message)
        self.code = code


class _ApprovalRequired(Exception):
    def __init__(self, result):
        self.result = result


class _Cancelled(DeployError):
    def __init__(self):
        super().__init__("Deployment cancelled.", "cancelled")


def _read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return copy.deepcopy(default)


def _write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=True, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _content_path(value):
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise DeployError("Expected a repository-relative content path.", "unsafe_path")
    parts = value.split("/")
    if any(not p or p in (".", "..") or p.startswith(".") or
           p.endswith((" ", ".")) or
           p.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL",
                                      *("COM" + str(i) for i in range(1, 10)),
                                      *("LPT" + str(i) for i in range(1, 10))} or
           p.casefold() in {"data", "editor_app", "__pycache__"} or
           any(ord(c) < 32 for c in p) for p in parts):
        raise DeployError("Hidden, state, and traversal paths cannot be published.", "unsafe_path")
    if value != "announcement.md" and (parts[0] not in CONTENT_ROOTS or len(parts) < 2):
        raise DeployError("Only site content can be published.", "unsafe_path")
    if PurePosixPath(value).suffix.lower() in CODE_SUFFIXES:
        raise DeployError("Executable code cannot be published.", "unsafe_path")
    return value


def _fingerprint(key):
    return "SHA256:" + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")


class _Links(HTMLParser):
    def __init__(self, content):
        super().__init__(convert_charrefs=True)
        self.values = []
        self.feed(content)

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if value and name in ("src", "href", "poster"):
                self.values.append(value)
            elif value and name == "srcset":
                self.values.extend(part.strip().split()[0] for part in value.split(",") if part.strip())


class DeployManager:
    """One publisher per workspace, one publish worker per manager.

    ``ssh_client_factory`` and ``paramiko_module`` are injection points for tests.
    The real dependency is imported lazily, so importing the editor needs no SSH
    dependency. Status polling and cancellation never wait for the SFTP lock.
    """

    def __init__(self, root, *, ssh_client_factory=None, paramiko_module=_DEFAULT):
        self.root = Path(root).resolve()
        self.directory = self.root / "data" / "editor"
        self._factory = ssh_client_factory
        self._paramiko = paramiko_module
        self._operation = threading.Lock()
        self._state_lock = threading.Lock()
        self._cancel = threading.Event()
        self._client = self._sftp = None
        self._workspace_lock = None
        self._profile = None
        self._pending_key = None
        self._plans = {}
        self._thread = None
        self._status = {"state": "disconnected", "phase": "idle", "completed": 0,
                        "total": 0, "bytes": 0, "path": None, "error": None}

    def _set_status(self, **values):
        with self._state_lock:
            self._status.update(values)

    def status(self):
        with self._state_lock:
            return copy.deepcopy(self._status)

    def cancel(self):
        self._cancel.set()
        return self.status()

    def _check_cancel(self):
        if self._cancel.is_set():
            raise _Cancelled()

    def _acquire(self):
        if not self._operation.acquire(blocking=False):
            raise DeployError("Another deployment operation is running.", "busy")

    def _acquire_workspace_lock(self):
        if self._workspace_lock is not None:
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        handle = (self.directory / "deploy.lock").open("a+b", buffering=0)
        try:
            handle.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                if error.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise DeployError("Another editor instance holds this workspace's deployment connection.",
                                      "busy") from None
                raise DeployError("Could not lock the deployment workspace.", "lock_failed") from None
            if os.fstat(handle.fileno()).st_size == 0:
                handle.write(b"\0")
            self._workspace_lock = handle
        except BaseException:
            handle.close()
            raise

    def _release_workspace_lock(self):
        handle, self._workspace_lock = self._workspace_lock, None
        if handle is not None:
            # Closing releases the OS lock. Never unlink: waiters must lock the
            # same file, not a replacement inode created after an unlink.
            handle.close()

    @staticmethod
    def _validate_profile(profile):
        try:
            host, login, project = (profile[k] for k in ("host", "login", "project"))
            port = profile.get("port", 22)
        except (KeyError, TypeError):
            raise DeployError("Profile needs host, port, login and project.", "invalid_profile") from None
        if (not all(isinstance(v, str) and v.strip() == v and v for v in (host, login, project)) or
                isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535 or
                any(ord(c) < 32 for c in host + login + project) or
                "/" in host or "\\" in host or "\\" in project or
                not project.startswith("/") or project == "/" or
                any(p in (".", "..") for p in project.split("/"))):
            raise DeployError("Invalid SSH profile or absolute Linux project path.", "invalid_profile")
        ignored = profile.get("ignored_articles", [])
        if not isinstance(ignored, list):
            raise DeployError("ignored_articles must be a list of exact article Markdown paths.", "invalid_profile")
        for path in ignored:
            try:
                _content_path(path)
                if (len(path.split("/")) != 3 or not path.startswith("articles/") or
                        not path.endswith(".md") or any(c in path for c in "*?[]")):
                    raise ValueError
            except (DeployError, ValueError):
                raise DeployError("ignored_articles accepts only exact articles/<category>/<slug>.md paths.",
                                  "invalid_profile") from None
        return {"host": host, "port": port, "login": login,
                "project": posixpath.normpath(project), "ignored_articles": sorted(set(ignored))}

    def save_profile(self, profile):
        """Accepts (but drops) a password field; returns only nonsensitive fields."""
        self._acquire()
        try:
            result = self._validate_profile(profile)
            self._acquire_workspace_lock()
            _write_json(self.directory / "deploy-profile.json", result)
            self._disconnect()
            self._set_status(state="disconnected")
            return result
        except BaseException:
            self._disconnect()
            raise
        finally:
            self._operation.release()

    def load_profile(self):
        value = _read_json(self.directory / "deploy-profile.json", None)
        return self._validate_profile(value) if value is not None else None

    def _module(self):
        if self._paramiko is _DEFAULT:
            try:
                self._paramiko = importlib.import_module("paramiko")
            except ImportError:
                raise DeployError("SSH publishing requires paramiko==5.0.0; install requirements-editor.txt.",
                                  "missing_dependency") from None
        if self._paramiko is None:
            raise DeployError("SSH publishing requires paramiko==5.0.0; install requirements-editor.txt.",
                              "missing_dependency")
        return self._paramiko

    @staticmethod
    def _target_profile(profile):
        # Publishing preferences must not orphan baselines or earlier journals.
        return {key: profile.get(key) for key in ("host", "port", "login", "project")}

    def _identity(self):
        return hashlib.sha256(json.dumps(self._target_profile(self._profile), sort_keys=True).encode()).hexdigest()[:24]

    def _ledger_path(self):
        return self.directory / ("deploy-state-" + self._identity() + ".json")

    def _ledger(self):
        return _read_json(self._ledger_path(), {"hashes": {}, "completed_runs": [], "consumed_events": []})

    def _disconnect(self, *, release_lock=True):
        for connection in (self._sftp, self._client):
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass
        self._client = self._sftp = None
        self._plans.clear()
        if release_lock:
            self._release_workspace_lock()

    def close(self):
        self._acquire()
        try:
            self._disconnect()
            self._set_status(state="disconnected", phase="idle")
        finally:
            self._operation.release()

    def connect(self, password, approval_token=None):
        """Authenticate with a password; first contact returns approval_required.

        Approval tokens are one-manager, endpoint/key-bound and expire in ten
        minutes. Pinned key changes are always rejected, even with a token.
        Reconnecting automatically rolls back unfinished remote transactions.
        An OS workspace lock is held throughout connection, recovery and idle
        connected time. Other instances receive ``DeployError(code="busy")``.
        """
        self._acquire()
        try:
            self._disconnect(release_lock=False)
            self._acquire_workspace_lock()
            self._cancel.clear()
            self._profile = self.load_profile()
            if self._profile is None:
                raise DeployError("Save an SSH profile first.", "invalid_profile")
            module = self._module()
            manager = self
            endpoint = json.dumps([self._profile["host"], self._profile["port"]])
            pins_path = self.directory / "deploy-host-keys.json"
            pins = _read_json(pins_path, {})
            approved = {}

            class Policy(module.MissingHostKeyPolicy):
                def missing_host_key(self, client, hostname, key):
                    candidate = {"type": key.get_name(), "key": base64.b64encode(key.asbytes()).decode()}
                    pinned = pins.get(endpoint)
                    if pinned is not None:
                        if pinned != candidate:
                            raise DeployError("SSH host key changed; connection rejected.", "host_key_changed")
                        return
                    pending = manager._pending_key
                    if approval_token is not None:
                        if (not pending or pending["endpoint"] != endpoint or pending["key"] != candidate or
                                time.monotonic() > pending["expires"] or
                                not secrets.compare_digest(str(approval_token), pending["token"])):
                            raise DeployError("Host-key approval is invalid or expired.", "invalid_approval")
                        approved.update(candidate)
                        return
                    token = secrets.token_urlsafe(32)
                    manager._pending_key = {"endpoint": endpoint, "key": candidate, "token": token,
                                            "expires": time.monotonic() + 600}
                    raise _ApprovalRequired({"state": "approval_required", "host": manager._profile["host"],
                                             "port": manager._profile["port"], "key_type": key.get_name(),
                                             "fingerprint": _fingerprint(key), "approval_token": token})

            self._set_status(state="connecting", phase="connect", error=None)
            self._client = (self._factory or module.SSHClient)()
            self._client.set_missing_host_key_policy(Policy())
            self._client.connect(hostname=self._profile["host"], port=self._profile["port"],
                                 username=self._profile["login"], password=password,
                                 look_for_keys=False, allow_agent=False, timeout=15,
                                 banner_timeout=15, auth_timeout=15, channel_timeout=30)
            self._sftp = self._client.open_sftp()
            self._sftp.get_channel().settimeout(30)
            project = self._profile["project"]
            self._required(project, directory=True)
            self._required(posixpath.join(project, "main.py"), directory=False)
            self._required(posixpath.join(project, "articles"), directory=True)
            if approved:
                pins[endpoint] = approved
                _write_json(pins_path, pins)
                self._pending_key = None
            recovered = self._recover()
            self._set_status(state="connected", phase="idle", recovered=recovered)
            return {"state": "connected", "recovered": recovered}
        except _ApprovalRequired as error:
            self._disconnect()
            self._set_status(state="approval_required", phase="idle")
            return error.result
        except Exception as error:
            self._disconnect()
            safe = error if isinstance(error, DeployError) else DeployError(
                "SSH connection or project validation failed (" + type(error).__name__ + ").", "connection_failed")
            self._set_status(state="failed", phase="connect", error={"code": safe.code, "message": str(safe)})
            raise safe from None
        except BaseException:
            self._disconnect()
            raise
        finally:
            self._operation.release()

    def _connected(self):
        if self._sftp is None:
            raise DeployError("Connect to the deployment target first.", "not_connected")

    def _remote(self, relative):
        return posixpath.join(self._profile["project"], relative)

    def _inspect(self, path, *, directory=None):
        """lstat every component: never follow remote symlinks, including parents."""
        current = ""
        parts = PurePosixPath(path).parts[1:]
        if not parts:
            return self._sftp.lstat("/")
        result = None
        for index, part in enumerate(parts):
            current += "/" + part
            try:
                result = self._sftp.lstat(current)
            except OSError as error:
                if error.errno == errno.ENOENT:
                    return None
                raise
            mode = result.st_mode
            if stat.S_ISLNK(mode) or (index < len(parts) - 1 and not stat.S_ISDIR(mode)):
                raise DeployError("Remote symlink or non-directory parent rejected.", "unsafe_remote")
        if result is not None:
            valid = stat.S_ISDIR(result.st_mode) if directory is True else stat.S_ISREG(result.st_mode)
            if directory is None:
                valid = stat.S_ISREG(result.st_mode) or stat.S_ISDIR(result.st_mode)
            if not valid:
                raise DeployError("Remote path has an unexpected file type.", "unsafe_remote")
        return result

    def _required(self, path, *, directory=False):
        result = self._inspect(path, directory=directory)
        if result is None:
            raise DeployError("Remote project is missing main.py or articles/.", "invalid_project")
        return result

    def _local(self, relative):
        relative = _content_path(relative)
        path = self.root
        for part in relative.split("/"):
            path = path / part
            if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
                raise DeployError("Local symlinks and junctions cannot be published.", "unsafe_path")
        if not path.is_file():
            raise DeployError("Selected content is not a saved file: " + relative, "missing_local")
        return path

    def _hash_stream(self, handle, *, cancellable=True, progress=False):
        digest = hashlib.sha256()
        while True:
            if cancellable:
                self._check_cancel()
            block = handle.read(CHUNK_SIZE)
            if not block:
                break
            digest.update(block)
            if progress:
                with self._state_lock:
                    self._status["bytes"] += len(block)
        return digest.hexdigest()

    def _local_hash(self, relative):
        with self._local(relative).open("rb") as handle:
            return self._hash_stream(handle)

    def _remote_info(self, relative, *, cancellable=True):
        path = self._remote(relative)
        info = self._inspect(path, directory=False)
        if info is None:
            return None, None
        with self._sftp.open(path, "rb") as handle:
            digest = self._hash_stream(handle, cancellable=cancellable)
        return digest, stat.S_IMODE(info.st_mode)

    def record_event(self, action, path, *, destination=None, related_files=()):
        """Persist an editor-confirmed delete/rename, never infer a deletion.

        ``path`` is the old file. For rename, ``destination`` is the saved new
        file; ``related_files`` are saved references rewritten by that event.
        IDs must be explicitly selected in a subsequent deployment plan.
        """
        self._acquire()
        try:
            path = _content_path(path)
            if action not in ("delete", "rename"):
                raise DeployError("Only delete and rename events are accepted.", "invalid_event")
            if action == "rename":
                destination = _content_path(destination)
                if destination == path:
                    raise DeployError("Rename destination equals its source.", "invalid_event")
            elif destination is not None:
                raise DeployError("Delete events have no destination.", "invalid_event")
            related = sorted({_content_path(p) for p in related_files})
            event = {"id": uuid.uuid4().hex, "action": action, "path": path,
                     "destination": destination, "related_files": related}
            events = self.events()
            events.append(event)
            _write_json(self.directory / "deploy-events.json", events)
            return copy.deepcopy(event)
        finally:
            self._operation.release()

    def events(self):
        return _read_json(self.directory / "deploy-events.json", [])

    def _reference_paths(self, source, ignored_articles=()):
        """Use the site's Markdown parser for inline, reference, and HTML links."""
        text = self._local(source).read_text(encoding="utf-8")
        markdown = importlib.import_module("markdown")
        values = _Links(markdown.markdown(text, extensions=["extra"])).values
        for relation in re.findall(r"<!--\s*(?:requires|related|next)\s*:\s*(.*?)\s*-->", text, re.I):
            values.extend(relation.split(","))
        for value in values:
            parsed = urlsplit(value.strip())
            if parsed.scheme or parsed.netloc or not parsed.path:
                continue
            link = unquote(parsed.path)
            if "\\" in link or any(ord(c) < 32 for c in link):
                raise DeployError("Unsafe local dependency URL.", "unsafe_path")
            if link in {"/", "/authors", "/paths", "/bookmarks", "/updates", "/motor-research"} or link.startswith("/categories/"):
                continue
            if link.startswith("/"):
                candidate = link.lstrip("/")
                if candidate.startswith("paths/"):
                    candidate = "learning-paths/" + candidate[len("paths/"):]
                first = candidate.split("/")[0]
                if first not in CONTENT_ROOTS and candidate != "announcement.md":
                    candidate = "articles/" + candidate
            else:
                candidate = posixpath.normpath(posixpath.join(posixpath.dirname(source), link))
            try:
                candidate = _content_path(candidate)
            except DeployError:
                raise DeployError("Dependency is outside publishable content.", "unsafe_path") from None
            extensionless = not PurePosixPath(candidate).suffix
            if not (self.root / candidate).is_file() and extensionless:
                if candidate.startswith("articles/"):
                    candidate += ".md"
                elif candidate.startswith("authors/"):
                    candidate += "/profile.md"
                elif candidate.startswith("learning-paths/"):
                    candidate += ".md"
            if candidate in ignored_articles or (self.root / candidate).is_file():
                yield candidate
            elif not extensionless:
                raise DeployError("Missing saved dependency: " + candidate, "missing_local")
        for names in re.findall(r"<!--\s*(?:authors?|editors?)\s*:\s*(.*?)\s*-->", text, re.I):
            for name in names.split(","):
                name = name.strip()
                if not name:
                    continue
                if not re.fullmatch(r"[\w-]+", name):
                    raise DeployError("Unsafe author/editor slug.", "unsafe_path")
                directory = self.root / "authors" / name
                if directory.is_dir():
                    for item in directory.iterdir():
                        if item.name == "profile.md" or item.name.startswith("photo."):
                            yield item.relative_to(self.root).as_posix()

    def _dependencies(self, paths, *, ignored_articles=(), on_ignored=None):
        pending = list(paths)
        result = set()
        while pending:
            self._check_cancel()
            path = _content_path(pending.pop())
            if path in ignored_articles:
                if on_ignored:
                    on_ignored(path, "dependency")
                continue
            if path in result:
                continue
            self._local(path)
            result.add(path)
            parts = path.split("/")
            if parts[0] == "authors" and len(parts) == 3 and parts[2] == "profile.md":
                for photo in (self.root / "authors" / parts[1]).glob("photo.*"):
                    pending.append(photo.relative_to(self.root).as_posix())
            if parts[0] == "articles" and len(parts) >= 3:
                for name in CATEGORY_FILES:
                    metadata = "/".join(parts[:2] + [name])
                    if (self.root / metadata).is_file():
                        pending.append(metadata)
            if path.endswith(".md") or PurePosixPath(path).name == "description.txt":
                # Article hyperlinks are references, not permission to publish
                # unselected article bodies. Attachments/profiles are dependencies.
                for dependency in self._reference_paths(path, ignored_articles):
                    if dependency in ignored_articles:
                        if on_ignored:
                            on_ignored(dependency, "dependency")
                        continue
                    if not (dependency.startswith("articles/") and dependency.endswith(".md")):
                        pending.append(dependency)
        return result

    def plan(self, selected_articles, *, changed_files=(), deletion_event_ids=()):
        """Read-only preview. All remote comparisons stream through SFTP.

        ``operations`` contains create/update/delete/none, before/after hashes,
        modes, conflict reasons, exact destination/stage/backup paths. Unknown
        remote differences require path-specific overwrite approval at start.
        Exact profile exclusions take precedence over every selection source;
        skipped paths and structured warnings explain omitted event references.
        """
        self._acquire()
        try:
            self._connected()
            self._cancel.clear()
            self._set_status(state="planning", phase="hashing", error=None)
            selected = {_content_path(p) for p in selected_articles}
            if any(not p.startswith("articles/") or not p.endswith(".md") for p in selected):
                raise DeployError("Select saved article Markdown paths.", "invalid_selection")
            ignored = set(self._profile["ignored_articles"])
            skipped = set()
            warnings = []

            def skip(path, source, event_id=None):
                skipped.add(path)
                warning = {"code": "ignored_article", "path": path, "source": source,
                           "message": "\u0421\u0442\u0430\u0442\u044c\u044f \u0438\u0441\u043a\u043b\u044e\u0447\u0435\u043d\u0430 \u0438\u0437 \u043f\u0443\u0431\u043b\u0438\u043a\u0430\u0446\u0438\u0438 \u0432 \u043d\u0430\u0441\u0442\u0440\u043e\u0439\u043a\u0430\u0445 \u043f\u0440\u043e\u0444\u0438\u043b\u044f."}
                if event_id is not None:
                    warning["event_id"] = event_id
                if warning not in warnings:
                    warnings.append(warning)

            ledger = self._ledger()
            event_map = {e["id"]: e for e in self.events()}
            events = []
            for event_id in sorted(set(deletion_event_ids)):
                if event_id not in event_map or event_id in ledger["consumed_events"]:
                    raise DeployError("Unknown or already published editor event.", "invalid_event")
                event = event_map[event_id]
                protected = ignored & {event["path"], event["destination"]}
                if protected:
                    members = {event["path"], *event["related_files"]}
                    if event["destination"]:
                        members.add(event["destination"])
                    skipped.update(members)
                    for path in sorted(protected):
                        skip(path, "event", event_id)
                    for path in sorted(ignored & set(event["related_files"])):
                        skip(path, "event_related", event_id)
                    warnings.append({"code": "ignored_event", "event_id": event_id,
                                     "path": event["path"], "destination": event["destination"],
                                     "ignored_articles": sorted(protected),
                                     "related_files": sorted(event["related_files"]),
                                     "message": "\u041e\u043f\u0435\u0440\u0430\u0446\u0438\u044f \u043f\u0440\u043e\u043f\u0443\u0449\u0435\u043d\u0430: \u0438\u0441\u0445\u043e\u0434\u043d\u0430\u044f \u0438\u043b\u0438 \u0446\u0435\u043b\u0435\u0432\u0430\u044f \u0441\u0442\u0430\u0442\u044c\u044f \u0438\u0441\u043a\u043b\u044e\u0447\u0435\u043d\u0430 \u0438\u0437 \u043f\u0443\u0431\u043b\u0438\u043a\u0430\u0446\u0438\u0438. \u041d\u043e\u0432\u044b\u0439 \u0444\u0430\u0439\u043b \u0438 \u0441\u0432\u044f\u0437\u0430\u043d\u043d\u044b\u0435 \u0438\u0437\u043c\u0435\u043d\u0435\u043d\u0438\u044f \u043d\u0435 \u0434\u043e\u0431\u0430\u0432\u043b\u0435\u043d\u044b \u0430\u0432\u0442\u043e\u043c\u0430\u0442\u0438\u0447\u0435\u0441\u043a\u0438."})
                    continue
                events.append(event)
            paths = set()
            for source, candidates in (("selected_articles", selected),
                                       ("changed_files", {_content_path(p) for p in changed_files})):
                for path in sorted(candidates):
                    if path in ignored:
                        skip(path, source)
                    else:
                        paths.add(path)
            for event in events:
                for path in event["related_files"]:
                    path = _content_path(path)
                    if path in ignored:
                        skip(path, "event_related", event["id"])
                    else:
                        paths.add(path)
                if event["destination"]:
                    paths.add(_content_path(event["destination"]))
            paths = self._dependencies(paths, ignored_articles=ignored, on_ignored=skip)
            deletes = {_content_path(e["path"]) for e in events}
            if deletes & paths or any((self.root / p).exists() for p in deletes):
                raise DeployError("Deletion source still exists or is also selected.", "invalid_event")
            run_id = uuid.uuid4().hex
            operations = []
            for path in sorted(paths | deletes):
                self._set_status(path=path)
                before, mode = self._remote_info(path)
                after = None if path in deletes else self._local_hash(path)
                action = "delete" if after is None else ("create" if before is None else "update")
                if before == after:
                    action = "none"
                conflict = None
                if action != "none" and before is None and path in ledger["hashes"]:
                    conflict = "remote_deleted"
                elif action != "none" and before != ledger["hashes"].get(path):
                    conflict = "untracked_remote" if path not in ledger["hashes"] else "remote_changed"
                destination = self._remote(path)
                stage = posixpath.join(posixpath.dirname(destination), ".editor-deploy-" + run_id + "-" +
                                       hashlib.sha256(path.encode()).hexdigest()[:16] + ".tmp")
                operations.append({"path": path, "action": action, "before": before, "after": after,
                                   "mode": mode if mode is not None else 0o644, "conflict": conflict,
                                   "destination": destination, "stage": stage,
                                   "backup": self._remote("data/editor-deploy/" + run_id + "/files/" + path)
                                   if before is not None and action != "none" else None,
                                   "state": "pending"})
            operations.sort(key=lambda op: (2 if op["action"] == "delete" else
                                           (1 if self._is_document(op["path"]) else 0), op["path"]))
            directories = set()
            for op in operations:
                if op["action"] not in ("create", "update"):
                    continue
                parent = posixpath.dirname(op["destination"])
                while parent != self._profile["project"]:
                    if self._inspect(parent, directory=True) is None:
                        directories.add(parent)
                    parent = posixpath.dirname(parent)
            result = {"id": run_id, "created_ns": time.time_ns(),
                      "profile": copy.deepcopy(self._profile), "operations": operations,
                      "directories": sorted(directories, key=lambda p: (p.count("/"), p)),
                      "changed": [op["path"] for op in operations if op["action"] != "none"],
                      "unchanged": [op["path"] for op in operations if op["action"] == "none"],
                      "conflicts": [op["path"] for op in operations if op["conflict"]],
                      "ignored_articles": sorted(ignored),
                      "skipped": sorted(skipped - paths - deletes), "warnings": warnings,
                      "event_ids": [e["id"] for e in events], "state": "planned"}
            self._plans[run_id] = copy.deepcopy(result)
            self._set_status(state="planned", phase="idle", plan_id=run_id, path=None)
            return result
        except Exception:
            self._set_status(state="connected" if self._sftp is not None else "disconnected", phase="idle")
            raise
        finally:
            self._operation.release()

    @staticmethod
    def _is_document(path):
        return path.endswith(".md") or PurePosixPath(path).name in CATEGORY_FILES or path.endswith(".json")

    def _mkdirs(self, path):
        if self._inspect(path, directory=True) is not None:
            return
        self._mkdirs(posixpath.dirname(path))
        self._sftp.mkdir(path, mode=0o755)
        self._sftp.chmod(path, 0o755)

    def _replace(self, source, target):
        # Never emulate overwrite by unlink+rename: that loses atomicity.
        try:
            self._sftp.posix_rename(source, target)
        except (AttributeError, NotImplementedError):
            raise DeployError("Server must support atomic SFTP posix-rename.", "atomic_rename_required") from None
        except OSError as error:
            if (error.errno in (errno.ENOSYS, errno.EOPNOTSUPP) or
                    (error.errno is None and "unsupported" in str(error).casefold())):
                raise DeployError("Server must support atomic SFTP posix-rename.", "atomic_rename_required") from None
            raise

    def _copy(self, source, target, *, local=False, cancellable=True):
        digest = hashlib.sha256()
        if not local and self._inspect(source, directory=False) is None:
            raise DeployError("Remote copy source disappeared.", "stale_plan")
        self._inspect(target, directory=False)
        reader = self._local(source).open("rb") if local else self._sftp.open(source, "rb")
        with reader, self._sftp.open(target, "wb") as writer:
            while True:
                if cancellable:
                    self._check_cancel()
                block = reader.read(CHUNK_SIZE)
                if not block:
                    break
                writer.write(block)
                digest.update(block)
                with self._state_lock:
                    self._status["bytes"] += len(block)
        self._sftp.chmod(target, 0o644)
        with self._sftp.open(target, "rb") as handle:
            actual = self._hash_stream(handle, cancellable=cancellable)
        if actual != digest.hexdigest():
            raise DeployError("Transferred file hash verification failed.", "hash_mismatch")
        return actual

    def _journal(self, run):
        directory = self._remote("data/editor-deploy/" + run["id"])
        self._mkdirs(directory)
        target = posixpath.join(directory, "journal.json")
        temporary = target + ".tmp"
        self._inspect(temporary, directory=False)
        with self._sftp.open(temporary, "wb") as handle:
            handle.write(json.dumps(run, ensure_ascii=True, sort_keys=True).encode())
        self._sftp.chmod(temporary, 0o644)
        self._replace(temporary, target)
        _write_json(self.directory / ("deploy-journal-" + self._identity() + ".json"), run)

    def _preflight(self, run):
        for op in run["operations"]:
            self._check_cancel()
            before, mode = self._remote_info(op["path"])
            if before != op["before"] or (before is not None and mode != op["mode"]):
                raise DeployError("Remote content changed since preview: " + op["path"], "stale_plan")
            if op["after"] is not None and self._local_hash(op["path"]) != op["after"]:
                raise DeployError("Local content changed since preview: " + op["path"], "stale_plan")

    def start(self, plan_id, *, confirm=False, overwrite_conflicts=(), background=True):
        """Publish a stored preview, never a client-provided operation list.

        Confirmation must be the boolean True; every conflict path needs explicit
        approval. Worker failures are returned in status, not raw SSH exceptions.
        ``background=False`` returns the terminal status synchronously.
        """
        self._acquire()
        try:
            self._connected()
            if confirm is not True:
                raise DeployError("Manual publish confirmation is required.", "confirmation_required")
            if plan_id not in self._plans:
                raise DeployError("Preview is missing or expired; plan again.", "invalid_plan")
            run = copy.deepcopy(self._plans[plan_id])
            if set(run["conflicts"]) - set(overwrite_conflicts):
                raise DeployError("Explicit approval is required for each remote conflict.", "conflicts")
            self._plans.clear()
            self._cancel.clear()
            self._set_status(state="running", phase="validating", completed=0,
                             total=len(run["changed"]), bytes=0, error=None, path=None, plan_id=plan_id)
            if background:
                self._thread = threading.Thread(target=self._publish, args=(run,), name="editor-deploy", daemon=True)
                self._thread.start()
            else:
                self._publish(run)
            return self.status()
        except Exception:
            self._operation.release()
            raise

    def _publish(self, run):
        journaled = False
        try:
            self._preflight(run)
            run["state"] = "preparing"
            self._journal(run)
            journaled = True
            for directory in run["directories"]:
                self._mkdirs(directory)
            for op in run["operations"]:
                if op["action"] == "none":
                    continue
                self._check_cancel()
                self._set_status(phase="backup", path=op["path"])
                if op["backup"]:
                    self._mkdirs(posixpath.dirname(op["backup"]))
                    if self._copy(op["destination"], op["backup"]) != op["before"]:
                        raise DeployError("Remote content changed while backing up.", "stale_plan")
                    self._sftp.chmod(op["backup"], op["mode"])
                if op["after"] is not None:
                    self._set_status(phase="staging")
                    if self._copy(op["path"], op["stage"], local=True) != op["after"]:
                        raise DeployError("Local content changed while staging.", "stale_plan")
                    self._sftp.chmod(op["stage"], op["mode"])
                op["state"] = "staged"
                self._journal(run)
            self._preflight(run)
            run["state"] = "applying"
            for op in run["operations"]:
                if op["action"] == "none":
                    continue
                self._check_cancel()
                self._set_status(phase="deleting" if op["action"] == "delete" else "publishing", path=op["path"])
                if self._remote_info(op["path"])[0] != op["before"]:
                    raise DeployError("Remote content changed during publish.", "stale_plan")
                op["state"] = "applying"
                self._journal(run)
                if op["action"] == "delete":
                    self._sftp.remove(op["destination"])
                else:
                    self._inspect(op["stage"], directory=False)
                    with self._sftp.open(op["stage"], "rb") as handle:
                        if self._hash_stream(handle) != op["after"]:
                            raise DeployError("Staged file changed before publish.", "hash_mismatch")
                    self._replace(op["stage"], op["destination"])
                if self._remote_info(op["path"])[0] != op["after"]:
                    raise DeployError("Published file hash verification failed.", "hash_mismatch")
                op["state"] = "applied"
                self._journal(run)
                with self._state_lock:
                    self._status["completed"] += 1
            self._check_cancel()
            for op in run["operations"]:
                if self._remote_info(op["path"])[0] != op["after"]:
                    raise DeployError("Remote content changed before commit: " + op["path"], "stale_plan")
            run["state"] = "committed"
            self._journal(run)
            self._finalize(run)
            self._set_status(state="completed", phase="idle", path=None)
        except Exception as error:
            safe = error if isinstance(error, DeployError) else DeployError(
                "SFTP publish failed (" + type(error).__name__ + ").", "transfer_failed")
            recovery_error = None
            if journaled and run["state"] != "committed":
                try:
                    self._set_status(phase="rollback")
                    self._rollback(run)
                except Exception:
                    recovery_error = "Rollback unfinished; reconnect to recover before publishing again."
            elif journaled:
                recovery_error = "Commit finalization unfinished; reconnect to recover before publishing again."
            self._disconnect()
            self._set_status(state="cancelled" if isinstance(error, _Cancelled) else "failed", phase="idle",
                             error={"code": safe.code, "message": str(safe), "recovery": recovery_error})
        except BaseException:
            self._disconnect()
            raise
        finally:
            self._operation.release()

    def _finalize(self, run):
        ledger = self._ledger()
        if run["id"] in ledger["completed_runs"]:
            return
        for op in run["operations"]:
            if op["after"] is None:
                ledger["hashes"].pop(op["path"], None)
            else:
                ledger["hashes"][op["path"]] = op["after"]
        ledger["completed_runs"].append(run["id"])
        ledger["consumed_events"] = sorted(set(ledger["consumed_events"]) | set(run["event_ids"]))
        _write_json(self._ledger_path(), ledger)

    def _remove_if_present(self, path):
        if self._inspect(path, directory=False) is not None:
            self._sftp.remove(path)

    def _rollback(self, run):
        """Idempotent rollback. Never overwrite edits made after our publish."""
        run["state"] = "rolling_back"
        self._journal(run)
        for op in reversed(run["operations"]):
            if op["state"] in ("applying", "applied"):
                current, _ = self._remote_info(op["path"], cancellable=False)
                if current != op["before"]:
                    if current != op["after"]:
                        raise DeployError("Recovery found a later remote edit: " + op["path"], "recovery_conflict")
                    if op["before"] is None:
                        self._remove_if_present(op["destination"])
                    else:
                        if self._copy(op["backup"], op["stage"], cancellable=False) != op["before"]:
                            raise DeployError("Recovery backup hash mismatch.", "recovery_conflict")
                        self._sftp.chmod(op["stage"], op["mode"])
                        self._replace(op["stage"], op["destination"])
                op["state"] = "restored"
                self._journal(run)
            self._remove_if_present(op["stage"])
        run["state"] = "rolled_back"
        self._journal(run)

    def _validate_journal(self, run, run_id):
        if (run.get("id") != run_id or self._target_profile(run.get("profile", {})) != self._target_profile(self._profile) or
                not isinstance(run.get("created_ns"), int) or
                not isinstance(run.get("operations"), list) or
                not isinstance(run.get("event_ids"), list) or
                any(not isinstance(e, str) or not re.fullmatch(r"[0-9a-f]{32}", e) for e in run["event_ids"]) or
                run.get("state") not in {"planned", "preparing", "applying", "rolling_back", "rolled_back", "committed"}):
            raise DeployError("Invalid deployment recovery journal.", "invalid_journal")
        seen = set()
        for op in run["operations"]:
            path = _content_path(op["path"])
            destination = self._remote(path)
            stage = posixpath.join(posixpath.dirname(destination), ".editor-deploy-" + run_id + "-" +
                                   hashlib.sha256(path.encode()).hexdigest()[:16] + ".tmp")
            backup = self._remote("data/editor-deploy/" + run_id + "/files/" + path)
            if (path in seen or op["action"] not in {"none", "create", "update", "delete"} or
                    op["destination"] != destination or op["stage"] != stage or
                    op["backup"] not in (None, backup) or not isinstance(op["mode"], int) or
                    (op["before"] is not None and op["action"] != "none" and op["backup"] != backup) or
                    not 0 <= op["mode"] <= 0o7777 or
                    op["state"] not in {"pending", "staged", "applying", "applied", "restored"} or
                    any(v is not None and (not isinstance(v, str) or not re.fullmatch(r"[0-9a-f]{64}", v))
                        for v in (op["before"], op["after"]))):
                raise DeployError("Unsafe deployment recovery operation.", "invalid_journal")
            seen.add(path)

    def _recover(self):
        directory = self._remote("data/editor-deploy")
        if self._inspect(directory, directory=True) is None:
            return []
        recovered = []
        runs = []
        for name in sorted(self._sftp.listdir(directory)):
            if not re.fullmatch(r"[0-9a-f]{32}", name):
                continue
            journal = posixpath.join(directory, name, "journal.json")
            if self._inspect(journal, directory=False) is None:
                continue
            with self._sftp.open(journal, "rb") as handle:
                run = json.loads(handle.read(16 * 1024 * 1024))
            # Journals from other logins to this same project are not ours.
            if self._target_profile(run.get("profile", {})) != self._target_profile(self._profile):
                continue
            self._validate_journal(run, name)
            runs.append(run)
        for run in sorted(runs, key=lambda r: (r["created_ns"], r["id"])):
            if run["state"] == "committed":
                self._finalize(run)
            elif run["state"] != "rolled_back":
                self._set_status(state="recovering", phase="rollback")
                self._rollback(run)
                recovered.append(run["id"])
        return recovered
