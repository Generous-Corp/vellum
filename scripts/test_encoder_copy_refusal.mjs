import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

function setup(nativeBridge, submit) {
    const context = vm.createContext({
        Element: function Element() {},
        __gpuQueueSubmitImpl: submit,
        __toUint8Array: bytes => Uint8Array.from(bytes),
    });
    function load(name) {
        const source = new URL('../framework/core/view/js/web-compat-' + name + '.js', import.meta.url);
        vm.runInContext(readFileSync(source, 'utf8'), context, { filename: source.pathname });
    }
    load('document-gpu-mock');
    if (nativeBridge) {
        load('canvas-gpu');
        context.__installNativeGpuCommandAugmentation();
        load('gpu-buffered');
    }
    return context.__createMockGPUDevice(null, {}, { nativeBridge });
}

for (const nativeBridge of [false, true]) {
    const label = nativeBridge ? 'buffered' : 'base';
    for (const source of ['Buffer', 'Texture']) {
        for (const target of ['Buffer', 'Texture']) {
            const method = 'copy' + source + 'To' + target;
            test(label + ' refuses ' + method + ' at encoding time', () => {
                const device = setup(nativeBridge);
                const encoder = device.createCommandEncoder();
                const pass = encoder.beginComputePass();
                pass.dispatchWorkgroups(3, 2, 1);
                pass.end();
                const recorded = encoder.finish();
                assert.equal(recorded._computePasses[0]._commands[0].type, 'dispatch');
                const size = [1, 1, 1];
                const buffer = () => device.createBuffer({ size: 4, usage: 12 });
                const texture = () => device.createTexture({ size, format: 'rgba8unorm', usage: 3 });
                const src = source === 'Buffer' ? { buffer: buffer() } : { texture: texture() };
                const dst = target === 'Buffer' ? { buffer: buffer() } : { texture: texture() };
                const args = src.buffer && dst.buffer
                    ? [src.buffer, 0, dst.buffer, 0, 4] : [src, dst, size];
                assert.throws(() => encoder[method](...args), new RegExp(
                    'GPUCommandEncoder[.]' + method + '.*unsupported.*CPU.*queue[.]write' + target + '.*GPU-only'));
                assert.equal(device.queue._submitCount, 0);
                const invalid = new RegExp('Invalid command encoder.*' + method);
                assert.throws(() => encoder.finish(), invalid);
                assert.throws(() => device.queue.submit([encoder.finish()]), invalid);
                assert.throws(() => device.queue.submit([encoder]), invalid);
                const good = device.createCommandEncoder().finish();
                assert.throws(() => device.queue.submit([good, recorded]), invalid);
                assert.equal(device.queue._submitCount, 0);
                device.queue.submit([good]);
                assert.equal(device.queue._submitCount, 1);

                const bytes = Uint8Array.of(21, 49, 91, 255);
                if (dst.buffer) device.queue.writeBuffer(dst.buffer, 0, bytes);
                else device.queue.writeTexture(dst, bytes, { bytesPerRow: 4 }, size);
                assert.deepEqual(Array.from((dst.buffer || dst.texture)._bytes), [...bytes]);
            });
        }
    }
    test(label + ' keeps render submission available', () => {
        const device = setup(nativeBridge);
        const encoder = device.createCommandEncoder();
        encoder.beginRenderPass({ colorAttachments: [] }).end();
        device.queue.submit([encoder.finish()]);
        assert.equal(device.queue._submitCount, 1);
    });
}

test('a refused second buffer prevents native dispatch of the first clear', () => {
    const calls = [];
    const device = setup(true, (...args) => calls.push(args));
    const good = device.createCommandEncoder();
    good.beginRenderPass({ colorAttachments: [{
        view: { _nativeBridge: true, _nativeCanvasId: 'panel' },
        loadOp: 'clear', clearValue: { r: 0.25, g: 0.75, b: 0, a: 1 }, storeOp: 'store',
    }] }).end();
    const clear = good.finish();
    const bad = device.createCommandEncoder();
    const recorded = bad.finish();
    assert.throws(() => bad.copyTextureToTexture({}, {}, [1, 1, 1]), /unsupported/);
    assert.throws(() => device.queue.submit([clear, recorded]), /Invalid command encoder/);
    assert.deepEqual(calls, []);
    device.queue.submit([clear]);
    assert.deepEqual(calls, [['panel', 0.25, 0.75, 0, 1]]);
});
