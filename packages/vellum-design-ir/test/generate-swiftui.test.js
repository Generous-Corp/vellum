import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';

import { generateSwiftUI } from '../src/generate-swiftui.js';
import { decodeFigmaPluginExport, normalizeImport, pulpV1ToDesignIR } from '../src/index.js';

const source = {
    key: 'swiftui', adapter: 'test', adapterVersion: '1', formatVersion: '1', revision: '1',
};
const text = (content, properties = {}) => ({ kind: 'text', text: content, properties });
const view = (children, properties = {}) => ({ kind: 'view', children, properties });
const lower = (root, assets = []) => generateSwiftUI(normalizeImport({ source, root, assets }));
const issueWeights = ({ fidelity }) => Object.fromEntries(fidelity.map((issue) => [issue.kind, issue.informational]));

test('emits a standalone named View and escapes Swift strings and comments', () => {
    const document = normalizeImport({
        source,
        root: { ...text('Café 🎚\n\x01\0\t\x7f"\\(value)'), name: 'Panel\r\nInjected()' },
    });
    const options = { rootViewName: '9-alien! view' };
    const output = generateSwiftUI(document, options);
    assert.deepEqual(generateSwiftUI(document, options), output);
    assert.match(output.swiftSource, /public struct T9AlienView: View/);
    assert.match(output.swiftSource, /\/\/ Panel  Injected\(\)/);
    assert.ok(output.swiftSource.includes(String.raw`Text("Café 🎚\n\u{1}\0\t\u{7f}\"\\(value)")`));
    const noComments = generateSwiftUI(document, { includeComments: false, indentSpaces: 2 });
    assert.doesNotMatch(noComments.swiftSource, /\/\//);
    assert.match(noComments.swiftSource, /^ {2}public var body/m);
    assert.throws(() => generateSwiftUI({ root: { children: [] } }));
});

test('maps the source stack cross axis and approximates justify within ViewBuilder arity', () => {
    const row = { direction: 'row', align: 'flex-end', justify: 'space-between', gap: 6 };
    const single = lower(view([text('one')], { layout: row }));
    assert.match(single.swiftSource, /HStack\(alignment: \.bottom, spacing: 6\) \{\s+self\.pulpImportedNode0\s+Spacer\(\)/);
    assert.deepEqual(issueWeights(single), { 'swiftui-flex-justify': true });

    const many = lower(view(Array.from({ length: 6 }, (_, i) => text(String(i))),
        { layout: { ...row, wrap: true, align: 'stretch', position: 'absolute', x: 10, y: 20 } }));
    assert.doesNotMatch(many.swiftSource, /Spacer\(/);
    assert.match(many.swiftSource, /\.offset\(x: 10, y: 20\)/);
    assert.deepEqual(issueWeights(many), {
        'swiftui-flex-wrap': false, 'swiftui-align-stretch': true,
        'swiftui-flex-justify': false, 'swiftui-absolute-position': false,
    });
});

const wideTree = () => view(Array.from({ length: 101 }, (_, i) => text('Child ' + i)));

test('recursively groups more than 100 siblings and preserves all ordered subtree references', () => {
    const { swiftSource } = lower(wideTree());
    assert.match(swiftSource, /Group \{\s+Group \{/);
    assert.deepEqual([...swiftSource.matchAll(/self\.pulpImportedNode(\d+)/g)].map((match) => Number(match[1])),
        Array.from({ length: 101 }, (_, i) => i));
    assert.deepEqual([...swiftSource.matchAll(/Text\("Child (\d+)"\)/g)].map((match) => Number(match[1])),
        Array.from({ length: 101 }, (_, i) => i));
    const nested = lower(view([view([text('inside')]), text('after')])).swiftSource;
    assert.match(nested, /VStack[^\n]+\n\s+self\.pulpImportedNode0\s+self\.pulpImportedNode2/);
    assert.match(nested, /private var pulpImportedNode0[^]*?self\.pulpImportedNode1/);
});

function grid(tracks, child = view([])) {
    return lower(view([child], { layout: {
        display: 'grid', gridTemplateColumns: tracks, columnGap: 8, rowGap: 10,
    } }));
}

test('counts grid columns including nested track functions and caps oversized repeats', () => {
    for (const [tracks, count] of [
        ['repeat(4, 1fr)', 4], ['minmax(100px, 1fr) 2fr', 2], ['100px auto 1fr', 3],
        ['repeat(2, 1fr) 2fr', 3], ['repeat(2, 1fr 2fr)', 4], ['repeat(auto-fill, 120px)', 1],
        ['repeat(100000, 1fr)', 1024], ['repeat('.repeat(80) + '1, '.repeat(80) + '1fr' + ')'.repeat(80), 1],
    ]) {
        const result = grid(tracks);
        assert.equal([...result.swiftSource.matchAll(/GridItem\(\.flexible\(\), spacing: 8\)/g)].length, count, tracks);
        assert.match(result.swiftSource, /\], spacing: 10\) \{/);
        assert.deepEqual(issueWeights(result), { 'swiftui-grid-tracks': true });
    }
    const explicit = grid('1fr 1fr', view([], { layout: { gridColumn: '2 / 3', gridRow: '1 / 2' } }));
    assert.deepEqual(issueWeights(explicit), { 'swiftui-grid-tracks': true, 'swiftui-grid-placement': false });
});

const visualStyle = {
    layout: { width: 100, height: 48, padding: { top: 1, right: 2, bottom: 3, left: 4 } },
    paint: {
        backgroundGradient: 'linear-gradient(to right, rgba(10, 20, 30, 0.5), #ffffff)',
        borderRadius: 12, border: { width: 2, color: '#ddd' },
        boxShadow: [{ color: '#0008', blurRadius: 8, offsetX: 0, offsetY: 4 }],
        opacity: 0.8, transform: 'rotate(5deg) scale(1.1)', mixBlendMode: 'color-dodge',
    },
};

test('emits sizing, padding, gradient, border, shadow and transform in modifier order', () => {
    const result = lower(view([], visualStyle));
    const expected = [
        '.frame(width: 100, height: 48)',
        '.padding(EdgeInsets(top: 1, leading: 4, bottom: 3, trailing: 2))',
        '.background(LinearGradient(colors: [Color(.sRGB, red: 0.0392157',
        'opacity: 0.501961), Color(.sRGB, red: 1, green: 1, blue: 1, opacity: 1)',
        'startPoint: .leading, endPoint: .trailing',
        '.cornerRadius(12)', '.overlay(RoundedRectangle(cornerRadius: 12).stroke(Color(.sRGB',
        ', lineWidth: 2))', '.shadow(color: Color(.sRGB', 'radius: 4, x: 0, y: 4)',
        '.opacity(0.8)', '.rotationEffect(.degrees(5))', '.scaleEffect(1.1)', '.blendMode(.colorDodge)',
    ];
    let position = 0;
    for (const fragment of expected) {
        const offset = result.swiftSource.indexOf(fragment, position);
        assert.ok(offset >= position, fragment);
        position = offset + fragment.length;
    }
    assert.deepEqual(result.fidelity, []);
});

test('reports gradient, per-side border, and shadow losses with strict fidelity weights', () => {
    const result = lower({ ...view([], { paint: {
        backgroundColor: 'rgb(255, 128, 0)',
        backgroundGradient: 'repeating-linear-gradient(#fff, #000)',
        border: { width: 2, color: '#fff' }, borderTopColor: '#f00', borderRightWidth: 4,
        boxShadow: [{ inset: true }, { color: '#0008' }], transform: 'skew(10deg)',
    } }), name: 'Surface', sourceId: '1:42' });
    assert.match(result.swiftSource, /\.background\(Color\(\.sRGB, red: 1, green: 0\.501961, blue: 0/);
    assert.match(result.swiftSource, /\.overlay\(Rectangle\(\)\.stroke\(Color\(\.sRGB, red: 1, green: 0[^\n]+lineWidth: 4/);
    assert.doesNotMatch(result.swiftSource, /\.shadow\(/);
    assert.deepEqual(issueWeights(result), {
        'swiftui-gradient': false, 'swiftui-per-side-border': false, 'swiftui-inset-shadow': false,
        'swiftui-multi-shadow': false, 'swiftui-transform': false,
    });
    assert.ok(result.fidelity.every((issue) => issue.node_id === '1:42' && issue.node_name === 'Surface'));
    assert.deepEqual(issueWeights(lower(view([], { paint: { border: { width: 2, color: '#fff' } } }))), {});
    const colorOnly = lower(view([], { paint: { border: { width: 2, color: '#fff' }, borderTopColor: '#f00' } }));
    assert.deepEqual(issueWeights(colorOnly), { 'swiftui-per-side-border': false });
});

test('keeps CSS background list indices across none layers and flags invalid stops', () => {
    const backgroundGradient = 'none, linear-gradient(#fff 20%, #000)';
    const lowered = (paint) => lower(view([], { paint: { backgroundGradient, ...paint } }));
    assert.deepEqual(issueWeights(lowered({ backgroundSize: '20px, 100%', backgroundPosition: '7px, 50% 0%' })),
        { 'swiftui-gradient-stops': true });
    assert.deepEqual(issueWeights(lowered({ backgroundSize: 'auto, 20px', backgroundPosition: '0 0, 50% 7px' })),
        { 'swiftui-background-size': false, 'swiftui-background-position': false, 'swiftui-gradient-stops': true });
    assert.deepEqual(issueWeights(lowered({ backgroundGradient: 'linear-gradient(#fff, 10%, #000)' })),
        { 'swiftui-gradient': false });
});

const mixed = text('Hello 🎚bold world', { text: {
    fontFamily: 'system-ui, "Open Sans", sans-serif', fontSize: 14, letterSpacing: 0.5,
    runs: [{ start: 10, end: 14, fontWeight: 700, fontStyle: 'italic', textDecoration: 'underline', letterSpacing: 1.25 }],
} });

test('selects a concrete font and fills gaps in UTF-8 style runs with the base style', () => {
    const { swiftSource } = lower(mixed);
    assert.match(swiftSource, /Text\("Hello 🎚"\)\.font\(\.custom\("Open Sans", size: 14\)\)\.kerning\(0\.5\)/);
    assert.match(swiftSource, /\+ Text\("bold"\)[^\n]+\.fontWeight\(\.bold\)\.italic\(\)\.underline\(\)\.kerning\(1\.25\)/);
    assert.match(swiftSource, /\+ Text\(" world"\)[^\n]+\.kerning\(0\.5\)/);
});

const images = [
    { id: 'brand_logo', uri: 'assets/logo.png' }, { id: 'hero', uri: 'https://cdn.example.com/hero.png' },
    { id: 'inline_icon', uri: 'data:image/png;base64,AA==' },
];
const image = (id) => ({ kind: 'image', properties: { attributes: { srcAssetId: id } } });
const button = { kind: 'button', children: [image('brand_logo'), text('Load')] };

test('emits image and button label subtrees and classifies bundled versus inline assets', () => {
    const result = lower(view([button, image('hero'), image('inline_icon'), { kind: 'image' }]), images);
    assert.match(result.swiftSource, /Button\(action: \{\}\) \{\s+self\.pulpImportedNode1\s+self\.pulpImportedNode2/);
    assert.match(result.swiftSource, /Image\("brand_logo"\)\s+\.resizable\(\)\s+\.scaledToFit\(\)/);
    assert.match(result.swiftSource, /Text\("Load"\)/);
    assert.match(result.swiftSource, /AsyncImage\(url: URL\(string: "https:\/\/cdn.example.com\/hero.png"\)\)/);
    assert.match(result.swiftSource, /Image\("inline_icon"\)/);
    assert.match(result.swiftSource, /Color\.clear/);
    assert.deepEqual(issueWeights(result), {
        'swiftui-inert-button': true, 'swiftui-bundled-asset': true,
        'swiftui-inline-asset': false, 'swiftui-unsupported-view': false,
    });
});

test('reports snapped box paint only on painted nodes and reports captured raster losses', () => {
    const attributes = {
        browser_box_paint_dpr: '2', browser_box_paint_left_px: '0', browser_box_paint_top_px: '1',
        browser_box_paint_right_px: '20', browser_box_paint_bottom_px: '21',
    };
    assert.deepEqual(issueWeights(lower(view([], { attributes }))), {});
    const result = lower(view([], {
        paint: { backgroundColor: '#fff' }, attributes: { ...attributes, captured_raster_dpr: '2' },
    }));
    assert.deepEqual(issueWeights(result), {
        'swiftui-browser-box-paint-rect': false, 'swiftui-captured-raster-origin': false,
    });
});

test('lowers a Figma plugin export through the existing adapter', () => {
    const fixture = new URL('../../../fixtures/design-ir/figma-plugin-a.export.json', import.meta.url);
    const raw = JSON.parse(readFileSync(fixture, 'utf8'));
    raw.root.style.background_gradient = 'linear-gradient(90deg, #000000 0%, #ffffff 100%)';
    raw.root.layout.padding = 6;
    const canonical = normalizeImport(decodeFigmaPluginExport(raw, {
        sourceHash: 'sha256:' + 'a'.repeat(64), sourceKey: 'main',
    }));
    const result = generateSwiftUI(canonical);
    assert.match(result.swiftSource, /\.background\(LinearGradient\(colors: \[/);
    assert.match(result.swiftSource, /startPoint: \.leading, endPoint: \.trailing/);
    assert.match(result.swiftSource, /EdgeInsets\(top: 6, leading: 6, bottom: 6, trailing: 6\)/);
    assert.equal(issueWeights(result)['swiftui-gradient-stops'], true);
});

test('generated wide and styled views type-check against SwiftUI', { skip: process.platform !== 'darwin' }, () => {
    const directory = mkdtempSync(join(tmpdir(), 'vellum-swiftui-'));
    try {
        const document = normalizeImport({ source, root: view([
            wideTree(), view([mixed], visualStyle), button, image('hero'),
            view([text('Cell')], { layout: { display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)' } }),
            text('Name\x01\0\t\r\n"\\(value)'),
        ]), assets: images });
        const path = join(directory, 'ImportedView.swift');
        writeFileSync(path, generateSwiftUI(document).swiftSource);
        const result = spawnSync('xcrun', ['swiftc', '-typecheck', '-module-cache-path', join(directory, 'cache'), path],
            { encoding: 'utf8', timeout: 120_000 });
        assert.equal(result.status, 0, result.error?.message ?? result.stderr);
    } finally {
        rmSync(directory, { recursive: true, force: true });
    }
});

const control = (type, fields = {}) => ({
    type: 'frame', audio_widget: type, layout: { width: 60, height: 60 }, ...fields,
});
const controlPanel = (children) => generateSwiftUI(pulpV1ToDesignIR({
    version: 1, root: { type: 'frame', name: 'Panel', children },
}));
const nativeAttribute = (pulpRouteId, fields) => ({ pulpRouteId, ...fields });
const drive = control('knob', {
    name: 'Drive knob', audio_label: 'Drive', source_node_id: '1:2', stable_anchor_id: 'anchor-drive',
    attributes: nativeAttribute('route.drive', { pulpParamKey: 'drive' }),
});
const keyOnlyFader = control('fader', {
    stable_anchor_id: 'capture:drive:36', attributes: nativeAttribute('capture:drive:36', { pulpParamKey: 'drive' }),
});
const keyOnlyMeter = control('meter', {
    stable_anchor_id: 'capture:out:38', attributes: nativeAttribute('capture:out:38', { pulpMeterValueKey: 'out' }),
});
const xOnlyPad = control('xy_pad', {
    audio_label: 'Pan', stable_anchor_id: 'anchor-pan',
    attributes: nativeAttribute('route.pan', { pulpParamKeyX: 'pan' }),
});

test('routes keyed controls by label, then node name, then key and shows resolver failures', () => {
    const output = controlPanel([drive, keyOnlyFader, keyOnlyMeter, {
        type: 'frame', name: 'Bypass', audioWidget: 'SWITCH', stableAnchorId: 'anchor-bypass',
        attributes: nativeAttribute('route.bypass', { pulpParamKey: 'bypass' }),
    }]);
    assert.match(output.swiftSource, /import PulpSwift/);
    assert.match(output.swiftSource, /ImportedPulpView<Resolver: PulpParameterResolving & ObservableObject>/);
    assert.match(output.swiftSource, /@ObservedObject private var resolver: Resolver/);
    assert.match(output.swiftSource, /public init\(resolver: Resolver\) \{\s+self\.resolver = resolver/);
    for (const [name, expression] of [
        ['Drive', 'PulpKnob(parameter: p, size: 60)'], ['drive', 'PulpSlider(parameter: p)'],
        ['out', 'PulpMeter(parameter: p)'], ['Bypass', 'PulpToggle(parameter: p)'],
    ]) {
        assert.ok(output.swiftSource.includes(
            `switch resolver.resolveParameter(named: "${name}") {\n        case .resolved(let p): ${expression}`));
        assert.ok(output.swiftSource.includes(`missing parameter: \\\("${name}")`));
        assert.ok(output.swiftSource.includes(`duplicate parameter: \\\("${name}")`));
    }
    assert.deepEqual(output.fidelity, []);
});

test('draws every design-only audio control inert at its captured or default value', () => {
    const controls = [
        [control('knob', { audio_label: 'Cutoff', attributes: { value: ' 0.75 ' },
            layout: { height: 42 }, children: [{ type: 'text', text_content: 'Decorative tick' }] }),
        'PulpKnob(parameter: .detached(name: "Cutoff", normalizedValue: 0.75), size: 42)'],
        [control('fader', { name: 'Mix', has_audio_range: true, audio_min: -2, audio_max: 2, audio_default: -1 }),
            'PulpSlider(parameter: .detached(name: "Mix", normalizedValue: 0.25))'],
        [control('meter', { name: 'Level', attributes: { value: '1.3' } }),
            'PulpMeter(parameter: .detached(name: "Level", normalizedValue: 1))'],
        [control('xy_pad', { name: 'Pan' }), 'PulpXYPad(parameter: .detached(name: "Pan", normalizedValue: 0.5))'],
        [control('waveform', { name: 'Scope' }), 'PulpWaveform(parameter: .detached(name: "Scope", normalizedValue: 0.5))'],
        [control('spectrum', { name: 'Analyzer' }), 'PulpSpectrum(parameter: .detached(name: "Analyzer", normalizedValue: 0.5))'],
        [{ type: 'toggle_button', name: 'Bypass' }, 'PulpToggle(parameter: .detached(name: "Bypass", normalizedValue: 0.5))'],
        [{ type: 'input', name: 'Oversample', attributes: { type: 'checkbox' } },
            'PulpToggle(parameter: .detached(name: "Oversample", normalizedValue: 0.5))'],
    ];
    const output = controlPanel(controls.map(([node]) => node));
    for (const [, expression] of controls) {
        assert.ok(output.swiftSource.includes(`${expression}\n            .allowsHitTesting(false)`), expression);
    }
    assert.doesNotMatch(output.swiftSource, /resolveParameter|unbound|Decorative tick/);
    assert.deepEqual(output.fidelity, []);
});

test('uses native refusal codes and keeps refused controls outside strict fidelity failures', () => {
    const output = controlPanel([
        drive, control('knob', { audio_label: 'Tone' }), { type: 'toggle_button', name: 'Oversample' },
        { ...keyOnlyMeter, audio_label: 'Out' }, xOnlyPad,
        control('knob', { name: 'Mix', attributes: { pulpParamKey: 'mix' }, stable_anchor_id: 'anchor-mix' }),
        { ...keyOnlyMeter, name: 'Unrouted', stable_anchor_id: 'anchor-unrouted', attributes: { pulpMeterValueKey: 'aux' } },
        { ...drive, name: 'No Anchor', audio_label: 'No Anchor', stable_anchor_id: undefined, source_node_id: '1:3' },
    ]);
    assert.deepEqual(output.swiftSource.match(/resolveParameter\(named: "[^"]+"\)/g), [
        'resolveParameter(named: "Drive")', 'resolveParameter(named: "Out")',
    ]);
    for (const label of ['Tone', 'Oversample', 'Pan', 'Mix', 'Unrouted', 'No Anchor']) {
        assert.ok(output.swiftSource.includes(`.detached(name: "${label}"`));
    }
    assert.deepEqual(output.fidelity.map(({ kind, node_name, informational }) => [kind, node_name, informational]), [
        ['native-binding-not-applied', '', true],
        ['native-binding-missing-route', 'Mix', true],
        ['native-binding-missing-route', 'Unrouted', true],
        ['native-binding-missing-anchor', 'No Anchor', true],
    ]);
    assert.equal(output.fidelity.at(-1).node_id, '1:3');
});

test('keeps XY and visualizer fidelity advisory and escapes the exact resolver name', () => {
    const output = controlPanel([
        { ...xOnlyPad, attributes: { ...xOnlyPad.attributes, pulpParamKeyY: 'tilt' } },
        control('waveform', {
            audio_label: 'Gain\x1b\x07"\\(unsafe)', stable_anchor_id: 'anchor-scope',
            attributes: nativeAttribute('route.scope', { pulpParamKey: 'gain', pulpWaveformShape: 'sine' }),
        }),
        control('spectrum', {
            audio_label: 'Spectrum', stable_anchor_id: 'anchor-spectrum',
            attributes: nativeAttribute('route.spectrum', { pulpParamKey: 'spectrum' }),
        }),
    ]);
    assert.ok(output.swiftSource.includes(String.raw`resolveParameter(named: "Gain\u{1b}\u{7}\"\\(unsafe)")`));
    assert.match(output.swiftSource, /\.resolved\(let p\): PulpXYPad\(parameter: p\)/);
    assert.match(output.swiftSource, /\.resolved\(let p\): PulpWaveform\(parameter: p\)/);
    assert.match(output.swiftSource, /PulpSpectrum\(parameter: \.detached/);
    assert.deepEqual(issueWeights(output), {
        'swiftui-xypad-single-axis': true, 'swiftui-static-visualizer': true, 'native-binding-not-applied': true,
    });
});

test('generated controls type-check against PulpSwift', {
    skip: process.platform !== 'darwin' || !process.env.VELLUM_PULP_SWIFT_MODULE_DIR,
}, () => {
    const directory = mkdtempSync(join(tmpdir(), 'vellum-swiftui-controls-'));
    try {
        const paths = [
            controlPanel([drive, keyOnlyFader, keyOnlyMeter]).swiftSource,
            controlPanel([control('knob'), control('toggle'), control('spectrum')]).swiftSource
                .replace('struct ImportedPulpView<', 'struct InertPulpView<'),
        ].map((source, index) => {
            const path = join(directory, `View${index}.swift`);
            writeFileSync(path, source);
            return path;
        });
        const result = spawnSync('xcrun', ['swiftc', '-typecheck', '-I', process.env.VELLUM_PULP_SWIFT_MODULE_DIR,
            '-module-cache-path', join(directory, 'cache'), ...paths], { encoding: 'utf8', timeout: 120_000 });
        assert.equal(result.status, 0, result.error?.message ?? result.stderr);
    } finally {
        rmSync(directory, { recursive: true, force: true });
    }
});
