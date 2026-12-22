import test from 'node:test';
import assert from 'node:assert/strict';
import {adaptStitch} from './stitch.js';

const valid = "import React from 'react';\nexport default function Screen(){return <div style={{color: '#fff'}}>Stitch</div>}";

test('accepts a static Stitch React export', () => {
  const result = adaptStitch(valid);
  assert.equal(result.ok, true);
  assert.equal(result.payload.static, true);
  assert.equal(result.payload.tailwind, false);
});

test('rejects Next, React Native and MCP wrappers', () => {
  assert.equal(adaptStitch(`${valid}\nimport Link from 'next/link';`).ok, false);
  assert.equal(adaptStitch(`${valid}\nimport {View} from 'react-native';`).ok, false);
  assert.equal(adaptStitch(`${valid}\nconst x = mcp__stitch;`).ok, false);
});

test('rejects Tailwind, className and network surfaces', () => {
  assert.equal(adaptStitch(`${valid} className=\"text-sm\"`).ok, false);
  assert.equal(adaptStitch(`${valid}\nfetch('/data');`).ok, false);
});
