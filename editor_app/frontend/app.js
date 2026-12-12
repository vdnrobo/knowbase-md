import { createRichEditor } from './rich-editor.js';
import { previewMathJaxConfig } from './preview-config.js';
import { EditorState } from '@codemirror/state';
import { EditorView, keymap, lineNumbers, highlightActiveLine, highlightActiveLineGutter } from '@codemirror/view';
import { defaultKeymap, history, historyKeymap, undo as sourceUndo, redo as sourceRedo } from '@codemirror/commands';
import { markdown } from '@codemirror/lang-markdown';
import { syntaxHighlighting, defaultHighlightStyle, bracketMatching } from '@codemirror/language';
import { search, searchKeymap, openSearchPanel } from '@codemirror/search';
import { createElement, FilePlus, Save, UploadCloud, Settings, Moon, Sun, FolderPlus, RefreshCw, Search, Box, Trash2, BookOpen, FileText, PanelRight, Ellipsis, Undo2, Redo2, Bold, Italic, Code, List, ListOrdered, Quote, Link, Image, Table2, CirclePlus, X, CheckCheck, ChevronRight, ChevronDown, Lock, Copy, ArrowUp, ArrowDown, Paperclip, Sigma, ListChecks, HelpCircle, Info, Highlighter, Hash, History, Check, ExternalLink } from 'lucide';

const icons = { 'file-plus': FilePlus, save: Save, 'upload-cloud': UploadCloud, settings: Settings, moon: Moon, sun: Sun, 'folder-plus': FolderPlus, 'refresh-cw': RefreshCw, search: Search, box: Box, 'trash-2': Trash2, 'book-open': BookOpen, 'file-text': FileText, 'panel-right': PanelRight, ellipsis: Ellipsis, 'undo-2': Undo2, 'redo-2': Redo2, bold: Bold, italic: Italic, code: Code, list: List, 'list-ordered': ListOrdered, quote: Quote, link: Link, image: Image, 'table-2': Table2, 'circle-plus': CirclePlus, x: X, 'check-check': CheckCheck, 'chevron-right': ChevronRight, 'chevron-down': ChevronDown, lock: Lock, copy: Copy, 'arrow-up': ArrowUp, 'arrow-down': ArrowDown, paperclip: Paperclip, sigma: Sigma, 'list-checks': ListChecks, 'help-circle': HelpCircle, info: Info, highlighter: Highlighter, hash: Hash, history: History, check: Check, 'external-link': ExternalLink };
const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const boot = window.EDITOR_BOOTSTRAP;
const state = { catalog: { categories: [], articles: [], authors: [] }, docs: new Map(), active: null, view: 'visual', inspector: 'properties', problems: [], changed: new Set(), settings: {}, setting: false, deployProfile: null, lastCheck: 0 };
const current = () => state.docs.get(state.active);
let rich, sourceEditor, draftTimer, checkTimer, previewTimer, toastTimer, modalResolve;

function paintIcons(root = document) {
  $$('[data-icon]', root).forEach(holder => {
    const glyph = icons[holder.dataset.icon];
    if (glyph) holder.replaceWith(createElement(glyph));
  });
}
function icon(name) { return `<i data-icon="${esc(name)}"></i>`; }
function notify(message) {
  const toast = $('#toast'); toast.textContent = String(message); toast.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { toast.hidden = true; }, 4500);
}
function status(text) { $('#save-status').textContent = text; }
async function api(action, data = {}) {
  const response = await fetch('/api/action', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Editor-Token': boot.token }, body: JSON.stringify({ action, ...data }) });
  const value = await response.json();
  if (!response.ok || !value.ok) { const error = new Error(value.error || 'Ошибка запроса'); error.code = value.code; throw error; }
  return value.result;
}
async function job(action, data = {}, onStatus) {
  const result = await api(action, data);
  if (!result?.job) return result;
  for (;;) {
    await new Promise(resolve => setTimeout(resolve, 300));
    const info = await api('job', { id: result.job });
    onStatus?.(info);
    if (info.state === 'done') return info.result;
    if (info.state === 'failed') throw new Error(info.error);
  }
}
function run(fn) { Promise.resolve().then(fn).catch(e => { notify(e.message); status(e.message); }); }
function field(label, name, value = '', type = 'text', extra = '') {
  return `<label class="field"><span>${esc(label)}</span><input name="${esc(name)}" type="${esc(type)}" value="${esc(value)}" ${extra}></label>`;
}
function textarea(label, name, value = '', rows = 5, extra = '') {
  return `<label class="field"><span>${esc(label)}</span><textarea name="${esc(name)}" rows="${rows}" ${extra}>${esc(value)}</textarea></label>`;
}
function selectField(label, name, values, selected = '') {
  return `<label class="field"><span>${esc(label)}</span><select name="${esc(name)}">${values.map(v => `<option value="${esc(v.value)}" ${v.value === selected ? 'selected' : ''}>${esc(v.label)}</option>`).join('')}</select></label>`;
}
function modal(title, content, actions = [{ key: 'apply', label: 'Применить', primary: true }], setup) {
  if (modalResolve) { modalResolve(null); modalResolve = null; }
  const dialog = $('#modal');
  if (dialog.open) dialog.close();
  $('#modal-title').textContent = title; $('#modal-body').innerHTML = content; delete $('#modal-body').collect; delete $('#modal-body').savedQuiz; $('#modal-error').textContent = '';
  $('#modal-actions').innerHTML = `<button type="button" data-modal="cancel">Отмена</button>` + actions.map(a => `<button type="button" data-modal="${esc(a.key)}" class="${a.primary ? 'primary' : a.danger ? 'danger' : ''}">${esc(a.label)}</button>`).join('');
  paintIcons(dialog); dialog.showModal();
  return new Promise(resolve => {
    const finish = key => {
      const values = new FormData($('#modal-form'));
      let collected;
      try { if (key !== 'cancel') collected = $('#modal-body').collect?.(); } catch (error) { $('#modal-error').textContent = error.message; return; }
      const result = key === 'cancel' ? null : { action: key, values, element: $('#modal-body'), data: Object.fromEntries(values), collected };
      modalResolve = null; dialog.close(); resolve(result);
    };
    modalResolve = resolve;
    $$('[data-modal]', dialog).forEach(button => button.onclick = () => finish(button.dataset.modal));
    $('#modal-close').onclick = () => finish('cancel');
    dialog.oncancel = e => { e.preventDefault(); finish('cancel'); };
    $('#modal-form').onsubmit = e => { e.preventDefault(); finish(actions[0]?.key || 'cancel'); };
    setup?.($('#modal-body'), dialog);
  });
}
async function confirm(title, message, label = 'Продолжить') {
  return !!await modal(title, `<p>${esc(message)}</p>`, [{ key: 'yes', label, primary: true }]);
}

function splitSource(source) {
  const meta = { authors: '', editors: '', protected: false, requires: '', related: '', next: '', updated: '', 'update-note': '' };
  let body = source.replace(/^\uFEFF/, '');
  for (;;) {
    const match = /^\s*<!--\s*([\s\S]*?)\s*-->\s*/.exec(body);
    if (!match) break;
    const value = match[1];
    if (value.toLowerCase() === 'protected') meta.protected = true;
    else {
      const m = /^(authors?|editors?|requires|related|next|updated|update-note)\s*:\s*([\s\S]*)$/i.exec(value);
      if (!m) break;
      const key = m[1].toLowerCase().replace(/^author$/, 'authors').replace(/^editor$/, 'editors');
      meta[key] = meta[key] ? meta[key] + ', ' + m[2].trim() : m[2].trim();
    }
    body = body.slice(match[0].length);
  }
  return { meta, body };
}
function fullSource(doc = current()) {
  if (!doc) return '';
  const lines = [];
  if (doc.meta.protected) lines.push('<!-- protected -->');
  for (const key of ['authors', 'editors', 'updated', 'update-note', 'requires', 'related', 'next']) {
    const value = String(doc.meta[key] || '').trim();
    if (value) lines.push(`<!-- ${key}: ${value.replace(/-->/g, '--&gt;')} -->`);
  }
  return (lines.length ? lines.join('\n') + '\n\n' : '') + doc.body.replace(/\s+$/, '') + '\n';
}
function isDirty(doc) { return fullSource(doc) !== doc.baseline; }
function title(doc) { return doc.body.match(/^#\s+(.+?)(?:\s+\{[^}]*\})?\s*$/m)?.[1] || doc.title || doc.path.split('/').pop(); }
function assetURL(value) {
  const doc = current();
  if (!doc || /^(?:[a-z]+:|\/)/i.test(value)) return value;
  return new URL(value, location.origin + '/' + doc.path.split('/')[1] + '/' + doc.path.split('/')[2].replace(/\.md$/, '')).href;
}
function createEditors() {
  rich = createRichEditor($('#rich-editor'), {
    onChange: change => { if (state.setting || !current()) return; current().body = change.markdown; changed(); },
    onSelectionChange: () => { if (state.inspector === 'outline') renderInspector(); updateToolbar(); },
    onEditQuiz: target => run(() => quizDialog(target)), onEditMath: target => run(() => mathDialog(target)),
    onEditImage: target => run(() => imageDialog(target)), onEditFootnote: target => run(() => footnoteDialog(target)),
    onEditRaw: target => run(() => rawDialog(target)), onEditGlossary: target => run(() => glossaryDialog(target)), onEditTabs: target => run(() => tabsDialog(target)),
    resolveAssetUrl: assetURL, onError: e => notify(e.message),
  });
  sourceEditor = new EditorView({ parent: $('#source-pane'), state: EditorState.create({
    extensions: [lineNumbers(), highlightActiveLine(), highlightActiveLineGutter(), history(), markdown(), bracketMatching(), syntaxHighlighting(defaultHighlightStyle), search({ top: true }), keymap.of([...defaultKeymap, ...historyKeymap, ...searchKeymap]), EditorView.lineWrapping,
      EditorView.updateListener.of(update => { if (!update.docChanged || state.setting || state.view !== 'source' || !current()) return; const data = splitSource(update.state.doc.toString()); Object.assign(current(), data); changed(); }),
    ],
  }) });
}
function setDocument(doc) {
  state.setting = true;
  try { rich.setMarkdown(doc.body); sourceEditor.dispatch({ changes: { from: 0, to: sourceEditor.state.doc.length, insert: fullSource(doc) } }); }
  finally { state.setting = false; }
}
async function openArticle(path, force = false) {
  $('.app-layout').classList.remove('catalog-visible');
  if (!force && state.docs.has(path)) { activate(path); return; }
  const data = await api('open', { path });
  const parsed = splitSource(data.editable_source || data.source);
  const doc = { ...data, ...parsed, baseline: fullSource({ ...parsed }), original: data.source, revision: data.revision, problems: [] };
  state.docs.set(path, doc); activate(path);
  if (data.draft?.source && data.draft.source !== data.source) {
    const restore = await modal('Восстановить черновик?', `<p>${esc(title(doc))}</p><p class="muted">${esc(data.draft.created_at || '')}</p>`, [{ key: 'restore', label: 'Восстановить', primary: true }, { key: 'discard', label: 'Удалить черновик' }]);
    if (restore?.action === 'restore') { Object.assign(doc, splitSource(data.draft.source)); setDocument(doc); changed(); }
    else if (restore?.action === 'discard') await api('draft-delete', { path });
  }
  scheduleCheck();
}
function activate(path) {
  if (current() && state.view === 'source') Object.assign(current(), splitSource(sourceEditor.state.doc.toString()));
  state.active = path; const doc = current();
  if (doc) { setDocument(doc); $('#empty-state').hidden = true; $('#editor-area').hidden = false; $('#document-path').textContent = doc.path; status(isDirty(doc) ? 'Есть несохранённые изменения' : 'Сохранено'); }
  else { $('#empty-state').hidden = false; $('#editor-area').hidden = true; $('#document-path').textContent = 'Статьи'; }
  renderTabs(); renderCatalog(); renderInspector(); updateToolbar(); if (state.view === 'preview' && doc) run(updatePreview);
}
function renderTabs() {
  $('#document-tabs').innerHTML = [...state.docs.values()].map(doc => `<div class="document-tab" role="tab" tabindex="0" aria-selected="${doc.path === state.active}" data-doc="${esc(doc.path)}"><span>${isDirty(doc) ? '● ' : ''}${esc(title(doc))}</span><button class="close-tab" data-close-doc="${esc(doc.path)}" title="Закрыть статью">${icon('x')}</button></div>`).join('');
  paintIcons($('#document-tabs'));
  $$('[data-doc]').forEach(node => { node.onclick = e => { if (!e.target.closest('[data-close-doc]')) activate(node.dataset.doc); }; node.onkeydown = e => { if (e.key === 'Enter') activate(node.dataset.doc); }; });
  $$('[data-close-doc]').forEach(button => button.onclick = e => { e.stopPropagation(); run(() => closeDocument(button.dataset.closeDoc)); });
}
async function closeDocument(path) {
  const doc = state.docs.get(path);
  if (isDirty(doc)) {
    const decision = await modal('Закрыть статью?', `<p>${esc(title(doc))}</p>`, [{ key: 'save', label: 'Сохранить', primary: true }, { key: 'close', label: 'Закрыть с черновиком' }]);
    if (!decision) return;
    if (decision.action === 'save') { activate(path); if (!await saveArticle()) return; }
    else await api('draft', { path, source: fullSource(doc), expected_revision: doc.revision });
  }
  state.docs.delete(path); if (path === state.active) activate([...state.docs.keys()].at(-1) || null); else renderTabs();
}
function changed() {
  const doc = current(); if (!doc) return;
  renderTabs(); status('Есть несохранённые изменения');
  $('#word-count').textContent = doc.body.trim().split(/\s+/).filter(Boolean).length + ' слов';
  clearTimeout(draftTimer); draftTimer = setTimeout(() => { const snapshot = fullSource(doc); run(async () => { await api('draft', { path: doc.path, source: snapshot, expected_revision: doc.revision }); if (current() === doc && isDirty(doc)) status('Черновик сохранён'); }); }, 1500);
  scheduleCheck(); if (state.inspector === 'outline') renderInspector();
}
function scheduleCheck() { clearTimeout(checkTimer); checkTimer = setTimeout(() => run(checkLinks), 900); }
async function checkLinks(all = false, external = false) {
  const doc = current(); if (!doc && !all) return;
  const ticket = ++state.lastCheck;
  const result = await job(external ? 'external-check' : 'check', { all, path: doc?.path, source: doc ? fullSource(doc) : undefined });
  if (ticket !== state.lastCheck) return;
  state.problems = Array.isArray(result) ? result : result.issues || [];
  $('#problem-count').textContent = state.problems.length ? `${state.problems.length} замечаний` : 'Проверено';
  if (state.inspector === 'problems') renderInspector();
}
async function refreshCatalog() { state.catalog = await api('catalog'); renderCatalog(); }
function renderCatalog() {
  const query = $('#catalog-search').value.toLocaleLowerCase().trim();
  $('#catalog').innerHTML = state.catalog.categories.map(c => {
    const articles = c.articles.filter(a => (a.title + ' ' + a.path).toLocaleLowerCase().includes(query));
    if (query && !articles.length && !c.title.toLocaleLowerCase().includes(query)) return '';
    return `<details open><summary>${icon('chevron-down')}<span>${esc(c.title)}</span><button class="category-settings icon-button" data-category="${esc(c.slug)}" title="Свойства раздела">${icon('settings')}</button></summary>${articles.map(a => `<button class="article-entry ${a.path === state.active ? 'active' : ''}" data-open="${esc(a.path)}">${icon(a.protected ? 'lock' : 'file-text')}<span>${esc(a.title)}</span></button>`).join('')}</details>`;
  }).join('');
  paintIcons($('#catalog')); $$('[data-open]').forEach(b => b.onclick = () => run(() => openArticle(b.dataset.open)));
  $$('[data-category]').forEach(b => b.onclick = e => { e.preventDefault(); run(() => categoryDialog(b.dataset.category)); });
}
function updateToolbar() {
  if (!rich) return;
  for (const [command, mark] of [['bold', 'bold'], ['italic', 'italic'], ['code', 'code'], ['bulletList', 'bulletList'], ['orderedList', 'orderedList'], ['blockquote', 'blockquote']]) {
    const button = $(`[data-command="${command}"]`); button?.setAttribute('aria-pressed', String(rich.editor.isActive(mark)));
  }
  const attrs = rich.editor.getAttributes('heading'); $('#block-type').value = attrs.level || 0;
}
async function switchView(view) {
  const doc = current();
  if (doc && state.view === 'source') { Object.assign(doc, splitSource(sourceEditor.state.doc.toString())); state.setting = true; try { rich.setMarkdown(doc.body); } finally { state.setting = false; } }
  if (doc && view === 'source') { state.setting = true; sourceEditor.dispatch({ changes: { from: 0, to: sourceEditor.state.doc.length, insert: fullSource(doc) } }); state.setting = false; }
  state.view = view;
  for (const name of ['visual', 'source', 'preview', 'diff']) { $(`#${name}-pane`).hidden = name !== view; $(`[data-view="${name}"]`).setAttribute('aria-selected', String(name === view)); }
  $('#toolbar').hidden = view === 'preview' || view === 'diff';
  if (doc && view === 'preview') await updatePreview();
  if (doc && view === 'diff') $('#diff-pane').innerHTML = `<div class="diff-grid"><section><h3>На диске</h3><pre>${esc(doc.original)}</pre></section><section><h3>Редакция</h3><pre>${esc(fullSource(doc))}</pre></section></div>`;
}
async function loadScript(url) {
  if (document.querySelector(`script[src="${url}"]`)) return;
  await new Promise((resolve, reject) => { const script = document.createElement('script'); script.src = url; script.onload = resolve; script.onerror = () => reject(new Error('Не удалось загрузить ' + url)); document.head.append(script); });
}
async function previewHTML(source, category) {
  await loadScript('/site-static/vendor/purify.min.js');
  const result = await api('preview', { source });
  const content = window.DOMPurify.sanitize(result.content, { ADD_ATTR: ['data-quiz-config', 'data-quiz-id', 'target'] });
  const base = location.origin + '/' + encodeURIComponent(category) + '/';
  return `<!doctype html><html lang="ru" data-color-mode="${document.documentElement.dataset.dark === 'true' ? 'dark' : 'light'}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><base href="${esc(base)}"><link rel="stylesheet" href="${location.origin}/site-static/style.css"><style>body{padding:0!important}.article-container{margin:20px auto!important}.article-body{min-width:0}pre code{white-space:pre}</style><script nonce="${boot.nonce}">window.MathJax=${JSON.stringify(previewMathJaxConfig)};<\/script><script src="${location.origin}/editor/vendor/mathjax/tex-svg.js" defer><\/script><script src="${location.origin}/editor/vendor/highlight.js" defer><\/script><script src="${location.origin}/site-static/vendor/marked.umd.js" defer><\/script><script src="${location.origin}/site-static/vendor/purify.min.js" defer><\/script><script src="${location.origin}/site-static/quiz.js" defer><\/script><script src="${location.origin}/site-static/teaching.js" defer><\/script><script src="${location.origin}/site-static/reader.js" defer><\/script></head><body class="article-page"><main class="container article-container"><article class="article-body">${content}</article></main><script nonce="${boot.nonce}">document.addEventListener('DOMContentLoaded',()=>{document.querySelectorAll('pre code').forEach(n=>window.hljs?.highlightElement(n));document.querySelectorAll('[data-quiz-config]').forEach(n=>window.QuizBlocks?.enhance(n,JSON.parse(n.dataset.quizConfig),{persist:false}));document.addEventListener('click',e=>{const a=e.target.closest('a');if(!a)return;const h=a.getAttribute('href');if(h?.startsWith('#')){e.preventDefault();const n=document.getElementById(decodeURIComponent(h.slice(1)));if(n){window.TeachingBlocks?.revealTarget(n);n.scrollIntoView();}}else{e.preventDefault();parent.postMessage({type:'editor-preview-link',href:a.href},'${location.origin}');}});});<\/script></body></html>`;
}
async function updatePreview() { const doc = current(); if (doc) $('#preview-pane').srcdoc = await previewHTML(fullSource(doc), doc.path.split('/')[1]); }

async function saveArticle(skipUpdatePrompt = false) {
  const doc = current(); if (!doc) return false;
  if (state.view === 'source') Object.assign(doc, splitSource(sourceEditor.state.doc.toString()));
  if (!isDirty(doc)) { status('Изменений нет'); return true; }
  const oldMeta = splitSource(doc.original).meta;
  if (!skipUpdatePrompt && doc.meta.updated === oldMeta.updated && doc.meta['update-note'] === oldMeta['update-note']) {
    const decision = await modal('Запись об обновлении', `<p>${esc(title(doc))}</p>${field('Дата обновления', 'date', new Date().toLocaleDateString('en-CA'), 'date')}${textarea('Краткий комментарий', 'note', '', 3)}`, [{ key: 'with', label: 'Сохранить с обновлением', primary: true }, { key: 'without', label: 'Без изменения записи' }]);
    if (!decision) return false;
    if (decision.action === 'with') { doc.meta.updated = decision.data.date; doc.meta['update-note'] = decision.data.note; }
  }
  clearTimeout(draftTimer); status('Сохранение…');
  try {
    const result = await api('save', { path: doc.path, source: fullSource(doc), expected_revision: doc.revision });
    Object.assign(doc, result, splitSource(result.editable_source || result.source)); doc.original = result.source; doc.baseline = fullSource(doc); doc.revision = result.revision;
    (result.changed_files || [doc.path]).filter(path => !path.startsWith('data/')).forEach(path => state.changed.add(path)); setDocument(doc); renderTabs(); renderInspector(); await refreshCatalog(); status('Сохранено'); scheduleCheck(); return true;
  } catch (error) {
    if (error.code === 'conflict') {
      const answer = await modal('Файл изменён вне редактора', `<p>${esc(doc.path)}</p>`, [{ key: 'diff', label: 'Сравнить', primary: true }, { key: 'reload', label: 'Загрузить с диска' }, { key: 'copy', label: 'Сохранить копию' }]);
      if (answer?.action === 'reload') { await openArticle(doc.path, true); return false; }
      if (answer?.action === 'copy') { await newArticleDialog(fullSource(doc)); return false; }
      if (answer?.action === 'diff') { const disk = await api('open', { path: doc.path }); doc.original = disk.source; await switchView('diff'); }
    } else throw error;
    return false;
  }
}

function renderInspector() {
  const host = $('#inspector-content'), doc = current();
  if (state.inspector === 'problems') {
    host.innerHTML = `<div class="table-tools"><button id="check-all">Весь проект</button><button id="check-external">Внешние ссылки</button></div>` + (state.problems.length ? state.problems.map(p => `<div class="problem"><strong>${esc(p.level || 'Замечание')}</strong><div>${esc(p.message || p.error || '')}</div><code>${esc(p.url || '')}</code>${p.path ? `<button data-problem-path="${esc(p.path)}">${esc(p.path)}</button>` : ''}</div>`).join('') : '<p class="muted">Замечаний нет</p>');
    $('#check-all').onclick = () => run(() => checkLinks(true)); $('#check-external').onclick = () => run(() => checkLinks(false, true));
    $$('[data-problem-path]').forEach(b => b.onclick = () => run(() => openArticle(b.dataset.problemPath))); return;
  }
  if (!doc) { host.innerHTML = '<p class="muted">Документ не выбран</p>'; return; }
  if (state.inspector === 'outline') {
    const headings = rich.getHeadings();
    host.innerHTML = headings.map((h, i) => `<div class="outline-row" style="padding-left:${Math.min(h.level - 1, 4) * 8}px"><button class="outline-entry" data-heading="${i}"><span>${esc(h.text || 'Заголовок')}<small>#${esc(h.id || '…')}</small></span></button><button class="icon-button" data-fold="${i}" title="Свернуть или раскрыть раздел">${icon('chevron-down')}</button><button class="icon-button" data-heading-edit="${i}" title="Изменить якорь">${icon('hash')}</button></div>`).join('');
    paintIcons(host);
    $$('[data-heading]').forEach(b => b.onclick = () => { const h = headings[+b.dataset.heading]; rich.editor.commands.setTextSelection(h.pos + 1); rich.editor.commands.scrollIntoView(); rich.editor.commands.focus(); });
    $$('[data-heading-edit]').forEach(b => b.onclick = () => run(() => headingDialog(headings[+b.dataset.headingEdit])));
    $$('[data-fold]').forEach(b => b.onclick = () => foldHeading(headings[+b.dataset.fold])); return;
  }
  const authorOptions = `<option value="">Добавить…</option>${state.catalog.authors.map(a => `<option value="${esc(a.slug)}">${esc(a.title)}</option>`).join('')}`;
  host.innerHTML = `<p class="muted">${esc(doc.path)}</p><label class="check-field"><input type="checkbox" data-meta="protected" ${doc.meta.protected ? 'checked' : ''}>Защищённая статья</label>` +
    field('Авторы', 'authors', doc.meta.authors) + `<select class="people-add" data-people="authors" aria-label="Добавить автора">${authorOptions}</select>` +
    field('Редакторы', 'editors', doc.meta.editors) + `<select class="people-add" data-people="editors" aria-label="Добавить редактора">${authorOptions}</select>` +
    `<section class="inspector-section"><h3>Обновление статьи</h3>${field('Дата', 'updated', doc.meta.updated, 'date')}${textarea('Комментарий', 'update-note', doc.meta['update-note'], 3)}</section>` +
    `<section class="inspector-section"><h3>Связи</h3>${['requires', 'related', 'next'].map((k, i) => textarea(['Перед чтением', 'По теме', 'Дальше'][i], k, doc.meta[k], 3) + `<button data-relation="${k}" title="Выбрать статью и раздел">${icon('link')}Добавить ссылку</button>`).join('')}</section>` +
    `<section class="inspector-section"><h3>Блок</h3><div class="table-tools"><button data-block-action="up" title="Выше">${icon('arrow-up')}</button><button data-block-action="down" title="Ниже">${icon('arrow-down')}</button><button data-block-action="copy" title="Дублировать">${icon('copy')}</button><button data-block-action="delete" title="Удалить">${icon('trash-2')}</button></div><button id="history-open">${icon('history')}История версий</button></section>`;
  paintIcons(host);
  $$('[name]', host).forEach(input => input.addEventListener('input', () => { doc.meta[input.name] = input.value; changed(); }));
  $('[data-meta="protected"]', host).onchange = e => { doc.meta.protected = e.target.checked; changed(); };
  $$('[data-people]', host).forEach(select => select.onchange = () => { if (!select.value) return; const key = select.dataset.people; doc.meta[key] = [...new Set([...(doc.meta[key] || '').split(',').map(v => v.trim()).filter(Boolean), select.value])].join(', '); changed(); renderInspector(); });
  $$('[data-relation]', host).forEach(b => b.onclick = () => run(() => linkDialog(b.dataset.relation)));
  $$('[data-block-action]', host).forEach(b => b.onclick = () => blockAction(b.dataset.blockAction));
  $('#history-open').onclick = () => run(historyDialog);
}
function slug(value) { return value.normalize('NFC').toLocaleLowerCase().replace(/[^\p{L}\p{N}_-]+/gu, '-').replace(/^-+|-+$/g, '') || 'section'; }
async function headingDialog(heading) {
  const answer = await modal('Якорь заголовка', field('ID', 'id', heading.id || slug(heading.text)) + `<p class="muted">${esc(heading.text)}</p>`, [{ key: 'apply', label: 'Применить', primary: true }, { key: 'copy', label: 'Копировать ссылку' }]);
  if (!answer) return;
  const id = answer.data.id.trim().replace(/^#/, '');
  if (!/^[\p{L}\p{N}_][\p{L}\p{N}_.:-]*$/u.test(id)) throw new Error('ID не должен содержать пробелы или символы разметки');
  if (rich.getHeadings().some(h => h.pos !== heading.pos && h.id === id)) throw new Error('Этот ID уже используется');
  if (answer.action === 'copy') { await navigator.clipboard.writeText((state.settings.public_url || location.origin) + current().url + '#' + encodeURIComponent(id)); notify('Ссылка скопирована'); return; }
  const node = rich.editor.state.doc.nodeAt(heading.pos);
  rich.editor.view.dispatch(rich.editor.state.tr.setNodeMarkup(heading.pos, undefined, { ...node.attrs, id }));
  renderInspector();
}
function foldHeading(heading) {
  const node = rich.editor.view.nodeDOM(heading.pos);
  if (!node || !node.parentElement) return;
  const folded = node.dataset.folded !== 'true'; node.dataset.folded = String(folded);
  if (folded) rich.editor.commands.setTextSelection(heading.pos + 1);
  for (let next = node.nextElementSibling; next; next = next.nextElementSibling) {
    const level = /^H([1-6])$/.exec(next.tagName);
    if (level && +level[1] <= heading.level) break;
    next.hidden = folded;
  }
}
function selectedBlock() {
  const selection = rich.editor.state.selection;
  const index = selection.$from.index(0);
  let target;
  rich.editor.state.doc.forEach((node, pos, i) => { if (i === index) target = { node, pos, index }; });
  return target;
}
function blockAction(action) {
  const block = selectedBlock(); if (!block) return;
  const editor = rich.editor;
  if (action === 'delete') { editor.view.dispatch(editor.state.tr.delete(block.pos, block.pos + block.node.nodeSize)); return; }
  if (action === 'copy') {
    const json = block.node.toJSON();
    const visit = n => {
      if (n.type === 'heading' && n.attrs) n.attrs.id = null;
      if (n.type === 'quiz') { try { const q = JSON.parse(n.attrs.source); if (q.type === 'checklist') { q.id = 'check-' + crypto.randomUUID().slice(0, 8); q.items.forEach(i => { i.id = 'item-' + crypto.randomUUID().slice(0, 8); }); n.attrs.source = JSON.stringify(q, null, 2); } } catch {} }
      n.content?.forEach(visit);
    }; visit(json);
    editor.chain().focus().insertContentAt(block.pos + block.node.nodeSize, json).run(); return;
  }
  const nodes = []; editor.state.doc.forEach(n => nodes.push(n.toJSON()));
  const destination = action === 'up' ? block.index - 1 : block.index + 1;
  if (destination < 0 || destination >= nodes.length) return;
  [nodes[block.index], nodes[destination]] = [nodes[destination], nodes[block.index]];
  editor.commands.setContent({ type: 'doc', content: nodes });
}
async function newArticleDialog(source = '') {
  const active = current(), category = active?.path.split('/')[1] || state.catalog.categories[0]?.slug || '';
  if (!category) { await categoryDialog(); if (!state.catalog.categories.length) return; }
  const used = state.catalog.articles.filter(a => a.path.split('/')[1] === category).map(a => parseInt(a.path.split('/').at(-1), 10)).filter(Number.isFinite);
  const prefix = String((used.length ? Math.max(...used) : -1) + 1).padStart(2, '0');
  const answer = await modal(source ? 'Сохранить копию' : 'Новая статья', selectField('Раздел', 'category', state.catalog.categories.map(c => ({ value: c.slug, label: c.title })), category) + field('Название', 'title', 'Новая статья') + field('Имя файла без .md', 'slug', `${prefix}-new-article`));
  if (!answer) return;
  const result = await api('create', { category: answer.data.category, slug: answer.data.slug.replace(/\.md$/, ''), source: source || '# ' + answer.data.title + '\n\n' });
  state.changed.add(result.path); await refreshCatalog(); await openArticle(result.path); await checkLinks(true);
}
async function categoryDialog(slugValue) {
  const existing = state.catalog.categories.find(c => c.slug === slugValue);
  const groups = [], rest = [];
  for (const line of (existing?.sections || '').split('\n')) { const m = /^\s*(\d{2})-(\d{2}):\s*(.+)$/.exec(line); if (m) groups.push({ start: +m[1], end: +m[2], title: m[3] }); else if (line.trim()) rest.push(line); }
  const answer = await modal(existing ? 'Свойства раздела' : 'Новый раздел', field('Имя папки', 'slug', existing?.slug || '', 'text', existing ? 'readonly' : '') + field('Название', 'title', existing?.title || '') + textarea('Аннотация (Markdown)', 'description', existing?.description || '', 5) + '<h3>Группы статей</h3><div id="category-groups"></div><button type="button" id="category-add-group">Добавить группу</button>' + textarea('Комментарии и дополнительные строки sections.txt', 'sections-rest', rest.join('\n'), 3), undefined, body => {
    const read = () => groups.forEach((g, i) => { g.start = +$(`[name="group-start-${i}"]`, body).value; g.end = +$(`[name="group-end-${i}"]`, body).value; g.title = $(`[name="group-title-${i}"]`, body).value; });
    const draw = () => {
      $('#category-groups').innerHTML = groups.map((g, i) => `<div class="form-row"><input type="number" min="0" max="99" name="group-start-${i}" value="${g.start}" aria-label="Начало диапазона" style="width:75px"><span>–</span><input type="number" min="0" max="99" name="group-end-${i}" value="${g.end}" aria-label="Конец диапазона" style="width:75px"><input name="group-title-${i}" value="${esc(g.title)}" aria-label="Название группы"><button type="button" data-remove-group="${i}" title="Удалить группу">${icon('x')}</button></div>`).join('');
      $$('[data-remove-group]', body).forEach(b => b.onclick = () => { read(); groups.splice(+b.dataset.removeGroup, 1); draw(); }); paintIcons(body);
    };
    $('#category-add-group').onclick = () => { read(); const start = groups.length ? Math.min(99, groups.at(-1).end + 1) : 0; groups.push({ start, end: Math.min(99, start + 9), title: '' }); draw(); };
    body.collect = () => { read(); for (const g of groups) if (g.start < 0 || g.end > 99 || g.end < g.start || !g.title.trim()) throw new Error('Проверьте диапазон 00–99 и название группы'); return [...groups.map(g => `${String(g.start).padStart(2, '0')}-${String(g.end).padStart(2, '0')}: ${g.title.trim()}`), $('[name=sections-rest]', body).value].filter(Boolean).join('\n'); }; draw();
  });
  if (!answer) return;
  await api(existing ? 'category-save' : 'category-create', { ...answer.data, sections: answer.collected, revisions: existing?.revisions });
  for (const name of ['category.txt', 'description.txt', 'sections.txt']) state.changed.add(`articles/${answer.data.slug}/${name}`);
  await refreshCatalog(); await checkLinks(true);
}
async function articleMenu() {
  if (!current()) return;
  const menu = [['rename', 'Переименовать файл', 'file-text'], ['move', 'Перенести в другой раздел', 'folder-plus'], ['duplicate', 'Создать копию', 'copy'], ['save-all', 'Сохранить все статьи', 'save'], ['heading-id', 'Якорь текущего заголовка', 'hash'], ['history', 'История версий', 'history'], ['trash', 'Удалить в корзину', 'trash-2']];
  const result = await modal('Статья', '<div class="menu-list">' + menu.map(([id, label, glyph]) => `<button type="button" data-choice="${id}">${icon(glyph)}${label}</button>`).join('') + '</div>', [], body => $$('[data-choice]', body).forEach(b => b.onclick = () => { $('#modal-actions').innerHTML = `<button type="button" data-modal="${b.dataset.choice}">Выбрать</button>`; $('[data-modal]', $('#modal-actions')).onclick = () => {}; const resolve = modalResolve; modalResolve = null; $('#modal').close(); resolve({ action: b.dataset.choice }); }));
  if (!result) return;
  if (result.action === 'history') return historyDialog();
  if (result.action === 'save-all') return saveAll();
  if (result.action === 'heading-id') {
    const pos = rich.editor.state.selection.from; const h = [...rich.getHeadings()].reverse().find(h => h.pos <= pos);
    if (h) return headingDialog(h); return notify('Выберите заголовок');
  }
  if (result.action === 'trash') {
    const doc = current(); if (!await confirm('Удалить статью?', doc.path, 'Переместить в корзину')) return;
    await api('trash', { path: doc.path, expected_revision: doc.revision }); state.docs.delete(doc.path); state.changed.delete(doc.path); activate([...state.docs.keys()].at(-1)); await refreshCatalog(); await checkLinks(true); return;
  }
  if ([...state.docs.values()].some(isDirty)) { notify('Сначала сохраните открытые изменённые статьи'); return; }
  const doc = current();
  const answer = await modal(result.action === 'rename' ? 'Переименовать статью' : result.action === 'move' ? 'Перенести статью' : 'Копия статьи', (result.action !== 'rename' ? selectField('Раздел', 'category', state.catalog.categories.map(c => ({ value: c.slug, label: c.title })), doc.path.split('/')[1]) : '') + field('Имя без .md', 'slug', doc.path.split('/').at(-1).replace(/\.md$/, '') + (result.action === 'duplicate' ? '-copy' : '')));
  if (!answer) return;
  const changed = await api(result.action, { path: doc.path, expected_revision: doc.revision, ...answer.data });
  const article = changed.article || changed;
  (changed.changed_files || changed.changed || [article.path]).forEach(p => state.changed.add(p));
  if (result.action !== 'duplicate') state.docs.delete(doc.path);
  await refreshCatalog(); await openArticle(article.path || changed.destination);
  await checkLinks(true);
}
async function saveAll() {
  const docs = [...state.docs.values()].filter(isDirty); if (!docs.length) return;
  const result = await modal('Сохранить все статьи', docs.map((d, i) => `<div><label class="check-field"><input type="checkbox" name="update-${i}" checked>${esc(title(d))}</label>${field('Дата', `date-${i}`, new Date().toLocaleDateString('en-CA'), 'date')}${field('Комментарий', `note-${i}`)}</div>`).join(''), [{ key: 'save', label: 'Сохранить все', primary: true }]);
  if (!result) return;
  const original = state.active;
  for (const [i, doc] of docs.entries()) {
    if (result.data[`update-${i}`]) { doc.meta.updated = result.data[`date-${i}`]; doc.meta['update-note'] = result.data[`note-${i}`]; }
    activate(doc.path); if (!await saveArticle(true)) break;
  }
  if (state.docs.has(original)) activate(original);
}
async function trashDialog() {
  const records = await api('trash-list');
  const answer = await modal('Корзина', records.length ? selectField('Статья', 'id', records.map(r => ({ value: r.id, label: r.path }))) : '<p class="muted">Корзина пуста</p>', records.length ? [{ key: 'restore', label: 'Восстановить', primary: true }] : []);
  if (answer?.action === 'restore') { const result = await api('restore', { id: answer.data.id }); state.changed.add(result.path); await refreshCatalog(); await openArticle(result.path); await checkLinks(true); }
}
async function historyDialog() {
  const doc = current(); if (!doc) return;
  const history = await api('history', { path: doc.path });
  const answer = await modal('История версий', history.length ? selectField('Версия', 'id', history.map(h => ({ value: h.id, label: h.created_at }))) + '<pre id="history-preview" class="raw-source"></pre>' : '<p class="muted">Предыдущих версий пока нет</p>', history.length ? [{ key: 'restore', label: 'Открыть выбранную версию', primary: true }] : [], body => {
    const select = $('[name=id]', body); if (!select) return;
    const update = () => { $('#history-preview').textContent = history.find(h => h.id === select.value)?.source || ''; }; select.onchange = update; update();
  });
  if (answer) { const snapshot = history.find(h => h.id === answer.data.id); Object.assign(doc, splitSource(snapshot.source)); setDocument(doc); changed(); }
}

async function linkDialog(relation) {
  if (!current()) return;
  const ed = rich.editor;
  const selected = ed.state.doc.textBetween(ed.state.selection.from, ed.state.selection.to);
  const answer = await modal(relation ? 'Связанная статья' : 'Вставить ссылку', field('Найти статью', 'filter') + selectField('Статья', 'article', [{ value: '', label: 'Внешняя ссылка или произвольный адрес' }, ...state.catalog.articles.map(a => ({ value: a.path, label: `${state.catalog.categories.find(c => c.slug === a.path.split('/')[1])?.title || ''} · ${a.title}` }))]) + selectField('Параграф', 'anchor', [{ value: '', label: 'Начало статьи' }]) + field('Адрес', 'href', ed.getAttributes('link').href || '') + (relation ? '' : field('Текст ссылки', 'label', selected)), [{ key: 'apply', label: 'Вставить', primary: true }], body => {
    const articles = $('[name=article]', body), anchors = $('[name=anchor]', body), href = $('[name=href]', body), label = $('[name=label]', body);
    $('[name=filter]', body).oninput = e => { const q = e.target.value.toLocaleLowerCase(); [...articles.options].forEach(o => { o.hidden = !!o.value && !o.textContent.toLocaleLowerCase().includes(q); }); };
    const address = () => { const a = state.catalog.articles.find(a => a.path === articles.value); if (a) href.value = a.url + (anchors.value ? '#' + encodeURIComponent(anchors.value) : ''); };
    anchors.onchange = address;
    articles.onchange = () => run(async () => {
      anchors.replaceChildren(new Option('Начало статьи', '')); if (!articles.value) return;
      const a = state.catalog.articles.find(a => a.path === articles.value), open = state.docs.get(a.path);
      const headings = await api('headings', { path: a.path, ...(open ? { source: fullSource(open) } : {}) });
      headings.forEach(h => anchors.add(new Option('  '.repeat(Math.max(0, h.level - 1)) + (h.text || h.name), h.id)));
      if (label && !label.value) label.value = a.title; address();
    });
  });
  if (!answer) return;
  const href = answer.data.href.trim(); if (!href || /^(?:javascript|data|vbscript):/i.test(href)) throw new Error('Укажите безопасный адрес');
  if (relation) { const doc = current(); doc.meta[relation] = [...new Set([...(doc.meta[relation] || '').split(',').map(v => v.trim()).filter(Boolean), href])].join(', '); changed(); renderInspector(); return; }
  if (state.view === 'source') { insertSource(`[${answer.data.label || href}](${href})`); return; }
  if (selected) ed.chain().focus().setLink({ href }).run();
  else ed.chain().focus().insertContent({ type: 'text', text: answer.data.label || href, marks: [{ type: 'link', attrs: { href } }] }).run();
}
function miniToolbar(name) {
  return `<div class="mini-toolbar" data-mini="${name}"><button type="button" data-wrap="**" title="Полужирный">${icon('bold')}</button><button type="button" data-wrap="*" title="Курсив">${icon('italic')}</button><button type="button" data-wrap="\u0060" title="Строчный код">${icon('code')}</button><button type="button" data-code-block title="Блок кода">${icon('file-text')}</button><button type="button" data-mini-list title="Список">${icon('list')}</button></div>`;
}
function bindMini(root) {
  $$('[data-mini]', root).forEach(bar => {
    const input = $(`[name="${bar.dataset.mini}"]`, root); if (!input) return;
    const insert = (prefix, suffix = prefix) => {
      const start = input.selectionStart, end = input.selectionEnd, value = input.value;
      input.setRangeText(prefix + value.slice(start, end) + suffix, start, end, 'select'); input.focus();
    };
    $$('[data-wrap]', bar).forEach(b => { b.onmousedown = e => e.preventDefault(); b.onclick = () => insert(b.dataset.wrap); });
    $('[data-code-block]', bar).onclick = () => insert('\n```python\n', '\n```\n');
    $('[data-mini-list]', bar).onclick = () => insert('\n- ', '');
  }); paintIcons(root);
}
async function quizDialog(target, initialType) {
  let config = target ? JSON.parse(target.attrs.source) : { type: initialType || 'choice', question: '', options: ['', ''], correct: 0, hint: '', answer: '', id: 'check-' + crypto.randomUUID().slice(0, 8), items: [{ id: 'item-1', text: '' }] };
  for (;;) {
    const result = await modal('Самопроверка', selectField('Тип блока', 'type', [{ value: 'choice', label: 'Вопрос с выбором ответа' }, { value: 'exercise', label: 'Открытое задание' }, { value: 'checklist', label: 'Чек-лист' }], config.type) + miniToolbar('question') + textarea('Вопрос или заголовок (Markdown)', 'question', config.question, 5) + '<div id="quiz-options"></div><div id="quiz-checklist"></div>' + miniToolbar('hint') + textarea('Подсказка (Markdown)', 'hint', config.hint || '', 3) + miniToolbar('answer') + textarea('Ответ и объяснение (Markdown)', 'answer', config.answer || '', 5) + '<div id="quiz-form-status" class="form-error"></div><button type="button" id="quiz-preview-button">Предпросмотр</button><iframe id="quiz-form-preview" title="Предпросмотр задания" sandbox="allow-scripts" hidden style="width:100%;height:340px;border:1px solid var(--line);margin-top:12px"></iframe>', [{ key: 'apply', label: target ? 'Сохранить блок' : 'Вставить блок', primary: true }], body => {
      const options = config.options || ['', ''], items = config.items || [{ id: 'item-1', text: '' }];
      const drawOptions = () => {
        $('#quiz-options').innerHTML = '<label class="field">Варианты ответа</label>' + options.map((text, i) => `<div class="form-row"><input type="radio" name="correct" value="${i}" ${i === (config.correct || 0) ? 'checked' : ''} aria-label="Правильный вариант ${i + 1}"><input name="option-${i}" value="${esc(text)}" aria-label="Вариант ${i + 1}" maxlength="4000"><button type="button" data-remove-option="${i}" title="Удалить вариант">${icon('x')}</button></div>`).join('') + '<button type="button" id="add-option">Добавить вариант</button>';
        $$('[data-remove-option]', body).forEach(b => b.onclick = () => { if (options.length <= 2) return; readOptions(); const i = +b.dataset.removeOption; options.splice(i, 1); if (config.correct === i) config.correct = 0; else if (config.correct > i) config.correct--; drawOptions(); });
        $('#add-option').onclick = () => { if (options.length >= 10) return; readOptions(); options.push(''); drawOptions(); }; paintIcons(body);
      };
      const readOptions = () => { options.forEach((_, i) => { options[i] = $(`[name="option-${i}"]`, body)?.value || ''; }); config.correct = +($('[name=correct]:checked', body)?.value || 0); };
      const readItems = () => items.forEach((item, i) => { item.id = $(`[name="item-id-${i}"]`, body)?.value || item.id; item.text = $(`[name="item-text-${i}"]`, body)?.value || ''; });
      const drawItems = () => {
        $('#quiz-checklist').innerHTML = field('ID чек-листа', 'checklist-id', config.id || 'check-' + crypto.randomUUID().slice(0, 8)) + items.map((item, i) => `<div class="quiz-item">${field('ID пункта', `item-id-${i}`, item.id)}${miniToolbar(`item-text-${i}`)}${textarea('Текст пункта (Markdown)', `item-text-${i}`, item.text, 3)}<div class="table-tools"><button type="button" data-item-up="${i}" title="Выше">${icon('arrow-up')}</button><button type="button" data-item-down="${i}" title="Ниже">${icon('arrow-down')}</button><button type="button" data-remove-item="${i}" title="Удалить">${icon('x')}</button></div></div>`).join('') + '<button type="button" id="add-item">Добавить пункт</button>';
        $$('[data-remove-item]', body).forEach(b => b.onclick = () => { if (items.length <= 1) return; readItems(); items.splice(+b.dataset.removeItem, 1); drawItems(); });
        for (const [attr, delta] of [['itemUp', -1], ['itemDown', 1]]) $$(`[data-item-${delta < 0 ? 'up' : 'down'}]`, body).forEach(b => b.onclick = () => { readItems(); const i = +b.dataset[attr], j = i + delta; if (j < 0 || j >= items.length) return; [items[i], items[j]] = [items[j], items[i]]; drawItems(); });
        $('#add-item').onclick = () => { if (items.length >= 100) return; readItems(); items.push({ id: 'item-' + crypto.randomUUID().slice(0, 8), text: '' }); drawItems(); }; bindMini(body);
      };
      drawOptions(); drawItems();
      const visibility = () => { const type = $('[name=type]', body).value; $('#quiz-options').hidden = type !== 'choice'; $('#quiz-checklist').hidden = type !== 'checklist'; };
      $('[name=type]', body).onchange = visibility; visibility(); bindMini(body);
      const gather = () => {
        readOptions(); readItems();
        const q = { type: $('[name=type]', body).value, question: $('[name=question]', body).value, hint: $('[name=hint]', body).value, answer: $('[name=answer]', body).value };
        if (q.type === 'choice') Object.assign(q, { options, correct: +$('[name=correct]:checked', body).value });
        if (q.type === 'checklist') Object.assign(q, { id: $('[name=checklist-id]', body).value, items });
        return q;
      };
      $('#quiz-preview-button').onclick = () => run(async () => { const q = await api('quiz-validate', { config: gather() }); const frame = $('#quiz-form-preview'); frame.hidden = false; frame.srcdoc = await previewHTML('```quiz\n' + JSON.stringify(q) + '\n```', current().path.split('/')[1]); });
      body.collect = gather;
    });
    if (!result) return;
    config = result.collected || config;
    try {
      config = await api('quiz-validate', { config });
      if (target) target.update({ source: JSON.stringify(config, null, 2) }); else rich.command('insertQuiz', { config });
      return;
    } catch (error) { notify(error.message); }
  }
}
async function mathDialog(target) {
  const answer = await modal('Формула LaTeX', selectField('Размещение', 'display', [{ value: 'inline', label: 'В строке' }, { value: 'block', label: 'Отдельным блоком' }], target?.node.type === 'mathInline' ? 'inline' : 'block') + textarea('Выражение', 'source', target?.attrs.source || '', 6));
  if (!answer) return;
  if (target) target.update({ source: answer.data.source }); else rich.command('insertMath', { block: answer.data.display === 'block', source: answer.data.source });
}
async function footnoteDialog(target) {
  const notes = []; rich.editor.state.doc.descendants((n, pos) => { if (n.type.name === 'footnoteDefinition') notes.push({ ...n.attrs, pos }); });
  const answer = await modal('Сноска', selectField('Существующая сноска', 'existing', [{ value: '', label: 'Новая сноска' }, ...notes.map(n => ({ value: n.id, label: n.id }))], target?.attrs.id || '') + field('ID', 'id', target?.attrs.id || 'note-' + (notes.length + 1)) + miniToolbar('source') + textarea('Содержание (Markdown)', 'source', target?.attrs.source || '', 7), [{ key: 'apply', label: target ? 'Применить' : 'Вставить сноску', primary: true }], body => {
    $('[name=existing]', body).onchange = e => { const n = notes.find(n => n.id === e.target.value); if (n) { $('[name=id]', body).value = n.id; $('[name=source]', body).value = n.source; } }; bindMini(body);
  });
  if (!answer) return;
  const id = answer.data.id.trim(); if (!id || /[\[\]\s]/.test(id)) throw new Error('Укажите ID без пробелов и скобок');
  if (target && id !== target.attrs.id) {
    if (notes.some(n => n.id === id)) throw new Error('Сноска с таким ID уже существует');
    let tr = rich.editor.state.tr;
    rich.editor.state.doc.descendants((n, pos) => { if (['footnoteReference', 'footnoteDefinition'].includes(n.type.name) && n.attrs.id === target.attrs.id) tr = tr.setNodeMarkup(pos, undefined, { ...n.attrs, id }); });
    rich.editor.view.dispatch(tr);
  }
  rich.applyFootnote({ id, source: answer.data.source, insertReference: !target });
}
async function glossaryDialog(target) {
  const glossary = await api('glossary');
  const answer = await modal('Термин глоссария', selectField('Термин', 'existing', [{ value: '', label: 'Новый термин' }, ...Object.entries(glossary).map(([key, value]) => ({ value: key, label: value.title }))], target?.attrs.key || '') + field('ID термина', 'key', target?.attrs.key || '') + field('Название', 'title', glossary[target?.attrs.key]?.title || '') + textarea('Определение', 'definition', glossary[target?.attrs.key]?.definition || '', 4) + field('Ссылка', 'url', glossary[target?.attrs.key]?.url || '') + (current() ? field('Другой текст в статье', 'label', target?.attrs.label || '') : ''), [{ key: 'save', label: 'Сохранить термин' }, ...(current() ? [{ key: 'insert', label: target ? 'Применить к ссылке' : 'Сохранить и вставить', primary: true }] : [])], body => {
    $('[name=existing]', body).onchange = e => { const key = e.target.value, value = glossary[key]; if (!value) return; for (const field of ['title', 'definition', 'url']) $(`[name=${field}]`, body).value = value[field] || ''; $('[name=key]', body).value = key; };
  });
  if (!answer) return;
  await api('glossary-save', answer.data); state.changed.add('articles/glossary.json');
  if (answer.action === 'insert') { if (target) target.update({ key: answer.data.key, label: answer.data.label || null }); else rich.command('insertGlossary', { key: answer.data.key, label: answer.data.label || null }); }
  notify('Термин сохранён'); scheduleCheck();
}
async function rawDialog(target) {
  const answer = await modal('Исходник блока', textarea('Markdown / HTML', 'source', target?.attrs.source || '', 14));
  if (answer) { if (target) target.update({ source: answer.data.source }); else rich.command('insertRaw', { source: answer.data.source }); }
}
async function pickFile(kind = 'media') {
  const input = $('#file-picker'); input.accept = kind === 'media' ? 'image/*' : ''; input.value = '';
  return new Promise(resolve => { input.onchange = () => resolve(input.files[0] || null); input.oncancel = () => resolve(null); input.click(); });
}
async function uploadFile(file, kind) {
  const doc = current(); if (!doc) throw new Error('Сначала откройте статью');
  status('Загрузка ' + file.name + '…');
  const query = new URLSearchParams({ category: doc.path.split('/')[1], kind, name: file.name });
  const response = await fetch('/api/upload?' + query, { method: 'POST', headers: { 'Content-Type': 'application/octet-stream', 'X-Editor-Token': boot.token }, body: file });
  const result = await response.json(); if (!result.ok) throw new Error(result.error);
  state.changed.add(result.result.path); status('Материал добавлен'); return result.result;
}
async function imageDialog(target) {
  const assets = await api('assets', { category: current().path.split('/')[1] });
  const answer = await modal('Изображение', `<button type="button" id="choose-image">${icon('image')}Выбрать файл с компьютера</button>` + selectField('Материалы раздела', 'asset', [{ value: '', label: 'Выбрать…' }, ...assets.filter(a => /\.(png|jpe?g|webp|avif|gif|svg)$/i.test(a.name)).map(a => ({ value: a.url, label: a.name }))]) + field('Путь или URL', 'src', target?.attrs.src || '') + field('Подпись / альтернативный текст', 'alt', target?.attrs.alt || '') + field('Ширина, px или %', 'width', target?.attrs.width || '') + '<img id="image-form-preview" alt="" style="max-width:100%;max-height:220px;object-fit:contain">', [{ key: 'apply', label: target ? 'Применить' : 'Вставить', primary: true }], body => {
    const update = () => { const src = $('[name=src]', body).value; $('#image-form-preview').src = assetURL(src); };
    $('#choose-image').onclick = () => run(async () => { const file = await pickFile(); if (file) { const data = await uploadFile(file, 'media'); $('[name=src]', body).value = data.relative; update(); } });
    $('[name=asset]', body).onchange = e => { $('[name=src]', body).value = e.target.value; update(); };
    $('[name=src]', body).oninput = update; if (target) update();
  });
  if (!answer) return;
  if (!answer.data.src || /^(?:javascript|data):/i.test(answer.data.src)) throw new Error('Выберите изображение');
  if (answer.data.width && !/^\d+(?:\.\d+)?(?:px|%)?$/.test(answer.data.width)) throw new Error('Ширина задаётся числом пикселей или процентов');
  const attrs = { src: answer.data.src, alt: answer.data.alt, width: answer.data.width || null, attributeSource: target?.attrs.attributeSource || '' };
  if (target) target.update(attrs); else rich.command('insertImage', attrs);
}
async function attachmentDialog() {
  const assets = await api('assets', { category: current().path.split('/')[1] });
  const answer = await modal('Кнопка скачивания', '<button type="button" id="choose-attachment">Выбрать файл с компьютера</button>' + selectField('Файлы раздела', 'asset', [{ value: '', label: 'Выбрать…' }, ...assets.filter(a => a.path.includes('/files/')).map(a => ({ value: a.url, label: a.name }))]) + field('Путь или URL', 'href') + field('Название кнопки', 'label', 'Скачать файл'), undefined, body => {
    $('[name=asset]', body).onchange = e => { $('[name=href]', body).value = e.target.value; };
    $('#choose-attachment').onclick = () => run(async () => { const file = await pickFile('files'); if (!file) return; const data = await uploadFile(file, 'files'); $('[name=href]', body).value = data.relative; $('[name=label]', body).value = 'Скачать ' + file.name; });
  });
  if (!answer) return;
  if (!answer.data.href || /^(?:javascript|data):/i.test(answer.data.href)) throw new Error('Выберите файл для скачивания');
  rich.command('insertDownload', { href: answer.data.href, label: answer.data.label });
}
async function tableDialog() {
  if (rich.editor.isActive('table')) {
    const result = await modal('Таблица', '<div class="menu-list">' + [['addRowBefore', 'Строка выше'], ['addRowAfter', 'Строка ниже'], ['deleteRow', 'Удалить строку'], ['addColumnBefore', 'Столбец слева'], ['addColumnAfter', 'Столбец справа'], ['deleteColumn', 'Удалить столбец'], ['toggleHeaderRow', 'Строка заголовков'], ['align-left', 'Выровнять влево'], ['align-center', 'По центру'], ['align-right', 'Выровнять вправо'], ['deleteTable', 'Удалить таблицу']].map(([value, label]) => `<label class="check-field"><input type="radio" name="command" value="${value}">${label}</label>`).join('') + '</div>');
    if (!result?.data.command) return;
    if (result.data.command.startsWith('align-')) rich.editor.chain().focus().setCellAttribute('align', result.data.command.slice(6)).run();
    else rich.editor.chain().focus()[result.data.command]().run(); return;
  }
  const answer = await modal('Новая таблица', field('Столбцы', 'cols', 3, 'number', 'min=1 max=12') + field('Строки данных', 'rows', 3, 'number', 'min=1 max=100'));
  if (!answer) return;
  const rows = +answer.data.rows, cols = +answer.data.cols;
  if (rows < 1 || rows > 100 || cols < 1 || cols > 12) throw new Error('Допустимо 1–12 столбцов и 1–100 строк');
  rich.editor.chain().focus().insertTable({ rows: rows + 1, cols, withHeaderRow: true }).run();
}
async function tabsDialog(target) {
  if (target) {
    const panels = structuredClone(target.node.content || []);
    const answer = await modal('Вкладки', '<div id="tab-panels-list"></div><button type="button" id="add-tab-panel">Добавить вкладку</button>', [{ key: 'apply', label: 'Применить', primary: true }], body => {
      const read = () => panels.forEach((p, i) => { p.attrs = { ...p.attrs, title: $(`[name="tab-title-${i}"]`, body).value }; });
      const draw = () => {
        $('#tab-panels-list').innerHTML = panels.map((p, i) => `<div class="form-row"><input name="tab-title-${i}" value="${esc(p.attrs?.title || '')}" aria-label="Название вкладки ${i + 1}"><button type="button" data-tab-up="${i}" title="Выше">${icon('arrow-up')}</button><button type="button" data-tab-down="${i}" title="Ниже">${icon('arrow-down')}</button><button type="button" data-tab-remove="${i}" title="Удалить вкладку вместе с содержимым" ${panels.length === 1 ? 'disabled' : ''}>${icon('trash-2')}</button></div>`).join('');
        $$('[data-tab-remove]', body).forEach(b => b.onclick = () => { if (panels.length < 2) return; read(); panels.splice(+b.dataset.tabRemove, 1); draw(); });
        for (const [name, delta] of [['tabUp', -1], ['tabDown', 1]]) $$(`[data-tab-${delta < 0 ? 'up' : 'down'}]`, body).forEach(b => b.onclick = () => { read(); const i = +b.dataset[name], j = i + delta; if (j < 0 || j >= panels.length) return; [panels[i], panels[j]] = [panels[j], panels[i]]; draw(); }); paintIcons(body);
      };
      $('#add-tab-panel').onclick = () => { read(); panels.push({ type: 'tabPanel', attrs: { title: 'Вкладка ' + (panels.length + 1) }, content: [{ type: 'paragraph' }] }); draw(); };
      body.collect = () => { read(); if (panels.some(p => !p.attrs.title.trim())) throw new Error('Укажите названия вкладок'); return panels; }; draw();
    });
    if (answer) { const pos = target.getPos ? target.getPos() : target.pos; const live = rich.editor.state.doc.nodeAt(pos); if (live?.type.name !== 'tabGroup') throw new Error('Группа вкладок изменилась'); const node = rich.editor.schema.nodeFromJSON({ ...target.node, content: answer.collected }); rich.editor.view.dispatch(rich.editor.state.tr.replaceWith(pos, pos + live.nodeSize, node)); }
    return;
  }
  const result = await modal('Группа вкладок', textarea('Названия вкладок — каждое с новой строки', 'titles', 'Вкладка 1\nВкладка 2', 4));
  if (result) { const titles = result.data.titles.split('\n').map(s => s.trim()).filter(Boolean); if (!titles.length) throw new Error('Добавьте вкладку'); rich.command('insertTabs', { panels: titles.map(title => ({ title, markdown: '' })), newGroup: true }); }
}
async function calloutDialog() {
  const result = await modal('Информационный блок', selectField('Тип', 'kind', [{ value: 'note', label: 'Важно' }, { value: 'warning', label: 'Осторожно' }, { value: 'example', label: 'Пример' }, { value: 'tip', label: 'Совет' }]) + field('Свой заголовок (необязательно)', 'title'));
  if (result) rich.command('insertCallout', { kind: result.data.kind, title: result.data.title || null, markdown: '' });
}
async function codeDialog() {
  const result = await modal('Блок кода', field('Язык', 'language', 'python', 'text', 'list="code-languages"') + '<datalist id="code-languages"><option>python</option><option>cpp</option><option>javascript</option><option>ini</option><option>json</option><option>bash</option><option>powershell</option><option>md</option><option>text</option></datalist>' + textarea('Код', 'source', '', 10));
  if (result) rich.editor.chain().focus().insertContent({ type: 'codeBlock', attrs: { language: result.data.language, info: result.data.language, fence: '```' }, content: result.data.source ? [{ type: 'text', text: result.data.source }] : [] }).run();
}
async function definitionDialog(abbreviation = false) {
  const result = await modal(abbreviation ? 'Сокращение' : 'Определение', field(abbreviation ? 'Сокращение' : 'Термин', 'term') + textarea('Определение', 'definition', '', 5));
  if (result) rich.command('insertRaw', { source: abbreviation ? `*[${result.data.term}]: ${result.data.definition}` : `${result.data.term}\n: ${result.data.definition.replace(/\n/g, '\n    ')}` });
}
async function insertDialog() {
  const choices = [['tabs', 'Вкладки', 'book-open'], ['callout', 'Информационный блок', 'info'], ['quiz', 'Вопрос с ответами', 'help-circle'], ['exercise', 'Открытое задание', 'file-text'], ['checklist', 'Чек-лист', 'list-checks'], ['table', 'Таблица', 'table-2'], ['image', 'Изображение', 'image'], ['attachment', 'Скачивание файла', 'paperclip'], ['codeblock', 'Блок кода', 'code'], ['math', 'Формула', 'sigma'], ['footnote', 'Сноска', 'hash'], ['glossary', 'Термин глоссария', 'book-open'], ['definition', 'Список определений', 'list'], ['abbreviation', 'Сокращение', 'file-text'], ['hr', 'Разделитель', 'ellipsis'], ['raw', 'Исходник блока', 'code']];
  const result = await modal('Вставить', '<div class="menu-list insert-menu">' + choices.map(([key, label, glyph]) => `<button type="button" data-insert="${key}">${icon(glyph)}${esc(label)}</button>`).join('') + '</div>', [], body => $$('[data-insert]', body).forEach(b => b.onclick = () => { const resolve = modalResolve; modalResolve = null; $('#modal').close(); resolve({ action: b.dataset.insert }); }));
  if (result) await insertBlock(result.action);
}
async function insertBlock(kind) {
  const actions = { tabs: tabsDialog, callout: calloutDialog, quiz: () => quizDialog(null, 'choice'), exercise: () => quizDialog(null, 'exercise'), checklist: () => quizDialog(null, 'checklist'), table: tableDialog, image: imageDialog, attachment: attachmentDialog, codeblock: codeDialog, math: mathDialog, footnote: footnoteDialog, glossary: glossaryDialog, definition: () => definitionDialog(), abbreviation: () => definitionDialog(true), hr: () => rich.editor.chain().focus().setHorizontalRule().run(), raw: rawDialog };
  return actions[kind]?.();
}

const defaults = { save: 'Ctrl+KeyS', bold: 'Ctrl+KeyB', italic: 'Ctrl+KeyI', code: 'Ctrl+Backquote', link: 'Ctrl+KeyK', image: 'Ctrl+Shift+KeyI', table: 'Ctrl+Shift+KeyT', insert: 'Ctrl+Shift+KeyB', source: 'Ctrl+Shift+KeyM', find: 'Ctrl+KeyF', undo: 'Ctrl+KeyZ', redo: 'Ctrl+Shift+KeyZ' };
const commandNames = { save: 'Сохранить', bold: 'Полужирный', italic: 'Курсив', code: 'Строчный код', link: 'Ссылка', image: 'Изображение', table: 'Таблица', insert: 'Вставить блок', source: 'Режим Markdown', find: 'Поиск', undo: 'Отменить', redo: 'Повторить' };
function keyName(e) { return [e.ctrlKey || e.metaKey ? 'Ctrl' : '', e.altKey ? 'Alt' : '', e.shiftKey ? 'Shift' : '', e.code].filter(Boolean).join('+'); }
async function settingsDialog() {
  const bindings = { ...defaults, ...state.settings.shortcuts };
  const answer = await modal('Настройки редактора', field('Адрес публичного сайта', 'public_url', state.settings.public_url || 'https://vdn.robo548.ru') + '<h3>Горячие клавиши</h3>' + Object.entries(commandNames).map(([key, label]) => field(label, key, bindings[key], 'text', 'data-shortcut autocomplete=off')).join('') + '<div class="table-tools"><button type="button" id="reset-shortcuts">Сбросить</button><button type="button" id="export-shortcuts">Экспорт</button><button type="button" id="import-shortcuts">Импорт</button></div><div id="shortcut-status" class="form-error"></div>', [{ key: 'save', label: 'Сохранить', primary: true }], body => {
    const validate = () => { const values = $$('[data-shortcut]', body).map(i => i.value).filter(Boolean); $('#shortcut-status').textContent = new Set(values).size === values.length ? '' : 'Некоторые сочетания повторяются'; };
    $$('[data-shortcut]', body).forEach(input => input.onkeydown = e => { e.preventDefault(); e.stopPropagation(); if (['Control', 'Shift', 'Alt', 'Meta'].includes(e.key)) return; input.value = keyName(e); validate(); });
    $('#reset-shortcuts').onclick = () => { Object.entries(defaults).forEach(([k, v]) => { $(`[name=${k}]`, body).value = v; }); validate(); };
    $('#export-shortcuts').onclick = () => { const data = Object.fromEntries($$('[data-shortcut]', body).map(i => [i.name, i.value])); const a = document.createElement('a'); const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })); a.href = url; a.download = 'knowbase-shortcuts.json'; a.click(); setTimeout(() => URL.revokeObjectURL(url), 2000); };
    $('#import-shortcuts').onclick = () => run(async () => { const file = await pickFile('files'); if (!file) return; const data = JSON.parse(await file.text()); for (const key of Object.keys(defaults)) if (typeof data[key] === 'string') $(`[name=${key}]`, body).value = data[key]; validate(); });
  });
  if (!answer) return;
  const shortcuts = Object.fromEntries(Object.keys(defaults).map(k => [k, answer.data[k]]));
  const values = Object.values(shortcuts).filter(Boolean); if (new Set(values).size !== values.length) throw new Error('У команд не должны повторяться горячие клавиши');
  state.settings = await api('settings', { values: { public_url: answer.data.public_url, shortcuts } }); notify('Настройки сохранены');
}
function insertSource(value, suffix = '') {
  const selection = sourceEditor.state.selection.main;
  const selected = sourceEditor.state.sliceDoc(selection.from, selection.to);
  sourceEditor.dispatch({ changes: { from: selection.from, to: selection.to, insert: value + selected + suffix }, selection: { anchor: selection.from + value.length, head: selection.from + value.length + selected.length } }); sourceEditor.focus();
}
async function command(name) {
  if (name === 'save') return saveArticle();
  if (!current()) return notify('Выберите статью');
  if (name === 'source') return switchView(state.view === 'source' ? 'visual' : 'source');
  if (name === 'find') { await switchView('source'); openSearchPanel(sourceEditor); return; }
  if (state.view === 'source') {
    if (name === 'undo') return sourceUndo(sourceEditor);
    if (name === 'redo') return sourceRedo(sourceEditor);
    if (['bold', 'italic', 'code'].includes(name)) { const marker = { bold: '**', italic: '*', code: '`' }[name]; return insertSource(marker, marker); }
    if (name === 'link') return linkDialog();
    await switchView('visual');
  }
  if (['undo', 'redo'].includes(name)) return rich.editor.chain().focus()[name]().run();
  if (name === 'insert') return insertDialog();
  if (name === 'link') return linkDialog();
  if (name === 'image') return imageDialog();
  if (name === 'table') return tableDialog();
  const methods = { bold: 'toggleBold', italic: 'toggleItalic', code: 'toggleCode', bulletList: 'toggleBulletList', orderedList: 'toggleOrderedList', blockquote: 'toggleBlockquote' };
  if (methods[name]) rich.editor.chain().focus()[methods[name]]().run(); updateToolbar();
}
async function deployDialog(extra = []) {
  const dirty = [...state.docs.values()].filter(isDirty);
  if (dirty.length && !await confirm('Есть несохранённые изменения', 'На сервер отправляются версии с диска. Продолжить без несохранённых правок?', 'Продолжить')) return;
  const events = await api('deploy-events');
  const profile = state.deployProfile || {};
  const articles = state.catalog.articles;
  const ignored = new Set(profile.ignored_articles || []);
  const answer = await modal('Выгрузка на сервер', '<div class="form-grid">' + field('IP или hostname', 'host', profile.host || '') + field('Порт SSH', 'port', profile.port || 22, 'number') + field('Логин', 'login', profile.login || '') + field('Пароль', 'password', '', 'password', 'autocomplete=off') + `<div class="full">${field('Абсолютный путь к проекту', 'project', profile.project || '/opt/knowbase-md')}</div></div><h3>Статьи</h3><div class="file-list"><table class="modal-table"><thead><tr><th>Отправить</th><th>Статья</th><th>Игнорировать</th></tr></thead><tbody>` + articles.map(a => `<tr><td><input type="checkbox" name="article" value="${esc(a.path)}" aria-label="Отправить ${esc(a.title)}" ${!ignored.has(a.path) && (state.changed.has(a.path) || a.path === state.active || extra.includes(a.path)) ? 'checked' : ''} ${ignored.has(a.path) ? 'disabled' : ''}></td><td>${esc(a.title)}</td><td><input type="checkbox" name="ignored" value="${esc(a.path)}" aria-label="Игнорировать ${esc(a.title)}" ${ignored.has(a.path) ? 'checked' : ''}></td></tr>`).join('') + '</tbody></table></div>' + (events.length ? '<h3>Подтверждаемые удаления</h3>' + events.map(e => `<label class="check-field"><input type="checkbox" name="delete" value="${esc(e.id)}">${esc(e.path)}${e.destination ? ' → ' + esc(e.destination) : ''}</label>`).join('') : ''), [{ key: 'plan', label: 'Подключиться и сравнить', primary: true }, { key: 'profile', label: 'Сохранить настройки без подключения' }], body => {
    const missing = [...ignored].filter(path => !articles.some(a => a.path === path));
    if (missing.length) body.insertAdjacentHTML('beforeend', '<h3>Исключения для отсутствующих файлов</h3>' + missing.map(path => `<label class="check-field"><input type="checkbox" name="ignored" value="${esc(path)}" checked>${esc(path)}</label>`).join(''));
    $$('[name=ignored]', body).forEach(box => box.onchange = () => { const send = [...$$('[name=article]', body)].find(i => i.value === box.value); if (send) { send.disabled = box.checked; if (box.checked) send.checked = false; } });
  });
  if (!answer) return;
  status('Подключение к серверу…');
  const p = { host: answer.data.host.trim(), port: +answer.data.port, login: answer.data.login.trim(), project: answer.data.project.trim(), ignored_articles: [...new Set(answer.values.getAll('ignored'))] };
  await api('deploy-profile', { profile: p }); state.deployProfile = p;
  if (answer.action === 'profile') { notify('Подключение и исключения сохранены'); return; }
  let connection = await job('deploy-connect', { password: answer.data.password });
  if (connection.state === 'approval_required') {
    if (!await confirm('Подтвердите ключ сервера', `${connection.host}:${connection.port}\n${connection.key_type}\n${connection.fingerprint}`, 'Доверять этому ключу')) return;
    connection = await job('deploy-connect', { password: answer.data.password, approval_token: connection.approval_token });
  }
  answer.data.password = ''; if (connection.state !== 'connected') throw new Error('Подключение не установлено');
  status('Сравнение файлов…');
  const selected = answer.values.getAll('article');
  const changed = [...new Set([...state.changed, ...extra])].filter(path => !/^articles\/[^/]+\/[^/]+\.md$/.test(path) || selected.includes(path));
  const plan = await job('deploy-plan', { articles: selected, changed_files: changed, deletion_event_ids: answer.values.getAll('delete') });
  const labels = { create: 'Добавить', update: 'Заменить', delete: 'Удалить', none: 'Без изменений' };
  if (!plan.changed.length) {
    if (plan.warnings?.length) await modal('Нет файлов для выгрузки', plan.warnings.map(w => `<p>${esc(typeof w === 'string' ? w : w.message || JSON.stringify(w))}</p>`).join(''), [{ key: 'close', label: 'Закрыть', primary: true }]);
    else notify('На сервере уже актуальные файлы');
    await api('deploy-close'); return;
  }
  const decision = await modal('Подтверждение выгрузки', `<p>${esc(p.host)} · ${esc(p.project)}</p><div class="file-list"><table class="modal-table"><thead><tr><th>Действие</th><th>Файл</th></tr></thead><tbody>${plan.operations.filter(o => o.action !== 'none').map(o => `<tr><td>${esc(labels[o.action])}${o.conflict ? ' ⚠' : ''}</td><td>${esc(o.path)}</td></tr>`).join('')}</tbody></table></div>` + (plan.conflicts.length ? `<label class="check-field"><input type="checkbox" name="overwrite">Разрешаю замену ${plan.conflicts.length} конфликтующих файлов на сервере</label>` : '') + (plan.warnings?.length ? plan.warnings.map(w => `<p class="form-error">${esc(typeof w === 'string' ? w : w.message || JSON.stringify(w))}</p>`).join('') : '') + (state.problems.length ? `<p class="form-error">В проекте есть замечания: ${state.problems.length}. Проверьте их перед отправкой.</p>` : ''), [{ key: 'publish', label: `Выгрузить (${plan.changed.length})`, primary: true }]);
  if (!decision) { await api('deploy-close'); return; }
  if (plan.conflicts.length && !decision.data.overwrite) { await api('deploy-close'); throw new Error('Конфликтующие файлы не подтверждены'); }
  await api('deploy-start', { id: plan.id, overwrite_conflicts: plan.conflicts });
  const progress = modal('Выгрузка', '<progress id="deploy-progress" max="1"></progress><p id="deploy-progress-file" class="muted"></p><pre id="deploy-result"></pre>', [{ key: 'stop', label: 'Отменить отправку' }]);
  let stop = false; progress.then(result => { if (result?.action === 'stop' || result === null) { stop = true; run(() => api('deploy-cancel')); } });
  for (;;) {
    const info = await api('deploy-status');
    if ($('#deploy-progress')) { $('#deploy-progress').max = info.total || 1; $('#deploy-progress').value = info.completed || 0; $('#deploy-progress-file').textContent = info.path || info.phase || ''; }
    if (['completed', 'failed', 'cancelled'].includes(info.state)) {
      if (!stop && modalResolve) { const resolve = modalResolve; modalResolve = null; $('#modal').close(); resolve({ action: 'done' }); }
      await api('deploy-close');
      if (info.state !== 'completed') throw new Error(info.error?.message || 'Выгрузка отменена');
      plan.changed.forEach(path => state.changed.delete(path)); notify('Материалы выгружены'); status('Выгрузка завершена'); return;
    }
    await new Promise(resolve => setTimeout(resolve, 400));
  }
}

async function boobaDialog() {
  const targetPath = 'articles/02-BOOBA/00-links.md';
  if (state.docs.has(targetPath) && isDirty(state.docs.get(targetPath))) { notify('Сначала сохраните статью со ссылками БУБА'); return; }
  const config = await api('booba-config');
  const sources = config.sources.length ? config.sources.map(s => ({ ...s })) : [
    { path: (state.home || '') + '\\Desktop\\BOOBA 548', group: 'modified', recursive: false },
    { path: (state.home || '') + '\\Desktop\\booba_stp', group: 'original', recursive: false },
  ];
  const choice = await modal('Детали БУБА — исходники', '<div id="booba-sources"></div><button type="button" id="booba-add-source">Добавить папку или STEP-файл</button>', [{ key: 'scan', label: 'Просканировать', primary: true }], body => {
    const read = () => sources.forEach((s, i) => { s.path = $(`[name="source-${i}"]`, body).value; s.group = $(`[name="group-${i}"]`, body).value; });
    const draw = () => {
      $('#booba-sources').innerHTML = sources.map((s, i) => `<div class="booba-row">${field('Путь к папке или STP/STEP', `source-${i}`, s.path)}${selectField('Группа', `group-${i}`, [{ value: 'modified', label: 'Наши детали' }, { value: 'original', label: 'Оригинальные модели' }], s.group)}<button type="button" data-remove-source="${i}">Убрать источник</button></div>`).join('');
      $$('[data-remove-source]', body).forEach(b => b.onclick = () => { read(); sources.splice(+b.dataset.removeSource, 1); draw(); });
    };
    $('#booba-add-source').onclick = () => { read(); sources.push({ path: '', group: 'modified', recursive: false }); draw(); }; draw(); body.collect = () => { read(); return sources; };
  });
  if (!choice) return;
  await api('booba-config', { sources: choice.collected || sources }); status('Сканирование моделей…');
  const scan = await job('booba-scan');
  const rows = scan.rows, previews = new Map();
  const labels = { new: 'Новая деталь', changed: 'Изменена', unchanged: 'Без изменений', old: 'Старая версия', missing: 'Нет в исходниках', conflict: 'Конфликт источников' };
  const result = await modal('Детали БУБА — изменения', `<p class="muted">${rows.length} моделей</p>` + rows.map((row, i) => {
    const blocked = ['old', 'missing', 'conflict'].includes(row.status);
    if (blocked) return `<section class="booba-row"><strong>${esc(row.title || row.current?.title || row.part_id)}</strong><span class="muted">${esc(labels[row.status])}</span><small>${esc(row.source || '')}</small></section>`;
    return `<section class="booba-row" data-booba-row="${i}"><label class="check-field"><input type="checkbox" name="select-part" value="${i}" ${['new', 'changed'].includes(row.status) ? 'checked' : ''}><strong>${esc(row.title)}</strong> · ${esc(labels[row.status])}</label><small class="muted">${esc(row.source)}</small><div class="fields">${field('Название', `title-${i}`, row.title)}${field('Версия', `version-${i}`, row.version || '')}${field('Дата', `date-${i}`, row.date, 'date')}</div>${field('Имя файла', `filename-${i}`, row.filename)}${selectField('Группа', `part-group-${i}`, [{ value: 'modified', label: 'Наши детали' }, { value: 'original', label: 'Оригинальные модели' }], row.group)}<div class="fields">${[0, 1, 2].map((v, axis) => field('Поворот ' + 'XYZ'[axis] + ', °', `pose-${i}-${axis}`, (row.current?.orientation?.[axis] || 0) * 180 / Math.PI, 'number')).join('')}</div>${row.requires_confirmation ? `<label class="check-field"><input type="checkbox" name="confirm-${i}">Подтверждаю эту модель без новой версии</label>` : ''}<button type="button" data-render-part="${i}">Построить превью</button><img data-preview-part="${i}" alt="Превью детали" ${row.current?.preview ? `src="/02-BOOBA/${esc(row.current.preview)}"` : 'hidden'}><span data-render-status="${i}" class="muted"></span></section>`;
  }).join('') + (scan.warnings.length ? '<h3>Упоминания в статье о сборке</h3>' + scan.warnings.map(w => `<p class="muted">${esc(typeof w === 'string' ? w : w.message || JSON.stringify(w))}</p>`).join('') : ''), [{ key: 'apply', label: 'Обновить выбранные детали', primary: true }], body => {
    const renderPart = async i => {
      const row = rows[i], label = $(`[data-render-status="${i}"]`, body), button = $(`[data-render-part="${i}"]`, body);
      label.textContent = 'Построение…'; button.disabled = true;
      try {
        const modulePath = '/editor/booba.js'; const renderer = await import(modulePath);
        const response = await fetch('/api/booba-model?' + new URLSearchParams({ source: row.source }), { headers: { 'X-Editor-Token': boot.token } });
        if (!response.ok) throw new Error((await response.json()).error);
        const orientation = [0, 1, 2].map(axis => +$(`[name="pose-${i}-${axis}"]`, body).value * Math.PI / 180);
        const data = await renderer.renderStepPreview(await response.arrayBuffer(), orientation);
        const preview = await api('booba-preview', { source: row.source, preview: data.dataUrl, dimensions: data.dimensions, meshes: data.meshes, orientation, expected_sha256: row.sha256 });
        previews.set(i, { key: preview.key, orientation });
        const image = $(`[data-preview-part="${i}"]`, body); image.src = data.dataUrl; image.hidden = false; label.textContent = 'Готово';
      } finally { button.disabled = false; }
    };
    $$('[data-render-part]', body).forEach(b => b.onclick = () => run(() => renderPart(+b.dataset.renderPart)));
    body.collect = () => ({ selected: new FormData($('#modal-form')).getAll('select-part').map(Number), values: Object.fromEntries(new FormData($('#modal-form'))) });
  });
  if (!result) return;
  const selected = result.collected?.selected || result.values.getAll('select-part').map(Number);
  if (!selected.length) throw new Error('Выберите хотя бы одну деталь');
  const edits = selected.map(i => {
    const row = rows[i], preview = previews.get(i);
    if (!preview) throw new Error('Сначала постройте превью: ' + row.title);
    const orientation = [0, 1, 2].map(axis => +result.data[`pose-${i}-${axis}`] * Math.PI / 180);
    if (orientation.some((v, j) => v !== preview.orientation[j])) throw new Error('После изменения поворота нужно перестроить превью');
    return { id: row.id, preview_key: preview.key, orientation, title: result.data[`title-${i}`], version: result.data[`version-${i}`] || null, date: result.data[`date-${i}`], filename: result.data[`filename-${i}`], group: result.data[`part-group-${i}`], confirm: !!result.data[`confirm-${i}`] };
  });
  if (!await confirm('Применить обновление деталей?', `Моделей: ${edits.length}. Будут обновлены таблицы, превью и два ZIP-архива.`, 'Применить')) return;
  const applied = await job('booba-apply', { selected: edits, revision: scan.revision });
  const publicFiles = applied.publish_plan.changed_files; publicFiles.forEach(p => state.changed.add(p));
  await refreshCatalog(); await openArticle(targetPath, true); await checkLinks(true);
  const update = await modal('Запись об обновлении БУБА', field('Дата', 'date', new Date().toLocaleDateString('en-CA'), 'date') + textarea('Комментарий', 'note', 'Обновлены модели деталей БУБА.', 3), [{ key: 'update', label: 'Записать обновление', primary: true }, { key: 'skip', label: 'Не менять запись' }]);
  if (update?.action === 'update') { current().meta.updated = update.data.date; current().meta['update-note'] = update.data.note; await saveArticle(true); }
  notify('Таблицы и архивы БУБА обновлены');
}

async function initialise() {
  paintIcons(); createEditors();
  const data = await api('bootstrap'); state.catalog = data.catalog; state.settings = data.settings; state.deployProfile = data.deploy_profile; state.home = data.home; state.changed = new Set(data.pending_publication || []);
  document.documentElement.dataset.dark = localStorage.getItem('knowbase.editor.dark') || 'false';
  renderCatalog(); renderInspector(); status('Готово');
  $('#catalog-search').oninput = renderCatalog;
  $$('[data-action]').forEach(button => button.onclick = () => run(async () => {
    const action = button.dataset.action;
    if (action === 'catalog') { $('.app-layout').classList.toggle('catalog-visible'); return; }
    if (action === 'new') return newArticleDialog(); if (action === 'save') return saveArticle(); if (action === 'refresh') return refreshCatalog();
    if (action === 'category-new') return categoryDialog(); if (action === 'settings') return settingsDialog(); if (action === 'article-menu') return articleMenu();
    if (action === 'trash-list') return trashDialog(); if (action === 'glossary') return glossaryDialog(); if (action === 'check') { state.inspector = 'problems'; renderInspector(); return checkLinks(true); }
    if (action === 'deploy') return deployDialog(); if (action === 'booba') return boobaDialog();
    if (action === 'properties') { $('.app-layout').classList.toggle(innerWidth <= 980 ? 'inspector-visible' : 'inspector-hidden'); }
    if (action === 'theme') { const dark = document.documentElement.dataset.dark !== 'true'; document.documentElement.dataset.dark = String(dark); localStorage.setItem('knowbase.editor.dark', String(dark)); if (state.view === 'preview') await updatePreview(); }
  }));
  document.addEventListener('keydown', e => { if (e.key === 'Escape') $('.app-layout').classList.remove('catalog-visible'); });
  $$('[data-view]').forEach(button => button.onclick = () => run(() => switchView(button.dataset.view)));
  $$('[data-command]').forEach(button => { button.onmousedown = e => e.preventDefault(); button.onclick = () => run(() => command(button.dataset.command)); });
  $$('[data-inspector]').forEach(button => button.onclick = () => { state.inspector = button.dataset.inspector; $$('[data-inspector]').forEach(b => b.setAttribute('aria-selected', String(b === button))); renderInspector(); });
  $('#block-type').onchange = e => { if (!current()) return; const level = +e.target.value; if (level) rich.editor.chain().focus().toggleHeading({ level }).run(); else rich.editor.chain().focus().setParagraph().run(); };
  document.addEventListener('keydown', e => {
    if ($('#modal').open) return;
    const key = keyName(e), bindings = { ...defaults, ...state.settings.shortcuts };
    const found = Object.entries(bindings).find(([, value]) => value === key);
    if (!found) return;
    e.preventDefault(); e.stopImmediatePropagation(); run(() => command(found[0]));
  }, true);
  for (const type of ['drop', 'paste']) $('#rich-editor').addEventListener(type, e => {
    const files = [...(type === 'drop' ? e.dataTransfer?.files || [] : e.clipboardData?.files || [])];
    if (!files.length || !current()) return;
    e.preventDefault(); e.stopImmediatePropagation();
    run(async () => { for (const file of files) { const media = file.type.startsWith('image/'); const asset = await uploadFile(file, media ? 'media' : 'files'); if (media) rich.command('insertImage', { src: asset.relative, alt: '' }); else rich.command('insertDownload', { href: asset.relative, label: 'Скачать ' + file.name }); } });
  }, true);
  $('#rich-editor').addEventListener('dragover', e => { if (e.dataTransfer?.types.includes('Files')) e.preventDefault(); });
  window.addEventListener('beforeunload', e => { if ([...state.docs.values()].some(isDirty)) { e.preventDefault(); e.returnValue = ''; } });
  window.addEventListener('message', e => {
    if (e.source !== $('#preview-pane').contentWindow || e.data?.type !== 'editor-preview-link') return;
    try { const url = new URL(e.data.href); if (url.origin === location.origin) { const article = state.catalog.articles.find(a => a.url === decodeURI(url.pathname)); if (article) run(() => openArticle(article.path)); } else if (['http:', 'https:', 'mailto:'].includes(url.protocol)) window.open(url.href, '_blank', 'noopener,noreferrer'); } catch {}
  });
  await loadScript('/editor/vendor/mathjax/tex-svg.js').catch(() => {});
}
window.MathJax = { tex: { inlineMath: [['\\(', '\\)']], displayMath: [['\\[', '\\]']] }, svg: { fontCache: 'local' }, options: { enableMenu: false } };
initialise().catch(e => { status(e.message); notify(e.message); console.error(e); });
