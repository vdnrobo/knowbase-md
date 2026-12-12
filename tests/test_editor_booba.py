"""Isolated BOOBA workflow tests: all writes stay in TemporaryDirectory."""

from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import shutil
import struct
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile
import zlib

from editor_app.booba import (
    ARCHIVES, ARTICLE, BASE, REGISTRY, BoobaManager,
    RENDERER_VERSION, preview_key, split_version,
)


# A STEP exchange fixture; scan treats geometry as opaque, OCCT owns tessellation.
STEP = b"""ISO-10303-21;
HEADER;
FILE_DESCRIPTION(('BOOBA test'),'2;1');
FILE_NAME('fixture.stp','2026-01-01T00:00:00',(''),(''),'','','');
FILE_SCHEMA(('CONFIG_CONTROL_DESIGN'));
ENDSEC;
DATA;
#1=CARTESIAN_POINT('',(0.,0.,0.));
ENDSEC;
END-ISO-10303-21;
"""


def png(blank=False, uniform=False, rgba=False):
    def chunk(kind, content):
        return struct.pack(">I", len(content)) + kind + content + struct.pack(">I", zlib.crc32(kind + content))

    channels = 4 if rgba else 3
    white = bytes([247, 249, 252] + ([255] if rgba else []))
    blue = bytes([35, 65, 95] + ([255] if rgba else []))
    rows = []
    for y in range(768):
        dark = not blank and (uniform or 100 < y % 384 < 280)
        if uniform:
            row = blue * 1024
        elif dark:
            row = (white * 140 + blue * 230 + white * 142) * 2
        else:
            row = white * 1024
        rows.append(b"\0" + row)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1024, 768, 8, 6 if channels == 4 else 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b""))


PREVIEW = png()
DIMENSIONS = {"width": 1024, "height": 768, "x": 10, "y": 20, "z": 5}


class BoobaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.modified = self.root / "sources" / "modified"
        self.original = self.root / "sources" / "original"
        self.modified.mkdir(parents=True)
        self.original.mkdir(parents=True)
        self.parts = [
            ("modified", "base", "base_2.7.0.stp", "00-booba-modified-01.jpg"),
            ("modified", "wheel", "wheel_3.0.0.stp", "00-booba-modified-07.jpg"),
            ("modified", "\u043e\u043f\u043e\u0440\u0430 \u041f-\u043e\u0431\u0440\u0430\u0437\u043d\u043e\u0439 \u0440\u0430\u043c\u043a\u0438", "u-frame-support.stp", "00-booba-original-09.jpg"),
            ("modified", "vertical MG996R holder", "vertical-mg996r-holder_2.0.0.stp", "00-booba-modified-08.jpg"),
            ("original", "double frame_1", "double-l-frame-1.stp", "00-booba-original-02.jpg"),
            ("original", "double frame_2", "double-l-frame-2.stp", "00-booba-original-03.jpg"),
        ]
        text = "<!-- authors: test -->\n# BOOBA\n\nUnmanaged introduction.\n\n"
        for group in ("modified", "original"):
            text += "### " + group + "\n\nUnmanaged group prose.\n\n"
            text += ("| Title | Version (date) | Photo | Link |\n| --- | --- | --- | --- |\n" if group == "modified"
                     else "| Title | Photo | Download |\n| --- | --- | --- |\n")
            for part_group, title, filename, image in self.parts:
                if part_group != group:
                    continue
                _, version = split_version(Path(filename).stem)
                metadata_cell = f"{version or 'Unversioned'} (02.12.2026) | " if group == "modified" else ""
                text += f"| {title} | {metadata_cell}![{title}](media/{image}){{width=180}} | [STP](files/{filename}){{.download}} |\n"
                self.write(f"{BASE}/files/{filename}", STEP + filename.encode())
                self.write(f"{BASE}/media/{image}", b"existing preview")
            count = sum(g == group for g, *_ in self.parts)
            text += f"\n[Archive ({count} STP)](files/{ARCHIVES[group]}){{.download}}\n\nUnmanaged archive prose.\n\n"
        text += "## Electronics\n\nUnmanaged ending.\n"
        self.write(ARTICLE, text)
        self.write(f"{BASE}/01-production.md", "# Production\nbase 2.7.0 and wheel 3.0.0; keep this prose.\n")
        self.manager = BoobaManager(self.root)
        self.manager.config([
            {"path": str(self.modified), "group": "modified"},
            {"path": str(self.original), "group": "original"},
        ])

    def write(self, relative, data):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data.encode() if isinstance(data, str) else data)
        return path

    def source(self, name="base_2.8.0.stp", data=None, original=False):
        path = (self.original if original else self.modified) / name
        path.write_bytes(data if data is not None else STEP + name.encode())
        os.utime(path, (1796205600, 1796205600))
        return path

    def row(self, path):
        return next(r for r in self.manager.scan()["rows"] if r.get("source") == str(path))

    def selection(self, path, **edits):
        row = self.row(path)
        cached = self.manager.cache_preview(path, PREVIEW, orientation=edits.get("orientation"),
                                            dimensions=DIMENSIONS, meshes=1)
        return {"id": row["id"], "preview_key": cached["key"], **edits}

    def article(self):
        return (self.root / ARTICLE).read_text(encoding="utf-8")

    def test_bootstrap_idempotent_preserves_groups_versions_and_aliases(self):
        before = self.article()
        registry = self.manager.bootstrap()
        parts = {p["id"]: p for p in registry["parts"]}
        self.assertEqual(len(parts), 6)
        self.assertEqual(parts["u-frame-support"]["group"], "modified")
        self.assertIn("wheel unpolygonized", parts["wheel"]["aliases"])
        self.assertIsNone(parts["double-l-frame-1"]["version"])
        self.assertEqual(self.manager.bootstrap(), registry)
        self.assertEqual(self.article(), before)
        self.assertEqual(registry["revision"], 1)

    def test_scan_numeric_versions_variants_aliases_and_step_only(self):
        old = self.source("wheel unpolygonized_2.1.0.stp")
        newer = self.source("base_2.10.0.STEP")
        older = self.source("base_2.6.9.stp")
        same = self.source("base_2.7.0.stp", (self.root / BASE / "files/base_2.7.0.stp").read_bytes())
        variant = self.source("double frame_1.stp", original=True)
        support = self.source(self.parts[2][1] + ".stp", original=True)
        vertical = self.source("vertical MG996R holder_2.1.0.stp")
        for name in ("base.m3d", "base.stp.bak", "base.stl", "base.m3d.bak"):
            self.source(name)
        self.assertEqual(self.row(old)["part_id"], "wheel")
        self.assertEqual(self.row(old)["status"], "old")
        self.assertEqual(self.row(newer)["status"], "changed")
        self.assertEqual(self.row(older)["status"], "old")
        self.assertEqual(self.row(same)["status"], "unchanged")
        self.assertEqual(self.row(variant)["part_id"], "double-l-frame-1")
        self.assertIsNone(self.row(variant)["version"])
        self.assertEqual(self.row(support)["group"], "modified")
        self.assertEqual(self.row(vertical)["part_id"], "vertical-mg996r-holder")
        sources = [r["source"] for r in self.manager.scan()["rows"] if "source" in r]
        self.assertEqual(len(sources), 7)
        self.assertIn("missing", {r["status"] for r in self.manager.scan()["rows"]})
        self.assertEqual(split_version("frame_1"), ("frame_1", None))

    def test_source_whitelist_individual_files_and_nonrecursive_folders(self):
        path = self.source()
        self.assertEqual(self.manager.source_bytes(path), path.read_bytes())
        external = self.write("unregistered/private.stp", STEP)
        nested = self.write("sources/modified/nested/part.stp", STEP)
        for unsafe in (external, self.modified, nested, self.root / ARTICLE):
            with self.subTest(path=unsafe), self.assertRaises(ValueError):
                self.manager.source_bytes(unsafe)
        with self.assertRaises(ValueError):
            self.manager.scan(nested.parent)
        self.manager.config([{"path": str(external), "group": "original"}])
        self.assertEqual(self.manager.source_bytes(external), STEP)
        with self.assertRaises(ValueError):
            self.manager.source_bytes(path)
        with self.assertRaises(ValueError):
            self.manager.config([{"path": str(self.root / BASE), "group": "modified"}])
        self.manager.config([{"path": str(self.modified), "group": "modified", "recursive": True}])
        self.assertEqual(self.manager.source_bytes(nested), STEP)

    def test_source_symlink_escape_rejected_when_supported(self):
        external = self.write("outside/part.stp", STEP)
        link = self.modified / "linked.stp"
        try:
            link.symlink_to(external)
        except OSError:
            self.skipTest("Symlink creation not permitted")
        with self.assertRaises(ValueError):
            self.manager.source_bytes(link)

    def test_conflicting_sources_are_not_applied(self):
        first = self.source()
        second = self.source("base_2.8.0.step", STEP + b"different")
        self.assertEqual(self.row(first)["status"], "conflict")
        self.assertEqual(self.row(second)["status"], "conflict")
        with self.assertRaisesRegex(ValueError, "conflict"):
            self.manager.apply([self.selection(first)])

    def test_preview_cache_tracks_model_pose_renderer_and_rejects_blank(self):
        path = self.source()
        row = self.row(path)
        self.assertFalse(row["preview_cached"])
        cached = self.manager.cache_preview(path, PREVIEW, dimensions=DIMENSIONS, meshes=2)
        self.assertEqual(cached["key"], row["preview_key"])
        self.assertTrue(self.row(path)["preview_cached"])
        self.assertNotEqual(cached["key"], preview_key(row["sha256"], [0, 1, 0]))
        with patch("editor_app.booba.RENDERER_VERSION", RENDERER_VERSION + "-new"):
            self.assertNotEqual(cached["key"], preview_key(row["sha256"]))
        for bad in (png(blank=True), png(uniform=True), b"not png", PREVIEW[:-10]):
            with self.subTest(size=len(bad)), self.assertRaises(ValueError):
                self.manager.cache_preview(path, bad, dimensions=DIMENSIONS, meshes=1)
        with self.assertRaises(ValueError):
            self.manager.cache_preview(path, PREVIEW, dimensions=DIMENSIONS, meshes=0)
        self.manager.cache_preview(path, png(rgba=True), dimensions=DIMENSIONS, meshes=1)
        with self.assertRaisesRegex(ValueError, "after download"):
            self.manager.cache_preview(path, PREVIEW, dimensions=DIMENSIONS, meshes=1, expected_sha256="stale")

    def test_corrupt_preview_cache_is_not_applied(self):
        path = self.source()
        edit = self.selection(path)
        self.write(f"data/editor/booba-previews/{edit['preview_key']}.png", b"corrupt")
        self.assertFalse(self.row(path)["preview_cached"])
        with self.assertRaisesRegex(ValueError, "corrupt"):
            self.manager.apply([edit])

    def test_unselected_deleted_source_does_not_delete_published_part(self):
        path = self.source()
        deleted = self.source("wheel_3.0.0.stp")
        deleted.unlink()
        self.manager.apply([self.selection(path)])
        self.assertTrue((self.root / BASE / "files/wheel_3.0.0.stp").exists())
        with zipfile.ZipFile(self.root / BASE / "files" / ARCHIVES["modified"]) as archive:
            self.assertIn("wheel_3.0.0.stp", archive.namelist())

    def test_historical_model_cannot_be_overwritten_by_filename_edit(self):
        path = self.source()
        self.write(f"{BASE}/files/base_2.8.0.stp", STEP + b"different historical bytes")
        with self.assertRaisesRegex(ValueError, "historical"):
            self.manager.apply([self.selection(path)])

    def test_interrupted_transaction_blocks_additional_commits(self):
        path = self.source()
        edit = self.selection(path)
        self.write("data/editor/booba-history/interrupted/transaction.json", json.dumps({"state": "prepared"}))
        with self.assertRaisesRegex(ValueError, "recovery"):
            self.manager.apply([edit])

    def test_modified_published_model_blocks_archive_rebuild(self):
        path = self.source()
        edit = self.selection(path)
        self.write(f"{BASE}/files/wheel_3.0.0.stp", STEP + b"external edit")
        with self.assertRaisesRegex(ValueError, "outside registry"):
            self.manager.apply([edit])

    def test_apply_only_selected_preview_metadata_archives_and_publish_plan(self):
        path = self.source()
        ignored = self.source("extra_1.0.0.stp")
        sources_before = {p: p.read_bytes() for p in (path, ignored)}
        prose = (self.root / BASE / "01-production.md").read_bytes()
        result = self.manager.apply([self.selection(path, title="Updated base", date="2026-12-11")], expected_revision=1)
        self.assertEqual(result["revision"], 2)
        self.assertIn(ARTICLE, result["publish_plan"]["changed_files"])
        self.assertFalse(any(p.startswith("data/") for p in result["publish_plan"]["changed_files"]))
        self.assertEqual(result["publish_plan"]["deleted_files"], [])
        self.assertTrue(result["warnings"])
        registry = self.manager.bootstrap()
        base = next(p for p in registry["parts"] if p["id"] == "base")
        self.assertEqual(base["title"], "Updated base")
        self.assertEqual(base["date"], "2026-12-11")
        self.assertEqual(base["version"], "2.8.0")
        self.assertFalse(any(p["id"] == "extra" for p in registry["parts"]))
        text = self.article()
        self.assertIn("<!-- booba:modified:start -->", text)
        self.assertIn("<!-- booba:original:start -->", text)
        self.assertIn("\u041d\u0430\u0437\u0432\u0430\u043d\u0438\u0435", text)
        modified_block = text.split("<!-- booba:modified:start -->")[1].split("<!-- booba:modified:end -->")[0]
        original_block = text.split("<!-- booba:original:start -->")[1].split("<!-- booba:original:end -->")[0]
        self.assertTrue(all(line.count("|") == 5 for line in modified_block.splitlines() if line.startswith("|")))
        self.assertTrue(all(line.count("|") == 4 for line in original_block.splitlines() if line.startswith("|")))
        self.assertIn("| \u041d\u0430\u0437\u0432\u0430\u043d\u0438\u0435 | \u0424\u043e\u0442\u043e | \u0421\u043a\u0430\u0447\u0430\u0442\u044c |", original_block)
        for untouched in ("Unmanaged introduction.", "Unmanaged group prose.", "Unmanaged archive prose.", "Unmanaged ending."):
            self.assertIn(untouched, text)
        self.assertEqual((self.root / BASE / "01-production.md").read_bytes(), prose)
        self.assertEqual({p: p.read_bytes() for p in sources_before}, sources_before)
        self.assertTrue((self.root / BASE / "files/base_2.7.0.stp").exists())
        for group, expected_count in (("modified", 4), ("original", 2)):
            with zipfile.ZipFile(self.root / BASE / "files" / ARCHIVES[group]) as archive:
                self.assertEqual(len(archive.namelist()), expected_count)
                self.assertNotIn("base_2.7.0.stp", archive.namelist())
                self.assertNotIn(ignored.name, archive.namelist())
                if group == "modified":
                    self.assertIn("u-frame-support.stp", archive.namelist())
                    self.assertEqual(archive.read(path.name), path.read_bytes())
        history = self.root / "data/editor/booba-history" / result["transaction_id"]
        self.assertEqual(json.loads((history / "transaction.json").read_text())["state"], "committed")
        self.assertTrue((history / "before" / ARTICLE).exists())
        # A second update replaces the managed block rather than duplicating it.
        second = self.source("base_2.9.0.stp")
        self.manager.apply([self.selection(second)])
        self.assertEqual(self.article().count("<!-- booba:modified:start -->"), 1)

    def test_mtime_date_default_and_explicit_version_override(self):
        path = self.source("new-part.stp")
        edit = self.selection(path, confirm=True, version="1.0.0", filename="new-part_1.0.0.step", group="original")
        self.manager.apply([edit])
        part = next(p for p in self.manager.bootstrap()["parts"] if p["id"] == "new-part")
        self.assertEqual(part["date"], datetime.fromtimestamp(path.stat().st_mtime).date().isoformat())
        self.assertEqual(part["group"], "original")
        self.assertIn("(3 STP)", self.article())

    def test_apply_hashes_original_crlf_bytes_and_preserves_line_endings(self):
        from editor_app.workspace import Workspace

        for index, workspace in enumerate((None, Workspace(self.root))):
            with self.subTest(workspace=workspace is not None):
                original = self.article().replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")
                self.write(ARTICLE, original)
                self.manager = BoobaManager(self.root, workspace=workspace)
                source = self.source(f"base_2.{8 + index}.0.stp")
                result = self.manager.apply([self.selection(source)])
                updated = (self.root / ARTICLE).read_bytes()
                self.assertIn(b"\r\n", updated)
                self.assertNotIn(b"\n", updated.replace(b"\r\n", b""))
                self.assertIn(source.name.encode(), updated)
                before_image = (self.root / "data/editor/booba-history" / result["transaction_id"] / "before" / ARTICLE)
                self.assertEqual(before_image.read_bytes(), original)
                self.assertEqual((self.root / BASE / "files" / source.name).read_bytes(), source.read_bytes())

    def test_preview_required_and_stale_model_pose_revision_rejected(self):
        path = self.source()
        row = self.row(path)
        with self.assertRaisesRegex(ValueError, "preview"):
            self.manager.apply([{"id": row["id"]}])
        edit = self.selection(path)
        with self.assertRaisesRegex(ValueError, "orientation"):
            self.manager.apply([{**edit, "orientation": [0, 1, 0]}])
        with self.assertRaisesRegex(ValueError, "revision"):
            self.manager.apply([edit], expected_revision=99)
        path.write_bytes(STEP + b"changed after render")
        with self.assertRaisesRegex(ValueError, "rescan"):
            self.manager.apply([edit])

    def test_same_version_and_absent_version_need_literal_true_confirmation(self):
        for name in ("base_2.7.0.stp", "unversioned.stp"):
            path = self.source(name, STEP + b"changed")
            row = self.row(path)
            self.assertTrue(row["requires_confirmation"])
            edit = self.selection(path)
            for confirmation in (None, False, 1, "true"):
                with self.subTest(name=name, confirm=confirmation), self.assertRaisesRegex(ValueError, "confirmation"):
                    self.manager.apply([{**edit, "confirm": confirmation}])
            self.manager.apply([{**edit, "confirm": True}])

    def test_downgrade_and_metadata_validation_have_no_partial_writes(self):
        path = self.source()
        edit = self.selection(path)
        article = self.article()
        registry = (self.root / REGISTRY).read_bytes()
        invalid = [
            {"version": "2.6.0", "filename": "base_2.6.0.stp"},
            {"version": None, "filename": "base.stp", "confirm": True},
            {"filename": "../base_2.8.0.stp"}, {"filename": "base_2.8.0.stl"},
            {"filename": "not english \u0410_2.8.0.stp"},
            {"filename": "CON.part_2.8.0.stp"},
            {"filename": "wheel_3.0.0.stp", "version": "3.0.0"},
            {"version": "2.8"}, {"version": "02.8.0"},
            {"date": "12/12/2026"}, {"title": "bad | table"}, {"group": "typo"},
        ]
        for edits in invalid:
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                self.manager.apply([{**edit, **edits}])
            self.assertEqual(self.article(), article)
            self.assertEqual((self.root / REGISTRY).read_bytes(), registry)
        old = self.source("base_2.6.0.stp")
        with self.assertRaisesRegex(ValueError, "old"):
            self.manager.apply([self.selection(old, confirm=True)])

    def test_u_frame_group_cannot_be_changed_to_original(self):
        path = self.source(self.parts[2][1] + ".stp", original=True)
        with self.assertRaisesRegex(ValueError, "u-frame-support"):
            self.manager.apply([self.selection(path, confirm=True, group="original")])

    def test_valid_first_and_invalid_second_selection_do_not_partially_commit(self):
        first = self.source()
        second = self.source("new-part_1.0.0.stp")
        valid = self.selection(first)
        invalid = self.selection(second, title="")
        original = self.article()
        with self.assertRaises(ValueError):
            self.manager.apply([valid, invalid])
        self.assertEqual(self.article(), original)
        self.assertFalse((self.root / BASE / "files" / first.name).exists())

    def test_local_commit_rolls_back_failure(self):
        path = self.source()
        edit = self.selection(path)
        before = self.article()
        original_replace = self.manager._replace
        fail_once = [True]

        def faulty_replace(name, data):
            if name == ARTICLE and fail_once[0]:
                fail_once[0] = False
                raise OSError("simulated disk error")
            return original_replace(name, data)

        with patch.object(self.manager, "_replace", side_effect=faulty_replace):
            with self.assertRaises(OSError):
                self.manager.apply([edit])
        self.assertEqual(self.article(), before)
        self.assertEqual(self.manager.bootstrap()["revision"], 1)
        self.assertFalse((self.root / BASE / "files" / path.name).exists())
        journals = list((self.root / "data/editor/booba-history").glob("*/transaction.json"))
        self.assertEqual(json.loads(journals[0].read_text())["state"], "rolled_back")

    def test_commit_files_adapter_and_real_workspace(self):
        class Adapter:
            def __init__(self, root):
                self.root = root
                self.messages = []

            def commit_files(self, files, *, message):
                self.messages.append(message)
                for name, data in files.items():
                    path = self.root / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)

        adapter = Adapter(self.root)
        self.manager = BoobaManager(self.root, workspace=adapter)
        self.manager.apply([self.selection(self.source())])
        self.assertEqual(adapter.messages, ["Update selected BOOBA parts"])
        from editor_app.workspace import Workspace
        self.manager = BoobaManager(self.root, workspace=Workspace(self.root))
        self.manager.apply([self.selection(self.source("base_2.9.0.stp"))])
        self.assertEqual(self.manager.bootstrap()["revision"], 3)


@unittest.skipUnless(importlib.util.find_spec("playwright") and importlib.util.find_spec("markdown"),
                     "Optional browser regression requires Playwright and site dependencies")
class BoobaBrowserTests(unittest.TestCase):
    def test_worker_import_under_scoped_csp_is_responsive_and_reports_policy_errors(self):
        from playwright.sync_api import sync_playwright
        from editor_app.server import make_server

        edge = Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
        if not edge.exists():
            self.skipTest("Optional browser regression requires local Edge")
        fixture = BoobaTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        repository = Path(__file__).resolve().parents[1]
        fixture.write("main.py", (repository / "main.py").read_bytes())
        shutil.copytree(repository / "static/vendor/research/three", fixture.root / "static/vendor/research/three")
        # Copy a real STEP fixture into the temporary source folder; never mutate it.
        source = fixture.source("wheel_3.0.1.stp", (repository / BASE / "files/wheel_3.0.0.stp").read_bytes())
        original = source.read_bytes()
        server = make_server(fixture.root, 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def stop_server():
            server.shutdown()
            server.app.close()
            server.server_close()
            thread.join()

        self.addCleanup(stop_server)
        render = """async ({source, token}) => {
          let beats = 0;
          const timer = setInterval(() => beats++, 20);
          try {
            const {renderStepPreview} = await import('/editor/booba.js');
            const response = await fetch('/api/booba-model?' + new URLSearchParams({source}),
              {headers: {'X-Editor-Token': token}});
            const bytes = await response.arrayBuffer();
            const result = await renderStepPreview(bytes);
            return {ok: true, dataUrl: result.dataUrl, dimensions: result.dimensions,
              meshes: result.meshes, beats, inputLength: bytes.byteLength};
          } catch (error) {
            return {ok: false, error: error.message, beats};
          } finally { clearInterval(timer); }
        }"""
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=str(edge), headless=True)
            try:
                context = browser.new_context()
                page = context.new_page()
                url = f"http://127.0.0.1:{server.server_port}/"
                page.goto(url)
                document_policy = page.request.get(url).headers["content-security-policy"]
                self.assertNotIn("'unsafe-eval'", document_policy)
                result = page.evaluate(render, {"source": str(source), "token": server.app.token})
                self.assertTrue(result["ok"], result.get("error"))
                self.assertGreater(result["beats"], 0)
                self.assertEqual(result["inputLength"], len(original))
                self.assertEqual(page.evaluate("typeof globalThis.occtimportjs"), "undefined")
                server.app.booba.cache_preview(source, result["dataUrl"], dimensions=result["dimensions"],
                                              meshes=result["meshes"])
                page.wait_for_timeout(50)
                self.assertEqual(len(page.workers), 0)

                def deny_eval(route):
                    response = route.fetch()
                    headers = dict(response.headers)
                    headers["content-security-policy"] = headers["content-security-policy"].replace("'unsafe-eval'", "")
                    route.fulfill(response=response, headers=headers)

                context.route("**/editor/booba.js?worker=1", deny_eval)
                failed = page.evaluate(render, {"source": str(source), "token": server.app.token})
                self.assertFalse(failed["ok"])
                self.assertIn("DYNAMIC_EXECUTION=0", failed["error"])
                self.assertIn("worker=1", failed["error"])
                self.assertEqual(source.read_bytes(), original)
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
