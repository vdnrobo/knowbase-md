import importlib.util
import json
from pathlib import Path
import unittest

import knowledge
import main
import test_category_pages


def config():
    return {'type': 'checklist', 'id': 'before-print', 'question': '**Before printing**', 'items': [
        {'id': 'plate', 'text': 'Clean the **plate**.'},
        {'id': 'filament', 'text': 'Check `PETG`.\n\n```python\nprint("ready")\n```'},
    ]}


class ChecklistRenderingTests(unittest.TestCase):
    def test_normalizes_items_and_keeps_stable_ids(self):
        value = config()
        value['items'][0]['text'] = '  Clean plate.  '
        normalized = knowledge.validate_quiz(value)
        self.assertEqual(normalized['id'], 'before-print')
        self.assertEqual(normalized['items'][0], {'id': 'plate', 'text': 'Clean plate.'})
        self.assertEqual(normalized['hint'], '')
        value['items'].reverse()
        self.assertEqual([item['id'] for item in knowledge.validate_quiz(value)['items']], ['filament', 'plate'])

    def test_rejects_invalid_list_and_item_ids(self):
        for identifier in ('', 'with space', '<script>', 'a' * 81, None, True):
            for field in ('list', 'item'):
                value = config()
                if field == 'list':
                    value['id'] = identifier
                else:
                    value['items'][0]['id'] = identifier
                with self.subTest(identifier=identifier, field=field), self.assertRaises(ValueError):
                    knowledge.validate_quiz(value)
        value = config()
        value['items'][1]['id'] = 'plate'
        with self.assertRaisesRegex(ValueError, 'unique'):
            knowledge.validate_quiz(value)

    def test_rejects_missing_empty_or_excessive_items(self):
        for items in (None, [], ['text'], [None], [{'id': 'a', 'text': ''}],
                      [{'id': 'a', 'text': 42}], [{'id': 'a', 'text': 'x' * 4001}],
                      [{'id': f'item-{i}', 'text': 'A'} for i in range(101)]):
            value = config()
            value['items'] = items
            with self.subTest(items=repr(items)[:80]), self.assertRaises(ValueError):
                knowledge.validate_quiz(value)

    def test_renders_markdown_and_checkboxes_without_javascript(self):
        body, _ = main.render_markdown('```quiz\n' + json.dumps(config()) + '\n```')
        self.assertIn('data-quiz-config=', body)
        self.assertEqual(body.count('type="checkbox"'), 2)
        for fragment in ('checklist-items', '<strong>plate</strong>', '<code>PETG</code>', 'language-python'):
            self.assertIn(fragment, body)
        self.assertNotIn('checked=', body)
        nested, _ = main.render_markdown('````markdown\n```quiz\n' + json.dumps(config()) + '\n```\n````')
        self.assertNotIn('data-quiz-config=', nested)

    def test_item_markdown_filters_html_and_unsafe_links(self):
        value = config()
        value['items'][0]['text'] = '<script>alert(1)</script>\n\n[Bad](javascript:alert(1))'
        body = knowledge.render_quiz(value)
        self.assertNotIn('<script>', body)
        self.assertNotIn('href="javascript:', body)
        self.assertIn('&lt;script&gt;', body)


class ChecklistContentTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_category_pages.CategoryPageTests('test_loaded_categories_have_urls')
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()

    def test_checker_reports_duplicate_ids_within_one_article_only(self):
        spec = importlib.util.spec_from_file_location('checklists_checker', Path('tools/check_content.py'))
        checker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(checker)
        block = '```quiz\n' + json.dumps(config()) + '\n```\n'
        root = Path(main.ARTICLES_DIR) / '01-course'
        article = root / '00-intro.md'
        article.write_text('# Introduction\n\n' + block + '\n' + block, encoding='utf-8')
        self.assertTrue(any('duplicate checklist id' in message for _, _, message in checker.check_content()))
        article.write_text('# Introduction\n\n' + block, encoding='utf-8')
        (root / '35-other.md').write_text('# Other\n\n' + block, encoding='utf-8')
        self.assertFalse(any('duplicate checklist id' in message for _, _, message in checker.check_content()))


if __name__ == '__main__':
    unittest.main()
