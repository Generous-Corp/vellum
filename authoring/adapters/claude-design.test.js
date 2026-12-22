import test from 'node:test';
import assert from 'node:assert/strict';
import {adaptClaudeDesign} from './claude-design.js';

test('accepts a Claude bundler template and preserves the document', () => {
  const html = '<div id="root"></div><script type="__bundler/template">x</script>';
  const result = adaptClaudeDesign(html);
  assert.equal(result.ok, true);
  assert.equal(result.payload.html, html);
  assert.equal(result.payload.rootTag, 'div');
});

test('records an optional manifest script', () => {
  const result = adaptClaudeDesign('<main id="root"></main><script type="__bundler/template"></script><script type="__bundler/manifest"></script>');
  assert.equal(result.payload.hasManifest, true);
  assert.deepEqual(result.payload.scriptTypes, ['__bundler/template', '__bundler/manifest']);
});

test('rejects ordinary HTML and unrelated script types', () => {
  assert.equal(adaptClaudeDesign('<main id="root"></main>').ok, false);
  assert.equal(adaptClaudeDesign('<script type="module"></script>').ok, false);
});

test('accepts whitespace and attributes in case-insensitive script end tags', () => {
  for (const close of ['</script >', '</SCRIPT\n>']) {
    const result = adaptClaudeDesign(`<main id="root"></main><script type="__bundler/template">x${close}`);
    assert.equal(result.ok, true, close);
    assert.deepEqual(result.payload.scriptTypes, ['__bundler/template']);
  }
});

test('skips malformed script candidates and handles nested script text safely', () => {
  const html = '<script type="broken"><div><script type="nested">ignored</script foo="bar">'
    + '<main id="root"></main><script type="__bundler/template">ok</script data-end="yes">'
    + '<script type="unterminated">';
  const result = adaptClaudeDesign(html);
  assert.equal(result.ok, true);
  assert.deepEqual(result.payload.scriptTypes, ['broken', '__bundler/template']);
});
