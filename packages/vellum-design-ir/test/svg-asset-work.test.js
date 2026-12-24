// Counts the work the SVG importer does on hostile text, so that quadratic work
// fails on any host, however loaded. The count is V8's block coverage of the
// package's own source: every loop iteration and branch, with no hooks in the
// importer. It does not see inside regular expressions or string methods;
// svg-asset-sanitize.test.js bounds their CPU time.
//
// Block coverage is only recorded for functions compiled after it starts, so
// this file must not import the importer statically.
import assert from 'node:assert/strict';
import { Session } from 'node:inspector/promises';
import test, { after } from 'node:test';

import { pathologicalInputs, pathologicalSvgs } from './support/pathological-svg.js';

const session = new Session();
session.connect();
await session.post('Profiler.enable');
await session.post('Profiler.startPreciseCoverage', { callCount: true, detailed: true });
const { importSvgAsset, svgAssetToDesignIR, svgAssetTesting } = await import('../src/svg-asset.js');
after(() => session.disconnect());

const N = 10000;
// Linear code here runs at most about 25 blocks per input character; a rescan
// of the input runs thousands.
const BLOCKS_PER_CHARACTER = 50;
const SOURCE_URL = new URL('../src/', import.meta.url).href;

async function blocksRun(run) {
    await session.post('Profiler.takePreciseCoverage'); // resets the counts
    try { run(); } catch (error) {
        if (error.name !== 'SvgAssetRefusal' && !(error instanceof TypeError)) throw error;
    }
    const { result } = await session.post('Profiler.takePreciseCoverage');
    let blocks = 0;
    for (const script of result) {
        if (!script.url.startsWith(SOURCE_URL)) continue;
        for (const fn of script.functions) for (const range of fn.ranges) blocks += range.count;
    }
    return blocks;
}

async function assertLinear(name, length, run) {
    const blocks = await blocksRun(run);
    assert.ok(blocks <= BLOCKS_PER_CHARACTER * length,
        `${name} ran ${blocks} blocks for ${length} characters`);
    return blocks;
}

test('the count sees every loop iteration', async () => {
    const svg = pathologicalSvgs(N)['spaces in d'];
    const blocks = await blocksRun(() => importSvgAsset(svg, { sourceKey: 's' }));
    assert.ok(blocks >= N, `only ${blocks} blocks counted for ${N} spaces of path data`);
});

test('every scanner that reads asset text does linear work on pathological input', async () => {
    for (const [scanner, scan] of Object.entries(svgAssetTesting.scanners)) {
        for (const [shape, input] of Object.entries(pathologicalInputs(N))) {
            await assertLinear(`${scanner} on ${shape}`, input.length, () => scan(input));
        }
    }
});

test('a whole import of pathological attribute values does linear work', async () => {
    const source = { key: 's', adapter: 'svg', adapterVersion: '1', formatVersion: '1.1', revision: 't' };
    for (const [name, svg] of Object.entries(pathologicalSvgs(N))) {
        await assertLinear(name, svg.length, () => importSvgAsset(svg, { sourceKey: 's' }));
        await assertLinear(`${name} through DesignIR`, svg.length, () => svgAssetToDesignIR(svg, { source }));
    }
});
