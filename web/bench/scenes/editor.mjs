// A scene is one default export:
//   prepare(canvas, { assets }) -> { draw(tMs), readPixels(), dispose() }
// `assets` is the URL of the build folder given to the runner. draw() must paint
// one whole frame before it returns. tMs only moves forward, and the same
// sequence of times should paint the same frames. readPixels() is called in
// the same task as draw() and may return a promise.
//
// This one is the complete SuperConvolver editor, mounted through the module's
// exported C functions with a fixed impulse response and a moving spectrum.

const PARAMS = [
    // The editor finds its controls by the plug-in's parameter ids.
    { id: 1, label: "Mix", unit: "%", min: 0, max: 100, value: 35 },
    { id: 2, label: "Size", unit: "s", min: 0.05, max: 4, value: 0.5 },
    { id: 3, label: "Gain", unit: "dB", min: -24, max: 24, value: 0 },
];
const SPECTRUM_BINS = 256;
const IR_SAMPLES = 24000;

export default async function prepare(canvas, { assets }) {
    // The module draws from its own animation-frame loop. Holding its callbacks
    // here makes draw() the only thing that paints, once per call.
    const nativeFrame = globalThis.requestAnimationFrame;
    let pending = [];
    globalThis.requestAnimationFrame = (callback) => pending.push(callback);

    const url = new URL(`${assets}PulpSuperConvolverUi.js`, location.href);
    const createModule = (await import(url.href)).default;
    const module = await createModule({ canvas, locateFile: (name) => new URL(name, url).href });

    const withString = (text, use) => {
        const pointer = module.stringToNewUTF8(text);
        try { return use(pointer); } finally { module._free(pointer); }
    };
    PARAMS.forEach((p, slot) => withString(p.label, (name) => withString(p.unit, (unit) =>
        module._pulp_ui_add_param(slot, p.id, name, p.min, p.max, p.value, unit))));
    const started = withString(`#${canvas.id}`, (selector) =>
        module._pulp_ui_init(selector, canvas.clientWidth, canvas.clientHeight, devicePixelRatio));
    if (!started) throw new Error("the editor did not start (no WebGL2 window host)");

    const ir = module._malloc(IR_SAMPLES * 4);
    for (let i = 0; i < IR_SAMPLES; i++) {
        module.HEAPF32[(ir >> 2) + i] = Math.sin(i * 0.37) * Math.exp(-5 * i / IR_SAMPLES);
    }
    module._pulp_ui_set_ir(ir, IR_SAMPLES);
    module._free(ir);
    const spectrum = module._malloc(SPECTRUM_BINS * 4);
    const gl = canvas.getContext("webgl2");

    return {
        draw(t) {
            for (let i = 0; i < SPECTRUM_BINS; i++) {
                module.HEAPF32[(spectrum >> 2) + i] =
                    -48 + 30 * Math.sin(i * 0.11 + t * 0.004) - i * 0.12;
            }
            // Also what marks the editor dirty, so that every call paints.
            module._pulp_ui_set_spectrum(spectrum, SPECTRUM_BINS);
            // The editor reads its animation clock from performance.now().
            const clock = performance.now;
            performance.now = () => t;
            try {
                const callbacks = pending;
                pending = [];
                for (const callback of callbacks) callback(t);
            } finally {
                performance.now = clock;
            }
        },
        // Call right after draw(), in the same task.
        readPixels() {
            const pixels = new Uint8Array(gl.drawingBufferWidth * gl.drawingBufferHeight * 4);
            const bound = gl.getParameter(gl.READ_FRAMEBUFFER_BINDING);
            gl.bindFramebuffer(gl.READ_FRAMEBUFFER, null);
            gl.readPixels(0, 0, gl.drawingBufferWidth, gl.drawingBufferHeight,
                gl.RGBA, gl.UNSIGNED_BYTE, pixels);
            gl.bindFramebuffer(gl.READ_FRAMEBUFFER, bound);
            return pixels;
        },
        dispose() {
            module._free(spectrum);
            module._pulp_ui_shutdown();
            globalThis.requestAnimationFrame = nativeFrame;
        },
    };
}
