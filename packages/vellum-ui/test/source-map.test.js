import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import {
    cpSync,
    mkdirSync,
    mkdtempSync,
    readFileSync,
    rmSync,
    writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, relative, resolve } from 'node:path';
import { spawnSync } from 'node:child_process';
import test from 'node:test';
import vm from 'node:vm';

import {
    blankSdkInstallPathComments,
    finalizeBundleSourceMap,
    normalizeSourceMap,
} from '../scripts/source-map.mjs';

const packageRoot = resolve(new URL('..', import.meta.url).pathname);
const repositoryRoot = resolve(packageRoot, '../..');
const phase3Entry = resolve(repositoryRoot, 'fixtures/authoring-phase3/src/App.tsx');

function prepareFixture() {
    const directory = mkdtempSync(join(tmpdir(), 'vellum-source-map-fixture-'));
    const fixture = join(directory, 'app');
    mkdirSync(join(fixture, 'src'), { recursive: true });
    writeFileSync(join(fixture, 'app.toml'), '[app]\nentry = "src/App.tsx"\n');
    // Preserve the governing fixture's exact throw location while keeping this
    // focused test independent of other still-pending Phase 3 capabilities.
    const prefix = Array.from({ length: 38 }, () => '').join('\n');
    writeFileSync(join(fixture, 'src/App.tsx'), `${prefix}
    const throwMappedError = () => {
        throw new Error('phase3-source-map-proof');
    };
    import { View, mount } from '@vellum/ui';
    function App() {
        return <View id="root">
            <button id="mapped-error" onPress={throwMappedError}>Throw mapped error</button>
        </View>;
    }
    mount(App);
`);
    return fixture;
}

// prepareFixture() returns <tmp>/vellum-source-map-fixture-XXXX/app.
function removeFixture(fixture) {
    rmSync(dirname(fixture), { recursive: true, force: true });
}

function buildFixture(format) {
    const fixture = prepareFixture();
    const extension = format === 'esm' ? 'mjs' : 'js';
    const output = join(fixture, `build/app.${extension}`);
    const built = spawnSync(
        process.execPath,
        [resolve(packageRoot, 'scripts/build-project.mjs'),
            join(fixture, 'src/App.tsx'), output],
        {
            cwd: fixture,
            encoding: 'utf8',
            env: { ...process.env, VELLUM_BUILD_FORMAT: format },
        },
    );
    assert.equal(built.status, 0, built.stderr);
    return { fixture, output };
}

function mappedAction(bridge) {
    const root = JSON.parse(bridge.renderJSON()).tree;
    const pending = [root];
    while (pending.length > 0) {
        const node = pending.pop();
        if (node.id === 'mapped-error') return node.events.press;
        pending.push(...(node.children ?? []));
    }
    throw new Error('mapped-error action was not materialized');
}

function assertDiagnostic(value) {
    assert.equal(value.protocol, 'vellum.authoring-host.v2');
    assert.equal(value.kind, 'diagnostic');
    assert.equal(value.code, 'VELLUM_RUNTIME_EXCEPTION');
    assert.equal(value.message, 'phase3-source-map-proof');
    assert.equal(value.source.file, 'vellum://app/src/App.tsx');
    assert.equal(value.source.line, 40);
    assert.equal(value.source.column, 15);
    assert.equal(value.source.function, 'throwMappedError');
    assert.deepEqual(value.stack[0], value.source);
}

test('native IIFE maps the Phase 3 TSX exception to its exact source location', () => {
    assert.equal(
        readFileSync(phase3Entry, 'utf8').split('\n')[39],
        "        throw new Error('phase3-source-map-proof');",
    );
    const { fixture, output } = buildFixture('iife');
    try {
        const context = vm.createContext({
            clearTimeout() {},
            setTimeout() { return 1; },
        });
        vm.runInContext(readFileSync(output, 'utf8'), context, { filename: output });
        const action = mappedAction(context.__vellum);
        let thrown;
        try {
            context.__vellum.dispatchJSON(JSON.stringify({
                protocol: context.__vellum.protocol, action, payload: null,
            }));
        } catch (error) {
            thrown = error;
        }
        assert.ok(thrown);
        assertDiagnostic(JSON.parse(context.__vellumMapExceptionJSON(thrown)));
        assert.ok(
            readFileSync(`${output}.map`, 'utf8').includes('vellum://app/src/App.tsx'),
        );
    } finally {
        removeFixture(fixture);
    }
});

test('a stack without columns, as QuickJS writes it, maps to the line', () => {
    const { fixture, output } = buildFixture('iife');
    try {
        const context = vm.createContext({ clearTimeout() {}, setTimeout() { return 1; } });
        const bundle = readFileSync(output, 'utf8');
        vm.runInContext(bundle, context, { filename: output });
        const line = bundle.split('\n').findIndex((text) => text.includes('phase3-source-map-proof')) + 1;
        const map = (stack) => JSON.parse(context.__vellumMapExceptionJSON({ message: 'm', stack }));
        const value = map(`    at throwMappedError (<input>:${line})\n    at apply (native)\n    at <eval> ()\n`);
        assert.equal(value.source.file, 'vellum://app/src/App.tsx');
        assert.equal(value.source.line, 40);
        assert.equal(value.source.function, 'throwMappedError');
        assert.equal(value.stack.length, 1);
        assert.throws(() => map('    at foo (<input>)\n    at bar (native)\n'), /NO_APPLICATION_FRAME/);
        // V8 starts a stack with the message, which is no frame.
        const message = `Error: connect to host:${line}`;
        assert.throws(() => map(`${message}\n    at bar (native)`), /NO_APPLICATION_FRAME/);
        assert.equal(map(`${message}\n    at throwMappedError (app.js:${line})`).stack.length, 1);
    } finally {
        removeFixture(fixture);
    }
});

test('browser ESM maps the same Phase 3 TSX exception', () => {
    const { fixture, output } = buildFixture('esm');
    try {
        const runner = join(fixture, 'run-mapped-error.mjs');
        writeFileSync(runner, `
          globalThis.setTimeout = () => 1;
          globalThis.clearTimeout = () => {};
          await import(${JSON.stringify(new URL(`file://${output}`).href)});
          const pending = [JSON.parse(globalThis.__vellum.renderJSON()).tree];
          let action = null;
          while (pending.length) {
            const node = pending.pop();
            if (node.id === 'mapped-error') { action = node.events.press; break; }
            pending.push(...(node.children || []));
          }
          try {
            globalThis.__vellum.dispatchJSON(JSON.stringify({
              protocol: globalThis.__vellum.protocol, action, payload: null,
            }));
          } catch (error) {
            process.stdout.write(globalThis.__vellumMapExceptionJSON(error));
          }
        `);
        const run = spawnSync(process.execPath, [runner], { encoding: 'utf8' });
        assert.equal(run.status, 0, run.stderr);
        assertDiagnostic(JSON.parse(run.stdout));
    } finally {
        removeFixture(fixture);
    }
});

test('source-map loading fails closed for missing and malformed maps', async () => {
    const directory = mkdtempSync(join(tmpdir(), 'vellum-source-map-invalid-'));
    try {
        const bundlePath = join(directory, 'app.js');
        writeFileSync(bundlePath, 'void 0;');
        await assert.rejects(
            finalizeBundleSourceMap({ bundlePath, projectRoot: directory, packageRoot }),
            /VELLUM_SOURCE_MAP_MISSING_OR_MALFORMED/,
        );
        writeFileSync(`${bundlePath}.map`, '{"version":3,"sources":[]}');
        await assert.rejects(
            finalizeBundleSourceMap({ bundlePath, projectRoot: directory, packageRoot }),
            /malformed source map/,
        );
        assert.throws(
            () => normalizeSourceMap({
                version: 3, sources: ['app.ts'], sourcesContent: [''],
                names: [], mappings: '!',
            }, { mapPath: `${bundlePath}.map`, projectRoot: directory, packageRoot }),
            /invalid base64 VLQ/,
        );
    } finally {
        rmSync(directory, { recursive: true, force: true });
    }
});

function externalMap({ projectRoot, mapPath, sources, sourceContent = 'export const value = 1;\n' }) {
    return normalizeSourceMap({
        version: 3,
        sources,
        sourcesContent: sources.map(() => sourceContent),
        names: [],
        mappings: sources.map(() => 'AAAA').join(';'),
    }, { mapPath, projectRoot, packageRoot });
}

test('external source identities are independent of output depth and relocation', () => {
    const first = mkdtempSync(join(tmpdir(), 'vellum-source-map-relocation-a-'));
    const second = mkdtempSync(join(tmpdir(), 'vellum-source-map-relocation-b-'));
    try {
        const normalized = [first, second].map((root) => {
            const projectRoot = join(root, 'consumer');
            const source = join(root, 'ui', 'preset_strip.mjs');
            const mapPaths = [
                join(projectRoot, 'build/app.js.map'),
                join(projectRoot, 'deep/nested/build/app.js.map'),
            ];
            return mapPaths.map((mapPath) => externalMap({
                projectRoot,
                mapPath,
                sources: [relative(dirname(mapPath), source)],
            }).sources[0]);
        });

        assert.equal(normalized[0][0], normalized[0][1]);
        assert.equal(normalized[0][0], normalized[1][0]);
        const windowsStyle = externalMap({
            projectRoot: join(first, 'consumer'),
            mapPath: join(first, 'build/app.js.map'),
            sources: ['..\\ui\\preset_strip.mjs'],
        }).sources[0];
        assert.equal(windowsStyle, normalized[0][0]);
        assert.match(normalized[0][0], /^vellum:\/\/external\/[0-9a-f]{64}\/preset_strip\.mjs$/);
        assert.equal(normalized[0][0].includes(first), false);
        assert.equal(normalized[0][0].includes(second), false);
    } finally {
        rmSync(first, { recursive: true, force: true });
        rmSync(second, { recursive: true, force: true });
    }
});

test('external sources with the same basename remain distinct even with equal contents', () => {
    const directory = mkdtempSync(join(tmpdir(), 'vellum-source-map-collision-'));
    try {
        const projectRoot = join(directory, 'consumer');
        const mapPath = join(projectRoot, 'build/app.js.map');
        const first = join(directory, 'ui-one', 'preset_strip.mjs');
        const second = join(directory, 'ui-two', 'preset_strip.mjs');
        const normalized = externalMap({
            projectRoot,
            mapPath,
            sources: [relative(dirname(mapPath), first), relative(dirname(mapPath), second)],
        });

        assert.equal(normalized.sources[0].endsWith('/preset_strip.mjs'), true);
        assert.equal(normalized.sources[1].endsWith('/preset_strip.mjs'), true);
        assert.notEqual(normalized.sources[0], normalized.sources[1]);
        assert.equal(normalized.sources[0].includes(directory), false);
        assert.equal(normalized.sources[1].includes(directory), false);
    } finally {
        rmSync(directory, { recursive: true, force: true });
    }
});

test('a genuine external source change still changes the normalized map digest', () => {
    const directory = mkdtempSync(join(tmpdir(), 'vellum-source-map-digest-'));
    try {
        const projectRoot = join(directory, 'consumer');
        const mapPath = join(projectRoot, 'build/app.js.map');
        const source = join(directory, 'ui', 'preset_strip.mjs');
        const sourcePath = relative(dirname(mapPath), source);
        const first = externalMap({ projectRoot, mapPath, sources: [sourcePath] });
        const second = externalMap({
            projectRoot,
            mapPath,
            sources: [sourcePath],
            sourceContent: 'export const value = 2;\n',
        });
        const digest = (value) => createHash('sha256')
            .update(JSON.stringify(value)).digest('hex');
        assert.notEqual(digest(first), digest(second));
    } finally {
        rmSync(directory, { recursive: true, force: true });
    }
});

test('the imported-design virtual source stays stable at every output depth', () => {
    const directory = mkdtempSync(join(tmpdir(), 'vellum-source-map-virtual-'));
    try {
        const projectRoot = join(directory, 'consumer');
        const entry = join(projectRoot, 'src/main.tsx');
        const design = join(projectRoot, 'generated/main.materialized.json');
        const bindings = join(projectRoot, 'generated/main.bindings.json');
        const script = resolve(packageRoot, 'scripts/build-project.mjs');
        mkdirSync(dirname(entry), { recursive: true });
        mkdirSync(dirname(design), { recursive: true });
        writeFileSync(join(projectRoot, 'app.toml'), '[app]\nentry = "src/main.tsx"\n');
        writeFileSync(entry, [
            "import { Design, mount } from '@vellum/ui';",
            "import { importedDesign } from '@vellum/imported';",
            'mount(() => Design({ document: importedDesign }));',
            '',
        ].join('\n'));
        writeFileSync(design, JSON.stringify({
            source: { key: 'main', revision: 'virtual-map' },
            root: { id: 'main/root', kind: 'view', properties: {}, children: [] },
        }));
        writeFileSync(bindings, '{}');

        const outputs = ['build/app.js', 'deep/nested/build/app.js'].map((path) => {
            const output = join(projectRoot, path);
            const built = spawnSync(process.execPath, [script, entry, output, design], {
                cwd: projectRoot,
                encoding: 'utf8',
            });
            assert.equal(built.status, 0, built.stderr);
            return {
                bundle: readFileSync(output),
                map: readFileSync(`${output}.map`, 'utf8'),
            };
        });
        const virtualSource = 'vellum://external/vellum-imported%3A%40vellum%2Fimported';
        for (const output of outputs) assert.equal(output.map.includes(virtualSource), true);
        assert.equal(outputs[0].map, outputs[1].map);
        assert.equal(
            createHash('sha256').update(outputs[0].bundle).digest('hex'),
            createHash('sha256').update(outputs[1].bundle).digest('hex'),
        );
    } finally {
        rmSync(directory, { recursive: true, force: true });
    }
});

test('blanking SDK install-path comments preserves generated line geometry', () => {
    const posix = '// ../lib/vellum-installs/0.1.0-test-abc/ui/src/runtime.js';
    const windows = '// ..\\lib\\vellum-installs\\0.1.0-test-abc\\ui\\src\\design.js';
    const sourceCheckout = '// ../vellum-source-v0213/packages/vellum-ui/src/services.js';
    const bundle = [
        posix,
        'var runtime = 1;',
        windows,
        'var design = 2;',
        sourceCheckout,
        'var service = 3;',
        '// src/App.tsx',
        '// an authored comment mentioning vellum-installs in prose',
        'export { runtime, design };',
        '',
    ].join('\n');

    const blanked = blankSdkInstallPathComments(bundle);
    const before = bundle.split('\n');
    const after = blanked.split('\n');

    assert.equal(after.length, before.length);
    assert.equal(blanked.includes('vellum-installs/0.1.0-test-abc'), false);
    assert.equal(blanked.includes('vellum-installs\\0.1.0-test-abc'), false);
    assert.equal(blanked.includes('packages/vellum-ui/src/services.js'), false);
    assert.equal(after[0], '');
    assert.equal(after[2], '');
    assert.equal(after[4], '');
    for (const index of [1, 3, 5, 6, 7, 8, 9]) {
        assert.equal(after[index], before[index]);
    }
});

test('blanking SDK install-path comments keeps CRLF bundles line-aligned', () => {
    const bundle = [
        '// ../lib/vellum-installs/0.1.0-test-abc/ui/src/runtime.js',
        'var runtime = 1;',
        '',
    ].join('\r\n');

    const blanked = blankSdkInstallPathComments(bundle);

    assert.equal(blanked, ['', 'var runtime = 1;', ''].join('\r\n'));
});

test('finalizing a bundle blanks SDK install-path comments in the written output', async () => {
    const directory = mkdtempSync(join(tmpdir(), 'vellum-source-map-relocatable-'));
    try {
        const bundlePath = join(directory, 'app.js');
        writeFileSync(bundlePath, [
            '// ../lib/vellum-installs/0.1.0-test-abc/ui/src/runtime.js',
            'var runtime = 1;',
            '// src/App.tsx',
            'var app = runtime;',
            '//# sourceMappingURL=app.js.map',
            '',
        ].join('\n'));
        writeFileSync(`${bundlePath}.map`, JSON.stringify({
            version: 3,
            sources: ['src/App.tsx'],
            sourcesContent: ['export const app = 1;\n'],
            names: [],
            mappings: 'AAAA',
        }));

        await finalizeBundleSourceMap({ bundlePath, projectRoot: directory, packageRoot });

        const written = readFileSync(bundlePath, 'utf8');
        assert.equal(written.includes('vellum-installs'), false);
        assert.deepEqual(written.split('\n').slice(0, 4), [
            '',
            'var runtime = 1;',
            '// src/App.tsx',
            'var app = runtime;',
        ]);
    } finally {
        rmSync(directory, { recursive: true, force: true });
    }
});

test('blanking covers indented labels and every line separator', () => {
    // iife wraps the bundle, so esbuild indents its file labels.
    const indented = '  // ../lib/vellum-installs/0.1.0-test-abc/ui/src/runtime.js';
    const bundle = [indented, '  var runtime = 1;', ''].join('\n');
    const blanked = blankSdkInstallPathComments(bundle);
    assert.equal(blanked, ['  ', '  var runtime = 1;', ''].join('\n'));
    assert.equal(blanked.split('\n').length, bundle.split('\n').length);

    // A greedy run past U+2028 would swallow the code after it.
    for (const separator of [' ', ' ']) {
        const exotic = [
            'var a = 1;',
            '// /x/vellum-installs/y/z.js',
            'var b = 2;',
        ].join(separator);
        const result = blankSdkInstallPathComments(exotic);
        assert.ok(result.includes('var b = 2;'), `lost code after ${escape(separator)}`);
        assert.equal(result.includes('vellum-installs'), false);
    }
});

for (const format of ['iife', 'esm']) {
    test(`a real ${format} bundle built from an install prefix names no install path`, () => {
        const prefix = mkdtempSync(join(tmpdir(), 'vellum-installed-sdk-'));
        let fixture;
        try {
            const installed = join(prefix, 'lib/vellum-installs/0.1.0-test-abc/ui');
            mkdirSync(dirname(installed), { recursive: true });
            cpSync(packageRoot, installed, { recursive: true });

            fixture = prepareFixture();
            const extension = format === 'esm' ? 'mjs' : 'js';
            const output = join(fixture, `build/installed.${extension}`);
            const built = spawnSync(
                process.execPath,
                [join(installed, 'scripts/build-project.mjs'),
                    join(fixture, 'src/App.tsx'), output],
                {
                    cwd: fixture,
                    encoding: 'utf8',
                    env: { ...process.env, VELLUM_BUILD_FORMAT: format },
                },
            );
            assert.equal(built.status, 0, built.stderr);

            for (const artifact of [output, `${output}.map`]) {
                const text = readFileSync(artifact, 'utf8');
                assert.equal(
                    text.includes('vellum-installs'), false,
                    `${artifact} leaked the SDK install path`,
                );
                assert.equal(text.includes(prefix), false, `${artifact} leaked ${prefix}`);
            }
        } finally {
            rmSync(prefix, { recursive: true, force: true });
            if (fixture) removeFixture(fixture);
        }
    });
}

for (const format of ['iife', 'esm']) {
    test(`a real ${format} bundle is stable when the SDK source checkout moves`, () => {
        const directory = mkdtempSync(join(tmpdir(), 'vellum-sdk-source-relocation-'));
        let fixture;
        try {
            const checkouts = ['sdk-a', 'sdk-b'].map((name) => {
                const destination = join(directory, name, 'packages/vellum-ui');
                mkdirSync(dirname(destination), { recursive: true });
                cpSync(packageRoot, destination, { recursive: true });
                return destination;
            });
            fixture = prepareFixture();
            const extension = format === 'esm' ? 'mjs' : 'js';
            const outputs = checkouts.map((checkout, index) => {
                const output = join(fixture, `sdk-output-${index}/app.${extension}`);
                const built = spawnSync(
                    process.execPath,
                    [join(checkout, 'scripts/build-project.mjs'),
                        join(fixture, 'src/App.tsx'), output],
                    {
                        cwd: fixture,
                        encoding: 'utf8',
                        env: { ...process.env, VELLUM_BUILD_FORMAT: format },
                    },
                );
                assert.equal(built.status, 0, built.stderr);
                return {
                    bundle: readFileSync(output),
                    map: readFileSync(`${output}.map`, 'utf8'),
                };
            });
            assert.deepEqual(outputs[0].bundle, outputs[1].bundle);
            assert.deepEqual(outputs[0].map, outputs[1].map);
            for (const output of outputs) {
                assert.equal(output.bundle.includes('sdk-a/packages/vellum-ui'), false);
                assert.equal(output.bundle.includes('sdk-b/packages/vellum-ui'), false);
                assert.equal(output.map.includes('sdk-a/packages/vellum-ui'), false);
                assert.equal(output.map.includes('sdk-b/packages/vellum-ui'), false);
            }
        } finally {
            rmSync(directory, { recursive: true, force: true });
            if (fixture) removeFixture(fixture);
        }
    });
}
