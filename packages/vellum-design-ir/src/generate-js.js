/**
 * Generate the live JavaScript bridge program for a canonical DesignIR.
 *
 * The emitter follows Pulp's web-compatible codegen contract. It deliberately
 * emits calls in tree order so generated bundles remain stable and inspectable.
 */

const PX_PROPERTIES = new Set([
    'width', 'height', 'left', 'right', 'top', 'bottom', 'gap',
    'padding', 'paddingTop', 'paddingRight', 'paddingBottom', 'paddingLeft',
    'borderRadius', 'fontSize', 'letterSpacing', 'lineHeight',
]);

function quote(value) {
    return `'${String(value).replaceAll('\\', '\\\\').replaceAll("'", "\\'").replaceAll('\n', '\\n').replaceAll('\r', '\\r')}'`;
}

function number(value) {
    if (typeof value !== 'number' || !Number.isFinite(value)) throw new TypeError(`Expected finite number, got ${value}`);
    return String(value);
}

function value(value, key) {
    if (typeof value === 'number') return PX_PROPERTIES.has(key) ? `${number(value)}px` : number(value);
    if (typeof value === 'boolean') return String(value);
    return quote(value);
}

function tokenValue(token) {
    return token && typeof token === 'object' && '$value' in token ? token.$value : token;
}

function sourceId(document) {
    const rootName = document.root.name;
    if (rootName) return rootName;
    const uri = document.source.sourceUri || document.source.key || 'bundle';
    return uri.split(/[\\/]/).at(-1).replace(/\.[^.]+$/, '') || 'bundle';
}

function nodeKind(node) {
    const kind = String(node.kind || '').toLowerCase();
    if (kind === 'text' || kind === 'label' || typeof node.text === 'string') return 'text';
    if (kind === 'image' || node.properties?.image || node.properties?.assetId) return 'image';
    if (kind === 'vector' || node.properties?.vector) return 'vector';
    if (kind === 'frame' || kind === 'group' || kind === 'component' || kind === 'instance' || node.children?.length) return 'container';
    return 'generic';
}

function styleEntries(node) {
    const style = node.properties?.style && typeof node.properties.style === 'object'
        ? node.properties.style : node.properties || {};
    return style;
}

function emitStyle(lines, id, node) {
    const style = styleEntries(node);
    const layout = node.properties?.layout && typeof node.properties.layout === 'object'
        ? node.properties.layout : {};
    const setFlex = (key, raw) => lines.push(`setFlex(${quote(id)}, ${quote(key)}, ${typeof raw === 'number' ? number(raw) : quote(raw)});`);

    for (const key of ['width', 'height']) if (style[key] !== undefined) setFlex(key, style[key]);
    if (layout.direction) setFlex('direction', layout.direction);
    if (layout.gap !== undefined) setFlex('gap', layout.gap);
    for (const key of ['padding', 'paddingTop', 'paddingRight', 'paddingBottom', 'paddingLeft']) {
        if (layout[key] !== undefined) setFlex(key, layout[key]);
    }
    if (layout.justify) setFlex('justify_content', layout.justify === 'space-between' && (node.children?.length || 0) === 1 ? 'center' : layout.justify);
    if (layout.align) setFlex('align_items', layout.align);
    if (layout.wrap) setFlex('flex_wrap', 'wrap');
    for (const key of ['left', 'right', 'top', 'bottom']) if (style[key] !== undefined) {
        lines.push(`set${key[0].toUpperCase()}${key.slice(1)}(${quote(id)}, ${number(style[key])});`);
    }
    if (style.position) lines.push(`setPosition(${quote(id)}, ${quote(style.position)});`);
    const visual = [
        ['background', 'backgroundColor'], ['backgroundGradient', 'backgroundGradient'],
        ['borderRadius', 'borderRadius'], ['opacity', 'opacity'], ['mixBlendMode', 'blendMode'],
    ];
    for (const [call, key] of visual) if (style[key] !== undefined) {
        const raw = style[key];
        lines.push(`${call === 'background' ? 'setBackground' : `set${call[0].toUpperCase()}${call.slice(1)}`}(${quote(id)}, ${typeof raw === 'number' ? number(raw) : quote(raw)});`);
    }
    if (style.borderColor !== undefined || style.borderWidth !== undefined) {
        lines.push(`setBorder(${quote(id)}, ${quote(style.borderColor ?? '#00000000')}, ${number(style.borderWidth ?? 0)});`);
    }
    if (style.fontSize !== undefined) lines.push(`setFontSize(${quote(id)}, ${number(style.fontSize)});`);
    if (style.fontFamily !== undefined) lines.push(`setFontFamily(${quote(id)}, ${quote(style.fontFamily)});`);
    if (style.fontWeight !== undefined) lines.push(`setFontWeight(${quote(id)}, ${quote(style.fontWeight)});`);
    if (style.fontStyle !== undefined) lines.push(`setFontStyle(${quote(id)}, ${quote(style.fontStyle)});`);
    if (style.color !== undefined) lines.push(`setTextColor(${quote(id)}, ${quote(style.color)});`);
    if (style.textAlign !== undefined) lines.push(`setTextAlign(${quote(id)}, ${quote(style.textAlign)});`);
    if (style.textTransform !== undefined) lines.push(`setTextTransform(${quote(id)}, ${quote(style.textTransform)});`);
}

function emitNode(lines, node, parentId, index, assetsById, comments) {
    const id = node.id || `node-${index}`;
    const kind = nodeKind(node);
    if (comments && node.name) lines.push(`// ${String(node.name).replace(/[\r\n]/g, ' ')}`);
    if (comments && node.id) lines.push(`// @vellum-anchor ${node.id}`);
    if (kind === 'text') {
        lines.push(`createLabel(${quote(id)}, ${quote(node.text ?? '')}, ${parentId ? quote(parentId) : 'null'});`);
    } else if (kind === 'image') {
        lines.push(`createImage(${quote(id)}, ${parentId ? quote(parentId) : 'null'});`);
        const image = node.properties?.image || {};
        const asset = assetsById.get(image.assetId || node.properties?.assetId);
        const uri = image.uri || asset?.uri;
        if (uri) lines.push(`setImageSource(${quote(id)}, ${quote(uri)});`);
        if (image.objectFit) lines.push(`setObjectFit(${quote(id)}, ${quote(image.objectFit)});`);
    } else if (kind === 'vector') {
        lines.push(`createSvgPath(${quote(id)}, ${parentId ? quote(parentId) : 'null'});`);
        const vector = node.properties?.vector || {};
        if (vector.pathData) lines.push(`setSvgPath(${quote(id)}, ${quote(vector.pathData)});`);
        if (vector.fill) lines.push(`setSvgFill(${quote(id)}, ${quote(vector.fill)});`);
    } else {
        const direction = node.properties?.layout?.direction;
        lines.push(`${direction === 'row' ? 'createRow' : 'createCol'}(${quote(id)}, ${parentId ? quote(parentId) : 'null'});`);
    }
    emitStyle(lines, id, node);
    if (kind === 'text' && node.text !== undefined) lines.push(`setLabel(${quote(id)}, ${quote(node.text)});`);
    for (const child of node.children || []) emitNode(lines, child, id, index + 1, assetsById, comments);
}

export function generateLiveJavaScript(document, options = {}) {
    if (!document || typeof document !== 'object' || !document.root) throw new TypeError('DesignIR document with root is required');
    const comments = options.includeComments !== false;
    const lines = [];
    if (comments) lines.push(`// Generated by Vellum DesignIR live-js codegen from ${document.source?.adapter || 'unknown'}`);
    const provenance = `${document.source?.namespace || document.source?.key || 'design'}:${sourceId(document)}`;
    lines.push(`if (typeof motion !== 'undefined' && motion.setProvenance) motion.setProvenance('design-import', ${quote(provenance)});`);
    lines.push("setTheme('dark');");
    lines.push("if (typeof setSubpixelLayout === 'function') setSubpixelLayout('', true);");
    lines.push("if (typeof setCapturedFrameRoot === 'function') setCapturedFrameRoot('', true);");
    const tokens = document.tokens || {};
    for (const name of Object.keys(tokens).sort()) {
        const token = tokenValue(tokens[name]);
        const call = typeof token === 'number' ? 'setDimensionToken' : 'setColorToken';
        lines.push(`${call}(${quote(name)}, ${typeof token === 'number' ? number(token) : quote(token)});`);
    }
    const assetsById = new Map((document.assets || []).map((asset) => [asset.id, asset]));
    emitNode(lines, document.root, '', 0, assetsById, comments);
    lines.push('void 0;');
    return `${lines.join('\n')}\n`;
}

export const generateJs = generateLiveJavaScript;
