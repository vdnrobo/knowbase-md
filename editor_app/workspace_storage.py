"""Guarded local storage and recoverable, before-image transactions."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
import threading
import uuid
from urllib.parse import unquote


class WorkspaceError(ValueError):
    """Invalid or unsafe workspace operation."""


class Conflict(WorkspaceError):
    """The disk revision no longer matches the caller's revision."""

    def __init__(self, message, *, path=None, expected_revision=None, actual_revision=None):
        super().__init__(message)
        self.path = path
        self.expected_revision = expected_revision
        self.actual_revision = actual_revision


def revision(data):
    return hashlib.sha256(data).hexdigest() if data is not None else None


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


_locks = {}
_locks_guard = threading.Lock()


class Storage:
    def __init__(self, root):
        self.root = Path(os.path.abspath(root))
        self._check_components(self.root)
        if not self.root.is_dir():
            raise WorkspaceError("Workspace root must be an existing directory")
        with _locks_guard:
            self._thread_lock = _locks.setdefault(os.path.normcase(str(self.root)), threading.RLock())

    @staticmethod
    def _check_components(path):
        for part in reversed((path, *path.parents)):
            try:
                info = part.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 1024):
                raise WorkspaceError("Symlink or reparse point traversal is forbidden: " + str(part))

    def path(self, value):
        value = str(value).replace("\\", "/")
        decoded = unquote(value)
        parts = value.split("/")
        if (not value or PurePosixPath(value).is_absolute() or
                any(p in ("", ".", "..") for p in parts) or
                any(c in decoded for c in '\\:\x00<>"|?*') or
                any(ord(c) < 32 for c in decoded) or
                any(p in (".", "..") for p in decoded.split("/")) or
                any(p.endswith((" ", ".")) for p in parts) or
                any(p.split(".")[0].rstrip().upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))} for p in parts)):
            raise WorkspaceError("Unsafe project-relative path: " + value)
        target = self.root.joinpath(*parts)
        self._check_components(target)
        if not target.resolve().is_relative_to(self.root.resolve()):
            raise WorkspaceError("Path escapes the project")
        return target

    def relative(self, path):
        return path.relative_to(self.root).as_posix()

    def read(self, name):
        path = self.path(name)
        try:
            return path.read_bytes()
        except FileNotFoundError:
            return None

    def mkdir(self, path):
        self._check_components(path)
        path.mkdir(parents=True, exist_ok=True)
        self._check_components(path)

    def atomic_write(self, name, data):
        target = self.path(name)
        self.mkdir(target.parent)
        temporary = target.with_name(".editor-" + uuid.uuid4().hex + ".tmp")
        try:
            with temporary.open("xb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            self.path(name)
            os.replace(temporary, target)
            self._sync_dir(target.parent)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _sync_dir(path):
        if os.name != "nt":
            fd = os.open(path, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    @contextmanager
    def locked(self):
        with self._thread_lock:
            self.mkdir(self.path("data/editor"))
            lock_path = self.path("data/editor/workspace.lock")
            with lock_path.open("a+b") as handle:
                if os.name == "nt":
                    import msvcrt
                    handle.seek(0, 2)
                    if not handle.tell():
                        handle.write(b"0")
                        handle.flush()
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    if os.name == "nt":
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def remove_tree(self, path):
        self.path(self.relative(path))
        for child in path.iterdir():
            self.path(self.relative(child))
            if child.is_dir():
                self.remove_tree(child)
            else:
                child.unlink()
        path.rmdir()

    def recover(self):
        directory = self.path("data/editor/transactions")
        if not directory.exists():
            return []
        recovered = []
        for transaction in sorted(directory.iterdir()):
            self.path(self.relative(transaction))
            if not transaction.is_dir():
                raise WorkspaceError("Unexpected transaction file")
            manifest = self.path(self.relative(transaction / "journal.json"))
            if not manifest.exists():
                self.remove_tree(transaction)  # No mutation occurs before the journal is durable.
                continue
            record = json.loads(manifest.read_text(encoding="utf-8"))
            if record["state"] != "committed":
                self._rollback(transaction, record)
                recovered.append(transaction.name)
            self.remove_tree(transaction)
        return recovered

    def _rollback(self, directory, record):
        # Refuse to overwrite edits made after an interrupted operation.
        for entry in record["entries"]:
            current = revision(self.read(entry["path"]))
            if current not in (entry["before"], entry["after"]):
                raise Conflict("Recovery found a newer external edit", path=entry["path"], actual_revision=current)
        for entry in reversed(record["entries"]):
            if entry["before"] is None:
                self.path(entry["path"]).unlink(missing_ok=True)
            else:
                backup = self.path(self.relative(directory / entry["backup"])).read_bytes()
                if revision(backup) != entry["before"]:
                    raise WorkspaceError("Corrupt transaction backup")
                self.atomic_write(entry["path"], backup)
        for name in reversed(record.get("directories", [])):
            path = self.path(name)
            if path.exists() and not any(path.iterdir()):
                path.rmdir()

    def commit(self, changes, *, expected=None):
        """Caller holds locked(); all writes/deletes, including sidecars, are journaled."""
        before = {name: self.read(name) for name in changes}
        for name, wanted in (expected or {}).items():
            actual = revision(self.read(name))
            if actual != wanted:
                raise Conflict("Revision conflict", path=name, expected_revision=wanted, actual_revision=actual)
        changes = {name: data for name, data in changes.items() if data != before[name]}
        if not changes:
            return None
        identifier = uuid.uuid4().hex
        directory = self.path("data/editor/transactions/" + identifier)
        self.mkdir(directory)
        entries, directories = [], set()
        for index, (name, data) in enumerate(changes.items()):
            target = self.path(name)
            for parent in target.parents:
                if parent == self.root or parent.exists():
                    break
                directories.add(self.relative(parent))
            backup = f"{index}.bak"
            if before[name] is not None:
                self.atomic_write(self.relative(directory / backup), before[name])
            entries.append({"path": name, "before": revision(before[name]), "after": revision(data), "backup": backup})
        record = {"state": "prepared", "entries": entries, "directories": sorted(directories, key=lambda p: (p.count('/'), p))}
        journal = self.relative(directory / "journal.json")
        self.atomic_write(journal, json_bytes(record))
        try:
            for entry in entries:
                if revision(self.read(entry["path"])) != entry["before"]:
                    raise Conflict("File changed during transaction", path=entry["path"])
            for name, data in changes.items():
                if data is None:
                    self.path(name).unlink(missing_ok=True)
                    self._sync_dir(self.path(name).parent)
                else:
                    self.atomic_write(name, data)
            record["state"] = "committed"
            self.atomic_write(journal, json_bytes(record))
        except Exception:
            self._rollback(directory, record)
            self.remove_tree(directory)
            raise
        self.remove_tree(directory)
        return identifier
