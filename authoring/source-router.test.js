import test from 'node:test';
import assert from 'node:assert/strict';
import {routeSource,adapterFor,supportedSources} from './source-router.js';
test('routes explicit source through its adapter',()=>{const r=routeSource("import React from 'react'; export default function App(){return <View/>}",{source:'v0'});assert.equal(r.ok,true);assert.equal(r.source,'v0');});
test('rejects unknown and unsupported sources',()=>{assert.equal(routeSource('plain text').code,'unknown-source');assert.equal(adapterFor('missing'),null);assert.deepEqual([...supportedSources].sort(),['claude','designmd','pencil','react-native','stitch','v0']);});
test('routes detected React Native and Pencil sources to their adapters',()=>{
  const reactNative = "import React from 'react'; import {View, Text, StyleSheet} from 'react-native'; export default function App(){return <View><Text>Hi</Text></View>} StyleSheet.create({root:{}})";
  const pencil = "/* pencil export */ import React from 'react'; export default function App(){return <div>Hello</div>}";
  assert.equal(routeSource(reactNative,{filename:'App.tsx'}).source,'react-native');
  assert.equal(routeSource(reactNative,{filename:'App.tsx'}).ok,true);
  assert.equal(routeSource(pencil,{filename:'App.tsx'}).source,'pencil');
  assert.equal(routeSource(pencil,{filename:'App.tsx'}).ok,true);
});
