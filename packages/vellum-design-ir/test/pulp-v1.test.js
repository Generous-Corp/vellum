import assert from 'node:assert/strict';
import test from 'node:test';

import { pulpV1ToDesignIR } from '../src/pulp-v1.js';
import { adaptPulpV1, pulpV1ToDesignIR as publicPulpV1ToDesignIR } from '../src/index.js';

const input = {
    version: 1,
    source: 'figma',
    sourceAdapter: 'figma-plugin',
    sourceVersion: '0.2.0',
    revision: 'file-42',
    root: {
        type: 'frame', name: 'Panel', stable_anchor_id: 'panel',
        style: { background_color: '#101010' },
        layout: { display: 'flex', direction: 'column' },
        children: [{
            type: 'slider', name: 'Gain', source_node_id: 'node-1',
            text_content: 'Gain', audio_widget: 'fader', audio_label: 'Gain',
            audio_min: -1, audio_max: 1, audio_default: 0, has_audio_range: true,
        }],
    },
    tokens: { colors: { accent: '#ff6600' }, spacing: { md: '24px' } },
    asset_manifest: { assets: [{ asset_id: 'logo', original_uri: 'logo.svg', mime: 'image/svg+xml', content_hash: 'a'.repeat(64), width: 20, height: 10 }] },
    diagnostics: [{ code: 'unsupported-fill', path: '$.root', message: 'fill was rasterized', kind: 'unsupported_property' }],
};

test('maps Pulp v1 nodes, assets, tokens, and diagnostics to canonical DesignIR', () => {
    const document = pulpV1ToDesignIR(input);
    assert.equal(document.source.key, 'pulp');
    assert.equal(document.source.adapter, 'figma-plugin');
    assert.equal(document.source.revision, 'file-42');
    assert.equal(document.root.kind, 'view');
    assert.equal(document.root.identity.strategy, 'semantic');
    assert.equal(document.root.properties.paint.background_color, '#101010');
    assert.equal(document.root.children[0].kind, 'slider');
    assert.equal(document.root.children[0].properties.audioWidget.max, 1);
    assert.equal(document.assets[0].contentHash, `sha256:${'a'.repeat(64)}`);
    assert.equal(document.tokens['pulp.colors.accent'].$value, '#ff6600');
    assert.equal(document.diagnostics[0].code, 'unsupported-fill');
    assert.equal(document.lossReport.lossCount, 1);
});

test('exports Pulp v1 adapters from the package entry point', () => {
    assert.equal(publicPulpV1ToDesignIR, pulpV1ToDesignIR);
    assert.equal(adaptPulpV1, pulpV1ToDesignIR);
});

test('rejects a Pulp document with a version other than one', () => {
    assert.throws(() => pulpV1ToDesignIR({ ...input, version: 2 }), /version must be 1/);
});

test('rejects malformed node children instead of dropping them', () => {
    assert.throws(() => pulpV1ToDesignIR({ ...input, root: { type: 'frame', children: [null] } }), /must be an object/);
    assert.throws(() => pulpV1ToDesignIR({ ...input, root: { type: 'frame', children: { child: {} } } }), /children must be an array/);
});

test('keeps Pulp source metadata in a deterministic source provenance record', () => {
    const document = pulpV1ToDesignIR({ ...input, source: 'new-source', imported_at: '2026-12-22T00:00:00Z' });
    assert.deepEqual(document.source.provenance, { source: 'unknown', importedAt: '2026-12-22T00:00:00Z' });
});

test('validates source timestamps and preserves their original spelling', () => {
    const importedAt = '2024-02-29T01:02:03.250+01:00';
    assert.equal(pulpV1ToDesignIR({ ...input, importedAt }).source.provenance.importedAt, importedAt);
    for (const value of ['2026-02-29T01:02:03Z', '2026-12-22T01:02:03', '2026-12-22', 42]) {
        assert.throws(() => pulpV1ToDesignIR({ ...input, imported_at: value }), /imported_at must be an ISO timestamp/);
    }
});

test('does not treat unrelated top-level objects as tokens when tokens are absent', () => {
    const document = pulpV1ToDesignIR({ ...input, tokens: undefined, asset_manifest: undefined });
    assert.deepEqual(document.tokens, {});
});

test('preserves metadata on structured Pulp tokens', () => {
    const document = pulpV1ToDesignIR({
        ...input,
        tokens: { colors: { accent: { $value: '#ff6600', $type: 'color', $description: 'Brand accent' } } },
    });
    assert.equal(document.tokens['pulp.colors.accent'].$type, 'color');
    assert.equal(document.tokens['pulp.colors.accent'].$description, 'Brand accent');
});
