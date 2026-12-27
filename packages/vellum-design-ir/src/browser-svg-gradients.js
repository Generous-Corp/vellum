// SPDX-License-Identifier: MIT

const GRADIENT_TAGS = new Set(['linearGradient', 'radialGradient']);
const DEFINITION_TAGS = new Set([...GRADIENT_TAGS, 'filter']);
const LOCAL_PAINT_REFERENCE = /url\(\s*["']?#([\w.-]+)["']?\s*\)/g;

function* descendants(root) {
    const pending = [root];
    while (pending.length) {
        const node = pending.pop();
        yield node;
        for (let i = (node.children?.length ?? 0) - 1; i >= 0; --i) {
            pending.push(node.children[i]);
        }
    }
}

const attributes = (node) => node.properties?.attributes ?? {};

/** Index document IDs in browser order. The first matching element owns an ID. */
export function indexBrowserSvgDefinitions(root, tagName) {
    const ids = new Map();
    for (const node of descendants(root)) {
        const id = attributes(node).id;
        if (typeof id === 'string' && id && !ids.has(id)) {
            ids.set(id, DEFINITION_TAGS.has(tagName(node)) ? node : null);
        }
    }
    return ids;
}

/**
 * Read paint and filter definitions from the settled browser document, including
 * definitions inside SVG layers that the capture replaced with images.
 */
export function indexSnapshotSvgDefinitions(snapshot) {
    const nodes = snapshot.documents?.[0]?.nodes;
    const strings = snapshot.strings;
    if (!Array.isArray(nodes?.attributes) || !Array.isArray(nodes.parentIndex)) return null;
    const ids = new Map();
    const gradientOwners = new Map();
    const filterOwners = new Map();
    const attrMap = (row) => {
        const attrs = Object.create(null);
        for (let i = 0; i + 1 < row.length; i += 2)
            attrs[strings[row[i]]] = strings[row[i + 1]] ?? '';
        return attrs;
    };
    for (let i = 0; i < nodes.attributes.length; i++) {
        const attrs = attrMap(nodes.attributes[i] ?? []);
        const name = strings[nodes.nodeName[i]];
        if (attrs.id && !ids.has(attrs.id)) {
            const definition = DEFINITION_TAGS.has(name)
                ? { name, properties: { attributes: attrs }, children: [] }
                : null;
            ids.set(attrs.id, definition);
            if (name === 'filter') filterOwners.set(i, definition);
            if (GRADIENT_TAGS.has(name)) gradientOwners.set(i, definition);
        }
        const filterParent = filterOwners.get(nodes.parentIndex[i]);
        if (filterParent && typeof name === 'string' && XML_NAME.test(name)) {
            const primitive = { name, properties: { attributes: attrs }, children: [] };
            filterParent.children.push(primitive);
            filterOwners.set(i, primitive);
        }
        if (name === 'stop') {
            gradientOwners.get(nodes.parentIndex[i])?.children.push({
                name, properties: { attributes: attrs }, children: [],
            });
        }
    }
    return ids;
}

/** Resolve sibling SVG paint and filter references and their local dependencies. */
export function browserSvgDefinitionDependencies(svg, definitions) {
    const localIds = new Set();
    const requested = new Set();
    for (const node of descendants(svg)) {
        const attrs = attributes(node);
        if (attrs.id) localIds.add(attrs.id);
        for (const key of ['fill', 'stroke', 'style', 'filter']) {
            if (typeof attrs[key] !== 'string') continue;
            for (const [, id] of attrs[key].matchAll(LOCAL_PAINT_REFERENCE)) requested.add(id);
        }
        for (const href of [attrs.href, attrs['xlink:href']]) {
            if (typeof href === 'string' && href.startsWith('#')) requested.add(href.slice(1));
        }
    }
    const result = [];
    for (const id of requested) {
        if (localIds.has(id)) continue;
        const definition = definitions.get(id);
        if (!definition) continue;
        result.push(definition);
        const attrs = attributes(definition);
        const href = attrs.href ?? attrs['xlink:href'];
        if (typeof href === 'string' && href.startsWith('#')) requested.add(href.slice(1));
    }
    return result;
}

function xmlText(value) {
    return String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
}

const XML_NAME = /^[A-Za-z_][\w:.-]*$/;

function serializeSvgNode(node, tagName, extra = '', depth = 0) {
    if (depth > 64) throw new TypeError('SVG nesting exceeds the capture limit');
    if (node.kind === 'text') return xmlText(node.text ?? '');
    const tag = tagName(node);
    if (!XML_NAME.test(tag)) throw new TypeError('Invalid captured SVG tag');
    // Handler evidence travels separately from SVG paint.
    const attrs = Object.entries(attributes(node)).filter(([key]) => !/^on[a-z]/i.test(key)).map(([key, value]) => {
        if (!XML_NAME.test(key)) throw new TypeError('Invalid captured SVG attribute');
        return ` ${key}="${xmlText(value)}"`;
    }).join('');
    const children = (node.children ?? []).map((child) =>
        serializeSvgNode(child, tagName, '', depth + 1)).join('');
    return `<${tag}${attrs}>${extra}${children}</${tag}>`;
}

export function serializeBrowserSvg(svg, definitions, tagName) {
    const dependencies = browserSvgDefinitionDependencies(svg, definitions);
    const defs = dependencies.length
        ? `<defs>${dependencies.map((node) => serializeSvgNode(node, tagName)).join('')}</defs>`
        : '';
    const { width, height } = svg.properties?.layout ?? {};
    const attrs = attributes(svg);
    // With an explicit viewBox, the CSS viewport can differ from the SVG's
    // width and height attributes, for example when flex shrinks the element.
    const viewport = attrs.viewBox && Number.isFinite(width) && Number.isFinite(height) &&
        width > 0 && height > 0;
    return serializeSvgNode(viewport ? {
        ...svg,
        properties: { ...svg.properties, attributes: { ...attrs, width, height } },
    } : svg, tagName, defs);
}

/** Extract simple SVG labels using Chromium's laid-out text bounds. */
export function extractBrowserSvgLabels(svg, tagName) {
    const labels = [];
    const directLabels = [];
    function extract(node, x, y) {
        const layout = node.properties?.layout;
        const left = x + (layout?.x ?? 0);
        const top = y + (layout?.y ?? 0);
        if (tagName(node) === 'text') {
            const attrs = attributes(node);
            const children = node.children ?? [];
            const runs = children.flatMap(child => tagName(child) === 'tspan' &&
                Object.keys(attributes(child)).every(key => key === 'class')
                ? child.children ?? [] : [child]);
            const visibleRuns = runs.filter(child => child.kind !== 'text' || child.text?.trim());
            const [run] = visibleRuns;
            if (visibleRuns.length !== 1 || run.kind !== 'text' ||
                !/^#[0-9a-f]{6}$/i.test(attrs.fill ?? '') ||
                !/^pointer-events:\s*none;?$/i.test(attrs.style ?? '') ||
                Object.keys(attrs).some(key => !/^(?:data-[\w-]+|x|y|text-anchor|font-family|font-size|font-weight|fill|style)$/.test(key)) ||
                ![left, top, layout?.width, layout?.height].every(Number.isFinite) ||
                layout.width <= 0 || layout.height <= 0) return node;
            labels.push({
                ...run,
                properties: {
                    ...run.properties,
                    // Extraction removes the SVG text element that made the label click-through.
                    computedStyles: { ...run.properties?.computedStyles, 'pointer-events': 'none' },
                    text: { ...run.properties?.text, color: attrs.fill },
                    layout: { x: left, y: top, width: layout.width, height: layout.height },
                },
            });
            return null;
        }
        if (!node.children?.length) return node;
        return { ...node, children: node.children.map(child => extract(child, left, top)).filter(Boolean) };
    }
    const geometry = { ...svg, children: svg.children.map((child) => {
        const lowered = extract(child, 0, 0);
        if (lowered === null) directLabels.push(labels.at(-1));
        return lowered;
    }) };
    return { geometry, labels, directLabels };
}
