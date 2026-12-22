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
