const FIGMA_EXTENSION = 'dev.vellum.figma-plugin.v1';
const AUDIO_KINDS = new Set([
    'knob', 'fader', 'meter', 'xy_pad', 'waveform', 'spectrum',
    'toggle', 'selector', 'stepper',
]);
const KIND_ALIASES = new Map([
    ['slider', 'fader'], ['xypad', 'xy_pad'], ['xy-pad', 'xy_pad'],
    ['switch', 'toggle'], ['select', 'selector'], ['segmented', 'selector'],
]);

function record(value, path) {
    if (value === null || typeof value !== 'object' || Array.isArray(value)) {
        throw new TypeError(`${path} must be an object`);
    }
    return value;
}

function optionalString(value, path) {
    if (value === undefined) return '';
    if (typeof value !== 'string') throw new TypeError(`${path} must be a string`);
    return value;
}

function manifestKind(id) {
    const lower = id.toLowerCase();
    return KIND_ALIASES.get(lower) ?? (AUDIO_KINDS.has(lower) ? lower : null);
}

function recognitionEntries(sources) {
    const entries = [];
    for (const [index, source] of [...sources.entries()].reverse()) {
        const path = `sources[${index}]`;
        const { name, manifest } = record(source, path);
        if (typeof name !== 'string' || name.trim() === '') {
            throw new TypeError(`${path}.name must be a nonempty string`);
        }
        const widgets = record(record(manifest, `${path}.manifest`).widgets, `${path}.manifest.widgets`);
        const start = entries.length;
        for (const [id, rawWidget] of Object.entries(widgets)) {
            const widgetPath = `${path}.manifest.widgets.${id}`;
            const widget = record(rawWidget, widgetPath);
            const explicitKind = optionalString(widget.kind, `${widgetPath}.kind`);
            const kind = manifestKind(widget.kind === undefined ? id : explicitKind);
            const factoryId = optionalString(widget.factory_id, `${widgetPath}.factory_id`);
            const key = optionalString(widget.component_set_key, `${widgetPath}.component_set_key`);
            const componentKey = key.startsWith('TBD-') ? '' : key;
            const prefix = optionalString(widget.name_prefix, `${widgetPath}.name_prefix`).toLowerCase();
            if (widget.kind !== undefined && !kind && explicitKind !== 'none') {
                throw new TypeError(`${widgetPath}.kind is unsupported`);
            }
            if ((kind || factoryId) && (componentKey || prefix)) {
                entries.push({ componentKey, prefix, kind, factoryId, sourceName: name });
            }
        }
        if (entries.length === start) {
            throw new TypeError(`${path}.manifest has no usable widget entries`);
        }
    }
    return entries;
}

function recognitionIndex(sources) {
    // Later sources win. Entries within one source retain their manifest order.
    const entries = recognitionEntries(sources);
    const byKey = new Map();
    for (const entry of entries) {
        if (entry.componentKey && !byKey.has(entry.componentKey)) {
            byKey.set(entry.componentKey, entry);
        }
    }
    return { byKey, byPrefix: entries.filter((entry) => entry.prefix) };
}

/**
 * Resolve ordered Figma recognition manifests against a canonical DesignIR
 * root. Return source-attributed matches and the first occurrence of each
 * unmatched component. The caller owns any renderer or factory binding.
 */
export function resolveRecognitionCandidates(root, sources) {
    if (!Array.isArray(sources)) throw new TypeError('sources must be an array');
    const { byKey, byPrefix } = recognitionIndex(sources);
    const matches = [];
    const unmatched = [];
    const unmatchedKeys = new Set();
    const unmatchedNames = new Set();

    function visit(node) {
        const extension = node.extensions?.[FIGMA_EXTENSION];
        const figma = extension?.figma;
        if (figma != null && (Object.hasOwn(figma, 'component_key') ||
                              Object.hasOwn(figma, 'main_component_name'))) {
            const componentKey = optionalString(figma.component_key, 'figma.component_key');
            const name = Object.hasOwn(figma, 'main_component_name')
                ? optionalString(figma.main_component_name, 'figma.main_component_name')
                : node.name;
            const stamped = extension.audioWidgetSentinel;
            if (!AUDIO_KINDS.has(extension.sourceKind) &&
                (stamped == null || stamped.toLowerCase() === 'none')) {
                const keyMatch = byKey.get(componentKey);
                const lowerName = name.toLowerCase();
                const entry = keyMatch ?? byPrefix.find(({ prefix }) => lowerName.startsWith(prefix));
                if (entry) {
                    matches.push({
                        nodeId: node.id,
                        kind: entry.kind,
                        factoryId: entry.kind ? null : entry.factoryId,
                        sourceName: entry.sourceName,
                        via: keyMatch ? 'key' : 'name_prefix',
                    });
                } else {
                    const seen = componentKey ? unmatchedKeys : unmatchedNames;
                    const identity = componentKey || name;
                    if (identity && !seen.has(identity)) {
                        seen.add(identity);
                        unmatched.push({ componentKey, name });
                    }
                }
            }
        }
        for (const child of node.children) visit(child);
    }

    visit(root);
    return { matches, unmatched };
}
