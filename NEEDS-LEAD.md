# Host browser check

Run outside the Codex sandbox on a real host. Do not run this in the lane.

```bash
python3 scripts/test_sdk_release_evidence_retention.py
```

The suite's browser-facing checks must run on a host with the repository's normal browser tooling. The sandbox must not launch Chrome, Chromium, Playwright, Puppeteer, or any app window.

The suite currently has four inherited failures in `InlinePlatformSelectorTest` because the merged staging change invokes `scripts/select_sdk_release_platforms.py` instead of the older inline selector body. The failures are `test_only_a_valid_legacy_mapping_omits_intel`, `test_legacy_requires_pinned_ancestry`, `test_legacy_requires_the_pinned_workflow_content`, and `test_a_selector_crash_never_reads_as_legacy`.

# Host gate

The sandbox could not complete the repository gate because `scripts/gates.sh origin/main` attempted to create `/Users/danielraffel/agent-worktrees/vellum-gates.*`, outside the writable roots. Run exactly this command from the repository on the host before pushing:

```bash
scripts/gates.sh origin/main
```
