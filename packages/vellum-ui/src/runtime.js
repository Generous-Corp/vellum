import { services } from './services.js';
import { utf8ByteLength } from './utf8.js';
import {
    adoptLiveEffects,
    cloneEffect,
    registerEffect,
    scheduleCommittedEffects,
} from './effects.js';
import {
    MAX_FLOAT32,
    MAX_DESIGN_TOKENS as MAXIMUM_TOKENS,
    MAX_PATH_DASHES as MAXIMUM_PATH_DASHES,
    MAX_PATH_DATA_BYTES as MAXIMUM_PATH_DATA_LENGTH,
    MAX_PLOT_AUDIO_CHANNEL as MAXIMUM_PLOT_AUDIO_CHANNEL,
    MAX_PLOT_SLOTS as MAXIMUM_PLOT_SLOTS,
    MAX_PLOT_STROKE as MAXIMUM_PLOT_STROKE,
    MAX_GRADIENT_STOPS,
    MAX_SOURCE_ANCHOR_BYTES,
    MAX_SOURCE_FILE_BYTES,
    MAX_TEXT_INPUT_BYTES as MAXIMUM_TEXT_INPUT_LENGTH,
    MAX_VECTOR_GROUP_DEPTH as MAXIMUM_VECTOR_GROUP_DEPTH,
    MAX_VECTOR_OPS as MAXIMUM_VECTOR_OPS,
} from './limits.generated.js';

const ELEMENT = Symbol.for('vellum.element');
const FRAGMENT = Symbol.for('vellum.fragment');
const PROTOCOL = 'vellum.authoring-host.v1';
const ASYNC_HOST_PROTOCOL = 'vellum.authoring-host.v2';
const SNAPSHOT_SCHEMA = 'vellum.authoring-state.v1';
const TEXT_INPUT_PRIMITIVE_VERSION = 1;
const MAXIMUM_TEXT_INPUT_PLACEHOLDER_LENGTH = 1024;
const HEX_COLOR = /^#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?$/;
const INTRINSIC_TYPES = new Set([
    'view', 'stack', 'text', 'text-run', 'text-input', 'button', 'image', 'canvas', 'custom',
    'path', 'vector', 'plot',
]);

let renderingRuntime = null;

function assertPlainJson(value, path = 'value', ancestors = new Set()) {
    if (value === null || ['string', 'boolean'].includes(typeof value)) return;
    if (typeof value === 'number') {
        if (!Number.isFinite(value)) throw new TypeError(`${path} must be finite`);
        return;
    }
    if (typeof value !== 'object') throw new TypeError(`${path} is not JSON-serializable`);
    if (ancestors.has(value)) throw new TypeError(`${path} contains a cycle`);
    const symbols = Object.getOwnPropertySymbols(value);
    if (symbols.length > 0) throw new TypeError(`${path} contains symbol properties`);
    ancestors.add(value);
    if (Array.isArray(value)) {
        const names = Object.getOwnPropertyNames(value);
        const indexes = names.filter((name) => name !== 'length');
        if (indexes.length !== value.length ||
            indexes.some((name, index) => name !== String(index))) {
            throw new TypeError(`${path} must be a dense array without extra properties`);
        }
        for (const name of names) {
            if (name === 'length') continue;
            const descriptor = Object.getOwnPropertyDescriptor(value, name);
            if (!descriptor?.enumerable || descriptor.get || descriptor.set) {
                throw new TypeError(`${path}[${name}] has unsupported property semantics`);
            }
        }
        value.forEach((item, index) => assertPlainJson(item, `${path}[${index}]`, ancestors));
    } else {
        const prototype = Object.getPrototypeOf(value);
        if (prototype !== Object.prototype && prototype !== null) {
            throw new TypeError(`${path} must be a plain object`);
        }
        for (const name of Object.getOwnPropertyNames(value)) {
            const descriptor = Object.getOwnPropertyDescriptor(value, name);
            if (!descriptor?.enumerable || descriptor.get || descriptor.set) {
                throw new TypeError(`${path}.${name} has unsupported property semantics`);
            }
            assertPlainJson(descriptor.value, `${path}.${name}`, ancestors);
        }
    }
    ancestors.delete(value);
}

function canonicalize(value) {
    if (value === null || typeof value !== 'object') return value;
    if (Array.isArray(value)) return value.map(canonicalize);
    const output = Object.create(null);
    for (const key of Object.keys(value).sort()) output[key] = canonicalize(value[key]);
    return output;
}

function stableStringify(value) {
    assertPlainJson(value);
    return JSON.stringify(canonicalize(value));
}

function cloneJson(value, path = 'value') {
    assertPlainJson(value, path);
    return JSON.parse(stableStringify(value));
}

function freezeJson(value) {
    if (value && typeof value === 'object') {
        for (const item of Object.values(value)) freezeJson(item);
        Object.freeze(value);
    }
    return value;
}

function durableValue(value, path) {
    return freezeJson(cloneJson(value, path));
}

function fnv1a32(value) {
    let hash = 0x811c9dc5;
    for (let index = 0; index < value.length; index += 1) {
        hash ^= value.charCodeAt(index);
        hash = Math.imul(hash, 0x01000193);
    }
    return (hash >>> 0).toString(36);
}

function flattenChildren(value, output = []) {
    if (Array.isArray(value)) {
        for (const child of value) flattenChildren(child, output);
    } else if (value !== null && value !== undefined && value !== false && value !== true) {
        output.push(value);
    }
    return output;
}

const escapedAscii = Array.from({ length: 128 }, (_, code) => code.toString(16).padStart(4, '0'));

function escapedIdentity(value) {
    const text = String(value);
    let encoded = `${text.length}:`;
    for (let index = 0; index < text.length; index += 1) {
        const code = text.charCodeAt(index);
        encoded += escapedAscii[code] ?? code.toString(16).padStart(4, '0');
    }
    return encoded;
}

function elementPath(parent, child, index) {
    if (child && child.$$typeof === ELEMENT) {
        if (child.props.key !== undefined) return `${parent}/key:${escapedIdentity(child.props.key)}`;
        if (typeof child.props.id === 'string' && child.props.id.length > 0) {
            return `${parent}/id:${escapedIdentity(child.props.id)}`;
        }
    }
    return `${parent}/index:${index}`;
}

export function jsx(type, properties = {}, key) {
    const props = properties == null ? {} : { ...properties };
    if (key !== undefined) props.key = key;
    return Object.freeze({ $$typeof: ELEMENT, type, props: Object.freeze(props) });
}

export const jsxs = jsx;
export const Fragment = FRAGMENT;

function primitive(type) {
    const component = function VellumPrimitive(properties = {}) {
        return jsx(type, properties);
    };
    component.displayName = `Vellum.${type}`;
    return component;
}

export const View = primitive('view');
export const Stack = primitive('stack');
export const Text = primitive('text');
export const TextRun = primitive('text-run');
export const Button = primitive('button');
export const Image = primitive('image');
export const Canvas = primitive('canvas');
export const Path = primitive('path');
export const Vector = primitive('vector');
export const Plot = primitive('plot');
export function TextInput(properties = {}) {
    return jsx('text-input', { ...properties, primitiveVersion: TEXT_INPUT_PRIMITIVE_VERSION });
}
TextInput.displayName = 'Vellum.TextInput';

export function CustomComponent({ component, properties = {}, fallback, children, ...rest } = {}) {
    if (typeof component !== 'string' || !/^[a-z][a-z0-9-]{0,63}$/.test(component)) {
        throw new TypeError('CustomComponent component must be a lowercase declared identifier');
    }
    if (fallback !== undefined && children !== undefined) {
        throw new TypeError('CustomComponent accepts fallback or children, not both');
    }
    return jsx('custom', {
        ...rest,
        component,
        properties: durableValue(properties, `CustomComponent(${component}).properties`),
        children: fallback ?? children ?? null,
    });
}

function activeHook(kind) {
    if (renderingRuntime === null || renderingRuntime.renderState === null ||
        renderingRuntime.renderState.frameStack.length === 0) {
        throw new Error(`${kind} must be called while rendering a mounted Vellum component`);
    }
    const runtime = renderingRuntime;
    const state = runtime.renderState;
    const frameId = state.frameStack[state.frameStack.length - 1];
    const frame = state.frames.get(frameId);
    const index = frame.cursor++;
    return { runtime, state, frameId, frame, index };
}

export function useState(initialValue) {
    const { runtime, frameId, frame, index } = activeHook('useState');
    if (index >= frame.hooks.length) {
        if (frame.established) throw new Error(`hook order changed in ${frameId}`);
        const initial = typeof initialValue === 'function' ? initialValue() : initialValue;
        frame.hooks.push({ kind: 'state', value: durableValue(initial, `${frameId}[${index}]`) });
    }
    const record = frame.hooks[index];
    if (record.kind !== 'state') throw new Error(`hook kind changed in ${frameId}`);
    const setValue = (nextValue) => {
        if (runtime.renderState !== null) throw new Error('state cannot change during render');
        const frames = runtime.mutationFrames ?? runtime.frames;
        const target = frames.get(frameId)?.hooks[index];
        if (!target || target.kind !== 'state') throw new Error('state hook is no longer mounted');
        const next = typeof nextValue === 'function' ? nextValue(target.value) : nextValue;
        target.value = durableValue(next, `${frameId}[${index}]`);
        runtime.markDirty('state');
    };
    return [record.value, setValue];
}

export function useMemo(factory, dependencies) {
    const { frameId, frame, index } = activeHook('useMemo');
    const nextDependencies = Array.isArray(dependencies) ? [...dependencies] : null;
    if (index >= frame.hooks.length) {
        if (frame.established) throw new Error(`hook order changed in ${frameId}`);
        frame.hooks.push({ kind: 'memo', initialized: false, value: undefined, dependencies: null });
    }
    const record = frame.hooks[index];
    if (record.kind !== 'memo') throw new Error(`hook kind changed in ${frameId}`);
    const unchanged = record.initialized && nextDependencies && record.dependencies &&
        record.dependencies.length === nextDependencies.length &&
        record.dependencies.every((value, item) => Object.is(value, nextDependencies[item]));
    if (!unchanged) {
        record.value = factory();
        record.dependencies = nextDependencies;
        record.initialized = true;
    }
    return record.value;
}

/**
 * Binds the handler a defined command runs while this component is mounted.
 * The host invokes it like a press: inside a dispatch, so state the handler
 * sets is rendered. One component binds a given command per render.
 */
export function useCommand(command, handler) {
    const runtime = renderingRuntime;
    if (runtime === null || runtime.renderState === null ||
        runtime.renderState.frameStack.length === 0) {
        throw new Error('useCommand can only be called while rendering a component');
    }
    if (typeof command !== 'string' || command.length === 0) {
        throw new TypeError('useCommand requires a command id');
    }
    if (typeof handler !== 'function') {
        throw new TypeError('useCommand requires a handler function');
    }
    const action = `command:${command}`;
    if (runtime.renderState.handlers.has(action)) {
        throw new Error(`command is already bound in this render: ${command}`);
    }
    runtime.renderState.handlers.set(action, handler);
}

export function useEffect(effect, dependencies) {
    const { frameId, frame, index } = activeHook('useEffect');
    registerEffect(frame, frameId, index, effect, dependencies);
}

function paintStyleObject(value, path, allowed) {
    if (value === null || typeof value !== 'object' || Array.isArray(value) ||
        (Object.getPrototypeOf(value) !== Object.prototype &&
         Object.getPrototypeOf(value) !== null)) {
        throw new TypeError(`${path} must be a plain object`);
    }
    if (Object.getOwnPropertySymbols(value).length > 0) {
        throw new TypeError(`${path} contains symbol properties`);
    }
    const names = Object.getOwnPropertyNames(value);
    for (const name of names) {
        const descriptor = Object.getOwnPropertyDescriptor(value, name);
        if (!descriptor?.enumerable || descriptor.get || descriptor.set) {
            throw new TypeError(`${path}.${name} has unsupported property semantics`);
        }
    }
    if (names.some((name) => !allowed.includes(name))) {
        throw new TypeError(`${path} contains unsupported properties`);
    }
    return value;
}

function finitePaintNumber(value, path, { optional = false, nonNegative = false } = {}) {
    if (value === undefined && optional) return;
    if (typeof value !== 'number' || !Number.isFinite(value) ||
        (nonNegative && value < 0)) {
        throw new TypeError(`${path} must be a ${nonNegative ? 'non-negative ' : ''}finite number`);
    }
}

const GRADIENT_KINDS = ['linear', 'radial', 'two-circle-radial', 'conic'];
const GRADIENT_SPREADS = ['pad', 'repeat', 'reflect'];
const GRADIENT_INTERPOLATIONS = ['srgb', 'linear-srgb', 'oklab'];
const GRADIENT_COLOR_SPACES = ['srgb', 'linear-srgb', 'display-p3'];
// The gradient kinds each geometry field applies to; the native renderer
// refuses a field set on any other kind rather than ignore it.
const GRADIENT_KIND_FIELDS = [
    ['angle', ['linear', 'conic']],
    ['centerX', ['radial', 'two-circle-radial', 'conic']],
    ['centerY', ['radial', 'two-circle-radial', 'conic']],
    ['focalX', ['two-circle-radial']],
    ['focalY', ['two-circle-radial']],
];

function gradientKeyword(value, path, allowed) {
    if (value !== undefined && !allowed.includes(value)) {
        throw new TypeError(`${path} must be one of ${allowed.join(', ')}`);
    }
}

function validateLinearGradient(value, path, { coincidentStops = false } = {}) {
    const gradient = paintStyleObject(value, path, [
        'kind', 'angle', 'repeating', 'repeatLength', 'spread', 'interpolation', 'colorSpace',
        'centerX', 'centerY', 'radiusX', 'radiusY', 'focalX', 'focalY', 'startRadius',
        'endRadius', 'stops',
    ]);
    gradientKeyword(gradient.kind, `${path}.kind`, GRADIENT_KINDS);
    const kind = gradient.kind ?? 'linear';
    for (const [field, kinds] of GRADIENT_KIND_FIELDS) {
        if (gradient[field] !== undefined && !kinds.includes(kind)) {
            throw new TypeError(`${path}.${field} does not apply to a ${kind} gradient`);
        }
    }
    finitePaintNumber(gradient.angle, `${path}.angle`, {
        optional: gradient.kind !== undefined && gradient.kind !== 'linear',
    });
    if (gradient.repeating !== undefined && typeof gradient.repeating !== 'boolean') {
        throw new TypeError(`${path}.repeating must be boolean`);
    }
    finitePaintNumber(
        gradient.repeatLength, `${path}.repeatLength`, { optional: true, nonNegative: true });
    gradientKeyword(gradient.spread, `${path}.spread`, GRADIENT_SPREADS);
    if (gradient.spread !== undefined && gradient.repeating !== undefined &&
        gradient.repeating !== (gradient.spread !== 'pad')) {
        throw new TypeError(`${path}.repeating contradicts ${path}.spread`);
    }
    gradientKeyword(gradient.interpolation, `${path}.interpolation`, GRADIENT_INTERPOLATIONS);
    gradientKeyword(gradient.colorSpace, `${path}.colorSpace`, GRADIENT_COLOR_SPACES);
    for (const name of ['centerX', 'centerY', 'focalX', 'focalY']) {
        finitePaintNumber(gradient[name], `${path}.${name}`, { optional: true });
    }
    for (const name of ['radiusX', 'radiusY', 'startRadius', 'endRadius']) {
        finitePaintNumber(gradient[name], `${path}.${name}`, { optional: true, nonNegative: true });
    }
    if (!Array.isArray(gradient.stops) ||
        gradient.stops.length < 2 || gradient.stops.length > MAX_GRADIENT_STOPS) {
        throw new TypeError(`${path}.stops must contain between 2 and ${MAX_GRADIENT_STOPS} stops`);
    }
    let previous = -1;
    for (let index = 0; index < gradient.stops.length; index += 1) {
        const stopPath = `${path}.stops[${index}]`;
        const stop = paintStyleObject(gradient.stops[index], stopPath, ['position', 'color']);
        finitePaintNumber(stop.position, `${stopPath}.position`);
        if (stop.position < 0 || stop.position > 1 ||
            (coincidentStops ? stop.position < previous : stop.position <= previous) ||
            typeof stop.color !== 'string' ||
            !/^#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?$/.test(stop.color)) {
            throw new TypeError(`${stopPath} requires an increasing position and hex color`);
        }
        previous = stop.position;
    }
    return cloneJson(gradient, path);
}

function validateBoxShadow(value, path) {
    if (Array.isArray(value)) {
        if (value.length === 0 || value.length > 8) {
            throw new TypeError(`${path} must contain between 1 and 8 shadows`);
        }
        return value.map((shadow, index) => validateBoxShadowEntry(shadow, `${path}[${index}]`));
    }
    return validateBoxShadowEntry(value, path);
}

function validateBoxShadowEntry(value, path) {
    const shadow = paintStyleObject(
        value, path, ['offsetX', 'offsetY', 'blurRadius', 'spreadRadius', 'color', 'inset']);
    if (shadow.inset !== undefined && typeof shadow.inset !== 'boolean') {
        throw new TypeError(`${path}.inset must be a boolean`);
    }
    for (const name of ['offsetX', 'offsetY']) {
        finitePaintNumber(shadow[name], `${path}.${name}`, { optional: true });
    }
    for (const name of ['blurRadius', 'spreadRadius']) {
        finitePaintNumber(
            shadow[name], `${path}.${name}`, { optional: true, nonNegative: true });
    }
    if (typeof shadow.color !== 'string' ||
        !/^#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?$/.test(shadow.color)) {
        throw new TypeError(`${path}.color must be a hex color`);
    }
    return cloneJson(shadow, path);
}

function validateBorder(value, path) {
    const border = paintStyleObject(value, path, ['width', 'style', 'color']);
    finitePaintNumber(border.width, `${path}.width`, { optional: true, nonNegative: true });
    if (border.style !== undefined && border.style !== 'solid') {
        throw new TypeError(`${path}.style must be solid`);
    }
    if (typeof border.color !== 'string' ||
        !/^#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?$/.test(border.color)) {
        throw new TypeError(`${path}.color must be a hex color`);
    }
    return cloneJson(border, path);
}

function pathKeyword(value, path, names) {
    if (value !== undefined && !names.includes(value)) {
        throw new TypeError(`${path} must be one of ${names.join(', ')}`);
    }
    return value;
}

function validatePath(properties, path) {
    if (typeof properties.d !== 'string' || utf8ByteLength(properties.d) > MAXIMUM_PATH_DATA_LENGTH) {
        throw new TypeError(
            `${path}.Path d must be SVG path data of at most ` +
            `${MAXIMUM_PATH_DATA_LENGTH} UTF-8 bytes`,
        );
    }
    const output = { d: properties.d };
    const fillRule = pathKeyword(properties.fillRule, `${path}.fillRule`, ['nonzero', 'evenodd']);
    if (fillRule !== undefined) output.fillRule = fillRule;
    const { fill, stroke } = properties;
    if (fill !== undefined) {
        if (fill !== null && typeof fill === 'object') {
            output.fill = validateLinearGradient(fill, `${path}.fill`);
        } else if (fill === 'none' || (typeof fill === 'string' && HEX_COLOR.test(fill))) {
            output.fill = fill;
        } else {
            throw new TypeError(`${path}.fill must be a hex color, none, or a linear gradient`);
        }
    }
    if (stroke !== undefined) {
        if (stroke !== null && typeof stroke === 'object') {
            output.stroke = validateLinearGradient(stroke, `${path}.stroke`);
        } else if (stroke === 'none' || (typeof stroke === 'string' && HEX_COLOR.test(stroke))) {
            output.stroke = stroke;
        } else {
            throw new TypeError(`${path}.stroke must be a hex color or none, or a gradient`);
        }
    }
    finitePaintNumber(
        properties.strokeWidth, `${path}.strokeWidth`, { optional: true, nonNegative: true });
    finitePaintNumber(properties.strokeMiterLimit, `${path}.strokeMiterLimit`, { optional: true });
    if (properties.strokeMiterLimit !== undefined && properties.strokeMiterLimit < 1) {
        throw new TypeError(`${path}.strokeMiterLimit must be at least 1`);
    }
    finitePaintNumber(properties.strokeDashoffset, `${path}.strokeDashoffset`, { optional: true });
    for (const name of ['strokeWidth', 'strokeMiterLimit', 'strokeDashoffset']) {
        if (properties[name] !== undefined) output[name] = properties[name];
    }
    const join = pathKeyword(
        properties.strokeLineJoin, `${path}.strokeLineJoin`, ['miter', 'round', 'bevel']);
    if (join !== undefined) output.strokeLineJoin = join;
    const cap = pathKeyword(
        properties.strokeLineCap, `${path}.strokeLineCap`, ['butt', 'round', 'square']);
    if (cap !== undefined) output.strokeLineCap = cap;
    const dashes = properties.strokeDasharray;
    if (dashes !== undefined) {
        if (!Array.isArray(dashes) || dashes.length > MAXIMUM_PATH_DASHES) {
            throw new TypeError(
                `${path}.strokeDasharray must be an array of at most ` +
                `${MAXIMUM_PATH_DASHES} numbers`,
            );
        }
        dashes.forEach((dash, index) => finitePaintNumber(
            dash, `${path}.strokeDasharray[${index}]`, { nonNegative: true }));
        output.strokeDasharray = [...dashes];
    }
    return output;
}

function vectorMatrix(value, path) {
    if (value === undefined) return;
    if (!Array.isArray(value) || value.length !== 6) {
        throw new TypeError(`${path} must be six finite numbers`);
    }
    value.forEach((number, index) => finitePaintNumber(number, `${path}[${index}]`));
}

function vectorPathData(value, path) {
    if (typeof value !== 'string' || utf8ByteLength(value) > MAXIMUM_PATH_DATA_LENGTH) {
        throw new TypeError(
            `${path} must be SVG path data of at most ${MAXIMUM_PATH_DATA_LENGTH} UTF-8 bytes`);
    }
}

function vectorGradientGeometry(gradient, path) {
    const kind = gradient.kind ?? 'linear';
    // Compare the native defaults after the materializer's float32 conversion.
    const radiusX = Math.fround(gradient.radiusX ?? 0);
    const radiusY = Math.fround(gradient.radiusY ?? 0);
    const startRadius = Math.fround(gradient.startRadius ?? 0);
    const endRadius = Math.fround(gradient.endRadius ?? 0.5);
    if (kind !== 'radial' && (radiusX !== 0 || radiusY !== 0)) {
        throw new TypeError(`${path}: radius x and y apply only to radial gradients`);
    }
    if (kind !== 'two-circle-radial' && (startRadius !== 0 || endRadius !== 0.5)) {
        throw new TypeError(`${path}: start and end radius apply only to two-circle radial gradients`);
    }
    if (kind === 'two-circle-radial' && startRadius === endRadius &&
        Math.fround(gradient.focalX ?? 0.5) === Math.fround(gradient.centerX ?? 0.5) &&
        Math.fround(gradient.focalY ?? 0.5) === Math.fround(gradient.centerY ?? 0.5)) {
        throw new TypeError(`${path}: the start and end circles of a two-circle radial gradient are identical`);
    }
}

function vectorPaint(value, path) {
    if (value === undefined || value === 'none') return;
    if (typeof value === 'string') {
        if (!HEX_COLOR.test(value)) throw new TypeError(`${path} must be a hex color, none or a gradient paint`);
        return;
    }
    const paint = paintStyleObject(value, path, ['gradient', 'transform']);
    validateLinearGradient(paint.gradient, `${path}.gradient`, { coincidentStops: true });
    vectorGradientGeometry(paint.gradient, `${path}.gradient`);
    if (paint.gradient.repeatLength !== undefined) {
        throw new TypeError(`${path}.gradient cannot set a repeat length in a vector asset`);
    }
    vectorMatrix(paint.transform, `${path}.transform`);
    if (paint.transform !== undefined) {
        const [a, b, c, d] = paint.transform.map(Math.fround);
        const determinant = Math.fround(Math.fround(a * d) - Math.fround(b * c));
        if (!Number.isFinite(determinant) || determinant === 0) {
            throw new TypeError(`${path}.transform must be invertible in float32`);
        }
    }
}

// The native materializer reads every vector number as float32, so a number
// that overflows it is refused here too.
function float32Numbers(value, path) {
    if (typeof value === 'number') {
        if (!Number.isFinite(Math.fround(value))) throw new TypeError(`${path} is beyond the float32 range`);
    } else if (Array.isArray(value)) {
        value.forEach((item, index) => float32Numbers(item, `${path}[${index}]`));
    } else if (value !== null && typeof value === 'object') {
        for (const [key, item] of Object.entries(value)) float32Numbers(item, `${path}.${key}`);
    }
}

// A compiled vector asset: the display list one vector node draws.
function validateVector(properties, path) {
    const asset = paintStyleObject(properties.asset, `${path}.Vector asset`,
        ['contentHash', 'viewBox', 'ops']);
    if (typeof asset.contentHash !== 'string' || !/^sha256:[0-9a-f]{64}$/.test(asset.contentHash)) {
        throw new TypeError(`${path}.Vector asset contentHash must be sha256: and 64 hex digits`);
    }
    if (!Array.isArray(asset.viewBox) || asset.viewBox.length !== 4) {
        throw new TypeError(`${path}.Vector asset viewBox must be four numbers`);
    }
    asset.viewBox.forEach((number, index) => finitePaintNumber(
        number, `${path}.Vector asset viewBox[${index}]`));
    float32Numbers(asset.viewBox, `${path}.Vector asset viewBox`);
    if (!(Math.fround(asset.viewBox[2]) > 0) || !(Math.fround(asset.viewBox[3]) > 0)) {
        throw new TypeError(`${path}.Vector asset viewBox needs a positive width and height`);
    }
    if (!Array.isArray(asset.ops) || asset.ops.length > MAXIMUM_VECTOR_OPS) {
        throw new TypeError(`${path}.Vector asset ops must hold at most ${MAXIMUM_VECTOR_OPS} operations`);
    }
    let depth = 0;
    asset.ops.forEach((raw, index) => {
        const where = `${path}.Vector asset ops[${index}]`;
        if (raw === null || typeof raw !== 'object' || Array.isArray(raw)) {
            throw new TypeError(`${where} must be an object`);
        }
        if (raw.op === 'group') {
            const op = paintStyleObject(raw, where, ['op', 'transform', 'opacity', 'clip']);
            vectorMatrix(op.transform, `${where}.transform`);
            finitePaintNumber(op.opacity, `${where}.opacity`, { optional: true, nonNegative: true });
            if (op.opacity !== undefined && op.opacity > 1) throw new TypeError(`${where}.opacity must be at most 1`);
            if (op.clip !== undefined) {
                const clip = paintStyleObject(op.clip, `${where}.clip`, ['d', 'rule']);
                vectorPathData(clip.d, `${where}.clip.d`);
                pathKeyword(clip.rule, `${where}.clip.rule`, ['nonzero', 'evenodd']);
            }
            if (++depth > MAXIMUM_VECTOR_GROUP_DEPTH) {
                throw new TypeError(`${where} nests groups deeper than ${MAXIMUM_VECTOR_GROUP_DEPTH}`);
            }
        } else if (raw.op === 'end') {
            paintStyleObject(raw, where, ['op']);
            if (--depth < 0) throw new TypeError(`${where} closes a group that is not open`);
        } else if (raw.op === 'path') {
            const op = paintStyleObject(raw, where, ['op', 'd', 'fillRule', 'transform', 'fill',
                'stroke', 'strokeWidth', 'strokeLineJoin', 'strokeLineCap', 'strokeMiterLimit',
                'strokeDasharray', 'strokeDashoffset']);
            vectorPathData(op.d, `${where}.d`);
            pathKeyword(op.fillRule, `${where}.fillRule`, ['nonzero', 'evenodd']);
            vectorMatrix(op.transform, `${where}.transform`);
            vectorPaint(op.fill, `${where}.fill`);
            vectorPaint(op.stroke, `${where}.stroke`);
            finitePaintNumber(op.strokeWidth, `${where}.strokeWidth`, { optional: true, nonNegative: true });
            finitePaintNumber(op.strokeMiterLimit, `${where}.strokeMiterLimit`, { optional: true });
            if (op.strokeMiterLimit !== undefined && op.strokeMiterLimit < 1) {
                throw new TypeError(`${where}.strokeMiterLimit must be at least 1`);
            }
            finitePaintNumber(op.strokeDashoffset, `${where}.strokeDashoffset`, { optional: true });
            pathKeyword(op.strokeLineJoin, `${where}.strokeLineJoin`, ['miter', 'round', 'bevel']);
            pathKeyword(op.strokeLineCap, `${where}.strokeLineCap`, ['butt', 'round', 'square']);
            if (op.strokeDasharray !== undefined) {
                if (!Array.isArray(op.strokeDasharray) || op.strokeDasharray.length > MAXIMUM_PATH_DASHES) {
                    throw new TypeError(`${where}.strokeDasharray must hold at most ${MAXIMUM_PATH_DASHES} numbers`);
                }
                op.strokeDasharray.forEach((dash, item) => finitePaintNumber(
                    dash, `${where}.strokeDasharray[${item}]`, { nonNegative: true }));
                const total = op.strokeDasharray.reduce((sum, dash) => sum + Math.fround(dash), 0);
                if (op.strokeDasharray.length > 0 && !(total > 0)) {
                    throw new TypeError(`${where}.strokeDasharray must not sum to zero`);
                }
            }
        } else {
            throw new TypeError(`${where}.op must be group, end or path`);
        }
        float32Numbers(raw, where);
    });
    if (depth !== 0) throw new TypeError(`${path}.Vector asset leaves a group open`);
    return { asset: cloneJson(asset, `${path}.Vector asset`) };
}

function plotWhole(value, path, minimum, maximum) {
    if (value === undefined) return;
    if (!Number.isInteger(value) || value < minimum || value > maximum) {
        throw new TypeError(`${path} must be a whole number from ${minimum} to ${maximum}`);
    }
}

const PLOT_SOURCES_BY_STYLE = Object.freeze({
    line: Object.freeze(['scalar', 'vector']),
    area: Object.freeze(['scalar', 'vector']),
    bar: Object.freeze(['vector']),
    meter: Object.freeze(['meter']),
});

// A plot names a value-feed channel and how to draw it; the samples arrive at
// run time, so a plot carries none.
function validatePlot(properties, path) {
    const style = pathKeyword(properties.plot, `${path}.plot`, ['line', 'area', 'bar', 'meter']);
    if (style === undefined) throw new TypeError(`${path}.Plot plot must be line, area, bar or meter`);
    if (typeof properties.channel !== 'string' || properties.channel.length === 0) {
        throw new TypeError(`${path}.Plot channel must name a value-feed channel`);
    }
    const output = { plot: style, channel: properties.channel };
    for (const [name, values] of [
        ['source', ['scalar', 'meter', 'vector']],
        ['history', ['scroll', 'sweep']],
        ['orientation', ['vertical', 'horizontal']],
    ]) {
        const value = pathKeyword(properties[name], `${path}.${name}`, values);
        if (value !== undefined) output[name] = value;
    }
    // The channel shape each style reads, matching native plot_is_valid: an
    // omitted source defaults to vector, or meter for a meter plot.
    const shapes = PLOT_SOURCES_BY_STYLE[style];
    if (output.source !== undefined && !shapes.includes(output.source)) {
        throw new TypeError(
            `${path}.source must be ${shapes.join(' or ')} for a ${style} plot`);
    }
    plotWhole(properties.slots, `${path}.slots`, 1, MAXIMUM_PLOT_SLOTS);
    plotWhole(properties.audioChannel, `${path}.audioChannel`, 0, MAXIMUM_PLOT_AUDIO_CHANNEL);
    if (style !== 'meter' && properties.slots === undefined) {
        throw new TypeError(`${path}.Plot slots is required for a ${style} plot`);
    }
    // The renderer holds these as single-precision floats: a value must fit
    // one, and the stroke limit and the range compare the rounded values.
    for (const name of ['min', 'max', 'baseline', 'lineWidth', 'barGap', 'peakWidth']) {
        const value = properties[name];
        if (value === undefined) continue;
        finitePaintNumber(value, `${path}.${name}`);
        if (Math.abs(value) > MAX_FLOAT32) {
            throw new TypeError(`${path}.${name} must be within float range`);
        }
    }
    for (const name of ['lineWidth', 'barGap', 'peakWidth']) {
        const value = properties[name];
        if (value === undefined) continue;
        if (Math.fround(value) < 0) {
            throw new TypeError(`${path}.${name} must be a non-negative finite number`);
        }
        if (Math.fround(value) > MAXIMUM_PLOT_STROKE) {
            throw new TypeError(`${path}.${name} must be at most ${MAXIMUM_PLOT_STROKE}`);
        }
    }
    // Native plot_is_valid refuses an empty range of floats; min defaults to 0
    // and max to 1.
    const low = properties.min === undefined ? 0 : properties.min;
    const high = properties.max === undefined ? 1 : properties.max;
    if (Math.fround(low) === Math.fround(high)) {
        throw new TypeError(`${path}.Plot value range must not be empty once rounded to float (min equals max)`);
    }
    for (const name of ['lineColor', 'fillColor', 'peakColor']) {
        const color = properties[name];
        if (color !== undefined && !(typeof color === 'string' && HEX_COLOR.test(color))) {
            throw new TypeError(`${path}.${name} must be a hex color`);
        }
    }
    for (const name of ['slots', 'audioChannel', 'min', 'max', 'baseline', 'lineWidth', 'barGap',
        'peakWidth', 'lineColor', 'fillColor', 'peakColor']) {
        if (properties[name] !== undefined) output[name] = properties[name];
    }
    return output;
}

function validateImage(properties, path) {
    const output = {};
    const fit = pathKeyword(properties.fit, `${path}.fit`, ['fill', 'contain', 'cover', 'none']);
    if (fit !== undefined) output.fit = fit;
    const sampling = pathKeyword(properties.sampling, `${path}.sampling`, ['nearest', 'linear']);
    if (sampling !== undefined) output.sampling = sampling;
    const { sourceRect } = properties;
    if (sourceRect !== undefined) {
        const rect = paintStyleObject(sourceRect, `${path}.sourceRect`, ['x', 'y', 'width', 'height']);
        finitePaintNumber(rect.x, `${path}.sourceRect.x`);
        finitePaintNumber(rect.y, `${path}.sourceRect.y`);
        finitePaintNumber(rect.width, `${path}.sourceRect.width`, { nonNegative: true });
        finitePaintNumber(rect.height, `${path}.sourceRect.height`, { nonNegative: true });
        output.sourceRect = { x: rect.x, y: rect.y, width: rect.width, height: rect.height };
    }
    return output;
}

function validateStyle(style, path) {
    if (style === undefined) return undefined;
    if (style === null || typeof style !== 'object' || Array.isArray(style)) {
        throw new TypeError(`${path}.style must be an object`);
    }
    const prototype = Object.getPrototypeOf(style);
    if (prototype !== Object.prototype && prototype !== null) {
        throw new TypeError(`${path}.style must be a plain object`);
    }
    if (Object.getOwnPropertySymbols(style).length > 0) {
        throw new TypeError(`${path}.style contains symbol properties`);
    }
    const result = Object.create(null);
    for (const name of Object.getOwnPropertyNames(style)) {
        const descriptor = Object.getOwnPropertyDescriptor(style, name);
        if (!descriptor?.enumerable || descriptor.get || descriptor.set) {
            throw new TypeError(`${path}.style.${name} has unsupported property semantics`);
        }
        const value = descriptor.value;
        if (name === 'backgroundLinearGradient' || name === 'backgroundGradient') {
            result[name] = validateLinearGradient(value, `${path}.style.${name}`);
            continue;
        }
        if (name === 'backgroundGradients') {
            if (!Array.isArray(value) || value.length > 8) {
                throw new TypeError(`${path}.style.backgroundGradients requires up to eight layers`);
            }
            result[name] = value.map((layer, index) => validateLinearGradient(
                layer, `${path}.style.backgroundGradients.${index}`, { coincidentStops: true }));
            continue;
        }
        if (name === 'boxShadow') {
            result[name] = validateBoxShadow(value, `${path}.style.${name}`);
            continue;
        }
        if (name === 'dropShadow') {
            const where = `${path}.style.dropShadow`;
            const shadow = paintStyleObject(value, where, ['color', 'offsetX', 'offsetY', 'sigma']);
            if (typeof shadow.color !== 'string' || !HEX_COLOR.test(shadow.color)) {
                throw new TypeError(`${where}.color must be a hex color`);
            }
            for (const field of ['offsetX', 'offsetY', 'sigma']) {
                if (shadow[field] !== undefined) {
                    finitePaintNumber(shadow[field], `${where}.${field}`, { nonNegative: field === 'sigma' });
                    if (Math.abs(shadow[field]) > (field === 'sigma' ? 128 : 4096)) {
                        throw new TypeError(`${where}.${field} exceeds the retained effect limit`);
                    }
                }
            }
            result[name] = { ...shadow };
            continue;
        }
        if (name === 'textPaintBox') {
            const where = `${path}.style.textPaintBox`;
            const box = paintStyleObject(value, where, ['x', 'width']);
            finitePaintNumber(box.x, `${where}.x`);
            finitePaintNumber(box.width, `${where}.width`);
            if (box.width <= 0) throw new TypeError(`${where}.width must be positive`);
            result[name] = { x: box.x, width: box.width };
            continue;
        }
        if (name === 'border') {
            result[name] = validateBorder(value, `${path}.style.${name}`);
            continue;
        }
        if (!['string', 'number', 'boolean'].includes(typeof value)) {
            throw new TypeError(`${path}.style.${name} is not serializable`);
        }
        if (typeof value === 'number' && !Number.isFinite(value)) {
            throw new TypeError(`${path}.style.${name} must be finite`);
        }
        result[name] = value;
    }
    return result;
}

const TOKEN_COLOR = /^#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})$/i;

function canonicalTokenColor(value) {
    if (typeof value !== 'string' || !TOKEN_COLOR.test(value)) return undefined;
    const digits = value.length <= 5
        ? [...value.slice(1)].map((digit) => digit + digit).join('') : value.slice(1);
    return `#${digits.toLowerCase()}`;
}

// The colour each token slot names, by element type: `[property, colour]`, or
// undefined when the slot does not exist on that element.
function tokenSlotColor(slot, type, style, pathProperties) {
    const stop = /^(backgroundLinearGradient|backgroundGradients\.([0-7]))\.stops\.(0|[1-9][0-9]*)$/.exec(slot);
    const pathStop = /^fill\.stops\.(0|[1-9][0-9]*)$/.exec(slot);
    if (type === 'path') {
        if (slot === 'fill' && typeof pathProperties?.fill === 'string') {
            return ['fill', pathProperties.fill];
        }
        if (slot === 'stroke') return ['stroke', pathProperties?.stroke];
        if (pathStop && typeof pathProperties?.fill === 'object') {
            return [slot, pathProperties.fill.stops?.[Number(pathStop[1])]?.color];
        }
        return undefined;
    }
    if (slot === 'color') return ['style.color', style?.color];
    if (type === 'text-run') return undefined;
    if (slot === 'backgroundColor') return ['style.backgroundColor', style?.backgroundColor];
    if (slot === 'boxShadow') {
        const shadows = style?.boxShadow;
        if (Array.isArray(shadows) && shadows.length !== 1) return undefined;
        const shadow = Array.isArray(shadows) ? shadows[0] : shadows;
        return ['style.boxShadow.color', shadow?.color];
    }
    if (stop) {
        const layer = stop[1] === 'backgroundLinearGradient'
            ? style?.backgroundLinearGradient
            : style?.backgroundGradients?.[Number(stop[2])];
        return [`style.${slot}`, layer?.stops?.[Number(stop[3] ?? stop[2])]?.color];
    }
    return undefined;
}

function internTokenRefs(value, type, style, pathProperties, state, path) {
    if (value === undefined) return undefined;
    if (value === null || typeof value !== 'object' || Array.isArray(value)) {
        throw new TypeError(`${path}.tokenRefs must be an object`);
    }
    const result = {};
    for (const slot of Object.keys(value).sort()) {
        const target = tokenSlotColor(slot, type, style, pathProperties);
        if (target === undefined) {
            throw new TypeError(`${path}.tokenRefs.${slot} is not a token slot of ${type}`);
        }
        const receipt = value[slot];
        if (receipt === null || typeof receipt !== 'object' ||
            typeof receipt.path !== 'string' || receipt.path.length === 0 ||
            typeof receipt.layer !== 'string' || receipt.layer.length === 0 ||
            typeof receipt.value !== 'string' || !TOKEN_COLOR.test(receipt.value)) {
            throw new TypeError(
                `${path}.tokenRefs.${slot} must hold a path, a layer and a colour value`);
        }
        const [property, color] = target;
        if (canonicalTokenColor(color) !== canonicalTokenColor(receipt.value)) {
            throw new Error(`${path}.tokenRefs.${slot} disagrees with ${property}`);
        }
        const canonical = canonicalTokenColor(receipt.value);
        const known = state.tokens.get(receipt.path);
        if (known === undefined) {
            if (state.tokens.size >= MAXIMUM_TOKENS) {
                throw new Error('the token table exceeds its size limit');
            }
            state.tokens.set(receipt.path, {
                index: state.tokens.size,
                receipt: { layer: receipt.layer, path: receipt.path, value: canonical },
            });
            result[slot] = state.tokens.size - 1;
        } else {
            if (known.receipt.layer !== receipt.layer || known.receipt.value !== canonical) {
                throw new Error(`token ${receipt.path} resolves to two different receipts`);
            }
            result[slot] = known.index;
        }
    }
    return Object.keys(result).length === 0 ? undefined : result;
}

function textNode(value, runtime, path) {
    const id = `${path}/text`;
    if (runtime.renderState.nodeIds.has(id)) throw new Error(`duplicate Vellum node id: ${id}`);
    runtime.renderState.nodeIds.add(id);
    return { type: 'text-run', id, text: String(value), children: [] };
}

const retainedDesignLeaves = new WeakMap();

export function retainDesignLeaf(element) {
    freezeJson(element.props);
    retainedDesignLeaves.set(element, null);
}

function materialize(value, runtime, path) {
    if (typeof value === 'string' || typeof value === 'number') {
        return [textNode(value, runtime, path)];
    }
    if (!value || value.$$typeof !== ELEMENT) throw new TypeError(`${path} is not a Vellum element`);
    if (value.type === FRAGMENT) {
        return flattenChildren(value.props.children).flatMap((child, index) =>
            materialize(child, runtime, elementPath(path, child, index)));
    }
    if (typeof value.type === 'function') {
        const componentIdentity = runtime.componentIdentity(value.type);
        const frameId = `${path}/component:${escapedIdentity(componentIdentity)}`;
        if (runtime.renderState.visitedFrames.has(frameId) &&
            typeof value.props.id === 'string' && runtime.renderState.nodeIds.has(value.props.id)) {
            throw new Error(`duplicate Vellum node id: ${value.props.id}`);
        }
        const ownedPath = `${path}/owner:${escapedIdentity(componentIdentity)}`;
        return runtime.withFrame(
            frameId,
            () => materialize(value.type(value.props), runtime, ownedPath),
        );
    }
    if (typeof value.type !== 'string') {
        throw new TypeError(`${path}.type must be a component or intrinsic string`);
    }
    if (!INTRINSIC_TYPES.has(value.type)) {
        throw new TypeError(`${path}.type is not a supported Vellum intrinsic`);
    }

    const leaf = retainedDesignLeaves.get(value);
    if (leaf) {
        const ids = runtime.renderState.nodeIds;
        if (ids.has(leaf.id)) throw new Error(`duplicate Vellum node id: ${leaf.id}`);
        ids.add(leaf.id);
        return [leaf];
    }
    const childValues = flattenChildren(value.props.children);
    if (value.type === 'text') {
        if (value.props.text !== undefined && typeof value.props.text !== 'string') {
            throw new TypeError(`${path}.Text text must be a string`);
        }
        if (value.props.text !== undefined && childValues.length > 0) {
            throw new TypeError(`${path}.Text accepts text or children, not both`);
        }
    }
    if (value.type === 'text-input') {
        if (value.props.primitiveVersion !== TEXT_INPUT_PRIMITIVE_VERSION) {
            throw new Error(`${path} uses an unsupported TextInput primitive version`);
        }
        if (typeof value.props.id !== 'string' || value.props.id.length === 0) {
            throw new Error(`${path}.TextInput requires an explicit stable id`);
        }
        if (typeof value.props.value !== 'string' ||
            utf8ByteLength(value.props.value) > MAXIMUM_TEXT_INPUT_LENGTH) {
            throw new TypeError(
                `${path}.TextInput value must be a string of at most ` +
                `${MAXIMUM_TEXT_INPUT_LENGTH} UTF-8 bytes`,
            );
        }
        if (value.props.placeholder !== undefined &&
            (typeof value.props.placeholder !== 'string' ||
             value.props.placeholder.length > MAXIMUM_TEXT_INPUT_PLACEHOLDER_LENGTH)) {
            throw new TypeError(
                `${path}.TextInput placeholder must be a string of at most ` +
                `${MAXIMUM_TEXT_INPUT_PLACEHOLDER_LENGTH} code units`,
            );
        }
        if (value.props.onChange === undefined) {
            throw new Error(`${path}.TextInput requires onChange for controlled state`);
        }
        if (childValues.length > 0) {
            throw new Error(`${path}.TextInput does not accept children`);
        }
    }
    if (value.type === 'path' && childValues.length > 0) {
        throw new TypeError(`${path}.Path does not accept children`);
    }
    if (value.type === 'vector' && childValues.length > 0) {
        throw new TypeError(`${path}.Vector does not accept children`);
    }
    if (value.type === 'plot' && childValues.length > 0) {
        throw new TypeError(`${path}.Plot does not accept children`);
    }
    if (value.type === 'image' && childValues.length > 0 &&
        typeof value.props.source === 'string' &&
        /^(?:sha256:)?[0-9a-f]{64}$/i.test(value.props.source.trim())) {
        throw new TypeError(`${path}.Image with a content-hash source does not accept children`);
    }
    const pathProperties = value.type === 'path' ? validatePath(value.props, path) : undefined;
    const imageProperties = value.type === 'image' ? validateImage(value.props, path) : undefined;
    const vectorProperties = value.type === 'vector' ? validateVector(value.props, path) : undefined;
    const plotProperties = value.type === 'plot' ? validatePlot(value.props, path) : undefined;
    let textRunText;
    if (value.type === 'text-run') {
        const unsupported = Object.keys(value.props).filter(
            (name) => !['style', 'text', 'tokenRefs', 'children', 'key'].includes(name));
        if (unsupported.length > 0) {
            throw new TypeError(
                `${path}.TextRun does not support prop ${unsupported.sort()[0]}`,
            );
        }
        if (value.props.text !== undefined && typeof value.props.text !== 'string') {
            throw new TypeError(`${path}.TextRun text must be a string`);
        }
        if (value.props.text !== undefined && childValues.length > 0) {
            throw new TypeError(`${path}.TextRun accepts text or children, not both`);
        }
        if (childValues.some((child) => !['string', 'number'].includes(typeof child))) {
            throw new TypeError(`${path}.TextRun children must be text or numbers`);
        }
        textRunText = value.props.text ?? childValues.map(String).join('');
    }
    const children = value.type === 'text-run' ? [] : childValues.flatMap((child, index) =>
        materialize(child, runtime, elementPath(path, child, index)));
    const id = typeof value.props.id === 'string' && value.props.id.length > 0
        ? value.props.id : `${path}/${value.type}`;
    const state = runtime.renderState;
    if (state.nodeIds.has(id)) throw new Error(`duplicate Vellum node id: ${id}`);
    state.nodeIds.add(id);
    const events = {};
    for (const [property, eventName] of [
        ['onPress', 'press'], ['onDrag', 'drag'], ['onRelease', 'release'],
        ['onCancel', 'cancel'], ['onChange', 'change'],
        ['onSubmit', 'submit'], ['onKeyDown', 'keyDown'], ['onKeyUp', 'keyUp'],
        ['onSelectionChange', 'selectionChange'],
        ['onCompositionStart', 'compositionStart'],
        ['onCompositionUpdate', 'compositionUpdate'],
        ['onCompositionEnd', 'compositionEnd'],
    ]) {
        const handler = value.props[property];
        if (handler === undefined) continue;
        if (typeof value.props.id !== 'string' || value.props.id.length === 0) {
            throw new Error(`${path}.${property} requires an explicit stable id`);
        }
        if (typeof handler === 'function') {
            const action = `inline:${escapedIdentity(id)}:${eventName}`;
            state.handlers.set(action, handler);
            events[eventName] = action;
        } else if (typeof handler === 'string' && handler.length > 0) {
            if (!runtime.namedActions.has(handler)) {
                throw new Error(`unknown named Vellum action: ${handler}`);
            }
            events[eventName] = `named:${handler}`;
        } else {
            throw new TypeError(`${path}.${property} must be a function or action name`);
        }
    }
    const node = {
        type: value.type,
        id,
        children,
    };
    const style = validateStyle(value.props.style, path);
    if (value.type === 'text-run' && style?.dropShadow !== undefined) {
        throw new TypeError(`${path}.TextRun style.dropShadow is not supported`);
    }
    if (style !== undefined) node.style = style;
    const tokenRefs = internTokenRefs(
        value.props.tokenRefs, value.type, style, pathProperties, state, path);
    if (tokenRefs !== undefined) node.tokenRefs = tokenRefs;
    if (value.type === 'text-run') node.text = textRunText;
    else if (typeof value.props.text === 'string') node.text = value.props.text;
    if (typeof value.props.source === 'string') node.source = value.props.source;
    if (typeof value.props.anchor === 'string' && value.props.anchor.length > 0 &&
        utf8ByteLength(value.props.anchor) <= MAX_SOURCE_ANCHOR_BYTES) {
        node.anchor = value.props.anchor;
    }
    const where = value.props.sourceLocation;
    if (where !== null && typeof where === 'object' && typeof where.file === 'string' &&
        where.file.length > 0 && utf8ByteLength(where.file) <= MAX_SOURCE_FILE_BYTES) {
        node.sourceLocation = { file: where.file };
        for (const key of ['line', 'column']) {
            if (Number.isInteger(where[key]) && where[key] >= 0) {
                node.sourceLocation[key] = where[key];
            }
        }
    }
    if (pathProperties !== undefined) Object.assign(node, pathProperties);
    if (imageProperties !== undefined) Object.assign(node, imageProperties);
    if (vectorProperties !== undefined) Object.assign(node, vectorProperties);
    if (plotProperties !== undefined) Object.assign(node, plotProperties);
    if (value.type === 'custom') {
        if (typeof value.props.component !== 'string' ||
            !/^[a-z][a-z0-9-]{0,63}$/.test(value.props.component)) {
            throw new TypeError(`${path}.component must be a lowercase declared identifier`);
        }
        if (value.props.properties === null || typeof value.props.properties !== 'object' ||
            Array.isArray(value.props.properties)) {
            throw new TypeError(`${path}.properties must be a plain JSON object`);
        }
        node.component = value.props.component;
        node.properties = cloneJson(value.props.properties, `${path}.properties`);
    }
    if (value.props.importedFormState !== undefined) {
        node.importedFormState = cloneJson(value.props.importedFormState, `${path}.importedFormState`);
    }
    for (const property of ['accessibilityLabel', 'accessibilityValue']) {
        if (value.props[property] !== undefined && typeof value.props[property] !== 'string') {
            throw new TypeError(`${path}.${property} must be a string`);
        }
        if (typeof value.props[property] === 'string') node[property] = value.props[property];
    }
    if (value.props.accessibilityRole !== undefined) {
        const roles = new Set(['button', 'group', 'image', 'list', 'text', 'text-field']);
        if (!roles.has(value.props.accessibilityRole)) {
            throw new TypeError(`${path}.accessibilityRole is unsupported`);
        }
        node.accessibilityRole = value.props.accessibilityRole;
    }
    if (value.props.accessibilityState !== undefined) {
        const semanticState = cloneJson(
            value.props.accessibilityState, `${path}.accessibilityState`,
        );
        const names = Object.keys(semanticState);
        if (names.some((name) =>
            !['disabled', 'selected', 'checked', 'expanded'].includes(name)) ||
            names.some((name) => name === 'checked'
                ? ![true, false, 'mixed'].includes(semanticState[name])
                : typeof semanticState[name] !== 'boolean')) {
            throw new TypeError(`${path}.accessibilityState has unsupported fields or values`);
        }
        node.accessibilityState = semanticState;
    }
    if (value.props.scroll !== undefined) {
        if (!['horizontal', 'vertical'].includes(value.props.scroll)) {
            throw new TypeError(`${path}.scroll must be horizontal or vertical`);
        }
        node.scroll = value.props.scroll;
    }
    if (value.type === 'text-input') {
        node.primitiveVersion = TEXT_INPUT_PRIMITIVE_VERSION;
        node.value = value.props.value;
        if (value.props.placeholder !== undefined) node.placeholder = value.props.placeholder;
        if (value.props.selection !== undefined) {
            const selection = value.props.selection;
            if (selection === null || typeof selection !== 'object' ||
                !Number.isInteger(selection.start) || !Number.isInteger(selection.end) ||
                selection.start < 0 || selection.end < selection.start ||
                selection.end > value.props.value.length) {
                throw new TypeError(
                    `${path}.TextInput selection must be an ordered UTF-16 range within value`,
                );
            }
            node.selection = { start: selection.start, end: selection.end };
        }
    }
    if (Object.keys(events).length > 0) node.events = events;
    if (leaf === null) retainedDesignLeaves.set(value, freezeJson(node));
    return [node];
}

function cloneFrames(frames, resetMemo = false) {
    const output = new Map();
    for (const [id, frame] of frames) {
        output.set(id, {
            established: frame.established,
            cursor: 0,
            hooks: frame.hooks.map((hook) => {
                if (hook.kind === 'state') {
                    return { kind: 'state', value: durableValue(hook.value, `${id}.state`) };
                }
                if (hook.kind === 'effect') {
                    return cloneEffect(hook);
                }
                return {
                    kind: 'memo',
                    initialized: resetMemo ? false : hook.initialized,
                    value: resetMemo ? undefined : hook.value,
                    dependencies: resetMemo ? null : hook.dependencies,
                };
            }),
        });
    }
    return output;
}

function frameFingerprint(frames) {
    const shape = [...frames.entries()]
        .sort(([left], [right]) => left < right ? -1 : left > right ? 1 : 0)
        .map(([id, frame]) => ({ id, hooks: frame.hooks.map((hook) => hook.kind) }));
    return fnv1a32(stableStringify(shape));
}

function matchesLegacyImportedFrames(frames, candidateFrames, fingerprint) {
    if (frameFingerprint(frames) !== fingerprint) return false;
    const wrapperIds = new Set([View, Stack, Text, TextRun, Button, Image, Canvas, Path, Vector, Plot]
        .map((component) => escapedIdentity(
            `${component.displayName}@${fnv1a32(Function.prototype.toString.call(component))}`,
        )));
    const retained = new Map(frames);
    for (const [id, frame] of frames) {
        const marker = id.lastIndexOf('/component:');
        if (marker >= 0 && frame.hooks.length === 0 && !candidateFrames.has(id) &&
            wrapperIds.has(id.slice(marker + '/component:'.length))) {
            retained.delete(id);
        }
    }
    return retained.size !== frames.size &&
        frameFingerprint(retained) === frameFingerprint(candidateFrames);
}

class Runtime {
    constructor(render, options = {}) {
        if (typeof render !== 'function') throw new TypeError('createApp requires a render function');
        this.renderFunction = render;
        this.applicationId = options.id || render.name || 'anonymous-vellum-app';
        if (typeof this.applicationId !== 'string' || this.applicationId.length === 0) {
            throw new TypeError('Vellum application id must be a non-empty string');
        }
        this.applicationStateVersion = options.stateVersion ?? '1';
        if (typeof this.applicationStateVersion !== 'string' ||
            this.applicationStateVersion.length === 0) {
            throw new TypeError('Vellum application stateVersion must be a non-empty string');
        }
        this.frames = new Map();
        this.handlers = new Map();
        this.commandInvocations = new Map();
        this.namedActions = new Map(Object.entries(options.actions ?? {}));
        for (const [name, action] of this.namedActions) {
            if (!name || typeof action !== 'function') {
                throw new TypeError('Vellum named actions must map non-empty names to functions');
            }
        }
        this.model = durableValue(options.initialState ?? null, 'initialState');
        this.renderState = null;
        this.mutationFrames = null;
        this.dirty = true;
        this.lastTree = null;
        this.revision = 0;
        this.invalidationHandler = null;
    }

    componentIdentity(component) {
        const explicit = component.vellumId;
        const name = explicit ?? component.displayName ?? component.name ?? 'Anonymous';
        if (typeof name !== 'string' || name.length === 0) {
            throw new TypeError('Vellum component identity must be a non-empty string');
        }
        const identity = explicit === undefined
            ? `${name}@${fnv1a32(Function.prototype.toString.call(component))}`
            : `explicit:${name}`;
        const prior = this.renderState?.componentTypes.get(identity);
        if (prior !== undefined && prior !== component) {
            throw new Error(
                `ambiguous Vellum component identity: ${name}; assign distinct vellumId values`,
            );
        }
        this.renderState?.componentTypes.set(identity, component);
        return identity;
    }

    withFrame(id, callback) {
        const state = this.renderState;
        let frame = state.frames.get(id);
        if (!frame) {
            frame = { established: false, cursor: 0, hooks: [] };
            state.frames.set(id, frame);
        }
        if (state.visitedFrames.has(id)) throw new Error(`component frame rendered twice: ${id}`);
        state.visitedFrames.add(id);
        frame.cursor = 0;
        state.frameStack.push(id);
        try {
            const result = callback();
            if (frame.cursor !== frame.hooks.length) throw new Error(`hook order changed in ${id}`);
            frame.established = true;
            return result;
        } finally {
            state.frameStack.pop();
        }
    }

    renderCandidate(baseFrames, model) {
        const state = {
            frames: cloneFrames(baseFrames),
            handlers: new Map(),
            nodeIds: new Set(),
            tokens: new Map(),
            visitedFrames: new Set(),
            componentTypes: new Map(),
            frameStack: [],
        };
        const priorRuntime = renderingRuntime;
        this.renderState = state;
        renderingRuntime = this;
        try {
            const rootName = this.renderFunction.name || 'Application';
            const root = this.withFrame(`root/component:${escapedIdentity(rootName)}`, () =>
                this.renderFunction(model));
            const materialized = materialize(root, this, 'root');
            if (materialized.length !== 1) {
                throw new Error('a Vellum application must render exactly one root element');
            }
            for (const id of [...state.frames.keys()]) {
                if (!state.visitedFrames.has(id)) state.frames.delete(id);
            }
            if (Object.isFrozen(materialized[0])) materialized[0] = { ...materialized[0] };
            const sourceStyle = materialized[0].style ?? Object.create(null);
            const rootStyle = Object.isFrozen(sourceStyle) ? { ...sourceStyle } : sourceStyle;
            if (typeof rootStyle.width !== 'number') rootStyle.width = 800;
            if (typeof rootStyle.height !== 'number') rootStyle.height = 600;
            materialized[0].style = rootStyle;
            if (state.tokens.size > 0) {
                materialized[0].tokens = [...state.tokens.values()].map((entry) => entry.receipt);
            }
            return { frames: state.frames, handlers: state.handlers, tree: materialized[0] };
        } finally {
            this.renderState = null;
            renderingRuntime = priorRuntime;
        }
    }

    commitRender(baseFrames = this.frames, model = this.model) {
        const previousFrames = this.frames;
        const candidate = this.renderCandidate(baseFrames, model);
        this.frames = candidate.frames;
        this.handlers = candidate.handlers;
        this.model = model;
        this.lastTree = candidate.tree;
        this.dirty = false;
        this.revision += 1;
        scheduleCommittedEffects(this, previousFrames, candidate.frames);
        return this.lastTree;
    }

    markDirty(reason = 'state') {
        const wasDirty = this.dirty;
        this.dirty = true;
        if (!wasDirty && this.mutationFrames === null && this.renderState === null) {
            this.invalidationHandler?.(reason, this.revision + 1);
        }
    }

    setInvalidationHandler(handler) {
        this.invalidationHandler = handler;
    }

    renderIfDirty() {
        return this.dirty || this.lastTree === null ? this.render() : this.lastTree;
    }

    render() {
        if (this.mutationFrames !== null || this.renderState !== null) {
            throw new Error('reentrant Vellum host operations are not supported');
        }
        return this.commitRender();
    }

    dispatch(action, payload) {
        if (this.mutationFrames !== null || this.renderState !== null) {
            throw new Error('reentrant Vellum host operations are not supported');
        }
        const workingFrames = cloneFrames(this.frames);
        let workingModel = this.model;
        this.mutationFrames = workingFrames;
        try {
            if (action.startsWith('inline:')) {
                const handler = this.handlers.get(action);
                if (!handler) throw new Error(`unknown Vellum action: ${action}`);
                handler(payload);
            } else if (action.startsWith('named:')) {
                const name = action.slice('named:'.length);
                const named = this.namedActions.get(name);
                if (!named) throw new Error(`unknown Vellum action: ${action}`);
                const nextModel = named(workingModel, payload);
                if (nextModel !== undefined) workingModel = durableValue(nextModel, 'model');
            } else if (action.startsWith('command:')) {
                // A command runs like any other action: inside this mutation
                // frame, so the state it sets and the model it returns are
                // committed by the render below.
                const command = action.slice('command:'.length);
                if (!services.commands.has(command)) {
                    throw new Error(`command is not defined: ${command}`);
                }
                // The handler a mounted component bound with useCommand in
                // the render this dispatch starts from.
                const handler = this.handlers.get(action);
                if (!handler) throw new Error(`command has no handler: ${command}`);
                handler(payload ?? {});
                this.commandInvocations.set(
                    command, (this.commandInvocations.get(command) ?? 0) + 1);
            } else {
                throw new Error(`invalid Vellum action namespace: ${action}`);
            }
            return this.commitRender(workingFrames, workingModel);
        } finally {
            this.mutationFrames = null;
        }
    }

    snapshot() {
        if (this.mutationFrames !== null || this.renderState !== null) {
            throw new Error('reentrant Vellum host operations are not supported');
        }
        if (this.lastTree === null) this.render();
        const stateFrames = [...this.frames.entries()]
            .sort(([left], [right]) => left < right ? -1 : left > right ? 1 : 0)
            .map(([id, frame]) => ({
                id,
                hooks: frame.hooks.map((hook) => hook.kind),
                values: frame.hooks
                    .map((hook, slot) => ({ hook, slot }))
                    .filter(({ hook }) => hook.kind === 'state')
                    .map(({ hook, slot }) => ({ slot, value: hook.value })),
            }));
        return {
            schema_version: SNAPSHOT_SCHEMA,
            application_id: this.applicationId,
            application_state_version: this.applicationStateVersion,
            layout_fingerprint: frameFingerprint(this.frames),
            model: this.model,
            frames: stateFrames,
        };
    }

    seedModel(seed) {
        if (this.mutationFrames !== null || this.renderState !== null) {
            throw new Error('reentrant Vellum host operations are not supported');
        }
        assertPlainJson(seed, 'seed');
        if (!seed || seed.application_id !== this.applicationId ||
            seed.application_state_version !== this.applicationStateVersion ||
            !Object.hasOwn(seed, 'model')) {
            throw new Error('Vellum model seed does not match this application');
        }
        return this.commitRender(this.frames, durableValue(seed.model, 'model'));
    }

    restore(snapshot) {
        if (this.mutationFrames !== null || this.renderState !== null) {
            throw new Error('reentrant Vellum host operations are not supported');
        }
        assertPlainJson(snapshot, 'state');
        if (!snapshot || snapshot.schema_version !== SNAPSHOT_SCHEMA ||
            snapshot.application_id !== this.applicationId ||
            typeof snapshot.layout_fingerprint !== 'string' ||
            !Array.isArray(snapshot.frames)) {
            throw new Error('Vellum state snapshot is incompatible with this application layout');
        }
        if (snapshot.application_state_version !== this.applicationStateVersion) {
            throw new Error(
                `Vellum state snapshot version ${snapshot.application_state_version ?? 'missing'} ` +
                `does not match application version ${this.applicationStateVersion}`,
            );
        }
        const frames = new Map();
        const seen = new Set();
        for (const source of snapshot.frames) {
            if (!source || typeof source.id !== 'string' || source.id.length === 0 ||
                !Array.isArray(source.hooks) || !Array.isArray(source.values) ||
                seen.has(source.id) ||
                source.hooks.some((kind) =>
                    kind !== 'state' && kind !== 'memo' && kind !== 'effect')) {
                throw new Error('Vellum state snapshot contains an invalid component frame');
            }
            seen.add(source.id);
            const frame = {
                established: true,
                cursor: 0,
                hooks: source.hooks.map((kind) => {
                    if (kind === 'state') return { kind: 'state', value: null };
                    if (kind === 'effect') {
                        return {
                            kind: 'effect',
                            dependencies: undefined,
                            cleanup: null,
                            effect: null,
                            pending: false,
                        };
                    }
                    return {
                        kind: 'memo',
                        initialized: false,
                        value: undefined,
                        dependencies: null,
                    };
                }),
            };
            const expected = source.hooks.filter((kind) => kind === 'state').length;
            if (source.values.length !== expected) {
                throw new Error('Vellum state snapshot hook layout does not match');
            }
            const valueSlots = new Set();
            for (const entry of source.values) {
                if (!Number.isInteger(entry.slot) || entry.slot < 0 ||
                    entry.slot >= frame.hooks.length || frame.hooks[entry.slot].kind !== 'state' ||
                    valueSlots.has(entry.slot)) {
                    throw new Error('Vellum state snapshot hook slot does not match');
                }
                valueSlots.add(entry.slot);
                frame.hooks[entry.slot].value = durableValue(
                    entry.value, `${source.id}[${entry.slot}]`);
            }
            frames.set(source.id, frame);
        }
        // Restore transplants state; it does not remount. Live effects keep
        // their committed instance and rerun only if their dependencies
        // differ under the restored state; this commit establishes, reruns,
        // and cleans up effects instead of deferring them to a later one.
        adoptLiveEffects(this.frames, frames);
        const model = durableValue(snapshot.model ?? null, 'model');
        const candidate = this.renderCandidate(frames, model);
        if (frameFingerprint(candidate.frames) !== snapshot.layout_fingerprint &&
            !matchesLegacyImportedFrames(frames, candidate.frames, snapshot.layout_fingerprint)) {
            throw new Error('Vellum state snapshot is incompatible with this application layout');
        }
        const previousFrames = this.frames;
        this.frames = candidate.frames;
        this.handlers = candidate.handlers;
        this.model = model;
        this.lastTree = candidate.tree;
        this.dirty = false;
        scheduleCommittedEffects(this, previousFrames, candidate.frames);
        return this.lastTree;
    }
}

export function createApp(options) {
    if (typeof options === 'function') return new Runtime(options);
    if (!options || typeof options !== 'object') {
        throw new TypeError('createApp expects a render function or options object');
    }
    return new Runtime(options.render, options);
}

export function mount(application) {
    const runtime = application instanceof Runtime ? application : createApp(application);
    runtime.setInvalidationHandler((reason, revision) => {
        const host = globalThis.__vellumHostV2;
        if (host && typeof host.invalidateJSON === 'function') {
            host.invalidateJSON(stableStringify({
                protocol: ASYNC_HOST_PROTOCOL,
                kind: 'invalidate',
                revision,
                reason,
            }));
        }
    });
    const bridge = Object.freeze({
        protocol: PROTOCOL,
        hostProtocol: ASYNC_HOST_PROTOCOL,
        renderJSON() {
            return stableStringify({ protocol: PROTOCOL, tree: runtime.render() });
        },
        dispatchJSON(requestJSON, nativeTransport = false) {
            const request = JSON.parse(requestJSON);
            if (!request || request.protocol !== PROTOCOL || typeof request.action !== 'string') {
                throw new Error(`invalid ${PROTOCOL} dispatch request`);
            }
            assertPlainJson(request.payload ?? null, 'payload');
            const envelope = {
                protocol: PROTOCOL,
                tree: runtime.dispatch(request.action, request.payload ?? null),
            };
            // Dispatch constructs a fresh validated tree. Native readers use
            // object fields by name, so they skip canonical key ordering but still
            // get the plain-JSON check (sparse arrays and non-finite values reject).
            if (nativeTransport !== true) return stableStringify(envelope);
            assertPlainJson(envelope);
            return JSON.stringify(envelope);
        },
        snapshotStateJSON() {
            return stableStringify({ protocol: PROTOCOL, state: runtime.snapshot() });
        },
        snapshotModelJSON() {
            return stableStringify({ protocol: PROTOCOL, state: { model: runtime.model } });
        },
        restoreStateJSON(snapshotJSON) {
            const envelope = JSON.parse(snapshotJSON);
            if (!envelope || envelope.protocol !== PROTOCOL) {
                throw new Error(`invalid ${PROTOCOL} state snapshot`);
            }
            const tree = envelope.kind === 'model-seed'
                ? runtime.seedModel(envelope.state)
                : runtime.restore(envelope.state);
            return stableStringify({ protocol: PROTOCOL, tree });
        },
        pumpJSON() {
            return stableStringify({
                protocol: ASYNC_HOST_PROTOCOL,
                kind: 'render-result',
                revision: runtime.revision + (runtime.dirty ? 1 : 0),
                tree: runtime.renderIfDirty(),
            });
        },
        isDirty() {
            return runtime.dirty;
        },
        hasCommand(command) {
            return services.commands.has(command);
        },
        invokeCommand(command, arguments_ = {}) {
            if (typeof command !== 'string' || command.length === 0) {
                throw new TypeError('invokeCommand requires a command id');
            }
            assertPlainJson(arguments_, 'arguments');
            // Materialize any state update that is already pending (a setter
            // called outside a dispatch) so the baseline is the tree the
            // command starts from, and only the command's own effect counts.
            const before = stableStringify(runtime.renderIfDirty());
            const tree = runtime.dispatch(`command:${command}`, arguments_);
            return stableStringify({
                protocol: PROTOCOL,
                command,
                invocations: runtime.commandInvocations.get(command) ?? 0,
                // Whether the retained tree differs from the one rendered
                // before the handler ran: the command's visible effect.
                changed: stableStringify(tree) !== before,
                tree,
            });
        },
    });
    Object.defineProperty(globalThis, '__vellum', {
        configurable: true,
        enumerable: false,
        writable: false,
        value: bridge,
    });
    return bridge;
}
