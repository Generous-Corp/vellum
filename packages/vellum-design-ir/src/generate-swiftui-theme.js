import { resolveTokenLayers } from './tokens.js';

const SWIFT_KEYWORDS = new Set([
    'associatedtype', 'class', 'deinit', 'enum', 'extension', 'fileprivate', 'func',
    'import', 'init', 'inout', 'internal', 'let', 'open', 'operator', 'private',
    'precedencegroup', 'protocol', 'public', 'rethrows', 'static', 'struct', 'subscript',
    'typealias', 'var', 'break', 'case', 'continue', 'default', 'defer', 'do', 'else',
    'fallthrough', 'for', 'guard', 'if', 'in', 'repeat', 'return', 'switch', 'where',
    'while', 'as', 'catch', 'false', 'is', 'nil', 'super', 'self', 'Self', 'throw',
    'throws', 'true', 'try', 'Any', 'Protocol', 'Type', 'async', 'await', 'actor',
]);

const IMPORTS = `import SwiftUI
#if canImport(UIKit)
import UIKit
#elseif canImport(AppKit)
import AppKit
#endif`;

const DYNAMIC_COLOR = `    private static func dynamicColor(light: Color, dark: Color) -> Color {
#if canImport(UIKit)
        return Color(UIColor { traits in
            traits.userInterfaceStyle == .dark ? UIColor(dark) : UIColor(light)
        })
#elseif canImport(AppKit)
        return Color(NSColor(name: nil) { appearance in
            let isDark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
            return isDark ? NSColor(dark) : NSColor(light)
        })
#else
        return light
#endif
    }`;

const DARK_SUFFIX = '.dark';
const SECTIONS = [
    { type: 'color', heading: 'Colors', swiftType: 'Color', literal: colorLiteral },
    { type: 'dimension', heading: 'Dimensions', swiftType: 'CGFloat', literal: dimensionLiteral },
    { type: 'string', heading: 'Strings', swiftType: 'String', literal: stringLiteral },
];

function camelCase(name, fallback) {
    const parts = name.match(/[a-z0-9]+/gi);
    if (!parts) return fallback;
    const result = parts[0] + parts.slice(1).map(capitalize).join('');
    return /^[0-9]/.test(result) ? `t${result}` : result;
}

function capitalize(name) {
    return name[0].toUpperCase() + name.slice(1);
}

function escapeIdentifier(name) {
    return SWIFT_KEYWORDS.has(name) ? `\`${name}\`` : name;
}

function stringLiteral(value) {
    const escapes = new Map([
        ['\\', '\\\\'], ['"', '\\"'], ['\n', '\\n'], ['\r', '\\r'],
        ['\t', '\\t'], ['\0', '\\0'],
    ]);
    let literal = '"';
    for (const char of value) {
        const scalar = char.codePointAt(0);
        if (escapes.has(char)) {
            literal += escapes.get(char);
        } else if (scalar < 0x20 || scalar === 0x7f) {
            literal += `\\u{${scalar.toString(16)}}`;
        } else if (scalar >= 0xd800 && scalar <= 0xdfff) {
            throw new TypeError('Swift theme strings must contain valid Unicode scalars');
        } else {
            literal += char;
        }
    }
    return literal + '"';
}

function numberLiteral(value) {
    if (!Number.isFinite(value)) return '0';
    if (Object.is(value, -0)) return '-0';
    // The source emitter uses six significant digits and switches to scientific
    // notation outside the default stream format's fixed-point range.
    const [digits, exponent] = value.toExponential(5).split('e');
    const power = Number(exponent);
    const trimZeros = (text) => text.replace(/(\.\d*?)0+$/, '$1').replace(/\.$/, '');
    if (power < -4 || power >= 6) {
        const sign = power < 0 ? '-' : '+';
        const magnitude = String(Math.abs(power)).padStart(2, '0');
        return `${trimZeros(digits)}e${sign}${magnitude}`;
    }
    return trimZeros(value.toFixed(5 - power));
}

function dimensionLiteral(value) {
    return numberLiteral(Math.fround(value));
}

function parseHex(value) {
    if (!/^#(?:[\da-f]{3}|[\da-f]{4}|[\da-f]{6}|[\da-f]{8})$/i.test(value)) return null;
    const digits = value.slice(1);
    if (digits.length < 5) return Array.from(digits, (digit) => Number.parseInt(digit.repeat(2), 16));
    return digits.match(/../g).map((pair) => Number.parseInt(pair, 16));
}

function parseRgb(value) {
    const match = /^rgba?\(([^)]*)\)$/.exec(value.replace(/[\t\n\v\f\r ]/g, '').toLowerCase());
    if (!match) return null;
    const parts = match[1].split(',');
    if (parts.length < 3 || parts.length > 4) return null;
    const values = parts.map((part) => (
        /^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/.test(part) ? Number(part) : NaN
    ));
    if (!values.every(Number.isFinite)) return null;
    const [r, g, b, alpha = 1] = values;
    return [
        ...[r, g, b].map((channel) => Math.round(Math.min(255, Math.max(0, channel)))),
        Math.round(Math.min(1, Math.max(0, alpha)) * 255),
    ];
}

function colorLiteral(value) {
    const channels = parseHex(value) ?? parseRgb(value);
    if (!channels) return null;
    const [r, g, b, a = '1'] = channels.map((channel) => numberLiteral(channel / 255));
    return `Color(.sRGB, red: ${r}, green: ${g}, blue: ${b}, opacity: ${a})`;
}

function collectSections(tokens) {
    const { primitive, diagnostics } = resolveTokenLayers({ tokens });
    if (diagnostics.length) throw new TypeError(diagnostics[0].message);
    const sections = new Map(SECTIONS.map(({ type }) => [type, { light: new Map(), dark: new Map() }]));
    for (const [key, token] of Object.entries(tokens)) {
        const type = token.$type === 'number' ? 'dimension' : token.$type;
        const section = sections.get(type);
        if (!section) continue;
        let value = primitive[key];
        if (type === 'dimension' && value && typeof value === 'object' && value.unit === 'px') {
            value = value.value;
        }
        const name = token.sourcePath;
        if (typeof name !== 'string' || !name || typeof value !== (type === 'dimension' ? 'number' : 'string')) {
            throw new TypeError(`Invalid Swift theme ${type} token: ${key}`);
        }
        const dark = name.length > DARK_SUFFIX.length && name.endsWith(DARK_SUFFIX);
        const partition = dark ? section.dark : section.light;
        const base = dark ? name.slice(0, -DARK_SUFFIX.length) : name;
        if (partition.has(base)) throw new TypeError(`Duplicate Swift theme ${type} token: ${name}`);
        partition.set(base, value);
    }
    return sections;
}

function sortedEntries(map) {
    return [...map].sort(([left], [right]) => Buffer.compare(Buffer.from(left), Buffer.from(right)));
}

function property(name, type, value) {
    return `    public static let ${escapeIdentifier(name)}: ${type} = ${value}`;
}

export function generateSwiftUITheme(document, {
    themeTypeName = 'PulpTheme',
    includeComments = true,
    emitTheme = true,
} = {}) {
    if (!emitTheme) return '';
    const tokens = document.tokens;
    if (!tokens || typeof tokens !== 'object' || Array.isArray(tokens)) {
        throw new TypeError('Swift theme requires a canonical DesignIR token map');
    }
    const sections = collectSections(tokens);
    const colors = sections.get('color');
    const needsDynamic = [...colors.light.keys()].some((name) => colors.dark.has(name));
    const typeName = escapeIdentifier(capitalize(camelCase(themeTypeName, 'PulpTheme')));
    const lines = [IMPORTS, '', `public enum ${typeName} {`];
    if (includeComments) lines.unshift('// Generated SwiftUI theme from DesignIR');
    if (needsDynamic) {
        if (includeComments) lines.push('    /// Resolves light and dark colors for the current appearance.');
        lines.push(DYNAMIC_COLOR, '');
    }

    // Every token type uses the same enum scope. Reserve the companion before
    // emitting the base so a token in another section cannot take its name.
    const taken = new Set(needsDynamic ? ['dynamicColor'] : []);
    function reserve(name, fallback) {
        const base = camelCase(name, fallback);
        let candidate = base;
        for (let index = 2; taken.has(candidate) || taken.has(`${candidate}Dark`); index++) {
            candidate = `${base}${index}`;
        }
        taken.add(candidate);
        taken.add(`${candidate}Dark`);
        return candidate;
    }

    for (const { type, heading, swiftType, literal } of SECTIONS) {
        const { light, dark } = sections.get(type);
        if (includeComments && (light.size || dark.size)) lines.push(`    // ${heading}`);
        for (const [name, value] of sortedEntries(light)) {
            const lightValue = literal(value);
            if (lightValue === null) continue;
            const id = reserve(name, type);
            const darkValue = dark.has(name) ? literal(dark.get(name)) : null;
            if (type === 'color' && darkValue !== null) {
                lines.push(
                    property(id, swiftType, 'dynamicColor('),
                    `        light: ${lightValue},`,
                    `        dark: ${darkValue})`,
                );
            } else {
                lines.push(property(id, swiftType, lightValue));
                if (darkValue !== null) lines.push(property(`${id}Dark`, swiftType, darkValue));
            }
        }
        for (const [name, value] of sortedEntries(dark)) {
            if (light.has(name)) continue;
            const darkValue = literal(value);
            if (darkValue === null) continue;
            const id = reserve(name, type);
            if (includeComments && type === 'color') lines.push('    // Dark-only token');
            lines.push(property(type === 'color' ? id : `${id}Dark`, swiftType, darkValue));
        }
    }
    return [...lines, '}', ''].join('\n');
}
