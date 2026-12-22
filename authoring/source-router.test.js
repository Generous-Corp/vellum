import test from 'node:test';
import assert from 'node:assert/strict';
import {routeSource,adapterFor,supportedSources} from './source-router.js';
test('routes explicit source through its adapter',()=>{const r=routeSource("import React from 'react'; export default function App(){return <View/>}",{source:'v0'});assert.equal(r.ok,true);assert.equal(r.source,'v0');});
test('rejects unknown and unsupported sources',()=>{assert.equal(routeSource('plain text').code,'unknown-source');assert.equal(adapterFor('missing'),null);assert.deepEqual([...supportedSources].sort(),['claude','designmd','pencil','react-native','stitch','v0']);});
