import { spawnSync } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { basename, join, resolve } from 'node:path';

import { resolveTokenLayers } from './tokens.js';

function toEmitterNode(node, assets) {
    if (!node || typeof node !== 'object' || Array.isArray(node)) {
        throw new TypeError('Expected a DesignIR node');
    }
    const { properties = {}, children = [], ...fields } = node;
    const { layout, paint, style, text, image, vector, path, audio, ...other } = properties;
    const source = assets.get(image?.source);
    const geometry = path ?? vector;
    return {
        ...other,
        ...fields,
        type: fields.type ?? (fields.kind === 'view' ? 'frame' : fields.kind),
        stable_anchor_id: fields.stable_anchor_id ?? fields.id,
        content: fields.content ?? fields.text ?? text?.content,
        layout: { ...layout, ...fields.layout },
        style: {
            width: layout?.width,
            height: layout?.height,
            ...paint,
            ...text,
            ...style,
            object_fit: image?.objectFit ?? image?.fit,
            ...fields.style,
        },
        path_data: fields.path_data ?? geometry?.d ?? geometry?.pathData,
        fillRule: fields.fillRule ?? geometry?.fillRule,
        asset_ref: fields.asset_ref ?? image?.assetId ?? source?.id,
        src: fields.src ?? image?.uri ?? source?.uri,
        audioWidget: fields.audioWidget ?? other.audioWidget ?? audio?.kind ?? other.widget,
        min: fields.min ?? audio?.min,
        max: fields.max ?? audio?.max,
        default: fields.default ?? other.audioDefault ?? audio?.default ?? fields.audio_default,
        attributes: {
            pulpRouteId: other.pulpRouteId ?? other.audioRouteId ?? fields.audio_route,
            ...fields.attributes,
        },
        children: children.map((child) => toEmitterNode(child, assets)),
    };
}

function toEmitterDocument(document) {
    if (document.version !== undefined && document.root.type !== undefined) return document;
    const assets = document.assets ?? [];
    const bySource = new Map(assets.flatMap((asset) =>
        [asset.id, asset.contentHash, asset.uri].filter(Boolean).map((key) => [key, asset])));
    const tokens = { colors: {}, dimensions: {}, strings: {} };
    const { source = {}, root } = document;
    const { primitive } = resolveTokenLayers({ tokens: document.tokens ?? {} });
    for (const [name, value] of Object.entries(primitive)) {
        const type = document.tokens[name].$type;
        if (typeof value === 'number') tokens.dimensions[name] = value;
        else if (type === 'color' && typeof value === 'string') tokens.colors[name] = value;
        else if (typeof value === 'string') tokens.strings[name] = value;
        else if (value?.unit === 'px' && Number.isFinite(value.value)) tokens.dimensions[name] = value.value;
    }
    return {
        version: 1,
        source: source.adapter,
        root: toEmitterNode(root, bySource),
        tokens,
        assetManifest: {
            assets: assets.map((asset) => ({
                asset_id: asset.id,
                original_uri: asset.uri,
                local_path: asset.localPath,
                content_hash: asset.contentHash,
                mime: asset.mimeType,
                width: asset.width,
                height: asset.height,
            })),
        },
    };
}

function emittedFiles(result) {
    if (result.error) throw result.error;
    let report;
    try {
        report = JSON.parse(result.stdout);
    } catch (error) {
        throw new Error('The baked C++ emitter did not return a JSON report', { cause: error });
    }
    if (result.status !== 0 || report?.ok !== true || report.status !== 'dry_run') {
        throw new Error(report?.message || 'The baked C++ emitter failed');
    }
    if (!Array.isArray(report.files)) throw new Error('The baked C++ emitter report has no file list');
    const contentFor = (role) => {
        const matches = report.files.filter((file) => file?.role === role);
        const content = matches[0]?.content;
        if (matches.length !== 1 || typeof content !== 'string' || !content.length) {
            throw new Error(`The baked C++ emitter did not return exactly one ${role} file`);
        }
        return content;
    };
    const header = contentFor('cpp.header');
    const source = contentFor('cpp.source');
    const bindingManifest = contentFor('cpp.binding_manifest');
    return { header, source, bindingManifest };
}

/** Lower a DesignIR document with the Vellum SDK's baked C++ emitter. */
export function generateBakedCpp(document, options = {}) {
    if (!document || typeof document.root !== 'object' || !document.root || Array.isArray(document.root)) {
        throw new TypeError('DesignIR document with root is required');
    }
    const filename = options.headerFilename ?? 'imported_ui.hpp';
    if (typeof filename !== 'string' || basename(filename) !== filename || !/^[\w.-]+\.h(?:h|pp)?$/.test(filename)) {
        throw new TypeError('headerFilename must be a C++ header basename');
    }
    const emitter = process.env.VELLUM_DESIGN_EMIT || (process.env.VELLUM_SDK_ROOT &&
        join(process.env.VELLUM_SDK_ROOT, 'sdk', 'bin',
            process.platform === 'win32' ? 'vellum-design-emit.exe' : 'vellum-design-emit'));
    if (!emitter) throw new Error('Set VELLUM_SDK_ROOT or VELLUM_DESIGN_EMIT to use baked C++ emission');

    const input = JSON.stringify(toEmitterDocument(document));
    const directory = mkdtempSync(join(tmpdir(), 'vellum-baked-cpp-'));
    try {
        const inputPath = join(directory, 'design.json');
        writeFileSync(inputPath, input);
        const args = [
            '--source-type', 'design-ir', '--input', inputPath, '--emit', 'cpp',
            '--output', join(directory, filename), '--dry-run', '--json',
        ];
        if (options.functionName) args.push('--cpp-function', options.functionName);
        const namespace = options.namespaceName ?? options.namespace;
        if (namespace) args.push('--cpp-namespace', namespace);
        if (options.includeComments === false) args.push('--no-comments');
        return emittedFiles(spawnSync(resolve(emitter), args, { encoding: 'utf8', maxBuffer: 32 * 1024 * 1024 }));
    } finally {
        rmSync(directory, { recursive: true, force: true });
    }
}

export const generateCpp = generateBakedCpp;
export const generatePulpCpp = generateBakedCpp;
