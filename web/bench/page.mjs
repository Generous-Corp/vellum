// Runs one scene once and posts what it measured. The runner starts a fresh
// browser for every launch, so nothing here has to reset between runs.

// Taken before any scene loads: a scene may replace these to control its own
// frame clock, and the harness must keep measuring with the real ones.
const nextFrame = globalThis.requestAnimationFrame.bind(globalThis);
const now = performance.now.bind(performance);
const frame = () => new Promise(nextFrame);

// The runner serves everything of a launch below one secret prefix.
const post = (path, body) => fetch(`..${path}`, { method: "POST", body: JSON.stringify(body) });
const fail = (error) => post("/result", { error: String((error && error.stack) || error) });
addEventListener("error", (event) => fail(event.error || event.message));
addEventListener("unhandledrejection", (event) => fail(event.reason));

const query = new URLSearchParams(location.search);
const mode = query.get("mode");
const delayMs = Number(query.get("delay"));
const warmup = Number(query.get("warmup"));
const measured = Number(query.get("frames"));

// Frames read back in a row on each side of the measured ones. Four also catch a
// scene that paints only every second frame.
const PROBE_FRAMES = 4;

const spin = (until) => { while (now() < until) { /* keep the core busy */ } };

// A readback of one flat colour means the scene painted a background at most.
function isBlank(pixels) {
    for (let i = 4; i < pixels.length; i += 4) {
        if (pixels[i] !== pixels[0] || pixels[i + 1] !== pixels[1] ||
            pixels[i + 2] !== pixels[2] || pixels[i + 3] !== pixels[3]) return false;
    }
    return true;
}

async function adapters() {
    const gl = document.createElement("canvas").getContext("webgl2");
    const debug = gl && gl.getExtension("WEBGL_debug_renderer_info");
    const webgl = debug ? gl.getParameter(debug.UNMASKED_RENDERER_WEBGL) : null;
    const adapter = navigator.gpu ? await navigator.gpu.requestAdapter() : null;
    const info = adapter && adapter.info;
    const webgpu = adapter ? {
        vendor: info.vendor, architecture: info.architecture, description: info.description,
        fallback: Boolean(info.isFallbackAdapter || adapter.isFallbackAdapter),
    } : "not available";
    return { webgl, webgpu };
}

function softwareReason({ webgl, webgpu }) {
    const software = /swiftshader|llvmpipe|softpipe|software|basic render/i;
    if (!webgl) return "no WebGL2 renderer string, so the adapter cannot be identified";
    if (software.test(webgl)) return `software WebGL renderer: ${webgl}`;
    if (webgpu !== "not available" && (webgpu.fallback || software.test(Object.values(webgpu).join(" ")))) {
        return `software WebGPU adapter: ${JSON.stringify(webgpu)}`;
    }
    return null;
}

async function frameInterval() {
    const stamps = [];
    for (let i = 0; i < 61; i++) stamps.push(await frame());
    const gaps = stamps.slice(1).map((t, i) => t - stamps[i]).sort((a, b) => a - b);
    return gaps[30];
}

async function run() {
    const canvas = document.getElementById("scene");
    const { default: prepare } = await import(query.get("scene"));
    const scene = await prepare(canvas, { assets: query.get("assets") });
    scene.draw(0);
    const firstFrameMs = now();
    const firstPixels = await scene.readPixels();

    const adapter = await adapters();
    const software = softwareReason(adapter);
    if (software) return post("/result", { refused: software, adapter });
    if (isBlank(firstPixels)) return post("/result", { refused: "the scene draws nothing", adapter });

    const interval = await frameInterval();
    let drawn = 0;
    const draw = () => scene.draw(++drawn * interval);
    // A scene that stopped painting would read as very fast. Every frame has to
    // show something (a skipped one may read back cleared) and differ from the
    // one before (or keep its old picture).
    const paintsEveryFrame = async () => {
        let previous = null;
        for (let i = 0; i < PROBE_FRAMES; i++) {
            const stamp = await frame();
            draw();
            // Copied: a scene may hand back the same buffer every time.
            const pixels = (await scene.readPixels()).slice();
            if (isBlank(pixels)) return false;
            if (previous && previous.every((value, at) => value === pixels[at])) return false;
            previous = pixels;
            if (mode === "steady") spin(stamp + 0.9 * interval);
        }
        return true;
    };
    const frozen = (when) => post("/result",
        { refused: `the scene did not paint a new picture on every frame ${when} measuring`, adapter });
    // Queries cost time of their own, so they stay out of the steady timing pass.
    const gl = mode === "paced" ? canvas.getContext("webgl2") : null;
    const timer = gl && gl.getExtension("EXT_disjoint_timer_query_webgl2");
    const queries = [];
    const times = [], allocations = [], stamps = [];
    let collected = 0;

    for (let i = 0; i < warmup + measured; i++) {
        if (i === warmup) {
            if (!await paintsEveryFrame()) return frozen("before");
            await post("/mark", { at: "start" });
        }
        const stamp = await frame();
        const record = i >= warmup;
        let gpu = null;
        if (timer && record) {
            gpu = gl.createQuery();
            gl.beginQuery(timer.TIME_ELAPSED_EXT, gpu);
        }
        const heap = performance.memory ? performance.memory.usedJSHeapSize : null;
        const start = now();
        draw();
        if (delayMs) spin(now() + delayMs);
        const end = now();
        const heapAfter = performance.memory ? performance.memory.usedJSHeapSize : null;
        if (gpu) {
            gl.endQuery(timer.TIME_ELAPSED_EXT);
            queries.push(gpu);
        }
        if (record) {
            times.push(end - start);
            stamps.push(stamp);
            // A negative step is a collection, which says nothing about this frame.
            if (heap !== null) heapAfter >= heap ? allocations.push(heapAfter - heap) : collected++;
        }
        if (mode === "steady") spin(stamp + 0.9 * interval);
    }
    await post("/mark", { at: "end" });

    const gpuTimes = [];
    if (queries.length) {
        for (let i = 0; i < 30; i++) await frame();
        const disjoint = gl.getParameter(timer.GPU_DISJOINT_EXT);
        for (const q of queries) {
            if (!disjoint && gl.getQueryParameter(q, gl.QUERY_RESULT_AVAILABLE)) {
                const ns = gl.getQueryParameter(q, gl.QUERY_RESULT);
                if (ns > 0) gpuTimes.push(ns / 1e6);
            }
        }
    }

    const stillPainting = await paintsEveryFrame();
    scene.dispose();
    if (!stillPainting) return frozen("after");

    let dropped = 0;
    for (let i = 1; i < stamps.length; i++) {
        dropped += Math.max(0, Math.round((stamps[i] - stamps[i - 1]) / interval) - 1);
    }
    return post("/result", {
        adapter, userAgent: navigator.userAgent, crossOriginIsolated, intervalMs: interval, firstFrameMs,
        times, shown: times.length, dropped, allocations, collectedFrames: collected, gpuTimes,
    });
}

run().catch(fail);
