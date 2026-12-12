import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { build } from 'esbuild';

let playwright;
try {
  const module = await import(process.env.PLAYWRIGHT_MODULE ? pathToFileURL(process.env.PLAYWRIGHT_MODULE).href : 'playwright');
  playwright = module.inprocess?.playwright || module.default?.inprocess?.playwright || module;
}
catch { /* Browser coverage is optional where Playwright is not installed. */ }

test('rich editor browser contract, NodeViews, source safety and article-switch history', { skip: !playwright, timeout: 90000 }, async t => {
  const bundle = await build({ entryPoints: [new URL('./rich-editor.js', import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1')], bundle: true, write: false, format: 'iife', globalName: 'RichEditor', target: 'es2022' });
  const browser = await playwright.chromium.launch({ headless: true, ...(process.env.PLAYWRIGHT_EXECUTABLE_PATH ? { executablePath: process.env.PLAYWRIGHT_EXECUTABLE_PATH } : {}) });
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 1200, height: 850 } });
  page.setDefaultTimeout(10000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.setContent('<!doctype html><meta charset="utf-8"><style>[hidden]{display:none!important}.rich-atom{max-width:100%}pre{white-space:pre-wrap}.rich-tab-button[aria-selected=true]{font-weight:bold}</style><main id="editor"></main>');
  await page.addScriptTag({ content: bundle.outputFiles[0].text });
  const demo = readFileSync(new URL('../../articles/03-site-manual/00-engine-demo.md', import.meta.url), 'utf8');
  await page.evaluate(markdown => {
    window.changes = [];
    document.addEventListener('rich-editor:edit-tabs', event => window.tabsEventType = event.detail.node.type);
    window.rich = RichEditor.createRichEditor(document.querySelector('#editor'), {
      markdown, onChange: value => changes.push(value.markdown),
      onEditQuiz: target => window.quizTarget = target,
      onEditMath: target => window.mathTarget = target,
      onEditImage: target => window.imageTarget = target,
      onEditFootnote: target => window.footnoteTarget = target,
      onEditGlossary: target => window.glossaryTarget = target,
      onEditRaw: target => window.rawTarget = target,
      onEditTabs: target => window.tabsTarget = target,
    });
  }, demo);
  await page.waitForTimeout(50);
  assert.equal(await page.evaluate(() => { rich.editor.state.doc.check(); return true; }), true);
  assert.equal(await page.locator('.rich-tab-group').count(), 2);
  const firstGroup = page.locator('.rich-tab-group').first();
  assert.equal(await firstGroup.locator('[role="tabpanel"]:visible').count(), 1);
  const original = await page.evaluate(() => rich.getMarkdown());
  await firstGroup.getByRole('tab', { name: 'PlatformIO', exact: true }).click();
  assert.equal(await firstGroup.locator('[role="tabpanel"]:visible').count(), 1);
  assert.equal(await firstGroup.locator('[role="tabpanel"]:visible').getAttribute('aria-label'), 'PlatformIO');
  assert.equal(await page.evaluate(() => rich.getMarkdown()), original, 'active tab must not serialize');
  assert.equal(await page.evaluate(() => changes.length), 0, 'switching tabs is not a document edit');
  await firstGroup.locator('[role="tabpanel"]:visible h3').click();
  await page.keyboard.type('EDITED ');
  assert.ok((await page.evaluate(() => rich.getMarkdown())).includes('EDITED '), JSON.stringify(await page.evaluate(() => ({ active: document.activeElement.outerHTML.slice(0, 300), selection: rich.editor.state.selection.toJSON(), text: rich.editor.state.doc.textContent.slice(0, 300) }))));
  assert.ok((await firstGroup.locator('[role="tabpanel"]:visible').innerText()).includes('EDITED'));
  await firstGroup.getByRole('tab', { name: 'PlatformIO', exact: true }).focus();
  await page.keyboard.press('Home');
  assert.equal(await firstGroup.getByRole('tab').first().getAttribute('aria-selected'), 'true');

  await page.locator('.rich-quiz .rich-node-edit').first().click();
  assert.equal(await page.evaluate(() => quizTarget.node.type), 'quiz');
  assert.equal(await page.evaluate(() => quizTarget.update({ source: '{"type":"exercise","question":"Updated"}' })), true);
  assert.ok((await page.evaluate(() => rich.getMarkdown())).includes('Updated'));
  await page.locator('.rich-glossaryToken .rich-node-edit').first().click();
  assert.equal(await page.evaluate(() => glossaryTarget.update({ label: 'Новая подпись' })), true);
  assert.equal(await page.evaluate(() => glossaryTarget.update({ label: '`read(<x>)` <img src=x onerror=bad()>' })), true);
  assert.equal(await page.locator('.rich-glossaryToken code').first().innerText(), 'read(<x>)');
  assert.equal(await page.locator('.rich-glossaryToken img').count(), 0);
  assert.ok((await page.evaluate(() => rich.getMarkdown())).includes('`read(<x>)` <img src=x onerror=bad()>'));

  const headings = await page.evaluate(() => rich.getHeadings());
  assert.ok(headings.some(h => h.id === 'basics' && h.level === 2));

  await firstGroup.getByRole('button', { name: 'Вкладки', exact: true }).click();
  assert.equal(await page.evaluate(() => tabsTarget.node.type), 'tabGroup');
  assert.equal(await page.evaluate(() => tabsEventType), 'tabGroup');
  assert.equal(await page.evaluate(() => tabsTarget.node.content.length), 2);
  assert.equal(await page.evaluate(() => rich.editor.state.doc.nodeAt(tabsTarget.getPos()).type.name), 'tabGroup');
  assert.equal(await page.evaluate(() => tabsTarget.update({ newGroup: true })), true);
  const tabBodies = await page.evaluate(() => tabsTarget.node.content.map(panel => panel.content));
  await page.evaluate(() => {
    const pos = tabsTarget.getPos();
    const live = rich.editor.state.doc.nodeAt(pos);
    const json = live.toJSON();
    json.content.reverse();
    json.content.push({ type: 'tabPanel', attrs: { title: 'Added' }, content: [{ type: 'paragraph', content: [{ type: 'text', text: 'New panel' }] }] });
    rich.editor.view.dispatch(rich.editor.state.tr.replaceWith(pos, pos + live.nodeSize, rich.editor.schema.nodeFromJSON(json)));
  });
  assert.equal(await firstGroup.getByRole('tab').count(), 3);
  assert.equal(await firstGroup.getByRole('tab').first().innerText(), 'PlatformIO');
  await firstGroup.getByRole('button', { name: 'Вкладки', exact: true }).click();
  assert.deepEqual(await page.evaluate(() => tabsTarget.node.content.slice(0, 2).map(panel => panel.content)), tabBodies.reverse());
  await firstGroup.getByRole('tab', { name: 'Added', exact: true }).click();
  assert.ok((await firstGroup.locator('[role="tabpanel"]:visible').innerText()).includes('New panel'));
  await page.evaluate(() => {
    const pos = tabsTarget.getPos();
    const live = rich.editor.state.doc.nodeAt(pos);
    const json = live.toJSON(); json.content.pop();
    rich.editor.view.dispatch(rich.editor.state.tr.replaceWith(pos, pos + live.nodeSize, rich.editor.schema.nodeFromJSON(json)));
  });
  assert.equal(await firstGroup.locator('[role="tabpanel"]:visible').count(), 1);
  assert.equal(await firstGroup.getByRole('tab').count(), 2);

  const pencil = page.locator('.rich-glossaryToken .rich-icon-button').first();
  assert.equal(await pencil.innerText(), '');
  assert.equal(await pencil.getAttribute('aria-label'), 'Изменить');
  assert.equal(await pencil.getAttribute('title'), 'Изменить');
  assert.equal(await pencil.locator('svg[aria-hidden="true"]').count(), 1);
  assert.ok((await pencil.boundingBox()).width < 60);
  assert.equal(await page.locator('.rich-image .rich-node-edit').first().innerText(), 'Изменить изображение');

  await page.evaluate(() => rich.setMarkdown('````python linenums="1"\ndef total(values):\n    return sum(values)\n\n````\n'));
  assert.ok(await page.locator('pre code .hljs-keyword').count());
  assert.equal(await page.locator('pre code').textContent(), 'def total(values):\n    return sum(values)\n');
  assert.equal(await page.evaluate(() => rich.getMarkdown()), '````python linenums="1"\ndef total(values):\n    return sum(values)\n\n````\n');
  await page.locator('pre code').click();
  await page.keyboard.press('End');
  await page.keyboard.type(' # changed');
  assert.ok((await page.evaluate(() => rich.getMarkdown())).includes('# changed'));
  assert.ok(await page.locator('pre code .hljs-comment').count());
  await page.evaluate(() => rich.setMarkdown('```unknown-lang\n<unsafe>& source\n```\n'));
  assert.equal(await page.locator('pre code').textContent(), '<unsafe>& source');
  assert.ok((await page.evaluate(() => rich.getMarkdown())).startsWith('```unknown-lang\n'));

  await page.evaluate(() => rich.setMarkdown('Old article'));
  await page.evaluate(() => rich.editor.chain().focus('end').insertContent(' modified').run());
  const changeCount = await page.evaluate(() => changes.length);
  await page.evaluate(() => rich.setMarkdown('New article'));
  assert.equal(await page.evaluate(() => changes.length), changeCount, 'setMarkdown must suppress updates');
  await page.evaluate(() => rich.editor.commands.undo());
  assert.equal(await page.evaluate(() => rich.getMarkdown()), 'New article\n');
  await page.evaluate(() => rich.editor.chain().focus('end').insertContent(' edit').run());
  await page.evaluate(() => rich.editor.commands.undo());
  assert.equal(await page.evaluate(() => rich.getMarkdown()), 'New article\n');

  await page.evaluate(() => {
    rich.setMarkdown('Body');
    rich.editor.commands.setTextSelection(5);
    rich.applyFootnote({ id: 'note', source: 'First **definition**' });
    rich.applyFootnote({ id: 'note', source: 'Updated\n\nSecond paragraph', insertReference: false });
  });
  assert.match(await page.evaluate(() => rich.getMarkdown()), /Body\[\^note\]/);
  assert.equal(await page.locator('.rich-footnoteDefinition').count(), 1);
  await page.locator('.rich-footnoteReference .rich-node-edit').click();
  assert.equal(await page.evaluate(() => footnoteTarget.node.type), 'footnoteDefinition');
  assert.equal(await page.evaluate(() => footnoteTarget.update({ source: 'Edited in modal' })), true);

  await page.evaluate(() => rich.setMarkdown('<script>window.pwned = 1</script>\n\n[Unsafe](javascript:alert(1))\n\n![Unsafe](javascript:alert(2))\n\nInline <img src=x onerror="window.pwned=2">.'));
  assert.equal(await page.evaluate(() => window.pwned), undefined);
  assert.equal(await page.locator('#editor script, #editor [onerror], #editor img[src^="javascript:"], #editor a[href^="javascript:"]').count(), 0);
  await page.locator('.rich-rawBlock .rich-node-edit').first().click();
  assert.equal(await page.evaluate(() => rawTarget.update({ source: '<!-- preserved -->' })), true);

  await page.evaluate(() => {
    rich.setMarkdown('');
    rich.command('insertTabs', { panels: [{ title: 'One', markdown: '**Bold**' }, { title: 'Two', markdown: 'Other' }] });
    rich.command('insertCallout', { kind: 'warning', title: 'Title', markdown: '- Item' });
    rich.command('insertMath', { source: 'x^2', block: true });
    rich.command('insertQuiz', { config: { type: 'exercise', question: 'Question' } });
    rich.command('insertImage', { src: 'media/pic.png', width: 320 });
    rich.command('insertDownload', { href: 'files/a.py', label: 'File' });
    rich.command('insertRaw', { source: '<!-- raw -->' });
    rich.editor.state.doc.check();
  });
  assert.ok((await page.evaluate(() => rich.getMarkdown())).includes('=== "One"'));
  assert.ok((await page.evaluate(() => rich.getMarkdown())).includes('{width="320"}'));
  assert.ok((await page.evaluate(() => rich.getMarkdown())).includes('{.download}'));
  await page.setViewportSize({ width: 390, height: 844 });
  assert.ok(await page.locator('.rich-tab-group').first().isVisible());
  assert.equal(await page.evaluate(() => { rich.destroy(); return rich.editor.isDestroyed; }), true);
  assert.deepEqual(errors, []);
});
