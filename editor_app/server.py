"""Loopback HTTP boundary for the local authoring application."""
from datetime import date
import base64
import hashlib
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import mimetypes
from pathlib import Path, PurePosixPath
import re
import secrets
import socket
import threading
from urllib.parse import parse_qs, quote, unquote, urlsplit
import urllib.request

import knowledge
import main
from .workspace import Workspace, Conflict, WorkspaceError
from . import links
from .deploy import DeployManager, DeployError
from .booba import BoobaManager

ASSETS = Path(__file__).resolve().parent / "static"
MAX_JSON = 24 * 1024 * 1024


def encoded(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


class EditorApplication:
    def __init__(self, root):
        self.workspace = Workspace(root)
        self.root = self.workspace.root
        self.token = secrets.token_urlsafe(32)
        self.nonce = secrets.token_urlsafe(24)
        self.deploy = DeployManager(self.root)
        self.booba = BoobaManager(self.root, workspace=self.workspace)
        self._jobs = {}
        self._jobs_lock = threading.Lock()
        self._publication_lock = threading.Lock()

    def close(self):
        self.deploy.close()

    def settings(self, values=None):
        path = "data/editor/settings.json"
        current = {"public_url": "https://vdn.robo548.ru", "shortcuts": {}}
        file = self.workspace.safe_path(path)
        if file.is_file():
            current.update(json.loads(file.read_text(encoding="utf-8")))
        if values is not None:
            public = values.get("public_url", current["public_url"])
            if urlsplit(public).scheme not in ("http", "https") or not urlsplit(public).netloc:
                raise WorkspaceError("Укажите полный HTTP(S)-адрес сайта")
            shortcuts = values.get("shortcuts", current.get("shortcuts", {}))
            if not isinstance(shortcuts, dict) or len(shortcuts) > 60 or any(not isinstance(k, str) or not isinstance(v, str) or len(v) > 100 for k, v in shortcuts.items()):
                raise WorkspaceError("Неверные сочетания клавиш")
            current.update(public_url=public.rstrip("/"), shortcuts=shortcuts)
            with self.workspace._edit():
                self.workspace._storage.commit({path: encoded(current)})
        return current

    def background(self, action, callback):
        identifier = secrets.token_hex(12)
        with self._jobs_lock:
            self._jobs[identifier] = {"id": identifier, "action": action, "state": "running"}
        def run():
            try:
                result = callback()
                status = {"id": identifier, "action": action, "state": "done", "result": result}
            except Exception as error:
                status = {"id": identifier, "action": action, "state": "failed", "error": str(error), "code": getattr(error, "code", type(error).__name__)}
            with self._jobs_lock:
                self._jobs[identifier] = status
                for key in list(self._jobs)[:-40]:
                    if self._jobs[key]["state"] != "running":
                        del self._jobs[key]
        threading.Thread(target=run, daemon=True).start()
        return {"job": identifier}

    def _record(self, result, old=None, action="save"):
        changes = result.get("changed_files", result.get("changed", [])) if isinstance(result, dict) else []
        path = result.get("path", old) if isinstance(result, dict) else old
        changes = [name for name in changes if not name.startswith("data/")]
        if path and path not in changes:
            changes.append(path)
        self.pending_publication(changes)
        if action in ("rename", "move", "trash") and old:
            self.deploy.record_event("delete" if action == "trash" else "rename", old,
                                     destination=path if action != "trash" else None, related_files=[name for name in changes if name != old])
        return result

    def pending_publication(self, add=(), remove=()):
        name = "data/editor/pending-publication.json"
        with self._publication_lock, self.workspace._edit():
            path = self.workspace.safe_path(name)
            current = set(json.loads(path.read_text(encoding="utf-8"))) if path.is_file() else set()
            current.difference_update(remove)
            current.update(add)
            if add or remove:
                self.workspace._storage.commit({name: encoded(sorted(current))})
            return sorted(current)

    def rpc(self, action, p):
        w = self.workspace
        if action == "bootstrap":
            return {"root": str(self.root), "home": str(Path.home()), "catalog": w.catalog(), "settings": self.settings(), "today": date.today().isoformat(), "deploy_profile": self.deploy.load_profile(), "pending_publication": self.pending_publication()}
        if action == "catalog": return w.catalog()
        if action == "open":
            result = w.load_article(p["path"])
            result["draft"] = w.load_draft(p["path"])
            return result
        if action == "save": return self._record(w.save_article(p["path"], p["source"], p["expected_revision"]))
        if action == "create": return self._record(w.create_article(p["category"], p["slug"], p.get("source", "")))
        if action == "draft": return w.save_draft(p["path"], p["source"], p.get("expected_revision"))
        if action == "draft-delete": return w.delete_draft(p["path"])
        if action == "history": return w.history(p["path"])
        if action == "history-open": return w.load_history(p["path"], p["id"])
        if action == "rename": return self._record(w.rename_article(p["path"], p["slug"], p["expected_revision"]), p["path"], action)
        if action == "move": return self._record(w.move_article(p["path"], p["category"], p["slug"], p["expected_revision"]), p["path"], action)
        if action == "duplicate": return self._record(w.duplicate_article(p["path"], p["category"], p["slug"]))
        if action == "trash": return self._record(w.trash_article(p["path"], p["expected_revision"]), p["path"], action)
        if action == "trash-list": return w.list_trash()
        if action == "restore": return self._record(w.restore_article(p["id"]))
        if action in ("category-create", "category-save"):
            if action == "category-create":
                result = w.create_category(p["slug"], p["title"], p.get("description", ""), p.get("sections", ""))
            else:
                result = w.save_category(p["slug"], p["title"], p.get("description", ""), p.get("sections", ""), p.get("revisions"))
            self.pending_publication([f"articles/{p['slug']}/{name}" for name in ("category.txt", "description.txt", "sections.txt") if w.safe_path(f"articles/{p['slug']}/{name}").is_file()])
            return result
        if action == "headings":
            previous = w.load_article(p["path"])
            source = links.anchor_headings(p["source"], previous=previous["source"]) if "source" in p else previous["editable_source"]
            return w.headings(p["path"], source)
        if action == "check":
            return self.background("check", lambda: w.check_all() if p.get("all") else w.check_links(p["path"], p.get("source")))
        if action == "external-check": return self.background("external-check", lambda: self.check_external(p["path"], p.get("source")))
        if action == "preview":
            metadata, body = main.parse_article_metadata(p["source"])
            glossary = knowledge.load_glossary(w.safe_path("articles"))
            rendered, toc = main.render_markdown(body, glossary, heading_links=True)
            return {"content": rendered, "toc": toc, "metadata": metadata}
        if action == "quiz-validate": return knowledge.validate_quiz(p["config"])
        if action == "settings": return self.settings(p.get("values"))
        if action == "glossary": return knowledge.load_glossary(w.safe_path("articles"))
        if action == "glossary-save":
            glossary = knowledge.load_glossary(w.safe_path("articles"))
            key = p["key"]
            if not isinstance(key, str) or not re.fullmatch(r"[\w-]{1,100}", key): raise WorkspaceError("Неверный ID термина")
            entry = {k: str(p.get(k, "")).strip() for k in ("title", "definition", "url")}
            if not entry["title"] or not entry["definition"] or entry["url"] and not knowledge.safe_link(entry["url"]): raise WorkspaceError("Проверьте определение и ссылку")
            glossary[key] = entry
            with w._edit(): w._commit({"articles/glossary.json": encoded(glossary)})
            self.pending_publication(["articles/glossary.json"])
            return glossary
        if action == "assets":
            prefix = "articles/" + p["category"] + "/"
            w.safe_path(prefix.rstrip("/"))
            return [{"path": n, "name": PurePosixPath(n).name, "url": "/" + quote(n[len("articles/"):], safe="/"), "size": w.safe_path(n).stat().st_size} for directory in ("media", "files") for n in w._walk(prefix + directory)]
        if action == "deploy-profile": return self.deploy.save_profile(p["profile"])
        if action == "deploy-connect": return self.background(action, lambda: self.deploy.connect(p.get("password", ""), p.get("approval_token")))
        if action == "deploy-plan":
            changed = [path for path in p.get("changed_files", []) if w.safe_path(path).is_file()]
            return self.background(action, lambda: self.deploy.plan(p.get("articles", []), changed_files=changed, deletion_event_ids=p.get("deletion_event_ids", [])))
        if action == "deploy-start": return self.deploy.start(p["id"], confirm=True, overwrite_conflicts=p.get("overwrite_conflicts", []))
        if action == "deploy-status":
            result = self.deploy.status()
            if result["state"] == "completed":
                plan = self.deploy._plans.get(result.get("plan_id"), {})
                published = []
                for op in plan.get("operations", []):
                    file = w.safe_path(op["path"])
                    current = hashlib.sha256(file.read_bytes()).hexdigest() if file.is_file() else None
                    if current == op["after"]:
                        published.append(op["path"])
                self.pending_publication(remove=published)
            return result
        if action == "deploy-cancel": return self.deploy.cancel()
        if action == "deploy-events": return self.deploy.events()
        if action == "deploy-close": self.deploy.close(); return {"closed": True}
        if action == "booba-config": return self.booba.config(p.get("sources"))
        if action == "booba-scan": return self.background(action, lambda: self.booba.scan())
        if action == "booba-preview": return self.booba.cache_preview(p["source"], p["preview"], orientation=p.get("orientation"), dimensions=p["dimensions"], meshes=p["meshes"], expected_sha256=p.get("expected_sha256"))
        if action == "booba-apply":
            def apply_parts():
                result = self.booba.apply(p["selected"], expected_revision=p.get("revision"))
                self.pending_publication(result["publish_plan"]["changed_files"])
                return result
            return self.background(action, apply_parts)
        if action == "job":
            with self._jobs_lock:
                if p["id"] not in self._jobs: raise WorkspaceError("Задача не найдена")
                return self._jobs[p["id"]]
        raise WorkspaceError("Неизвестное действие")

    def upload(self, category, kind, name, data):
        if kind not in ("media", "files") or not re.fullmatch(r"[\w-]+", category): raise WorkspaceError("Неверный раздел")
        if not name or name in (".", "..") or len(name) > 180 or any(c in name for c in '/\\\x00') or any(ord(c) < 32 for c in name): raise WorkspaceError("Неверное имя файла")
        if kind == "media" and Path(name).suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".avif", ".svg", ".gif"):
            raise WorkspaceError("Выберите изображение PNG, JPEG, WebP, AVIF, SVG или GIF")
        prefix = f"articles/{category}/{kind}/"
        original = Path(name)
        for i in range(1000):
            candidate = name if i == 0 else original.stem + "-" + str(i + 1) + original.suffix
            path = prefix + candidate
            existing = self.workspace.safe_path(path)
            if existing.exists():
                if existing.is_file() and hashlib.sha256(existing.read_bytes()).digest() == hashlib.sha256(data).digest():
                    return {"path": path, "url": "/" + quote(path[len("articles/"):], safe="/"), "relative": kind + "/" + quote(candidate), "reused": True}
                continue
            result = self.workspace.write_asset(path, data)
            result["relative"] = kind + "/" + quote(candidate)
            self.pending_publication([path])
            return result
        raise WorkspaceError("Слишком много файлов с этим именем")

    def check_external(self, path, source=None):
        document = links.render_document(self.workspace.load_article(path)["source"] if source is None else source)
        results = []
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args): return None
        opener = urllib.request.build_opener(NoRedirect)
        for url in sorted({v["url"] for v in document.links if urlsplit(v["url"]).scheme in ("http", "https")})[:100]:
            try:
                target = urlsplit(url)
                if target.username or target.password or target.port not in (None, 80, 443): raise ValueError("Недопустимый адрес")
                addresses = socket.getaddrinfo(target.hostname, target.port or (443 if target.scheme == "https" else 80), type=socket.SOCK_STREAM)
                if any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses): raise ValueError("Локальные адреса исключены из внешней проверки")
                response = opener.open(urllib.request.Request(url, method="HEAD", headers={"User-Agent": "knowbase-editor-link-check"}), timeout=5)
                results.append({"url": url, "status": response.status, "level": "info", "message": "HTTP " + str(response.status)})
                response.close()
            except Exception as error:
                code = getattr(error, "code", None)
                results.append({"url": url, "status": code, "level": "warning", "message": "HTTP " + str(code) if code else str(error)})
        return results


class EditorHandler(BaseHTTPRequestHandler):
    server_version = "KnowbaseLocalEditor/1"

    def log_message(self, format, *args):
        # Request bodies, credentials and article text must never be logged.
        if args and str(args[0]).startswith('"GET /api'):
            return
        super().log_message(format, *args)

    @property
    def app(self): return self.server.app

    def guard(self, token=False):
        host = self.headers.get("Host", "")
        allowed = {"127.0.0.1:" + str(self.server.server_port), "localhost:" + str(self.server.server_port)}
        if host not in allowed or self.headers.get("Origin") not in (None, "http://" + host):
            self.send_json({"ok": False, "error": "Недопустимый источник запроса"}, 403); return False
        if token and not secrets.compare_digest(self.headers.get("X-Editor-Token", ""), self.app.token):
            self.send_json({"ok": False, "error": "Неверный токен редактора"}, 403); return False
        return True

    def send_bytes(self, data, kind, status=200):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        request = urlsplit(self.path)
        cad_worker = request.path == "/editor/booba.js" and parse_qs(request.query).get("worker") == ["1"]
        # OCCT's generated bindings need dynamic functions only in this worker.
        script_policy = "'self' 'unsafe-eval' 'wasm-unsafe-eval'" if cad_worker else "'self' 'nonce-" + self.app.nonce + "' 'wasm-unsafe-eval'"
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src " + script_policy + "; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: https: http:; font-src 'self' data:; connect-src 'self'; worker-src 'self'; frame-src 'self' blob:; object-src 'none'; base-uri 'self'; frame-ancestors 'self'")
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, data, status=200): return self.send_bytes(encoded(data), "application/json; charset=utf-8", status)

    def do_GET(self):
        if not self.guard(): return
        url = urlsplit(self.path); path = unquote(url.path)
        try:
            if path == "/":
                bootstrap = json.dumps({"token": self.app.token, "nonce": self.app.nonce}, ensure_ascii=False).replace("<", "\\u003c")
                source = (ASSETS / "index.html").read_text(encoding="utf-8").replace("__BOOTSTRAP__", bootstrap)
                source = source.replace('<script>window.', '<script nonce="' + self.app.nonce + '">window.')
                return self.send_bytes(source.encode(), "text/html; charset=utf-8")
            if path == "/api/booba-model":
                if not self.guard(token=True): return
                source = parse_qs(url.query).get("source", [""])[0]
                data = self.app.booba.source_bytes(source)
                return self.send_bytes(data, "application/octet-stream")
            if path.startswith("/editor/"):
                base = ASSETS.resolve(); target = (base / path[len("/editor/"):]).resolve()
                if not target.is_relative_to(base): raise WorkspaceError("Неверный путь")
            elif path.startswith("/site-static/") or path.startswith("/static/"):
                relative = path.split("/", 2)[2]
                target = self.app.workspace.safe_path("static/" + relative)
            elif path == "/favicon.ico": target = self.app.workspace.safe_path("favicon.ico")
            elif path.startswith("/editor-cache/"):
                filename = path[len("/editor-cache/"):]
                if not re.fullmatch(r"[a-f0-9]{64}\.png", filename): raise WorkspaceError("Неверный путь")
                target = self.app.workspace.safe_path("data/editor/booba-previews/" + filename)
            else:
                parts = PurePosixPath(path).parts
                if len(parts) >= 4 and parts[2] in ("media", "files", "images"):
                    target = self.app.workspace.safe_path("articles" + path)
                elif len(parts) == 4 and parts[1] == "authors" and parts[3].startswith("photo."):
                    target = self.app.workspace.safe_path(path.lstrip("/"))
                else: return self.send_json({"ok": False, "error": "Не найдено"}, 404)
            if not target.is_file(): return self.send_json({"ok": False, "error": "Файл не найден"}, 404)
            return self.send_bytes(target.read_bytes(), mimetypes.guess_type(str(target))[0] or "application/octet-stream")
        except (ValueError, OSError) as error:
            return self.send_json({"ok": False, "error": str(error)}, 400)

    def do_POST(self):
        if not self.guard(token=True): return
        path = urlsplit(self.path)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            limit = 100 * 1024 * 1024 if path.path == "/api/upload" else MAX_JSON
            if size <= 0 or size > limit: return self.send_json({"ok": False, "error": "Неверный размер запроса"}, 413)
            if path.path == "/api/upload":
                p = {k: v[0] for k, v in parse_qs(path.query).items()}
                if p.get("kind") == "media" and size > 30 * 1024 * 1024: raise WorkspaceError("Изображение больше 30 МБ")
                result = self.app.upload(p.get("category", ""), p.get("kind", ""), p.get("name", ""), self.rfile.read(size))
            elif path.path == "/api/action":
                p = json.loads(self.rfile.read(size).decode("utf-8"))
                if not isinstance(p, dict): raise WorkspaceError("Ожидается объект JSON")
                result = self.app.rpc(p.pop("action", ""), p)
            else: return self.send_json({"ok": False, "error": "Не найдено"}, 404)
            return self.send_json({"ok": True, "result": result})
        except Conflict as error:
            return self.send_json({"ok": False, "error": str(error), "code": "conflict", "path": error.path}, 409)
        except (WorkspaceError, DeployError, KeyError, TypeError, ValueError, OSError) as error:
            return self.send_json({"ok": False, "error": str(error), "code": getattr(error, "code", "invalid_request")}, 400)
        except Exception as error:
            self.log_error("Editor action failed: %s", type(error).__name__)
            return self.send_json({"ok": False, "error": "Ошибка редактора: " + type(error).__name__}, 500)


def make_server(root, port=8765, *, find_free=False):
    app = EditorApplication(root)
    for candidate in range(port, min(port + (100 if find_free else 1), 65536)):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", candidate), EditorHandler)
            server.daemon_threads = True
            server.app = app
            return server
        except OSError:
            if not find_free: raise
    app.close()
    raise OSError("Не найден свободный порт редактора")
