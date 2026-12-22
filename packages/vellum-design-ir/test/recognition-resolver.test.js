import assert from 'node:assert/strict';
import test from 'node:test';

import { decodeFigmaPluginExport, normalizeImport } from '../src/index.js';
import { resolveRecognitionCandidates } from '../src/recognition-resolver.js';

function design(...instances) {
    const input = {
        $schema: 'https://pulp.dev/schemas/figma-plugin-export-v1.json',
        format_version: '2026.05-figma-plugin-v1',
        parser_version: '0.1.0',
        compat_schema_version: '0.3',
        provenance: {
            adapter: 'figma-plugin',
            version: '0.2.0',
            source_uri: 'figma://abc123/1:2',
        },
        root: {
            type: 'frame',
            name: 'Panel',
            figma_node_id: '1:2',
            children: instances.map((fields, index) => ({
                type: 'frame',
                name: 'Control',
                figma_node_id: `2:${index + 1}`,
                ...fields,
            })),
        },
    };
    return normalizeImport(decodeFigmaPluginExport(input, {
        sourceKey: 'panel',
        sourceHash: `sha256:${'a'.repeat(64)}`,
    })).root;
}

function source(name, widgets) {
    return { name, manifest: { widgets } };
}

test('a designer key resolves before a higher precedence prefix', () => {
    const root = design({
        figma: { component_key: 'abc123designerkey', main_component_name: 'InkSignal / NumberBox' },
    });
    const sources = [
        source('designer', { knob: { component_set_key: 'abc123designerkey' } }),
        source('override', { meter: { name_prefix: 'InkSignal' } }),
    ];
    const before = structuredClone(root);
    const result = resolveRecognitionCandidates(root, sources);
    assert.deepEqual(result, {
        matches: [{
            nodeId: root.children[0].id,
            kind: 'knob',
            factoryId: null,
            sourceName: 'designer',
            via: 'key',
        }],
        unmatched: [],
    });
    assert.deepEqual(root, before);
});

test('later sources win key and prefix collisions, with first entry winning within a source', () => {
    const key = 'f74264ffa9108521fb0d3398dc8f5ea88e23a84e';
    const root = design(
        { figma: { component_key: key, main_component_name: 'Pulp / Knob' } },
        { figma: { component_key: 'instance-key', main_component_name: 'STUDIO / BigFader Large' } },
    );
    const result = resolveRecognitionCandidates(root, [
        source('library', {
            knob: { component_set_key: key },
            meter: { name_prefix: 'Studio' },
        }),
        source('user', {
            studio_fader: { kind: 'slider', component_set_key: key, name_prefix: 'Studio / BigFader' },
            alternate: { kind: 'knob', component_set_key: key },
        }),
    ]);
    assert.deepEqual(result, {
        matches: root.children.map(({ id }, index) => ({
            nodeId: id,
            kind: 'fader',
            factoryId: null,
            sourceName: 'user',
            via: index === 0 ? 'key' : 'name_prefix',
        })),
        unmatched: [],
    });
});

test('an unmatched component appears once in tree order and a recognized node is preserved', () => {
    const root = design(
        { figma: { component_key: 'unknown', main_component_name: 'InkSignal / NumberBox' } },
        { figma: { component_key: 'unknown', main_component_name: 'Duplicate' } },
        { figma: { main_component_name: 'Detached' } },
        { figma: { main_component_name: 'Detached' } },
        { figma: { component_key: 'already-recognized' } },
        { name: 'Plain layer' },
    );
    root.children[4].extensions['dev.vellum.figma-plugin.v1'].audioWidgetSentinel = 'meter';
    assert.deepEqual(resolveRecognitionCandidates(root, [
        source('user', { fader: { component_set_key: 'already-recognized' } }),
    ]), {
        matches: [],
        unmatched: [
            { componentKey: 'unknown', name: 'InkSignal / NumberBox' },
            { componentKey: '', name: 'Detached' },
        ],
    });
});

test('factory matches preserve source identity and placeholder keys cannot match', () => {
    const root = design(
        { figma: { component_key: 'pkg_control_key' } },
        { figma: { component_key: 'TBD-fader' } },
        { name: 'Studio / BigFader', figma: { component_key: 'other' } },
    );
    const result = resolveRecognitionCandidates(root, [
        source('acme-pkg', {
            fancy: { component_set_key: 'pkg_control_key', factory_id: 'acme.spinner' },
            fader: { component_set_key: 'TBD-fader', name_prefix: 'studio' },
        }),
    ]);
    assert.deepEqual(result, {
        matches: [{
            nodeId: root.children[0].id,
            kind: null,
            factoryId: 'acme.spinner',
            sourceName: 'acme-pkg',
            via: 'key',
        }, {
            nodeId: root.children[2].id,
            kind: 'fader',
            factoryId: null,
            sourceName: 'acme-pkg',
            via: 'name_prefix',
        }],
        unmatched: [{ componentKey: 'TBD-fader', name: 'Control' }],
    });
});

test('invalid manifests and unusable entries fail closed', () => {
    const root = design({ figma: { component_key: 'unknown' } });
    assert.throws(() => resolveRecognitionCandidates(root, undefined), /sources must be an array/);
    assert.throws(() => resolveRecognitionCandidates(root, [
        { name: 'user', manifest: {} },
    ]), /widgets must be an object/);
    assert.throws(() => resolveRecognitionCandidates(root, [
        source('user', { knob: {} }),
    ]), /no usable widget entries/);
    assert.throws(() => resolveRecognitionCandidates(root, [
        source('user', { knob: { kind: 'bogus', component_set_key: 'unknown' } }),
    ]), /kind is unsupported/);
    assert.deepEqual(resolveRecognitionCandidates(root, []), {
        matches: [],
        unmatched: [{ componentKey: 'unknown', name: 'Control' }],
    });
});
