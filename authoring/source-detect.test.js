import test from 'node:test';
import assert from 'node:assert/strict';
import {detectSource} from './source-detect.js';

test('detects the Claude bundler marker and parser version', () => {
  const result = detectSource('<script type="__bundler/template"></script>', {filename: 'index.html'});
  assert.equal(result.source, 'claude');
  assert.equal(result.parserVersion, '2.1');
  assert.deepEqual(result.matchedKinds, ['html-script-type']);
});

test('requires all strict DESIGN.md fingerprints', () => {
  const valid = detectSource('---\nname: x\ncolors: {}\n---', {filename: 'DESIGN.md'});
  assert.equal(valid.source, 'designmd');
  assert.equal(valid.confidencePct, 100);
  assert.equal(detectSource('---\nname: x\n---', {filename: 'DESIGN.md'}).source, '');
  assert.equal(detectSource('---\nname: x\ncolors: {}\n---', {filename: 'notes.md'}).source, '');
});

test('scores all Stitch directory signals', () => {
  const result = detectSource(
    '<script src="https://cdn.tailwindcss.com?plugins=forms,container-queries"></script> on-primary',
    {files: ['code.html', 'DESIGN.md', 'screen.png']},
  );
  assert.equal(result.source, 'stitch');
  assert.equal(result.confidencePct, 100);
});

test('returns no source for unsupported or empty input', () => {
  const result = detectSource('plain text');
  assert.equal(result.source, '');
  assert.equal(result.matchedClauses, 0);
});

test('prefers the specific React Native fingerprint over generic v0 JSX', () => {
  const result = detectSource(
    "import React from 'react'; import {View, Text, StyleSheet} from 'react-native'; "
      + 'export default function App(){return <View><Text>Hi</Text></View>} '
      + 'StyleSheet.create({root:{}})',
    {filename: 'App.tsx'},
  );
  assert.equal(result.source, 'react-native');
  assert.equal(result.confidencePct, 100);
});

test('prefers the specific Pencil fingerprint over generic v0 JSX', () => {
  const result = detectSource(
    "/* pencil export */ import React from 'react'; "
      + 'export default function App(){return <div>Hello</div>}',
    {filename: 'App.tsx'},
  );
  assert.equal(result.source, 'pencil');
  assert.equal(result.confidencePct, 100);
});
