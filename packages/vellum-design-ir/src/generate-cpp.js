/**
 * Emit a self-contained baked C++ view from canonical DesignIR.
 *
 * This is the JavaScript port of Pulp's generate_pulp_cpp lowering. The
 * emitter keeps output deterministic and makes the same native view choices
 * for containers, text, images, and audio controls.
 */

function requiredDocument(document) {
    if (!document || typeof document !== 'object' || !document.root) {
        throw new TypeError('DesignIR document with root is required');
    }
    return document;
}

function quote(value) {
    return `"${String(value ?? '')
        .replaceAll('\\', '\\\\')
        .replaceAll('"', '\\"')
        .replaceAll('\n', '\\n')
        .replaceAll('\r', '\\r')}"`;
}

function number(value, fallback = 0) {
    const numeric = Number(value ?? fallback);
    if (!Number.isFinite(numeric)) throw new TypeError(`Expected finite number, got ${value}`);
    return `${numeric}f`;
}

function ident(value, fallback) {
    const result = String(value || fallback)
        .replace(/[^A-Za-z0-9_]/g, '_')
        .replace(/^[^A-Za-z_]/, '_$&');
    return result || fallback;
}

function properties(node) {
    return node.properties && typeof node.properties === 'object' ? node.properties : node;
}

function style(node) {
    const value = properties(node).style;
    return value && typeof value === 'object' ? value : {};
}

function layout(node) {
    const value = properties(node).layout;
    return value && typeof value === 'object' ? value : {};
}

function kind(node) {
    const value = String(node.kind || node.type || '').toLowerCase();
    if (value === 'text' || value === 'label' || typeof node.text === 'string') return 'text';
    if (value === 'image' || properties(node).image || properties(node).assetId) return 'image';
    if (value === 'vector' || properties(node).vector || value === 'svg') return 'svg';
    return 'container';
}

function audioWidget(node) {
    const value = properties(node).audioWidget ?? node.audio_widget ?? properties(node).widget;
    return String(value || '').toLowerCase();
}

function emitStyle(lines, node, variable) {
    const s = style(node);
    const l = layout(node);
    const px = [
        ['width', 'set_width'], ['height', 'set_height'], ['minWidth', 'set_min_width'],
        ['minHeight', 'set_min_height'], ['maxWidth', 'set_max_width'], ['maxHeight', 'set_max_height'],
    ];
    for (const [key, call] of px) if (s[key] !== undefined) lines.push(`    ${variable}->${call}(${number(s[key])});`);
    if (l.direction) lines.push(`    ${variable}->set_layout_direction(pulp::view::LayoutDirection::${l.direction === 'row' ? 'row' : 'column'});`);
    for (const [key, call] of [['gap', 'set_gap'], ['rowGap', 'set_row_gap'], ['columnGap', 'set_column_gap']]) {
        if (l[key] !== undefined) lines.push(`    ${variable}->${call}(${number(l[key])});`);
    }
    for (const [key, call] of [['paddingTop', 'set_padding_top'], ['paddingRight', 'set_padding_right'], ['paddingBottom', 'set_padding_bottom'], ['paddingLeft', 'set_padding_left']]) {
        if (l[key] !== undefined) lines.push(`    ${variable}->${call}(${number(l[key])});`);
    }
    if (s.backgroundColor) lines.push(`    ${variable}->set_background_color(${quote(s.backgroundColor)});`);
    if (s.backgroundGradient) lines.push(`    ${variable}->set_background_gradient(${quote(s.backgroundGradient)});`);
    if (s.borderRadius !== undefined) lines.push(`    ${variable}->set_corner_radius(${number(s.borderRadius)});`);
    if (s.opacity !== undefined) lines.push(`    ${variable}->set_opacity(${number(s.opacity)});`);
    if (s.color) lines.push(`    ${variable}->set_text_color(${quote(s.color)});`);
    if (s.fontFamily) lines.push(`    ${variable}->set_font_family(${quote(s.fontFamily)});`);
    if (s.fontSize !== undefined) lines.push(`    ${variable}->set_font_size(${number(s.fontSize)});`);
    if (s.fontWeight !== undefined) lines.push(`    ${variable}->set_font_weight(${Number(s.fontWeight)});`);
    if (s.fontStyle) lines.push(`    ${variable}->set_font_style(${quote(s.fontStyle)});`);
    if (s.textAlign) lines.push(`    ${variable}->set_text_align(${quote(s.textAlign)});`);
    if (s.textTransform) lines.push(`    ${variable}->set_text_transform(${quote(s.textTransform)});`);
    if (s.textDecoration) lines.push(`    ${variable}->set_text_decoration(${quote(s.textDecoration)});`);
    if (s.position) lines.push(`    ${variable}->set_position(pulp::view::View::Position::${s.position});`);
    for (const [key, call] of [['top', 'set_top'], ['right', 'set_right'], ['bottom', 'set_bottom'], ['left', 'set_left']]) {
        if (s[key] !== undefined) lines.push(`    ${variable}->${call}(${number(s[key])});`);
    }
    if (s.zIndex !== undefined) lines.push(`    ${variable}->set_z_index(${Number(s.zIndex)});`);
    if (s.overflow) lines.push(`    ${variable}->set_overflow(${quote(s.overflow)});`);
    if (l.wrap) lines.push(`    ${variable}->set_flex_wrap(true);`);
}

function emitNode(lines, node, parent, index, context) {
    const nodeId = node.id || node.identity?.sourceId || `node-${index}`;
    const variable = `view_${context.next++}`;
    const nodeKind = kind(node);
    const widget = audioWidget(node);
    const factory = widget === 'knob' ? 'Knob' : widget === 'fader' ? 'Fader' : widget === 'meter' ? 'Meter' :
        widget === 'toggle' ? 'Toggle' : widget === 'selector' ? 'SegmentedControl' : widget === 'stepper' ? 'Stepper' :
        nodeKind === 'text' ? 'Label' : nodeKind === 'image' ? 'ImageView' : nodeKind === 'svg' ? 'SvgPathWidget' : 'View';
    lines.push(`    auto ${variable} = std::make_unique<pulp::view::${factory}>();`);
    lines.push(`    ${variable}->set_name(${quote(node.name || nodeId)});`);
    if (nodeKind === 'text') lines.push(`    ${variable}->set_text(${quote(node.text ?? properties(node).text ?? '')});`);
    if (nodeKind === 'image') {
        const image = properties(node).image || {};
        const assetId = image.assetId || properties(node).assetId;
        if (assetId) lines.push(`    ${variable}->set_asset_id(${quote(assetId)});`);
        if (image.uri) lines.push(`    ${variable}->set_image_source(${quote(image.uri)});`);
        if (image.objectFit) lines.push(`    ${variable}->set_object_fit(${quote(image.objectFit)});`);
    }
    if (nodeKind === 'svg') {
        const vector = properties(node).vector || {};
        if (vector.pathData) lines.push(`    ${variable}->set_path_data(${quote(vector.pathData)});`);
    }
    if (widget) {
        const p = properties(node);
        const route = p.pulpRouteId || p.audioRouteId || node.audio_route || nodeId;
        lines.push(`    ${variable}->set_audio_route(${quote(route)});`);
        if (p.audioDefault !== undefined || node.audio_default !== undefined) lines.push(`    ${variable}->set_value(${number(p.audioDefault ?? node.audio_default)});`);
        context.bindings.push({ id: nodeId, route, widget });
    }
    emitStyle(lines, node, variable);
    if (parent) lines.push(`    ${parent}->add_child(std::move(${variable}));`);
    else lines.push(`    root = std::move(${variable});`);
    for (const child of node.children || []) emitNode(lines, child, parent ? variable : 'root', index + 1, context);
}

function tokenEntries(document) {
    const tokens = document.tokens || {};
    return Object.entries(tokens).sort(([a], [b]) => a.localeCompare(b));
}

export function generateBakedCpp(input, options = {}) {
    const document = requiredDocument(input);
    const namespaceName = options.namespaceName || options.namespace || '';
    const functionName = ident(options.functionName, 'build_imported_ui');
    const headerFilename = options.headerFilename || 'imported_ui.hpp';
    const includeComments = options.includeComments !== false;
    const openNamespace = namespaceName ? namespaceName.split('::').map((part) => `namespace ${ident(part, 'generated')} {`).join('\n') + '\n' : '';
    const closeNamespace = namespaceName ? namespaceName.split('::').map(() => '}').join('\n') + '\n' : '';
    const header = `#pragma once\n\n#include <filesystem>\n#include <memory>\n#include <pulp/view/design_import.hpp>\n#include <pulp/view/view.hpp>\n\n${openNamespace}std::unique_ptr<pulp::view::View> ${functionName}(const std::filesystem::path& asset_base_directory);\nstd::unique_ptr<pulp::view::View> ${functionName}();\npulp::view::IRAssetManifest bake_asset_manifest();\n${closeNamespace}`;
    const lines = [];
    if (includeComments) lines.push('// Generated by Vellum DesignIR baked C++ codegen.');
    lines.push(`#include ${quote(headerFilename)}`, '', '#include <memory>', '#include <filesystem>', '#include <string>', '#include <pulp/view/buttons.hpp>', '#include <pulp/view/canvas_widget.hpp>', '#include <pulp/view/data_display.hpp>', '#include <pulp/view/design_frame_view.hpp>', '#include <pulp/view/gap_widgets.hpp>', '#include <pulp/view/svg_path_widget.hpp>', '#include <pulp/view/text_editor.hpp>', '#include <pulp/view/ui_components.hpp>', '#include <pulp/view/widgets.hpp>', '');
    lines.push(openNamespace);
    for (const [name, value] of tokenEntries(document)) {
        const token = value?.$value ?? value;
        lines.push(`const auto ${ident(name, 'token')} = ${typeof token === 'number' ? number(token) : quote(token)};`);
    }
    const context = { next: 0, bindings: [] };
    lines.push(`std::unique_ptr<pulp::view::View> ${functionName}(const std::filesystem::path& asset_base_directory) {`, '    std::unique_ptr<pulp::view::View> root;');
    emitNode(lines, document.root, null, 0, context);
    lines.push('    return root;', '}', '', `std::unique_ptr<pulp::view::View> ${functionName}() {`, `    return ${functionName}(std::filesystem::path(__FILE__).parent_path());`, '}', '', 'pulp::view::IRAssetManifest bake_asset_manifest() {', '    pulp::view::IRAssetManifest manifest;');
    for (const asset of document.assets || []) lines.push(`    manifest.assets.push_back({${quote(asset.id)}, ${quote(asset.uri || asset.localPath || '')}});`);
    lines.push('    return manifest;', '}', closeNamespace);
    const bindingManifest = JSON.stringify({ schema: 'vellum.baked-cpp-bindings.v1', entries: context.bindings.map((binding) => ({ ...binding, native_primitive: binding.widget })) }, null, 2) + '\n';
    return { header, source: lines.join('\n').replace(/\n{3,}/g, '\n\n').trimEnd() + '\n', bindingManifest };
}

export const generateCpp = generateBakedCpp;
export const generatePulpCpp = generateBakedCpp;
