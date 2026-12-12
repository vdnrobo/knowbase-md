import MarkdownIt from 'markdown-it';

const paragraph = (content = []) => ({ type: 'paragraph', content });
const text = (value, marks = []) => value ? { type: 'text', text: value, ...(marks.length ? { marks } : {}) } : null;
const nonempty = content => content.length ? content : [paragraph()];
const indent = value => value.split('\n').map(line => line ? `    ${line}` : '').join('\n');

/** Preview URLs only. Source attributes are never rewritten by this function. */
export function safeUrl(value, image = false) {
  if (typeof value !== 'string' || /[\x00-\x20\x7f\\]/.test(value) || value.startsWith('//')) return '';
  const scheme = /^([a-z][a-z\d+.-]*):/i.exec(value)?.[1]?.toLowerCase();
  return !scheme || (image ? ['http', 'https'] : ['http', 'https', 'mailto', 'tel']).includes(scheme) ? value : '';
}

/** Same supported shapes as knowledge.validate_quiz; retain unknown fields in source. */
export function parseQuiz(source) {
  try {
    const q = JSON.parse(source);
    if (!q || !['choice', 'exercise', 'checklist'].includes(q.type)) return null;
    if (['question', 'hint', 'answer'].some(k => q[k] !== undefined && (typeof q[k] !== 'string' || q[k].length > 16000))) return null;
    if (!q.question?.trim()) return null;
    if (q.type === 'choice' && (!Array.isArray(q.options) || q.options.length < 2 || q.options.length > 10 ||
      q.options.some(s => typeof s !== 'string' || !s.trim() || s.length > 4000) ||
      !Number.isInteger(q.correct) || q.correct < 0 || q.correct >= q.options.length)) return null;
    if (q.type === 'checklist') {
      const validID = id => typeof id === 'string' && /^[a-z\d][a-z\d_-]{0,79}$/i.test(id);
      if (!validID(q.id) || !Array.isArray(q.items) || !q.items.length || q.items.length > 100) return null;
      if (q.items.some(i => !i || !validID(i.id) || typeof i.text !== 'string' || !i.text.trim() || i.text.length > 4000)) return null;
      if (new Set(q.items.map(i => i.id)).size !== q.items.length) return null;
    }
    return q;
  } catch { return null; }
}

function installDialect(md) {
  const referenceRule = md.block.ruler.__rules__.find(rule => rule.name === 'reference').fn;
  const line = (state, n) => state.src.slice(state.bMarks[n] + state.tShift[n], state.eMarks[n]);
  const bodyEnd = (state, start, end, required) => {
    let n = start;
    while (n < end && (!line(state, n).trim() || state.sCount[n] >= required)) n++;
    // Leave separating blank lines to the enclosing parser.
    while (n > start && !line(state, n - 1).trim()) n--;
    return n;
  };
  md.block.ruler.before('fence', 'site_container', (state, start, end, silent) => {
    if (state.sCount[start] - state.blkIndent > 3) return false;
    const head = line(state, start);
    const tab = /^(===!?)[ \t]+"((?:\\.|[^"\\])*)"[ \t]*$/.exec(head);
    const callout = /^!!![ \t]+([\w-]+)(?:[ \t]+"((?:\\.|[^"\\])*)")?[ \t]*$/.exec(head);
    if (!tab && !callout) return false;
    if (silent) return true;
    const base = state.sCount[start];
    const panels = [];
    let n = start;
    do {
      const match = tab ? /^(===!?)[ \t]+"((?:\\.|[^"\\])*)"[ \t]*$/.exec(line(state, n)) : callout;
      const stop = bodyEnd(state, n + 1, end, base + 4);
      const source = state.getLines(n + 1, stop, base + 4, false);
      const children = [];
      // Collect definitions document-wide before any nested inline parsing.
      state.md.block.parse(source, state.md, state.env, children);
      panels.push({ title: match[2]?.replace(/\\(["\\])/g, '$1') ?? null, tokens: children, source });
      n = stop;
      if (!tab) break;
      while (n < end && !line(state, n).trim()) n++;
      if (n >= end || state.sCount[n] !== base || !/^===[ \t]+"/.test(line(state, n))) break;
    } while (n < end);
    const token = state.push(tab ? 'site_tabs' : 'site_callout', '', 0);
    token.map = [start, n];
    token.meta = tab ? { newGroup: tab[1] === '===!', panels } : { kind: callout[1], ...panels[0] };
    state.line = n;
    return true;
  }, { alt: ['paragraph', 'reference', 'blockquote'] });

  md.block.ruler.before('reference', 'site_footnote', (state, start, end, silent) => {
    if (state.sCount[start] - state.blkIndent > 3) return false;
    const match = /^\[\^([^\]\n]+)\]:[ \t]*(.*)$/.exec(line(state, start));
    if (!match) return false;
    if (silent) return true;
    const stop = bodyEnd(state, start + 1, end, state.sCount[start] + 4);
    const rest = state.getLines(start + 1, stop, state.sCount[start] + 4, false);
    state.env.footnotes ??= [];
    state.env.footnotes.push({ type: 'footnoteDefinition', attrs: { id: match[1], source: (match[2] + (rest ? `\n${rest}` : '')).replace(/\n+$/, '') } });
    const token = state.push('site_definition', '', 0);
    token.map = [start, stop];
    state.line = stop;
    return true;
  }, { alt: ['paragraph', 'reference'] });
  md.block.ruler.before('reference', 'site_reference_source', (state, start, end, silent) => {
    if (!referenceRule(state, start, end, silent)) return false;
    if (!silent) {
      state.env.referenceSources ??= [];
      state.env.referenceSources.push(state.getLines(start, state.line, state.blkIndent, false).replace(/\n$/, ''));
    }
    return true;
  }, { alt: ['paragraph', 'reference'] });

  md.block.ruler.before('fence', 'site_math', (state, start, end, silent) => {
    if (state.sCount[start] - state.blkIndent > 3 || !line(state, start).startsWith('$$')) return false;
    const first = line(state, start).slice(2);
    let source, stop;
    if (/\$\$\s*$/.test(first)) { source = first.replace(/\$\$\s*$/, ''); stop = start + 1; }
    else {
      stop = start + 1;
      while (stop < end && !/^\$\$\s*$/.test(line(state, stop))) stop++;
      if (stop === end) return false;
      source = (first ? `${first}\n` : '') + state.getLines(start + 1, stop, state.sCount[start], false).replace(/\n$/, '');
      stop++;
    }
    if (silent) return true;
    const token = state.push('site_math', '', 0);
    token.content = source;
    token.map = [start, stop];
    state.line = stop;
    return true;
  }, { alt: ['paragraph', 'reference', 'blockquote'] });

  // Python-Markdown constructs not represented by this schema remain source atoms.
  md.block.ruler.before('paragraph', 'site_unsupported', (state, start, end, silent) => {
    const value = line(state, start);
    const definitionList = start + 1 < end && /^:[ \t]+/.test(line(state, start + 1));
    if (!/^\*\[[^\]]+\]:/.test(value) && !definitionList && !/^\{[^}]+\}\s*$/.test(value) && !/^\[TOC\]\s*$/i.test(value)) return false;
    if (silent) return true;
    let stop = start + 1;
    while (stop < end && line(state, stop).trim()) stop++;
    const token = state.push('site_raw', '', 0);
    token.content = state.getLines(start, stop, state.blkIndent, false).replace(/\n$/, '');
    token.map = [start, stop];
    state.line = stop;
    return true;
  });

  md.inline.ruler.before('emphasis', 'site_inline', (state, silent) => {
    const tail = state.src.slice(state.pos);
    let match, type, attrs, length;
    if (state.linkLevel === 0 && (match = /^\[\[([^\[\]|\n]+)(?:\|([^\]\n]*))?\]\]/.exec(tail))) {
      type = 'site_glossary'; attrs = { key: match[1], label: match[2] ?? null }; length = match[0].length;
    } else if ((match = /^\[\^([^\]\n]+)\]/.exec(tail))) {
      type = 'site_ref'; attrs = { id: match[1] }; length = match[0].length;
    } else if (tail[0] === '$' && tail[1] !== '$' && tail[1] && !/\s/.test(tail[1])) {
      let close = 1;
      while (close < tail.length) {
        if (tail[close] === '\\') { close += 2; continue; }
        if (tail[close] === '$') break;
        close++;
      }
      if (close >= tail.length || /\s/.test(tail[close - 1]) || /\d/.test(tail[close + 1] || '') || tail.slice(1, close).includes('\n')) return false;
      type = 'site_inline_math'; attrs = { source: tail.slice(1, close) }; length = close + 1;
    } else return false;
    // A glossary token is not a nested link when markdown-it scans a link label.
    if (silent && type === 'site_glossary') return false;
    if (!silent) { const token = state.push(type, '', 0); token.meta = attrs; }
    state.pos += length;
    return true;
  });
  // '$' is not a markdown-it text terminator; interrupt text runs explicitly.
  const originalText = md.inline.ruler.__rules__.find(rule => rule.name === 'text').fn;
  md.inline.ruler.at('text', (state, silent) => {
    const dollar = state.src.indexOf('$', state.pos);
    if (dollar === state.pos) return false;
    const max = state.posMax;
    if (dollar > state.pos && dollar < max) state.posMax = dollar;
    const result = originalText(state, silent);
    state.posMax = max;
    return result;
  });
  md.core.ruler.after('inline', 'site_attributes', state => {
    const visit = (tokens, source, nested = false) => {
      for (let i = 0; i < tokens.length; i++) {
        const token = tokens[i];
        if (token.type === 'site_tabs') token.meta.panels.forEach(panel => visit(panel.tokens, panel.source, true));
        if (token.type === 'site_callout') visit(token.meta.tokens, token.meta.source, true);
        if (token.type === 'fence') {
          token.meta = { ...token.meta, closed: new RegExp(`^\\s*${token.markup[0]}{${token.markup.length},}\\s*$`).test(source.split('\n')[token.map[1] - 1] || '') };
        }
        if (token.type !== 'inline') continue;
        if (nested || token.children == null) { token.children = []; md.inline.parse(token.content, md, state.env, token.children); }
        const prev = tokens[i - 1];
        const last = token.children.at(-1);
        const id = last?.type === 'text' && /\s*\{#([^}\s]+)\}\s*$/.exec(last.content);
        if (prev?.type === 'heading_open' && id) {
          prev.attrSet('id', id[1]);
          last.content = last.content.slice(0, id.index);
        }
        for (let j = 1; j < token.children.length; j++) {
          const suffix = token.children[j];
          const attr = suffix.type === 'text' && /^\{([^}\n]*)\}/.exec(suffix.content);
          const before = token.children[j - 1];
          if (!attr || !['image', 'link_close'].includes(before.type)) continue;
          let target = before;
          if (before.type === 'link_close') {
            let depth = 1;
            for (let k = j - 2; k >= 0; k--) {
              if (token.children[k].type === 'link_close') depth++;
              if (token.children[k].type === 'link_open' && --depth === 0) { target = token.children[k]; break; }
            }
          }
          target.meta = { attributeSource: attr[0], download: /(?:^|\s)\.download(?:\s|$)/.test(attr[1]),
            width: /(?:^|\s)width\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s]+))/.exec(attr[1])?.slice(1).find(v => v !== undefined) ?? null };
          suffix.content = suffix.content.slice(attr[0].length);
        }
      }
    };
    visit(state.tokens, state.src);
  });
}

export function createMarkdownCodec() {
  const md = new MarkdownIt({ html: true, linkify: false, typographer: false, breaks: false });
  // Unsafe destinations must survive as source, but are never assigned to live DOM URLs.
  md.validateLink = () => true;
  installDialect(md);

  function inline(tokens) {
    // Nested containers bypass markdown-it's top-level text_join pass.
    const joined = [];
    for (const token of tokens || []) {
      if (token.type === 'text' || token.type === 'text_special') {
        if (joined.at(-1)?.type === 'text') joined.at(-1).content += token.content;
        else joined.push({ ...token, type: 'text' });
      } else joined.push(token);
    }
    const result = [], marks = [];
    const push = node => { if (node) result.push({ ...node, ...(marks.length && !node.marks ? { marks: marks.map(m => ({ ...m })) } : {}) }); };
    for (const t of joined) {
      const markNames = { strong: 'bold', em: 'italic', s: 'strike', link: 'link' };
      if (t.type.endsWith('_open') && markNames[t.type.slice(0, -5)]) {
        const type = markNames[t.type.slice(0, -5)];
        marks.push({ type, ...(type === 'link' ? { attrs: { href: t.attrGet('href'), title: t.attrGet('title'), download: t.meta?.download ?? false, attributeSource: t.meta?.attributeSource ?? '' } } : {}) });
      } else if (t.type.endsWith('_close') && markNames[t.type.slice(0, -6)]) marks.pop();
      else if (t.type === 'text') push(text(t.content));
      else if (t.type === 'softbreak') push({ type: 'softBreak' });
      else if (t.type === 'hardbreak') push({ type: 'hardBreak' });
      else if (t.type === 'code_inline') push({ type: 'text', text: t.content, marks: [...marks, { type: 'code' }] });
      else if (t.type === 'image') push({ type: 'image', attrs: { src: t.attrGet('src'), alt: t.content, title: t.attrGet('title'), width: t.meta?.width ?? null, attributeSource: t.meta?.attributeSource ?? '' } });
      else if (t.type === 'site_glossary') push({ type: 'glossaryToken', attrs: t.meta });
      else if (t.type === 'site_ref') push({ type: 'footnoteReference', attrs: t.meta });
      else if (t.type === 'site_inline_math') push({ type: 'mathInline', attrs: t.meta });
      else if (t.type === 'html_inline') push({ type: 'rawInline', attrs: { source: t.content } });
      else throw new Error(`Unsupported inline token: ${t.type}`);
    }
    return result;
  }

  function blocks(tokens, source = '') {
    const root = [], stack = [root];
    const append = node => stack.at(-1).push(node);
    for (const t of tokens) {
      if (['thead_open', 'thead_close', 'tbody_open', 'tbody_close', 'site_definition'].includes(t.type)) continue;
      const names = { paragraph: 'paragraph', heading: 'heading', blockquote: 'blockquote', bullet_list: 'bulletList', ordered_list: 'orderedList', list_item: 'listItem', table: 'table', tr: 'tableRow', th: 'tableHeader', td: 'tableCell' };
      if (t.type.endsWith('_open') && names[t.type.slice(0, -5)]) {
        const node = { type: names[t.type.slice(0, -5)], content: [] };
        if (node.type === 'heading') node.attrs = { level: Number(t.tag.slice(1)), id: t.attrGet('id') };
        if (node.type === 'orderedList') node.attrs = { start: Number(t.attrGet('start') || 1) };
        if (node.type === 'tableCell' || node.type === 'tableHeader') node.attrs = { align: t.attrGet('style')?.replace('text-align:', '') ?? null };
        append(node); stack.push(node.content);
      } else if (t.type.endsWith('_close') && names[t.type.slice(0, -6)]) {
        const content = stack.pop();
        if (['td_close', 'th_close'].includes(t.type)) content.splice(0, content.length, paragraph(content.slice()));
      } else if (t.type === 'inline') stack.at(-1).push(...inline(t.children));
      else if (t.type === 'fence' || t.type === 'code_block') {
        const info = t.info.trim();
        if (info === 'quiz' && parseQuiz(t.content) && t.meta?.closed) append({ type: 'quiz', attrs: { source: t.content.replace(/\n$/, ''), fence: t.markup || '```' } });
        else append({ type: 'codeBlock', attrs: { language: info.split(/\s/)[0] || null, info, fence: t.markup || '```', trailingNewline: t.content.endsWith('\n') }, content: t.content ? [text(t.content.replace(/\n$/, ''))] : [] });
      } else if (t.type === 'hr') append({ type: 'horizontalRule' });
      else if (t.type === 'site_tabs') append({ type: 'tabGroup', attrs: { newGroup: t.meta.newGroup }, content: t.meta.panels.map(p => ({ type: 'tabPanel', attrs: { title: p.title }, content: nonempty(blocks(p.tokens)) })) });
      else if (t.type === 'site_callout') append({ type: 'callout', attrs: { kind: t.meta.kind, title: t.meta.title }, content: nonempty(blocks(t.meta.tokens)) });
      else if (t.type === 'site_math') append({ type: 'mathBlock', attrs: { source: t.content } });
      else if (['html_block', 'site_raw'].includes(t.type)) append({ type: 'rawBlock', attrs: { source: t.content.replace(/\n$/, '') } });
      else {
        if (!t.map) throw new Error(`Unsupported block token: ${t.type}`);
        append({ type: 'rawBlock', attrs: { source: source.split('\n').slice(...t.map).join('\n') } });
      }
    }
    return root;
  }

  function parse(markdown) {
    const source = String(markdown ?? '').replace(/\r\n?/g, '\n');
    const env = {};
    const content = blocks(md.parse(source, env), source);
    // Reference definitions are consumed by markdown-it. Preserve them for unused refs too.
    if (env.referenceSources?.length) content.push({ type: 'rawBlock', attrs: { source: env.referenceSources.join('\n\n') } });
    content.push(...(env.footnotes || []));
    return { type: 'doc', content: nonempty(content) };
  }

  return { parse, serialize: serializeMarkdown, markdownIt: md };
}

const escapeText = value => value.replace(/&/g, '&amp;').replace(/([\\`*_[\]<>~$|])/g, '\\$1')
  .replace(/(^|\n)([ \t]*)([#+>-]|\d+[.)])(?=\s)/g, '$1$2\\$3')
  .replace(/(^|\n)([ \t]*)(?=-{3,}\s*$|={2,}|!!!)/g, '$1$2\\')
  .replace(/(^|\n)( {4,}|\t+)/g, (match, start, spaces) => start + '&#32;' + spaces.slice(1));
const quote = value => String(value).replace(/\\/g, '\\\\').replace(/"/g, '\\"').replace(/\n/g, ' ');
const destination = value => `<${String(value || '').replace(/ /g, '%20').replace(/</g, '%3C').replace(/>/g, '%3E').replace(/\n/g, '%0A')}>`;
const titleSuffix = title => title == null ? '' : ` "${quote(title)}"`;

function attributeSuffix(a, image = false) {
  let source = a.attributeSource || '';
  if (image) {
    const width = /(?:^|\s)width\s*=\s*(?:"[^"]*"|'[^']*'|[^\s}]+)/;
    const inner = source.slice(1, -1);
    const match = width.exec(inner);
    if (match) {
      const replacement = a.width == null || a.width === '' ? '' : `${/^\s/.test(match[0]) ? ' ' : ''}width="${quote(a.width)}"`;
      source = `{${inner.replace(width, replacement).trim()}}`;
    } else if (a.width != null && a.width !== '') source = source ? source.slice(0, -1) + ` width="${quote(a.width)}"}` : `{width="${quote(a.width)}"}`;
  } else {
    const hasDownload = /(?:^|\s)\.download(?=\s|$)/.test(source.slice(1, -1));
    if (hasDownload && !a.download) source = `{${source.slice(1, -1).replace(/(?:^|\s)\.download(?=\s|$)/, '').trim()}}`;
    if (!hasDownload && a.download) source = source ? source.slice(0, -1) + ' .download}' : '{.download}';
  }
  return source === '{}' ? '' : source;
}

function codeSpan(value) {
  const runs = value.match(/`+/g) || [];
  const fence = '`'.repeat(Math.max(0, ...runs.map(r => r.length)) + 1);
  const pad = /^`|`$/.test(value) || /^ .* $/.test(value) && /[^ ]/.test(value) ? ' ' : '';
  return fence + pad + value + pad + fence;
}

function serializeInline(nodes = []) {
  // Keep a link mark open across formatted children so it remains one clickable link.
  let out = '', activeLink = null, linkBody = '';
  const flush = () => {
    if (activeLink) out += `[${linkBody}](${destination(activeLink.href)}${titleSuffix(activeLink.title)})${attributeSuffix(activeLink)}`;
    activeLink = null; linkBody = '';
  };
  for (const node of nodes) {
    const a = node.attrs || {};
    let value;
    switch (node.type) {
      case 'text': value = node.marks?.some(m => m.type === 'code') ? codeSpan(node.text) : escapeText(node.text); break;
      case 'hardBreak': value = '  \n'; break;
      case 'softBreak': value = '\n'; break;
      case 'image': value = `![${escapeText(a.alt || '')}](${destination(a.src)}${titleSuffix(a.title)})${attributeSuffix(a, true)}`; break;
      case 'glossaryToken': value = `[[${a.key}${a.label == null ? '' : `|${a.label}`}]]`; break;
      case 'footnoteReference': value = `[^${a.id}]`; break;
      case 'mathInline': value = `$${a.source || ''}$`; break;
      case 'rawInline': value = a.source || ''; break;
      default: throw new Error(`Cannot export inline node: ${node.type}`);
    }
    for (const mark of [...(node.marks || [])].reverse()) {
      if (mark.type === 'code' || mark.type === 'link') continue;
      const delimiter = { bold: '**', italic: '*', strike: '~~', underline: null }[mark.type];
      if (delimiter) {
        const [, leading, middle, trailing] = /^(\s*)([\s\S]*?)(\s*)$/.exec(value);
        value = leading + (middle ? delimiter + middle + delimiter : '') + trailing;
      } else if (mark.type === 'underline') value = `<u>${value}</u>`;
      else throw new Error(`Cannot export mark: ${mark.type}`);
    }
    const link = node.marks?.find(m => m.type === 'link')?.attrs || null;
    if (JSON.stringify(link) !== JSON.stringify(activeLink)) { flush(); activeLink = link; }
    if (activeLink) linkBody += value; else out += value;
  }
  flush();
  return out;
}

function fenced(node, info, source) {
  const a = node.attrs || {};
  const old = /^[`~]{3,}$/.test(a.fence || '') ? a.fence : '```';
  const char = old[0] === '`' && info.includes('`') ? '~' : old[0];
  const runs = source.match(new RegExp(`^ {0,3}${char}{3,}[ \\t]*$`, 'gm')) || [];
  const fence = char.repeat(Math.max(old.length, 3, ...runs.map(run => run.trim().length + 1)));
  return `${fence}${info}\n${source}\n${fence}`;
}

function block(node) {
  const a = node.attrs || {}, content = node.content || [];
  switch (node.type) {
    case 'paragraph': return serializeInline(content);
    case 'heading': return '#'.repeat(a.level || 1) + ' ' + serializeInline(content) + (a.id ? ` {#${a.id}}` : '');
    case 'blockquote': return serializeBlocks(content).split('\n').map(line => `>${line ? ` ${line}` : ''}`).join('\n');
    case 'bulletList': case 'orderedList': return content.map((item, i) => {
      const marker = node.type === 'bulletList' ? '- ' : `${(a.start || 1) + i}. `;
      const body = serializeBlocks(item.content || []);
      return marker + body.replace(/\n/g, '\n' + ' '.repeat(marker.length));
    }).join('\n\n');
    case 'codeBlock': {
      const source = content.map(n => n.text || '').join('');
      return fenced(node, a.info != null && (a.info.split(/\s/)[0] || null) === (a.language || null) ? a.info : a.language || '', source);
    }
    case 'horizontalRule': return '---';
    case 'tabGroup': return content.map((panel, i) => `${i === 0 && a.newGroup ? '===!' : '==='} "${quote(panel.attrs?.title || '')}"\n${indent(serializeBlocks(panel.content || []))}`).join('\n\n');
    case 'callout': return `!!! ${a.kind || 'note'}${a.title == null ? '' : ` "${quote(a.title)}"`}\n${indent(serializeBlocks(content))}`;
    case 'mathBlock': return `$$\n${a.source || ''}\n$$`;
    case 'quiz': return fenced(node, 'quiz', a.source || '{}');
    case 'rawBlock': return a.source || '';
    case 'footnoteDefinition': return `[^${a.id}]: ${(a.source || '').replace(/\n/g, '\n    ')}`;
    case 'table': {
      if (content.some((row, index) => row.content?.some(cell => (cell.attrs?.colspan || 1) !== 1 || (cell.attrs?.rowspan || 1) !== 1 || cell.content?.length !== 1 || cell.content[0]?.type !== 'paragraph' || cell.type !== (index === 0 ? 'tableHeader' : 'tableCell')))) {
        // Python-Markdown's md_in_html preserves tables outside pipe-table syntax.
        return '<table markdown="1">\n' + content.map(row => '<tr markdown="1">\n' + (row.content || []).map(cell => {
          const tag = cell.type === 'tableHeader' ? 'th' : 'td';
          const ca = cell.attrs || {};
          const span = ['colspan', 'rowspan'].filter(key => Number(ca[key]) > 1).map(key => ` ${key}="${Number(ca[key])}"`).join('');
          const align = ['left', 'center', 'right'].includes(ca.align) ? ` style="text-align: ${ca.align}"` : '';
          return `<${tag}${span}${align} markdown="block">\n\n${serializeBlocks(cell.content || [])}\n\n</${tag}>`;
        }).join('\n') + '\n</tr>').join('\n') + '\n</table>';
      }
      const row = r => '| ' + (r.content || []).map(c => serializeInline(c.content?.[0]?.content).replace(/(\\*)\|/g, (match, slashes) => slashes.length % 2 ? match : `${slashes}\\|`).replace(/\n/g, '<br>')).join(' | ') + ' |';
      const divider = '| ' + (content[0]?.content || []).map(c => ({ left: ':---', center: ':---:', right: '---:' }[c.attrs?.align] || '---')).join(' | ') + ' |';
      return content.length ? [row(content[0]), divider, ...content.slice(1).map(row)].join('\n') : '';
    }
    default: throw new Error(`Cannot export block node: ${node.type}`);
  }
}

function serializeBlocks(nodes) {
  return nodes.map((node, i) => {
    // Prevent adjacent independent tab groups from merging on the next parse.
    if (node.type === 'tabGroup' && nodes[i - 1]?.type === 'tabGroup') return block({ ...node, attrs: { ...node.attrs, newGroup: true } });
    return block(node);
  }).join('\n\n');
}

export function serializeMarkdown(doc) {
  if (doc?.type !== 'doc') throw new TypeError('Expected a TipTap doc JSON object');
  return serializeBlocks(doc.content || []).replace(/\n+$/, '') + '\n';
}

const defaultCodec = createMarkdownCodec();
export const parseMarkdown = markdown => defaultCodec.parse(markdown);
export const markdownToJSON = parseMarkdown;
export const jsonToMarkdown = serializeMarkdown;
