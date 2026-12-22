import test from 'node:test';import assert from 'node:assert/strict';import {adaptStitch} from './stitch.js';
test('accepts Stitch Tailwind export',()=>assert.equal(adaptStitch('<script src="https://cdn.tailwindcss.com?plugins=forms,container-queries"></script>').ok,true));test('rejects Next wrapper',()=>assert.equal(adaptStitch('stitch from next').ok,false));
