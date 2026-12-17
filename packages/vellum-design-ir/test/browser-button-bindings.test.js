import assert from 'node:assert/strict';
import test from 'node:test';
import { requireBrowserButtonBindings } from '../bin/backend-commands.js';

const button = (id, properties = {}) => ({
    id, properties: { tagName: 'button', ...properties }, children: [],
});
const applied = (...children) => ({
    resolvedBindings: [],
    materialized: { root: { id: 'root', properties: {}, children } },
});

test('strict button check skips buttons the browser did not render', () => {
    assert.doesNotThrow(() => requireBrowserButtonBindings(applied(
        button('main/gone', { layout: { display: 'none' } }),
        button('main/hidden', { computedStyles: { visibility: 'hidden' } }),
    )));
});

test('strict button check still rejects a rendered unbound button', () => {
    assert.throws(() => requireBrowserButtonBindings(applied(
        button('main/gone', { layout: { display: 'none' } }),
        button('main/shown', { layout: { x: 0, y: 0, width: 10, height: 10 } }),
    )), error => /1 browser buttons/.test(error.message));
});
