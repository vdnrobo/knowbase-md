"""Optional end-to-end check. All file writes are confined to TemporaryDirectory.

Run with Python Playwright installed, or set PLAYWRIGHT_PYTHON_PATH to its target.
"""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import threading
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
if os.environ.get('PLAYWRIGHT_PYTHON_PATH'):
    sys.path.insert(0, os.environ['PLAYWRIGHT_PYTHON_PATH'])
from playwright.async_api import async_playwright
from editor_app.server import make_server


def fixture(root):
    (root / 'articles/03-site-manual').mkdir(parents=True)
    (root / 'articles/03-site-manual/category.txt').write_text('Возможности сайта', encoding='utf-8')
    for category, article in [('03-site-manual', '00-engine-demo.md'), ('02-BOOBA', '00-links.md')]:
        source = ROOT / 'articles' / category
        target = root / 'articles' / category
        target.mkdir(parents=True, exist_ok=True)
        text = (source / article).read_text(encoding='utf-8')
        if category == '03-site-manual':
            text += r'''

## Скобки и формулы {#preview-math-check}

Обычный текст (в круглых скобках) и [в квадратных скобках].

Настоящие формулы: $x+1$ и \(y+2\).

$$z=3$$

\[w=4\]

## Глоссарий {#preview-glossary-check}

[[editor-inline-code]] [[editor-inline-code|`read()`]]

!!! note
    **Экранирование: \*текст\* &amp; &#60;tag&#62;** и [a &amp; b](/target).
'''
        (target / article).write_text(text, encoding='utf-8')
        if (source / 'category.txt').exists(): shutil.copy2(source / 'category.txt', target / 'category.txt')
        for name in re.findall(r'!?\[[^\]]*\]\(([^)]+)\)', text):
            if not name.startswith(('files/', 'media/')): continue
            path = Path(unquote(name))
            if (source / path).is_file():
                (target / path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source / path, target / path)
    shutil.copy2(ROOT / 'favicon.ico', root / 'favicon.ico')
    shutil.copy2(ROOT / 'main.py', root / 'main.py')
    shutil.copytree(ROOT / 'static', root / 'static')
    glossary = ROOT / 'articles/glossary.json'
    if glossary.exists(): shutil.copy2(glossary, root / 'articles/glossary.json')
    glossary_file = root / 'articles/glossary.json'
    terms = json.loads(glossary_file.read_text(encoding='utf-8')) if glossary_file.exists() else {}
    terms['editor-inline-code'] = {'title': '`Pin<T>`', 'definition': 'Вызов `foo(<x>)` и ``a`b``. <img src=x onerror=alert(1)>', 'url': ''}
    glossary_file.write_text(json.dumps(terms, ensure_ascii=False), encoding='utf-8')


async def run():
    original = ROOT / 'articles/03-site-manual/00-engine-demo.md'
    before = hashlib.sha256(original.read_bytes()).hexdigest()
    with tempfile.TemporaryDirectory(prefix='knowbase-editor-e2e-') as directory:
        sandbox = Path(directory); root = sandbox / 'project'; fixture(root)
        models = sandbox / 'models'; models.mkdir()
        shutil.copy2(ROOT / 'articles/02-BOOBA/files/wheel_3.0.0.stp', models / 'wheel_3.0.1.stp')
        shutil.copy2(ROOT / 'articles/02-BOOBA/files/wheel unpolygonized_2.1.0.stp', models / 'wheel unpolygonized_2.1.0.stp')
        image = sandbox / 'sample.svg'
        image.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="90" height="60"><rect width="90" height="60" fill="#4d6bd6"/></svg>')
        server = make_server(root, 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        out = Path(os.environ.get('TEMP', directory)) / 'knowbase-editor-e2e'; out.mkdir(exist_ok=True)
        try:
            async with async_playwright() as p:
                browser = await p.chromium.launch(channel='msedge', headless=True)
                page = await browser.new_page(viewport={'width': 1440, 'height': 1000})
                errors, external = [], []
                page.on('pageerror', lambda e: errors.append(str(e)))
                async def report_error(response):
                    if response.status >= 400 and '/api/' in response.url:
                        print('RPC ERROR', response.status, await response.text(), flush=True)
                page.on('response', report_error)
                page.on('request', lambda req: external.append(req.url) if not req.url.startswith(('http://127.0.0.1:', 'data:', 'blob:')) else None)
                await page.goto(f'http://127.0.0.1:{server.server_port}/', wait_until='networkidle')
                await page.wait_for_function("() => document.querySelector('#save-status').textContent === 'Готово'")
                await page.locator('[data-open="articles/03-site-manual/00-engine-demo.md"]').click()
                await page.wait_for_selector('.rich-tab-group')
                assert await page.locator('.rich-quiz').count() == 2
                assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                await page.screenshot(path=str(out / 'editor-desktop.png'))
                await page.locator('[data-view=preview]').click()
                await page.wait_for_timeout(1500)
                assert await page.frame_locator('#preview-pane').locator('.tabbed-set').count() == 2
                assert await page.frame_locator('#preview-pane').locator('.quiz-block').count() == 2
                preview_frame = await (await page.query_selector('#preview-pane')).content_frame()
                await preview_frame.wait_for_function("() => document.querySelectorAll('#preview-math-check + p + p mjx-container').length === 2")
                regular = preview_frame.locator('#preview-math-check + p')
                assert await regular.inner_text() == 'Обычный текст (в круглых скобках) и [в квадратных скобках].'
                assert await regular.locator('mjx-container').count() == 0
                assert await preview_frame.locator('#preview-math-check ~ mjx-container[display=true], #preview-math-check ~ p mjx-container[display=true]').count() == 2
                term = preview_frame.locator('#preview-glossary-check + p .glossary-term').first
                assert await term.locator('code').inner_text() == 'Pin<T>'
                await term.click()
                glossary_modal = preview_frame.locator('.reader-dialog')
                assert await glossary_modal.locator('h2 code').inner_text() == 'Pin<T>'
                assert await glossary_modal.locator('.reader-dialog-body code').all_inner_texts() == ['foo(<x>)', 'a`b']
                assert '<img src=x onerror=alert(1)>' in await glossary_modal.locator('.reader-dialog-body').inner_text()
                assert await glossary_modal.locator('img:not(.ui-icon), script').count() == 0
                await glossary_modal.locator('[aria-label="Закрыть"]').click()
                await page.screenshot(path=str(out / 'preview-desktop.png'))
                await page.locator('[data-view=visual]').click()
                await page.locator('#rich-editor .ProseMirror > p').last.click()
                await page.keyboard.press('Control+End')
                await page.keyboard.press('Enter')
                await page.keyboard.type('EDITOR_TEST_548')
                assert 'EDITOR_TEST_548' in await page.locator('#rich-editor .ProseMirror').inner_text()
                await page.keyboard.press('Control+s')
                await page.wait_for_selector('#modal[open]')
                await page.locator('[data-modal=without]').click()
                await page.wait_for_function("() => document.querySelector('#save-status').textContent === 'Сохранено'")
                content = (root / 'articles/03-site-manual/00-engine-demo.md').read_text(encoding='utf-8')
                assert 'EDITOR_TEST_548' in content.replace('\\_', '_')
                assert '{#' in content

                await page.locator('[data-command=insert]').click()
                await page.locator('[data-insert=quiz]').click()
                await page.locator('#modal [name=question]').fill('Как работает **самопроверка**?')
                await page.locator('#modal [name=option-0]').fill('Правильно')
                await page.locator('#modal [name=option-1]').fill('Неправильно')
                await page.locator('#modal [data-modal=apply]').click()
                await page.wait_for_function("() => document.querySelectorAll('.rich-quiz').length === 3")
                await page.locator('[data-command=insert]').click()
                await page.locator('[data-insert=footnote]').click()
                await page.locator('#modal [name=id]').fill('editor-note')
                await page.locator('#modal [name=source]').fill('Пояснение с **выделением** и `кодом`.')
                await page.locator('#modal [data-modal=apply]').click()
                await page.wait_for_selector('.rich-footnoteDefinition')

                await page.locator('[data-command=image]').click()
                async with page.expect_file_chooser() as chooser:
                    await page.locator('#choose-image').click()
                await (await chooser.value).set_files(str(image))
                await page.wait_for_function("() => document.querySelector('#modal [name=src]').value.includes('sample.svg')")
                await page.locator('#modal [name=alt]').fill('Тестовое изображение')
                await page.locator('#modal [data-modal=apply]').click()
                assert (root / 'articles/03-site-manual/media/sample.svg').exists()
                await page.locator('[data-view=source]').click()
                assert 'editor-note' in await page.locator('.cm-content').inner_text()
                await page.locator('[data-view=visual]').click()
                await page.keyboard.press('Control+s')
                await page.wait_for_selector('#modal[open]')
                await page.locator('#modal [name=note]').fill('Добавлены задания и сноски.')
                await page.locator('#modal [data-modal=with]').click()
                await page.wait_for_function("() => document.querySelector('#save-status').textContent === 'Сохранено'")
                content = (root / 'articles/03-site-manual/00-engine-demo.md').read_text(encoding='utf-8')
                assert '[^editor-note]' in content and 'Добавлены задания и сноски.' in content
                assert 'Самопроверка' not in errors

                await page.locator('[data-action=deploy]').click()
                await page.locator('#modal [name=host]').fill('example.org')
                await page.locator('#modal [name=login]').fill('editor')
                await page.locator('#modal [name=password]').fill('do-not-store-this-password')
                await page.locator('#modal [name=ignored][value="articles/03-site-manual/00-engine-demo.md"]').check()
                await page.locator('#modal [data-modal=profile]').click()
                await page.wait_for_function("() => document.querySelector('#toast').textContent === 'Подключение и исключения сохранены'")
                profile = (root / 'data/editor/deploy-profile.json').read_text()
                assert 'do-not-store-this-password' not in profile
                assert json.loads(profile)['ignored_articles'] == ['articles/03-site-manual/00-engine-demo.md']
                await page.locator('[data-action=deploy]').click()
                assert await page.locator('#modal [name=ignored][value="articles/03-site-manual/00-engine-demo.md"]').is_checked()
                assert await page.locator('#modal [name=article][value="articles/03-site-manual/00-engine-demo.md"]').is_disabled()
                await page.screenshot(path=str(out / 'publish-exclusions.png'))
                await page.locator('#modal-close').click()

                await page.locator('[data-action=booba]').click()
                await page.locator('#modal [data-remove-source="1"]').click()
                await page.locator('#modal [name=source-0]').fill(str(models))
                await page.locator('#modal [data-modal=scan]').click()
                await page.wait_for_selector('[data-render-part]', timeout=20000)
                assert await page.locator('.booba-row').filter(has_text='Старая версия').count() >= 1
                render = page.locator('[data-render-part]').first
                await render.click()
                try:
                    await page.wait_for_function("() => [...document.querySelectorAll('[data-render-status]')].some(n=>n.textContent==='Готово')", timeout=90000)
                except Exception:
                    print('CAD diagnostics:', await page.locator('#toast').inner_text(), errors)
                    await page.screenshot(path=str(out / 'booba-error.png'))
                    raise
                preview = page.locator('[data-preview-part]').first
                assert await preview.evaluate('(im)=>im.complete && im.naturalWidth===1024 && im.naturalHeight===768')
                await preview.scroll_into_view_if_needed()
                occupied = await preview.evaluate('''im => {
                    const c=document.createElement('canvas'); c.width=1024;c.height=768;
                    const x=c.getContext('2d');x.drawImage(im,0,0);
                    const p=x.getImageData(0,0,1024,768).data, counts=[0,0,0,0];
                    for(let y=0;y<768;y++) for(let col=0;col<1024;col++) {
                        const i=(y*1024+col)*4;
                        if(p[i+3]>200 && Math.max(p[i],p[i+1],p[i+2])-Math.min(p[i],p[i+1],p[i+2])>20)
                            counts[(y>=384?2:0)+(col>=512?1:0)]++;
                    }
                    return counts;
                }''')
                assert all(n > 500 for n in occupied), occupied
                await page.screenshot(path=str(out / 'booba-preview.png'))
                await page.locator('#modal [data-modal=apply]').click()
                await page.wait_for_selector('[data-modal=yes]')
                await page.locator('[data-modal=yes]').click()
                try:
                    await page.wait_for_selector('[data-modal=skip]', timeout=30000)
                except Exception:
                    print('Apply diagnostics:', await page.locator('#toast').inner_text(), await page.locator('#save-status').inner_text(), errors)
                    await page.screenshot(path=str(out / 'booba-apply-error.png'))
                    raise
                await page.locator('[data-modal=skip]').click()
                assert (root / 'articles/02-BOOBA/files/wheel_3.0.1.stp').exists()

                await page.set_viewport_size({'width': 768, 'height': 900})
                assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                await page.screenshot(path=str(out / 'editor-tablet.png'))
                await page.set_viewport_size({'width': 390, 'height': 844})
                assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                await page.locator('.workspace-heading [data-action=catalog]').click()
                assert await page.locator('.sidebar').is_visible()
                await page.locator('.sidebar [data-action=catalog]').click()
                assert not await page.locator('.sidebar').is_visible()
                await page.screenshot(path=str(out / 'editor-mobile.png'))
                await page.set_viewport_size({'width': 320, 'height': 720})
                assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                await page.locator('[data-action=theme]').click()
                assert await page.locator('html').get_attribute('data-dark') == 'true'
                await page.screenshot(path=str(out / 'editor-mobile-dark.png'))
                assert not errors, errors
                assert not external, external
                await browser.close()
                print('Browser checks passed: demo, editing, save, quiz, footnote, image, ignores, BOOBA STEP, mobile and offline.')
        finally:
            server.shutdown();server.app.close();server.server_close();thread.join()
        assert hashlib.sha256(original.read_bytes()).hexdigest() == before


if __name__ == '__main__':
    asyncio.run(run())
