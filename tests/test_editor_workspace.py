"""All editor mutations use disposable projects, never the repository content."""

import hashlib
import json
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from editor_app import links
from editor_app.workspace import Conflict, Workspace, WorkspaceError
from editor_app.workspace_storage import json_bytes, revision


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.put("articles/a/category.txt", "Category A")
        self.put("articles/b/category.txt", "Category B")
        self.put("articles/a/old.md", "<!-- authors: alice -->\n# Original\n\n## Details\n")
        self.put("authors/alice/profile.md", "# Alice\n\n[Article](/a/old#details)")
        self.workspace = Workspace(self.root)

    def put(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
        return path

    def test_read_is_byte_faithful_and_does_not_create_sidecars(self):
        raw = b"<!-- protected -->\r\n<!-- editors: alice -->\r\n# Title\r\n"
        self.put("articles/a/raw.md", raw)
        article = self.workspace.load_article("articles/a/raw.md")
        self.assertEqual(article["source"].encode(), raw)
        self.assertEqual(article["revision"], hashlib.sha256(raw).hexdigest())
        self.assertIn("# Title {#title}\r\n", article["editable_source"])
        self.assertTrue(article["metadata"]["protected"])
        self.assertFalse((self.root / "data").exists())
        catalog = self.workspace.catalog()
        self.assertEqual(catalog["authors"][0]["slug"], "alice")
        self.assertEqual(len(catalog["categories"]), 2)

    def test_path_guards(self):
        for path in ("../outside", "/tmp/file", "C:/file", "articles/../file", "articles/%2e%2e/file", "articles/a/file:stream", "articles/a/NUL.md", "articles/a/b. "):
            with self.subTest(path=path), self.assertRaises(WorkspaceError):
                self.workspace.safe_path(path)
        with self.assertRaises(WorkspaceError):
            self.workspace.load_article("main.py")

    def test_symlinks_are_never_traversed(self):
        outside = self.root / "outside"
        outside.mkdir()
        try:
            (self.root / "articles" / "linked").symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("Creating symlinks is not permitted on this Windows account")
        with self.assertRaises(WorkspaceError):
            self.workspace.safe_path("articles/linked/new.md")
        with self.assertRaises(WorkspaceError):
            self.workspace.catalog()

    def test_reparse_guards_cover_content_and_recovery_journal(self):
        actual_lstat = Path.lstat
        guarded = self.root / "articles/a"

        def fake_lstat(path):
            if path == guarded:
                return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=1024)
            return actual_lstat(path)

        with patch.object(Path, "lstat", autospec=True, side_effect=fake_lstat), self.assertRaises(WorkspaceError):
            self.workspace.load_article("articles/a/old.md")
        self.put("data/editor/transactions/test/journal.json", "{}")
        guarded = self.root / "data/editor/transactions/test/journal.json"
        with patch.object(Path, "lstat", autospec=True, side_effect=fake_lstat), self.assertRaises(WorkspaceError):
            Workspace(self.root)

    def test_explicit_save_conflict_and_history(self):
        old = self.workspace.load_article("articles/a/old.md")
        saved = self.workspace.save_article(old["path"], old["editable_source"] + "\nText", old["revision"])
        self.assertNotEqual(saved["revision"], old["revision"])
        with self.assertRaises(Conflict) as conflict:
            self.workspace.save_article(old["path"], "overwrite", old["revision"])
        self.assertEqual(conflict.exception.actual_revision, saved["revision"])
        self.assertEqual(self.workspace.history(old["path"])[0]["source"], old["source"])
        with self.assertRaises(WorkspaceError):
            self.workspace.save_article(old["path"], "text", None)

    def test_history_and_drafts_are_persistent_and_bounded(self):
        path = "articles/a/old.md"
        for index in range(23):
            before = self.workspace.load_article(path)
            self.workspace.save_article(path, before["editable_source"] + f"\n{index}", before["revision"])
            self.workspace.save_draft(path, f"draft {index}", before["revision"])
        other = Workspace(self.root)
        self.assertEqual(len(other.history(path)), 20)
        self.assertEqual(other.load_draft(path)["source"], "draft 22")
        self.assertLessEqual(len(other._snapshots("drafts", path)), 20)
        for index in range(23):
            other.save_draft(path, f"unsaved {index}")
        self.assertEqual(len(other._snapshots("drafts", path)), 20)
        before = other.load_article(path)
        other.save_article(path, before["editable_source"], before["revision"])
        self.assertIsNone(other.load_draft(path))

    def test_create_category_article_and_duplicate(self):
        category = self.workspace.create_category("new", "New", "Description", "00-09: Basics\n")
        self.assertEqual(category["sections"], "00-09: Basics\n")
        for name in ("category.txt", "description.txt", "sections.txt"):
            self.assertTrue((self.root / "articles/new" / name).is_file())
        article = self.workspace.create_article("new", "hello", "# \u041f\u0440\u0438\u0432\u0435\u0442\n\n## Same\n\n## Same\n")
        self.assertEqual([h["id"] for h in article["headings"]], ["\u043f\u0440\u0438\u0432\u0435\u0442", "same", "same-2"])
        self.workspace.duplicate_article(article["path"], "new", "copy")
        self.assertTrue((self.root / article["path"]).exists())
        with self.assertRaises(Conflict):
            self.workspace.create_article("new", "hello", "overwrite")

    def test_move_updates_destinations_but_not_examples_and_copies_assets(self):
        self.put("articles/a/files/doc.zip", b"original zip")
        self.put("articles/b/files/doc.zip", b"different zip")
        self.put("articles/a/image.png", b"image")
        self.put("articles/a/old.md", "# Original\n\n[Download](files/doc.zip?dl=1#page) ![Image](image.png)\n\n[Self](/a/old?q=1#original)\n\n[Other](other#part)\n")
        source = "<!-- related: /a/old?x=1#original -->\n# Ref\n\n[Inline](/a/old?x=1#original)\n\n[Ref][r]\n\n[r]: /a/old#original \"Title\"\n\n`[Code](/a/old)`\n\n```md\n[Code](/a/old)\n```\n\n    [Code](/a/old)\n\n<a href=\"/a/old?x=1&amp;y=2#original\">HTML</a>\n"
        self.put("articles/a/ref.md", source)
        self.put("articles/a/description.txt", "[Link](/a/old#original)")
        self.put("learning-paths/start.md", "# Start\n\n[Link](/a/old#original)")
        self.put("announcement.md", "[Link](/a/old#original)")
        self.put("articles/glossary.json", json.dumps({"term": {"title": "Term", "definition": "/a/old is plain text", "url": "/a/old#original"}}))
        old = self.workspace.load_article("articles/a/old.md")
        moved = self.workspace.move_article(old["path"], "b", "new", old["revision"])
        self.assertFalse((self.root / old["path"]).exists())
        self.assertIn("files/doc-2.zip?dl=1#page", moved["source"])
        self.assertIn("![Image](image.png)", moved["source"])
        self.assertIn("[Other](../a/other#part)", moved["source"])
        self.assertIn("[Self](/b/new?q=1#original)", moved["source"])
        self.assertEqual((self.root / "articles/a/files/doc.zip").read_bytes(), b"original zip")
        self.assertEqual((self.root / "articles/b/files/doc.zip").read_bytes(), b"different zip")
        self.assertEqual((self.root / "articles/b/files/doc-2.zip").read_bytes(), b"original zip")
        updated = (self.root / "articles/a/ref.md").read_text()
        self.assertIn("[Inline](/b/new?x=1#original)", updated)
        self.assertIn("`[Code](/a/old)`", updated)
        self.assertIn("```md\n[Code](/a/old)\n```", updated)
        self.assertIn("    [Code](/a/old)", updated)
        self.assertIn("/b/new?x=1&amp;y=2#original", updated)
        glossary = json.loads((self.root / "articles/glossary.json").read_text())
        self.assertEqual(glossary["term"]["url"], "/b/new#original")
        self.assertEqual(glossary["term"]["definition"], "/a/old is plain text")
        self.assertIn("/b/new#details", (self.root / "authors/alice/profile.md").read_text())

    def test_trash_restore_and_collision(self):
        article = self.workspace.load_article("articles/a/old.md")
        trashed = self.workspace.trash_article(article["path"], article["revision"])
        self.assertEqual(len(self.workspace.list_trash()), 1)
        self.put(article["path"], "replacement")
        with self.assertRaises(Conflict):
            self.workspace.restore_article(trashed["id"])
        (self.root / article["path"]).unlink()
        restored = self.workspace.restore_article(trashed["id"])
        self.assertEqual(restored["source"], article["source"])
        self.assertEqual(self.workspace.list_trash(), [])

    def test_atomic_asset_upload_no_overwrite(self):
        asset = self.workspace.write_asset("articles/a/files/a.zip", b"zip")
        self.assertEqual(asset["url"], "/a/files/a.zip")
        with self.assertRaises(Conflict):
            self.workspace.write_asset(asset["path"], b"overwrite")
        with self.assertRaises(WorkspaceError):
            self.workspace.write_asset("main.py", b"overwrite")

    def test_move_preserves_parentheses_in_relative_asset_destinations(self):
        self.put("articles/a/media/file(1).png", b"image")
        self.put("articles/a/old.md", "# Original\n\n![Image](media/file(1).png)\n")
        article = self.workspace.load_article("articles/a/old.md")
        moved = self.workspace.move_article(article["path"], "b", "new", article["revision"])
        self.assertEqual((self.root / "articles/b/media/file(1).png").read_bytes(), b"image")
        self.assertEqual(self.workspace.check_links(moved["path"]), [])

    def test_failed_multifile_move_rolls_back(self):
        old = self.workspace.load_article("articles/a/old.md")
        files_before = {name: (self.root / name).read_bytes() for name in self.workspace._reference_names()}
        atomic = self.workspace._storage.atomic_write
        failed = False

        def fail_once(name, data):
            nonlocal failed
            if name == "authors/alice/profile.md" and not failed:
                failed = True
                raise OSError("injected disk failure")
            return atomic(name, data)

        with patch.object(self.workspace._storage, "atomic_write", side_effect=fail_once), self.assertRaises(OSError):
            self.workspace.move_article(old["path"], "b", "new", old["revision"])
        for name, data in files_before.items():
            self.assertEqual((self.root / name).read_bytes(), data)
        self.assertFalse((self.root / "articles/b/new.md").exists())
        self.assertEqual(list((self.root / "data/editor/transactions").iterdir()), [])
        self.assertEqual(self.workspace.history(old["path"]), [])

    def test_recovery_after_process_interruption(self):
        old = self.workspace.load_article("articles/a/old.md")
        atomic = self.workspace._storage.atomic_write

        def crash(name, data):
            if name == "authors/alice/profile.md":
                raise KeyboardInterrupt("simulated process termination")
            return atomic(name, data)

        with patch.object(self.workspace._storage, "atomic_write", side_effect=crash), self.assertRaises(KeyboardInterrupt):
            self.workspace.move_article(old["path"], "b", "new", old["revision"])
        self.assertFalse((self.root / old["path"]).exists())
        recovered = Workspace(self.root)
        self.assertEqual(len(recovered.recovered_transactions), 1)
        self.assertEqual(recovered.load_article(old["path"])["source"], old["source"])
        self.assertFalse((self.root / "articles/b/new.md").exists())

    def test_recovery_never_overwrites_new_external_edits(self):
        directory = self.root / "data/editor/transactions/manual"
        directory.mkdir(parents=True)
        (directory / "0.bak").write_bytes(b"before")
        self.put("articles/a/recover.md", "external")
        record = {"state": "prepared", "entries": [{"path": "articles/a/recover.md", "before": revision(b"before"), "after": revision(b"after"), "backup": "0.bak"}]}
        (directory / "journal.json").write_bytes(json_bytes(record))
        with self.assertRaises(Conflict):
            Workspace(self.root)
        self.assertEqual((self.root / "articles/a/recover.md").read_text(), "external")

    def test_link_checks_use_actual_heading_ids(self):
        article = self.workspace.load_article("articles/a/old.md")
        self.assertEqual(self.workspace.check_links(article["path"], article["source"] + "\n[OK](/a/old#details)"), [])
        issues = self.workspace.check_links(article["path"], "[Wrong](/a/old#missing) ![Missing](missing.png) [Bad](javascript:alert(1))")
        self.assertEqual(len(issues), 3)

    def test_category_save_revisions_and_conflict(self):
        category = self.workspace.catalog()["categories"][0]
        saved = self.workspace.save_category("a", "Updated", "Description", "00-09: Intro", category["revisions"])
        self.assertEqual(saved["title"], "Updated")
        self.assertEqual(saved["description"], "Description")
        with self.assertRaises(Conflict):
            self.workspace.save_category("a", "Stale", "", "", category["revisions"])
        self.assertEqual(self.workspace.catalog()["categories"][0]["title"], "Updated")

    def test_explicit_anchor_changes_repair_inbound_fragments_atomically(self):
        self.put("articles/a/old.md", "# Title {#title}\n\n## Details {#details}\n\n[Self](#details)\n")
        self.put("articles/a/ref.md", "# Ref\n\n[Link](old?query=1#details)\n\n`[Example](/a/old#details)`\n")
        self.put("articles/glossary.json", json.dumps({"term": {"title": "Term", "definition": "Definition", "url": "/a/old?q=1#details"}}))
        old = self.workspace.load_article("articles/a/old.md")
        saved = self.workspace.save_article(old["path"], old["source"].replace("{#details}", "{#new-details}"), old["revision"])
        self.assertIn("[Self](#new-details)", saved["source"])
        ref = (self.root / "articles/a/ref.md").read_text()
        self.assertIn("old?query=1#new-details", ref)
        self.assertIn("`[Example](/a/old#details)`", ref)
        self.assertIn("/a/old#new-details", (self.root / "authors/alice/profile.md").read_text())
        self.assertIn("articles/a/ref.md", saved["changed_files"])
        self.assertEqual(json.loads((self.root / "articles/glossary.json").read_text())["term"]["url"], "/a/old?q=1#new-details")

    def test_duplicate_manual_ids_rejected_without_mutating_article_or_references(self):
        article = self.workspace.load_article("articles/a/old.md")
        profile = (self.root / "authors/alice/profile.md").read_bytes()
        self.workspace.save_draft(article["path"], "Retained draft", article["revision"])
        with self.assertRaisesRegex(WorkspaceError, "Duplicate heading ID: manual"):
            self.workspace.save_article(article["path"], "# First {#manual}\n\n## Second {#manual}\n", article["revision"])
        self.assertEqual(self.workspace.load_article(article["path"])["source"], article["source"])
        self.assertEqual((self.root / "authors/alice/profile.md").read_bytes(), profile)
        self.assertEqual(self.workspace.history(article["path"]), [])
        self.assertEqual(self.workspace.load_draft(article["path"])["source"], "Retained draft")
        with self.assertRaisesRegex(WorkspaceError, "Duplicate heading ID"):
            self.workspace.create_article("a", "duplicate", "# First {#same}\n\n## Second {#same}\n")
        self.assertFalse((self.root / "articles/a/duplicate.md").exists())

    def test_absolute_same_site_urls_use_settings_and_external_links_stay_intact(self):
        self.put("data/editor/settings.json", '{"public_url":"https://custom.example"}')
        self.put("articles/a/ref.md", "# Ref\n\n[Site](https://custom.example/a/old?q=1#details) [External](https://other.example/a/old#details)\n")
        old = self.workspace.load_article("articles/a/old.md")
        self.workspace.move_article(old["path"], "b", "new", old["revision"])
        ref = (self.root / "articles/a/ref.md").read_text()
        self.assertIn("https://custom.example/b/new?q=1#details", ref)
        self.assertIn("https://other.example/a/old#details", ref)
        self.assertEqual(self.workspace.check_links("articles/a/ref.md"), [])

    def test_cached_global_checks_glossary_footnotes_and_external_edits(self):
        self.put("articles/a/ref.md", "# Ref\n\n[[missing]] Missing footnote[^unknown].\n\n[Bad](/a/old#missing)\n\n`[^example] [[example]]`\n")
        with patch.object(links, "render_document", wraps=links.render_document) as render:
            first = self.workspace.check_all()
            calls = render.call_count
            second = self.workspace.check_all()
            self.assertEqual(first, second)
            self.assertEqual(render.call_count, calls)
            messages = [item["message"] for item in first]
            self.assertIn("Unknown glossary term: missing", messages)
            self.assertIn("Unknown footnote: unknown", messages)
            self.assertIn("Unknown heading", messages)
            self.assertFalse(any("example" in message for message in messages))
            second.clear()
            self.assertEqual(self.workspace.check_all(), first)
            self.put("articles/a/ref.md", "# Ref\n\n[OK](/a/old#details)\n")
            self.assertEqual(self.workspace.check_all(), [])
            self.assertGreater(render.call_count, calls)

    def test_global_check_cache_invalidated_by_asset_creation(self):
        self.put("articles/a/ref.md", "# Ref\n\n![Missing](media/missing.png)\n")
        self.assertTrue(any(issue["message"] == "Missing image" for issue in self.workspace.check_all()))
        self.put("articles/a/media/missing.png", b"image")
        self.assertEqual(self.workspace.check_all(), [])

    def test_stale_move_and_trash_never_change_files(self):
        article = self.workspace.load_article("articles/a/old.md")
        self.put(article["path"], article["source"] + "\nExternal change")
        with self.assertRaises(Conflict):
            self.workspace.move_article(article["path"], "b", "new", article["revision"])
        with self.assertRaises(Conflict):
            self.workspace.trash_article(article["path"], article["revision"])
        self.assertFalse((self.root / "articles/b/new.md").exists())
        self.assertEqual(self.workspace.list_trash(), [])


class LinkTests(unittest.TestCase):
    def test_manual_heading_ids_preserved_across_all_levels_and_title_edits(self):
        source = "\n\n".join("#" * level + f' Title {level} {{id="Manual-{level}" .custom}}' for level in range(1, 7)) + "\n"
        expected = [f"Manual-{level}" for level in range(1, 7)]
        anchored = links.anchor_headings(source, previous="")
        self.assertEqual(anchored, source)
        self.assertEqual([h["id"] for h in links.heading_catalog(anchored)], expected)
        renamed = links.anchor_headings(source.replace("Title", "Renamed"), previous=source)
        self.assertEqual([h["id"] for h in links.heading_catalog(renamed)], expected)
        self.assertEqual(renamed, source.replace("Title", "Renamed"))

    def test_new_heading_ids_deduplicate_around_manual_ids(self):
        source = "# Manual {#manual}\n\n## Manual\n\n### Manual\n"
        anchored = links.anchor_headings(source, previous="")
        self.assertIn("# Manual {#manual}\n", anchored)
        self.assertEqual([h["id"] for h in links.heading_catalog(anchored)], ["manual", "manual-2", "manual-3"])

    def test_duplicate_manual_markdown_and_html_heading_ids_rejected(self):
        for source in ("# First {#same}\n\n## Second {#same}\n", '# First {id="same"}\n\n<h2 id="same">Second</h2>\n'):
            with self.subTest(source=source), self.assertRaisesRegex(WorkspaceError, "Duplicate heading ID: same"):
                links.anchor_headings(source, previous="")

    def test_only_renderer_headings_are_anchored_not_indented_code_or_math(self):
        source = "# Title\n\n    # Indented code comment\n\nPrice $349\n\n## Inside math\n\nends $here\n\n## Actual\n"
        anchored = links.anchor_headings(source)
        self.assertEqual(links.heading_catalog(anchored), links.heading_catalog(source))
        self.assertIn("    # Indented code comment\n", anchored)
        self.assertIn("## Inside math\n", anchored)
        self.assertIn("## Actual {#actual}", anchored)

    def test_heading_ids_preserve_renderer_and_code(self):
        source = "# \u041f\u0440\u0438\u0432\u0435\u0442\n\n## \u041c\u0438\u0440\n\n### Third\n\n#### Fourth\n\n##### Fifth\n\n###### Sixth\n\nSetext\n------\n\n```md\n# Example\n```\n"
        original = links.heading_catalog(source)
        anchored = links.anchor_headings(source)
        self.assertEqual(links.heading_catalog(anchored), original)
        self.assertEqual(len(original), 7)
        self.assertIn("# Example\n```", anchored)
        self.assertEqual(links.anchor_headings(anchored), anchored)
        changed = links.anchor_headings(anchored.replace("Third", "Renamed") + "\n## New\n", previous=source)
        self.assertEqual(links.heading_catalog(changed)[2]["id"], "third")
        self.assertEqual(links.heading_catalog(changed)[-1]["id"], "new")

    def test_structured_links_nested_parentheses_references_html_and_code(self):
        source = "[Link](old(x).md?q=1#f \"title\") ![Image](<old file.png>)\n\n[id]: old.md 'title'\n\n`[Example](old.md)`\n\n````md\n```\n[Example](old.md)\n```\n````\n\n<pre>[Example](old.md)</pre>\n\n<a href='old.md?q=1&amp;y=2'>x</a>\n"
        rewritten = links.rewrite_links(source, lambda url: "new" + url[3:] if url.startswith("old") else url)
        self.assertIn("new(x).md?q=1#f", rewritten)
        self.assertIn("<new file.png>", rewritten)
        self.assertIn("[id]: new.md", rewritten)
        self.assertIn("`[Example](old.md)`", rewritten)
        self.assertIn("<pre>[Example](old.md)</pre>", rewritten)
        self.assertIn("href='new.md?q=1&amp;y=2'", rewritten)
        self.assertIn("[Example](old.md)\n```\n````", rewritten)

    def test_nested_admonition_and_list_links_rewrite_but_indented_code_does_not(self):
        source = "!!! note\n    [Actual](/a/old)\n\n- Item\n\n    [Actual](/a/old)\n\nOutside\n\n    [Code](/a/old)\n\n    [unused]: /a/old\n\n[unused]: /a/old\n"
        rewritten = links.rewrite_links(source, lambda value: "/b/new" if value == "/a/old" else value)
        self.assertEqual(rewritten.count("[Actual](/b/new)"), 2)
        self.assertIn("    [Code](/a/old)", rewritten)
        self.assertIn("    [unused]: /a/old", rewritten)
        self.assertTrue(rewritten.endswith("[unused]: /b/new\n"))

    def test_link_insertion_escapes_label_and_unsafe_destination(self):
        self.assertEqual(links.insert_link("a]b", "/a/b?q=1#two"), "[a\\]b](</a/b?q=1#two>)")
        with self.assertRaises(WorkspaceError):
            links.insert_link("bad", "javascript:alert(1)")


if __name__ == "__main__":
    unittest.main()
