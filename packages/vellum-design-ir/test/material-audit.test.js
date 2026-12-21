import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';

const source = fileURLToPath(new URL('../src/fig-file/material_audit.mjs', import.meta.url));

test('material audit is part of the published package', async () => {
    const text = await readFile(source, 'utf8');
    assert.match(text, /function auditMaterials\(/);
    assert.match(text, /function auditCodegen\(/);
});
