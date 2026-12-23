// Checks fixtures/design-ir/renderer-cases.json, the documents the C++ renderer
// test (authoring/design_pipeline/tests/design_ir_renderer_test.cpp) lowers,
// against this package's normalization of renderer-sources.json. The sources
// are Figma plugin nodes shaped like Pulp's layout, constraints, transform
// and text run extractor tests, and its font goldens; "unlowered" holds what the
// renderer must report.
// Regenerate with VELLUM_UPDATE_RENDERER_CASES=1.
import assert from 'node:assert/strict';
import { readFile, writeFile } from 'node:fs/promises';
import test from 'node:test';

import { decodeFigmaPluginExport, normalizeImport } from '../src/index.js';

const fixtures = new URL('../../../fixtures/design-ir/', import.meta.url);
const fixture = new URL('renderer-cases.json', fixtures);

const inter = [{ family: 'Inter', style: 'Regular', weight: 400 }];

function normalize(root, font_family_assets) {
    return normalizeImport(decodeFigmaPluginExport({
        $schema: 'https://pulp.dev/schemas/figma-plugin-export-v1.json',
        format_version: '2026.05-figma-plugin-v1', parser_version: '0.1.0', compat_schema_version: '0.3',
        provenance: { adapter: 'figma-plugin', version: '0.2.0', source_uri: 'figma://renderer/1:1' }, root,
        font_family_assets,
    }, { sourceKey: 'renderer', sourceHash: `sha256:${'0'.repeat(64)}` }));
}

test('the C++ renderer lowers what this package normalizes', async () => {
    const sources = JSON.parse(await readFile(new URL('renderer-sources.json', fixtures), 'utf8'));
    const lines = Object.entries(sources).map(([name, root]) =>
        `${JSON.stringify(name)}: ${JSON.stringify(normalize(root, name === 'fonts' ? inter : undefined))}`);
    const expected = `{\n${lines.join(',\n')}\n}\n`;
    if (process.env.VELLUM_UPDATE_RENDERER_CASES === '1') await writeFile(fixture, expected);
    assert.equal(await readFile(fixture, 'utf8'), expected);
});
