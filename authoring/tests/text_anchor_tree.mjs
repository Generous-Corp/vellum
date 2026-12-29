// Materializes captured browser nodes, with the given labels changed, into the
// retained tree the native renderer draws. Labels are found by their original
// text. `strip` removes the anchors, as a file imported before them has none.
import { readFile, writeFile } from 'node:fs/promises';

import { normalizeImport } from '../../packages/vellum-design-ir/src/index.js';
import { createApp, materializeDesign, mount } from '../../packages/vellum-ui/src/index.js';

const [rootPath, changesPath, outPath, strip] = process.argv.slice(2);
if (!outPath) throw new Error('usage: text_anchor_tree.mjs <root.json> <changes.json> <out.json> [strip]');
const changes = JSON.parse(await readFile(changesPath, 'utf8'));

let count = 0;
function source(node) {
    count += 1;
    return { ...node, sourceId: `n${count}`, children: (node.children ?? []).map(source) };
}

function change(node) {
    const properties = { ...node.properties };
    delete properties.captureEvidence;
    if (strip === 'strip' && properties.text) {
        properties.text = { ...properties.text };
        delete properties.text.anchor;
    }
    const next = { ...node, properties, children: node.children.map(change) };
    if (node.kind === 'text' && Object.hasOwn(changes, node.text)) next.text = changes[node.text];
    return next;
}

const captured = JSON.parse(await readFile(rootPath, 'utf8'));
delete captured.properties.captureEvidence;
const document = normalizeImport({
    source: {
        key: 'screen', adapter: 'fixture', adapterVersion: '1', formatVersion: '1',
        revision: 'text-anchor',
    },
    root: source(captured),
});
const changed = { ...document, root: change(document.root) };
const app = createApp({
    id: 'text-anchor', stateVersion: '1', initialState: {}, actions: {},
    render: () => materializeDesign(changed, { viewport: { width: 420, height: 280 } }),
});
await writeFile(outPath, mount(app).renderJSON());
