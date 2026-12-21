import assert from 'node:assert/strict';
import test from 'node:test';
import {
    browserSvgDefinitionDependencies, indexBrowserSvgDefinitions,
    indexSnapshotSvgDefinitions, serializeBrowserSvg,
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
    assert.deepEqual(browserSvgDefinitionDependencies(svg, definitions), [shared, inherited]);
});

test('honors the first matching ID and terminates cyclic dependencies', () => {
    const first = node('linearGradient', {id: 'first', href: '#second'});
    const second = node('linearGradient', {id: 'second', href: '#first'});
    const svg = node('svg', {}, [node('path', {fill: 'url(#first)', stroke: 'url(#masked)'})]);
    const definitions = indexBrowserSvgDefinitions(node('document', {}, [
        node('div', {id: 'masked'}), node('linearGradient', {id: 'masked'}), first, second, svg,
    ]), tagName);
    assert.deepEqual(browserSvgDefinitionDependencies(svg, definitions), [first, second]);
});

test('reads shared gradient definitions even when static SVG art has become an image', () => {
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

test('copies referenced filter regions and ordered primitive inputs from the settled snapshot', () => {
    const strings = ['svg', 'filter', 'feGaussianBlur', 'feMerge', 'feMergeNode',
        'id', 'lift', 'x', '-20%', 'stdDeviation', '2.2', 'in', 'SourceAlpha',
        'result', 'shadow', 'SourceGraphic'];
    const snapshot = { strings, documents: [{ nodes: {
        nodeName: [0, 1, 2, 3, 4, 4],
        parentIndex: [-1, 0, 1, 1, 3, 3],
        attributes: [[], [5, 6, 7, 8], [9, 10, 11, 12, 13, 14], [], [11, 14], [11, 15]],
    } }] };
    const svg = node('svg', {}, [node('rect', {filter: 'url(#lift)'})]);
    const serialized = serializeBrowserSvg(svg, indexSnapshotSvgDefinitions(snapshot), tagName);
    assert.equal(serialized, '<svg><defs><filter id="lift" x="-20%">' +
        '<feGaussianBlur stdDeviation="2.2" in="SourceAlpha" result="shadow"></feGaussianBlur>' +
        '<feMerge><feMergeNode in="shadow"></feMergeNode><feMergeNode in="SourceGraphic">' +
        '</feMergeNode></feMerge></filter></defs><rect filter="url(#lift)"></rect></svg>');
});
