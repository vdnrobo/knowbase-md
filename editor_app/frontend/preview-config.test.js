import test from 'node:test';
import assert from 'node:assert/strict';
import { runInNewContext } from 'node:vm';
import { previewMathJaxConfig } from './preview-config.js';

test('preview math delimiters retain backslashes after inline script evaluation', () => {
  const window = {};
  runInNewContext(`window.MathJax = ${JSON.stringify(previewMathJaxConfig)};`, { window });
  const config = JSON.parse(JSON.stringify(window.MathJax));
  assert.deepEqual(config, previewMathJaxConfig);
  assert.deepEqual(config.tex.inlineMath, [['$', '$'], ['\\(', '\\)']]);
  assert.deepEqual(config.tex.displayMath, [['$$', '$$'], ['\\[', '\\]']]);
  for (const [start, end] of [...config.tex.inlineMath, ...config.tex.displayMath]) {
    assert.ok(!['(', ')', '[', ']'].includes(start));
    assert.ok(!['(', ')', '[', ']'].includes(end));
  }
});
