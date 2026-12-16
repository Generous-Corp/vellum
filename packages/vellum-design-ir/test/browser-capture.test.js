import assert from 'node:assert/strict';
import test from 'node:test';
import {
    BROWSER_CAPTURE_ENVELOPE_SCHEMA,
    collectBrowserInteractionCoverage,
    lowerBrowserCaptureToDesignIR,
    validateBrowserCaptureEnvelope,
} from '../src/index.js';

function envelope(overrides = {}) {
    return {
        schema: BROWSER_CAPTURE_ENVELOPE_SCHEMA,
        captureId: 'capture-001',
        source: {
            url: 'http://127.0.0.1:8000/',
            browser: 'Chrome',
            browserVersion: '151.0.7922.47',
            plan: 'smoke',
        },
        viewport: { width: 640, height: 400 },
        root: { kind: 'view', semanticId: 'root', name: 'Root', children: [
            { kind: 'text', semanticId: 'title', role: 'heading', text: 'Roadmap', properties: {} },
        ] },
        assets: [],
        diagnostics: [],
        ...overrides,
    };
}

test('browser capture envelope lowers deterministically to canonical DesignIR', () => {
    const first = lowerBrowserCaptureToDesignIR(envelope());
    const second = lowerBrowserCaptureToDesignIR(envelope());
    assert.deepEqual(first, second);
    assert.equal(first.source.adapter, 'vellum-browser-capture');
    assert.equal(first.source.sourceUri, 'http://127.0.0.1:8000/');
    assert.equal(first.root.children[0].text, 'Roadmap');
});

test('HTML capture lowering can retain the public source key and adapter', () => {
    const document = lowerBrowserCaptureToDesignIR(envelope(), {
        sourceKey: 'landing-page',
        sourceType: 'html',
        snapshotHash: `sha256:${'c'.repeat(64)}`,
        sourceUri: 'file:index.html',
    });
    assert.equal(document.source.key, 'landing-page');
    assert.equal(document.source.namespace, 'landing-page');
    assert.equal(document.source.adapter, 'html');
    assert.equal(document.source.snapshotHash, `sha256:${'c'.repeat(64)}`);
    assert.equal(document.source.sourceUri, 'file:index.html');
});

test('browser capture envelope rejects unknown fields and unbounded metadata', () => {
    assert.throws(() => validateBrowserCaptureEnvelope({ ...envelope(), extra: true }), /unknown fields/);
    assert.throws(() => validateBrowserCaptureEnvelope({
        ...envelope(), viewport: { width: 0, height: 400 },
    }), /viewport/);
    assert.throws(() => validateBrowserCaptureEnvelope({
        ...envelope(), diagnostics: Array.from({ length: 257 }, () => ({})),
    }), /bounded arrays/);
});

test('browser capture envelope retains bounded HTML producer provenance', () => {
    const base = envelope();
    const document = lowerBrowserCaptureToDesignIR({
        ...base,
        source: {
            ...base.source,
            producer: 'claude-design',
            fingerprint: 'claude-design-v1',
            preflightSchema: 'vellum.html-source-preflight.v1',
            dependencies: [{
                path: 'app.js', kind: 'script', bytes: 12,
                sha256: `sha256:${'b'.repeat(64)}`,
            }],
        },
    });
    assert.equal(document.source.provenance.producer, 'claude-design');
    assert.equal(document.source.provenance.dependencies[0].path, 'app.js');
});

test('browser capture lowering retains localized asset metadata and evidence', () => {
    const document = lowerBrowserCaptureToDesignIR(envelope({
        assets: [{
            id: 'data-0123456789ab',
            contentHash: `sha256:${'a'.repeat(64)}`,
            uri: `assets/${'a'.repeat(64)}.png`,
            mimeType: 'image/png',
        }],
        root: {
            kind: 'view',
            semanticId: 'root',
            properties: {
                captureEvidence: {
                    schema: 'vellum.browser-capture-evidence.v1',
                    localizedAssets: [{
                        uri: `assets/${'a'.repeat(64)}.png`,
                        data: 'iVBORw0KGgo=',
                    }],
                },
            },
            children: [],
        },
    }));
    assert.equal(document.assets.length, 1);
    assert.equal(document.assets[0].mimeType, 'image/png');
    assert.equal(
        document.root.properties.captureEvidence.localizedAssets[0].data,
        'iVBORw0KGgo=',
    );
});

test('strict browser coverage requires one resolved native owner per authored gesture', () => {
    const owner = { id: 'main/control', properties: { domNodeIndex: 1, authoredEvents: ['click', 'pointerdown', 'pointermove'] } };
    const evidence = {
        authoredEventStatus: 'captured',
        authoredEventCandidates: [{ domNodeIndex: 1, events: owner.properties.authoredEvents }],
    };
    const document = { root: { children: [owner], properties: { captureEvidence: evidence } } };
    const press = { resolvedNodeId: owner.id, event: 'press' };
    const drag = { resolvedNodeId: owner.id, event: 'drag' };
    assert.deepEqual(collectBrowserInteractionCoverage(document, [press]), {
        status: 'unbound', required: 2, missing: [{ domNodeIndex: 1, type: 'drag', owners: [owner.id] }],
    });
    assert.deepEqual(collectBrowserInteractionCoverage(document, [press, drag]), {
        status: 'bound', required: 2, missing: [],
    });
    document.root.children.push({ ...owner, id: 'main/duplicate' });
    assert.equal(collectBrowserInteractionCoverage(document, [press, drag]).missing.length, 2);
    evidence.authoredEventStatus = 'unmatched-dom';
    assert.equal(collectBrowserInteractionCoverage(document, []).status, 'missing-evidence');
});
