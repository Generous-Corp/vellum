import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, writeFileSync, rmSync } from 'node:fs';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

const command = fileURLToPath(new URL('../bin/vellum-material-audit.js', import.meta.url));

test('material audit command loads and rejects missing input', () => {
    const result = spawnSync(process.execPath, [command], { encoding: 'utf8' });
    assert.equal(result.status, 2);
    assert.match(result.stderr, /need --dir/);
    assert.doesNotMatch(result.stderr, /ERR_MODULE_NOT_FOUND/);
});

test('material audit reads the Vellum envelope filename', () => {
    const directory = mkdtempSync(fileURLToPath(new URL('./audit-', import.meta.url)));
    try {
        writeFileSync(`${directory}/materials.json`, JSON.stringify({ nodes: [] }));
        writeFileSync(`${directory}/scene.vellum.json`, JSON.stringify({ root: {} }));
        const result = spawnSync(process.execPath, [command, '--dir', directory], { encoding: 'utf8' });
        assert.equal(result.status, 0, result.stderr);
    } finally {
        rmSync(directory, { recursive: true, force: true });
    }
});
