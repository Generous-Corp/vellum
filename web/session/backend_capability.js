// Backend identities and selection rules for the web shell.

export const BACKENDS = Object.freeze({
    canvas2d: 'canvas2d',
    graphite: 'graphite',
});

export const BACKEND_REQUESTS = Object.freeze({
    auto: 'auto',
    canvas2d: BACKENDS.canvas2d,
    graphite: BACKENDS.graphite,
});

export const FALLBACK_REASONS = Object.freeze({
    default: 'default',
    explicitCanvas2D: 'explicit-canvas2d',
    webgpuUnavailable: 'webgpu-unavailable',
    deviceLost: 'device-lost',
    graphiteSelected: 'graphite-selected',
});

const CAPABILITIES = Object.freeze({
    [BACKENDS.canvas2d]: Object.freeze({
        backend: BACKENDS.canvas2d,
        api: BACKENDS.canvas2d,
        graphite: false,
        webgpu: false,
    }),
    [BACKENDS.graphite]: Object.freeze({
        backend: BACKENDS.graphite,
        api: 'webgpu',
        graphite: true,
        webgpu: true,
    }),
});

export function backendCapabilities(backend) {
    const capabilities = CAPABILITIES[backend];
    if (!capabilities) throw new Error(`unknown web backend: ${backend}`);
    return capabilities;
}

function requireBoolean(value, name) {
    if (typeof value !== 'boolean') throw new TypeError(`${name} must be boolean`);
    return value;
}

// Canvas2D remains the default until the product explicitly selects Graphite.
// A lost device always returns to Canvas2D for the next frame.
export function selectBackend({
    requested = BACKEND_REQUESTS.auto,
    webgpuAvailable = false,
    graphiteAvailable = false,
    deviceLost = false,
} = {}) {
    if (!Object.values(BACKEND_REQUESTS).includes(requested)) {
        throw new Error(`unknown web backend request: ${requested}`);
    }
    requireBoolean(webgpuAvailable, 'webgpuAvailable');
    requireBoolean(graphiteAvailable, 'graphiteAvailable');
    requireBoolean(deviceLost, 'deviceLost');

    if (requested === BACKENDS.canvas2d) {
        return { ...backendCapabilities(BACKENDS.canvas2d), reason: FALLBACK_REASONS.explicitCanvas2D };
    }
    if (deviceLost) {
        return { ...backendCapabilities(BACKENDS.canvas2d), reason: FALLBACK_REASONS.deviceLost };
    }
    if (requested === BACKENDS.graphite && webgpuAvailable && graphiteAvailable) {
        return { ...backendCapabilities(BACKENDS.graphite), reason: FALLBACK_REASONS.graphiteSelected };
    }
    if (requested === BACKENDS.graphite) {
        return { ...backendCapabilities(BACKENDS.canvas2d), reason: FALLBACK_REASONS.webgpuUnavailable };
    }
    return { ...backendCapabilities(BACKENDS.canvas2d), reason: FALLBACK_REASONS.default };
}
