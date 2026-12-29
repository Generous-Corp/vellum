import assert from 'node:assert/strict';
import test from 'node:test';

import {
    Button,
    CustomComponent,
    Design,
    Image,
    Path,
    Plot,
    Stack,
    Text,
    TextRun,
    TextInput,
    View,
    createApp,
    jsx,
    mount,
    services,
    useCommand,
    useEffect,
    useMemo,
    useState,
} from '../src/index.js';

const protocol = 'vellum.authoring-host.v1';

test('native dispatch serializes the same tree and rejects the same invalid output', () => {
    const create = () => mount(createApp({
        initialState: { color: '#123456' },
        actions: { set: (model, color) => ({ ...model, color }) },
        render: (model) => View({ id: 'panel', style: { width: 120, height: 80,
            backgroundColor: model.color }, children: Text({ text: 'Panel' }) }),
    }));
    const request = JSON.stringify({ protocol, action: 'named:set', payload: '#654321' });
    const canonical = create().dispatchJSON(request);
    const native = create().dispatchJSON(request, true);
    assert.notEqual(native, canonical);
    assert.deepEqual(JSON.parse(native), JSON.parse(canonical));
    const invalid = JSON.stringify({ protocol, action: 'named:set', payload: null });
    for (const nativeTransport of [false, true]) {
        assert.throws(() => create().dispatchJSON(invalid, nativeTransport), /not serializable/);
    }
});

test('native dispatch rejects sparse arrays that JSON.stringify would turn into null', () => {
    for (const key of ['boxShadow', 'backgroundGradients']) {
        const app = mount(createApp({
            initialState: {},
            actions: { poke: (model) => ({ ...model }) },
            render: () => View({ id: 'panel', style: { width: 120, height: 80, [key]: new Array(1) },
                children: Text({ text: 'Panel' }) }),
        }));
        const poke = JSON.stringify({ protocol, action: 'named:poke', payload: null });
        for (const nativeTransport of [false, true]) {
            assert.throws(() => app.dispatchJSON(poke, nativeTransport), /dense array/, key);
        }
    }
});

test('observes the application model without serializing persisted frames', () => {
    const bridge = mount(createApp({
        id: 'embedded-observer', initialState: { active: false },
        render: () => jsx(View, { id: 'embedded' }),
    }));
    bridge.renderJSON();
    const persisted = bridge.snapshotStateJSON();
    assert.deepEqual(JSON.parse(bridge.snapshotModelJSON()), {
        protocol, state: { model: { active: false } },
    });
    assert.equal(bridge.snapshotStateJSON(), persisted);
});

test('exposes the v2 invalidation pump for browser async settlement', async () => {
    const invalidations = [];
    globalThis.__vellumHostV2 = {
        invalidateJSON(value) {
            invalidations.push(JSON.parse(value));
        },
    };
    try {
        let resolveUpdate;
        function AsyncState() {
            const [value, setValue] = useState('initial');
            resolveUpdate = () => Promise.resolve().then(() => setValue('settled'));
            return jsx(View, {
                id: 'async-root',
                style: { width: 100, height: 100 },
                children: jsx(Text, { id: 'async-value', children: value }),
            });
        }
        const bridge = mount(AsyncState);
        assert.equal(bridge.hostProtocol, 'vellum.authoring-host.v2');
        bridge.renderJSON();
        await resolveUpdate();
        assert.equal(bridge.isDirty(), true);
        assert.deepEqual(invalidations, [{
            protocol: 'vellum.authoring-host.v2',
            kind: 'invalidate',
            revision: 2,
            reason: 'state',
        }]);
        const pumped = JSON.parse(bridge.pumpJSON());
        assert.equal(pumped.protocol, 'vellum.authoring-host.v2');
        assert.equal(pumped.kind, 'render-result');
        assert.equal(pumped.revision, 2);
        assert.equal(pumped.tree.children[0].children[0].text, 'settled');
        assert.equal(bridge.isDirty(), false);
    } finally {
        delete globalThis.__vellumHostV2;
    }
});

test('browser timers and promises settle through the same bounded pump state', async () => {
    const order = [];
    let update;
    function ScheduledState() {
        const [value, setValue] = useState('initial');
        update = setValue;
        return jsx(View, {
            id: 'scheduled-root',
            style: { width: 100, height: 100 },
            children: jsx(Text, { id: 'scheduled-value', children: value }),
        });
    }
    const bridge = mount(ScheduledState);
    bridge.renderJSON();
    await new Promise((resolve) => {
        setTimeout(() => {
            order.push('first');
            Promise.resolve().then(() => {
                order.push('promise');
                update(order.join(','));
            });
        }, 5);
        const cancelled = setTimeout(() => order.push('cancelled'), 5);
        clearTimeout(cancelled);
        setTimeout(() => {
            order.push('late');
            update(order.join(','));
            resolve();
        }, 10);
    });
    const pumped = JSON.parse(bridge.pumpJSON());
    assert.equal(pumped.tree.children[0].children[0].text, 'first,promise,late');
    assert.deepEqual(order, ['first', 'promise', 'late']);
});

test('useEffect runs after commit, respects dependencies, and cleans up', async () => {
    const events = [];
    let setValue;
    function EffectFixture() {
        const [value, update] = useState('first');
        setValue = update;
        useEffect(() => {
            events.push(`start:${value}`);
            return () => events.push(`stop:${value}`);
        }, [value]);
        return jsx(View, {
            id: 'effect-root',
            style: { width: 100, height: 100 },
            children: jsx(Text, { id: 'effect-value', children: value }),
        });
    }
    const bridge = mount(EffectFixture);
    bridge.renderJSON();
    assert.deepEqual(events, []);
    await Promise.resolve();
    assert.deepEqual(events, ['start:first']);
    setValue('second');
    bridge.pumpJSON();
    await Promise.resolve();
    assert.deepEqual(events, ['start:first', 'stop:first', 'start:second']);
    bridge.renderJSON();
    await Promise.resolve();
    assert.deepEqual(events, ['start:first', 'stop:first', 'start:second']);
});

function effectCounter(events) {
    function Counter() {
        const [count, setCount] = useState(0);
        useEffect(() => {
            events.push('mount:start');
            return () => events.push('mount:stop');
        }, []);
        useEffect(() => {
            events.push(`count:start:${count}`);
            return () => events.push(`count:stop:${count}`);
        }, [count]);
        return jsx(Button, {
            id: 'increment',
            onPress: () => setCount((value) => value + 1),
            children: `Count ${count}`,
        });
    }
    return Counter;
}

const settleEffects = () => new Promise((resolve) => setImmediate(resolve));

function press(bridge, tree) {
    return JSON.parse(bridge.dispatchJSON(JSON.stringify({
        protocol, action: tree.events.press, payload: null,
    }))).tree;
}

test('in-place restore keeps unchanged effects live without rerunning them', async () => {
    const events = [];
    const bridge = mount(createApp({ id: 'effect-restore', render: effectCounter(events) }));
    let tree = JSON.parse(bridge.renderJSON()).tree;
    await settleEffects();
    const snapshot = bridge.snapshotStateJSON();
    events.length = 0;
    tree = JSON.parse(bridge.restoreStateJSON(snapshot)).tree;
    await settleEffects();
    assert.deepEqual(events, []);
    tree = press(bridge, tree);
    await settleEffects();
    assert.deepEqual(events, ['count:stop:0', 'count:start:1']);
});

test('restore reruns an effect whose dependencies changed at the restore commit', async () => {
    const events = [];
    const bridge = mount(createApp({ id: 'effect-restore', render: effectCounter(events) }));
    let tree = JSON.parse(bridge.renderJSON()).tree;
    tree = press(bridge, tree);
    await settleEffects();
    const snapshot = bridge.snapshotStateJSON();
    tree = press(bridge, tree);
    await settleEffects();
    events.length = 0;
    tree = JSON.parse(bridge.restoreStateJSON(snapshot)).tree;
    assert.equal(tree.children[0].text, 'Count 1');
    await settleEffects();
    assert.deepEqual(events, ['count:stop:2', 'count:start:1']);
    events.length = 0;
    bridge.pumpJSON();
    await settleEffects();
    assert.deepEqual(events, []);
});

test('restore cleans up effects of components the restored state unmounts', async () => {
    const events = [];
    function Detail() {
        useEffect(() => {
            events.push('detail:start');
            return () => events.push('detail:stop');
        }, []);
        return jsx(Text, { id: 'detail', children: 'Detail' });
    }
    function Application() {
        const [open, setOpen] = useState(false);
        return jsx(Stack, {
            id: 'shell',
            children: [
                jsx(Button, {
                    id: 'toggle',
                    onPress: () => setOpen((value) => !value),
                    children: open ? 'Close' : 'Open',
                }),
                open ? jsx(Detail, {}, 'detail') : null,
            ],
        });
    }
    const bridge = mount(createApp({ id: 'effect-unmount', render: Application }));
    let tree = JSON.parse(bridge.renderJSON()).tree;
    const closed = bridge.snapshotStateJSON();
    tree = press(bridge, tree.children[0]);
    await settleEffects();
    assert.deepEqual(events, ['detail:start']);
    tree = JSON.parse(bridge.restoreStateJSON(closed)).tree;
    await settleEffects();
    assert.deepEqual(events, ['detail:start', 'detail:stop']);
});

test('restore into a fresh runtime establishes effects at restore', async () => {
    const events = [];
    const first = mount(createApp({ id: 'effect-restore', render: effectCounter(events) }));
    let tree = JSON.parse(first.renderJSON()).tree;
    press(first, tree);
    await settleEffects();
    const snapshot = first.snapshotStateJSON();
    events.length = 0;
    const fresh = mount(createApp({ id: 'effect-restore', render: effectCounter(events) }));
    tree = JSON.parse(fresh.restoreStateJSON(snapshot)).tree;
    assert.equal(tree.children[0].text, 'Count 1');
    await settleEffects();
    assert.deepEqual(events, ['mount:start', 'count:start:1']);
});

test('back-to-back commits run each effect cleanup exactly once', async () => {
    const events = [];
    function Counter() {
        const [count, setCount] = useState(0);
        useEffect(() => {
            events.push(`start:${count}`);
            return () => events.push(`stop:${count}`);
        }, [count]);
        return jsx(Button, {
            id: 'increment',
            onPress: () => setCount((value) => value + 1),
            children: `Count ${count}`,
        });
    }
    const bridge = mount(Counter);
    let tree = JSON.parse(bridge.renderJSON()).tree;
    await settleEffects();
    tree = press(bridge, tree);
    tree = press(bridge, tree);
    await settleEffects();
    assert.deepEqual(events, ['start:0', 'stop:0', 'start:2']);
});

test('renders one deterministic serializable retained tree', () => {
    const bridge = mount(() => jsx(View, {
        id: 'screen',
        style: { width: 320, backgroundColor: '#101828' },
        children: jsx(Text, { id: 'title', children: ['Hello ', 7] }),
    }));
    const first = bridge.renderJSON();
    const second = bridge.renderJSON();
    assert.equal(first, second);
    const envelope = JSON.parse(first);
    assert.equal(envelope.protocol, protocol);
    assert.equal(envelope.tree.id, 'screen');
    assert.equal(envelope.tree.children[0].children[0].text, 'Hello ');
    assert.equal(envelope.tree.children[0].children[1].text, '7');
    assert.equal(JSON.stringify(envelope).includes('function'), false);
});

test('a text paint box passes with a finite x and a positive width only', () => {
    assert.deepEqual({ ...renderPaintStyle({ textPaintBox: { x: -20, width: 140 } }).textPaintBox },
        { x: -20, width: 140 });
    for (const box of [{ x: 0 }, { width: 10 }, { x: 0, width: 0 }, { x: NaN, width: 10 },
        { x: 0, width: Infinity }, { x: 0, width: 10, height: 5 }, 'wide', null]) {
        assert.throws(() => renderPaintStyle({ textPaintBox: box }), TypeError);
    }
});

test('serializes bounded gradient, shadow, and attributed-run styles', () => {
    const tree = JSON.parse(mount(() => jsx(View, {
        id: 'styled-card',
        style: {
            width: 240,
            height: 120,
            backgroundLinearGradient: {
                angle: 135,
                repeating: true,
                repeatLength: 48,
                stops: [
                    { position: 0, color: '#0f172a' },
                    { position: 1, color: '#14b8a6' },
                ],
            },
            boxShadow: {
                offsetX: 4,
                offsetY: 6,
                blurRadius: 12,
                spreadRadius: 3,
                color: '#00000066',
            },
        },
        children: jsx(Text, {
            id: 'styled-text',
            style: { fontFamily: 'Jost', fontWeight: 600 },
            children: jsx(TextRun, {
                style: { color: '#ffffff', letterSpacing: 1.5,
                    textDecoration: 'underline line-through' },
                children: ['Acc', 'ent'],
            }),
        }),
    })).renderJSON()).tree;
    assert.equal(tree.style.backgroundLinearGradient.angle, 135);
    assert.equal(tree.style.backgroundLinearGradient.repeatLength, 48);
    assert.equal(tree.style.boxShadow.spreadRadius, 3);
    assert.equal(tree.children[0].children[0].style.letterSpacing, 1.5);
    assert.equal(tree.children[0].children[0].text, 'Accent');
    assert.deepEqual(tree.children[0].children[0].children, []);
    assert.throws(() => mount(() => jsx(Text, {
        text: 'Parent', children: jsx(TextRun, { children: 'Child' }),
    })).renderJSON(), /Text accepts text or children, not both/);
    assert.throws(() => mount(() => jsx(Text, {
        children: jsx(TextRun, { id: 'link', onPress: () => {}, children: 'Link' }),
    })).renderJSON(), /TextRun does not support prop id/);
    assert.throws(() => mount(() => jsx(View, {
        style: { boxShadow: { color: () => '#000000' } },
    })).renderJSON(), /hex color/);
    assert.throws(() => mount(() => jsx(View, {
        style: { backgroundLinearGradient: true },
    })).renderJSON(), /must be a plain object/);
    assert.deepEqual(renderPaintStyle({ dropShadow: {
        color: '#11223380', offsetX: 2, offsetY: -3, sigma: 4,
    } }).dropShadow, { color: '#11223380', offsetX: 2, offsetY: -3, sigma: 4 });
    assert.throws(() => mount(() => jsx(Text, {
        children: jsx(TextRun, { style: { dropShadow: { color: '#000000' } }, children: 'x' }),
    })).renderJSON(), /TextRun style\.dropShadow is not supported/);
    assert.throws(() => mount(() => jsx(View, {
        style: { dropShadow: { color: 'red' } },
    })).renderJSON(), /dropShadow\.color must be a hex color/);
    assert.throws(() => mount(() => jsx(View, {
        style: { dropShadow: { color: '#000000', sigma: 129 } },
    })).renderJSON(), /dropShadow\.sigma exceeds the retained effect limit/);
    assert.throws(() => mount(() => jsx(View, {
        style: { backgroundLinearGradient: {
            angle: 0,
            stops: Array.from({ length: 65 }, (_, index) => ({
                position: index / 64, color: '#000000',
            })),
        } },
    })).renderJSON(), /between 2 and 64 stops/);
});

function renderPaintStyle(style, tokenRefs) {
    return JSON.parse(mount(() => jsx(View, {
        id: 'paint', style, tokenRefs,
    })).renderJSON()).tree.style;
}

const shadow = { offsetX: -2, offsetY: 3, blurRadius: 4, spreadRadius: 1, color: '#00000080' };

test('retains one to eight box shadows and rejects a ninth', () => {
    const shadows = Array.from({ length: 9 }, (_, offsetY) => ({ ...shadow, offsetY }));
    for (const count of [1, 8]) {
        const boxShadow = shadows.slice(0, count);
        assert.deepEqual(renderPaintStyle({ boxShadow }).boxShadow, boxShadow);
    }
    assert.throws(() => renderPaintStyle({ boxShadow: shadows }), /between 1 and 8 shadows/);
});

test('rejects a nested box-shadow array at the invalid entry', () => {
    assert.throws(() => renderPaintStyle({ boxShadow: [shadow, [shadow]] }),
        /style\.boxShadow\[1\] must be a plain object/);
});

test('retains a solid border and rejects malformed fields', () => {
    const border = { width: 2.5, style: 'solid', color: '#a1B2c380' };
    assert.deepEqual(renderPaintStyle({ border }).border, border);
    for (const [fields, error] of [
        [{ width: -1 }, /border\.width must be a non-negative finite number/],
        [{ width: '2px' }, /border\.width must be a non-negative finite number/],
        [{ style: 'dashed' }, /border\.style must be solid/],
        [{ color: 'red' }, /border\.color must be a hex color/],
        [{ color: '#12345g' }, /border\.color must be a hex color/],
    ]) {
        assert.throws(() => renderPaintStyle({ border: { ...border, ...fields } }), error);
    }
});

test('rejects box-shadow token slots on multiple shadows', () => {
    const tokenRefs = {
        boxShadow: { path: 'shadow.color', layer: 'import', value: shadow.color },
    };
    const single = { boxShadow: [shadow] };
    const multiple = { boxShadow: [shadow, { ...shadow, color: '#ffffff' }] };
    assert.throws(() => renderPaintStyle(multiple, tokenRefs),
        /tokenRefs\.boxShadow is not a token slot/);
    assert.deepEqual(renderPaintStyle(single, tokenRefs).boxShadow, single.boxShadow);
});

test('serializes and validates the gradient vocabulary', () => {
    const stops = [{ position: 0, color: '#ff0000' }, { position: 1, color: '#0000ff' }];
    const twoCircle = {
        kind: 'two-circle-radial', focalX: 0.25, focalY: 0.5, startRadius: 0, endRadius: 0.75,
        spread: 'reflect', interpolation: 'oklab', colorSpace: 'display-p3', stops,
    };
    const tree = JSON.parse(mount(() => jsx(View, {
        id: 'gradient', style: { width: 100, height: 60, backgroundGradient: twoCircle },
    })).renderJSON()).tree;
    assert.deepEqual(tree.style.backgroundGradient, twoCircle);
    const root = JSON.parse(mount(() => jsx(View, {
        id: 'line-root', style: { width: 20, height: 20 },
        children: jsx(Path, {
            id: 'line', d: 'M0 0 L10 0', stroke: { angle: 90, stops }, strokeWidth: 2,
        }),
    })).renderJSON()).tree;
    assert.deepEqual(root.children[0].stroke, { angle: 90, stops });
    const rejects = (gradient, pattern) => assert.throws(() => mount(() => jsx(View, {
        style: { backgroundGradient: { stops, ...gradient } },
    })).renderJSON(), pattern);
    rejects({ kind: 'spiral' }, /kind must be one of linear, radial, two-circle-radial, conic/);
    rejects({ kind: 'conic', spread: 1 }, /spread must be one of pad, repeat, reflect/);
    rejects({ angle: 0, spread: 'pad', repeating: true }, /repeating contradicts/);
    rejects({ kind: 'radial', radiusX: -1 }, /radiusX must be a non-negative finite number/);
    rejects({ kind: 'conic', colorSpace: 'oklab' },
        /colorSpace must be one of srgb, linear-srgb, display-p3/);
    rejects({ stops }, /angle must be a finite number/);
    rejects({ kind: 'radial', angle: 30 }, /angle does not apply to a radial gradient/);
    rejects({ kind: 'two-circle-radial', angle: 30 },
        /angle does not apply to a two-circle-radial gradient/);
    rejects({ angle: 0, centerX: 0.2 }, /centerX does not apply to a linear gradient/);
    rejects({ kind: 'conic', focalY: 0.2 }, /focalY does not apply to a conic gradient/);
    rejects({ kind: 'radial', focalX: 0.2 }, /focalX does not apply to a radial gradient/);
});

test('serializes a path node with SVG paint properties', () => {
    const tree = JSON.parse(mount(() => jsx(View, {
        id: 'canvas-root',
        style: { width: 120, height: 120 },
        children: jsx(Path, {
            id: 'star',
            d: 'M60 10 L90 100 L15 45 H105 L30 100 Z',
            fillRule: 'evenodd',
            fill: { angle: 90, stops: [
                { position: 0, color: '#f59e0b' },
                { position: 1, color: '#ef4444' },
            ] },
            stroke: '#111827',
            strokeWidth: 3,
            strokeLineJoin: 'round',
            strokeLineCap: 'square',
            strokeMiterLimit: 2,
            strokeDasharray: [6, 3],
            strokeDashoffset: 1,
            style: { width: 120, height: 120 },
        }),
    })).renderJSON()).tree;
    const star = tree.children[0];
    assert.equal(star.type, 'path');
    assert.equal(star.d, 'M60 10 L90 100 L15 45 H105 L30 100 Z');
    assert.equal(star.fillRule, 'evenodd');
    assert.equal(star.fill.stops.length, 2);
    assert.equal(star.stroke, '#111827');
    assert.equal(star.strokeWidth, 3);
    assert.equal(star.strokeLineJoin, 'round');
    assert.equal(star.strokeLineCap, 'square');
    assert.equal(star.strokeMiterLimit, 2);
    assert.deepEqual(star.strokeDasharray, [6, 3]);
    assert.equal(star.strokeDashoffset, 1);
    assert.deepEqual(star.children, []);

    const plain = JSON.parse(mount(() => jsx(Path, {
        id: 'plain', d: 'M0 0 L10 10', fill: 'none',
    })).renderJSON()).tree;
    assert.deepEqual(
        Object.keys(plain).filter((name) => name !== 'style').sort(),
        ['children', 'd', 'fill', 'id', 'type'],
    );

    const rejects = (properties, pattern) => assert.throws(
        () => mount(() => jsx(Path, { id: 'bad', d: 'M0 0', ...properties })).renderJSON(),
        pattern);
    rejects({ d: undefined }, /Path d must be SVG path data/);
    rejects({ d: 'M'.repeat(65537) }, /at most 65536 UTF-8 bytes/);
    rejects({ fillRule: 'winding' }, /fillRule must be one of nonzero, evenodd/);
    rejects({ fill: 'red' }, /fill must be a hex color, none, or a linear gradient/);
    rejects({ fill: { angle: 0, stops: [] } }, /between 2 and 64 stops/);
    rejects({ stroke: 12 }, /stroke must be a hex color or none/);
    rejects({ strokeWidth: -1 }, /strokeWidth must be a non-negative finite number/);
    rejects({ strokeMiterLimit: 0.5 }, /strokeMiterLimit must be at least 1/);
    rejects({ strokeLineJoin: 'arcs' }, /strokeLineJoin must be one of miter, round, bevel/);
    rejects({ strokeLineCap: 'flat' }, /strokeLineCap must be one of butt, round, square/);
    rejects({ strokeDasharray: [1, Number.NaN] }, /strokeDasharray\[1\] must be/);
    rejects({ strokeDasharray: Array(65).fill(1) }, /at most 64 numbers/);
    rejects({ strokeDashoffset: Infinity }, /strokeDashoffset must be a finite number/);
    rejects({ children: jsx(View, {}) }, /Path does not accept children/);
});

test('serializes a plot node bound to a value-feed channel', () => {
    const tree = JSON.parse(mount(() => jsx(View, {
        id: 'scopes',
        style: { width: 200, height: 100 },
        children: [
            jsx(Plot, {
                id: 'scope', plot: 'line', channel: 'output', source: 'scalar', slots: 240,
                history: 'sweep', min: -1, max: 1, lineWidth: 2, lineColor: '#f97316',
                style: { width: 120, height: 60, backgroundColor: '#111827' },
            }),
            jsx(Plot, { id: 'level', plot: 'meter', channel: 'meters', audioChannel: 1 }),
        ],
    })).renderJSON()).tree;
    const [scope, level] = tree.children;
    assert.equal(scope.type, 'plot');
    assert.deepEqual(
        Object.keys(scope).filter((name) => !['style', 'children'].includes(name)).sort(),
        ['channel', 'history', 'id', 'lineColor', 'lineWidth', 'max', 'min', 'plot', 'slots',
            'source', 'type'],
    );
    assert.equal(scope.slots, 240);
    assert.equal(level.audioChannel, 1);
    assert.deepEqual(level.children, []);

    const rejects = (properties, pattern) => assert.throws(
        () => mount(() => jsx(Plot, { id: 'bad', plot: 'line', channel: 'c', slots: 4,
            ...properties })).renderJSON(),
        pattern);
    rejects({ plot: 'pie' }, /plot must be one of line, area, bar, meter/);
    rejects({ channel: '' }, /channel must name a value-feed channel/);
    rejects({ slots: undefined }, /slots is required for a line plot/);
    rejects({ slots: 2.5 }, /slots must be a whole number from 1 to 4194304/);
    rejects({ audioChannel: -1 }, /audioChannel must be a whole number from 0 to 1024/);
    rejects({ history: 'loop' }, /history must be one of scroll, sweep/);
    rejects({ lineWidth: -1 }, /lineWidth must be a non-negative finite number/);
    rejects({ min: Number.NaN }, /min must be a finite number/);
    rejects({ lineColor: 'red' }, /lineColor must be a hex color/);
    // The native renderer holds ranges as floats: these match its refusals.
    rejects({ min: 1, max: 1.00000001 }, /value range must not be empty once rounded to float/);
    rejects({ max: 1e100 }, /max must be within float range/);
    rejects({ max: 3.4028235e38 }, /max must be within float range/);
    rejects({ source: null }, /source must be one of/);
    assert.doesNotThrow(() => mount(() => jsx(Plot, { id: 'wide', plot: 'line', channel: 'c',
        slots: 4, lineWidth: 4096.0000001 })).renderJSON());
    rejects({ children: jsx(View, {}) }, /Plot does not accept children/);

    // Each style reads only the channel shapes native materialization accepts.
    rejects({ source: 'meter' }, /source must be scalar or vector for a line plot/);
    rejects({ plot: 'area', source: 'meter' }, /source must be scalar or vector for a area plot/);
    rejects({ plot: 'bar', source: 'scalar' }, /source must be vector for a bar plot/);
    rejects({ plot: 'bar', source: 'meter' }, /source must be vector for a bar plot/);
    rejects({ plot: 'meter', source: 'vector' }, /source must be meter for a meter plot/);
    rejects({ plot: 'meter', source: 'scalar' }, /source must be meter for a meter plot/);
    // Widths and gaps stop at native kMaxPlotStroke (4096), inclusive.
    rejects({ lineWidth: 4097 }, /lineWidth must be at most 4096/);
    rejects({ plot: 'bar', barGap: 4096.5 }, /barGap must be at most 4096/);
    rejects({ plot: 'meter', peakWidth: 1e30 }, /peakWidth must be at most 4096/);
    // The effective value range (min defaults to 0, max to 1) must not be empty.
    rejects({ min: 1, max: 1 }, /value range must not be empty/);
    rejects({ min: 1 }, /value range must not be empty/);
    rejects({ max: 0 }, /value range must not be empty/);
    const accepts = (properties) => mount(() => jsx(Plot, {
        id: 'ok', plot: 'line', channel: 'c', slots: 4, ...properties })).renderJSON();
    for (const properties of [
        { source: 'scalar' }, { source: 'vector' }, { plot: 'area', source: 'scalar' },
        { plot: 'area', source: 'vector' }, { plot: 'bar', source: 'vector' },
        { plot: 'meter', source: 'meter' }, { plot: 'bar' }, { plot: 'meter' },
        { lineWidth: 4096, barGap: 4096, peakWidth: 4096 }, { lineWidth: 0 },
        { min: 1, max: 0 }, { min: -1 }, { max: 2 }, { min: 0.5, max: 0.25 },
    ]) {
        assert.doesNotThrow(() => accepts(properties), JSON.stringify(properties));
    }
});

test('serializes an image node with fit, sampling and a source rectangle', () => {
    const hash = 'sha256:' + 'a'.repeat(64);
    const logo = JSON.parse(mount(() => jsx(Image, {
        id: 'logo',
        source: hash,
        fit: 'contain',
        sampling: 'nearest',
        sourceRect: { x: 1, y: 2, width: 3, height: 4 },
        style: { width: 40, height: 40 },
    })).renderJSON()).tree;
    assert.equal(logo.type, 'image');
    assert.equal(logo.source, hash);
    assert.equal(logo.fit, 'contain');
    assert.equal(logo.sampling, 'nearest');
    assert.deepEqual(logo.sourceRect, { x: 1, y: 2, width: 3, height: 4 });

    const plain = JSON.parse(mount(() => jsx(Image, { id: 'plain', source: hash })).renderJSON())
        .tree;
    assert.deepEqual(
        Object.keys(plain).filter((name) => name !== 'style').sort(),
        ['children', 'id', 'source', 'type'],
    );

    const rejects = (properties, pattern) => assert.throws(
        () => mount(() => jsx(Image, { id: 'bad', source: hash, ...properties })).renderJSON(),
        pattern);
    rejects({ fit: 'stretch' }, /fit must be one of fill, contain, cover, none/);
    rejects({ sampling: 'cubic' }, /sampling must be one of nearest, linear/);
    rejects({ sourceRect: [0, 0, 1, 1] }, /sourceRect/);
    rejects({ sourceRect: { x: 0, y: 0, width: -1, height: 1 } },
        /sourceRect.width must be a non-negative finite number/);
    rejects({ sourceRect: { x: Number.NaN, y: 0, width: 1, height: 1 } },
        /sourceRect.x must be a finite number/);
    rejects({ children: jsx(View, {}) }, /content-hash source does not accept children/);
});

test('retains declared scroll containers for native and browser hosts', () => {
    const tree = JSON.parse(mount(() => jsx(Stack, {
        id: 'scroll-list',
        scroll: 'vertical',
        children: jsx(Text, { children: 'Scrollable' }),
    })).renderJSON()).tree;
    assert.equal(tree.scroll, 'vertical');
    assert.throws(() => mount(() => jsx(Stack, {
        id: 'invalid-scroll',
        scroll: 'diagonal',
    })).renderJSON(), /scroll must be horizontal or vertical/);
});

test('serializes a declared custom component with an explicit portable fallback', () => {
    const bridge = mount(() => jsx(CustomComponent, {
        id: 'meter',
        component: 'level-meter',
        properties: { values: [0.2, 0.7, 0.4], accent: '#14b8a6' },
        style: { width: 240, height: 96 },
        children: jsx(View, {
            id: 'meter-fallback',
            style: { width: 240, height: 96, backgroundColor: '#14b8a6' },
        }),
    }));
    const tree = JSON.parse(bridge.renderJSON()).tree;
    assert.equal(tree.type, 'custom');
    assert.equal(tree.component, 'level-meter');
    assert.deepEqual(tree.properties.values, [0.2, 0.7, 0.4]);
    assert.equal(tree.children[0].id, 'meter-fallback');

    assert.throws(() => mount(() => jsx(CustomComponent, {
        component: 'Private::Thing', properties: {},
    })).renderJSON(), /lowercase declared identifier/);
});

test('dispatches inline JSX behavior and persists hook state', () => {
    function Counter() {
        const [count, setCount] = useState(0);
        const label = useMemo(() => `Count ${count}`, [count]);
        return jsx(Stack, {
            id: 'counter',
            children: [
                jsx(Text, { id: 'count', children: label }),
                jsx(Button, {
                    id: 'increment',
                    onPress: () => setCount((value) => value + 1),
                    children: 'Increment',
                }),
            ],
        });
    }
    const bridge = mount(Counter);
    let tree = JSON.parse(bridge.renderJSON()).tree;
    assert.equal(tree.children[0].children[0].text, 'Count 0');
    const action = tree.children[1].events.press;
    tree = JSON.parse(bridge.dispatchJSON(JSON.stringify({
        protocol,
        action,
        payload: { pointerType: 'mouse' },
    }))).tree;
    assert.equal(tree.children[0].children[0].text, 'Count 1');

    const snapshot = bridge.snapshotStateJSON();
    bridge.dispatchJSON(JSON.stringify({ protocol, action, payload: null }));
    tree = JSON.parse(bridge.restoreStateJSON(snapshot)).tree;
    assert.equal(tree.children[0].children[0].text, 'Count 1');
});

test('TextInput v1 is controlled, serializable, and dispatches semantic input events', () => {
    function Editor() {
        const [value, setValue] = useState('Draft');
        const [submitted, setSubmitted] = useState(false);
        return jsx(Stack, {
            id: 'editor',
            style: { width: 320, height: 160 },
            children: [
                jsx(TextInput, {
                    id: 'title-input',
                    value,
                    placeholder: 'Board title',
                    onChange: (payload) => setValue(payload.value),
                    onSubmit: () => setSubmitted(true),
                }),
                jsx(Text, { id: 'result', children: `${value}:${submitted}` }),
            ],
        });
    }
    const bridge = mount(Editor);
    let tree = JSON.parse(bridge.renderJSON()).tree;
    const input = tree.children[0];
    assert.deepEqual({
        type: input.type,
        primitiveVersion: input.primitiveVersion,
        value: input.value,
        placeholder: input.placeholder,
    }, {
        type: 'text-input', primitiveVersion: 1, value: 'Draft', placeholder: 'Board title',
    });
    tree = JSON.parse(bridge.dispatchJSON(JSON.stringify({
        protocol,
        action: input.events.change,
        payload: { value: 'Roadmap', inputType: 'scenario' },
    }))).tree;
    assert.equal(tree.children[0].value, 'Roadmap');
    assert.equal(tree.children[1].children[0].text, 'Roadmap:false');
    tree = JSON.parse(bridge.dispatchJSON(JSON.stringify({
        protocol,
        action: tree.children[0].events.submit,
        payload: { value: 'Roadmap' },
    }))).tree;
    assert.equal(tree.children[1].children[0].text, 'Roadmap:true');
});

test('TextInput serializes UTF-16 selection, composition handlers, and semantic state', () => {
    const events = [];
    const bridge = mount(() => jsx(TextInput, {
        id: 'localized-title',
        value: 'A😀B',
        selection: {start: 1, end: 3},
        accessibilityLabel: 'Localized title',
        accessibilityValue: 'A, emoji, B',
        accessibilityState: {disabled: false, selected: true},
        onChange: payload => events.push(['change', payload]),
        onSelectionChange: payload => events.push(['selection', payload]),
        onCompositionStart: payload => events.push(['start', payload]),
        onCompositionUpdate: payload => events.push(['update', payload]),
        onCompositionEnd: payload => events.push(['end', payload]),
    }));
    const input = JSON.parse(bridge.renderJSON()).tree;
    assert.deepEqual(input.selection, {start: 1, end: 3});
    assert.equal(input.accessibilityLabel, 'Localized title');
    assert.equal(input.accessibilityValue, 'A, emoji, B');
    assert.deepEqual(input.accessibilityState, {disabled: false, selected: true});
    for (const [name, expected] of [
        ['selectionChange', 'selection'], ['compositionStart', 'start'],
        ['compositionUpdate', 'update'], ['compositionEnd', 'end'],
    ]) {
        bridge.dispatchJSON(JSON.stringify({
            protocol, action: input.events[name],
            payload: {text: 'に', selection: {start: 2, end: 2}},
        }));
        assert.equal(events.at(-1)[0], expected);
    }
});

test('TextInput v1 rejects unversioned, uncontrolled, and oversized payloads', () => {
    assert.throws(
        () => mount(() => jsx('text-input', { id: 'raw', value: '', onChange() {} })).renderJSON(),
        /unsupported TextInput primitive version/,
    );
    assert.throws(
        () => mount(() => jsx(TextInput, { id: 'missing-change', value: '' })).renderJSON(),
        /requires onChange/,
    );
    assert.throws(
        () => mount(() => jsx(TextInput, {
            id: 'too-long', value: 'x'.repeat(65537), onChange() {},
        })).renderJSON(),
        /at most 65536 UTF-8 bytes/,
    );
    assert.throws(
        () => mount(() => jsx(TextInput, {
            id: 'bad-selection', value: 'abc', selection: {start: 1, end: 4},
            onChange() {},
        })).renderJSON(),
        /ordered UTF-16 range/,
    );
});

test('supports named model actions for imported/generated components', () => {
    const app = createApp({
        initialState: { boards: 1 },
        actions: {
            addBoard(model) {
                return { boards: model.boards + 1 };
            },
        },
        render(model) {
            return jsx(Button, {
                id: 'add-board',
                onPress: 'addBoard',
                children: `Boards ${model.boards}`,
            });
        },
    });
    const bridge = mount(app);
    let tree = JSON.parse(bridge.renderJSON()).tree;
    assert.equal(tree.children[0].text, 'Boards 1');
    tree = JSON.parse(bridge.dispatchJSON(JSON.stringify({
        protocol,
        action: tree.events.press,
    }))).tree;
    assert.equal(tree.children[0].text, 'Boards 2');
});

test('materializes normalized DesignIR and binds behavior by stable node id', () => {
    let presses = 0;
    const document = {
        source: { key: 'main', namespace: 'main', revision: 'board-b' },
        tokens: {
            'main.color.canvas': { $value: '#0f172a' },
            'main.color.accent': { $value: '#22c55e' },
        },
        root: {
            id: 'main/root',
            kind: 'view',
            properties: {
                layout: { display: 'flex', direction: 'column', gap: 12 },
                paint: { backgroundColor: '{color.canvas}' },
            },
            children: [{
                id: 'main/action',
                kind: 'button',
                text: 'Create board',
                properties: { paint: { backgroundColor: '{color.accent}' } },
                children: [],
            }],
        },
    };
    const bridge = mount(() => jsx(Design, {
        document,
        actions: { 'main/action': () => { presses += 1; } },
    }));
    let tree = JSON.parse(bridge.renderJSON()).tree;
    assert.equal(tree.id, 'main/root');
    assert.equal(tree.style.backgroundColor, '#0f172a');
    assert.equal(tree.children[0].style.backgroundColor, '#22c55e');
    assert.equal(tree.children[0].text, 'Create board');
    tree = JSON.parse(bridge.dispatchJSON(JSON.stringify({
        protocol,
        action: tree.children[0].events.press,
    }))).tree;
    assert.equal(presses, 1);
    assert.equal(tree.id, 'main/root');
});

test('connects generated reimport bindings to developer-owned named actions', () => {
    let presses = 0;
    const document = {
        source: { key: 'main', namespace: 'main', revision: 'board-b' },
        root: {
            id: 'main/root',
            kind: 'view',
            properties: {},
            children: [{
                id: 'main/create-v2',
                kind: 'button',
                text: 'Create board',
                properties: {},
                children: [],
            }],
        },
    };
    const bindings = {
        schema: 'vellum.generated-bindings.v1',
        revision: 'board-b',
        sourceKey: 'main',
        bindings: [{
            action: 'boards.create',
            event: 'press',
            originalNodeId: 'main/create-v1',
            resolvedNodeId: 'main/create-v2',
        }],
    };
    const bridge = mount(() => jsx(Design, {
        actions: { 'boards.create': () => { presses += 1; } },
        bindings,
        document,
    }));
    let tree = JSON.parse(bridge.renderJSON()).tree;
    assert.equal(typeof tree.children[0].events.press, 'string');
    tree = JSON.parse(bridge.dispatchJSON(JSON.stringify({
        protocol,
        action: tree.children[0].events.press,
    }))).tree;
    assert.equal(presses, 1);
    assert.equal(tree.children[0].id, 'main/create-v2');

    assert.throws(() => mount(() => jsx(Design, {
        actions: {},
        bindings,
        document,
    })).renderJSON(), /has no developer-owned action/);
    assert.throws(() => mount(() => jsx(Design, {
        actions: { 'boards.create': () => {} },
        bindings: {
            ...bindings,
            bindings: [{ ...bindings.bindings[0], resolvedNodeId: 'main/missing' }],
        },
        document,
    })).renderJSON(), /binding target is missing/);
    assert.throws(() => mount(() => jsx(Design, {
        actions: {},
        bindings: {
            ...bindings,
            bindings: [{ ...bindings.bindings[0], action: 'toString' }],
        },
        document,
    })).renderJSON(), /has no developer-owned action/);
    assert.throws(() => mount(() => jsx(Design, {
        actions: { 'boards.create': () => {} },
        bindings: { ...bindings, revision: 'board-a' },
        document,
    })).renderJSON(), /revision does not match/);
    assert.throws(() => mount(() => jsx(Design, {
        actions: { 'boards.create': () => {} },
        bindings: { ...bindings, sourceKey: 'other' },
        document,
    })).renderJSON(), /source does not match/);
    assert.throws(() => mount(() => jsx(Design, {
        actions: { 'boards.create': () => {} },
        bindings: {
            ...bindings,
            bindings: [
                bindings.bindings[0],
                { ...bindings.bindings[0] },
            ],
        },
        document,
    })).renderJSON(), /duplicate Design binding/);
    assert.throws(() => mount(() => jsx(Design, {
        actions: { 'boards.create': () => {} },
        bindings: {
            ...bindings,
            bindings: [{ ...bindings.bindings[0], event: 'hover' }],
        },
        document,
    })).renderJSON(), /unsupported event/);
});

test('requires explicit stable IDs on interactive nodes', () => {
    const bridge = mount(() => jsx(Button, { onPress() {}, children: 'No id' }));
    assert.throws(() => bridge.renderJSON(), /requires an explicit stable id/);
});

test('rejects non-serializable style and malformed host requests', () => {
    const badStyle = mount(() => jsx(View, { id: 'bad', style: { value: {} } }));
    assert.throws(() => badStyle.renderJSON(), /not serializable/);

    const bridge = mount(() => jsx(View, { id: 'okay' }));
    assert.throws(() => bridge.dispatchJSON('{}'), /invalid vellum.authoring-host.v1/);
});

test('rejects non-serializable and cyclic state instead of silently losing it', () => {
    const cyclic = {};
    cyclic.self = cyclic;
    assert.throws(() => createApp({
        initialState: cyclic,
        render: () => jsx(View, { id: 'cyclic' }),
    }), /contains a cycle/);

    assert.throws(() => createApp({
        initialState: { callback() {} },
        render: () => jsx(View, { id: 'function' }),
    }), /not JSON-serializable/);
});

test('rejects duplicate stable IDs and changed hook order', () => {
    const duplicate = mount(() => jsx(View, {
        id: 'root',
        children: [
            jsx(Text, { id: 'same', children: 'A' }),
            jsx(Text, { id: 'same', children: 'B' }),
        ],
    }));
    assert.throws(() => duplicate.renderJSON(), /duplicate Vellum node id: same/);

    let includeHook = false;
    const conditional = mount(() => {
        if (includeHook) useState(1);
        return jsx(View, { id: 'conditional' });
    });
    conditional.renderJSON();
    includeHook = true;
    assert.throws(() => conditional.renderJSON(), /hook order changed/);

    let switchHook = false;
    const changedKind = mount(() => {
        if (switchHook) useMemo(() => 1, []);
        else useState(1);
        return jsx(View, { id: 'kind' });
    });
    changedKind.renderJSON();
    switchHook = true;
    assert.throws(() => changedKind.renderJSON(), /hook kind changed/);
});

test('preserves component-scoped state when keyed children reorder', () => {
    function Item({ id }) {
        const [label, setLabel] = useState(() => id.toUpperCase());
        return jsx(Button, {
            id,
            onPress: () => setLabel((value) => `${value}!`),
            children: label,
        });
    }
    let reversed = false;
    const bridge = mount(() => jsx(Stack, {
        id: 'items',
        children: (reversed ? ['b', 'a'] : ['a', 'b'])
            .map((id) => jsx(Item, { id }, id)),
    }));
    let tree = JSON.parse(bridge.renderJSON()).tree;
    const actionA = tree.children[0].events.press;
    bridge.dispatchJSON(JSON.stringify({ protocol, action: actionA }));
    reversed = true;
    tree = JSON.parse(bridge.renderJSON()).tree;
    assert.deepEqual(
        tree.children.map((item) => `${item.id}:${item.children[0].text}`),
        ['b:B', 'a:A!'],
    );
});

test('keeps named and inline serialized actions in disjoint namespaces', () => {
    function Application(model) {
        const [inlineCount, setInlineCount] = useState(0);
        return jsx(Stack, {
            id: 'actions',
            children: [
                jsx(Button, {
                    id: 'button',
                    onPress: () => setInlineCount((value) => value + 1),
                    children: `Inline ${inlineCount}`,
                }),
                jsx(Button, {
                    id: 'named',
                    onPress: 'button:press',
                    children: `Named ${model.namedCount}`,
                }),
            ],
        });
    }
    const bridge = mount(createApp({
        id: 'action-namespaces',
        initialState: { namedCount: 0 },
        actions: {
            'button:press': (model) => ({ namedCount: model.namedCount + 1 }),
        },
        render: Application,
    }));
    let tree = JSON.parse(bridge.renderJSON()).tree;
    assert.match(tree.children[0].events.press, /^inline:/);
    assert.equal(tree.children[1].events.press, 'named:button:press');
    tree = JSON.parse(bridge.dispatchJSON(JSON.stringify({
        protocol, action: tree.children[1].events.press,
    }))).tree;
    assert.equal(tree.children[0].children[0].text, 'Inline 0');
    assert.equal(tree.children[1].children[0].text, 'Named 1');
});

test('failed renders and incompatible restores do not corrupt committed state or handlers', () => {
    let failRender = false;
    function Application() {
        const [count, setCount] = useState(0);
        const increment = failRender ? 100 : 1;
        const button = jsx(Button, {
            id: 'increment',
            onPress: () => setCount((value) => value + increment),
            children: `Count ${count}`,
        });
        if (!failRender) return button;
        return jsx(Stack, {
            id: 'broken',
            children: [
                button,
                jsx(Text, { id: 'duplicate', children: 'A' }),
                jsx(Text, { id: 'duplicate', children: 'B' }),
            ],
        });
    }
    const bridge = mount(createApp({ id: 'transactional-app', render: Application }));
    let tree = JSON.parse(bridge.renderJSON()).tree;
    const action = tree.events.press;
    const snapshot = JSON.parse(bridge.snapshotStateJSON());

    failRender = true;
    assert.throws(() => bridge.renderJSON(), /duplicate Vellum node id/);
    failRender = false;

    const stateFrame = snapshot.state.frames.find((frame) => frame.values.length > 0);
    stateFrame.values = [];
    assert.throws(
        () => bridge.restoreStateJSON(JSON.stringify(snapshot)),
        /hook layout does not match/,
    );

    tree = JSON.parse(bridge.dispatchJSON(JSON.stringify({ protocol, action }))).tree;
    assert.equal(tree.children[0].text, 'Count 1');
});

test('snapshots exclude memo caches and recompute them after restore', () => {
    let computations = 0;
    function Application() {
        const [count, setCount] = useState(0);
        const derived = useMemo(() => {
            computations += 1;
            return () => count;
        }, [count]);
        return jsx(Button, {
            id: 'memo',
            onPress: () => setCount((value) => value + 1),
            children: `Value ${derived()}`,
        });
    }
    const bridge = mount(createApp({ id: 'memo-app', render: Application }));
    let tree = JSON.parse(bridge.renderJSON()).tree;
    const snapshot = bridge.snapshotStateJSON();
    assert.equal(computations, 1);
    tree = JSON.parse(bridge.dispatchJSON(JSON.stringify({
        protocol, action: tree.events.press,
    }))).tree;
    assert.equal(tree.children[0].text, 'Value 1');
    assert.equal(computations, 2);
    tree = JSON.parse(bridge.restoreStateJSON(snapshot)).tree;
    assert.equal(tree.children[0].text, 'Value 0');
    assert.equal(computations, 3);
});

test('rejects lossy property semantics without invoking getters', () => {
    let getterCalls = 0;
    const accessor = {};
    Object.defineProperty(accessor, 'value', {
        enumerable: true,
        get() {
            getterCalls += 1;
            return 42;
        },
    });
    assert.throws(() => createApp({
        initialState: accessor,
        render: () => jsx(View, { id: 'accessor' }),
    }), /unsupported property semantics/);
    assert.equal(getterCalls, 0);

    const symbolState = { okay: true };
    symbolState[Symbol('hidden')] = 1;
    assert.throws(() => createApp({
        initialState: symbolState,
        render: () => jsx(View, { id: 'symbol' }),
    }), /symbol properties/);

    const sparse = [];
    sparse.length = 2;
    sparse[1] = 'present';
    assert.throws(() => createApp({
        initialState: sparse,
        render: () => jsx(View, { id: 'sparse' }),
    }), /dense array/);
});

test('uses injective identities for actions and generated retained nodes', () => {
    function Application() {
        const [selected, setSelected] = useState('none');
        return jsx(Stack, {
            id: 'identity-root',
            children: [
                jsx(Button, { id: ':', onPress: () => setSelected('colon'), children: ':' }),
                jsx(Button, {
                    id: '_3A',
                    onPress: () => setSelected('literal'),
                    children: `_3A ${selected}`,
                }),
            ],
        });
    }
    const bridge = mount(Application);
    let tree = JSON.parse(bridge.renderJSON()).tree;
    const firstAction = tree.children[0].events.press;
    const secondAction = tree.children[1].events.press;
    assert.notEqual(firstAction, secondAction);
    tree = JSON.parse(bridge.dispatchJSON(JSON.stringify({
        protocol, action: firstAction,
    }))).tree;
    assert.equal(tree.children[1].children[0].text, '_3A colon');

    const duplicateKeys = mount(() => jsx('view', {
        id: 'key-root',
        children: [
            jsx('view', { children: 'A' }, 'same'),
            jsx('view', { children: 'B' }, 'same'),
        ],
    }));
    assert.throws(() => duplicateKeys.renderJSON(), /duplicate Vellum node id/);
});

test('restores snapshots on fresh mounts and across conditional navigation', () => {
    function ScreenA() {
        const [edits, setEdits] = useState(0);
        return jsx(Button, {
            id: 'edit-a',
            onPress: () => setEdits((value) => value + 1),
            children: `A ${edits}`,
        });
    }
    function ScreenB() {
        return jsx(Text, { id: 'screen-b', children: 'B' });
    }
    function Application() {
        const [screen, setScreen] = useState('a');
        return jsx(Stack, {
            id: 'navigation',
            children: [
                jsx(Button, {
                    id: 'navigate',
                    onPress: () => setScreen((value) => value === 'a' ? 'b' : 'a'),
                    children: screen,
                }),
                screen === 'a' ? jsx(ScreenA, {}, 'a') : jsx(ScreenB, {}, 'b'),
            ],
        });
    }
    const first = mount(createApp({ id: 'navigation-app', render: Application }));
    let tree = JSON.parse(first.renderJSON()).tree;
    tree = JSON.parse(first.dispatchJSON(JSON.stringify({
        protocol, action: tree.children[1].events.press,
    }))).tree;
    assert.equal(tree.children[1].children[0].text, 'A 1');
    const snapshot = first.snapshotStateJSON();
    tree = JSON.parse(first.dispatchJSON(JSON.stringify({
        protocol, action: tree.children[0].events.press,
    }))).tree;
    assert.equal(tree.children[1].id, 'screen-b');
    tree = JSON.parse(first.restoreStateJSON(snapshot)).tree;
    assert.equal(tree.children[1].children[0].text, 'A 1');

    const fresh = mount(createApp({ id: 'navigation-app', render: Application }));
    tree = JSON.parse(fresh.restoreStateJSON(snapshot)).tree;
    assert.equal(tree.children[1].children[0].text, 'A 1');
});

test('seeds an application model across conditional layouts without restoring hook state', () => {
    const bridge = mount(createApp({
        id: 'seed-app',
        initialState: { pinned: false },
        render: ({ pinned }) => jsx(Stack, {
            children: pinned ? jsx(Text, { id: 'pin', children: 'Pinned' }) : [],
        }),
    }));
    bridge.renderJSON();
    const snapshot = JSON.parse(bridge.snapshotStateJSON());
    snapshot.state.model.pinned = true;
    assert.throws(() => bridge.restoreStateJSON(JSON.stringify(snapshot)), /incompatible.*layout/);
    const seed = {
        protocol, kind: 'model-seed',
        state: {
            application_id: 'seed-app',
            application_state_version: '1',
            model: { pinned: true },
        },
    };
    assert.throws(() => bridge.restoreStateJSON(JSON.stringify({
        ...seed, state: { ...seed.state, application_state_version: '2' },
    })), /does not match/);
    const tree = JSON.parse(bridge.restoreStateJSON(JSON.stringify(seed))).tree;
    assert.equal(tree.children[0].id, 'pin');
});

test('validates every snapshot state slot exactly once', () => {
    function Application() {
        const [first] = useState('A');
        const [second] = useState('B');
        return jsx(Text, { id: 'slots', children: `${first}/${second}` });
    }
    const bridge = mount(createApp({ id: 'slot-app', render: Application }));
    bridge.renderJSON();
    const snapshot = JSON.parse(bridge.snapshotStateJSON());
    const frame = snapshot.state.frames.find((entry) => entry.values.length === 2);
    frame.values[1].slot = frame.values[0].slot;
    assert.throws(
        () => bridge.restoreStateJSON(JSON.stringify(snapshot)),
        /hook slot does not match/,
    );
});

test('distinguishes different component functions that share a display name', () => {
    function Left() {
        const [value, setValue] = useState('LEFT');
        return jsx(Button, {
            id: 'shared',
            onPress: () => setValue((prior) => `${prior}!`),
            children: value,
        });
    }
    function Right() {
        const [value] = useState('RIGHT');
        return jsx(Button, { id: 'shared', onPress() {}, children: value });
    }
    Left.displayName = 'Shared';
    Right.displayName = 'Shared';
    let right = false;
    const bridge = mount(() => jsx(right ? Right : Left, {}));
    let tree = JSON.parse(bridge.renderJSON()).tree;
    tree = JSON.parse(bridge.dispatchJSON(JSON.stringify({
        protocol, action: tree.events.press,
    }))).tree;
    assert.equal(tree.children[0].text, 'LEFT!');
    right = true;
    tree = JSON.parse(bridge.renderJSON()).tree;
    assert.equal(tree.children[0].text, 'RIGHT');
});

test('rejects style accessors without invocation and safely preserves __proto__', () => {
    let getterCalls = 0;
    const accessorStyle = {};
    Object.defineProperty(accessorStyle, 'width', {
        enumerable: true,
        get() {
            getterCalls += 1;
            return 10;
        },
    });
    const bad = mount(() => jsx(View, { id: 'bad-style', style: accessorStyle }));
    assert.throws(() => bad.renderJSON(), /unsupported property semantics/);
    assert.equal(getterCalls, 0);

    const safeStyle = { width: 10 };
    Object.defineProperty(safeStyle, '__proto__', {
        enumerable: true,
        value: 'literal',
    });
    const bridge = mount(() => jsx(View, { id: 'safe-style', style: safeStyle }));
    const tree = JSON.parse(bridge.renderJSON()).tree;
    assert.equal(tree.style.__proto__, 'literal');
});

test('stages component identity and permits intentional stable replacements', () => {
    function First() {
        const [value, setValue] = useState('FIRST');
        return jsx(Button, {
            id: 'replacement',
            onPress: () => setValue((prior) => `${prior}!`),
            children: value,
        });
    }
    function Second() {
        const [value] = useState('SECOND');
        return jsx(Button, { id: 'replacement', onPress() {}, children: value });
    }
    First.vellumId = 'example.replacement';
    Second.vellumId = 'example.replacement';

    let component = First;
    let failCandidate = false;
    function Application() {
        if (failCandidate) {
            return jsx(Stack, {
                id: 'failed-candidate',
                children: [
                    jsx(First, {}),
                    jsx(Text, { id: 'duplicate-after-component', children: 'A' }),
                    jsx(Text, { id: 'duplicate-after-component', children: 'B' }),
                ],
            });
        }
        return jsx(component, {});
    }

    const bridge = mount(Application);
    let tree = JSON.parse(bridge.renderJSON()).tree;
    tree = JSON.parse(bridge.dispatchJSON(JSON.stringify({
        protocol, action: tree.events.press,
    }))).tree;
    assert.equal(tree.children[0].text, 'FIRST!');

    failCandidate = true;
    assert.throws(() => bridge.renderJSON(), /duplicate Vellum node id/);
    failCandidate = false;
    component = Second;
    tree = JSON.parse(bridge.renderJSON()).tree;
    assert.equal(tree.children[0].text, 'FIRST!');
});

test('rejects reentrant host operations without losing or partially committing state', () => {
    let bridge;
    let innerAction;
    function Application() {
        const [outer, setOuter] = useState(0);
        const [inner, setInner] = useState(0);
        return jsx(Stack, {
            id: 'reentrant',
            children: [
                jsx(Button, {
                    id: 'outer',
                    onPress() {
                        setOuter((value) => value + 1);
                        bridge.dispatchJSON(JSON.stringify({ protocol, action: innerAction }));
                        setOuter((value) => value + 1);
                    },
                    children: `Outer ${outer}`,
                }),
                jsx(Button, {
                    id: 'inner',
                    onPress: () => setInner((value) => value + 1),
                    children: `Inner ${inner}`,
                }),
            ],
        });
    }
    bridge = mount(Application);
    let tree = JSON.parse(bridge.renderJSON()).tree;
    innerAction = tree.children[1].events.press;
    assert.throws(
        () => bridge.dispatchJSON(JSON.stringify({
            protocol, action: tree.children[0].events.press,
        })),
        /reentrant Vellum host operations/,
    );
    tree = JSON.parse(bridge.renderJSON()).tree;
    assert.equal(tree.children[0].children[0].text, 'Outer 0');
    assert.equal(tree.children[1].children[0].text, 'Inner 0');
});

test('fails closed when persisted application state versions do not match', () => {
    function Application() {
        return jsx(View, { id: 'versioned' });
    }
    const first = mount(createApp({
        id: 'versioned-app', stateVersion: '1', render: Application,
    }));
    first.renderJSON();
    const snapshot = first.snapshotStateJSON();
    const second = mount(createApp({
        id: 'versioned-app', stateVersion: '2', render: Application,
    }));
    assert.throws(
        () => second.restoreStateJSON(snapshot),
        /snapshot version 1 does not match application version 2/,
    );
});

test('a command bound with useCommand runs inside a dispatch and its state change is rendered', () => {
    const seen = [];
    function App() {
        const [items, setItems] = useState(['one']);
        useCommand('runtime.test.add-item', (arguments_) => {
            seen.push(arguments_);
            setItems((current) => [...current, arguments_.title ?? `item-${current.length + 1}`]);
        });
        return jsx(Text, { id: 'list', children: items.join(',') });
    }
    services.commands.define([{ id: 'runtime.test.add-item', title: 'Add item' }]);
    const bridge = mount(App);
    const before = JSON.parse(bridge.renderJSON()).tree;
    assert.equal(before.children[0].text, 'one');
    const first = JSON.parse(bridge.invokeCommand('runtime.test.add-item'));
    assert.equal(first.protocol, protocol);
    assert.equal(first.command, 'runtime.test.add-item');
    assert.equal(first.invocations, 1);
    assert.equal(first.changed, true);
    assert.equal(first.tree.children[0].text, 'one,item-2');
    const second = JSON.parse(bridge.invokeCommand('runtime.test.add-item', { title: 'GPU Notes' }));
    assert.equal(second.invocations, 2);
    assert.equal(second.tree.children[0].text, 'one,item-2,GPU Notes');
    assert.deepEqual(seen, [{}, { title: 'GPU Notes' }]);
    // The host's own dispatch reaches the same handler, like a press.
    const third = JSON.parse(bridge.dispatchJSON(JSON.stringify({
        protocol, action: 'command:runtime.test.add-item',
    })));
    assert.equal(third.tree.children[0].text, 'one,item-2,GPU Notes,item-4');
});

test('a command needs both its definition and a handler bound by a mounted component', () => {
    services.commands.define([
        { id: 'runtime.test.described-only', title: 'Described only' },
        { id: 'runtime.test.toggled', title: 'Toggled' },
    ]);
    function Panel() {
        useCommand('runtime.test.toggled', () => {});
        useCommand('runtime.test.bound-but-undefined', () => {});
        return jsx(Text, { id: 'panel', children: 'panel' });
    }
    function App() {
        const [open, setOpen] = useState(true);
        return jsx(View, {
            id: 'app',
            children: [
                jsx(Button, { id: 'toggle', onPress: () => setOpen(!open), children: 'toggle' }),
                open ? jsx(Panel, {}) : null,
            ],
        });
    }
    const bridge = mount(App);
    const tree = JSON.parse(bridge.renderJSON()).tree;
    assert.equal(bridge.hasCommand('runtime.test.described-only'), true);
    assert.throws(() => bridge.invokeCommand('runtime.test.described-only'),
        /command has no handler: runtime\.test\.described-only/);
    assert.throws(() => bridge.invokeCommand('runtime.test.bound-but-undefined'),
        /command is not defined: runtime\.test\.bound-but-undefined/);
    assert.throws(() => bridge.invokeCommand('runtime.test.never-defined'),
        /command is not defined: runtime\.test\.never-defined/);
    assert.throws(() => bridge.invokeCommand(''), /requires a command id/);
    assert.throws(() => bridge.invokeCommand('runtime.test.toggled', { bad: () => {} }));
    assert.equal(JSON.parse(bridge.invokeCommand('runtime.test.toggled')).invocations, 1);
    // Once the component that bound it unmounts, the command has no handler.
    const press = tree.children.find((node) => node.id === 'toggle').events.press;
    bridge.dispatchJSON(JSON.stringify({ protocol, action: press }));
    assert.throws(() => bridge.invokeCommand('runtime.test.toggled'),
        /command has no handler: runtime\.test\.toggled/);
});

test('useCommand is a render-time binding with one handler per command', () => {
    assert.throws(() => useCommand('runtime.test.outside', () => {}), /while rendering a component/);
    const broken = (render) => assert.throws(() => mount(render).renderJSON());
    broken(() => { useCommand('', () => {}); return jsx(Text, { id: 'a', children: 'a' }); });
    broken(() => { useCommand('runtime.test.x', 'no'); return jsx(Text, { id: 'a', children: 'a' }); });
    assert.throws(() => mount(() => {
        useCommand('runtime.test.twice', () => {});
        useCommand('runtime.test.twice', () => {});
        return jsx(Text, { id: 'a', children: 'a' });
    }).renderJSON(), /already bound in this render: runtime\.test\.twice/);
    assert.throws(() => services.commands.define([{
        id: 'runtime.test.with-run', title: 'Run', shortcut: 7,
    }]), /invalid command/);
});

test('a command that changes nothing renders the same tree, and one that throws commits nothing', () => {
    function App() {
        const [label, setLabel] = useState('ready');
        useCommand('runtime.test.no-effect', () => {});
        useCommand('runtime.test.throws', () => { setLabel('half done'); throw new Error('command failed'); });
        return jsx(Text, { id: 'label', children: label });
    }
    services.commands.define([
        { id: 'runtime.test.no-effect', title: 'No effect' },
        { id: 'runtime.test.throws', title: 'Throws' },
    ]);
    const bridge = mount(App);
    const before = JSON.parse(bridge.renderJSON()).tree;
    const unchanged = JSON.parse(bridge.invokeCommand('runtime.test.no-effect'));
    // The handler ran; a host that needs an effect reads `changed`.
    assert.equal(unchanged.invocations, 1);
    assert.equal(unchanged.changed, false);
    assert.deepEqual(unchanged.tree, before);
    assert.throws(() => bridge.invokeCommand('runtime.test.throws'), /command failed/);
    assert.deepEqual(JSON.parse(bridge.renderJSON()).tree, before);
});

test('a no-op command is not credited with a state update that was pending before it ran', () => {
    let setLabelOutside = null;
    function App() {
        const [label, setLabel] = useState('ready');
        setLabelOutside = setLabel;
        useCommand('runtime.test.no-effect-after-pending', () => {});
        return jsx(Text, { id: 'label', children: label });
    }
    services.commands.define([
        { id: 'runtime.test.no-effect-after-pending', title: 'No effect after pending' },
    ]);
    const bridge = mount(App);
    JSON.parse(bridge.renderJSON());
    // A setter called outside any dispatch (a timer, an effect) leaves the
    // runtime dirty with a state change the retained tree does not show yet.
    setLabelOutside('updated elsewhere');
    assert.equal(bridge.isDirty(), true);
    const result = JSON.parse(bridge.invokeCommand('runtime.test.no-effect-after-pending'));
    assert.equal(result.invocations, 1);
    // The pending update is visible in the tree, but the command caused none of it.
    assert.equal(result.tree.children[0].text, 'updated elsewhere');
    assert.equal(result.changed, false);
});

// Each value below is under its limit by .length and over it by UTF-8 bytes.
const renderTree = (element) => JSON.parse(mount(() => element).renderJSON()).tree;

test('TextInput value limit is counted in UTF-8 bytes', () => {
    const input = (value) => renderTree(jsx(TextInput, { id: 't', value, onChange() {} }));
    const twoByte = '\u00e9'.repeat(32769);    // 65538 bytes, 32769 code units
    const fourByte = '\u{1F600}'.repeat(16385); // 65540 bytes, 32770 code units
    assert.ok(twoByte.length <= 65536 && fourByte.length <= 65536);
    assert.throws(() => input(twoByte), /at most 65536 UTF-8 bytes/);
    assert.throws(() => input(fourByte), /at most 65536 UTF-8 bytes/);
    assert.doesNotThrow(() => input('\u00e9'.repeat(32768)));
});

test('Path data limit is counted in UTF-8 bytes', () => {
    const path = (d) => renderTree(jsx(Path, { id: 'p', d }));
    const threeByte = '\u4e2d'.repeat(21846); // 65538 bytes, 21846 code units
    assert.ok(threeByte.length <= 65536);
    assert.throws(() => path(threeByte), /at most 65536 UTF-8 bytes/);
    assert.doesNotThrow(() => path('\u4e2d'.repeat(21845) + 'M')); // exactly 65536 bytes
});

test('anchor and source file limits are counted in UTF-8 bytes', () => {
    const view = (props) => renderTree(jsx('view', { id: 'a', ...props }));
    const atLimit = '\u00e9'.repeat(512);
    assert.equal(view({ anchor: atLimit }).anchor, atLimit);
    assert.equal(view({ anchor: '\u00e9'.repeat(513) }).anchor, undefined);
    const fileAtLimit = '\u00e9'.repeat(2048);
    assert.equal(view({ sourceLocation: { file: fileAtLimit } }).sourceLocation?.file, fileAtLimit);
    assert.equal(view({ sourceLocation: { file: '\u00e9'.repeat(2049) } }).sourceLocation, undefined);
});
