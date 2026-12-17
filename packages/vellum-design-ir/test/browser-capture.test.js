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

test('browser DesignIR lowers shared SVG paint and reports unsupported SVGs', () => {
    const node = (domNodeIndex, name, attributes, children = []) => ({
        kind: 'view', name, sourceId: `dom-${domNodeIndex}`,
        properties: {domNodeIndex, attributes}, children,
    });
    const gradient = node(2, 'lineargradient', {id: 'shared'}, [
        node(3, 'stop', {offset: '0', 'stop-color': '#ff0000'}),
        node(4, 'stop', {offset: '1', 'stop-color': '#0000ff'}),
    ]);
    const size = {width: '40', height: '20', viewBox: '0 0 40 20'};
    const root = node(0, 'document', {}, [
        node(1, 'svg', size, [gradient]),
        node(5, 'svg', {...size, style: 'touch-action: none'}, [node(6, 'rect',
            {width: '40', height: '20', fill: 'url(#shared)'})]),
        node(7, 'svg', size, [node(8, 'rect',
            {width: '40', height: '20', fill: 'url(#missing)'})]),
        node(9, 'svg', size, [node(10, 'rect',
            {width: '40', height: '20', fill: 'red', style: 'filter: drop-shadow(0 0 4px red)'})]),
        node(11, 'svg', size, [node(12, 'rect',
            {width: '40', height: '20', fill: 'red', style: 'filter: brightness(0.5)'})]),
    ]);
    root.properties.captureEvidence = {settledSnapshot: {
        strings: ['#document', 'svg', 'linearGradient', 'stop', 'rect'],
        documents: [{nodes: {nodeName: [0, 1, 2, 3, 3, 1, 4, 1, 4, 1, 4, 1, 4]}}],
    }};
    const document = lowerBrowserCaptureToDesignIR(envelope({root, diagnostics: [{
        code: 'browser-svg-paint-unmaterialized', disposition: 'unsupported',
        severity: 'warning', message: 'SVG paint is missing.',
    }]}));
    const lowered = document.root.children[1];
    assert.match(JSON.stringify(lowered.children), /"kind":"path"/);
    assert.match(JSON.stringify(lowered.children), /#ff0000/i);
    assert.equal(document.root.children[2].children[0].kind, 'view');
    assert.match(JSON.stringify(document.root.children[3].children), /"kind":"path"/);
    assert.doesNotMatch(JSON.stringify(document.root.children[3].children), /"dropShadow"/);
    assert.equal(document.lossReport.lossCount, 2);
    const partial = document.diagnostics.find(({ code }) => code === 'browser-svg-filter-unmaterialized');
    assert.deepEqual(partial.detail.map(({ domNodeIndex }) => domNodeIndex), [9, 11]);
    const unresolved = document.diagnostics.find(({ code }) => code === 'browser-svg-paint-unmaterialized');
    assert.match(unresolved.message, /inline SVG roots could not be lowered/);
    const failure = unresolved.detail.find(({domNodeIndex}) => domNodeIndex === 7);
    assert.match(failure.reasons.join(' '), /missing/);
});

test('browser SVG lowering retains authored gesture owners without copying handler code', () => {
    const pad = {
        kind: 'view', name: 'rect', sourceId: 'dom-2', children: [],
        properties: {domNodeIndex: 2, authoredEvents: ['pointerdown', 'pointerup'],
            attributes: {width: '40', height: '20', onpointerdown: 'clickHandler()'}},
    };
    const svg = {
        kind: 'view', name: 'svg', semanticId: 'board',
        properties: {domNodeIndex: 1, attributes: {width: '40', height: '20'}},
        children: [pad],
    };
    const root = {
        kind: 'view', name: 'document', sourceId: 'dom-0', children: [svg],
        properties: {captureEvidence: {settledSnapshot: {
            strings: ['#document', 'svg', 'rect'],
            documents: [{nodes: {nodeName: [0, 1, 2]}}],
        }}},
    };
    const document = lowerBrowserCaptureToDesignIR(envelope({root}));
    const viewport = document.root.children[0].children[0];
    const target = viewport.children[0];
    assert.equal(target.kind, 'path');
    assert.equal(target.properties.domNodeIndex, 2);
    assert.deepEqual(target.properties.authoredEvents, ['pointerdown', 'pointerup']);
    assert.doesNotMatch(JSON.stringify(target), /clickHandler/);

});

test('a topmost transparent SVG pointer rectangle retains its captured hit box', () => {
    const hit = {kind: 'view', name: 'rect', sourceId: 'dom-3', children: [], properties: {
        domNodeIndex: 3, authoredEvents: ['pointerdown', 'pointerup'],
        attributes: {width: '40', height: '20', fill: 'transparent', style: 'cursor: pointer'},
        layout: {x: 0, y: 0, width: 80, height: 40},
    }};
    const ink = {kind: 'view', name: 'rect', sourceId: 'dom-2', children: [], properties: {
        domNodeIndex: 2, attributes: {width: '30', height: '10', fill: '#ff0000'},
    }};
    const svg = {kind: 'view', name: 'svg', semanticId: 'stage', properties: {
        domNodeIndex: 1, attributes: {width: '40', height: '20'},
    }, children: [ink, hit, {kind: 'text', text: '\n  ', sourceId: 'dom-4', children: []}]};
    const root = {kind: 'view', name: 'document', sourceId: 'dom-0', children: [svg],
        properties: {captureEvidence: {settledSnapshot: {
            strings: ['#document', 'svg', 'rect', '#text'],
            documents: [{nodes: {nodeName: [0, 1, 2, 2, 3]}}],
        }}}};
    const doc = lowerBrowserCaptureToDesignIR(envelope({root}));
    const target = doc.root.children[0].children.at(-1);
    assert.equal(target.properties.browserHitRegion, true);
    assert.equal(target.properties.domNodeIndex, 3);
    assert.deepEqual(target.properties.layout, hit.properties.layout);
    assert.deepEqual(target.properties.authoredEvents, hit.properties.authoredEvents);
});

test('browser SVG fits the CSS viewport and retains simple labels as native text', () => {
    const node = (index, name, attributes, layout, children = []) => ({
        kind: 'view', name, sourceId: `dom-${index}`,
        properties: { domNodeIndex: index, attributes, layout }, children,
    });
    const label = node(3, 'text', { fill: '#8e8e93', style: 'pointer-events:none' },
        { x: 5, y: 40, width: 16, height: 10 }, [
            node(4, 'tspan', { class: 'sc-interp' }, {}, [{
                kind: 'text', name: '#text', text: 'C2', sourceId: 'dom-5',
                properties: { domNodeIndex: 5, text: { fontSize: 10 } },
            }]),
        ]);
    const root = node(0, 'document', {}, {}, [
        node(1, 'svg', { width: '200', height: '100', viewBox: '0 0 200 100' },
            { width: 100, height: 100 }, [
                node(2, 'rect', { width: '200', height: '100', fill: '#eeeeee' }, {}),
                label,
            ]),
    ]);
    root.properties.captureEvidence = { settledSnapshot: {
        strings: ['#document', 'svg', 'rect', 'text', 'tspan', '#text'],
        documents: [{ nodes: { nodeName: [0, 1, 2, 3, 4, 5] } }],
    } };
    const document = lowerBrowserCaptureToDesignIR(envelope({ root }));
    const [geometry, text] = document.root.children[0].children;
    assert.equal(geometry.properties.paint.transform, 'matrix(0.5, 0, 0, 0.5, 0, 25)');
    assert.equal(text.text, 'C2');
    assert.deepEqual(text.properties.layout, { x: 5, y: 40, width: 16, height: 10 });
    assert.equal(text.properties.text.color, '#8e8e93');
    assert.ok(document.diagnostics.some(diagnostic =>
        diagnostic.code === 'browser-svg-label-paint-order-approximated'));

    label.properties.attributes.fill = 'url(#pattern)';
    const unsupported = lowerBrowserCaptureToDesignIR(envelope({ root }));
    assert.ok(unsupported.diagnostics.some(diagnostic =>
        diagnostic.code === 'browser-svg-paint-unmaterialized'));
});

test('a named SVG path under an annotated root keeps its identity after DOM insertion', () => {
    function captured(index) {
        const nodeNames = Array(index + 2).fill(0);
        nodeNames[index] = 1;
        nodeNames[index + 1] = 2;
        const root = {
            kind: 'view', name: 'document',
            properties: { captureEvidence: { settledSnapshot: {
                strings: ['#document', 'svg', 'rect'],
                documents: [{ nodes: { nodeName: nodeNames } }],
            } } },
            children: [{
                kind: 'view', name: 'svg', semanticId: 'keyboard',
                properties: { domNodeIndex: index, attributes: { width: '80', height: '30' } },
                children: [{
                    kind: 'view', name: 'rect',
                    properties: {
                        domNodeIndex: index + 1,
                        attributes: { id: 'note-48', width: '10', height: '30', fill: '#ffffff' },
                    },
                    children: [],
                }],
            }],
        };
        const keyboard = lowerBrowserCaptureToDesignIR(envelope({ root })).root.children[0];
        return keyboard.children[0].children[0];
    }
    const key = captured(1);
    assert.equal(key.kind, 'path');
    assert.match(key.id, /keyboard.*note-48/);
    assert.equal(captured(19).id, key.id);
});
