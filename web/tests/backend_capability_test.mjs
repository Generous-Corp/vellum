import assert from 'node:assert/strict';

import {
    BACKENDS, FALLBACK_REASONS, backendCapabilities, selectBackend,
} from '../session/backend_capability.js';

assert.deepEqual(backendCapabilities(BACKENDS.canvas2d), {
    backend: 'canvas2d', api: 'canvas2d', graphite: false, webgpu: false,
});
assert.deepEqual(backendCapabilities(BACKENDS.graphite), {
    backend: 'graphite', api: 'webgpu', graphite: true, webgpu: true,
});

// Shipping selection stays Canvas2D when no backend is requested.
assert.equal(selectBackend().backend, BACKENDS.canvas2d);
assert.equal(selectBackend().reason, FALLBACK_REASONS.default);

// An unavailable WebGPU adapter falls back to Canvas2D.
assert.equal(selectBackend({requested: BACKENDS.graphite}).backend, BACKENDS.canvas2d);
assert.equal(selectBackend({requested: BACKENDS.graphite}).reason,
    FALLBACK_REASONS.webgpuUnavailable);

// Device loss takes precedence over a previously available Graphite device.
assert.equal(selectBackend({
    requested: BACKENDS.graphite, webgpuAvailable: true, graphiteAvailable: true, deviceLost: true,
}).backend, BACKENDS.canvas2d);
assert.equal(selectBackend({
    requested: BACKENDS.graphite, webgpuAvailable: true, graphiteAvailable: true, deviceLost: true,
}).reason, FALLBACK_REASONS.deviceLost);

// Canvas2D can be selected explicitly even when Graphite is available.
assert.equal(selectBackend({
    requested: BACKENDS.canvas2d, webgpuAvailable: true, graphiteAvailable: true,
}).backend, BACKENDS.canvas2d);
assert.equal(selectBackend({requested: BACKENDS.canvas2d}).reason,
    FALLBACK_REASONS.explicitCanvas2D);

assert.equal(selectBackend({
    requested: BACKENDS.graphite, webgpuAvailable: true, graphiteAvailable: true,
}).backend, BACKENDS.graphite);
assert.throws(() => selectBackend({requested: 'unknown'}), /unknown web backend request/);
assert.throws(() => selectBackend({webgpuAvailable: 'yes'}), /webgpuAvailable must be boolean/);

console.log('backend capability: ok');
