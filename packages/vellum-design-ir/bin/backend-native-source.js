import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { normalizeImport } from '../src/index.js';
import { fail } from './backend-protocol.js';

const adapterName = process.platform === 'win32' ? 'vellum-source-adapter.exe' : 'vellum-source-adapter';
const adapter = fileURLToPath(new URL(`../../sdk/bin/${adapterName}`, import.meta.url));
const paintFields = [
    'backgroundColor', 'borderRadius', 'borderTopLeftRadius', 'borderTopRightRadius',
    'borderBottomRightRadius', 'borderBottomLeftRadius', 'borderTopWidth', 'borderRightWidth',
    'borderBottomWidth', 'borderLeftWidth', 'borderTopColor', 'borderRightColor',
    'borderBottomColor', 'borderLeftColor',
];
const textFields = [
    'color', 'fontFamily', 'fontSize', 'fontWeight', 'fontStyle', 'letterSpacing',
    'textAlign', 'verticalAlign',
];

export const nativeSourceTypes = new Set(['pencil', 'designmd', 'v0', 'stitch']);
const sourceLabels = { pencil: 'Pencil', v0: 'v0', stitch: 'Stitch' };

export function decodeNativeSource(bytes, { sourceKey, sourceHash, sourceType }) {
    const input = sourceType === 'pencil' ? pencilPayload(bytes) : bytes;
    const process = spawnSync(adapter, [sourceType], {
        input, encoding: 'utf8', timeout: 60_000, maxBuffer: 128 * 1024 * 1024,
    });
    if (process.error?.code === 'ENOENT') {
        fail('capability_unavailable', `${sourceType} imports require the native SDK source adapter`, { exitCode: 4 });
    }
    if (process.error || process.status !== 0) {
        fail(`invalid_${sourceType}`, `${sourceType} source adapter failed to complete`);
    }
    const [report, ir] = JSON.parse(process.stdout);
    const diagnostics = report.diagnostics
        .filter(({ code }) => sourceType !== 'designmd' || !code.startsWith('ir.'))
        .map(({ code, severity, message, ir_path }) => ({ code, severity, message, path: ir_path || '$' }));
    const toBackend = ({ severity, ...diagnostic }) => ({ ...diagnostic, level: severity });
    if (!ir || diagnostics.some(({ severity, code }) =>
        severity === 'error' || code === 'designmd.broken-ref' ||
        (sourceType === 'v0' && code === 'ir.fallback-used'))) {
        fail(`invalid_${sourceType}`, `${sourceType} source has invalid content`, {
            diagnostics: diagnostics.map(toBackend),
        });
    }
    const document = normalizeImport({
        source: {
            key: sourceKey,
            adapter: sourceType,
            adapterVersion: ir.source_version || '1',
            formatVersion: String(ir.version),
            revision: `${sourceType}-${sourceHash.slice(7)}`,
            snapshotHash: sourceHash,
        },
        root: irNode(ir.root, '$.root', diagnostics, sourceType),
        tokens: irTokens(ir.tokens, sourceType),
        diagnostics,
    });
    return { backendDiagnostics: diagnostics.map(toBackend), document };
}

function pencilPayload(bytes) {
    let document;
    try {
        document = JSON.parse(bytes.toString('utf8'));
    } catch {
        fail('invalid_pencil', 'Pencil source must contain valid JSON');
    }
    if (!document || typeof document !== 'object' || Array.isArray(document) ||
        (typeof document.type !== 'string' && !Array.isArray(document.children))) {
        fail('invalid_pencil', 'Pencil source must contain a node or document children');
    }
    const stack = [{ value: document, depth: 0 }];
    while (stack.length > 0) {
        const { value, depth } = stack.pop();
        if (depth > 256) fail('invalid_pencil', 'Pencil source exceeds the JSON nesting limit');
        if (value && typeof value === 'object') {
            for (const child of Object.values(value)) stack.push({ value: child, depth: depth + 1 });
        }
    }
    return JSON.stringify(document);
}

function fields(source, keys) {
    return Object.fromEntries(keys.filter((key) => source[key] !== undefined)
        .map((key) => [key, source[key]]));
}

function irNode(node, path, diagnostics, sourceType) {
    const style = node.style ?? {};
    const layout = { ...node.layout, ...fields(style, ['width', 'height']) };
    if (style.left !== undefined) layout.x = style.left;
    if (style.top !== undefined) layout.y = style.top;
    const kind = node.type === 'label' ? 'text' : node.type;
    const supported = ['text', 'button', 'frame', 'rectangle', 'rect', 'group'].includes(kind);
    if (!supported) {
        diagnostics.push({
            code: `${sourceType}.unsupported-node`, severity: 'warning', path,
            message: `${sourceLabels[sourceType]} node '${kind}' has no retained component mapping`,
        });
    }
    const paint = fields(style, paintFields);
    const text = fields(style, textFields);
    return {
        kind: kind === 'text' || kind === 'button' ? kind : 'view',
        name: node.name,
        sourceId: node.source_node_id,
        text: node.content,
        properties: { layout, paint, text },
        extensions: { native: {
            type: node.type,
            style,
            ...((sourceType === 'v0' || sourceType === 'stitch') && node.attributes
                ? { attributes: node.attributes } : {}),
        } },
        children: (node.children ?? []).map((child, index) =>
            irNode(child, `${path}.children[${index}]`, diagnostics, sourceType)),
    };
}

function irTokens(tokens, sourceType) {
    const entries = [];
    const typography = new Map();
    for (const [group, type] of [['colors', 'color'], ['dimensions', 'dimension'], ['strings', 'string']]) {
        for (const [name, value] of Object.entries(tokens?.[group] ?? {})) {
            let tokenValue = type === 'dimension' ? { value, unit: 'px' } : value;
            if (sourceType === 'designmd' && typeof tokenValue === 'string') {
                tokenValue = tokenValue.replace(/^\{colors\.([^{}]+)\}$/, '{$1}');
                const field = /^(typography\.[^.]+)\.([^.]+)$/.exec(name);
                if (field) {
                    const [, family, property] = field;
                    if (!typography.has(family)) typography.set(family, []);
                    typography.get(family).push([property, tokenValue]);
                }
            }
            entries.push([name, { $type: type, $value: tokenValue }]);
        }
    }
    for (const [name, fields] of typography) {
        entries.push([name, { $type: 'typography', $value: Object.fromEntries(fields) }]);
    }
    return Object.fromEntries(entries);
}
