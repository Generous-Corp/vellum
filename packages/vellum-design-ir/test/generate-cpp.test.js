import assert from 'node:assert/strict';
import test from 'node:test';

import { generateBakedCpp } from '../src/generate-cpp.js';

function design() {
    return {
        source: { key: 'checkpoint', adapter: 'figma-plugin' },
        tokens: { 'Panel Background': { $type: 'color', $value: '#102030' }, 'Control Gap': { $type: 'dimension', $value: 12 } },
        assets: [{ id: 'brand-mark', uri: 'assets/brand-mark.svg' }],
        root: {
            id: 'root', kind: 'frame', name: 'Checkpoint Panel',
            properties: { layout: { direction: 'row', gap: 12 }, style: { width: 240, height: 96, backgroundColor: '#102030', borderRadius: 8 } },
            children: [
                { id: 'brand', kind: 'image', name: 'Brand Mark', properties: { image: { assetId: 'brand-mark', uri: 'assets/brand-mark.svg', objectFit: 'contain' }, style: { width: 32, height: 32 } }, children: [] },
                { id: 'drive', kind: 'frame', name: 'Drive', properties: { audioWidget: 'knob', pulpRouteId: 'checkpoint.drive', audioDefault: 0.625, style: { width: 48, height: 48 } }, children: [] },
                { id: 'title', kind: 'text', name: 'Title', text: 'Checkpoint', properties: { style: { fontSize: 14, color: '#fff' } }, children: [] },
            ],
        },
    };
}

test('emits a deterministic baked C++ tree, styles, assets, and bindings', () => {
    const result = generateBakedCpp(design(), {
        namespaceName: 'vellum::checkpoint',
        functionName: 'build_checkpoint_panel',
        headerFilename: 'checkpoint_panel.hpp',
        includeComments: false,
    });
    assert.match(result.header, /std::unique_ptr<pulp::view::View> build_checkpoint_panel\(\)/);
    assert.match(result.source, /make_unique<pulp::view::View>/);
    assert.match(result.source, /make_unique<pulp::view::ImageView>/);
    assert.match(result.source, /set_image_source\("assets\/brand-mark\.svg"\)/);
    assert.match(result.source, /set_layout_direction\(pulp::view::LayoutDirection::row\)/);
    assert.match(result.source, /set_background_color\("#102030"\)/);
    assert.match(result.source, /make_unique<pulp::view::Knob>/);
    assert.match(result.source, /set_audio_route\("checkpoint\.drive"\)/);
    assert.match(result.source, /set_text\("Checkpoint"\)/);
    assert.deepEqual(JSON.parse(result.bindingManifest).entries, [{
        id: 'drive', route: 'checkpoint.drive', widget: 'knob', native_primitive: 'knob',
    }]);
});

test('rejects a missing DesignIR root and keeps output stable', () => {
    assert.throws(() => generateBakedCpp({}), /DesignIR document with root is required/);
    const first = generateBakedCpp(design(), { includeComments: false });
    const second = generateBakedCpp(design(), { includeComments: false });
    assert.deepEqual(first, second);
});
