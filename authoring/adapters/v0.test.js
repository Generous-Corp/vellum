import test from 'node:test';
import assert from 'node:assert/strict';
import {adaptV0} from './v0.js';

const valid = "import React from 'react';\nexport default function App(){return <div><input type=\"range\" /></div>}";

test('accepts a constrained single-file v0 component', () => {
  const result = adaptV0(valid);
  assert.equal(result.ok, true);
  assert.equal(result.payload.componentName, 'App');
  assert.deepEqual(result.payload.projectFiles, []);
});

test('selects a React file from a v0 project envelope', () => {
  const input = '[V0_FILE]tsx:file="README.md"\nignore\n[V0_FILE]tsx:file="app/page.tsx"\n' + valid;
  const result = adaptV0(input);
  assert.equal(result.ok, true);
  assert.deepEqual(result.payload.projectFiles, ['README.md', 'app/page.tsx']);
});

test('rejects imports outside host React', () => {
  const result = adaptV0(valid.replace("import React from 'react';", "import Link from 'next/link';"));
  assert.equal(result.ok, false);
  assert.equal(result.code, 'unsupported-v0-surface');
});

test('rejects dynamic and Tailwind surfaces', () => {
  assert.equal(adaptV0(`${valid} className=\"p-2\"`).ok, false);
  assert.equal(adaptV0(`${valid}\nfetch('/data')`).ok, false);
});

test('rejects non-range inputs and unsupported DOM tags', () => {
  assert.equal(adaptV0(valid.replace('type="range"', 'type="text"')).ok, false);
  assert.equal(adaptV0(valid.replace('<div>', '<textarea>')).ok, false);
});
