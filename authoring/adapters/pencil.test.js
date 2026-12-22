import test from 'node:test';
import assert from 'node:assert/strict';
import {adaptPencil} from './pencil.js';

const valid = "import React from 'react';\nexport default function Card(){return <div style={{padding: 8}}>Gain</div>}";

test('accepts a resolved Pencil React export', () => {
  const result = adaptPencil(valid);
  assert.equal(result.ok, true);
  assert.equal(result.payload.resolvedTokens, true);
});

test('rejects unresolved Pencil tokens and source files', () => {
  assert.equal(adaptPencil(`${valid} --pencil-color`).ok, false);
  assert.equal(adaptPencil(`${valid}\nimport design from './card.pen';`).ok, false);
  assert.equal(adaptPencil(`${valid}\nimport design from './card.fig';`).ok, false);
});

test('rejects framework wrappers and malformed source', () => {
  assert.equal(adaptPencil(valid.replace("from 'react'", "from 'react-native'" )).ok, false);
  assert.equal(adaptPencil('Pencil JSON without a React component').ok, false);
});
