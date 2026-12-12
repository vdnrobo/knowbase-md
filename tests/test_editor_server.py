import hashlib
from http.client import HTTPConnection
import json
from pathlib import Path
import tempfile
import threading
import unittest

import main
from editor_app.server import EditorApplication, make_server


class EditorServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        directory = self.root / 'articles' / '10-demo'
        directory.mkdir(parents=True)
        (directory / '00-demo.md').write_text('# Тест\n\n## Первый раздел\n\nТекст.\n', encoding='utf-8')
        (directory / 'category.txt').write_text('Демо', encoding='utf-8')
        (self.root / 'favicon.ico').write_bytes(b'icon')
        self.server = make_server(self.root, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_port
        self.token = self.server.app.token

    def tearDown(self):
        self.server.shutdown()
        self.server.app.close()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def request(self, path='/', *, data=None, token=True, host=None, origin=None, raw=None):
        conn = HTTPConnection('127.0.0.1', self.port)
        headers = {'Host': host or f'127.0.0.1:{self.port}'}
        if token: headers['X-Editor-Token'] = self.token
        if origin is not None: headers['Origin'] = origin
        if raw is not None: body = raw
        elif data is not None: body = json.dumps(data).encode()
        else: body = None
        if body is not None: headers['Content-Type'] = 'application/json'
        conn.request('POST' if body is not None else 'GET', path, body=body, headers=headers)
        response = conn.getresponse(); content = response.read(); status = response.status
        result_headers = dict(response.getheaders()); conn.close()
        return status, content, result_headers

    def rpc(self, action, **values):
        status, data, _ = self.request('/api/action', data={'action': action, **values})
        self.assertEqual(status, 200, data)
        return json.loads(data)['result']

    def test_boundary_host_origin_and_token(self):
        self.assertEqual(self.request(host='attacker.example')[0], 403)
        self.assertEqual(self.request('/api/action', data={'action': 'catalog'}, token=False)[0], 403)
        self.assertEqual(self.request('/api/action', data={'action': 'catalog'}, origin='https://attacker.example')[0], 403)
        self.assertEqual(self.request('/api/action', data={'action': 'catalog'}, origin='null')[0], 403)

    def test_pending_publication_survives_restart_and_rename_with_draft(self):
        path = 'articles/10-demo/00-demo.md'
        opened = self.rpc('open', path=path)
        self.rpc('draft', path=path, source=opened['source'] + '\nЧерновик.\n', expected_revision=opened['revision'])
        renamed = self.rpc('rename', path=path, slug='01-renamed', expected_revision=opened['revision'])
        new_path = 'articles/10-demo/01-renamed.md'
        self.assertEqual(renamed['path'], new_path)
        events = self.rpc('deploy-events')
        self.assertEqual(events[0]['destination'], new_path)
        self.assertNotIn(path, events[0]['related_files'])
        self.assertTrue(all(not p.startswith('data/') for p in events[0]['related_files']))
        restarted = EditorApplication(self.root)
        try:
            pending = restarted.rpc('bootstrap', {})['pending_publication']
            self.assertIn(new_path, pending)
            self.assertTrue(all(not p.startswith('data/') for p in pending))
        finally:
            restarted.close()

    def test_index_static_assets_and_no_content_mutation(self):
        article = self.root / 'articles/10-demo/00-demo.md'
        before = article.read_bytes()
        status, data, headers = self.request()
        self.assertEqual(status, 200)
        self.assertIn(self.token.encode(), data)
        self.assertNotIn(b'__BOOTSTRAP__', data)
        self.assertIn('no-store', headers['Cache-Control'])
        self.assertIn('nonce-', headers['Content-Security-Policy'])
        self.assertNotIn("'unsafe-eval'", headers['Content-Security-Policy'])
        worker_headers = self.request('/editor/booba.js?worker=1')[2]
        self.assertIn("'unsafe-eval'", worker_headers['Content-Security-Policy'])
        self.assertEqual(self.request('/editor/editor.js')[0], 200)
        self.assertEqual(self.request('/editor/../../.env')[0], 400)
        self.assertEqual(self.request('/api/booba-model?source=C:/secret', token=False)[0], 403)
        self.assertEqual(article.read_bytes(), before)

    def test_open_save_revision_draft_metadata_and_anchors(self):
        path = 'articles/10-demo/00-demo.md'
        opened = self.rpc('open', path=path)
        self.assertIn('{#', opened['editable_source'])
        changed = opened['editable_source'] + '\nНовое содержание.\n'
        self.rpc('draft', path=path, source=changed, expected_revision=opened['revision'])
        self.assertEqual(self.rpc('open', path=path)['draft']['source'], changed)
        saved = self.rpc('save', path=path, source='<!-- updated: 2026-12-12 -->\n<!-- update-note: Проверка. -->\n' + changed, expected_revision=opened['revision'])
        self.assertIn('Новое содержание', saved['source'])
        self.assertIsNone(self.rpc('open', path=path)['draft'])
        status, _, _ = self.request('/api/action', data={'action': 'save', 'path': path, 'source': '# Старое', 'expected_revision': opened['revision']})
        self.assertEqual(status, 409)
        self.assertEqual(main.get_article_title('# Статья {#stable-id}', 'fallback'), 'Статья')

    def test_upload_reuse_collision_and_traversal(self):
        url = '/api/upload?category=10-demo&kind=files&name=model.step'
        a = json.loads(self.request(url, raw=b'model')[1])['result']
        b = json.loads(self.request(url, raw=b'model')[1])['result']
        c = json.loads(self.request(url, raw=b'changed')[1])['result']
        self.assertEqual(a['path'], b['path'])
        self.assertTrue(b['reused'])
        self.assertNotEqual(a['path'], c['path'])
        self.assertEqual(self.request('/api/upload?category=10-demo&kind=files&name=..%2Fsecret', raw=b'bad')[0], 400)
        self.assertEqual(self.request('/api/upload?category=10-demo&kind=media&name=script.js', raw=b'bad')[0], 400)

    def test_preview_uses_engine_and_does_not_publish(self):
        result = self.rpc('preview', source='<!-- protected -->\n# Пример\n\n!!! note\n    **Важно**\n\n=== "Один"\n    Текст.\n')
        self.assertIn('admonition', result['content'])
        self.assertIn('tabbed-set', result['content'])
        self.assertNotIn('<!-- protected -->', result['content'])
        self.assertTrue(result['metadata']['protected'])

    def test_settings_do_not_persist_password_and_preserve_ignored_articles(self):
        profile = {'host': 'example.org', 'port': 22, 'login': 'editor', 'project': '/opt/site', 'password': 'never-write-this', 'ignored_articles': ['articles/10-demo/00-demo.md']}
        result = self.rpc('deploy-profile', profile=profile)
        self.assertNotIn('password', result)
        self.assertEqual(result['ignored_articles'], ['articles/10-demo/00-demo.md'])
        private = (self.root / 'data/editor/deploy-profile.json').read_text()
        self.assertNotIn('never-write-this', private)


if __name__ == '__main__':
    unittest.main()
