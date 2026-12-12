import { Editor, Extension, Mark, Node } from '@tiptap/core';
import StarterKit from '@tiptap/starter-kit';
import { Table, TableRow, TableCell, TableHeader } from '@tiptap/extension-table';
import Image from '@tiptap/extension-image';
import CodeBlockLowlight from '@tiptap/extension-code-block-lowlight';
import { common, createLowlight } from 'lowlight';
import ini from 'highlight.js/lib/languages/ini';
import latex from 'highlight.js/lib/languages/latex';
import powershell from 'highlight.js/lib/languages/powershell';
import { createElement, Pencil } from 'lucide';
import { TextSelection } from '@tiptap/pm/state';
import { createMarkdownCodec, parseQuiz, safeUrl } from './markdown-codec.js';
import MarkdownIt from 'markdown-it';

const attrs = defaults => Object.fromEntries(Object.entries(defaults).map(([key, value]) => [key, { default: value, rendered: false }]));
const lowlight = createLowlight(common);
const glossaryMarkup = new MarkdownIt('zero').enable(['backticks', 'escape']);
lowlight.register({ ini, latex, powershell });

function element(tag, className, value) {
  const dom = document.createElement(tag);
  if (className) dom.className = className;
  if (value != null) dom.textContent = value;
  return dom;
}

function button(label, action) {
  const iconOnly = label === 'Изменить';
  const dom = element('button', iconOnly ? 'rich-node-edit rich-icon-button' : 'rich-node-edit', iconOnly ? null : label);
  dom.type = 'button';
  dom.title = label;
  dom.setAttribute('aria-label', label);
  if (iconOnly) {
    const icon = createElement(Pencil);
    icon.setAttribute('width', '14'); icon.setAttribute('height', '14');
    icon.setAttribute('aria-hidden', 'true'); icon.setAttribute('focusable', 'false');
    dom.append(icon);
  }
  dom.contentEditable = 'false';
  dom.addEventListener('mousedown', event => event.preventDefault());
  dom.addEventListener('click', action);
  return dom;
}

const softBreak = Node.create({
  name: 'softBreak', inline: true, group: 'inline', selectable: false,
  parseHTML: () => [{ tag: 'br[data-soft-break]' }],
  renderHTML: () => ['br', { 'data-soft-break': '' }],
});

// Link is deliberately local: unsafe destinations remain editable/exportable, never live.
const sourceLink = Mark.create({
  name: 'link', priority: 1000, inclusive: false,
  addAttributes: () => attrs({ href: '', title: null, download: false, attributeSource: '' }),
  parseHTML: () => [{ tag: 'a[href]', getAttrs: dom => ({ href: dom.getAttribute('href'), title: dom.getAttribute('title'), download: dom.hasAttribute('download') }) }],
  renderHTML: ({ mark }) => ['a', { href: safeUrl(mark.attrs.href) || undefined, title: mark.attrs.title || undefined,
    ...(mark.attrs.download ? { download: '', class: 'download' } : {}), rel: 'noopener noreferrer' }, 0],
  addCommands() {
    return {
      setLink: attributes => ({ commands }) => commands.setMark(this.name, attributes),
      toggleLink: attributes => ({ commands }) => commands.toggleMark(this.name, attributes, { extendEmptyMarkRange: true }),
      unsetLink: () => ({ commands }) => commands.unsetMark(this.name, { extendEmptyMarkRange: true }),
    };
  },
});

function tabExtensions(requestEdit) {
  const tabPanel = Node.create({
    name: 'tabPanel', content: 'block+', isolating: true,
    addAttributes: () => attrs({ title: 'Вкладка' }),
    parseHTML: () => [{ tag: 'section[data-tab-panel]', getAttrs: dom => ({ title: dom.getAttribute('data-title') || 'Вкладка' }) }],
    renderHTML: ({ node }) => ['section', { 'data-tab-panel': '', 'data-title': node.attrs.title }, 0],
    addNodeView() {
      return ({ node: initial }) => {
        let node = initial;
        const dom = element('section', 'rich-tab-panel'); dom.dataset.tabPanel = '';
        return { dom, contentDOM: dom,
          update(next) { if (next.type !== node.type) return false; node = next; return true; },
          // Visibility belongs to the parent NodeView, not the document/parser.
          ignoreMutation: mutation => mutation.type === 'attributes' && mutation.target === dom,
        };
      };
    },
  });
  const tabGroup = Node.create({
    name: 'tabGroup', group: 'block', content: 'tabPanel+', isolating: true, defining: true,
    addAttributes: () => attrs({ newGroup: false }),
    parseHTML: () => [{ tag: 'section[data-tab-group]' }],
    renderHTML: () => ['section', { 'data-tab-group': '' }, 0],
    addNodeView() {
      return ({ node: initial, editor, getPos }) => {
        let node = initial, active = 0;
        const dom = element('section', 'rich-tab-group');
        dom.dataset.tabGroup = '';
        const header = element('div', 'rich-tab-header');
        header.contentEditable = 'false';
        const bar = element('div', 'rich-tab-bar');
        bar.contentEditable = 'false';
        bar.setAttribute('role', 'tablist');
        const manage = button('Вкладки', () => requestEdit('tabs', node, getPos));
        manage.classList.add('rich-tabs-manage');
        header.append(bar, manage);
        const contentDOM = element('div', 'rich-tab-content');
        dom.append(header, contentDOM);
        const sync = () => {
          active = Math.min(active, node.childCount - 1);
          [...contentDOM.children].forEach((panel, index) => {
            if (panel.hidden !== (index !== active)) panel.hidden = index !== active;
            if (panel.getAttribute('role') !== 'tabpanel') panel.setAttribute('role', 'tabpanel');
            const label = node.maybeChild(index)?.attrs.title || 'Вкладка';
            if (panel.getAttribute('aria-label') !== label) panel.setAttribute('aria-label', label);
          });
          [...bar.querySelectorAll('[role="tab"]')].forEach((tab, index) => {
            tab.setAttribute('aria-selected', String(index === active));
            tab.tabIndex = index === active ? 0 : -1;
          });
        };
        const activate = (index, focus = false) => {
          active = index; sync();
          if (focus) bar.querySelectorAll('[role="tab"]')[index]?.focus();
          // A toolbar command must not edit a selection left in a hidden panel.
          const pos = getPos();
          if (typeof pos === 'number') {
            let offset = pos + 1;
            for (let i = 0; i < active; i++) offset += node.child(i).nodeSize;
            const selection = TextSelection.near(editor.state.doc.resolve(offset + 1));
            editor.view.dispatch(editor.state.tr.setSelection(selection).setMeta('addToHistory', false));
          }
        };
        const rebuild = () => {
          bar.replaceChildren();
          node.forEach((panel, offset, index) => {
            const tab = button(panel.attrs.title || 'Вкладка', () => activate(index));
            tab.className = 'rich-tab-button';
            tab.setAttribute('role', 'tab');
            tab.addEventListener('keydown', event => {
              let next;
              if (event.key === 'ArrowRight') next = (active + 1) % node.childCount;
              if (event.key === 'ArrowLeft') next = (active - 1 + node.childCount) % node.childCount;
              if (event.key === 'Home') next = 0;
              if (event.key === 'End') next = node.childCount - 1;
              if (next !== undefined) { event.preventDefault(); activate(next, true); }
            });
            tab.addEventListener('dblclick', () => {
              const pos = getPos();
              if (typeof pos !== 'number') return;
              const input = element('input', 'rich-tab-title');
              input.value = panel.attrs.title || '';
              tab.replaceWith(input); input.focus(); input.select();
              let done = false;
              const commit = cancel => {
                if (done) return; done = true;
                if (!cancel) editor.view.dispatch(editor.state.tr.setNodeMarkup(pos + 1 + offset, undefined, { ...panel.attrs, title: input.value }));
                rebuild();
              };
              input.addEventListener('blur', () => commit(false));
              input.addEventListener('keydown', event => {
                if (event.key === 'Enter' || event.key === 'Escape') { event.preventDefault(); commit(event.key === 'Escape'); }
              });
            });
            bar.append(tab);
          });
          sync();
        };
        const observer = new MutationObserver(() => sync());
        observer.observe(contentDOM, { childList: true });
        const revealSelection = () => {
          const pos = getPos();
          if (typeof pos !== 'number') return;
          const start = pos + 1;
          node.forEach((panel, offset, index) => {
            if (editor.state.selection.from > start + offset && editor.state.selection.from < start + offset + panel.nodeSize) active = index;
          });
          sync();
        };
        editor.on('selectionUpdate', revealSelection);
        rebuild();
        return { dom, contentDOM,
          update(next) { if (next.type !== node.type) return false; node = next; rebuild(); return true; },
          stopEvent: event => header.contains(event.target),
          ignoreMutation: mutation => header.contains(mutation.target) || (mutation.type === 'attributes' && ['hidden', 'role', 'aria-label'].includes(mutation.attributeName)),
          destroy() { observer.disconnect(); editor.off('selectionUpdate', revealSelection); },
        };
      };
    },
  });
  return [tabGroup, tabPanel];
}

function calloutExtension() {
  return Node.create({
    name: 'callout', group: 'block', content: 'block+', defining: true,
    addAttributes: () => attrs({ kind: 'note', title: null }),
    parseHTML: () => [{ tag: 'aside[data-callout]', getAttrs: dom => ({ kind: dom.getAttribute('data-callout'), title: dom.getAttribute('data-title') }) }],
    renderHTML: ({ node }) => ['aside', { 'data-callout': node.attrs.kind, 'data-title': node.attrs.title, class: `rich-callout ${node.attrs.kind}` }, 0],
    addNodeView() {
      return ({ node: initial, editor, getPos }) => {
        let node = initial;
        const dom = element('aside', 'rich-callout');
        const header = element('div', 'rich-callout-header');
        header.contentEditable = 'false';
        const kind = element('select', 'rich-callout-kind');
        kind.setAttribute('aria-label', 'Тип блока');
        const title = element('input', 'rich-callout-title');
        title.setAttribute('aria-label', 'Заголовок блока');
        const update = values => {
          const pos = getPos();
          if (typeof pos === 'number') editor.view.dispatch(editor.state.tr.setNodeMarkup(pos, undefined, { ...node.attrs, ...values }));
        };
        kind.addEventListener('change', () => update({ kind: kind.value }));
        title.addEventListener('change', () => update({ title: title.value || null }));
        header.append(kind, title);
        const contentDOM = element('div', 'rich-callout-content');
        dom.append(header, contentDOM);
        const sync = () => {
          dom.dataset.callout = node.attrs.kind;
          kind.replaceChildren(...[...new Set(['note', 'warning', 'example', 'tip', 'info', 'danger', 'success', node.attrs.kind])].map(value => {
            const option = element('option', '', { note: 'Важно', warning: 'Осторожно', example: 'Пример', tip: 'Совет', info: 'Информация', danger: 'Опасность', success: 'Готово' }[value] || value); option.value = value; return option;
          }));
          kind.value = node.attrs.kind;
          title.value = node.attrs.title ?? '';
        };
        sync();
        return { dom, contentDOM,
          update(next) { if (next.type !== node.type) return false; node = next; sync(); return true; },
          stopEvent: event => header.contains(event.target),
          ignoreMutation: mutation => header.contains(mutation.target) || (mutation.type === 'attributes' && mutation.target === dom),
        };
      };
    },
  });
}

// A whitelist DOM renderer for quiz prose: raw HTML, images, and custom blocks are text.
function previewMarkdown(codec, source, parent) {
  function render(node, into) {
    const a = node.attrs || {};
    if (node.type === 'text') {
      let target = into;
      for (const mark of node.marks || []) {
        const tag = { bold: 'strong', italic: 'em', strike: 's', code: 'code', link: 'a' }[mark.type];
        if (!tag) continue;
        const span = element(tag);
        if (tag === 'a') { span.href = safeUrl(mark.attrs?.href) || '#'; span.rel = 'noopener noreferrer'; }
        target.append(span); target = span;
      }
      target.append(document.createTextNode(node.text)); return;
    }
    if (node.type === 'hardBreak' || node.type === 'softBreak') { into.append(element('br')); return; }
    const tags = { paragraph: 'p', heading: `h${a.level || 3}`, blockquote: 'blockquote', bulletList: 'ul', orderedList: 'ol', listItem: 'li', codeBlock: 'pre', table: 'table', tableRow: 'tr', tableCell: 'td', tableHeader: 'th', horizontalRule: 'hr' };
    if (tags[node.type]) {
      const child = element(tags[node.type]);
      if (node.type === 'codeBlock') { child.textContent = node.content?.map(n => n.text || '').join('') || ''; }
      else for (const n of node.content || []) render(n, child);
      into.append(child); return;
    }
    into.append(document.createTextNode(a.source || a.label || a.alt || a.key || a.id || ''));
  }
  try { codec.parse(source).content.forEach(node => render(node, parent)); }
  catch { parent.textContent = source; }
}

function quizPreview(codec, source, dom) {
  const config = parseQuiz(source);
  if (!config) { dom.append(element('pre', 'rich-quiz-source', source)); return; }
  const question = element('div', 'rich-quiz-question');
  previewMarkdown(codec, config.question, question); dom.append(question);
  if (config.type === 'choice') {
    const list = element('ol', 'rich-quiz-options');
    config.options.forEach((option, index) => {
      const li = element('li');
      const label = element('label');
      const input = element('input'); input.type = 'radio'; input.value = String(index);
      input.addEventListener('change', () => {
        list.querySelectorAll('input').forEach(other => { other.checked = other === input; });
        list.dataset.correct = String(index === config.correct);
        status.textContent = index === config.correct ? 'Верно' : 'Попробуйте ещё раз';
      });
      label.append(input, document.createTextNode(option)); li.append(label); list.append(li);
    });
    const status = element('p', 'rich-quiz-status'); status.setAttribute('role', 'status');
    dom.append(list, status);
  }
  if (config.type === 'exercise') {
    const answer = element('textarea', 'rich-quiz-response'); answer.setAttribute('aria-label', 'Ваш ответ'); dom.append(answer);
  }
  if (config.type === 'checklist') {
    const list = element('ul', 'rich-checklist');
    config.items.forEach(item => {
      const li = element('li'); const label = element('label'); const input = element('input'); input.type = 'checkbox';
      const body = element('span'); previewMarkdown(codec, item.text, body); label.append(input, body); li.append(label); list.append(li);
    });
    dom.append(list);
  }
  for (const key of ['hint', 'answer']) {
    if (!config[key]) continue;
    const details = element('details', `rich-quiz-${key}`);
    details.append(element('summary', '', key === 'hint' ? 'Подсказка' : 'Ответ'));
    const body = element('div'); previewMarkdown(codec, config[key], body); details.append(body); dom.append(details);
  }
}

/**
 * No React, HTML insertion, metadata management, or external UI ownership.
 * Edit targets carry a live getPos/update/remove; stale targets return false.
 */
export function createRichEditor(mount, options = {}) {
  const codec = createMarkdownCodec();
  let editor;

  function requestEdit(kind, node, getPos) {
    let current = node;
    let locate = getPos;
    if (kind === 'footnote' && node.type.name === 'footnoteReference') {
      editor.state.doc.descendants((candidate, pos) => {
        if (candidate.type.name === 'footnoteDefinition' && candidate.attrs.id === node.attrs.id) {
          current = candidate;
          locate = () => {
            let found;
            editor.state.doc.descendants((n, p) => { if (n.type.name === 'footnoteDefinition' && n.attrs.id === node.attrs.id) found = p; });
            return found;
          };
        }
      });
    }
    const target = {
      node: current.toJSON(), attrs: { ...current.attrs }, pos: locate(), getPos: locate,
      update(values) {
        const pos = locate();
        if (typeof pos !== 'number' || editor.isDestroyed) return false;
        const live = editor.state.doc.nodeAt(pos);
        if (!live || live.type !== current.type) return false;
        editor.view.dispatch(editor.state.tr.setNodeMarkup(pos, undefined, { ...live.attrs, ...values })); return true;
      },
      remove() {
        const pos = locate();
        if (typeof pos !== 'number' || editor.isDestroyed) return false;
        const live = editor.state.doc.nodeAt(pos);
        if (!live || live.type !== current.type) return false;
        editor.view.dispatch(editor.state.tr.delete(pos, pos + live.nodeSize)); return true;
      },
    };
    options[`onEdit${kind[0].toUpperCase()}${kind.slice(1)}`]?.(target);
    mount.dispatchEvent(new CustomEvent(`rich-editor:edit-${kind}`, { detail: target, bubbles: true }));
    return target;
  }

  function atom(name, defaults, inline, editKind, render) {
    return Node.create({
      name, group: inline ? 'inline' : 'block', inline, atom: true, draggable: !inline,
      addAttributes: () => attrs(defaults),
      parseHTML: () => [{ tag: `${inline ? 'span' : 'div'}[data-rich-node="${name}"]`, getAttrs: dom => {
        try { return JSON.parse(dom.getAttribute('data-attrs') || '{}'); } catch { return {}; }
      } }],
      renderHTML: ({ node }) => [inline ? 'span' : 'div', { 'data-rich-node': name, 'data-attrs': JSON.stringify(node.attrs) }, node.attrs.source || node.attrs.label || node.attrs.key || node.attrs.id || ''],
      addNodeView() {
        return ({ node: initial, getPos }) => {
          let node = initial;
          const dom = element(inline ? 'span' : 'div', `rich-atom rich-${name}`);
          dom.dataset.richNode = name; dom.contentEditable = 'false';
          const draw = () => {
            dom.replaceChildren();
            const body = element(inline ? 'span' : 'div', 'rich-atom-body');
            render(node, body); dom.append(body);
            if (editKind && editKind !== 'raw') dom.append(button('Изменить', () => requestEdit(editKind, node, getPos)));
            if (editKind === 'raw') {
              dom.append(button('Изменить исходник', () => {
                requestEdit('raw', node, getPos);
                if (options.onEditRaw) return;
                const input = element('textarea', 'rich-raw-input'); input.value = node.attrs.source || '';
                const save = button('Применить', () => {
                  const pos = getPos();
                  if (typeof pos === 'number') editor.view.dispatch(editor.state.tr.setNodeMarkup(pos, undefined, { ...node.attrs, source: input.value }));
                });
                dom.replaceChildren(input, save, button('Отмена', draw)); input.focus();
              }));
            }
          };
          draw();
          return { dom,
            update(next) { if (next.type !== node.type) return false; node = next; draw(); return true; },
            stopEvent: () => true, ignoreMutation: () => true,
          };
        };
      },
    });
  }

  const image = Image.extend({
    addAttributes() {
      return { ...this.parent?.(), ...attrs({ width: null, attributeSource: '' }) };
    },
    renderHTML: ({ node }) => ['img', { src: safeUrl(node.attrs.src, true) || undefined, alt: node.attrs.alt || '', title: node.attrs.title || undefined,
      width: /^\d+$/.test(String(node.attrs.width)) ? node.attrs.width : undefined }],
    addNodeView() {
      return ({ node: initial, getPos }) => {
        let node = initial;
        const dom = element('span', 'rich-image'); dom.contentEditable = 'false';
        const draw = () => {
          const img = element('img');
          const resolved = options.resolveAssetUrl ? options.resolveAssetUrl(node.attrs.src) : node.attrs.src;
          const src = safeUrl(resolved, true);
          if (src) img.src = src;
          img.alt = node.attrs.alt || ''; img.title = node.attrs.title || '';
          img.style.maxWidth = '100%'; img.style.height = 'auto';
          if (/^\d+(?:\.\d+)?(?:px|%)?$/.test(String(node.attrs.width))) img.style.width = /^\d+(?:\.\d+)?$/.test(String(node.attrs.width)) ? `${node.attrs.width}px` : node.attrs.width;
          dom.replaceChildren(img, button('Изменить изображение', () => requestEdit('image', node, getPos)));
        };
        draw();
        return { dom, update(next) { if (next.type !== node.type) return false; node = next; draw(); return true; }, stopEvent: event => event.target.closest('button') != null, ignoreMutation: () => true };
      };
    },
  }).configure({ inline: true, allowBase64: false });

  const mathRender = block => (node, dom) => {
    const source = node.attrs.source || '';
    if (options.renderMath) { options.renderMath(source, { displayMode: block, element: dom }); return; }
    dom.textContent = block ? `\\[${source}\\]` : `\\(${source}\\)`;
    const mathjax = globalThis.MathJax;
    if (mathjax?.typesetPromise) Promise.resolve(mathjax.startup?.promise).then(() => {
      if (dom.isConnected) return mathjax.typesetPromise([dom]);
    }).catch(() => { dom.textContent = source; });
  };
  const alignment = { default: null, parseHTML: dom => dom.style.textAlign || null, renderHTML: a => a.align ? { style: `text-align: ${a.align}` } : {} };
  const tableCell = TableCell.extend({ addAttributes() { return { ...this.parent?.(), align: alignment }; } });
  const tableHeader = TableHeader.extend({ addAttributes() { return { ...this.parent?.(), align: alignment }; } });
  const sourceAttributes = Extension.create({
    name: 'markdownSourceAttributes',
    addGlobalAttributes: () => [
      { types: ['heading'], attributes: { id: { default: null, parseHTML: dom => dom.getAttribute('id'), renderHTML: a => a.id ? { id: a.id } : {} } } },
      { types: ['codeBlock'], attributes: attrs({ info: null, fence: '```', trailingNewline: true }) },
    ],
  });
  const extensions = [
    StarterKit.configure({ link: false, underline: false, codeBlock: false }), sourceLink, softBreak, sourceAttributes,
    CodeBlockLowlight.configure({ lowlight, defaultLanguage: 'plaintext' }),
    Table.configure({ resizable: false }), TableRow, tableCell, tableHeader, image,
    ...tabExtensions(requestEdit), calloutExtension(),
    atom('quiz', { source: '{}', fence: '```' }, false, 'quiz', (node, dom) => quizPreview(codec, node.attrs.source, dom)),
    atom('mathInline', { source: '' }, true, 'math', mathRender(false)),
    atom('mathBlock', { source: '' }, false, 'math', mathRender(true)),
    atom('glossaryToken', { key: '', label: null }, true, 'glossary', (node, dom) => { dom.innerHTML = glossaryMarkup.renderInline(node.attrs.label ?? node.attrs.key); dom.title = node.attrs.key; }),
    atom('footnoteReference', { id: '' }, true, 'footnote', (node, dom) => dom.append(element('sup', '', `[^${node.attrs.id}]`))),
    atom('footnoteDefinition', { id: '', source: '' }, false, 'footnote', (node, dom) => { dom.append(element('strong', '', `[^${node.attrs.id}]:`), element('pre', '', node.attrs.source)); }),
    atom('rawBlock', { source: '' }, false, 'raw', (node, dom) => dom.append(element('pre', 'rich-raw-source', node.attrs.source))),
    atom('rawInline', { source: '' }, true, 'raw', (node, dom) => dom.append(element('code', 'rich-raw-source', node.attrs.source))),
  ];

  function validate(json) {
    const doc = editor.schema.nodeFromJSON(json);
    doc.check();
    return doc;
  }

  editor = new Editor({
    element: mount, extensions, content: codec.parse(options.markdown || ''),
    editable: options.editable !== false,
    editorProps: { attributes: { class: 'rich-editor-content', ...(options.attributes || {}) },
      handleClick: (view, pos, event) => {
        const anchor = event.target.closest('a');
        if (anchor) { event.preventDefault(); return true; }
        return false;
      },
    },
    onUpdate: ({ editor: instance }) => {
      try { options.onChange?.({ markdown: codec.serialize(instance.getJSON()), json: instance.getJSON(), editor: instance }); }
      catch (error) {
        options.onError?.(error);
        mount.dispatchEvent(new CustomEvent('rich-editor:error', { detail: error, bubbles: true }));
      }
    },
    onSelectionUpdate: ({ editor: instance }) => options.onSelectionChange?.({ editor: instance }),
  });

  function applyFootnote({ id, source = '', insertReference = true } = {}) {
    if (typeof id !== 'string' || !id.trim() || /[\]\[\s]/.test(id)) throw new TypeError('Footnote id must be a nonempty token');
    let found;
    editor.state.doc.descendants((node, pos) => { if (node.type.name === 'footnoteDefinition' && node.attrs.id === id) found = pos; });
    let tr = editor.state.tr;
    if (found !== undefined) tr = tr.setNodeMarkup(found, undefined, { id, source: String(source) });
    else tr = tr.insert(tr.doc.content.size, editor.schema.nodes.footnoteDefinition.create({ id, source: String(source) }));
    if (insertReference) tr = tr.replaceSelectionWith(editor.schema.nodes.footnoteReference.create({ id }));
    editor.view.dispatch(tr.scrollIntoView()); return true;
  }

  function command(name, a = {}) {
    const body = markdown => codec.parse(markdown || '').content;
    const insert = node => { validate({ type: 'doc', content: [node.type === 'image' || node.type === 'glossaryToken' || node.type === 'mathInline' || node.type === 'rawInline' ? { type: 'paragraph', content: [node] } : node] }); return editor.chain().focus().insertContent(node).run(); };
    switch (name) {
      case 'insertTabs': return insert({ type: 'tabGroup', attrs: { newGroup: !!a.newGroup }, content: (a.panels?.length ? a.panels : [{ title: 'Вкладка 1' }, { title: 'Вкладка 2' }]).map(p => ({ type: 'tabPanel', attrs: { title: p.title || 'Вкладка' }, content: body(p.markdown) })) });
      case 'insertCallout': return insert({ type: 'callout', attrs: { kind: a.kind || 'note', title: a.title ?? null }, content: body(a.markdown) });
      case 'insertQuiz': return insert({ type: 'quiz', attrs: { source: a.source ?? JSON.stringify(a.config || { type: 'exercise', question: 'Вопрос', hint: '', answer: '' }, null, 2), fence: '```' } });
      case 'insertMath': return insert({ type: a.block ? 'mathBlock' : 'mathInline', attrs: { source: a.source || '' } });
      case 'insertGlossary': return insert({ type: 'glossaryToken', attrs: { key: a.key || '', label: a.label ?? null } });
      case 'insertImage': return insert({ type: 'image', attrs: { src: a.src || '', alt: a.alt || '', title: a.title ?? null, width: a.width ?? null, attributeSource: a.attributeSource || '' } });
      case 'insertDownload': return editor.chain().focus().insertContent({ type: 'text', text: a.label || a.href || 'Скачать', marks: [{ type: 'link', attrs: { href: a.href || '', title: a.title ?? null, download: true, attributeSource: '{.download}' } }] }).run();
      case 'insertRaw': return insert({ type: a.inline ? 'rawInline' : 'rawBlock', attrs: { source: a.source || '' } });
      case 'insertFootnote': return applyFootnote(a);
      default: {
        const chain = editor.chain().focus();
        if (typeof chain[name] !== 'function') return false;
        return chain[name](a).run();
      }
    }
  }

  return {
    editor,
    setMarkdown(markdown) {
      const json = codec.parse(markdown);
      validate(json);
      // Recreate state to avoid undo resurrecting a different article after opening it.
      editor.commands.setContent(json, { emitUpdate: false, errorOnInvalidContent: true });
      editor.view.updateState(editor.state.constructor.create({ schema: editor.schema, doc: editor.state.doc, plugins: editor.state.plugins }));
    },
    getMarkdown: () => codec.serialize(editor.getJSON()),
    getJSON: () => editor.getJSON(),
    getHeadings() {
      const result = [];
      editor.state.doc.descendants((node, pos) => {
        if (node.type.name === 'heading') result.push({ level: node.attrs.level, text: node.textContent, id: node.attrs.id || null, pos });
      });
      return result;
    },
    applyFootnote, command,
    destroy: () => editor.destroy(),
  };
}

export default createRichEditor;
