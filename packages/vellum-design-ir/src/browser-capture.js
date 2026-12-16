import { normalizeImport } from './normalize.js';

export const BROWSER_CAPTURE_ENVELOPE_SCHEMA = 'vellum.browser-capture-envelope.v1';
const MAX_CAPTURE_ID = 128;
const MAX_URL = 4096;
const MAX_DIAGNOSTICS = 256;
const MAX_DEPENDENCIES = 2048;
const SHA256_RE = /^sha256:[0-9a-f]{64}$/;

function text(value, field, maximum) {
    if (typeof value !== 'string' || value.length === 0 || value.length > maximum || value.includes('\0')) {
        throw new TypeError(`${field} must be a bounded non-empty string`);
    }
    return value;
}

function viewport(value) {
    if (!value || typeof value !== 'object' || Array.isArray(value) ||
        !Number.isInteger(value.width) || !Number.isInteger(value.height) ||
        value.width <= 0 || value.width > 16384 || value.height <= 0 || value.height > 16384) {
        throw new TypeError('capture.viewport must contain bounded integer width and height');
    }
    return { width: value.width, height: value.height };
}

function dependencies(value) {
    if (value === undefined) return undefined;
    if (!Array.isArray(value) || value.length > MAX_DEPENDENCIES) {
        throw new TypeError('capture.source.dependencies must be bounded');
    }
    return value.map((item, index) => {
        if (!item || typeof item !== 'object' || Array.isArray(item) ||
            typeof item.path !== 'string' || item.path.length === 0 || item.path.length > 1024 ||
            typeof item.kind !== 'string' || item.kind.length === 0 || item.kind.length > 64 ||
            !Number.isInteger(item.bytes) || item.bytes < 0 || item.bytes > 128 * 1024 * 1024 ||
            typeof item.sha256 !== 'string' || !SHA256_RE.test(item.sha256)) {
            throw new TypeError(`capture.source.dependencies[${index}] is malformed`);
        }
        return { path: item.path, kind: item.kind, bytes: item.bytes, sha256: item.sha256 };
    });
}

/** Validate a browser capture envelope without reading files or using a clock. */
export function validateBrowserCaptureEnvelope(value) {
    if (!value || typeof value !== 'object' || Array.isArray(value) ||
        value.schema !== BROWSER_CAPTURE_ENVELOPE_SCHEMA) {
        throw new TypeError(`capture envelope schema must be ${BROWSER_CAPTURE_ENVELOPE_SCHEMA}`);
    }
    const allowed = new Set(['schema', 'captureId', 'source', 'viewport', 'root', 'assets', 'diagnostics']);
    if (Object.keys(value).some((key) => !allowed.has(key))) throw new TypeError('capture envelope contains unknown fields');
    const source = value.source;
    if (!source || typeof source !== 'object' || Array.isArray(source) ||
        Object.keys(source).some((key) => !new Set([
            'url', 'browser', 'browserVersion', 'plan', 'producer', 'fingerprint',
            'preflightSchema', 'dependencies', 'entry',
        ]).has(key))) {
        throw new TypeError('capture.source is malformed');
    }
    const normalized = {
        schema: BROWSER_CAPTURE_ENVELOPE_SCHEMA,
        captureId: text(value.captureId, 'capture.captureId', MAX_CAPTURE_ID),
        source: {
            url: text(source.url, 'capture.source.url', MAX_URL),
            browser: text(source.browser, 'capture.source.browser', 128),
            browserVersion: text(source.browserVersion, 'capture.source.browserVersion', 128),
        },
        viewport: viewport(value.viewport),
        root: value.root,
        assets: value.assets ?? [],
        diagnostics: value.diagnostics ?? [],
    };
    if (!normalized.root || typeof normalized.root !== 'object' || Array.isArray(normalized.root)) {
        throw new TypeError('capture.root must be an object');
    }
    if (!Array.isArray(normalized.assets) || !Array.isArray(normalized.diagnostics) ||
        normalized.diagnostics.length > MAX_DIAGNOSTICS) {
        throw new TypeError('capture assets and diagnostics must be bounded arrays');
    }
    if (source.plan !== undefined) normalized.source.plan = text(source.plan, 'capture.source.plan', 256);
    for (const field of ['producer', 'fingerprint', 'preflightSchema', 'entry']) {
        if (source[field] !== undefined) normalized.source[field] = text(source[field], `capture.source.${field}`, 256);
    }
    const receipts = dependencies(source.dependencies);
    if (receipts !== undefined) normalized.source.dependencies = receipts;
    return normalized;
}

/** Lower a validated browser envelope through the canonical DesignIR path. */
export function lowerBrowserCaptureToDesignIR(value, options = {}) {
    const envelope = validateBrowserCaptureEnvelope(value);
    const sourceKey = options.sourceKey ?? 'browser';
    const sourceType = options.sourceType ?? 'vellum-browser-capture';
    const snapshotHash = options.snapshotHash;
    const sourceUri = options.sourceUri ?? envelope.source.url;
    if (typeof sourceKey !== 'string' || !/^[a-z][a-z0-9-]{0,63}$/.test(sourceKey)) {
        throw new TypeError('capture sourceKey must be lowercase kebab-case and at most 64 characters');
    }
    if (typeof sourceType !== 'string' || sourceType.length === 0 || sourceType.length > 128) {
        throw new TypeError('capture sourceType must be a bounded non-empty string');
    }
    return normalizeImport({
        source: {
            key: sourceKey,
            namespace: sourceKey,
            adapter: sourceType,
            adapterVersion: '1',
            formatVersion: sourceType === 'vellum-browser-capture'
                ? 'vellum.browser-capture-envelope.v1'
                : `vellum.${sourceType}-browser-capture.v1`,
            revision: envelope.captureId,
            sourceUri,
            ...(snapshotHash === undefined ? {} : { snapshotHash }),
            provenance: {
                browser: envelope.source.browser,
                browserVersion: envelope.source.browserVersion,
                viewport: envelope.viewport,
                plan: envelope.source.plan ?? null,
                producer: envelope.source.producer ?? null,
                fingerprint: envelope.source.fingerprint ?? null,
                preflightSchema: envelope.source.preflightSchema ?? null,
                dependencies: envelope.source.dependencies ?? [],
            },
        },
        root: envelope.root,
        assets: envelope.assets,
        diagnostics: envelope.diagnostics,
    });
}

const NATIVE_EVENT = {
    click: 'press', pointerdown: 'press', mousedown: 'press',
    pointermove: 'drag', mousemove: 'drag',
    pointerup: 'release', mouseup: 'release',
    pointercancel: 'cancel', lostpointercapture: 'cancel',
    keydown: 'keyDown', keyup: 'keyUp', wheel: 'wheel',
};

/** Match browser gesture receipts with the native targets and their resolved bindings. */
export function collectBrowserInteractionCoverage(document, resolvedBindings) {
    const evidence = document.root.properties?.captureEvidence;
    if (evidence?.authoredEventStatus !== 'captured' || !Array.isArray(evidence.authoredEventCandidates)) {
        return { status: 'missing-evidence', required: 0, missing: [] };
    }
    const native = new Map();
    const pending = [document.root];
    while (pending.length) {
        const node = pending.pop();
        const { domNodeIndex, authoredEvents } = node.properties ?? {};
        if (Number.isSafeInteger(domNodeIndex) && authoredEvents?.length) {
            const owners = native.get(domNodeIndex) ?? [];
            owners.push(node.id);
            native.set(domNodeIndex, owners);
        }
        pending.push(...(node.children ?? []));
    }
    const bound = new Set(resolvedBindings.map(binding =>
        JSON.stringify([binding.resolvedNodeId, binding.event])));
    const missing = [];
    let required = 0;
    for (const { domNodeIndex, events } of evidence.authoredEventCandidates) {
        const owners = native.get(domNodeIndex) ?? [];
        for (const type of new Set(events.map(event => Object.hasOwn(NATIVE_EVENT, event) ? NATIVE_EVENT[event] : event))) {
            required++;
            if (owners.length !== 1 || !bound.has(JSON.stringify([owners[0], type]))) {
                missing.push({ domNodeIndex, type, owners });
            }
        }
    }
    return { status: missing.length ? 'unbound' : 'bound', required, missing };
}
