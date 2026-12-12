"""Offline deployment tests: no real SSH client, sockets, or server imports."""

import errno
import hashlib
import io
import json
from pathlib import Path
import posixpath
import stat
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from editor_app.deploy import CHUNK_SIZE, DeployError, DeployManager


PROJECT = "/srv/site"
ARTICLE = "articles/course/01-lesson.md"


def digest(value):
    return hashlib.sha256(value).hexdigest()


class FakeKey:
    def __init__(self, value=b"server-key"):
        self.value = value

    def get_name(self):
        return "ssh-ed25519"

    def asbytes(self):
        return self.value


class FakeFile(io.BytesIO):
    def __init__(self, sftp, path, mode):
        self.sftp, self.path, self.mode = sftp, path, mode
        if "r" in mode and path not in sftp.files:
            raise FileNotFoundError(errno.ENOENT, path)
        super().__init__(sftp.files.get(path, b"") if "r" in mode else b"")
        if "w" in mode:
            sftp.files[path] = b""
            sftp.modes.setdefault(path, stat.S_IFREG | 0o644)

    def read(self, size=-1):
        self.sftp.read_sizes.append((self.path, size))
        self.sftp.trigger("read", self.path)
        return super().read(size)

    def write(self, data):
        self.sftp.trigger("write", self.path)
        if self.sftp.corrupt and self.sftp.corrupt(self.path):
            data = data + b"corrupt"
        result = super().write(data)
        self.sftp.files[self.path] = self.getvalue()
        return result


class FakeSFTP:
    def __init__(self):
        self.files = {}
        self.modes = {"/": stat.S_IFDIR | 0o755}
        self.operations = []
        self.read_sizes = []
        self.hook = None
        self.corrupt = None
        self.closed = False
        self.mkdirs(PROJECT + "/articles")
        self.put(PROJECT + "/main.py", b"# server")

    def trigger(self, action, path):
        if self.hook:
            self.hook(action, path)

    def mkdirs(self, path, mode=0o755):
        if path not in self.modes:
            self.mkdirs(posixpath.dirname(path), mode)
            self.modes[path] = stat.S_IFDIR | mode

    def put(self, path, content, mode=0o644):
        self.mkdirs(posixpath.dirname(path))
        self.files[path] = content
        self.modes[path] = stat.S_IFREG | mode

    def lstat(self, path):
        if path not in self.modes:
            raise FileNotFoundError(errno.ENOENT, path)
        return SimpleNamespace(st_mode=self.modes[path], st_size=len(self.files.get(path, b"")))

    def open(self, path, mode="r"):
        if not stat.S_ISDIR(self.modes.get(posixpath.dirname(path), 0)):
            raise FileNotFoundError(errno.ENOENT, path)
        return FakeFile(self, path, mode)

    def mkdir(self, path, mode=0o755):
        if path in self.modes:
            raise FileExistsError(errno.EEXIST, path)
        self.modes[path] = stat.S_IFDIR | mode
        self.operations.append(("mkdir", path))

    def chmod(self, path, mode):
        self.modes[path] = stat.S_IFMT(self.modes[path]) | mode

    def posix_rename(self, source, target):
        self.trigger("rename", target)
        self.files[target] = self.files.pop(source)
        self.modes[target] = self.modes.pop(source)
        self.operations.append(("rename", target))
        self.trigger("renamed", target)

    def remove(self, path):
        self.trigger("remove", path)
        del self.files[path]
        del self.modes[path]
        self.operations.append(("remove", path))

    def listdir(self, directory):
        prefix = directory + "/"
        return sorted({p[len(prefix):].split("/")[0] for p in self.modes if p.startswith(prefix)})

    def get_channel(self):
        return SimpleNamespace(settimeout=lambda seconds: None)

    def close(self):
        self.closed = True


class FakeSSH:
    def __init__(self, sftp, key):
        self.sftp, self.key = sftp, key
        self.authenticated = False
        self.options = None
        self.closed = False

    def set_missing_host_key_policy(self, policy):
        self.policy = policy

    def connect(self, **kwargs):
        self.options = {k: v for k, v in kwargs.items() if k != "password"}
        self.policy.missing_host_key(self, kwargs["hostname"], self.key)
        self.authenticated = True

    def open_sftp(self):
        return self.sftp

    def close(self):
        self.closed = True


class SimulatedCrash(BaseException):
    pass


class DeployTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.sftp = FakeSFTP()
        self.key = FakeKey()
        self.clients = []
        self.manager = self.new_manager()
        self.profile = {"host": "host.test", "port": 2222, "login": "editor", "project": PROJECT,
                        "ignored_articles": []}
        self.manager.save_profile(self.profile)
        self.local(ARTICLE, b"# Saved lesson\n")

    def new_manager(self):
        def factory():
            client = FakeSSH(self.sftp, self.key)
            self.clients.append(client)
            return client
        manager = DeployManager(self.root, ssh_client_factory=factory,
                                paramiko_module=SimpleNamespace(MissingHostKeyPolicy=object))
        self.addCleanup(manager.close)
        return manager

    def local(self, path, content):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

    def connect(self, manager=None):
        manager = manager or self.manager
        result = manager.connect("very-secret-password")
        if result["state"] == "approval_required":
            result = manager.connect("very-secret-password", result["approval_token"])
        self.assertEqual(result["state"], "connected")
        return result

    def publish(self, plan=None, **kwargs):
        plan = plan or self.manager.plan([ARTICLE])
        return self.manager.start(plan["id"], confirm=True, background=False, **kwargs)

    def assert_code(self, code, callback):
        with self.assertRaises(DeployError) as caught:
            callback()
        self.assertEqual(caught.exception.code, code)

    def test_workspace_lock_rejects_second_manager_before_ssh_and_profile_write(self):
        self.connect()
        other = self.new_manager()
        clients = len(self.clients)
        self.assert_code("busy", lambda: other.connect("secret"))
        self.assertEqual(len(self.clients), clients)
        self.assertEqual(other.status()["error"]["code"], "busy")
        self.assert_code("busy", lambda: other.save_profile(dict(self.profile, login="other")))
        self.assertEqual(other.load_profile(), self.profile)
        other.close()
        self.assertEqual(self.publish()["state"], "completed")
        self.assert_code("busy", lambda: other.connect("secret"))
        self.manager.close()
        self.assertTrue((self.root / "data/editor/deploy.lock").is_file())
        self.connect(other)

    def test_workspace_lock_is_held_during_reconnect_and_recovery(self):
        plan = self.crash_after_first_replacement()
        other = self.new_manager()
        recover = self.manager._recover
        def locked_recovery():
            self.assertIsNotNone(self.manager._workspace_lock)
            with patch.object(other, "_recover") as unexpected_recovery:
                self.assert_code("busy", lambda: other.connect("secret"))
                unexpected_recovery.assert_not_called()
            return recover()
        with patch.object(self.manager, "_recover", side_effect=locked_recovery):
            self.assertEqual(self.connect()["recovered"], [plan["id"]])
            self.connect()
        self.assert_code("busy", lambda: other.connect("secret"))

    def test_workspace_lock_released_on_host_approval_and_dependency_error(self):
        self.assertEqual(self.manager.connect("secret")["state"], "approval_required")
        self.assertIsNone(self.manager._workspace_lock)
        missing = DeployManager(self.root, paramiko_module=None)
        self.addCleanup(missing.close)
        self.assert_code("missing_dependency", lambda: missing.connect("secret"))
        self.assertIsNone(missing._workspace_lock)
        self.connect(self.new_manager())

    def test_workspace_lock_released_on_connection_error(self):
        self.connect()
        self.manager.close()
        with patch.object(FakeSSH, "open_sftp", side_effect=OSError("connection lost")):
            self.assert_code("connection_failed", lambda: self.manager.connect("secret"))
        self.assertIsNone(self.manager._workspace_lock)
        self.connect(self.new_manager())

    def test_workspace_lock_released_on_terminal_publish_error(self):
        self.connect()
        plan = self.manager.plan([ARTICLE])
        self.local(ARTICLE, b"changed since preview")
        self.assertEqual(self.publish(plan)["state"], "failed")
        self.assertIsNone(self.manager._workspace_lock)
        self.assertIsNone(self.manager._sftp)
        self.connect(self.new_manager())

    def test_workspace_lock_released_after_failed_recovery(self):
        plan = self.crash_after_first_replacement()
        backup = plan["operations"][0]["backup"]
        self.sftp.files[backup] = b"corrupt backup"
        other = self.new_manager()
        self.assert_code("recovery_conflict", lambda: other.connect("secret"))
        self.assertIsNone(other._workspace_lock)
        self.sftp.files[backup] = b"original"
        self.assertEqual(self.connect()["recovered"], [plan["id"]])

    def test_workspace_lock_blocks_an_independent_process(self):
        self.connect()
        script = (
            "import sys\n"
            "from editor_app.deploy import DeployManager, DeployError\n"
            "manager = DeployManager(sys.argv[1], paramiko_module=None)\n"
            "try:\n"
            "    manager.connect('unused')\n"
            "except DeployError as error:\n"
            "    print(error.code)\n"
            "finally:\n"
            "    manager.close()\n"
        )
        def probe():
            result = subprocess.run([sys.executable, "-c", script, str(self.root)],
                                    cwd=Path(__file__).resolve().parents[1], capture_output=True,
                                    text=True, timeout=15,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout.strip()
        self.assertEqual(probe(), "busy")
        self.manager.close()
        self.assertEqual(probe(), "missing_dependency")
        self.connect()

    def test_workspace_lock_is_released_by_os_after_process_exit(self):
        script = (
            "import sys\n"
            "from editor_app.deploy import DeployManager\n"
            "manager = DeployManager(sys.argv[1], paramiko_module=None)\n"
            "manager._acquire_workspace_lock()\n"
            "print('locked', flush=True)\n"
            "sys.stdin.readline()\n"
        )
        process = subprocess.Popen([sys.executable, "-c", script, str(self.root)],
                                   cwd=Path(__file__).resolve().parents[1], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            self.assertEqual(process.stdout.readline().strip(), "locked")
            clients = len(self.clients)
            self.assert_code("busy", lambda: self.manager.connect("secret"))
            self.assertEqual(len(self.clients), clients)
            process.kill()
            process.communicate(timeout=15)
            self.connect()
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=15)

    def test_profile_drops_password_and_validates_linux_path(self):
        self.manager.save_profile(dict(self.profile, password="never-save-this", extra="drop"))
        self.assertEqual(self.manager.load_profile(), self.profile)
        saved = (self.root / "data/editor/deploy-profile.json").read_text()
        self.assertNotIn("password", saved)
        for path in ("relative", "/", "/srv/../etc", "C:\\site", "/srv/./site"):
            self.assert_code("invalid_profile", lambda p=path: self.manager.save_profile(dict(self.profile, project=p)))

    def test_profile_persists_exact_ignored_articles_and_defaults_empty(self):
        other = "articles/other/02-skip.md"
        result = self.manager.save_profile(dict(self.profile, ignored_articles=[other, ARTICLE, ARTICLE],
                                                 password="must-not-persist"))
        self.assertEqual(result["ignored_articles"], sorted([other, ARTICLE]))
        self.assertEqual(self.new_manager().load_profile(), result)
        stored = json.loads((self.root / "data/editor/deploy-profile.json").read_text())
        self.assertEqual(stored["ignored_articles"], sorted([other, ARTICLE]))
        self.assertNotIn("password", stored)
        legacy = {k: v for k, v in self.profile.items() if k != "ignored_articles"}
        self.assertEqual(self.manager.save_profile(legacy)["ignored_articles"], [])
        with patch("editor_app.deploy._read_json", return_value=legacy):
            self.assertEqual(self.manager.load_profile()["ignored_articles"], [])

    def test_ignored_articles_accepts_only_exact_category_article_paths(self):
        invalid = [None, ARTICLE, {}, [None], [1], ["articles/course"], ["articles/course/"],
                   ["articles/course/*.md"], ["articles/course/0?.md"], ["articles/course/[a].md"],
                   ["articles/course/files/file.md"], ["articles/course/category.txt"],
                   ["authors/a/profile.md"], ["learning-paths/path.md"], ["announcement.md"],
                   ["articles/../secret.md"], ["articles/course/lesson.MD"], ["articles/course/.md"]]
        for value in invalid:
            self.assert_code("invalid_profile", lambda v=value: self.manager.save_profile(dict(self.profile, ignored_articles=v)))

    def test_ignored_selection_and_changed_article_are_never_read_or_planned(self):
        self.manager.save_profile(dict(self.profile, ignored_articles=[ARTICLE]))
        self.connect()
        included = "articles/course/02-include.md"
        self.local(included, b"# Included")
        self.local("articles/course/category.txt", b"Course")
        (self.root / ARTICLE).unlink()
        self.sftp.put(PROJECT + "/" + ARTICLE, b"keep remote")
        plan = self.manager.plan([ARTICLE, included], changed_files=[ARTICLE])
        self.assertEqual(plan["ignored_articles"], [ARTICLE])
        self.assertEqual(plan["skipped"], [ARTICLE])
        self.assertEqual(set(plan["changed"]), {included, "articles/course/category.txt"})
        self.assertEqual({w["source"] for w in plan["warnings"]}, {"selected_articles", "changed_files"})
        self.assertFalse(any(path == PROJECT + "/" + ARTICLE for path, _ in self.sftp.read_sizes))
        self.assertEqual(self.publish(plan)["state"], "completed")
        self.assertEqual(self.sftp.files[PROJECT + "/" + ARTICLE], b"keep remote")

    def test_ignored_dependencies_do_not_include_private_assets_but_shared_assets_remain(self):
        self.manager.save_profile(dict(self.profile, ignored_articles=[ARTICLE]))
        self.connect()
        included = "articles/course/02-include.md"
        shared = "articles/course/images/shared.png"
        self.local(ARTICLE, b"# Ignored\n![private](images/private.png)\n![shared](images/shared.png)")
        self.local(included, b"# Included\n[ignored](01-lesson.md)\n![shared](images/shared.png)")
        self.local(shared, b"shared")
        plan = self.manager.plan([ARTICLE, included])
        self.assertEqual(set(plan["changed"]), {included, shared})
        self.assertEqual(plan["skipped"], [ARTICLE])
        self.assertTrue(any(w["source"] == "dependency" and w["path"] == ARTICLE for w in plan["warnings"]))
        self.assertEqual(self.publish(plan)["state"], "completed")
        self.assertEqual(self.sftp.files[PROJECT + "/" + shared], b"shared")

    def test_missing_ignored_article_reference_is_skipped_without_dependency_error(self):
        missing = "articles/course/missing.md"
        self.manager.save_profile(dict(self.profile, ignored_articles=[missing]))
        self.connect()
        self.local(ARTICLE, b"# Lesson\n[ignored](missing.md) [ignored route](/course/missing)")
        plan = self.manager.plan([ARTICLE])
        self.assertEqual(plan["changed"], [ARTICLE])
        self.assertEqual(plan["skipped"], [missing])
        self.assertTrue(any(w["path"] == missing for w in plan["warnings"]))

    def test_event_related_ignored_article_is_skipped_with_identifying_warning(self):
        self.manager.save_profile(dict(self.profile, ignored_articles=[ARTICLE]))
        self.connect()
        old, new = "articles/course/old.md", "articles/course/new.md"
        route = "learning-paths/route.md"
        self.sftp.put(PROJECT + "/" + old, b"old")
        self.sftp.put(PROJECT + "/" + ARTICLE, b"unchanged remote article")
        self.local(new, b"# New")
        self.local(route, b"[step](/course/new)")
        event = self.manager.record_event("rename", old, destination=new, related_files=[ARTICLE, route])
        plan = self.manager.plan([ARTICLE], changed_files=[ARTICLE], deletion_event_ids=[event["id"]])
        self.assertEqual(set(plan["changed"]), {old, new, route})
        self.assertEqual(plan["skipped"], [ARTICLE])
        self.assertTrue(any(w.get("event_id") == event["id"] and w.get("path") == ARTICLE and
                            w["source"] == "event_related" for w in plan["warnings"]))
        self.assertEqual(self.publish(plan, overwrite_conflicts=[old])["state"], "completed")
        self.assertEqual(self.sftp.files[PROJECT + "/" + ARTICLE], b"unchanged remote article")

    def test_ignored_old_article_blocks_delete_event_and_does_not_consume_it(self):
        old = "articles/course/old.md"
        route = "learning-paths/route.md"
        self.manager.save_profile(dict(self.profile, ignored_articles=[old]))
        self.connect()
        self.sftp.put(PROJECT + "/" + old, b"keep remote")
        self.local(route, b"# Rewritten route")
        event = self.manager.record_event("delete", old, related_files=[route])
        plan = self.manager.plan([], deletion_event_ids=[event["id"]])
        self.assertEqual(plan["operations"], [])
        self.assertEqual(plan["event_ids"], [])
        self.assertEqual(set(plan["skipped"]), {old, route})
        self.assertTrue(any(w["code"] == "ignored_event" and w["event_id"] == event["id"] for w in plan["warnings"]))
        messages = {warning["code"]: warning["message"] for warning in plan["warnings"]}
        self.assertEqual(messages["ignored_article"], "\u0421\u0442\u0430\u0442\u044c\u044f \u0438\u0441\u043a\u043b\u044e\u0447\u0435\u043d\u0430 \u0438\u0437 \u043f\u0443\u0431\u043b\u0438\u043a\u0430\u0446\u0438\u0438 \u0432 \u043d\u0430\u0441\u0442\u0440\u043e\u0439\u043a\u0430\u0445 \u043f\u0440\u043e\u0444\u0438\u043b\u044f.")
        self.assertEqual(messages["ignored_event"], "\u041e\u043f\u0435\u0440\u0430\u0446\u0438\u044f \u043f\u0440\u043e\u043f\u0443\u0449\u0435\u043d\u0430: \u0438\u0441\u0445\u043e\u0434\u043d\u0430\u044f \u0438\u043b\u0438 \u0446\u0435\u043b\u0435\u0432\u0430\u044f \u0441\u0442\u0430\u0442\u044c\u044f \u0438\u0441\u043a\u043b\u044e\u0447\u0435\u043d\u0430 \u0438\u0437 \u043f\u0443\u0431\u043b\u0438\u043a\u0430\u0446\u0438\u0438. \u041d\u043e\u0432\u044b\u0439 \u0444\u0430\u0439\u043b \u0438 \u0441\u0432\u044f\u0437\u0430\u043d\u043d\u044b\u0435 \u0438\u0437\u043c\u0435\u043d\u0435\u043d\u0438\u044f \u043d\u0435 \u0434\u043e\u0431\u0430\u0432\u043b\u0435\u043d\u044b \u0430\u0432\u0442\u043e\u043c\u0430\u0442\u0438\u0447\u0435\u0441\u043a\u0438.")
        self.assertEqual(self.publish(plan)["state"], "completed")
        self.assertEqual(self.sftp.files[PROJECT + "/" + old], b"keep remote")
        self.assertEqual(self.manager.plan([], deletion_event_ids=[event["id"]])["event_ids"], [])
        self.manager.save_profile(self.profile)
        self.connect()
        self.assertEqual(self.manager.plan([], deletion_event_ids=[event["id"]])["event_ids"], [event["id"]])

    def test_ignored_rename_source_or_destination_skips_entire_automatic_event_package(self):
        old, new = "articles/course/old.md", "articles/course/new.md"
        route = "learning-paths/route.md"
        self.local(new, b"# New")
        self.local(route, b"[new](/course/new)")
        self.sftp.put(PROJECT + "/" + old, b"keep old")
        event = self.manager.record_event("rename", old, destination=new, related_files=[ARTICLE, route])
        for ignored in (old, new):
            self.manager.save_profile(dict(self.profile, ignored_articles=[ignored]))
            self.connect()
            plan = self.manager.plan([], deletion_event_ids=[event["id"]])
            self.assertEqual(plan["operations"], [])
            self.assertEqual(plan["event_ids"], [])
            self.assertEqual(set(plan["skipped"]), {old, new, ARTICLE, route})
            warning = next(w for w in plan["warnings"] if w["code"] == "ignored_event")
            self.assertEqual(set(warning["related_files"]), {ARTICLE, route})
            self.assertEqual(warning["ignored_articles"], [ignored])
            self.assertEqual(self.publish(plan)["state"], "completed")
            self.assertEqual(self.sftp.files[PROJECT + "/" + old], b"keep old")
            self.assertNotIn(PROJECT + "/" + new, self.sftp.files)

    def test_exclusion_changes_preserve_target_identity_and_conflict_baseline(self):
        self.connect()
        self.publish()
        original_identity = self.manager._identity()
        original_ledger = self.manager._ledger_path()
        self.manager.save_profile(dict(self.profile, ignored_articles=["articles/other/skip.md"]))
        self.connect()
        self.assertEqual(self.manager._identity(), original_identity)
        self.assertEqual(self.manager._ledger_path(), original_ledger)
        self.local(ARTICLE, b"# Later local edit")
        self.assertEqual(self.manager.plan([ARTICLE])["conflicts"], [])

    def test_missing_dependency_is_optional_and_clear(self):
        manager = DeployManager(self.root, paramiko_module=None)
        self.assert_code("missing_dependency", lambda: manager.connect("secret"))
        self.assertEqual(manager.load_profile(), self.profile)
        with patch("editor_app.deploy.importlib.import_module", side_effect=ImportError):
            self.assert_code("missing_dependency", lambda: DeployManager(self.root).connect("secret"))

    def test_first_host_key_requires_explicit_approval_before_authentication(self):
        result = self.manager.connect("secret")
        self.assertEqual(result["state"], "approval_required")
        self.assertTrue(result["fingerprint"].startswith("SHA256:"))
        self.assertFalse(self.clients[-1].authenticated)
        self.assertFalse((self.root / "data/editor/deploy-host-keys.json").exists())
        self.assert_code("invalid_approval", lambda: self.manager.connect("secret", "bogus"))
        self.manager.connect("secret", result["approval_token"])
        self.assertTrue(self.clients[-1].authenticated)
        self.assertFalse(self.clients[-1].options["look_for_keys"])
        self.assertFalse(self.clients[-1].options["allow_agent"])
        self.assertEqual(self.manager.connect("secret")["state"], "connected")

    def test_changed_key_rejected_even_with_previously_approved_token(self):
        first = self.manager.connect("secret")
        self.manager.connect("secret", first["approval_token"])
        self.key = FakeKey(b"impostor")
        self.assert_code("host_key_changed", lambda: self.manager.connect("secret", first["approval_token"]))
        self.assertFalse(self.clients[-1].authenticated)

    def test_approval_bound_to_key_and_expires(self):
        first = self.manager.connect("secret")
        self.key = FakeKey(b"changed-before-approval")
        self.assert_code("invalid_approval", lambda: self.manager.connect("secret", first["approval_token"]))
        self.key = FakeKey()
        self.manager._pending_key["expires"] = 0
        self.assert_code("invalid_approval", lambda: self.manager.connect("secret", first["approval_token"]))

    def test_project_requires_main_and_articles(self):
        del self.sftp.files[PROJECT + "/main.py"]
        del self.sftp.modes[PROJECT + "/main.py"]
        first = self.manager.connect("secret")
        self.assert_code("invalid_project", lambda: self.manager.connect("secret", first["approval_token"]))

    def test_missing_articles_directory_rejected(self):
        del self.sftp.modes[PROJECT + "/articles"]
        first = self.manager.connect("secret")
        self.assert_code("invalid_project", lambda: self.manager.connect("secret", first["approval_token"]))

    def test_plan_includes_only_saved_dependencies_and_explicit_cross_references(self):
        self.connect()
        self.local(ARTICLE, b'<!-- authors: alex -->\n<!-- editors: dana -->\n# Lesson\n'
                   b'![x][pic]\n[pic]: /course/images/one.png\n'
                   b'[file](files/two.pdf)\n<img src="media/three.jpg">\n'
                   b'[other](/course/unselected)\n')
        self.local("articles/course/category.txt", b"Course")
        self.local("articles/course/description.txt", b"Description")
        self.local("articles/course/sections.txt", b"00-99: All")
        self.local("articles/course/images/one.png", b"one")
        self.local("articles/course/files/two.pdf", b"two")
        self.local("articles/course/media/three.jpg", b"three")
        self.local("articles/course/unselected.md", b"Do not publish")
        self.local("articles/course/images/unused.png", b"unused")
        self.local("authors/alex/profile.md", b"# Alex")
        self.local("authors/alex/photo.png", b"photo")
        self.local("authors/dana/profile.md", b"# Dana")
        self.local("learning-paths/course.md", b"# Path\n[step](/course/01-lesson)")
        self.local("announcement.md", b"Announcement")
        plan = self.manager.plan([ARTICLE], changed_files=["learning-paths/course.md", "announcement.md"])
        expected = {ARTICLE, "articles/course/category.txt", "articles/course/description.txt",
                    "articles/course/sections.txt", "articles/course/images/one.png",
                    "articles/course/files/two.pdf", "articles/course/media/three.jpg",
                    "authors/alex/profile.md", "authors/alex/photo.png", "authors/dana/profile.md",
                    "learning-paths/course.md", "announcement.md"}
        self.assertEqual(set(plan["changed"]), expected)
        self.assertEqual(plan["conflicts"], [])
        self.assertEqual(self.sftp.operations, [])
        json.dumps(plan)

    def test_allowlist_blocks_state_code_hidden_and_traversal(self):
        self.connect()
        for path in ("main.py", ".env", "data/editor/password", "static/x.png", "articles/../.env",
                     "articles/.env", "articles/course/.git/config", "authors/a/data/x", "articles/a/files/x.py",
                     "/articles/a.md", "articles\\a.md", "articles/a//b.md", "articles/a/NUL.txt",
                     "articles/a/image.png ", "articles/a/b./file.md"):
            self.assert_code("unsafe_path", lambda p=path: self.manager.plan([], changed_files=[p]))
            self.assert_code("unsafe_path", lambda p=path: self.manager.record_event("delete", p))

    def test_encoded_dependency_escape_rejected(self):
        self.connect()
        self.local(ARTICLE, b"# Lesson\n[secret](../../../%2eenv)")
        self.assert_code("unsafe_path", lambda: self.manager.plan([ARTICLE]))

    def test_remote_symlink_parent_and_file_rejected(self):
        self.connect()
        self.sftp.modes[PROJECT + "/articles/course"] = stat.S_IFLNK | 0o777
        self.assert_code("unsafe_remote", lambda: self.manager.plan([ARTICLE]))

    def test_local_symlink_rejected_without_reading_target(self):
        self.connect()
        original = Path.is_symlink
        with patch.object(Path, "is_symlink", lambda p: p.name == "course" or original(p)):
            self.assert_code("unsafe_path", lambda: self.manager.plan([ARTICLE]))

    def test_same_site_navigation_and_comma_in_asset_name(self):
        self.connect()
        self.local(ARTICLE, b"# Lesson\n[tool](/research/motor-pwm) [home](/)\n![x](images/a,b.png)")
        self.local("articles/course/images/a,b.png", b"image")
        plan = self.manager.plan([ARTICLE])
        self.assertEqual(set(plan["changed"]), {ARTICLE, "articles/course/images/a,b.png"})
        self.sftp.modes[PROJECT + "/articles/course"] = stat.S_IFDIR | 0o755
        self.sftp.modes[PROJECT + "/" + ARTICLE] = stat.S_IFLNK | 0o777
        self.assert_code("unsafe_remote", lambda: self.manager.plan([ARTICLE]))

    def test_streams_remote_hash_and_preview_is_detached(self):
        self.connect()
        payload = b"x" * (CHUNK_SIZE * 3 + 17)
        self.local(ARTICLE, payload)
        self.sftp.put(PROJECT + "/" + ARTICLE, payload)
        plan = self.manager.plan([ARTICLE])
        self.assertEqual(plan["unchanged"], [ARTICLE])
        reads = [size for path, size in self.sftp.read_sizes if path == PROJECT + "/" + ARTICLE]
        self.assertTrue(reads)
        self.assertEqual(set(reads), {CHUNK_SIZE})
        plan["operations"][0]["destination"] = "/etc/passwd"
        self.assertEqual(self.publish(plan)["state"], "completed")
        self.assertNotIn("/etc/passwd", self.sftp.files)

    def test_existing_unknown_difference_is_explicit_conflict_and_backed_up(self):
        self.connect()
        self.sftp.put(PROJECT + "/" + ARTICLE, b"old", 0o640)
        plan = self.manager.plan([ARTICLE])
        self.assertEqual(plan["conflicts"], [ARTICLE])
        self.assertEqual(plan["operations"][0]["conflict"], "untracked_remote")
        self.assert_code("confirmation_required", lambda: self.manager.start(plan["id"]))
        self.assert_code("conflicts", lambda: self.publish(plan))
        self.assertEqual(self.publish(plan, overwrite_conflicts=[ARTICLE])["state"], "completed")
        operation = plan["operations"][0]
        self.assertEqual(self.sftp.files[operation["backup"]], b"old")
        self.assertEqual(stat.S_IMODE(self.sftp.modes[operation["destination"]]), 0o640)
        self.assertEqual(stat.S_IMODE(self.sftp.modes[operation["backup"]]), 0o640)

    def test_baseline_detects_external_edit_and_remote_delete(self):
        self.connect()
        self.assertEqual(self.publish()["state"], "completed")
        self.local(ARTICLE, b"# Local revision")
        self.assertEqual(self.manager.plan([ARTICLE])["conflicts"], [])
        self.sftp.put(PROJECT + "/" + ARTICLE, b"External edit")
        plan = self.manager.plan([ARTICLE])
        self.assertEqual(plan["operations"][0]["conflict"], "remote_changed")
        self.sftp.remove(PROJECT + "/" + ARTICLE)
        plan = self.manager.plan([ARTICLE])
        self.assertEqual(plan["operations"][0]["conflict"], "remote_deleted")

    def test_stale_local_and_remote_preview_fail_before_content_mutation(self):
        self.connect()
        plan = self.manager.plan([ARTICLE])
        self.local(ARTICLE, b"changed after preview")
        result = self.publish(plan)
        self.assertEqual(result["error"]["code"], "stale_plan")
        self.assertNotIn(PROJECT + "/" + ARTICLE, self.sftp.files)
        self.connect()
        plan = self.manager.plan([ARTICLE])
        self.sftp.put(PROJECT + "/" + ARTICLE, b"remote after preview")
        result = self.publish(plan)
        self.assertEqual(result["error"]["code"], "stale_plan")
        self.assertEqual(self.sftp.files[PROJECT + "/" + ARTICLE], b"remote after preview")

    def test_assets_then_documents_then_only_event_deletions_and_modes(self):
        self.connect()
        self.local(ARTICLE, b"# Lesson\n![image](images/one.png)")
        self.local("articles/course/images/one.png", b"image")
        old = "articles/course/old.md"
        orphan = "articles/course/server-only.md"
        self.sftp.put(PROJECT + "/" + old, b"delete me")
        self.sftp.put(PROJECT + "/" + orphan, b"keep me")
        event = self.manager.record_event("delete", old)
        plan = self.manager.plan([ARTICLE], deletion_event_ids=[event["id"]])
        result = self.publish(plan, overwrite_conflicts=[old])
        self.assertEqual(result["state"], "completed")
        content = [(action, path) for action, path in self.sftp.operations
                   if action != "mkdir" and path.startswith(PROJECT + "/articles/")
                   and ".editor-deploy-" not in path]
        self.assertEqual(content, [("rename", PROJECT + "/articles/course/images/one.png"),
                                   ("rename", PROJECT + "/" + ARTICLE), ("remove", PROJECT + "/" + old)])
        self.assertEqual(self.sftp.files[PROJECT + "/" + orphan], b"keep me")
        self.assertEqual(stat.S_IMODE(self.sftp.modes[PROJECT + "/" + ARTICLE]), 0o644)
        self.assertEqual(stat.S_IMODE(self.sftp.modes[PROJECT + "/articles/course/images"]), 0o755)
        self.assert_code("invalid_event", lambda: self.manager.plan([], deletion_event_ids=[event["id"]]))
        self.assertEqual(self.manager.plan([])["changed"], [])

    def test_rename_event_includes_destination_and_rewritten_cross_reference(self):
        self.connect()
        old = "articles/course/old.md"
        self.sftp.put(PROJECT + "/" + old, b"old")
        self.local("learning-paths/route.md", b"[new](/course/01-lesson)")
        event = self.manager.record_event("rename", old, destination=ARTICLE,
                                          related_files=["learning-paths/route.md"])
        self.manager.close()
        manager = self.new_manager()
        self.connect(manager)
        plan = manager.plan([], deletion_event_ids=[event["id"]])
        self.assertEqual(set(plan["changed"]), {old, ARTICLE, "learning-paths/route.md"})
        self.local(old, b"recreated")
        self.assert_code("invalid_event", lambda: manager.plan([], deletion_event_ids=[event["id"]]))

    def test_corrupt_stage_never_replaces_content(self):
        self.connect()
        self.sftp.put(PROJECT + "/" + ARTICLE, b"original")
        plan = self.manager.plan([ARTICLE])
        self.sftp.corrupt = lambda path: ".editor-deploy-" in path
        result = self.publish(plan, overwrite_conflicts=[ARTICLE])
        self.assertEqual(result["error"]["code"], "hash_mismatch")
        self.assertEqual(self.sftp.files[PROJECT + "/" + ARTICLE], b"original")
        self.assertFalse(any(".editor-deploy-" in p for p in self.sftp.files))

    def test_stage_tampering_after_initial_verification_is_detected(self):
        self.connect()
        plan = self.manager.plan([ARTICLE])
        op = plan["operations"][0]
        original_journal = self.manager._journal
        def journal(run):
            original_journal(run)
            if run["operations"][0]["state"] == "applying":
                self.sftp.files[op["stage"]] = b"tampered"
        with patch.object(self.manager, "_journal", side_effect=journal):
            result = self.publish(plan)
        self.assertEqual(result["error"]["code"], "hash_mismatch")
        self.assertNotIn(op["destination"], self.sftp.files)

    def test_atomic_rename_extension_required_without_unlink_fallback(self):
        self.connect()
        self.sftp.put(PROJECT + "/" + ARTICLE, b"original")
        plan = self.manager.plan([ARTICLE])
        with patch.object(self.sftp, "posix_rename", side_effect=OSError(errno.EOPNOTSUPP, "unsupported")):
            result = self.publish(plan, overwrite_conflicts=[ARTICLE])
        self.assertEqual(result["error"]["code"], "atomic_rename_required")
        self.assertEqual(self.sftp.files[PROJECT + "/" + ARTICLE], b"original")
        self.assertFalse(any(action == "remove" for action, path in self.sftp.operations))

    def test_paramiko_style_unsupported_rename_has_clear_error(self):
        self.connect()
        plan = self.manager.plan([ARTICLE])
        with patch.object(self.sftp, "posix_rename", side_effect=OSError("Operation unsupported")):
            result = self.publish(plan)
        self.assertEqual(result["error"]["code"], "atomic_rename_required")

    def test_cancel_during_staging_is_polled_and_rolls_back(self):
        self.connect()
        self.local(ARTICLE, b"x" * (CHUNK_SIZE * 3))
        def hook(action, path):
            if action == "write" and ".editor-deploy-" in path:
                self.manager.cancel()
        self.sftp.hook = hook
        result = self.publish()
        self.assertEqual(result["state"], "cancelled")
        self.assertNotIn(PROJECT + "/" + ARTICLE, self.sftp.files)
        self.assertFalse(any(".editor-deploy-" in p for p in self.sftp.files))

    def test_failure_after_asset_publish_restores_original_and_modes(self):
        self.connect()
        asset = "articles/course/images/one.png"
        self.local(ARTICLE, b"# Lesson\n![image](images/one.png)")
        self.local(asset, b"new image")
        self.sftp.put(PROJECT + "/" + asset, b"original image", 0o600)
        plan = self.manager.plan([ARTICLE])
        def hook(action, path):
            if action == "rename" and path == PROJECT + "/" + ARTICLE:
                raise OSError("password must never escape: very-secret-password")
        self.sftp.hook = hook
        result = self.publish(plan, overwrite_conflicts=[asset])
        self.assertEqual(result["state"], "failed")
        self.assertIsNone(result["error"]["recovery"])
        self.assertEqual(self.sftp.files[PROJECT + "/" + asset], b"original image")
        self.assertEqual(stat.S_IMODE(self.sftp.modes[PROJECT + "/" + asset]), 0o600)
        self.assertNotIn("very-secret-password", json.dumps(result))

    def crash_after_first_replacement(self):
        self.connect()
        self.sftp.put(PROJECT + "/" + ARTICLE, b"original", 0o640)
        plan = self.manager.plan([ARTICLE])
        def hook(action, path):
            if action == "renamed" and path == PROJECT + "/" + ARTICLE:
                raise SimulatedCrash()
        self.sftp.hook = hook
        with self.assertRaises(SimulatedCrash):
            self.publish(plan, overwrite_conflicts=[ARTICLE])
        self.sftp.hook = None
        return plan

    def test_new_manager_recovers_crash_using_remote_journal(self):
        plan = self.crash_after_first_replacement()
        self.assertNotEqual(self.sftp.files[PROJECT + "/" + ARTICLE], b"original")
        for path in (self.root / "data/editor").glob("deploy-journal-*.json"):
            path.unlink()
        manager = self.new_manager()
        result = self.connect(manager)
        self.assertEqual(result["recovered"], [plan["id"]])
        self.assertEqual(self.sftp.files[PROJECT + "/" + ARTICLE], b"original")
        self.assertEqual(stat.S_IMODE(self.sftp.modes[PROJECT + "/" + ARTICLE]), 0o640)
        self.assertEqual(self.connect(manager)["recovered"], [])

    def test_legacy_journal_recovers_after_exclusion_preferences_change(self):
        plan = self.crash_after_first_replacement()
        journal = PROJECT + "/data/editor-deploy/" + plan["id"] + "/journal.json"
        run = json.loads(self.sftp.files[journal])
        run["profile"].pop("ignored_articles")
        self.sftp.files[journal] = json.dumps(run).encode()
        self.manager.save_profile(dict(self.profile, ignored_articles=["articles/other/skip.md"]))
        manager = self.new_manager()
        self.assertEqual(self.connect(manager)["recovered"], [plan["id"]])
        self.assertEqual(self.sftp.files[PROJECT + "/" + ARTICLE], b"original")

    def test_legacy_committed_journal_preserves_baseline_with_new_profile_field(self):
        self.connect()
        plan = self.manager.plan([ARTICLE])
        self.publish(plan)
        journal = PROJECT + "/data/editor-deploy/" + plan["id"] + "/journal.json"
        run = json.loads(self.sftp.files[journal])
        run["profile"].pop("ignored_articles")
        self.sftp.files[journal] = json.dumps(run).encode()
        self.manager._ledger_path().unlink()
        self.manager.save_profile(dict(self.profile, ignored_articles=["articles/other/skip.md"]))
        manager = self.new_manager()
        self.connect(manager)
        self.local(ARTICLE, b"# Later local edit")
        self.assertEqual(manager.plan([ARTICLE])["conflicts"], [])

    def test_recovery_removes_only_newly_created_content_after_crash(self):
        self.connect()
        plan = self.manager.plan([ARTICLE])
        def hook(action, path):
            if action == "renamed" and path == PROJECT + "/" + ARTICLE:
                raise SimulatedCrash()
        self.sftp.hook = hook
        with self.assertRaises(SimulatedCrash):
            self.publish(plan)
        self.sftp.hook = None
        self.connect(self.new_manager())
        self.assertNotIn(PROJECT + "/" + ARTICLE, self.sftp.files)

    def test_recovery_restores_explicit_deleted_file(self):
        self.connect()
        old = "articles/course/old.md"
        self.sftp.put(PROJECT + "/" + old, b"original", 0o600)
        event = self.manager.record_event("delete", old)
        plan = self.manager.plan([], deletion_event_ids=[event["id"]])
        original_remove = self.sftp.remove
        def remove(path):
            original_remove(path)
            if path == PROJECT + "/" + old:
                raise SimulatedCrash()
        with patch.object(self.sftp, "remove", side_effect=remove):
            with self.assertRaises(SimulatedCrash):
                self.publish(plan, overwrite_conflicts=[old])
        self.connect(self.new_manager())
        self.assertEqual(self.sftp.files[PROJECT + "/" + old], b"original")
        self.assertEqual(stat.S_IMODE(self.sftp.modes[PROJECT + "/" + old]), 0o600)

    def test_recovery_backup_tampering_does_not_destroy_published_content(self):
        plan = self.crash_after_first_replacement()
        operation = plan["operations"][0]
        published = self.sftp.files[operation["destination"]]
        self.sftp.files[operation["backup"]] = b"corrupt backup"
        manager = self.new_manager()
        self.assert_code("recovery_conflict", lambda: manager.connect("secret"))
        self.assertEqual(self.sftp.files[operation["destination"]], published)

    def test_recovery_journal_cannot_redirect_writes_outside_allowlist(self):
        plan = self.crash_after_first_replacement()
        path = PROJECT + "/data/editor-deploy/" + plan["id"] + "/journal.json"
        run = json.loads(self.sftp.files[path])
        run["operations"][0]["destination"] = "/etc/passwd"
        self.sftp.files[path] = json.dumps(run).encode()
        manager = self.new_manager()
        self.assert_code("invalid_journal", lambda: manager.connect("secret"))
        self.assertNotIn("/etc/passwd", self.sftp.files)

    def test_committed_journals_rebuild_baseline_in_chronological_order(self):
        self.connect()
        self.publish()
        self.local(ARTICLE, b"# Second revision")
        self.publish()
        self.manager._ledger_path().unlink()
        self.manager.close()
        manager = self.new_manager()
        self.connect(manager)
        self.local(ARTICLE, b"# Third revision")
        self.assertEqual(manager.plan([ARTICLE])["conflicts"], [])

    def test_recovery_does_not_overwrite_later_remote_edit(self):
        self.crash_after_first_replacement()
        self.sftp.put(PROJECT + "/" + ARTICLE, b"later external edit")
        manager = self.new_manager()
        self.assert_code("recovery_conflict", lambda: manager.connect("secret"))
        self.assertEqual(self.sftp.files[PROJECT + "/" + ARTICLE], b"later external edit")
        self.assert_code("not_connected", lambda: manager.plan([ARTICLE]))

    def test_background_progress_busy_and_cancel(self):
        self.connect()
        entered, release = threading.Event(), threading.Event()
        def hook(action, path):
            if action == "write" and ".editor-deploy-" in path:
                entered.set()
                release.wait(timeout=5)
        self.sftp.hook = hook
        plan = self.manager.plan([ARTICLE])
        self.manager.start(plan["id"], confirm=True)
        try:
            self.assertTrue(entered.wait(timeout=5))
            status = self.manager.status()
            self.assertEqual(status["state"], "running")
            self.assertEqual(status["phase"], "staging")
            self.assert_code("busy", lambda: self.manager.plan([ARTICLE]))
            self.assert_code("busy", self.manager.close)
            self.manager.cancel()
        finally:
            release.set()
            self.manager._thread.join(timeout=5)
        self.assertFalse(self.manager._thread.is_alive())
        self.assertEqual(self.manager.status()["state"], "cancelled")
        self.assertIsNone(self.manager._workspace_lock)

    def test_committed_remote_journal_finalizes_baseline_after_local_failure(self):
        self.connect()
        plan = self.manager.plan([ARTICLE])
        with patch.object(self.manager, "_finalize", side_effect=OSError("disk full")):
            result = self.publish(plan)
        self.assertEqual(result["state"], "failed")
        manager = self.new_manager()
        self.connect(manager)
        self.local(ARTICLE, b"new local edit")
        self.assertEqual(manager.plan([ARTICLE])["conflicts"], [])

    def test_no_password_persisted_in_any_local_or_remote_state(self):
        self.connect()
        self.publish()
        for path in (self.root / "data/editor").glob("*.json"):
            self.assertNotIn("very-secret-password", path.read_text())
        for path, content in self.sftp.files.items():
            self.assertNotIn(b"very-secret-password", content, path)


if __name__ == "__main__":
    unittest.main()
