import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../framework/core/view/js/web-compat-canvas.js',
    import.meta.url), 'utf8');
const sksl = 'uniform float gain; half4 main(float2 p) { return half4(gain,0,0,1); }';

function setup(result = { success: true }) {
    const calls = [];
    const context = vm.createContext({ Element: function Element() {} });
    for (const method of ['SetFillColor', 'SetStrokeColor', 'FillPath', 'FillPathWithShader', 'StrokePath',
        'SetLinearGradient', 'SetStrokeLinearGradient', 'SetFillPattern', 'SetStrokePattern']) {
        context['canvas' + method] = (...args) => {
            calls.push([method, ...args]);
            return result;
        };
    }
    vm.runInContext(source, context);
    const ctx = new context.CanvasRenderingContext2D({ _id: 'panel' });
    ctx.beginPath();
    ctx.moveTo(4, 2);
    ctx.lineTo(8, 4);
    ctx.lineTo(3, 7);
    ctx.closePath();
    return { ctx, calls, context };
}

for (const kind of ['fill', 'stroke']) {
    test(kind + ' refuses unknown style objects before sending a color or drawing', () => {
        const { ctx, calls } = setup();
        ctx[kind + 'Style'] = { shader: sksl };
        assert.throws(() => ctx[kind](), new RegExp(kind + 'Style.*color.*gradient.*pattern'));
        ctx[kind + 'Style'] = { _kind: 'pattern', sksl: 1 };
        assert.throws(() => ctx[kind](), /Unsupported/);
        assert.deepEqual(calls, []);
    });
    test(kind + ' preserves color, gradient and pattern styles', () => {
        const { ctx, calls, context } = setup();
        for (const style of ['#4680ab', ctx.createLinearGradient(0,0,5,5),
            new context.CanvasPattern('tile.png', 'repeat', 'repeat')]) {
            ctx[kind + 'Style'] = style;
            ctx[kind]();
        }
        assert.deepEqual(calls.map(c => c[0]), kind === 'fill' ?
            ['SetFillColor','FillPath','SetLinearGradient','FillPath','SetFillPattern','FillPath'] :
            ['SetStrokeColor','StrokePath','SetStrokeLinearGradient','StrokePath','SetStrokePattern','StrokePath']);
    });
}

test('path shaders retain their rule and uniforms, and leave solid fills intact', () => {
    const { ctx, calls } = setup();
    ctx.fillStyle = '#123456';
    ctx.fill();
    ctx.fillStyle = { sksl, uniforms: { gain: 0.75 } };
    ctx.save();
    ctx.fill('evenodd');
    ctx.restore();
    ctx.fillStyle = '#123456';
    ctx.fill();
    assert.deepEqual(calls, [
        ['SetFillColor','panel','#123456'], ['FillPath','panel',0],
        ['SetStrokeColor','panel','#000000'],
        ['FillPathWithShader','panel',1,sksl,{ gain: 0.75 }], ['FillPath','panel',0]
    ]);
});

test('compiler errors reach the caller without a solid fallback', () => {
    const { ctx, calls } = setup({ success: false, error: 'invalid source' });
    ctx.fillStyle = { sksl: 'invalid' };
    assert.throws(() => ctx.fill(), /invalid source/);
    assert.deepEqual(calls.map(c => c[0]), ['FillPathWithShader']);
});

test('unsupported shader draws report an alternative', () => {
    const { ctx, calls, context } = setup();
    ctx.fillStyle = ctx.strokeStyle = { sksl };
    delete context.canvasFillPathWithShader;
    assert.throws(() => ctx.fill(), /shader.*color/i);
    assert.throws(() => ctx.stroke(), /strokeStyle.*color/);
    assert.throws(() => ctx.fillRect(0, 0, 1, 1), /fillStyle.*color/);
    assert.deepEqual(calls, []);
});

test('an older bridge cannot accidentally record a solid path for a shader', () => {
    const { ctx, calls, context } = setup();
    delete context.canvasFillPathWithShader;
    context.canvasFillPath = (id, rule) => { calls.push(['legacy fill', id, rule]); };
    ctx.fillStyle = { sksl, uniforms: { gain: 1 } };
    assert.throws(() => ctx.fill(), /shader.*color/i);
    assert.deepEqual(calls, []);
    ctx.fillStyle = '#ccaa22';
    ctx.fill();
    assert.deepEqual(calls.at(-1), ['legacy fill', 'panel', 0]);
});

test('older hosts retain solid fallback for known gradients and patterns only', () => {
    const { ctx, calls, context } = setup();
    for (const key of Object.keys(context)) {
        if (/^canvasSet.*(Gradient|Pattern)/.test(key)) delete context[key];
    }
    for (const style of [ctx.createLinearGradient(0, 0, 5, 5),
        ctx.createRadialGradient(0, 0, 1, 5, 5, 3), ctx.createConicGradient(0, 1, 1),
        new context.CanvasPattern('tile.png', 'repeat', 'repeat')]) {
        ctx.fillStyle = '#654321';
        ctx.fill();
        calls.length = 0;
        ctx.fillStyle = style;
        ctx.fill();
        assert.deepEqual(calls, [['SetFillColor', 'panel', String(style)], ['FillPath', 'panel', 0]]);
    }
    ctx.fillStyle = { _kind: 'unknown' };
    assert.throws(() => ctx.fill(), /Unsupported fillStyle/);
});
