import test from 'node:test';
import assert from 'node:assert/strict';
import {detectSource} from './source-detect.js';
test('detects Claude bundle marker and parser version',()=>{const r=detectSource('<script type="__bundler/template"></script>',{filename:'index.html'});assert.equal(r.source,'claude');assert.equal(r.parserVersion,'2.1');});
test('requires strict DESIGN.md fingerprints',()=>{assert.equal(detectSource('---\nname: x\ncolors: {}\n---',{filename:'DESIGN.md'}).source,'designmd');assert.equal(detectSource('---\nname: x\n---',{filename:'DESIGN.md'}).source,'');});
test('scores Stitch directory signals',()=>{const r=detectSource('<script src="https://cdn.tailwindcss.com?plugins=forms,container-queries"></script> on-primary',{files:['code.html','DESIGN.md','screen.png']});assert.equal(r.source,'stitch');assert.equal(r.confidencePct,100);});
