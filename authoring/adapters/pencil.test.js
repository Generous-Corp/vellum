import test from 'node:test';import assert from 'node:assert/strict';import {adaptPencil} from './pencil.js';
test('accepts resolved Pencil React styles',()=>assert.equal(adaptPencil("import React from 'react'; const x='--pencil-color';").ok,true));test('rejects binary and framework dependencies',()=>assert.equal(adaptPencil("import React from 'react'; import x from './design.pen'").ok,false));
