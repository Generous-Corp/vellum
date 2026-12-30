import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

import {
    createApp, Design, jsx, materializeDesign, mount, Path, Text, TextRun, useState, View,
} from '../src/index.js';
import {
    BLEND_MODES,
    decodeFigmaPluginExport,
    normalizeImport,
    resolveTokenLayers,
    svgAssetToDesignIR,
} from '../../vellum-design-ir/src/index.js';

const protocol = 'vellum.authoring-host.v1';
const fixtures = join(
    dirname(fileURLToPath(import.meta.url)),
    '..', '..', '..', 'fixtures', 'design-ir',
);

function fixture() {
    return {
        tokens: {
            'main.color.canvas': { $type: 'color', $value: '#0f172a' },
            'main.color.accent': { $type: 'color', $value: '#14b8a6' },
        },
        root: {
            id: 'main/root',
            kind: 'view',
            name: 'Imported screen',
            properties: {
                layout: { display: 'flex', direction: 'column', gap: 12 },
                paint: { backgroundColor: '{main.color.canvas}' },
            },
            children: [{
                id: 'main/create',
                kind: 'button',
                name: 'Create',
                text: 'Create board',
                properties: { paint: { backgroundColor: '{main.color.accent}' } },
                children: [],
            }],
        },
    };
}

test('materializes imported design with stable ids, tokens, viewport, and behavior', () => {
    const app = createApp({
        id: 'design-app',
        stateVersion: '1',
        initialState: { presses: 0 },
        actions: {
            create: (model) => ({ presses: model.presses + 1 }),
        },
        render: () => materializeDesign(fixture(), {
            viewport: { width: 640, height: 400, padding: 20 },
            actions: { 'main/create': { press: 'create' } },
        }),
    });
    const bridge = mount(app);
    let tree = JSON.parse(bridge.renderJSON()).tree;
    assert.equal(tree.id, 'main/root');
    assert.deepEqual(tree.style, {
        backgroundColor: '#0f172a', direction: 'vertical', gap: 12,
        height: 400, padding: 20, width: 640,
    });
    assert.equal(tree.children[0].id, 'main/create');
    assert.equal(tree.children[0].style.backgroundColor, '#14b8a6');
    assert.equal(tree.children[0].style.width, undefined);
    assert.equal(tree.children[0].style.height, undefined);
    tree = JSON.parse(bridge.dispatchJSON(JSON.stringify({
        protocol, action: tree.children[0].events.press,
    }))).tree;
    assert.equal(tree.children[0].id, 'main/create');
    assert.equal(JSON.parse(bridge.snapshotStateJSON()).state.model.presses, 1);
});

test('imported SVG labels keep their paint and pointer policy', () => {
    const document = fixture();
    const label = {
        id: 'main/label', kind: 'text', text: 'One',
        properties: { computedStyles: { 'pointer-events': 'none' }, text: { color: '#112233' } },
        children: [],
    };
    document.root.children.push(label, { ...label, id: 'main/ordinary', properties: {} });
    const bridge = mount(createApp({ render: () => materializeDesign(document) }));
    const [, overlay, ordinary] = JSON.parse(bridge.renderJSON()).tree.children;
    assert.equal(overlay.style.pointerEvents, 'none');
    assert.equal(overlay.style.color, '#112233');
    assert.equal(overlay.text, 'One');
    assert.equal(ordinary.style.pointerEvents, undefined);
});

test('the rendered tree carries settled form state with the control identity', () => {
    const document = fixture();
    document.root.children.push({
        id: 'main/bow-pressure',
        kind: 'view',
        properties: { attributes: {
            type: 'range', value: '15', native_theme: 'native', ua_control: 'range',
            ua_min: '0', ua_max: '100', ua_value: '65',
        } },
        children: [],
    });
    const bridge = mount(createApp({ render: () => materializeDesign(document) }));
    const slider = JSON.parse(bridge.renderJSON()).tree.children[1];
    assert.equal(slider.id, 'main/bow-pressure');
    assert.deepEqual(slider.importedFormState, {
        native_theme: 'native', ua_control: 'range', ua_min: '0', ua_max: '100', ua_value: '65',
    });
});

test('Design passes its explicit viewport to the materialized root', () => {
    const document = fixture();
    const viewport = { width: 1280, height: 800 };
    const bridge = mount(createApp({ render: () => Design({ document, viewport }) }));
    assert.equal(JSON.parse(bridge.renderJSON()).tree.style.width, viewport.width);
    assert.equal(JSON.parse(bridge.renderJSON()).tree.style.height, viewport.height);
});

test('Design dispatches imported pointer and keyboard lifecycle bindings', () => {
    const document = fixture();
    document.source = { key: 'main', revision: 'revision-a' };
    const events = ['drag', 'release', 'cancel', 'keyUp'];
    const bindings = {
        schema: 'vellum.generated-bindings.v1',
        sourceKey: 'main',
        revision: 'revision-a',
        bindings: events.map(event => ({ event, action: event, resolvedNodeId: 'main/create' })),
    };
    const bridge = mount(createApp({
        initialState: { seen: [] },
        actions: Object.fromEntries(events.map(event => [event, ({ seen }) => ({ seen: [...seen, event] })])),
        render: () => Design({
            document, bindings, actions: Object.fromEntries(events.map(event => [event, event])),
        }),
    }));
    const { tree } = JSON.parse(bridge.renderJSON());
    for (const event of events)
        bridge.dispatchJSON(JSON.stringify({ protocol, action: tree.children[0].events[event] }));
    assert.deepEqual(JSON.parse(bridge.snapshotStateJSON()).state.model.seen, events);
});

test('Design preserves imported root, text, and nested flex dimensions', () => {
    const document = fixture();
    document.source = { key: 'main', namespace: 'main', revision: 'revision-a' };
    document.root.properties.layout = {
        display: 'flex',
        direction: 'column',
        gap: 16,
        height: 400,
        padding: 24,
        width: 640,
    };
    document.root.children = [{
        id: 'main/title',
        kind: 'text',
        name: 'Title',
        text: 'Palette Board',
        properties: { text: { color: '#f8fafc', fontSize: 28 } },
        children: [],
    }, {
        id: 'main/cards',
        kind: 'view',
        name: 'Cards',
        properties: {
            layout: {
                direction: 'row',
                display: 'flex',
                gap: 12,
                height: 190,
                width: 592,
            },
        },
        children: [{
            id: 'main/cyan',
            kind: 'view',
            name: 'Cyan',
            properties: {
                layout: { height: 190, width: 286 },
                paint: { backgroundColor: '#38bdf8' },
            },
            children: [],
        }, {
            id: 'main/violet',
            kind: 'view',
            name: 'Violet',
            properties: {
                layout: { height: 190, width: 286 },
                paint: { backgroundColor: '#8b5cf6' },
            },
            children: [],
        }],
    }];
    const app = createApp({
        id: 'design-component-layout',
        stateVersion: '1',
        initialState: {},
        render: () => Design({ document }),
    });
    const tree = JSON.parse(mount(app).renderJSON()).tree;

    assert.deepEqual(tree.style, {
        backgroundColor: '#0f172a',
        direction: 'vertical',
        gap: 16,
        height: 400,
        padding: 24,
        width: 640,
    });
    assert.deepEqual(tree.children[0].style, {
        color: '#f8fafc',
        fontSize: 28,
    });
    assert.deepEqual(tree.children[1].style, {
        direction: 'horizontal',
        gap: 12,
        height: 190,
        width: 592,
    });
    assert.equal(tree.children[1].children[0].style.width, 286);
    assert.equal(tree.children[1].children[1].style.width, 286);

    const materializedTree = JSON.parse(mount(createApp({
        id: 'materialized-design-layout',
        stateVersion: '1',
        initialState: {},
        render: () => materializeDesign(document),
    })).renderJSON()).tree;
    assert.deepEqual(materializedTree, tree);
});

test('renders lowered boxes and leaves display: none nodes out', () => {
    const document = fixture();
    document.root.children = [
        {
            id: 'main/placed', kind: 'view', name: 'Placed',
            properties: { layout: { x: 288, y: 48.5, width: 704, height: 381.875 } },
            children: [],
        },
        {
            id: 'main/hidden', kind: 'text', text: ' ',
            properties: { layout: { display: 'none' } },
            children: [],
        },
    ];
    const tree = JSON.parse(mount(createApp({
        id: 'design-boxes', stateVersion: '1', initialState: {},
        render: () => materializeDesign(document),
    })).renderJSON()).tree;
    assert.deepEqual(tree.children.map((child) => child.id), ['main/placed']);
    assert.deepEqual(tree.children[0].style, { x: 288, y: 48.5, width: 704, height: 381.875 });
});

test('fails closed on unresolved tokens, duplicate ids, and unsupported kinds', () => {
    const unresolved = fixture();
    unresolved.root.properties.paint.backgroundColor = '{missing.token}';
    assert.throws(() => materializeDesign(unresolved), /unresolved design token/);
    assert.throws(() => Design({ document: unresolved }), /unresolved design token/);

    const duplicate = fixture();
    duplicate.root.children.push({ ...duplicate.root.children[0] });
    assert.throws(() => materializeDesign(duplicate), /duplicate materialized design id/);

    const unsupported = fixture();
    unsupported.root.children[0].kind = 'video';
    assert.throws(() => materializeDesign(unsupported), /unsupported materialized design node kind/);

    assert.throws(() => materializeDesign(fixture(), {
        actions: { missing: { press() {} } },
    }), /action target is missing/);
    assert.throws(() => Design({
        actions: { missing() {} },
        document: fixture(),
    }), /binding target is missing/);
});

test('materializes pinned Pulp emitter output into the capture-ready retained host tree', async () => {
    const sourceBytes = await readFile(join(fixtures, 'pulp-emitter-generic.export.json'));
    const sourceHash = createHash('sha256').update(sourceBytes).digest('hex');
    const document = normalizeImport(decodeFigmaPluginExport(
        JSON.parse(sourceBytes.toString('utf8')),
        { sourceHash: `sha256:${sourceHash}`, sourceKey: 'main' },
    ));
    const app = createApp({
        id: 'pulp-emitter-proof',
        stateVersion: '1',
        initialState: { presses: 0 },
        actions: { tap: (model) => ({ presses: model.presses + 1 }) },
        render: () => materializeDesign(document, {
            actions: { 'main/1:2': { press: 'tap' } },
            viewport: { height: 240, padding: 20, width: 420 },
        }),
    });
    const bridge = mount(app);
    let tree = JSON.parse(bridge.renderJSON()).tree;
    assert.equal(tree.type, 'stack');
    assert.equal(tree.style.backgroundColor, '#0f172a');
    assert.equal(tree.children[0].type, 'text');
    assert.equal(tree.children[0].text, 'Emitter Proof');
    assert.equal(tree.children[1].type, 'view');
    assert.equal(typeof tree.events.press, 'string');

    tree = JSON.parse(bridge.dispatchJSON(JSON.stringify({
        action: tree.events.press,
        protocol,
    }))).tree;
    assert.equal(tree.id, 'main/1:2');
    assert.equal(JSON.parse(bridge.snapshotStateJSON()).state.model.presses, 1);
});

function tokenSource() {
    return {
        source: {
            key: 'main', adapter: 'fixture', adapterVersion: '1', formatVersion: '1',
            revision: 'tokens-a',
        },
        tokens: {
            color: {
                canvas: { $value: '#0f172a' },
                accent: { $value: '#14b8a6' },
                label: { $value: '{color.accent}' },
            },
        },
        root: {
            kind: 'view',
            sourceId: 'root',
            properties: {
                layout: { display: 'flex', direction: 'column', gap: 8, height: 300, width: 400 },
                paint: { backgroundColor: '{color.canvas}' },
            },
            children: [
                {
                    kind: 'button', sourceId: 'create', text: 'Create',
                    properties: { paint: { backgroundColor: '{main.color.accent}' } },
                },
                {
                    kind: 'view', sourceId: 'card',
                    properties: { paint: { backgroundColor: '{color.accent}' } },
                },
                {
                    kind: 'text', sourceId: 'title', text: 'Board',
                    properties: { text: { color: '{color.label}' } },
                },
                {
                    kind: 'view', sourceId: 'literal',
                    properties: { paint: { backgroundColor: '#123456' } },
                },
            ],
        },
    };
}

function renderTree(document, options = {}) {
    const app = createApp({
        id: 'token-app',
        stateVersion: '1',
        initialState: {},
        render: () => Design({ document, ...options }),
    });
    return JSON.parse(mount(app).renderJSON()).tree;
}

function flatten(node, output = []) {
    output.push(node);
    for (const child of node.children) flatten(child, output);
    return output;
}

test('Design emits each token receipt once and references it from every node', () => {
    const document = normalizeImport(tokenSource());
    const tree = renderTree(document);
    const paths = tree.tokens.map((receipt) => receipt.path).sort();
    assert.deepEqual(paths, ['main.color.accent', 'main.color.canvas', 'main.color.label']);
    assert.equal(new Set(paths).size, tree.tokens.length);
    const named = (suffix) => flatten(tree).find((node) => node.id.endsWith(suffix));
    const accent = tree.tokens.findIndex((receipt) => receipt.path === 'main.color.accent');
    const canvas = tree.tokens.findIndex((receipt) => receipt.path === 'main.color.canvas');
    assert.deepEqual(tree.tokenRefs, { backgroundColor: canvas });
    assert.deepEqual(named('/create').tokenRefs, { backgroundColor: accent });
    assert.deepEqual(named('/card').tokenRefs, { backgroundColor: accent });
    assert.equal(named('/create').style.backgroundColor, tree.tokens[accent].value);
    assert.equal(named('/literal').tokenRefs, undefined);
    assert.equal(named('/literal').style.backgroundColor, '#123456');
});

test('a token reached through another token keeps the path the node names', () => {
    const tree = renderTree(normalizeImport(tokenSource()));
    const title = flatten(tree).find((node) => node.id.endsWith('/title'));
    assert.equal(title.style.color, '#14b8a6');
    assert.deepEqual(tree.tokens[title.tokenRefs.color], {
        layer: 'primitive', path: 'main.color.label', value: '#14b8a6',
    });
});

test('a theme layer re-resolves receipts without moving any reference', () => {
    const document = normalizeImport(tokenSource());
    const light = renderTree(document);
    const layers = resolveTokenLayers(document, {
        themeOverrides: { 'main.color.canvas': '#f8fafc' },
    });
    const dark = renderTree(document, { tokenLayers: layers });
    assert.deepEqual(layers.diagnostics, []);
    assert.equal(dark.style.backgroundColor, '#f8fafc');
    const canvas = dark.tokens.findIndex((receipt) => receipt.path === 'main.color.canvas');
    assert.deepEqual(dark.tokens[canvas], {
        layer: 'theme', path: 'main.color.canvas', value: '#f8fafc',
    });
    assert.deepEqual(
        dark.tokens.filter((_, index) => index !== canvas),
        light.tokens.filter((_, index) => index !== canvas));
    const refs = (tree) => flatten(tree).map((node) => [node.id, node.tokenRefs]);
    assert.deepEqual(refs(dark), refs(light));
});

test('an alias reports the layer that supplied its value', () => {
    const document = normalizeImport(tokenSource());
    const layers = resolveTokenLayers(document, {
        themeOverrides: { 'main.color.accent': '#ff0000' },
    });
    const tree = renderTree(document, { tokenLayers: layers });
    const title = flatten(tree).find((node) => node.id.endsWith('/title'));
    assert.deepEqual(tree.tokens[title.tokenRefs.color], {
        layer: 'theme', path: 'main.color.label', value: '#ff0000',
    });
});

test('the runtime interns short receipts in long form', () => {
    const render = (receipts) => {
        const app = createApp({
            id: 'token-short',
            stateVersion: '1',
            initialState: {},
            render: () => jsx(View, { id: 'root', style: { width: 10, height: 10 }, children:
                receipts.map((receipt, index) => jsx(View, {
                    id: `n${index}`,
                    style: { backgroundColor: '#ffffff' },
                    tokenRefs: { backgroundColor: receipt },
                })) }),
        });
        return JSON.parse(mount(app).renderJSON()).tree;
    };
    const short = { layer: 'primitive', path: 'a.b', value: '#fff' };
    const tree = render([short, { ...short, value: '#ffffff' }]);
    assert.deepEqual(tree.tokens, [{ layer: 'primitive', path: 'a.b', value: '#ffffff' }]);
});

test('the runtime refuses token references that disagree with the node', () => {
    const receipt = { layer: 'primitive', path: 'a.b', value: '#112233' };
    const render = (props, extra = []) => {
        const app = createApp({
            id: 'token-refusal',
            stateVersion: '1',
            initialState: {},
            render: () => jsx(View, { id: 'root', style: { width: 10, height: 10 }, children: [
                jsx(View, { id: 'one', ...props }), ...extra] }),
        });
        return mount(app).renderJSON();
    };
    assert.match(JSON.parse(render({
        style: { backgroundColor: '#112233' }, tokenRefs: { backgroundColor: receipt },
    })).tree.tokens[0].path, /a\.b/);
    assert.throws(() => render({
        style: { backgroundColor: '#445566' }, tokenRefs: { backgroundColor: receipt },
    }), /disagrees with style.backgroundColor/);
    assert.throws(() => render({
        style: { backgroundColor: '#112233' }, tokenRefs: { fill: receipt },
    }), /not a token slot/);
    assert.throws(() => render({
        style: { backgroundColor: '#112233' },
        tokenRefs: { backgroundColor: { ...receipt, value: 'red' } },
    }), /path, a layer and a colour value/);
    assert.throws(() => render({
        style: { backgroundColor: '#112233' }, tokenRefs: { backgroundColor: receipt },
    }, [jsx(View, {
        id: 'two',
        style: { backgroundColor: '#445566' },
        tokenRefs: { backgroundColor: { ...receipt, value: '#445566' } },
    })]), /two different receipts/);
});

function slotDocument() {
    const color = (value) => ({ $type: 'color', $value: value });
    return {
        tokens: {
            'c.fill': color('#1e293b'),
            'c.text': color('#e5e7eb'),
            'c.run': color('#f472b6'),
            'c.shadow': color('#00000099'),
            'c.stopA': color('#6366f1'),
            'c.stopB': color('#ec4899'),
            'c.stroke': color('#f59e0b'),
            'c.short': color('#fff'),
        },
        root: {
            id: 'root', kind: 'view',
            properties: { layout: { width: 300, height: 200 } },
            children: [
                {
                    id: 'card', kind: 'view', children: [],
                    properties: {
                        layout: { width: 80, height: 60 },
                        paint: {
                            backgroundColor: '{c.fill}',
                            boxShadow: { offsetX: 2, offsetY: 3, blurRadius: 6, color: '{c.shadow}' },
                            backgroundLinearGradient: {
                                angle: 90,
                                stops: [
                                    { position: 0, color: '{c.stopA}' },
                                    { position: 1, color: '{c.stopB}' },
                                ],
                            },
                        },
                    },
                },
                {
                    id: 'label', kind: 'text', properties: { text: { color: '{c.text}' } },
                    children: [{
                        id: 'label/run', kind: 'text-run', text: 'Hi', children: [],
                        properties: { text: { color: '{c.run}' } },
                    }],
                },
                {
                    id: 'zig', kind: 'path', children: [],
                    properties: {
                        path: { d: 'M0 0 L20 10 L0 20 Z' },
                        paint: { fill: '{c.fill}', stroke: '{c.stroke}', strokeWidth: 3 },
                    },
                },
                {
                    id: 'short', kind: 'view', children: [],
                    properties: { paint: { backgroundColor: '{c.short}' } },
                },
            ],
        },
    };
}

function receiptOf(tree, node, slot) {
    return tree.tokens[node.tokenRefs[slot]];
}

test('Design refuses path fields it would otherwise drop', () => {
    const document = (paint, path = { d: 'M0 0 L20 10 L0 20 Z' }) => ({
        tokens: { 'c.fill': { $type: 'color', $value: '#14b8a6' } },
        root: {
            id: 'root', kind: 'view', properties: { layout: { width: 40, height: 40 } },
            children: [{
                id: 'zig', kind: 'path', children: [],
                properties: { path, paint: { fill: '{c.fill}', ...paint } },
            }],
        },
    });
    assert.doesNotThrow(() => materializeDesign(document({ strokeWidth: 2 })),
        'control: a supported path paint field is accepted');
    assert.throws(() => materializeDesign(document({ borderRadius: 4 })),
        /design path zig paint\.borderRadius is not supported/);
    assert.throws(() => materializeDesign(document({ strokeOpacity: 0.5 })),
        /design path zig paint\.strokeOpacity is not supported/);
    const stopped = (stop) => ({
        tokens: { 'c.fill': { $type: 'color', $value: '#14b8a6' } },
        root: {
            id: 'root', kind: 'view', properties: { layout: { width: 40, height: 40 }, paint: {
                backgroundLinearGradient: {
                    angle: 90,
                    stops: [{ position: 0, color: '{c.fill}', ...stop },
                        { position: 1, color: '#ffffff' }],
                },
            } },
            children: [],
        },
    });
    assert.doesNotThrow(() => materializeDesign(stopped({})),
        'control: a stop with a position and a colour is accepted');
    assert.throws(() => materializeDesign(stopped({ opacity: 0.5 })),
        /backgroundLinearGradient\.stops\.0\.opacity is not supported/);
    assert.throws(() => materializeDesign(document({}, { d: 'M0 0', winding: 'x' })),
        /design path zig path\.winding is not supported/);
});

test('Design rejects duplicate path paint sources and effects on text runs', () => {
    const duplicate = {
        root: { id: 'root', kind: 'view', children: [{
            id: 'path', kind: 'path', children: [],
            properties: {
                path: { d: 'M0 0 L1 1', fill: '#fff' },
                paint: { fill: '#000' },
            },
        }] },
    };
    assert.throws(() => materializeDesign(duplicate), /supplies fill in both path and paint/);
    const duplicateStroke = structuredClone(duplicate);
    duplicateStroke.root.children[0].properties.path = { d: 'M0 0 L1 1', stroke: '#fff' };
    duplicateStroke.root.children[0].properties.paint = { stroke: '#000' };
    assert.throws(() => materializeDesign(duplicateStroke), /supplies stroke in both path and paint/);
    const duplicateStrokeWidth = structuredClone(duplicate);
    duplicateStrokeWidth.root.children[0].properties.path = { d: 'M0 0 L1 1', strokeWidth: 2 };
    duplicateStrokeWidth.root.children[0].properties.paint = { strokeWidth: 3 };
    assert.throws(() => materializeDesign(duplicateStrokeWidth), /supplies strokeWidth in both path and paint/);
    const runEffect = {
        root: { id: 'root', kind: 'text', children: [{
            id: 'run', kind: 'text-run', text: 'x', children: [],
            properties: { text: {}, dropShadow: { color: '#000000' } },
        }] },
    };
    assert.throws(() => materializeDesign(runEffect), /text-run run does not support dropShadow/);
});

test('Design produces a receipt for every token slot', () => {
    const tree = renderTree(slotDocument());
    const nodes = flatten(tree);
    const card = nodes.find((node) => node.id === 'card');
    assert.deepEqual(Object.keys(card.tokenRefs).sort(), [
        'backgroundColor', 'backgroundLinearGradient.stops.0',
        'backgroundLinearGradient.stops.1', 'boxShadow',
    ]);
    assert.equal(receiptOf(tree, card, 'boxShadow').path, 'c.shadow');
    assert.equal(card.style.boxShadow.color, '#00000099');
    assert.equal(receiptOf(tree, card, 'backgroundLinearGradient.stops.1').path, 'c.stopB');
    assert.equal(card.style.backgroundLinearGradient.stops[1].color, '#ec4899');
    const label = nodes.find((node) => node.id === 'label');
    assert.equal(receiptOf(tree, label, 'color').path, 'c.text');
    const run = label.children.find((node) => node.type === 'text-run');
    assert.equal(run.text, 'Hi');
    assert.equal(receiptOf(tree, run, 'color').path, 'c.run');
    const zig = nodes.find((node) => node.id === 'zig');
    assert.equal(zig.type, 'path');
    assert.equal(zig.d, 'M0 0 L20 10 L0 20 Z');
    assert.equal(receiptOf(tree, zig, 'stroke').path, 'c.stroke');
    assert.equal(receiptOf(tree, zig, 'fill').path, 'c.fill');
    assert.equal(zig.stroke, '#f59e0b');
    assert.equal(tree.tokens.filter((receipt) => receipt.path === 'c.fill').length, 1);
});

test('Design forwards a distinct radius for each corner', () => {
    const document = fixture();
    const radii = {
        borderTopLeftRadius: 2, borderTopRightRadius: 4,
        borderBottomRightRadius: 6, borderBottomLeftRadius: 8,
    };
    Object.assign(document.root.properties.paint, radii);
    const { style } = renderTree(document);
    for (const [corner, radius] of Object.entries(radii)) {
        assert.equal(style[corner], radius, corner);
    }
});

test('Design forwards font style and both text alignments', () => {
    const document = fixture();
    const text = { fontStyle: 'italic', textAlign: 'center', verticalAlign: 'middle' };
    document.root.children = [{
        id: 'main/title', kind: 'text', text: 'Title', properties: { text }, children: [],
    }];
    assert.deepEqual(renderTree(document).children[0].style, text);
});

test('Design forwards a single background gradient', () => {
    const document = fixture();
    const stops = [{ position: 0, color: '#112233' }, { position: 1, color: '#445566' }];
    for (const gradient of [
        { kind: 'linear', angle: 45, stops },
        { kind: 'radial', centerX: 0.25, centerY: 0.75, radiusX: 0.5, radiusY: 1, stops },
    ]) {
        document.root.properties.paint.backgroundGradient = gradient;
        assert.deepEqual(renderTree(document).style.backgroundGradient, gradient);
    }
});

test('Design forwards a border object', () => {
    const document = fixture();
    const border = { width: 3, style: 'solid', color: '#123456' };
    document.root.properties.paint.border = border;
    assert.deepEqual(renderTree(document).style.border, border);
});

test('Design preserves the inset marker on a box shadow', () => {
    const document = fixture();
    const shadow = { inset: true, offsetY: 4, blurRadius: 5, color: '#00000080' };
    document.root.properties.paint.boxShadow = shadow;
    assert.deepEqual(renderTree(document).style.boxShadow, shadow);
    document.root.properties.paint.boxShadow = { ...shadow, inset: 'true' };
    assert.throws(() => renderTree(document), /inset must be a boolean/);
});

test('Design rejects a color token on a later shadow', () => {
    const document = fixture();
    document.root.properties.paint.boxShadow = [
        { offsetX: 1, color: '#000000' },
        { offsetX: 2, color: '{main.color.accent}' },
    ];
    assert.throws(() => materializeDesign(document),
        /paint\.boxShadow cannot use color tokens with multiple shadows/);
});

test('Design preserves token receipts in layered background gradients', () => {
    const tree = renderTree({
        tokens: {
            'c.layerStop': { $type: 'color', $value: '#f97316' },
        },
        root: {
            id: 'root', kind: 'view', properties: { layout: { width: 80, height: 60 } },
            children: [{
                id: 'layered', kind: 'view', children: [],
                properties: { layout: { width: 80, height: 60 }, paint: {
                    backgroundGradients: [{
                        kind: 'linear', angle: 90,
                        stops: [{ position: 0, color: '{c.layerStop}' },
                            { position: 1, color: '#ffffff' }],
                    }],
                } },
            }],
        },
    });
    const layered = flatten(tree).find((node) => node.id === 'layered');
    assert.deepEqual(Object.keys(layered.tokenRefs), ['backgroundGradients.0.stops.0']);
    assert.equal(layered.style.backgroundGradients[0].stops[0].color, '#f97316');
    assert.equal(receiptOf(tree, layered, 'backgroundGradients.0.stops.0').path, 'c.layerStop');
});

test('Design keeps every supported gradient field and refuses unknown ones', () => {
    const gradient = {
        kind: 'two-circle-radial', spread: 'reflect', interpolation: 'oklab',
        colorSpace: 'display-p3', centerX: 0.25, centerY: 0.75, radiusX: 0.4, radiusY: 0.6,
        focalX: 0.3, focalY: 0.2, startRadius: 0.1, endRadius: 0.9,
        stops: [{ position: 0, color: '{c.stopA}' }, { position: 1, color: '#000000' }],
    };
    const document = slotDocument();
    const card = document.root.children.find((node) => node.id === 'card');
    card.properties.paint.backgroundLinearGradient = gradient;
    const zig = document.root.children.find((node) => node.id === 'zig');
    zig.properties.paint.fill = { kind: 'conic', angle: 45, centerX: 0.5, centerY: 0.5,
        stops: gradient.stops };
    const nodes = flatten(renderTree(document));
    const { stops, ...fields } = nodes.find((node) => node.id === 'card')
        .style.backgroundLinearGradient;
    const { stops: _ignored, ...expected } = gradient;
    assert.deepEqual(fields, expected);
    assert.equal(stops[0].color, '#6366f1');
    const fill = nodes.find((node) => node.id === 'zig').fill;
    assert.equal(fill.kind, 'conic');
    assert.equal(fill.angle, 45);
    assert.equal(fill.centerX, 0.5);
    card.properties.paint.backgroundLinearGradient = { ...gradient, wobble: 1 };
    assert.throws(() => renderTree(document), /backgroundLinearGradient\.wobble/);
});

test('Design forwards every Path stroke attribute', () => {
    const document = slotDocument();
    const zig = document.root.children.find((node) => node.id === 'zig');
    Object.assign(zig.properties.paint, {
        strokeLineJoin: 'round', strokeLineCap: 'square', strokeMiterLimit: 6,
        strokeDasharray: [4, 2], strokeDashoffset: 1.5,
    });
    const path = flatten(renderTree(document)).find((node) => node.id === 'zig');
    assert.equal(path.strokeWidth, 3);
    assert.equal(path.strokeLineJoin, 'round');
    assert.equal(path.strokeLineCap, 'square');
    assert.equal(path.strokeMiterLimit, 6);
    assert.deepEqual(path.strokeDasharray, [4, 2]);
    assert.notEqual(path.strokeDasharray, zig.properties.paint.strokeDasharray);
    assert.equal(path.strokeDashoffset, 1.5);
});

test('a short hex token colour gets a receipt in its canonical long form', () => {
    const tree = renderTree(slotDocument());
    const short = flatten(tree).find((node) => node.id === 'short');
    assert.equal(short.style.backgroundColor, '#ffffff');
    assert.deepEqual(receiptOf(tree, short, 'backgroundColor'),
        { layer: 'primitive', path: 'c.short', value: '#ffffff' });
    const themed = renderTree(slotDocument(), { tokenLayers: { theme: { 'c.short': '#0008' } } });
    const dark = flatten(themed).find((node) => node.id === 'short');
    assert.equal(dark.style.backgroundColor, '#00000088');
    assert.deepEqual(receiptOf(themed, dark, 'backgroundColor'),
        { layer: 'theme', path: 'c.short', value: '#00000088' });
});

test('a theme switch moves the receipt and the colour of every slot', () => {
    const light = renderTree(slotDocument());
    const theme = {
        'c.fill': '#0f172a', 'c.text': '#111827', 'c.run': '#22c55e', 'c.shadow': '#ff000080',
        'c.stopA': '#f97316', 'c.stopB': '#14b8a6', 'c.stroke': '#3b82f6', 'c.short': '#000',
    };
    const dark = renderTree(slotDocument(), { tokenLayers: { theme } });
    const refs = (tree) => flatten(tree).map((node) => [node.type, node.tokenRefs]);
    assert.deepEqual(refs(dark), refs(light));
    assert.deepEqual(dark.tokens.map((receipt) => receipt.path),
        light.tokens.map((receipt) => receipt.path));
    for (const [index, receipt] of dark.tokens.entries()) {
        assert.equal(receipt.layer, 'theme');
        assert.notEqual(receipt.value, light.tokens[index].value, receipt.path);
    }
    const nodes = flatten(dark);
    const card = nodes.find((node) => node.id === 'card');
    assert.equal(card.style.boxShadow.color, '#ff000080');
    assert.equal(card.style.backgroundLinearGradient.stops[0].color, '#f97316');
    assert.equal(nodes.find((node) => node.type === 'text-run').style.color, '#22c55e');
    assert.equal(nodes.find((node) => node.id === 'zig').stroke, '#3b82f6');
});

test('the runtime refuses token slots an element does not have', () => {
    const receipt = { layer: 'primitive', path: 'a.b', value: '#112233' };
    const render = (element) => mount(createApp({
        id: 'token-slots',
        stateVersion: '1',
        initialState: {},
        render: () => jsx(View, { id: 'root', style: { width: 10, height: 10 }, children: [element] }),
    })).renderJSON();
    assert.throws(() => render(jsx(View, {
        id: 'v', style: { backgroundColor: '#112233' }, tokenRefs: { stroke: receipt },
    })), /not a token slot of view/);
    assert.throws(() => render(jsx(Path, {
        id: 'p', d: 'M0 0 L1 1', stroke: '#112233', tokenRefs: { backgroundColor: receipt },
    })), /not a token slot of path/);
    assert.throws(() => render(jsx(View, {
        id: 'g',
        style: { backgroundLinearGradient: { angle: 0, stops: [
            { position: 0, color: '#112233' }, { position: 1, color: '#445566' }] } },
        tokenRefs: { 'backgroundLinearGradient.stops.1': receipt },
    })), /disagrees with style.backgroundLinearGradient.stops.1/);
    assert.throws(() => render(jsx(Text, { id: 't', children: [
        jsx(TextRun, { style: { color: '#445566' }, tokenRefs: { color: receipt }, text: 'x' }),
    ] })), /disagrees with style.color/);
    const short = JSON.parse(render(jsx(View, {
        id: 's', style: { backgroundColor: '#123' },
        tokenRefs: { backgroundColor: { ...receipt, value: '#112233' } },
    }))).tree;
    assert.equal(short.tokens[0].value, '#112233');
    const stroke = JSON.parse(render(jsx(Path, {
        id: 'p', d: 'M0 0 L1 1', stroke: '#112233', tokenRefs: { stroke: receipt },
    }))).tree;
    assert.deepEqual(stroke.children[0].tokenRefs, { stroke: 0 });
});

function compositingDesign(children, rootCompositing) {
    return normalizeImport({
        source: {
            key: 'screen',
            adapter: 'fixture',
            adapterVersion: '1',
            formatVersion: '1',
            revision: 'compositing',
        },
        root: {
            kind: 'view',
            sourceId: 'root',
            properties: { layout: { width: 120, height: 80 } },
            ...(rootCompositing ? { compositing: rootCompositing } : {}),
            children,
        },
    });
}

function designNode(sourceId, compositing, children = []) {
    return {
        kind: 'view',
        sourceId,
        properties: { layout: { width: 20, height: 20 } },
        ...(compositing ? { compositing } : {}),
        children,
    };
}

function renderedTree(document) {
    const app = createApp({
        id: 'compositing-design',
        stateVersion: '1',
        initialState: {},
        actions: {},
        render: () => materializeDesign(document),
    });
    return JSON.parse(mount(app).renderJSON()).tree;
}

test('DesignIR compositing lowers into the retained styles the renderer reads', () => {
    const document = compositingDesign([
        designNode('masked', undefined, [
            designNode('content', {
                blendMode: 'color_dodge', opacity: 0.25, isolate: true, maskRef: 'screen/cutout',
            }),
            designNode('cutout', { mask: 'luminance' }),
        ]),
        designNode('group', { blendMode: 'multiply' }, [designNode('inner', { opacity: 0.5 })]),
    ]);
    assert.equal(document.schemaVersion, 2);
    const tree = renderedTree(document);
    const [masked, group] = tree.children;
    const [content, cutout] = masked.children;
    assert.deepEqual([content.id, cutout.id, group.id],
        ['screen/content', 'screen/cutout', 'screen/group']);
    assert.deepEqual(
        { ...content.style },
        { height: 20, isolation: 'isolate', mixBlendMode: 'color_dodge', opacity: 0.25, width: 20 },
    );
    assert.equal(cutout.style.maskMode, 'luminance');
    assert.equal(cutout.style.mixBlendMode, undefined);
    assert.equal(group.style.mixBlendMode, 'multiply');
    assert.equal(group.children[0].style.opacity, 0.5);

    for (const mode of BLEND_MODES) {
        const tree = renderedTree(compositingDesign([designNode('blended', { blendMode: mode })]));
        assert.equal(tree.children[0].style.mixBlendMode, mode === 'normal' ? undefined : mode, mode);
    }
    // Negative control: the same document with its compositing stripped
    // carries none of these styles.
    const plain = structuredClone(document);
    plain.schemaVersion = 1;
    const strip = (node) => {
        delete node.compositing;
        node.children.forEach(strip);
    };
    strip(plain.root);
    const visit = (node) => {
        for (const key of ['mixBlendMode', 'opacity', 'isolation', 'maskMode']) {
            assert.equal(node.style?.[key], undefined, `${node.id} ${key}`);
        }
        node.children.forEach(visit);
    };
    visit(renderedTree(plain));
});

test('DesignIR materialization validates the schema version of compositing', () => {
    const document = compositingDesign([designNode('blended', { blendMode: 'multiply' })]);
    const older = structuredClone(document);
    older.schemaVersion = 1;
    assert.throws(() => materializeDesign(older),
        /design node screen\/blended compositing needs schemaVersion 2/);
    const unversioned = structuredClone(document);
    delete unversioned.schemaVersion;
    assert.throws(() => materializeDesign(unversioned), /needs schemaVersion 2/);
    const newer = structuredClone(document);
    for (const version of [2, 3, 4, 5]) {
        newer.schemaVersion = version;
        assert.equal(renderedTree(newer).children[0].style.mixBlendMode, 'multiply');
        newer.root.children[0].compositing.mask = 'alpha';
        assert.throws(() => materializeDesign(newer), /a mask node takes no blend mode but normal/);
        delete newer.root.children[0].compositing.mask;
    }
    newer.schemaVersion = 99;
    assert.throws(() => materializeDesign(newer), /unsupported DesignIR schemaVersion: 99/);
    const plain = compositingDesign([designNode('plain')]);
    assert.equal(plain.schemaVersion, 1);
    assert.doesNotThrow(() => materializeDesign(plain));
    assert.doesNotThrow(() => materializeDesign(fixture()), 'a document without a version');

    const bad = (compositing, pattern) => {
        const copy = structuredClone(document);
        copy.root.children[0].compositing = compositing;
        assert.throws(() => materializeDesign(copy), pattern);
    };
    bad({ blendMode: 'spectral' }, /blendMode must be a known blend mode/);
    bad({ blendMode: 'color-dodge' }, /blendMode must be a known blend mode/);
    bad({ opacity: 2 }, /opacity must be a number from 0 to 1/);
    bad({ isolate: 'yes' }, /isolate must be a boolean/);
    bad({ mask: 'inverted' }, /mask must be alpha or luminance/);
    bad({ futureBlend: 'x' }, /unknown field 'futureBlend'/);
});

test('DesignIR mask references resolve to the one sibling mask or are refused', () => {
    const refuses = (children, pattern, rootCompositing) => {
        const document = normalizeImport({
            source: {
                key: 'screen', adapter: 'fixture', adapterVersion: '1', formatVersion: '1',
                revision: 'masks',
            },
            root: { kind: 'view', sourceId: 'root', children },
        });
        if (rootCompositing) document.root.compositing = rootCompositing;
        if (rootCompositing) document.schemaVersion = 2;
        assert.throws(() => materializeDesign(document), pattern);
    };
    refuses([
        designNode('content'),
        designNode('cutout', { mask: 'alpha' }),
    ], /screen\/content is not masked by screen\/cutout, but the renderer masks every sibling/);
    refuses([
        designNode('content', { maskRef: 'screen/cutout' }),
        designNode('cutout', { mask: 'alpha' }),
        designNode('second', { mask: 'luminance' }),
    ], /has 2 mask children/);
    refuses([designNode('alone')], /the root has no siblings/, { mask: 'alpha' });
    refuses([designNode('alone')], /the root has no siblings/, { maskRef: 'screen/x' });

    const document = compositingDesign([
        designNode('content', { maskRef: 'screen/cutout' }),
        designNode('cutout', { mask: 'alpha' }),
    ]);
    const dangling = structuredClone(document);
    dangling.root.children[0].compositing.maskRef = 'screen/missing';
    assert.throws(() => materializeDesign(dangling),
        /maskRef 'screen\/missing' does not name a sibling mask/);
    const blendedMask = structuredClone(document);
    blendedMask.root.children[1].compositing.blendMode = 'multiply';
    assert.throws(() => materializeDesign(blendedMask), /a mask node takes no blend mode but normal/);
    assert.doesNotThrow(() => materializeDesign(document));
});

test('rendered nodes carry the design identity they came from as an anchor', async () => {
    const sourceBytes = await readFile(join(fixtures, 'pulp-emitter-generic.export.json'));
    const document = normalizeImport(decodeFigmaPluginExport(
        JSON.parse(sourceBytes.toString('utf8')),
        {
            sourceHash: `sha256:${createHash('sha256').update(sourceBytes).digest('hex')}`,
            sourceKey: 'main',
        },
    ));
    const app = createApp({
        id: 'anchor-proof',
        stateVersion: '1',
        initialState: {},
        actions: { tap: () => ({}) },
        render: () => materializeDesign(document, {
            actions: { 'main/1:2': { press: 'tap' } },
            viewport: { height: 240, padding: 20, width: 420 },
        }),
    });
    const tree = JSON.parse(mount(app).renderJSON()).tree;
    const nodes = [];
    const walk = (node) => { nodes.push(node); node.children.forEach(walk); };
    walk(tree);
    const interactive = nodes.filter((node) => node.events !== undefined);
    assert.ok(interactive.length > 0);
    for (const node of interactive) assert.equal(node.anchor, 'figma:1:2');
    for (const node of nodes) assert.match(node.anchor, /^figma:/);
});


test('refuses unsupported tracks and materials throughout the design tree', () => {
    for (const version of [3, 4]) {
        for (const location of ['root', 'child', 'hidden-descendant']) {
            for (const field of ['tracks', 'material']) {
                if (version === 3 && field === 'tracks') continue;
                const document = fixture();
                document.schemaVersion = version;
                let node = document.root;
                if (location !== 'root') node = node.children[0];
                if (location === 'hidden-descendant') {
                    node.properties.layout = { display: 'none' };
                    node.children = [{ id: 'main/nested', kind: 'view', children: [] }];
                    node = node.children[0];
                }
                node[field] = field === 'tracks'
                    ? [{ property: 'opacity', keyframes: [{ time: 0, value: 0 }, { time: 1, value: 1 }] }]
                    : { id: 'example.material', values: {} };
                const expected = new RegExp(`design node ${node.id}.*unsupported ${field}`);
                assert.throws(() => materializeDesign(document), expected, `${version} ${location} ${field}`);
                assert.throws(() => Design({ document }), expected);
                delete node[field];
                assert.doesNotThrow(() => materializeDesign(document));
            }
        }
    }
    const empty = fixture();
    empty.schemaVersion = 4;
    empty.root.tracks = [];
    assert.doesNotThrow(() => materializeDesign(empty));
});

test('DesignIR plot bindings normalize, materialize and render as a plot node', async () => {
    const source = JSON.parse(await readFile(join(fixtures, 'revision-a.source.json'), 'utf8'));
    const leaf = (node) => (node.children.length === 0 ? node : leaf(node.children[0]));
    const target = leaf(source.root);
    target.plot = {
        style: 'line', channel: 'output', source: 'scalar', slots: 240, history: 'sweep',
        min: -1, max: 1, lineWidth: 2, lineColor: '#F97316',
    };
    const imported = normalizeImport(source);
    assert.equal(imported.schemaVersion, 5);
    const tree = JSON.parse(mount(() => materializeDesign(imported)).renderJSON()).tree;
    const find = (node) => (node.type === 'plot' ? node : node.children.map(find).find(Boolean));
    const node = find(tree);
    assert.equal(node.plot, 'line');
    assert.equal(node.channel, 'output');
    assert.equal(node.source, 'scalar');
    assert.equal(node.slots, 240);
    assert.equal(node.history, 'sweep');
    assert.equal(node.min, -1);
    assert.equal(node.lineColor, '#F97316');

    const hidden = structuredClone(imported);
    hidden.schemaVersion = 4;
    hidden.root.children[0].properties.layout = { display: 'none' };
    assert.throws(() => materializeDesign(hidden), /plot needs schemaVersion 5/);
    const older = structuredClone(imported);
    older.schemaVersion = 4;
    assert.throws(() => materializeDesign(older), /plot needs schemaVersion 5/);
    const parented = structuredClone(imported);
    const bound = (candidate) => (candidate.plot !== undefined ? candidate : candidate.children.map(bound).find(Boolean));
    bound(parented.root).children = [{ id: 'main/inner', kind: 'view', children: [] }];
    assert.throws(() => materializeDesign(parented), /binds a plot and cannot have children/);
});

test('retains an imported SVG path shadow through the application bridge', () => {
    const source = { key: 'shadow', adapter: 'svg', adapterVersion: '1', formatVersion: '1.1',
        revision: 'test' };
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40">
        <path d="M 4 4 L 32 4 L 32 32 Z"
            style="filter: drop-shadow(1px 2px 3px rgba(255, 160, 0, 0.5))"/>
    </svg>`;
    const { document } = svgAssetToDesignIR(svg, { source, retainDropShadows: true });
    const app = createApp({
        id: 'svg-shadow',
        stateVersion: '1',
        initialState: {},
        render: () => materializeDesign(document),
    });
    const { tree } = JSON.parse(mount(app).renderJSON());
    const collect = (node) => [
        ...(node.style?.dropShadow ? [node.style.dropShadow] : []),
        ...node.children.flatMap(collect),
    ];
    assert.deepEqual(collect(tree), [{ color: '#ffa00080', offsetX: 1, offsetY: 2, sigma: 3 }]);
});

test('retains root and symbol shadows across CSS spellings and clips their reach', () => {
    const source = { key: 'shadow-forms', adapter: 'svg', adapterVersion: '1', formatVersion: '1.1', revision: 'test' };
    const svg = `<svg width="40" height="40" style="filter: drop-shadow(50PX\n 3PX currentColor)">
      <defs><symbol id="s" viewBox="0 0 10 10" style="filter:drop-shadow(1px 2px #12345678)">
        <rect x="9" y="9" width="1" height="1"/></symbol></defs>
      <use href="#s" width="20" height="20"/>
    </svg>`;
    const { document } = svgAssetToDesignIR(svg, { source, retainDropShadows: true });
    const shadows = [];
    const visit = (node) => {
        if (node.properties?.dropShadow) shadows.push(node.properties.dropShadow);
        node.children.forEach(visit);
    };
    visit(document.root);
    assert.deepEqual(shadows, [
        { color: '#000000', offsetX: 50, offsetY: 3, sigma: 0 },
        { color: '#12345678', offsetX: 1, offsetY: 2, sigma: 0 },
    ]);
    assert.equal(document.root.properties.paint.overflow, 'hidden');
    const compiled = svgAssetToDesignIR(
        '<svg width="40" height="40"><path d="M0 0L10 0L10 10Z" style="filter:drop-shadow(1px 2px 3px #0008)"/></svg>',
        { source, retainDropShadows: true, nodeBudget: 1 },
    );
    assert.equal(compiled.mode, 'compiled');
    assert.match(compiled.document.lossReport.losses[0].message, /cannot carry CSS drop shadows/);
});

test('retained imported leaves respect source, actions, mutation and duplicate ids', () => {
    const path = Object.freeze({
        id: 'stroke', kind: 'path', children: Object.freeze([]),
        identity: Object.freeze({ strategy: 'provider', sourceId: 'line' }),
        properties: Object.freeze({ path: Object.freeze({ d: 'M0 0L1 1' }) }),
    });
    const doc = { source: { adapter: 'svg' },
        root: { id: 'panel', kind: 'view', properties: {}, children: [path] } };
    const element = () => materializeDesign(doc).props.children[0];
    const first = element();
    assert.equal(first, element());
    assert.equal(renderTree(doc).children[0].anchor, 'svg:line');
    doc.source.adapter = 'other';
    assert.equal(renderTree(doc).children[0].anchor, 'other:line');
    assert.ok(renderTree(doc, { actions: { stroke: () => {} } }).children[0].events.press);
    assert.equal(renderTree(doc).children[0].events, undefined);
    doc.root.children.push(path);
    assert.throws(() => renderTree(doc), /duplicate/);
    doc.root.children.pop();
    const geometry = { d: 'M0 0L5 5' };
    doc.root.children[0] = Object.freeze({ ...path, properties: Object.freeze({ path: geometry }) });
    assert.equal(renderTree(doc).children[0].d, geometry.d);
    geometry.d = 'M0 0L9 9';
    assert.equal(renderTree(doc).children[0].d, geometry.d);
    doc.root.children[0] = Object.freeze({ ...path,
        properties: Object.freeze({ path: Object.freeze({ d: 7 }) }) });
    for (let i = 0; i < 2; i++) assert.throws(() => renderTree(doc), /SVG path data/);
});

test('a retained text element can become a root without leaking root dimensions', () => {
    const child = Object.freeze({ id: 'title', kind: 'text', text: 'Studio',
        properties: Object.freeze({}), children: Object.freeze([]) });
    const doc = { root: { id: 'panel', kind: 'view', properties: {}, children: [child] } };
    const retained = materializeDesign(doc).props.children[0];
    const app = mount(() => retained);
    assert.equal(JSON.parse(app.renderJSON()).tree.style.width, 800);
    assert.equal(JSON.parse(app.renderJSON()).tree.style.height, 600);
    assert.equal(renderTree(doc).children[0].style.width, undefined);
    assert.throws(() => mount(() => View({ children: [retained, retained] })).renderJSON(), /duplicate/);
});

test('restores a legacy imported layout with stateless primitive frames', () => {
    let legacy = true;
    let unrelated = false;
    function Unrelated() {
        return jsx('view', { id: 'unrelated' });
    }
    function Application() {
        const [label, setLabel] = useState('Initial');
        const root = {
            kind: 'view', id: 'main/root', children: [
                { kind: 'text', id: 'main/label', text: label, children: [] },
            ],
        };
        const onPress = () => setLabel('Edited');
        return jsx(Imported, { root, label, onPress });
    }
    function Imported({ root, label, onPress }) {
        if (!legacy) return Design({ document: { root }, actions: { 'main/root': onPress } });
        const children = [jsx(Text, { id: 'main/label', text: label }, 'main/label')];
        if (unrelated) children.push(jsx(Unrelated, {}, 'unrelated'));
        return jsx(View, { id: 'main/root', onPress, children });
    }
    const old = mount(createApp(Application));
    const action = JSON.parse(old.renderJSON()).tree.events.press;
    old.dispatchJSON(JSON.stringify({ protocol, action }));
    const legacySnapshot = old.snapshotStateJSON();
    unrelated = true;
    old.renderJSON();
    const unrelatedSnapshot = old.snapshotStateJSON();

    legacy = false;
    const current = mount(createApp(Application));
    assert.equal(JSON.parse(current.renderJSON()).tree.children[0].text, 'Initial');
    assert.throws(() => current.restoreStateJSON(unrelatedSnapshot), /incompatible/);
    // The historical Design wrapper existed in both releases.
    const migrated = JSON.parse(current.restoreStateJSON(legacySnapshot));
    assert.equal(migrated.tree.children[0].text, 'Edited');
    const restored = JSON.parse(current.snapshotStateJSON());
    assert.ok(restored.state.frames.every((frame) => !frame.id.includes('/key:')));
});

function anchoredLabel(text, align = 'center') {
    return {
        schemaVersion: 1,
        root: {
            id: 'main/root',
            kind: 'view',
            name: 'Screen',
            properties: {},
            children: [{
                id: 'main/value',
                kind: 'text',
                name: '#text',
                text,
                properties: {
                    layout: { x: 0, y: 0, width: 41.9, height: 14 },
                    text: { anchor: {
                        align, x: -2027, width: 4096, text: 'Medium', boxX: 0, boxWidth: 41.9,
                    } },
                },
                children: [],
            }],
        },
    };
}

test('an imported label keeps its captured box until its text changes', () => {
    const styleOf = (document) => materializeDesign(document).props.children[0].props.style;
    for (const align of ['center', 'end']) {
        const unchanged = styleOf(anchoredLabel('Medium', align));
        assert.deepEqual([unchanged.x, unchanged.width, unchanged.textAnchor], [0, 41.9, undefined]);
        for (const text of ['6%', 'Very much longer value']) {
            const changed = styleOf(anchoredLabel(text, align));
            assert.deepEqual([changed.x, changed.width, changed.textAnchor], [0, 41.9, align]);
            assert.deepEqual(changed.textPaintBox, { x: -2027, width: 4096 });
        }
    }
    const plain = anchoredLabel('60%');
    delete plain.root.children[0].properties.text;
    assert.equal(styleOf(plain).textAnchor, undefined);
});

test('the paint box stays label-local before and after a move', () => {
    for (const x of [27, 100]) {
        const document = anchoredLabel('6%');
        document.root.children[0].properties.layout.x = x;
        document.root.children[0].properties.text.anchor.boxX = 27;
        const style = materializeDesign(document).props.children[0].props.style;
        assert.equal(style.x, x);
        assert.equal(style.textAnchor, 'center');
        assert.deepEqual(style.textPaintBox, { x: -2054, width: 4096 });
    }
});

test('a label the application resizes aligns within the new box', () => {
    for (const text of ['Medium', '6%']) {
        const document = anchoredLabel(text);
        Object.assign(document.root.children[0].properties.layout, { x: -27, width: 96 });
        const style = materializeDesign(document).props.children[0].props.style;
        assert.deepEqual(
            [style.x, style.width, style.textAnchor, style.pointerEvents],
            [-27, 96, 'center', undefined],
        );
    }
});

test('text changed and changed back draws as it was captured', () => {
    const document = anchoredLabel('Medium');
    const before = materializeDesign(document);
    document.root.children[0].text = 'Very much longer value';
    materializeDesign(document);
    document.root.children[0].text = 'Medium';
    assert.deepEqual(materializeDesign(document), before);
    delete document.root.children[0].properties.text;
    assert.deepEqual(materializeDesign(document).props.children[0].props.style,
        before.props.children[0].props.style);
});

test('an imported label keeps its retained pointer policy', () => {
    const styleOf = (document, options) =>
        materializeDesign(document, options).props.children[0].props.style;
    assert.equal(styleOf(anchoredLabel('Medium')).pointerEvents, undefined);
    assert.equal(styleOf(anchoredLabel('60%')).pointerEvents, undefined);
    const bound = styleOf(anchoredLabel('60%'), {
        actions: { 'main/value': { press: () => ({}) } },
    });
    assert.equal(bound.pointerEvents, undefined);
});
