Negative controls for the material audit repair:

- `node --test packages/vellum-design-ir/test/material-audit.test.js` with the old node-wide gradient diagnostic: FAIL (the mixed gradient and image stroke regression fails).
- The same suite with pooled inner/outer shadow counts: FAIL (the per-kind shadow regression fails).
- The same suite with the transparent-layer early return: FAIL (the later-visible-paint regression fails).
- The same suite with the old partial-radius tally: FAIL (the partial row regression fails).
- The same suite with removed nodes included in codegen anchor coverage: FAIL (the removed-node regression fails).
