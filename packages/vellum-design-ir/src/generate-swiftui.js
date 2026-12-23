import { validateDesignIR } from './validate.js';

const DECIMAL = /^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i;
const GENERIC_FONTS = new Set(('serif sans-serif monospace cursive fantasy system-ui ui-serif ' +
    'ui-sans-serif ui-monospace ui-rounded emoji math fangsong').split(' '));
const BLEND_MODES = new Set(('multiply screen overlay darken lighten colorDodge colorBurn softLight ' +
    'hardLight difference exclusion hue saturation color luminosity plusDarker plusLighter').split(' '));
const SIDES = ['Top', 'Right', 'Bottom', 'Left'];
const FIGMA = 'dev.vellum.figma-plugin.v1';

function swiftNumber(value) {
    if (!Number.isFinite(value)) return '0';
    if (Object.is(value, -0)) return '-0';
    const [mantissa, exponent] = value.toExponential(5).split('e');
    const power = Number(exponent);
    const trim = (part) => part.replace(/(\.\d*?)0+$/, '$1').replace(/\.$/, '');
    if (power >= -4 && power < 6) return trim(value.toFixed(5 - power));
    return trim(mantissa) + (power < 0 ? 'e-' : 'e+') + String(Math.abs(power)).padStart(2, '0');
}

const length = (value) => swiftNumber(Math.fround(value));
const ESCAPES = { '\\': '\\\\', '"': '\\"', '\n': '\\n', '\r': '\\r', '\t': '\\t', '\0': '\\0' };

function swiftString(value) {
    return '"' + value.replace(/[\\"\x00-\x1f\u007f\u2028\u2029\ud800-\udfff]/gu, (char) => {
        const scalar = char.codePointAt(0);
        if (scalar >= 0xd800 && scalar <= 0xdfff) throw new TypeError('Swift text requires Unicode scalars');
        return ESCAPES[char] ?? `\\u{${scalar.toString(16)}}`;
    }) + '"';
}

function viewTypeName(name) {
    const words = name.match(/[a-z0-9]+/gi);
    if (!words) return 'ImportedPulpView';
    let type = words[0] + words.slice(1).map((word) => word[0].toUpperCase() + word.slice(1)).join('');
    if (/^\d/.test(type)) type = 't' + type;
    type = type[0].toUpperCase() + type.slice(1);
    return ['Any', 'Self', 'Type', 'Protocol'].includes(type) ? `\`${type}\`` : type;
}

function swiftColor(value) {
    if (typeof value !== 'string') return null;
    let channels;
    if (/^#(?:[\da-f]{3,4}|[\da-f]{6}|[\da-f]{8})$/i.test(value)) {
        const digits = value.slice(1);
        const pairs = digits.length <= 4 ? [...digits].map((digit) => digit.repeat(2)) : digits.match(/../g);
        channels = pairs.map((pair) => Number.parseInt(pair, 16));
    } else {
        const match = /^rgba?\(([^()]*)\)$/i.exec(value.replace(/\s/g, ''));
        if (!match) return null;
        const fields = match[1].split(',');
        if (fields.length < 3 || fields.length > 4 || !fields.every((part) => DECIMAL.test(part))) return null;
        const [r, g, b, alpha = 1] = fields.map(Number);
        if (![r, g, b, alpha].every(Number.isFinite)) return null;
        channels = [r, g, b, alpha * 255].map((part) => Math.round(Math.max(0, Math.min(255, part))));
    }
    const [r, g, b, a = '1'] = channels.map((part) => swiftNumber(part / 255));
    return `Color(.sRGB, red: ${r}, green: ${g}, blue: ${b}, opacity: ${a})`;
}

function splitCss(value, separator) {
    const parts = [];
    let start = 0;
    let depth = 0;
    for (let i = 0; i < value.length; i++) {
        const char = value[i];
        if (char === '(') depth++;
        else if (char === ')') depth = Math.max(0, depth - 1);
        else if (depth === 0 && separator.test(char)) {
            const part = value.slice(start, i).trim();
            if (part || separator.source === ',') parts.push(part);
            start = i + 1;
        }
    }
    const last = value.slice(start).trim();
    if (last || separator.source === ',') parts.push(last);
    return parts;
}

const gridTracks = (value) => splitCss(value, /\s/);

function gridColumnCount(tracks, depth = 0) {
    if (depth >= 8) return 1;
    let count = 0;
    for (const track of gridTracks(tracks)) {
        const repeat = /^repeat\((.*)\)$/is.exec(track);
        if (repeat) {
            const [times, pattern = ''] = splitCss(repeat[1], /,/);
            count += (Math.max(1, Number.parseInt(times, 10)) || 1) * gridColumnCount(pattern, depth + 1);
        } else {
            count++;
        }
        if (count >= 1024) return 1024;
    }
    return Math.max(1, count);
}

function gradientDirection(direction) {
    const ring = ['bottom', 'bottomLeading', 'leading', 'topLeading',
        'top', 'topTrailing', 'trailing', 'bottomTrailing'];
    const named = ['top', 'topright', 'right', 'bottomright', 'bottom', 'bottomleft', 'left', 'topleft'];
    const compact = direction.toLowerCase().replace(/\s/g, '');
    const degrees = Number(compact.slice(0, -3));
    const side = compact.slice(2).replace(/^(right|left)(top|bottom)$/, '$2$1');
    let slot = named.indexOf(side);
    if (compact.endsWith('deg') && Number.isFinite(degrees)) {
        slot = Math.round(((degrees % 360 + 360) % 360) / 45) % 8;
    }
    if (slot < 0) slot = 4;
    return [ring[slot], ring[(slot + 4) % 8]];
}

function linearGradient(value) {
    let direction;
    let colors;
    let droppedPositions;
    if (typeof value === 'string') {
        const args = /^linear-gradient\((.*)\)$/is.exec(value);
        if (!args) return null;
        const stops = splitCss(args[1], /,/);
        direction = /^(?:to\s|[+-]?[\d.]+deg$)/i.test(stops[0]) ? stops.shift() : '';
        const pieces = stops.map(gridTracks);
        colors = pieces.map(([token]) => swiftColor(token));
        droppedPositions = pieces.some((parts) => parts.length > 1);
    } else {
        if (!value || (value.kind != null && value.kind !== 'linear') ||
            !Number.isFinite(value.angle) || !Array.isArray(value.stops)) return null;
        direction = `${value.angle}deg`;
        colors = value.stops.map((stop) => swiftColor(stop?.color));
        droppedPositions = value.stops.some((stop) => stop?.position != null);
    }
    const [start, end] = gradientDirection(direction);
    if (colors.length < 2 || colors.some((color) => !color)) return null;
    return {
        expression: `LinearGradient(colors: [${colors.join(', ')}], startPoint: .${start}, endPoint: .${end})`,
        droppedPositions,
    };
}

function fullSize(size) {
    const compact = size.toLowerCase().replace(/\s/g, '');
    if (compact === 'contain' || compact === 'cover') return [true, true];
    const full = (axis) => axis === 'auto' || (axis.endsWith('%') && Number(axis.slice(0, -1)) === 100);
    const [x = 'auto', y = 'auto'] = gridTracks(size.toLowerCase());
    return [full(x), full(y)];
}

function hasAbsolutePhase(position) {
    const lengths = position.replace(/\s/g, '').matchAll(/([+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)(?:vmin|vmax|rem|rlh|px|em|vw|vh|cm|mm|in|pt|pc|lh)/gi);
    return [...lengths].some(([, amount]) => Number(amount) !== 0);
}

function materialPosition(position, axes) {
    const parts = gridTracks(position.toLowerCase());
    if (parts.length !== 2) return hasAbsolutePhase(position) || axes.includes(false);
    return parts.some((part, index) => {
        if (['left', 'top'].includes(part) || /^[+-]?(?:0+\.?0*|\.0+)(?:px|%)?$/.test(part)) return false;
        if (part.endsWith('%') && DECIMAL.test(part.slice(0, -1))) return !axes[index];
        return true;
    });
}

function background(paint, report) {
    const value = paint.backgroundGradients ?? paint.backgroundLinearGradient ?? paint.backgroundGradient;
    if (value != null) {
        const layers = typeof value === 'string' ? splitCss(value, /,/).filter(Boolean) : [value].flat();
        const painted = layers.flatMap((layer, index) => /^none$/i.test(layer) ? [] : [index]);
        const sizes = splitCss(paint.backgroundSize ?? 'auto', /,/);
        const positions = splitCss(paint.backgroundPosition ?? '', /,/);
        const axes = painted.map((index) => fullSize(sizes[index % sizes.length]));
        if (painted.length > 1) report('background-layers', 'Multiple background layers cannot use one LinearGradient');
        if (axes.some((pair) => pair.includes(false))) report('background-size', 'SwiftUI cannot tile gradients at the CSS background size');
        if (painted.some((index, ordinal) => materialPosition(positions[index % positions.length], axes[ordinal]))) {
            report('background-position', 'SwiftUI cannot preserve CSS background-layer phase');
        }
        const gradient = painted.length === 1 ? linearGradient(layers[painted[0]]) : null;
        if (gradient) {
            if (gradient.droppedPositions) report('gradient-stops', 'SwiftUI spaces color stops evenly', true);
            return gradient.expression;
        }
        if (painted.length) report('gradient', 'Background image is not one supported linear gradient; using flat fill');
    }
    return swiftColor(paint.backgroundColor);
}

function border(paint, radius, report) {
    const width = paint.borderWidth ?? paint.border?.width;
    const color = paint.borderColor ?? paint.border?.color;
    const widths = SIDES.map((side) => paint[`border${side}Width`] ?? width).filter((part) => part != null);
    const colors = SIDES.map((side) => paint[`border${side}Color`] ?? color).filter((part) => part != null);
    const stroke = swiftColor(colors[0]);
    const heaviest = Math.max(0, width ?? 0, ...widths);
    if (!stroke || heaviest <= 0) return null;
    if (new Set(widths).size > 1 || new Set(colors).size > 1) {
        report('per-side-border', 'Uniform overlay uses the heaviest border width and first color');
    }
    const shape = radius > 0 ? `RoundedRectangle(cornerRadius: ${length(radius)})` : 'Rectangle()';
    return `.overlay(${shape}.stroke(${stroke}, lineWidth: ${length(heaviest)}))`;
}

function transformModifiers(value, report) {
    const modifiers = [];
    const calls = gridTracks(value.toLowerCase());
    for (const name of ['rotate', 'scale', 'translate', 'translatex', 'translatey']) {
        const call = calls.find((part) => part.startsWith(name + '(') && part.endsWith(')'));
        if (!call) continue;
        const args = splitCss(call.slice(name.length + 1, -1), /,/).map(Number.parseFloat);
        if (!args.every(Number.isFinite)) continue;
        const [x, y] = args.map(length);
        if (name === 'rotate') modifiers.push(`.rotationEffect(.degrees(${x}))`);
        if (name === 'scale') modifiers.push(y === undefined ? `.scaleEffect(${x})` : `.scaleEffect(x: ${x}, y: ${y})`);
        if (name === 'translate') modifiers.push(`.offset(x: ${x}, y: ${y ?? '0'})`);
        if (name === 'translatex') modifiers.push(`.offset(x: ${x})`);
        if (name === 'translatey') modifiers.push(`.offset(y: ${x})`);
    }
    if (/skew|matrix|rotate3d|perspective/i.test(value)) {
        report('transform', 'SwiftUI 2D modifiers cannot preserve skew, matrix, or 3D transforms');
    }
    return modifiers;
}

function emitModifiers(write, layout, paint, report) {
    const frame = ['width', 'height'].filter((axis) => layout[axis] != null)
        .map((axis) => `${axis}: ${length(layout[axis])}`);
    if (frame.length) write(`.frame(${frame.join(', ')})`);
    const padding = layout.padding;
    const pads = SIDES.map((side) => layout['padding' + side] ??
        (typeof padding === 'number' ? padding : padding?.[side.toLowerCase()]) ?? 0);
    if (pads.some(Boolean)) {
        const [top, right, bottom, left] = pads.map(length);
        write(`.padding(EdgeInsets(top: ${top}, leading: ${left}, bottom: ${bottom}, trailing: ${right}))`);
    }
    const fill = background(paint, report);
    if (fill) write(`.background(${fill})`);
    const corners = ['TopLeft', 'TopRight', 'BottomRight', 'BottomLeft']
        .map((corner) => paint[`border${corner}Radius`]).filter((value) => value != null);
    const radius = paint.borderRadius ?? Math.max(0, ...corners);
    if (paint.borderRadius == null && new Set(corners).size > 1) {
        report('corner-radius', 'Uniform corner radius uses the largest corner', true);
    }
    if (radius > 0) write(`.cornerRadius(${length(radius)})`);
    const stroke = border(paint, radius, report);
    if (stroke) write(stroke);
    const shadows = Array.isArray(paint.boxShadow) ? paint.boxShadow : paint.boxShadow ? [paint.boxShadow] : [];
    const [shadow] = shadows;
    if (shadow?.inset) report('inset-shadow', 'SwiftUI .shadow cannot preserve an inset shadow');
    else if (shadow) {
        const color = swiftColor(shadow.color) ?? 'Color.black.opacity(0.33)';
        write(`.shadow(color: ${color}, radius: ${length((shadow.blurRadius ?? 0) / 2)}, x: ${length(shadow.offsetX ?? 0)}, y: ${length(shadow.offsetY ?? 0)})`);
    }
    if (shadows.length > 1) report('multi-shadow', 'Only the first box-shadow layer is emitted');
    if (paint.opacity < 1) write(`.opacity(${length(paint.opacity)})`);
    if (typeof paint.transform === 'string') {
        for (const modifier of transformModifiers(paint.transform, report)) write(modifier);
    }
    if (paint.mixBlendMode && paint.mixBlendMode !== 'normal') {
        const mode = paint.mixBlendMode.replace(/-([a-z])/g, (_, char) => char.toUpperCase());
        if (BLEND_MODES.has(mode)) write(`.blendMode(.${mode})`);
        else report('blend-mode', 'CSS mix-blend-mode has no corresponding SwiftUI BlendMode');
    }
}

function styledText(content, style, decoration) {
    const families = (style.fontFamily ?? '').match(/"[^"]*"|'[^']*'|[^,]+/g) ?? [];
    const family = families.map((value) => value.trim().replace(/^(['"])(.*)\1$/, '$2'))
        .find((value) => value && !GENERIC_FONTS.has(value.toLowerCase()));
    const modifiers = [];
    if (family) modifiers.push(`.font(.custom(${swiftString(family)}, size: ${length(style.fontSize ?? 14)}))`);
    else if (style.fontSize != null) modifiers.push(`.font(.system(size: ${length(style.fontSize)}))`);
    if (style.fontWeight != null) {
        const weights = ['ultraLight', 'thin', 'light', 'regular', 'medium', 'semibold', 'bold', 'heavy', 'black'];
        const index = Math.max(0, Math.min(8, Math.ceil((style.fontWeight - 150) / 100)));
        modifiers.push(`.fontWeight(.${weights[index]})`);
    }
    if (/^(?:italic$|oblique)/i.test(style.fontStyle ?? '')) modifiers.push('.italic()');
    const color = swiftColor(style.color);
    if (color) modifiers.push(`.foregroundColor(${color})`);
    if (decoration && style.textDecoration === 'underline') modifiers.push('.underline()');
    if (decoration && style.textDecoration === 'line-through') modifiers.push('.strikethrough()');
    if (style.letterSpacing != null) modifiers.push(`.kerning(${length(style.letterSpacing)})`);
    return `Text(${swiftString(content)})` + modifiers.join('');
}

function textSegments(content, style, runs) {
    if (runs.length === 0) return [styledText(content, style, false)];
    // Run offsets are UTF-8 bytes. Snap offsets inside a scalar back to its start.
    const bytes = Buffer.from(content);
    const snap = (offset) => {
        let byte = Math.max(0, Math.min(offset, bytes.length));
        while ((bytes[byte] & 0xc0) === 0x80) byte--;
        return byte;
    };
    const segments = [];
    let cursor = 0;
    function segment(start, end, format) {
        if (end > start) segments.push(styledText(bytes.toString('utf8', start, end), format, true));
    }
    for (const run of [...runs].sort((left, right) => left.start - right.start)) {
        if (!Number.isInteger(run.start) || !Number.isInteger(run.end) || run.end <= run.start) continue;
        const start = Math.max(cursor, snap(run.start));
        const end = snap(run.end);
        if (end <= start) continue;
        segment(cursor, start, style);
        segment(start, end, { ...style, ...run });
        cursor = end;
    }
    segment(cursor, bytes.length, style);
    return segments.length ? segments : [styledText(content, style, false)];
}

function reportCapture(paint, attributes, kind, report) {
    const paints = paint.backgroundColor != null || !!paint.backgroundGradient ||
        !!paint.backgroundLinearGradient || !!paint.backgroundGradients?.length ||
        (paint.borderWidth ?? paint.border?.width) > 0 ||
        SIDES.some((side) => paint[`border${side}Width`] > 0);
    const coordinates = ['dpr', 'left_px', 'top_px', 'right_px', 'bottom_px']
        .map((key) => attributes['browser_box_paint_' + key])
        .map((part) => typeof part === 'number' || DECIMAL.test(part ?? '') ? Number(part) : NaN);
    const [dpr, left, top, right, bottom] = coordinates;
    if (paints && coordinates.every(Number.isFinite) && dpr > 0 && right > left && bottom > top) {
        report('browser-box-paint-rect', 'Captured browser CSS-edge paint geometry has no SwiftUI raster equivalent');
    }
    if (['dpr', 'origin_x_px', 'origin_y_px'].some((key) => Object.hasOwn(attributes, 'captured_raster_' + key))) {
        report('captured-raster-origin', 'SwiftUI cannot preserve the captured browser raster destination');
    }
    if (kind === 'knob' && ['r_out', 'w', 'color', 'outline_color', 'outline_w']
        .some((key) => Object.hasOwn(attributes, 'knob_ind_' + key))) {
        report('knob-captured-indicator', 'Captured pointer geometry and outline cannot be represented by PulpKnob');
    }
}

function emitGroups(items, depth, write, emit) {
    if (items.length <= 10) {
        for (const item of items) emit(item, depth);
        return;
    }
    // Recursion keeps every ViewBuilder at ten direct children or fewer.
    const size = Math.ceil(items.length / 10);
    for (let start = 0; start < items.length; start += size) {
        write(depth, 'Group {');
        emitGroups(items.slice(start, start + size), depth + 1, write, emit);
        write(depth, '}');
    }
}

function distribute(items, justify, report) {
    if (items.length === 0 || !['space-between', 'space-around', 'flex-end'].includes(justify)) return items;
    const around = justify === 'space-around';
    const between = justify === 'space-between';
    const output = [];
    if (around || !between) output.push(null);
    for (const item of items) {
        if (output.length > (around ? 1 : 0) && (around || between)) output.push(null);
        output.push(item);
    }
    if (around || (between && items.length === 1)) output.push(null);
    if (output.length > 10) {
        report('flex-justify', 'Too many children to interleave Spacers within the ViewBuilder arity limit');
        return items;
    }
    report('flex-justify', 'Spacer distribution depends on the space offered by the parent', true);
    return output;
}

function assetReference(properties, extension, attributes) {
    for (const key of ['srcAssetId', 'backgroundImageAssetId', 'hrefAssetId']) {
        if (attributes[key]) return attributes[key];
    }
    const fallback = Object.keys(attributes).sort().find((key) => key.endsWith('AssetId') && attributes[key]);
    return (fallback && attributes[fallback]) || properties.image?.source || extension?.assetRef;
}

const CONTROL_VIEWS = new Map([
    ['knob', 'PulpKnob'], ['fader', 'PulpSlider'], ['toggle', 'PulpToggle'], ['checkbox', 'PulpToggle'],
    ['meter', 'PulpMeter'], ['xy_pad', 'PulpXYPad'], ['waveform', 'PulpWaveform'], ['spectrum', 'PulpSpectrum'],
]);
const CONTROL_TYPES = new Map([
    ['toggle_button', 'toggle'], ['switch', 'toggle'], ['slider', 'fader'], ['range', 'fader'],
    ['pan', 'fader'], ['panner', 'fader'], ['xypad', 'xy_pad'],
]);
const AUDIO_TYPES = new Map([
    ['switch', 'toggle'], ['xypad', 'xy_pad'], ['xy-pad', 'xy_pad'],
    ['select', 'selector'], ['segmented', 'selector'],
]);
const ROUTE_PAYLOAD = [
    'pulpParamKey', 'pulpParamKeyX', 'pulpParamKeyY', 'pulpMeterSource', 'pulpMeterChannel',
    'pulpMeterValueKey', 'pulpWaveformShape', 'pulpValueKey', 'pulpHostAction',
];

function controlKind(type, audioType, attributes) {
    if (attributes.native_theme === 'native') {
        const ua = attributes.ua_control;
        if (ua === 'checkbox' || ua === 'radio') return 'checkbox';
        if (ua === 'range' || ua === 'button') return null;
    }
    const audioId = typeof audioType === 'string' ? audioType.toLowerCase() : '';
    const audioKind = AUDIO_TYPES.get(audioId) ?? audioId;
    if (CONTROL_VIEWS.has(audioKind) && audioKind !== 'checkbox') return audioKind;
    if (audioKind === 'selector' || audioKind === 'stepper') return null;
    if (type === 'input') {
        const subtype = attributes.type ?? attributes.inputType ?? attributes.html_type;
        if (typeof subtype !== 'string') return null;
        const lower = subtype.toLowerCase();
        return lower === 'range' ? 'fader' : lower === 'checkbox' ? 'checkbox' : null;
    }
    const kind = CONTROL_TYPES.get(type) ?? type;
    return CONTROL_VIEWS.has(kind) ? kind : null;
}

const nonempty = (value) => typeof value === 'string' && value !== '';

function resolveControlName(node, kind, attributes, label, report) {
    const attr = (key) => nonempty(attributes[key]) ? attributes[key] : '';
    const key = attr('pulpParamKey');
    const meterKey = attr('pulpMeterValueKey');
    const route = attr('pulpRouteId');
    const anchor = node.properties.stableAnchorId ?? node.identity.semanticId;
    let hasInput;
    switch (kind) {
        case 'knob': case 'fader': case 'toggle': case 'checkbox':
            hasInput = key;
            break;
        case 'xy_pad':
            hasInput = attr('pulpParamKeyX') && attr('pulpParamKeyY');
            break;
        case 'meter':
            hasInput = meterKey || (attr('pulpMeterSource') && attr('pulpMeterChannel'));
            break;
        case 'waveform':
            hasInput = key && attr('pulpWaveformShape');
            break;
        default:
            hasInput = false;
    }
    if (route && hasInput && nonempty(anchor)) return label || key || meterKey;

    const needsRoute = ROUTE_PAYLOAD.some(attr);
    if (!route) {
        if (needsRoute) report('native-binding-missing-route',
            'binding metadata has no pulpRouteId, so no binding callback was installed', true);
    } else if (needsRoute || attr('pulpInitialValue')) {
        if (!nonempty(anchor)) report('native-binding-missing-anchor',
            'binding metadata cannot bind without a stable anchor', true);
        else report('native-binding-not-applied',
            'binding metadata did not match the materialized widget type or required fields', true);
    }
    return '';
}

function controlValue(audio, capturedValue) {
    const float = (value, fallback) => {
        if (typeof value === 'string' && DECIMAL.test(value.trim())) value = Number(value);
        const rounded = typeof value === 'number' ? Math.fround(value) : NaN;
        return Number.isFinite(rounded) ? rounded : fallback;
    };
    const min = float(audio?.min, 0);
    const max = float(audio?.max, 1);
    const initial = float(audio?.default, 0.5);
    const fallback = max > min ? Math.fround(initial - min) / Math.fround(max - min) : initial;
    return Math.max(0, Math.min(1, float(capturedValue, fallback)));
}

function emitControl(write, depth, node, { kind, audio, attributes }, report) {
    const label = (nonempty(audio?.label) && audio.label) || node.name || '';
    const name = resolveControlName(node, kind, attributes, label, report);
    const parameter = name ? 'p' :
        '.detached(name: ' + swiftString(label) + ', normalizedValue: ' + length(controlValue(audio, attributes.value)) + ')';
    const layout = node.properties.layout;
    const paint = node.properties.paint;
    const size = kind === 'knob' ? ', size: ' + length(layout?.width ?? paint?.width ?? layout?.height ?? paint?.height ?? 60) : '';
    const expression = CONTROL_VIEWS.get(kind) + '(parameter: ' + parameter + size + ')';
    if (!name) {
        write(depth, expression);
        write(depth + 1, '.allowsHitTesting(false)');
        return;
    }
    if (kind === 'xy_pad') {
        report('swiftui-xypad-single-axis',
            'xy_pad binds its X axis to the one parameter the IR carries; the Y axis is unbound visual state', true);
    }
    if (kind === 'waveform') {
        report('swiftui-static-visualizer',
            'waveform has no audio buffer in a baked import; rendered as a static shape scaled by the bound parameter', true);
    }
    const literal = swiftString(name);
    write(depth, 'switch resolver.resolveParameter(named: ' + literal + ') {');
    write(depth, 'case .resolved(let p): ' + expression);
    write(depth, 'case .missing:');
    write(depth + 1, 'Text("⚠︎ missing parameter: \\(' + literal + ')")');
    write(depth + 2, '.font(.caption).foregroundColor(.red)');
    write(depth, 'case .duplicate:');
    write(depth + 1, 'Text("⚠︎ duplicate parameter: \\(' + literal + ')")');
    write(depth + 2, '.font(.caption).foregroundColor(.orange)');
    write(depth, '}');
}

/**
 * Lower a canonical DesignIR tree to a SwiftUI View and report fidelity losses.
 * Each emitted child gets its own opaque view expression for Swift type checking.
 */
export function generateSwiftUI(document, {
    rootViewName = 'ImportedPulpView', indentSpaces = 4, includeComments = true,
} = {}) {
    validateDesignIR(document, { throwOnError: true });
    if (typeof rootViewName !== 'string' || typeof includeComments !== 'boolean' ||
        !Number.isInteger(indentSpaces) || indentSpaces < 0 || indentSpaces > 16) {
        throw new TypeError('Invalid SwiftUI view options');
    }
    const fidelity = [];
    const assets = new Map(document.assets.map((asset) => [asset.id, asset]));
    const hashes = new Map(document.assets.filter((asset) => asset.contentHash)
        .map((asset) => [asset.contentHash, asset]));
    const lines = [];
    const subtrees = new Map();
    const controls = new Map();

    function collectSubtrees(node) {
        if (node.kind === 'text' || node.kind === 'label') return;
        const extension = node.extensions?.[FIGMA];
        const { audioWidget, audio = audioWidget, attributes } = node.properties;
        const capture = { ...extension?.unmaterialized?.attributes, ...attributes };
        const type = extension?.sourceKind ?? node.properties.pulpSourceType ?? node.kind;
        const kind = controlKind(type, audio?.type ?? audio?.kind ?? audio, capture);
        if (kind) {
            controls.set(node, { kind, audio, attributes: capture });
            return;
        }
        for (const child of node.children) {
            subtrees.set(child, `pulpImportedNode${subtrees.size}`);
            collectSubtrees(child);
        }
    }

    const write = (depth, line) => lines.push(' '.repeat(depth * indentSpaces) + line);

    function emitNode(node, depth) {
        const { layout = {}, paint: sourcePaint = {}, text: style = {}, attributes = {} } = node.properties;
        const extension = node.extensions?.[FIGMA];
        const capture = { ...extension?.unmaterialized?.attributes, ...attributes };
        const preserved = extension?.unmaterialized?.style;
        const paint = {
            backgroundGradient: preserved?.background_gradient,
            backgroundSize: preserved?.background_size,
            backgroundPosition: preserved?.background_position,
            ...sourcePaint,
            opacity: sourcePaint.opacity ?? node.compositing?.opacity,
            mixBlendMode: sourcePaint.mixBlendMode ?? node.compositing?.blendMode,
        };
        const position = layout.position ?? preserved?.position;
        const absolute = position === 'absolute';
        const name = node.name ?? '';
        const reportIssue = (kind, detail, informational = false) => fidelity.push({
            node_id: node.identity.sourceId ?? name, node_name: name, kind, detail, informational,
        });
        const report = (kind, detail, informational) => reportIssue('swiftui-' + kind, detail, informational);
        const control = controls.get(node);
        if (includeComments && name) {
            write(depth, '// ' + name.replace(/[\x00-\x1f\u007f\u2028\u2029]/g, ' '));
        }
        reportCapture(paint, capture, control?.kind ?? extension?.sourceKind ?? node.kind, report);
        if (node.kind === 'text' || node.kind === 'label') {
            const runs = style.runs ?? extension?.sourceFields?.runs ?? [];
            const content = node.text ?? '';
            swiftString(content); // Check scalar validity before UTF-8 conversion.
            const [first, ...rest] = textSegments(content, style, runs);
            write(depth, first);
            for (const segment of rest) write(depth + 1, '+ ' + segment);
            return;
        }

        if (control) {
            emitControl(write, depth, node, control, reportIssue);
            return;
        }

        const children = node.children.map((child) => `self.${subtrees.get(child)}`);
        const emitChildren = (items) => emitGroups(items, depth + 1, write,
            (item, at) => write(at, item ?? 'Spacer()'));
        const modifier = (line) => write(depth + 1, line);
        const mods = () => emitModifiers(modifier, layout, paint, report);
        const offset = () => {
            if (!absolute) return;
            modifier(`.offset(x: ${length(layout.x ?? 0)}, y: ${length(layout.y ?? 0)})`);
            report('absolute-position', 'Absolute position is approximated by an offset from natural position');
        };

        if (node.kind === 'button' || node.kind === 'text_button') {
            write(depth, 'Button(action: {}) {');
            if (children.length) emitChildren(children);
            else write(depth + 1, `Text(${swiftString(node.text || name)})`);
            write(depth, '}');
            mods();
            report('inert-button', 'No action target in the design; generated with an empty action', true);
            return;
        }

        const ref = assetReference(node.properties, extension, capture);
        if (['image', 'image_view'].includes(node.kind) && !children.length && ref) {
            const asset = assets.get(ref) ?? hashes.get(ref);
            const id = asset?.id ?? ref;
            const uri = asset?.uri ?? '';
            if (/^https?:\/\//.test(uri)) {
                write(depth, `AsyncImage(url: URL(string: ${swiftString(uri)})) { image in`);
                write(depth + 1, 'image.resizable().scaledToFit()');
                write(depth, '} placeholder: {');
                write(depth + 1, 'Color.gray.opacity(0.1)');
                write(depth, '}');
            } else {
                write(depth, `Image(${swiftString(id)})`);
                modifier('.resizable()');
                modifier('.scaledToFit()');
                if (/^(?:data|blob|memory|resource):/.test(uri)) {
                    report('inline-asset', `Extract image '${id}' into the asset catalog before use`);
                } else {
                    report('bundled-asset', `Add image '${id}' to the asset catalog under that name`, true);
                }
            }
            mods();
            return;
        }

        if (node.kind !== 'view' && children.length === 0) {
            write(depth, 'Color.clear');
            mods();
            report('unsupported-view', `No SwiftUI lowering for ${node.kind}; preserved its footprint`);
            return;
        }
        if (node.kind !== 'view') report('unsupported-view', `Lowered ${node.kind} as a container`);
        const grid = layout.display === 'grid' || layout.gridTemplateColumns != null || layout.gridTemplateRows != null;
        const gap = layout.gap ?? 0;
        if (grid) {
            const columns = gridColumnCount(layout.gridTemplateColumns ?? '');
            const columnGap = layout.columnGap ?? gap;
            const spacing = columnGap > 0 ? `, spacing: ${length(columnGap)}` : '';
            const column = `GridItem(.flexible()${spacing})`;
            write(depth, `LazyVGrid(columns: [${Array(columns).fill(column).join(', ')}], spacing: ${length(layout.rowGap ?? gap)}) {`);
            emitChildren(children.length ? children : ['EmptyView()']);
            write(depth, '}');
            mods();
            offset();
            report('grid-tracks', `Approximated grid tracks with ${columns} equal flexible columns`, true);
            if (node.children.some(({ properties }) => properties.layout?.gridColumn || properties.layout?.gridRow)) {
                report('grid-placement', 'LazyVGrid drops explicit grid placement and flows children in source order');
            }
            return;
        }

        if (layout.wrap === true || layout.wrap === 'wrap') {
            report('flex-wrap', 'SwiftUI stacks keep children on a single axis');
        }
        const row = layout.direction === 'row';
        const stack = row ? 'HStack' : 'VStack';
        const align = layout.align;
        let alignment = '';
        if (align === 'flex-start') alignment = row ? 'alignment: .top, ' : 'alignment: .leading, ';
        if (align === 'flex-end') alignment = row ? 'alignment: .bottom, ' : 'alignment: .trailing, ';
        if (align === 'stretch') report('align-stretch', 'Content-sized stack uses center alignment', true);
        write(depth, `${stack}(${alignment}spacing: ${length(gap)}) {`);
        emitChildren(children.length ? distribute(children, layout.justify, report) : ['EmptyView()']);
        write(depth, '}');
        mods();
        offset();
    }

    if (includeComments) write(0, '// Generated SwiftUI view from DesignIR');
    collectSubtrees(document.root);
    const typeName = viewTypeName(rootViewName);
    lines.push('import SwiftUI');
    if (controls.size) {
        lines.push('import PulpSwift', '',
            'public struct ' + typeName + '<Resolver: PulpParameterResolving & ObservableObject>: View {');
        write(1, '@ObservedObject private var resolver: Resolver');
        lines.push('');
        write(1, 'public init(resolver: Resolver) {');
        write(2, 'self.resolver = resolver');
        write(1, '}');
    } else {
        lines.push('', 'public struct ' + typeName + ': View {');
        write(1, 'public init() {}');
    }
    lines.push('');
    write(1, 'public var body: some View {');
    emitNode(document.root, 2);
    write(1, '}');
    for (const [node, name] of subtrees) {
        lines.push('');
        write(1, '@ViewBuilder');
        write(1, `private var ${name}: some View {`);
        emitNode(node, 2);
        write(1, '}');
    }
    lines.push('}', '');
    return { swiftSource: lines.join('\n'), fidelity };
}
