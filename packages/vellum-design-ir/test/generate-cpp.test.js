import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import test from 'node:test';

import { generateBakedCpp } from '../src/generate-cpp.js';

const native = { skip: !process.env.VELLUM_DESIGN_EMIT && 'requires the built vellum-design-emit' };

function design() {
    return {
        source: { key: 'checkpoint', adapter: 'jsx' },
        tokens: {
            'Panel Background': { $type: 'color', $value: '#102030' },
            'Control Gap': { $type: 'dimension', $value: 12 },
        },
        assets: [{ id: 'brand-mark', uri: 'resource://brand-mark.svg', mimeType: 'image/svg+xml' }],
        root: {
            id: 'root', kind: 'frame', name: 'Checkpoint Panel',
            properties: {
                layout: { direction: 'row', gap: 12, width: 240, height: 96 },
                paint: { backgroundColor: '#102030', borderRadius: 8 },
            },
            children: [
                {
                    id: 'brand', kind: 'image', name: 'Brand Mark',
                    properties: { image: { source: 'brand-mark', fit: 'contain' }, layout: { width: 32, height: 32 } },
                },
                {
                    id: 'drive', kind: 'frame', name: 'Drive',
                    properties: { audioWidget: 'knob', pulpRouteId: 'checkpoint.drive', audioDefault: 0.625 },
                    attributes: { pulpParamKey: 'drive', pulpBindingModule: 'main', pulpBindingParam: 'drive' },
                },
                {
                    id: 'title', kind: 'text', name: 'Title', text: 'Checkpoint',
                    properties: { text: { fontSize: 14, color: '#fff' } },
                },
            ],
        },
    };
}

test('bakes the checkpoint layout, assets, tokens and native bindings', native, () => {
    const options = {
        namespaceName: 'checkpoint::generated',
        functionName: 'build_checkpoint_panel',
        headerFilename: 'checkpoint_panel.hpp',
        includeComments: false,
    };
    const result = generateBakedCpp(design(), options);
    assert.match(result.header, /namespace checkpoint::generated/);
    assert.match(result.header, /build_checkpoint_panel\(\);/);
    assert.match(result.source, /#include "checkpoint_panel\.hpp"/);
    assert.match(result.source, /set_captured_frame_root\(true\)/);
    assert.match(result.source, /::ImageView>\(\)/);
    assert.match(result.source, /brand-mark\.svg/);
    assert.match(result.source, /set_background_color\(/);
    assert.match(result.source, /::Knob>\(\)/);
    assert.match(result.source, /set_default_value\(0\.625f\)/);
    assert.match(result.source, /::Label>\("Checkpoint"\)/);
    assert.match(result.source, /namespace tokens/);
    assert.match(result.source, /ControlGap/);
    assert.deepEqual(JSON.parse(result.bindingManifest).entries.map(({ id, native_primitive }) =>
        [id, native_primitive]), [['checkpoint.drive', 'knob']]);
    assert.deepEqual(generateBakedCpp(design(), options), result);
});

test('bakes discrete native widgets, defaults and binding helpers', native, () => {
    const result = generateBakedCpp({
        version: 1,
        source: 'html',
        root: {
            type: 'frame',
            name: 'Discrete controls',
            children: [
                {
                    type: 'frame', name: 'Wave shape', stable_anchor_id: 'capture:shape:0', audio_widget: 'selector', default: 0.5,
                    attributes: {
                        pulpRouteId: 'capture:shape:0', pulpParamKey: 'shape', pulpBindingModule: 'OSC',
                        pulpBindingParam: 'wave_shape', pulpChoices: 'Pulse|Saw|Noise', designed_body: 'underlay',
                    },
                },
                {
                    type: 'frame', name: 'Octave', stable_anchor_id: 'capture:octave:1', audio_widget: 'stepper', min: -2, max: 2, default: 0,
                    attributes: {
                        pulpRouteId: 'capture:octave:1', pulpParamKey: 'octave', pulpBindingModule: 'OSC',
                        pulpBindingParam: 'octave', pulpStep: '1', designed_body: 'capture',
                    },
                },
            ],
        },
    });
    assert.match(result.source, /set_segments\(\{"Pulse", "Saw", "Noise"\}\)/);
    assert.match(result.source, /set_selected_silent\(1\)/);
    assert.match(result.source, /set_range\(-2\.0f, 2\.0f\)/);
    assert.match(result.source, /set_step\(1\.0f\)/);
    assert.match(result.source, /set_value\(0\.0f\)/);
    assert.equal([...result.source.matchAll(/set_designed_overlay\(true\)/g)].length, 2);
    assert.match(result.source, /ctx\.bind_segmented\(/);
    assert.match(result.source, /ctx\.bind_stepper\(/);
    assert.deepEqual(JSON.parse(result.bindingManifest).entries.map(({ native_primitive }) =>
        native_primitive), ['segmented', 'stepper']);
});

test('bakes the resolved clip rectangle without clipping overflow', native, () => {
    const result = generateBakedCpp({
        version: 1,
        source: 'html',
        root: {
            type: 'frame', name: 'Panel',
            style: { width: 400, height: 400, clipRect: { x: 60, y: -20, width: 100, height: 100 } },
        },
    });
    assert.match(result.source, /set_ancestor_clip_rect\(\{60/);
    assert.match(result.source, /, 100/);
    assert.doesNotMatch(result.source, /set_overflow/);
});

test('rejects invalid input before invoking the emitter', () => {
    assert.throws(() => generateBakedCpp({}), /DesignIR document with root is required/);
    assert.throws(() => generateBakedCpp(design(), { headerFilename: '../output.hpp' }), /header basename/);
});

test('reports a missing emitter without manufacturing output', (t) => {
    const previous = process.env.VELLUM_DESIGN_EMIT;
    t.after(() => {
        if (previous === undefined) delete process.env.VELLUM_DESIGN_EMIT;
        else process.env.VELLUM_DESIGN_EMIT = previous;
    });
    process.env.VELLUM_DESIGN_EMIT = resolve('generate-cpp-test-does-not-exist');
    assert.throws(() => generateBakedCpp(design()), { code: 'ENOENT' });
});

test('rejects invalid native C++ symbol names', native, () => {
    assert.throws(() => generateBakedCpp(design(), { namespaceName: 'foo::' }), /C\+\+ identifiers/);
    assert.throws(() => generateBakedCpp(design(), { functionName: 'void()' }), /C\+\+ identifiers/);
});
