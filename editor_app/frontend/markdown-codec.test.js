import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createMarkdownCodec, parseQuiz, safeUrl } from './markdown-codec.js';

const codec = createMarkdownCodec();
const walk = (node, type) => [node, ...(node.content || []).flatMap(child => walk(child))].filter(n => !type || n.type === type);
function roundTrip(source) {
  const json = codec.parse(source);
  const normalized = codec.serialize(json);
  assert.equal(codec.serialize(codec.parse(normalized)), normalized, 'normalized Markdown must be stable');
  return { json, normalized };
}

test('the entire approved demo survives normalized read/export', () => {
  const source = readFileSync(new URL('../../articles/03-site-manual/00-engine-demo.md', import.meta.url), 'utf8');
  const { json, normalized } = roundTrip(source);
  assert.equal(walk(json, 'quiz').length, 2);
  assert.equal(walk(json, 'tabGroup').length, 2);
  assert.equal(walk(json, 'tabPanel').length, 4);
  assert.equal(walk(json, 'callout').length, 6);
  assert.equal(walk(json, 'codeBlock').length, 25); // includes programs inside callouts and tabs
  assert.equal(walk(json, 'mathBlock').length, 2);
  assert.equal(walk(json, 'mathInline').length, 3);
  assert.equal(walk(json, 'image').length, 2);
  assert.equal(walk(json, 'table').length, 1);
  assert.ok(walk(json, 'heading').some(n => n.attrs.id === 'arduino-ide-example'));
  assert.ok(walk(json, 'glossaryToken').some(n => n.attrs.label));
  assert.ok(normalized.includes('````md\n```quiz'));
  assert.ok(normalized.includes('<!-- updated: 2026-11-24 -->'));
  assert.ok(normalized.includes('{.download}'));
  assert.equal(walk(codec.parse(normalized), 'text').map(n => n.text).join(''), walk(json, 'text').map(n => n.text).join(''));
  assert.deepEqual(walk(codec.parse(normalized), 'codeBlock').map(n => n.attrs.fence), walk(json, 'codeBlock').map(n => n.attrs.fence));
});

test('nested Python-Markdown containers and forced independent tab groups', () => {
  const source = '!!! warning "Outer"\n    === "One"\n        !!! tip\n            Nested **text**.\n\n    === "Two"\n        Other.\n\n===! "Independent"\n    Last.\n\n===! "Also independent"\n    Final.\n';
  const { json, normalized } = roundTrip(source);
  assert.equal(walk(json, 'callout').length, 2);
  assert.equal(walk(json, 'tabGroup').length, 3);
  assert.equal(walk(json, 'tabPanel').length, 4);
  assert.ok(normalized.includes('===! "Also independent"'));
});

test('escaped punctuation and entities in nested containers remain literal formatted text', () => {
  const indent = value => value.split('\n').map(line => line ? `    ${line}` : '').join('\n');
  for (const wrap of [body => `!!! note\n${indent(body)}`, body => `=== "One"\n${indent(body)}`, body => `!!! tip\n${indent(`=== "Nested"\n${indent(body)}`)}`]) {
    const source = wrap('**Escaped \\*literal\\* &amp; &#60;tag&#x3E;** and [a &amp; b](/target).\n\n\\_plain\\_ and \\`not code\\`.\n');
    const { json, normalized } = roundTrip(source);
    const nodes = walk(json, 'text');
    const content = nodes.map(n => n.text).join('');
    assert.ok(content.includes('Escaped *literal* & <tag>'));
    assert.ok(content.includes('a & b'));
    assert.ok(content.includes('_plain_ and `not code`.'));
    assert.ok(nodes.some(n => n.text.includes('literal') && n.marks?.some(m => m.type === 'bold')));
    assert.ok(nodes.some(n => n.text.includes('&') && n.marks?.some(m => m.type === 'link' && m.attrs.href === '/target')));
    assert.equal(walk(json, 'rawInline').length, 0);
    assert.equal(nodes.filter(n => n.marks?.some(m => m.type === 'code')).length, 0);
    assert.equal(walk(codec.parse(normalized), 'rawInline').length, 0);
  }
});

test('fence characters, lengths, info strings and literal examples survive', () => {
  const source = '`````md extra\n```quiz\n{"type":"exercise","question":"Literal"}\n```\n=== "Not a tab"\n    Text\n`````\n\n~~~~python linenums="1"\nprint("ok")\n~~~~\n';
  const { json, normalized } = roundTrip(source);
  assert.equal(walk(json, 'quiz').length, 0);
  assert.equal(walk(json, 'tabGroup').length, 0);
  assert.equal(walk(json, 'codeBlock').length, 2);
  assert.ok(normalized.includes('`````md extra'));
  assert.ok(normalized.includes('~~~~python linenums="1"'));
});

test('invalid, unsupported and unclosed quizzes stay editable code source', () => {
  for (const value of ['{bad}', '{"type":"unknown","question":"X"}', '{"type":"choice","question":"X","correct":2,"options":["a","b"]}']) {
    const { json, normalized } = roundTrip('```quiz\n' + value + '\n```');
    assert.equal(walk(json, 'quiz').length, 0);
    assert.ok(normalized.includes(value));
  }
  const json = codec.parse('!!! note\n    ```quiz\n    {"type":"exercise","question":"Unclosed"}\n');
  assert.equal(walk(json, 'quiz').length, 0);
});

test('footnote references, unused definitions and multiline nested definition bodies', () => {
  const source = 'Text[^n] and again[^n], unknown[^missing].\n\n[^n]: First **paragraph**.\n\n    Second paragraph.\n\n    - Item\n\n    ```python\n    print(1)\n    ```\n\n[^unused]: Keep this too.\n';
  const { json, normalized } = roundTrip(source);
  assert.equal(walk(json, 'footnoteReference').length, 3);
  const definitions = walk(json, 'footnoteDefinition');
  assert.equal(definitions.length, 2);
  assert.ok(definitions[0].attrs.source.includes('Second paragraph.\n\n- Item'));
  assert.ok(normalized.includes('[^unused]: Keep this too.'));
});

test('headings, rich links, image widths, attributes, glossary and math', () => {
  const source = '## **Heading** {#stable}\n\n[**Download** `file`](files/x.py "Title"){.download target="_blank"}\n\n![Alt](media/x.png){width="320" .wide}\n\n[[key]] [[other|Label]] $x^2$ and `[[literal]]` and [\u005b[key]\u005d](/url).\n';
  const { json, normalized } = roundTrip(source);
  assert.equal(walk(json, 'heading')[0].attrs.id, 'stable');
  assert.equal(walk(json, 'image')[0].attrs.width, '320');
  assert.ok(normalized.includes('{width="320" .wide}'));
  assert.ok(normalized.includes('{.download target="_blank"}'));
  assert.equal(walk(json, 'glossaryToken').length, 2);
  assert.ok(walk(json, 'text').some(n => n.text === 'file' && n.marks?.some(m => m.type === 'code')));
});

test('table alignment, formatted cells, image attributes and literal pipes', () => {
  const source = '| **A** | B |\n| :--- | ---: |\n| `a\\|b` | ![X](x.png){width=40} |\n';
  const { json, normalized } = roundTrip(source);
  assert.equal(walk(json, 'tableHeader')[0].attrs.align, 'left');
  assert.equal(walk(json, 'tableHeader')[1].attrs.align, 'right');
  assert.equal(walk(codec.parse(normalized), 'tableCell').length, 2);
  assert.ok(walk(codec.parse(normalized), 'text').some(n => n.text === 'a|b'));
});

test('raw HTML is source, reference definitions and unsupported blocks are not dropped', () => {
  const source = '<script>alert(1)</script>\n\nText <img src=x onerror=alert(2)> here.\n\n[Use][id]\n\n[id]: /target "Title"\n\n[unused]: /other\n\nTerm\n: Definition\n\n*[ABC]: Expanded\n';
  const { json, normalized } = roundTrip(source);
  assert.ok(walk(json, 'rawInline').length);
  assert.ok(walk(json, 'rawBlock').length >= 3);
  assert.ok(normalized.includes('[unused]: /other'));
  assert.ok(normalized.includes('*[ABC]: Expanded'));
  assert.ok(normalized.includes('Term\n: Definition'));
});

test('safe preview URLs do not change authoritative source URLs', () => {
  for (const value of ['javascript:alert(1)', 'data:image/svg+xml,evil', '//evil.test/x', '\\evil', 'java\nscript:x']) assert.equal(safeUrl(value, true), '');
  for (const value of ['/media/a.png', 'media/a.png', 'https://example.org/a.png', '#anchor']) assert.equal(safeUrl(value, true), value);
  const { normalized } = roundTrip('[Unsafe](javascript:alert(1)) ![Unsafe](data:image/svg+xml,evil)');
  assert.ok(normalized.includes('javascript:alert(1)'));
  assert.ok(normalized.includes('data:image/svg+xml,evil'));
});

test('quiz validation matches supported server formats without discarding source fields', () => {
  assert.ok(parseQuiz('{"type":"exercise","question":"Q","future":true}'));
  assert.ok(parseQuiz('{"type":"checklist","question":"Q","id":"check","items":[{"id":"a","text":"A"}]}'));
  assert.equal(parseQuiz('{"type":"checklist","question":"Q","id":"check","items":[{"id":"a","text":"A"},{"id":"a","text":"B"}]}'), null);
});

test('unknown schema nodes fail explicitly instead of silently losing content', () => {
  assert.throws(() => codec.serialize({ type: 'doc', content: [{ type: 'futureWidget' }] }), /Cannot export/);
});

test('trailing blank lines in fenced code are content, not closing-fence separators', () => {
  const { json, normalized } = roundTrip('```python\nline\n\n\n```\n');
  assert.equal(walk(json, 'codeBlock')[0].content[0].text, 'line\n\n');
  assert.equal(walk(codec.parse(normalized), 'codeBlock')[0].content[0].text, 'line\n\n');
});

test('editing width and download attributes preserves unrelated source attributes', () => {
  const json = codec.parse('![Alt](image.png){width=100 .wide}\n\n[Link](/file){.download target="_blank"}');
  walk(json, 'image')[0].attrs.width = 640;
  walk(json, 'text').find(n => n.marks?.some(m => m.type === 'link')).marks.find(m => m.type === 'link').attrs.download = false;
  const normalized = codec.serialize(json);
  assert.ok(normalized.includes('{width="640" .wide}'));
  assert.ok(normalized.includes('{target="_blank"}'));
  assert.ok(!normalized.includes('.download'));
});

test('literal entities and block-like prose do not turn into syntax on export', () => {
  for (const source of ['&amp;copy;', '\\---', '\\=== "Not a tab"', '\\!!! note', '&#32;   Literal indentation']) {
    const { json, normalized } = roundTrip(source);
    assert.equal(walk(codec.parse(normalized), 'paragraph').length, 1);
    assert.deepEqual(walk(codec.parse(normalized), 'text').map(n => n.text), walk(json, 'text').map(n => n.text));
  }
  assert.ok(roundTrip('[TOC]').normalized.includes('[TOC]'));
});

test('nested emphasis and formatted link boundaries round-trip', () => {
  for (const source of ['**bold *and italic* end**', '*one **two** three*', '**a** **b**', '[**a** *b* `c`](/url)']) roundTrip(source);
});

test('reference links in containers resolve definitions declared later in the document', () => {
  const source = '=== "Tab"\n    [From tab][later]\n\n!!! note\n    [From callout][later]\n\n[later]: /target "Title"\n';
  const { json, normalized } = roundTrip(source);
  const links = walk(json, 'text').filter(n => n.marks?.some(m => m.type === 'link'));
  assert.equal(links.length, 2);
  assert.ok(normalized.includes('[From tab](</target> "Title")'));
  assert.ok(normalized.includes('[later]: /target "Title"'));
});

test('merged or multi-paragraph tables use a lossless editable HTML source fallback', () => {
  const json = { type: 'doc', content: [{ type: 'table', content: [{ type: 'tableRow', content: [{ type: 'tableCell', attrs: { colspan: 2, rowspan: 1, align: 'right' }, content: [
    { type: 'paragraph', content: [{ type: 'text', text: 'Bold', marks: [{ type: 'bold' }] }] },
    { type: 'paragraph', content: [{ type: 'text', text: 'Second paragraph' }] },
  ] }] }] }] };
  const source = codec.serialize(json);
  assert.ok(source.includes('colspan="2"'));
  assert.ok(source.includes('**Bold**\n\nSecond paragraph'));
  assert.equal(codec.parse(source).content[0].type, 'rawBlock');
  assert.equal(codec.serialize(codec.parse(source)), source);
});
