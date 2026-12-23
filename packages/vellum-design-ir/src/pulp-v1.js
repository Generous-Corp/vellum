import { normalizeImport } from './normalize.js';

const SOURCE_NAMES = new Set([
    'figma', 'stitch', 'v0', 'pencil', 'claude', 'designmd', 'jsx',
    'figma_plugin', 'html', 'preconverted_svg',
]);

function object(value, path) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) {
        throw new TypeError(`${path} must be an object`);
    }
    return value;
}

function string(value, path, fallback = '') {
    if (value === undefined || value === null) return fallback;
    if (typeof value !== 'string') throw new TypeError(`${path} must be a string`);
    return value;
}

function sourceKey(value) {
    const key = string(value, 'source.key', 'pulp');
    if (!/^[a-z][a-z0-9-]{0,62}$/.test(key)) {
        throw new TypeError('source.key must start with a lowercase letter and contain only lowercase letters, digits, and hyphens');
    }
    return key;
}

function importTimestamp(value) {
    if (value === undefined) return undefined;
    const pattern = /^(\d{4}-\d{2}-\d{2})T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/;
    const match = typeof value === 'string' && pattern.exec(value);
    const date = match && new Date(match[1]);
    if (!date || !Number.isFinite(date.getTime()) || date.toISOString().slice(0, 10) !== match[1]) {
        throw new TypeError('imported_at must be an ISO timestamp with a time zone');
    }
    return value;
}

function nodeKind(type) {
    const value = string(type, 'node.type', 'frame').toLowerCase();
    return ({ frame: 'view', group: 'view', text: 'text', image: 'image', button: 'button',
        input: 'text-editor', slider: 'slider', scroll: 'scroll-view' })[value] ?? value;
}

function normalizeHash(value) {
    if (typeof value !== 'string') return undefined;
    const hash = value.startsWith('sha256:') ? value : (/^[0-9a-f]{64}$/i.test(value) ? `sha256:${value}` : undefined);
    return hash;
}

function mapDiagnostic(value, index) {
    const diagnostic = object(value, `diagnostics[${index}]`);
    return {
        code: string(diagnostic.code, `diagnostics[${index}].code`, 'pulp-diagnostic'),
        message: string(diagnostic.message, `diagnostics[${index}].message`, 'Pulp import diagnostic'),
        path: string(diagnostic.path, `diagnostics[${index}].path`, '$'),
        severity: diagnostic.severity === 'info' || diagnostic.severity === 'error' ? diagnostic.severity : 'warning',
        disposition: diagnostic.kind === 'unsupported_property' || diagnostic.kind === 'unsupported_node'
            ? 'unsupported' : 'extension',
        ...(diagnostic.property === undefined ? {} : { property: diagnostic.property }),
    };
}

function mapNode(value, path) {
    const node = object(value, path);
    const properties = {};
    if (node.style !== undefined) properties.paint = node.style;
    if (node.layout !== undefined) properties.layout = node.layout;
    if (node.attributes !== undefined) properties.attributes = node.attributes;
    if (typeof node.type === 'string' && node.type.toLowerCase() === 'input') {
        properties.pulpSourceType = 'input';
    }
    const anchor = node.stable_anchor_id ?? node.stableAnchorId;
    if (anchor !== undefined && node.source_node_id !== undefined) {
        // Provider identity takes precedence during normalization.
        properties.stableAnchorId = string(anchor, `${path}.stable_anchor_id`);
    }
    const widget = node.audioWidget ?? node.audio_widget;
    const audioType = widget === 'none' ? undefined : widget;
    const label = node.label ?? node.audio_label;
    const min = node.min ?? node.audio_min;
    const max = node.max ?? node.audio_max;
    const initial = node.default ?? node.audio_default;
    if ([audioType, label, min, max, initial].some((value) => value !== undefined)) {
        properties.audioWidget = {
            ...(audioType === undefined ? {} : { type: audioType }),
            ...(label === undefined ? {} : { label }),
            ...(min === undefined ? {} : { min }),
            ...(max === undefined ? {} : { max }),
            ...(initial === undefined ? {} : { default: initial }),
        };
    }
    for (const field of ['render_mode', 'svg_asset_id', 'capture_asset_id', 'interactive_elements']) {
        if (node[field] !== undefined) properties[field] = node[field];
    }
    if (node.children !== undefined && !Array.isArray(node.children)) {
        throw new TypeError(`${path}.children must be an array`);
    }
    const result = {
        kind: nodeKind(node.type),
        name: string(node.name, `${path}.name`, ''),
        properties,
        children: (node.children ?? []).map((child, index) => mapNode(child, `${path}.children[${index}]`)),
    };
    if (node.text_content !== undefined) result.text = string(node.text_content, `${path}.text_content`);
    if (node.source_node_id !== undefined) result.sourceId = string(node.source_node_id, `${path}.source_node_id`);
    if (anchor !== undefined) result.semanticId = string(anchor, `${path}.stable_anchor_id`);
    if (node.meta?.role !== undefined) result.role = string(node.meta.role, `${path}.meta.role`);
    if (node.provenance !== undefined) result.extensions = { 'dev.pulp.provenance.v1': node.provenance };
    if (node.raw_source !== undefined) {
        result.extensions = { ...(result.extensions ?? {}), 'dev.pulp.raw-source.v1': node.raw_source };
    }
    if (node.confidence !== undefined) {
        result.extensions = { ...(result.extensions ?? {}), 'dev.pulp.confidence.v1': node.confidence };
    }
    return result;
}

function mapAssets(value) {
    const assets = value?.assets ?? value?.asset_manifest?.assets ?? value?.assetManifest?.assets ?? [];
    if (!Array.isArray(assets)) throw new TypeError('asset manifest assets must be an array');
    return assets.map((asset, index) => {
        const item = object(asset, `assets[${index}]`);
        const id = string(item.asset_id ?? item.id, `assets[${index}].asset_id`);
        const output = { id };
        const hash = normalizeHash(item.content_hash ?? item.contentHash);
        if (hash) output.contentHash = hash;
        for (const [target, source] of [['mimeType', 'mime'], ['uri', 'original_uri']]) {
            if (item[source] !== undefined) output[target] = string(item[source], `assets[${index}].${source}`);
        }
        for (const field of ['width', 'height']) if (item[field] !== undefined) output[field] = Number(item[field]);
        if (item.license !== undefined || item.source_url !== undefined) {
            output.provenance = { ...(item.license === undefined ? {} : { license: item.license }),
                ...(item.source_url === undefined ? {} : { sourceUrl: item.source_url }) };
        }
        return output;
    });
}

function mapTokens(value) {
    const tokens = value?.tokens ?? value?.tokens_v1;
    if (!tokens || typeof tokens !== 'object') return undefined;
    const output = {};
    for (const [group, values] of Object.entries(tokens)) {
        if (!values || typeof values !== 'object' || Array.isArray(values)) continue;
        output[group] = {};
        for (const [name, token] of Object.entries(values)) {
            const item = token && typeof token === 'object' && '$value' in token ? token : { $value: token };
            output[group][name] = { ...item };
        }
    }
    return Object.keys(output).length ? output : undefined;
}

/** Convert a Pulp DesignIR v1 JSON document into canonical Vellum DesignIR. */
export function pulpV1ToDesignIR(input, options = {}) {
    const value = object(input, 'Pulp DesignIR');
    if (value.version !== undefined && Number(value.version) !== 1) {
        throw new TypeError(`Pulp DesignIR version must be 1, got ${value.version}`);
    }
    const key = sourceKey(options.sourceKey ?? value.sourceKey ?? value.source_key ?? 'pulp');
    const sourceName = string(value.source, 'source', 'figma');
    const formatVersion = string(value.formatVersion ?? value.format_version, 'formatVersion', 'pulp-design-ir-v1');
    const adapterVersion = string(value.sourceVersion ?? value.source_version, 'sourceVersion', '1');
    const revision = string(value.revision ?? value.source_file ?? value.sourceFile, 'revision', 'pulp-v1');
    const source = {
        key,
        namespace: key,
        adapter: string(value.sourceAdapter ?? value.source_adapter, 'sourceAdapter', 'pulp-v1'),
        adapterVersion,
        formatVersion,
        revision,
        ...(value.source_uri === undefined ? {} : { sourceUri: String(value.source_uri) }),
        provenance: {
            source: SOURCE_NAMES.has(sourceName) ? sourceName : 'unknown',
            importedAt: importTimestamp(value.imported_at ?? value.importedAt ?? undefined),
        },
    };
    const diagnostics = Array.isArray(value.diagnostics)
        ? value.diagnostics.map(mapDiagnostic) : [];
    const root = value.root ?? value;
    const tokens = mapTokens(value);
    return normalizeImport({ source, root: mapNode(root, '$.root'), tokens,
        assets: mapAssets(value), diagnostics }, options);
}

export const adaptPulpV1 = pulpV1ToDesignIR;
