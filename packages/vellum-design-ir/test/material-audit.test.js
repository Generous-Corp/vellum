import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { execFile } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { join } from 'node:path';
import { promisify } from 'node:util';
import { auditCodegen, auditMaterials } from '../src/fig-file/material_audit.mjs';

const source = fileURLToPath(new URL('../src/fig-file/material_audit.mjs', import.meta.url));
const bin = fileURLToPath(new URL('../bin/vellum-material-audit.js', import.meta.url));
const run = promisify(execFile);

async function runAudit(directory) {
    try {
        return await run(process.execPath, [bin, '--dir', directory], { encoding: 'utf8' });
    } catch (error) {
        return error;
    }
}

async function writeFixture(root, style) {
    await writeFile(join(root, 'materials.json'), JSON.stringify({
        nodes: [{
            node_id: 'node-1',
            name: 'Fixture node',
            type: 'RECTANGLE',
            declared: { blend_mode: 'MULTIPLY' },
        }],
    }));
    await writeFile(join(root, 'scene.vellum.json'), JSON.stringify({
        root: { node_id: 'node-1', name: 'Fixture node', type: 'RECTANGLE', style },
    }));
}

test('material audit is part of the published package', async () => {
    const text = await readFile(source, 'utf8');
    assert.match(text, /function auditMaterials\(/);
    assert.match(text, /function auditCodegen\(/);
});

test('installed material audit reports silent drops and clean fixtures', async () => {
    const root = await mkdtemp(join(fileURLToPath(new URL('..', import.meta.url)), '.material-audit-'));
    try {
        await writeFixture(root, {});
        const dropped = await runAudit(root);
        assert.equal(dropped.code, 1);
        assert.match(dropped.stdout, /SILENT DROPS/);
        assert.match(dropped.stdout, /blend_mode/);

        await writeFixture(root, { mix_blend_mode: 'multiply' });
        const clean = await runAudit(root);
        assert.equal(clean.code ?? 0, 0);
        assert.match(clean.stdout, /No silent drops/);
    } finally {
        await rm(root, { force: true, recursive: true });
    }
});

test('material audit source runs from a relative script path', async () => {
    const root = await mkdtemp(join(fileURLToPath(new URL('..', import.meta.url)), '.material-audit-'));
    try {
        await writeFixture(root, { mix_blend_mode: 'multiply' });
        const result = await run(process.execPath, ['src/fig-file/material_audit.mjs', '--dir', root], {
            cwd: fileURLToPath(new URL('..', import.meta.url)), encoding: 'utf8',
        });
        assert.match(result.stdout, /No silent drops/);
    } finally {
        await rm(root, { force: true, recursive: true });
    }
});

test('material audit catches partial shadow layers and missing fill stacks', () => {
    const result = auditMaterials({ nodes: [
        {
            node_id: 'shadow-node',
            name: 'Shadow fixture',
            type: 'RECTANGLE',
            declared: { effects: ['DROP_SHADOW', 'DROP_SHADOW'] },
        },
        {
            node_id: 'fill-node',
            name: 'Fill fixture',
            type: 'RECTANGLE',
            declared: {
                fill: [
                    { type: 'SOLID', rgb: '#111111', opacity: 1, color_alpha: 1 },
                    { type: 'SOLID', rgb: '#222222', opacity: 1, color_alpha: 1 },
                ],
            },
        },
        {
            node_id: 'single-fill-node',
            name: 'Single fill fixture',
            type: 'RECTANGLE',
            declared: { fill: [{ type: 'SOLID', rgb: '#333333', opacity: 1, color_alpha: 1 }] },
        },
        {
            node_id: 'same-color-node',
            name: 'Same color fixture',
            type: 'RECTANGLE',
            declared: { fill: [
                { type: 'SOLID', rgb: '#333333', opacity: 1, color_alpha: 1 },
                { type: 'SOLID', rgb: '#333333', opacity: 1, color_alpha: 1 },
            ] },
        },
        {
            node_id: 'effect-node',
            name: 'Effects fixture',
            type: 'RECTANGLE',
            declared: { effects: ['NOISE', 'GRAIN'] },
        },
        {
            node_id: 'gradient-node', name: 'Gradient fixture', type: 'RECTANGLE',
            declared: { fill: [{ type: 'GRADIENT_LINEAR' }] },
        },
        {
            node_id: 'image-node', name: 'Image fixture', type: 'RECTANGLE',
            declared: { fill: [{ type: 'IMAGE' }] },
        },
        {
            node_id: 'surviving-gradient-node', name: 'Surviving gradient', type: 'RECTANGLE',
            declared: { fill: [{ type: 'GRADIENT_LINEAR' }] },
        },
        {
            node_id: 'surviving-image-node', name: 'Surviving image', type: 'RECTANGLE',
            declared: { fill: [{ type: 'IMAGE' }] },
        },
    ] }, {
        root: {
            node_id: 'root',
            children: [
                { node_id: 'shadow-node', style: { box_shadow: '0 0 1px #000000' } },
                { node_id: 'fill-node', style: {} },
                { node_id: 'single-fill-node', style: {} },
                { node_id: 'same-color-node', style: { background_color: '#333333' } },
                { node_id: 'effect-node', style: {} },
                { node_id: 'gradient-node', style: {} },
                { node_id: 'image-node', style: {} },
                { node_id: 'surviving-gradient-node', style: { background_gradient: 'linear-gradient(#111,#222)' } },
                { node_id: 'surviving-image-node', style: {}, asset_ref: 'asset-1' },
            ],
        },
    }, [{
        node_id: 'effect-node',
        code: 'effect-unsupported',
        detail: 'NOISE has no lowering in the render stack',
    }]);
    assert.deepEqual(
        result.findings.map((finding) => finding.property).sort(),
        ['effects.DROP_SHADOW', 'effects.GRAIN', 'fill', 'fill.gradient_linear', 'fill.image', 'fill.stack'],
    );

    const effects = auditMaterials({ nodes: [{
        node_id: 'effect-node',
        name: 'Effects fixture',
        type: 'RECTANGLE',
        declared: { effects: ['NOISE', 'GRAIN'] },
    }] }, { root: { node_id: 'effect-node', style: {} } }, [{
        node_id: 'effect-node',
        code: 'effect-unsupported',
        detail: 'NOISE has no lowering in the render stack',
    }]);
    assert.deepEqual(effects.findings.map((finding) => finding.property), ['effects.GRAIN']);
});

test('gradient diagnostics do not silence solid paint audits', () => {
    const result = auditMaterials({ nodes: [
        {
            node_id: 'mixed-fill-node',
            name: 'Mixed fill fixture',
            type: 'RECTANGLE',
            declared: { fill: [
                { type: 'SOLID', rgb: '#111111', opacity: 1, color_alpha: 1 },
                { type: 'SOLID', rgb: '#222222', opacity: 1, color_alpha: 1 },
                { type: 'GRADIENT_LINEAR' },
            ] },
        },
        {
            node_id: 'single-solid-node',
            name: 'Single solid fixture',
            type: 'RECTANGLE',
            declared: { fill: [{ type: 'SOLID', rgb: '#333333', opacity: 1, color_alpha: 1 }] },
        },
        {
            node_id: 'solid-stroke-node',
            name: 'Solid stroke fixture',
            type: 'RECTANGLE',
            declared: { stroke: [{ type: 'SOLID', opacity: 1, color_alpha: 1 }] },
        },
        {
            node_id: 'gradient-only-node',
            name: 'Gradient only fixture',
            type: 'RECTANGLE',
            declared: { fill: [{ type: 'GRADIENT_LINEAR' }] },
        },
    ] }, {
        root: {
            node_id: 'root',
            children: [
                { node_id: 'mixed-fill-node', style: { background_color: '#111111' } },
                { node_id: 'single-solid-node', style: {} },
                { node_id: 'solid-stroke-node', style: {} },
                { node_id: 'gradient-only-node', style: {} },
            ],
        },
    }, [
        { node_id: 'mixed-fill-node', code: 'gradient-approximated' },
        { node_id: 'single-solid-node', code: 'gradient-approximated' },
        { node_id: 'solid-stroke-node', code: 'gradient-approximated' },
        { node_id: 'gradient-only-node', code: 'gradient-approximated' },
    ]);

    assert.deepEqual(
        result.findings.map((finding) => finding.property).sort(),
        ['fill', 'fill.stack', 'stroke'],
    );
    assert.equal(result.findings.some((finding) => finding.node_id === 'gradient-only-node'), false);
});

test('codegen audit requires material calls and ignores commented calls', () => {
    const result = auditCodegen({ nodes: [{ node_id: 'path-node' }] }, {
        root: { node_id: 'path-node', style: {
            border: '1px solid #111111',
            filter: 'blur(2px)',
            backdrop_filter: 'blur(3px)',
        }, fill: '#111111', fillGradient: 'linear-gradient(#111,#222)' },
    }, "setAnchor('widget', 'figma-plugin:path-node');\n// setBorder('widget');\n");
    assert.deepEqual(
        result.findings.map((finding) => finding.property).sort(),
        ['blur', 'blur.backdrop', 'fill', 'fill.gradient', 'stroke'],
    );
});

test('a gradient carrier does not satisfy a declared solid fill', () => {
    const result = auditMaterials({ nodes: [{
        node_id: 'solid-node',
        declared: { fill: [{ type: 'SOLID', rgb: '#333333', opacity: 1, color_alpha: 1 }] },
    }] }, {
        root: { node_id: 'solid-node', style: {}, fillGradient: 'linear-gradient(#111,#222)' },
    }, []);
    assert.deepEqual(result.findings.map((finding) => finding.property), ['fill']);
});

test('an explicit no-fill sentinel does not satisfy a solid fill stack', () => {
    const result = auditMaterials({ nodes: [{
        node_id: 'solid-stack-node',
        declared: { fill: [
            { type: 'SOLID', rgb: '#111111', opacity: 1, color_alpha: 1 },
            { type: 'SOLID', rgb: '#222222', opacity: 1, color_alpha: 1 },
        ] },
    }] }, {
        root: { node_id: 'solid-stack-node', style: {}, fill: 'none' },
    }, []);
    assert.deepEqual(result.findings.map((finding) => finding.property), ['fill.stack']);
});

test('a composited text color satisfies a solid fill stack', () => {
    const result = auditMaterials({ nodes: [{
        node_id: 'text-stack-node',
        declared: { fill: [
            { type: 'SOLID', rgb: '#111111', opacity: 1, color_alpha: 1 },
            { type: 'SOLID', rgb: '#222222', opacity: 1, color_alpha: 1 },
        ] },
    }] }, {
        root: { node_id: 'text-stack-node', style: { color: '#222222' } },
    }, []);
    assert.equal(result.findings.some((finding) => finding.property === 'fill.stack'), false);
});

test('repeated blur effects require repeated emitted blur layers', () => {
    const result = auditMaterials({ nodes: [{
        node_id: 'blur-node',
        declared: { effects: ['FOREGROUND_BLUR', 'FOREGROUND_BLUR'] },
    }] }, {
        root: { node_id: 'blur-node', style: { filter: 'blur(2px)' } },
    }, []);
    assert.deepEqual(result.findings.map((finding) => finding.property), ['effects.FOREGROUND_BLUR']);
});

test('gradient diagnostics do not excuse unrelated non-gradient strokes', () => {
    const result = auditMaterials({ nodes: [{
        node_id: 'image-stroke-node',
        declared: { stroke: [{ type: 'IMAGE' }] },
    }] }, {
        root: { node_id: 'image-stroke-node', style: {} },
    }, [{ node_id: 'image-stroke-node', code: 'gradient-approximated' }]);
    assert.deepEqual(result.findings.map((finding) => finding.property), ['stroke.IMAGE']);
});

test('non-solid fill diagnostics are not emitted counts and carriers are consumed once', () => {
    const result = auditMaterials({ nodes: [{
        node_id: 'paint-node',
        declared: { fill: [{ type: 'GRADIENT_LINEAR' }, { type: 'GRADIENT_LINEAR' }] },
    }] }, {
        root: { node_id: 'paint-node', style: { background_gradient: 'linear-gradient(#111,#222)' } },
    }, [{ node_id: 'paint-node', code: 'gradient-approximated' }]);
    assert.deepEqual(result.declaredCounts, { 'fill.gradient_linear': 2 });
    assert.deepEqual(result.emittedCounts, { 'fill.gradient_linear': 1 });
    assert.deepEqual(result.diagnosedCounts, { 'fill.gradient_linear': 1 });
});

test('codegen audit checks image carriers and individual corner radii', () => {
    const result = auditCodegen({ nodes: [{ node_id: 'image-node' }] }, {
        root: { node_id: 'image-node', style: {
            background_image: 'url(asset)',
            border_top_left_radius: 3,
            border_top_right_radius: 4,
            border_bottom_right_radius: 5,
            border_bottom_left_radius: 6,
        } },
    }, "setAnchor('widget', 'figma-plugin:image-node');\n");
    const properties = result.findings.map((finding) => finding.property);
    assert.ok(properties.includes('fill.image'));
    assert.equal(properties.filter((property) => property === 'corner_radius').length, 4);
});

test('codegen audit checks text color carriers', () => {
    const missing = auditCodegen({ nodes: [{ node_id: 'text-node' }] }, {
        root: { node_id: 'text-node', style: { color: '#123456' } },
    }, "setAnchor('widget', 'figma-plugin:text-node');\n");
    assert.deepEqual(missing.findings.map((finding) => finding.property), ['fill']);

    const present = auditCodegen({ nodes: [{ node_id: 'text-node' }] }, {
        root: { node_id: 'text-node', style: { color: '#123456' } },
    }, "setAnchor('widget', 'figma-plugin:text-node');\nsetTextColor('widget', '#123456');\n");
    assert.equal(present.findings.some((finding) => finding.property === 'fill'), false);

    const doubleQuoted = auditCodegen({ nodes: [{ node_id: 'text-node' }] }, {
        root: { node_id: 'text-node', style: { color: '#123456' } },
    }, 'setAnchor("widget", "figma-plugin:text-node");\nsetTextColor("widget", "#123456");\n');
    assert.equal(doubleQuoted.findings.some((finding) => finding.property === 'fill'), false);
});

test('codegen audit counts effective shadow layers across setters and appends', () => {
    const envelope = {
        root: {
            node_id: 'shadow-node',
            style: { box_shadow: '0 0 1px #000, 0 0 2px #000' },
        },
    };
    const materials = { nodes: [{ node_id: 'shadow-node' }] };
    const repeatedSetter = auditCodegen(materials, envelope,
        "setAnchor('widget', 'figma-plugin:shadow-node');\n"
        + "setBoxShadow('widget', '0 0 1px #000');\n"
        + "setBoxShadow('widget', '0 0 2px #000');\n");
    assert.equal(repeatedSetter.findings.some((finding) => finding.property === 'effects.shadow.layers'), true);

    const setterAndAppend = auditCodegen(materials, envelope,
        "setAnchor('widget', 'figma-plugin:shadow-node');\n"
        + "setBoxShadow('widget', '0 0 1px #000');\n"
        + "addBoxShadow('widget', '0 0 2px #000');\n");
    assert.equal(setterAndAppend.findings.some((finding) => finding.property === 'effects.shadow.layers'), false);

    const missingLayer = auditCodegen(materials, envelope,
        "setAnchor('widget', 'figma-plugin:shadow-node');\n"
        + "setBoxShadow('widget', '0 0 1px #000');\n");
    assert.equal(missingLayer.findings.some((finding) => finding.property === 'effects.shadow.layers'), true);

    const duplicateAnchor = auditCodegen(materials, envelope,
        "setAnchor('widget', 'figma-plugin:shadow-node');\n"
        + "setAnchor('widget', 'figma-plugin:shadow-node');\n"
        + "setBoxShadow('widget', '0 0 1px #000');\n");
    assert.equal(duplicateAnchor.findings.some((finding) => finding.property === 'effects.shadow.layers'), true);
});

test('codegen audit ignores the stroke-only fill sentinel', () => {
    const result = auditCodegen({ nodes: [{ node_id: 'stroke-only-node' }] }, {
        root: { node_id: 'stroke-only-node', fill: 'none' },
    }, "setAnchor('widget', 'figma-plugin:stroke-only-node');\n");
    assert.equal(result.findings.some((finding) => finding.property === 'fill'), false);
});


test('mixed stroke diagnostics apply to the affected paint only', () => {
    const result = auditMaterials({ nodes: [{
        node_id: 'mixed-stroke-node',
        declared: { stroke: [
            { type: 'GRADIENT_LINEAR' },
            { type: 'IMAGE' },
        ] },
    }] }, {
        root: { node_id: 'mixed-stroke-node', style: {}, strokeGradient: 'linear-gradient(#111,#222)' },
    }, [{ node_id: 'mixed-stroke-node', code: 'gradient-approximated' }]);
    assert.deepEqual(result.findings.map((finding) => finding.property), ['stroke.IMAGE']);
});

test('shadow accounting keeps inner and outer layers separate', () => {
    const result = auditMaterials({ nodes: [{
        node_id: 'mixed-shadow-node',
        declared: { effects: ['INNER_SHADOW', 'DROP_SHADOW'] },
    }] }, {
        root: { node_id: 'mixed-shadow-node', style: {
            box_shadow: '0 0 1px #000, 0 0 2px #000',
        } },
    }, []);
    assert.deepEqual(result.findings.map((finding) => finding.property), ['effects.INNER_SHADOW']);
    assert.equal(result.declaredCounts['effects.INNER_SHADOW'], 1);
    assert.equal(result.emittedCounts['effects.INNER_SHADOW'], undefined);
});

test('transparent intermediate fill layers do not hide a later visible paint', () => {
    const result = auditMaterials({ nodes: [{
        node_id: 'transparent-stack-node',
        declared: { fill: [
            { type: 'SOLID', rgb: '#000000', opacity: 0, color_alpha: 1 },
            { type: 'SOLID', rgb: '#333333', opacity: 1, color_alpha: 1 },
        ] },
    }] }, {
        root: { node_id: 'transparent-stack-node', style: { background_color: '#000000' } },
    }, []);
    assert.equal(result.findings.some((finding) => finding.property === 'fill.stack'), true);
});

test('partial radius is not counted as fully emitted', () => {
    const result = auditMaterials({ nodes: [{
        node_id: 'partial-radius-node',
        declared: { corner_radius: [2, 4, 6, 8] },
    }] }, {
        root: { node_id: 'partial-radius-node', style: { border_radius: 2 } },
    }, []);
    assert.equal(result.findings[0].property, 'corner_radius.non_uniform');
    assert.equal(result.emittedCounts.corner_radius, undefined);
});

test('codegen anchor coverage excludes nodes removed before the hop', () => {
    const result = auditCodegen({ nodes: [{ node_id: 'removed-node' }] }, {
        root: { node_id: 'root', children: [] },
    }, '');
    assert.deepEqual(result.coverage, { declaring: 0, anchored: 0, anchor_lines: 0 });
    assert.equal(result.findings.length, 0);
});
