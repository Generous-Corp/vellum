# Host handoff

## Host browser check

The sandbox never runs Chrome. After the remaining Chromium capture runtime modules are available beside `authoring/chromium/capture.mjs`, run this exact command on a host with Chrome for Testing:

    node --test authoring/chromium/capture.integration.test.mjs

The local proof command was run with `GITHUB_ACTIONS=true` and passed 9 tests with 7 browser cases skipped. A plain invocation is unsafe in this sandbox because it discovers the owner's system Chrome.

## Dependency closure

`capture.mjs` is a verbatim port of Pulp's implementation, which imports these sibling runtime modules that are not present in this Vellum baseline: `security.mjs`, `browser_process.mjs`, `settle.mjs`, `renderers.mjs`, `network_dependencies.mjs`, `semantics.mjs`, `health.mjs`, `font_faces.mjs`, `interaction_executor.mjs`, `interaction_plan.mjs`, `lifecycle.mjs`, `tokens.mjs`, `document_canvas.mjs`, `form_control_theme.mjs`, `platform_fonts.mjs`, `materialized_text_bindings.mjs`, `materialized_layout_bindings.mjs`, `materialized_paint_bindings.mjs`, `materialized_pseudo_bindings.mjs`, `materialized_binding_contract.mjs`, `materialized_coordinate_space.mjs`, and `vendor_payload.mjs`. This slice does not add those paths because the requested slice is limited to capture implementation and proof. The host finisher must land the dependency ports before running the browser proof.

## Gates

`find . -name .DS_Store -not -path './build*' -delete` completed. `scripts/gates.sh origin/main` was attempted and was sandbox-blocked because the configured gates scratch root under `/Users/danielraffel/agent-worktrees` is not writable. Run the exact command on the host before pushing.

## Lane lessons

Applied lessons 1, 2, 6, 9, and 10. Inputs are fail-closed, tests use the actual helper response shape, the port is limited to the requested files, this handoff follows a local commit, and the revert check is represented by the syntax and guarded test runs. No browser was launched by the guarded local test.
