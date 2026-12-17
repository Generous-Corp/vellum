import assert from 'node:assert/strict';
import test from 'node:test';
import {
    browserSvgGradientDependencies, indexBrowserSvgDefinitions,
} from '../src/browser-svg-gradients.js';

const node = (name, attributes = {}, children = []) => ({name, properties: {attributes}, children});
const tagName = (item) => item.name;

test('finds shared gradient references without duplicating local definitions', () => {
    const inherited = node('linearGradient', {id: 'base'});
    const shared = node('radialGradient', {id: 'shared', href: '#base'});
    const own = node('linearGradient', {id: 'own'});
    const svg = node('svg', {}, [own, node('path', {
        fill: 'url(#shared)', style: 'stroke: url("#own"); fill: url(#missing)',
    })]);
    const definitions = indexBrowserSvgDefinitions(
        node('document', {}, [node('svg', {}, [shared, inherited]), svg]), tagName);
    assert.deepEqual(browserSvgGradientDependencies(svg, definitions), [shared, inherited]);
});

test('honors the first matching ID and terminates cyclic dependencies', () => {
    const first = node('linearGradient', {id: 'first', href: '#second'});
    const second = node('linearGradient', {id: 'second', href: '#first'});
    const svg = node('svg', {}, [node('path', {fill: 'url(#first)', stroke: 'url(#masked)'})]);
    const definitions = indexBrowserSvgDefinitions(node('document', {}, [
        node('div', {id: 'masked'}), node('linearGradient', {id: 'masked'}), first, second, svg,
    ]), tagName);
    assert.deepEqual(browserSvgGradientDependencies(svg, definitions), [first, second]);
});

test('reads shared gradient definitions even when static SVG art has become an image', async () => {
    const { indexSnapshotSvgDefinitions } = await import('../src/browser-svg-gradients.js');
    const strings = ['svg', 'linearGradient', 'stop', 'id', 'paint', 'stop-color', '#904020'];
    const snapshot = { strings, documents: [{ nodes: {
        nodeName: [0, 1, 2],
        parentIndex: [-1, 0, 1],
        attributes: [[], [3, 4], [5, 6]],
    } }] };
    const paint = indexSnapshotSvgDefinitions(snapshot).get('paint');
    assert.equal(paint.name, 'linearGradient');
    assert.equal(paint.children[0].properties.attributes['stop-color'], '#904020');
});
