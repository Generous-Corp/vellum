import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { generateSwiftUITheme } from '../src/generate-swiftui-theme.js';
import { normalizeImport } from '../src/index.js';

function document(entries) {
    return normalizeImport({
        source: {
            key: 'panel', adapter: 'fixture', adapterVersion: '1', formatVersion: '1', revision: 'a',
        },
        root: { kind: 'view', sourceId: 'root', children: [] },
        tokens: Object.fromEntries(entries.map(([name, type, value]) => [name, {
            $type: type,
            $value: value,
        }])),
    });
}

const PANEL_TOKENS = [
    ['color.bg', 'color', '#ffffff'],
    ['color.bg.dark', 'color', '#000000'],
    ['accent', 'color', '#ff8800'],
    ['spacing.sm', 'dimension', 4],
    ['font.body', 'string', 'Inter'],
    ['default', 'color', '#123456'],
    ['foo.bar', 'color', '#111111'],
    ['foo-bar', 'color', '#222222'],
    ['switch', 'dimension', 2],
    ['switch.dark', 'dimension', 3],
    ['class', 'string', 'regular'],
    ['class.dark', 'string', 'bold'],
];

test('emits dynamic colors, dimensions, and strings in a deterministic Swift theme', () => {
    const source = generateSwiftUITheme(document(PANEL_TOKENS));
    assert.equal(source, generateSwiftUITheme(document([...PANEL_TOKENS].reverse())));
    assert.match(source, /^public enum PulpTheme \{$/m);
    assert.match(source, /private static func dynamicColor\(light: Color, dark: Color\) -> Color/);
    assert.match(source, /traits.userInterfaceStyle == \.dark \? UIColor\(dark\) : UIColor\(light\)/);
    assert.match(source, /appearance.bestMatch\(from: \[\.darkAqua, \.aqua\]\) == \.darkAqua/);
    assert.match(source, /public static let colorBg: Color = dynamicColor\(\n *light: Color\(\.sRGB, red: 1, green: 1, blue: 1, opacity: 1\),\n *dark: Color\(\.sRGB, red: 0, green: 0, blue: 0, opacity: 1\)\)/);
    assert.match(source, /public static let accent: Color = Color\(\.sRGB, red: 1, green: 0\.533333, blue: 0, opacity: 1\)/);
    assert.match(source, /public static let spacingSm: CGFloat = 4/);
    assert.match(source, /public static let fontBody: String = "Inter"/);
    assert.match(source, /public static let `default`: Color =/);
    assert.match(source, /public static let fooBar: Color = .*red: 0\.133333/);
    assert.match(source, /public static let fooBar2: Color = .*red: 0\.0666667/);
    assert.match(source, /public static let `switch`: CGFloat = 2/);
    assert.match(source, /public static let switchDark: CGFloat = 3/);
    assert.match(source, /public static let `class`: String = "regular"/);
    assert.match(source, /public static let classDark: String = "bold"/);
});

test('sanitizes theme names and supports omitting the theme or comments', () => {
    const ir = document(PANEL_TOKENS);
    for (const [name, expected] of [['my-theme', 'MyTheme'], ['Type', '`Type`'], ['--', 'PulpTheme']]) {
        const source = generateSwiftUITheme(ir, { themeTypeName: name, includeComments: false });
        assert.ok(source.includes(`public enum ${expected} {\n`));
        assert.doesNotMatch(source, /\/\//);
    }
    assert.equal(generateSwiftUITheme(ir, { emitTheme: false }), '');
    assert.doesNotMatch(generateSwiftUITheme(document([])), /dynamicColor/);
});

test('lowers RGB, alpha, short hex, and dark-only tokens', () => {
    const source = generateSwiftUITheme(document([
        ['rgb', 'color', 'rgb(255, 128, 0)'],
        ['rgba', 'color', 'rgba( 255, 128, 0, 0.5 )'],
        ['solo.dark', 'color', '#1234'],
        ['spacing.dark', 'dimension', { unit: 'px', value: 7 }],
        ['font.dark', 'string', 'Inter'],
        ['unknown', 'color', 'red'],
        ['malformed', 'color', 'rgb(1px, 0, 0)'],
    ]));
    assert.match(source, /let rgb: Color = Color\(\.sRGB, red: 1, green: 0\.501961, blue: 0, opacity: 1\)/);
    assert.match(source, /let rgba: Color = Color\(\.sRGB, red: 1, green: 0\.501961, blue: 0, opacity: 0\.501961\)/);
    assert.match(source, /let solo: Color = Color\(\.sRGB, red: 0\.0666667, green: 0\.133333, blue: 0\.2, opacity: 0\.266667\)/);
    assert.match(source, /let spacingDark: CGFloat = 7/);
    assert.match(source, /let fontDark: String = "Inter"/);
    assert.doesNotMatch(source, /let (unknown|malformed)|dynamicColor|soloDark/);
});

test('reserves companion names across token types and escapes Swift strings', () => {
    const source = generateSwiftUITheme(document([
        ...PANEL_TOKENS,
        ['accent-dark', 'dimension', 9],
        ['lengthDark', 'color', '#fff'],
        ['length', 'dimension', 8],
        ['length.dark', 'dimension', 9],
        ['color.bgDark', 'string', 'paired'],
        ['dynamic-color', 'string', 'reserved'],
        ['mac.dark', 'color', '#fff'],
        ['mac', 'color', '#111'],
        ['evil.string', 'string', 'a\x1bb\x07c\x7f\0\r\n\t"\\(injection) é'],
    ]));
    assert.match(source, /let accentDark2: CGFloat = 9/);
    assert.match(source, /let length2: CGFloat = 8/);
    assert.match(source, /let length2Dark: CGFloat = 9/);
    assert.match(source, /let colorBgDark2: String = "paired"/);
    assert.match(source, /let dynamicColor2: String = "reserved"/);
    assert.ok(source.includes(String.raw`"a\u{1b}b\u{7}c\u{7f}\0\r\n\t\"\\(injection) é"`));
});

test('resolves canonical references and rejects missing references and unsupported dimensions', () => {
    const source = generateSwiftUITheme(document([
        ['base', 'color', '#fff'],
        ['alias', 'color', '{base}'],
    ]));
    assert.match(source, /let alias: Color = Color\(\.sRGB, red: 1, green: 1, blue: 1, opacity: 1\)/);
    assert.throws(() => generateSwiftUITheme(document([['alias', 'color', '{missing}']])), /panel\.missing/);
    assert.throws(
        () => generateSwiftUITheme(document([['space', 'dimension', { unit: 'em', value: 4 }]])),
        /Invalid Swift theme dimension token/,
    );
});

test('generated SwiftUI themes type-check together with the macOS SDK', {
    skip: process.platform !== 'darwin' && 'SwiftUI SDK requires macOS',
}, () => {
    const directory = mkdtempSync(join(tmpdir(), 'vellum-swiftui-theme-'));
    try {
        const first = join(directory, 'PanelTheme.swift');
        const second = join(directory, 'AlternateTheme.swift');
        const ir = document([...PANEL_TOKENS, ['evil.string', 'string', 'a\x1bb\x07c\x7f']]);
        writeFileSync(first, generateSwiftUITheme(ir));
        writeFileSync(second, generateSwiftUITheme(ir, { themeTypeName: 'my-theme' }));
        execFileSync('/usr/bin/swiftc', [
            '-typecheck', '-module-cache-path', join(directory, 'module-cache'), first, second,
        ], { encoding: 'utf8', timeout: 120_000, stdio: 'pipe' });
    } finally {
        rmSync(directory, { recursive: true });
    }
});
