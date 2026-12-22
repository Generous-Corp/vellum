# Lane handoff


## Completed

- Ported the Pulp offline `.fig` decoder entrypoint to `authoring/figma/fig-decode.mjs` with the full decoder proof at `authoring/figma/fig-decode.test.mjs`.
- The proof runs in the existing `packages/vellum-design-ir` npm check lane.
- Added `provenance/importers/fig-decode-authoring.json` with the Pulp source commits and blob hashes.

## Remaining requested paths

This lane is limited to the complete `.fig` decoder port because the remaining requested implementations and their Pulp proofs exceed the 1,000 counted-line PR limit. The lead should assign the remaining files to a follow-up slice:

- `authoring/figma/mcp-context.js` and `authoring/figma/mcp-context.test.js`
- `authoring/figma/rest_export.py` and `authoring/figma/test_rest_export.py`
- `authoring/react/bundle.mjs` and `authoring/react/bundle.test.mjs`
- `packages/vellum-ui/src/runtime-import.js` and `packages/vellum-ui/test/runtime-import.test.js`

## Host browser check

No browser was launched in this lane. Run the configured browser proof on a host with the real browser installation after the PR lands.

## Lane lessons applied

- Fail closed: the imported decoder retains Pulp's explicit argument and ambiguity errors.
- Real response and fixture shapes: the proof uses the committed synthetic `.fig` fixture and Pulp-derived decoder cases.
- Reviewable scope: the slice is 577 implementation and proof lines, with remaining files listed above.
- Commit before handoff: `lane-result.json` records the final commit SHA.

## Host gate run

The configured gate could not create its temporary worktree in the sandbox. Run this exact command from the repository on the host before pushing:

    ~/bin/leased-build -- scripts/gates.sh origin/main

The sandbox failure was `mktemp: mkdtemp failed on /Users/danielraffel/agent-worktrees/...: Operation not permitted`, not a code-test failure.
