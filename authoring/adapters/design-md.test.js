import test from 'node:test';import assert from 'node:assert/strict';import {adaptDesignMd} from './design-md.js';
test('parses DESIGN.md frontmatter',()=>{const r=adaptDesignMd('---\nname: Demo\ncolors: blue\n---\n# Demo');assert.equal(r.ok,true);assert.equal(r.payload.frontmatter.name,'Demo');});test('requires name',()=>assert.equal(adaptDesignMd('---\ncolors: blue\n---').ok,false));
