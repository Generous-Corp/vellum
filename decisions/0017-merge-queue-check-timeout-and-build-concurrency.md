# Decision 0017: merge-queue check timeout is 240 minutes; build concurrency stays at 3

- Date: 2026-12-05
- Status: the timeout change is applied; the concurrency change is held.

## Change

Ruleset 24874039 (`main-merge-queue`) now has `check_response_timeout_minutes: 240`, down
from 360. Every other merge-queue parameter is unchanged: `max_entries_to_build: 3`,
`max_entries_to_merge: 5`, `min_entries_to_merge: 1`, `min_entries_to_merge_wait_minutes: 1`,
`grouping_strategy: ALLGREEN`, `merge_method: MERGE` (Decision 0008).

A group whose checks never report holds its place in the queue until the timeout ends. Every
group behind it waits for that whole time. The slowest required check is the GPU proof
(`gpu-macos-arm64` on the `vellum-build-macos-merge-group` runners), which finishes well under
240 minutes when it runs. So the extra two hours only ever covered a job that was not going to
report.

Stop rule: go back to 360 if a group times out while its GPU job is running or queued. Re-measure
after 7 days. If p99 GPU proof time stays under 150 minutes, propose 180.

## Held: build concurrency 3 to 5

GitHub's merge queue never combines builds. Every queued pull request gets its own
`merge_group` run, which holds the changes of the entries ahead of it, and the merge limits only
batch the merge itself. Raising `max_entries_to_build` from 3 to 5 does not cut CI runs. It puts
more cumulative groups in flight, so one ejection discards and rebuilds up to four groups behind
it instead of two.

Measured over the three days to 2026-12-05: Vellum ran 91 `merge_group` runs of the Product
contract workflow for 21 merged pull requests, 4.3 per merge (Pulp: 1.1). Every workflow other
than the GPU proof passed. So the extra runs come from ejections and rebuilds, not failing code.

Condition to revisit: ejections per merged pull request under 0.1 over 10 consecutive groups,
with every non-merging group attributed to a cause. Until then, fixing the top cause is the
throughput lever, not concurrency.
