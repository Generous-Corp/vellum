import { normalizeImport } from './normalize.js';
import { importSvgAsset } from './svg-asset.js';
import { extractBrowserSvgLabels, indexBrowserSvgDefinitions, indexSnapshotSvgDefinitions, serializeBrowserSvg } from './browser-svg-gradients.js';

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

function identifySvgEventSources(svg, sourceId) {
    const usedIds = new Set();
    const pending = [svg];
    while (pending.length > 0) {
        const node = pending.pop();
        if (node.properties?.attributes?.id) usedIds.add(node.properties.attributes.id);
        pending.push(...(node.children ?? []));
    }
    const events = new Map();
    const last = svg.children?.findLast(child => child.kind !== 'text' || child.text?.trim());
    const transparent = last?.properties;
    // A topmost transparent rectangle often exists solely for pointer capture.
    // Keep its browser box as a view even though the SVG painter has no ink.
    const hitRegion = last?.name === 'rect' &&
        !/(?:^|;)\s*(?:fill|stroke|filter|transform|clip-path|mask)\s*:/.test(transparent?.attributes?.style ?? '') &&
        transparent?.attributes?.fill === 'transparent' &&
        [undefined, 'none'].includes(transparent.attributes.stroke) &&
        transparent.authoredEvents?.length &&
        transparent.layout?.width > 0 && transparent.layout?.height > 0 ? last : null;
    function identify(node, root = false) {
        const children = (node.children ?? []).map(child => identify(child));
        const { authoredEvents, domNodeIndex, attributes } = node.properties ?? {};
        if (root || !authoredEvents?.length || !Number.isSafeInteger(domNodeIndex)) return { ...node, children };
        let id = attributes?.id;
        if (!id) {
            id = `vellum-event-${domNodeIndex}`;
            while (usedIds.has(id)) id += '-';
            usedIds.add(id);
        }
        events.set(`${sourceId}:${id.length}_${id}`, { authoredEvents, domNodeIndex });
        return { ...node, children, properties: { ...node.properties, attributes: { ...attributes, id } } };
    }
    const geometry = identify(hitRegion ? { ...svg, children: svg.children.filter(child => child !== hitRegion) } : svg, true);
    return {
        geometry,
        hitRegion: hitRegion ? {
            kind: 'view', sourceId: `${sourceId}:hit-region`, children: [],
            properties: {
                domNodeIndex: transparent.domNodeIndex,
                authoredEvents: transparent.authoredEvents,
                layout: transparent.layout,
                browserHitRegion: true,
            },
        } : null,
        restore(node) {
            const properties = events.get(node.sourceId);
            return {
                ...node,
                ...(properties ? { properties: { ...node.properties, ...properties } } : {}),
                children: (node.children ?? []).map(child => this.restore(child)),
            };
        },
    };
}

// Empty SVG groups reserve paint positions without changing geometry IDs.
function markSvgLabelPositions(geometry, labels, directLabels, sourceId) {
    const markers = new Map();
    const children = geometry.children.filter(Boolean);
    if (!labels.length || directLabels.length !== labels.length) {
        return { geometry: { ...geometry, children }, markers };
    }
    const ids = new Set();
    const pending = [...children];
    while (pending.length) {
        const child = pending.pop();
        ids.add(child.properties?.attributes?.id);
        pending.push(...(child.children ?? []));
    }
    return {
        markers,
        geometry: { ...geometry, children: geometry.children.map((child, index) => {
            if (child) return child;
            let id = `vellum-label-position-${index}`;
            while (ids.has(id)) id += '-';
            markers.set(`${sourceId}:${id.length}_${id}`, directLabels[markers.size]);
            return { kind: 'view', name: 'g', properties: { attributes: { id } }, children: [] };
        }) },
    };
}

// Labels already use browser viewport coordinates. Keep transforms on the
// adjacent geometry runs and composite the SVG shadow around all of them.
function placeSvgLabels(children, markers) {
    const [viewport] = children;
    if (children.length !== 1 || viewport.compositing ||
        viewport.children.filter(child => markers.has(child.sourceId)).length !== markers.size) return null;
    const result = [];
    let run = [];
    for (const child of viewport.children) {
        const label = markers.get(child.sourceId);
        if (!label) {
            run.push(child);
            continue;
        }
        if (run.length) {
            const sourceId = result.length ? `${viewport.sourceId}:run-${result.length}` : viewport.sourceId;
            result.push({ ...viewport, sourceId, children: run });
            run = [];
        }
        result.push(label);
    }
    if (run.length) {
        const sourceId = result.length ? `${viewport.sourceId}:run-${result.length}` : viewport.sourceId;
        result.push({ ...viewport, sourceId, children: run });
    }
    return result;
}

function lowerInlineSvg(root, diagnostics) {
    const snapshot = root.properties?.captureEvidence?.settledSnapshot;
    if (!snapshot) return root;
    const names = snapshot.documents?.[0]?.nodes?.nodeName;
    if (!Array.isArray(names) || !Array.isArray(snapshot.strings)) return root;
    const tagName = (node) => snapshot.strings[names[node.properties?.domNodeIndex]] ?? node.name;
    const definitions = indexSnapshotSvgDefinitions(snapshot) ?? indexBrowserSvgDefinitions(root, tagName);
    const unresolved = [];
    const partial = [];
    const labelOverlays = [];
    function lower(node) {
        if (node.kind === 'view' && node.name === 'svg') {
            const { domNodeIndex } = node.properties;
            const anchor = node.semanticId;
            const hasAnchor = typeof anchor === 'string' && /^[A-Za-z0-9._:-]{1,100}$/.test(anchor);
            const location = hasAnchor ? { domNodeIndex, semanticId: anchor } : { domNodeIndex };
            let reasons;
            try {
                const { geometry, labels, directLabels } = extractBrowserSvgLabels(node, tagName);
                // The outer capture identity comes from the annotated SVG
                // root. Its named paths must survive unrelated DOM insertions.
                const sourceId = hasAnchor
                    ? `browser-svg-anchor-${anchor}`
                    : `browser-svg-${domNodeIndex}`;
                const marked = markSvgLabelPositions(geometry, labels, directLabels, sourceId);
                const eventSources = identifySvgEventSources(marked.geometry, sourceId);
                const imported = importSvgAsset(serializeBrowserSvg(eventSources.geometry, definitions, tagName), {
                    sourceId, retainDropShadows: true, retainLocalFilters: true,
                });
                // The captured wrapper retains the browser layout. These
                // attributes have no effect on the vector path's paint.
                const losses = imported.diagnostics.filter(({ code, disposition, message }) => {
                    const wrapperStyle = code === 'svg-attribute-dropped' &&
                        /^<svg> (?:will-change|touch-action|flex) is not supported and was dropped$/.test(message);
                    return !wrapperStyle && ['unsupported', 'rasterized', 'web-only'].includes(disposition);
                });
                reasons = [...new Set(losses.map(({ message }) => message))].slice(0, 8);
                // Keep editable geometry when only the SVG filter is missing.
                if ((imported.root.children.length || labels.length) && losses.every(
                    ({code, message}) => code === 'svg-raster-feature-dropped' &&
                        message.startsWith('filter needs rasterization;'),
                )) {
                    if (losses.length) partial.push({ ...location, reasons });
                    const lowered = imported.root.children.map(child => eventSources.restore(child));
                    const ordered = marked.markers.size ? placeSvgLabels(lowered, marked.markers) : null;
                    if (labels.length && !ordered) labelOverlays.push({ ...location, labels: labels.length });
                    const dropShadow = imported.root.properties.dropShadow;
                    const properties = dropShadow ? { ...node.properties, dropShadow } : node.properties;
                    return { ...node, properties, children: [
                        ...(ordered ?? [...lowered, ...labels]),
                        ...(eventSources.hitRegion ? [eventSources.hitRegion] : []),
                    ] };
                }
                if (!reasons.length) reasons = ['The SVG produced no native paint.'];
            } catch (error) {
                if (!(error instanceof TypeError || error instanceof RangeError)) throw error;
                reasons = [error.message.slice(0, 512)];
            }
            unresolved.push({ ...location, reasons });
            return node;
        }
        if (!node.children?.length) return node;
        return { ...node, children: node.children.map(lower) };
    }
    const result = lower(root);
    const original = diagnostics.findIndex(({ code }) => code === 'browser-svg-paint-unmaterialized');
    if (original >= 0) diagnostics.splice(original, 1);
    if (unresolved.length) diagnostics.push({
        code: 'browser-svg-paint-unmaterialized',
        disposition: 'unsupported',
        severity: 'warning',
        message: `${unresolved.length} inline SVG roots could not be lowered without paint losses.`,
        detail: unresolved.slice(0, 32),
    });
    if (partial.length) diagnostics.push({
        code: 'browser-svg-filter-unmaterialized',
        disposition: 'unsupported',
        severity: 'warning',
        message: `${partial.length} inline SVG roots retain native geometry with unresolved filters.`,
        detail: partial.slice(0, 32),
    });
    if (labelOverlays.length) diagnostics.push({
        code: 'browser-svg-label-paint-order-approximated',
        disposition: 'unsupported',
        severity: 'warning',
        message: 'Simple SVG labels use browser layout and are drawn above vector geometry.',
        detail: labelOverlays.slice(0, 32),
    });
    return result;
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
    const diagnostics = [...envelope.diagnostics];
    const root = lowerInlineSvg(envelope.root, diagnostics);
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
        root,
        assets: envelope.assets,
        diagnostics,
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
