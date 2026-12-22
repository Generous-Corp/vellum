import test from 'node:test';
import assert from 'node:assert/strict';
import {adaptReactNative} from './react-native.js';

const valid = `import React from 'react';
import {StyleSheet, Text, View} from 'react-native';
const styles = StyleSheet.create({panel: {padding: 8}});
export default function GainStage(){return <View style={styles.panel}><Text>Gain</Text></View>}`;

test('accepts a styled React Native component', () => {
  const result = adaptReactNative(valid);
  assert.equal(result.ok, true);
  assert.deepEqual(result.payload.elements, ['View', 'Text']);
  assert.equal(result.payload.styleSheet, true);
});

test('rejects navigation, Expo and native APIs', () => {
  assert.equal(adaptReactNative(`${valid}\nimport {Navigation} from 'react-navigation';`).ok, false);
  assert.equal(adaptReactNative(`${valid}\nimport {Platform} from 'react-native';`).ok, false);
});

test('rejects missing StyleSheet.create and style arrays', () => {
  assert.equal(adaptReactNative(valid.replace('StyleSheet.create', 'StyleSheet.make')).ok, false);
  assert.equal(adaptReactNative(valid.replace('style={styles.panel}', 'style={[styles.panel]}')).ok, false);
});

test('rejects DOM elements and unsupported React Native imports', () => {
  assert.equal(adaptReactNative(valid.replace('<Text>', '<canvas>').replace('</Text>', '</canvas>')).ok, false);
  assert.equal(adaptReactNative(valid.replace('StyleSheet, ', 'Image, ')).ok, false);
});
