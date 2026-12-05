# Decision 0017: merge-queue check timeout is 240 minutes; build concurrency stays at 3

- Date: 2026-12-05
- Status: the timeout change is applied; the concurrency change is held.

## Change

Ruleset 24874039 (`main-merge-queue`) now has `check_response_timeout_minutes: 240`, down
from 360. Evidence: `decisions/evidence/0017-ruleset-24874039-readback.json` is the read-back of
the ruleset after the change (API path, read time and the merge-queue parameters as returned). To
check that it still holds, run
`gh api repos/Generous-Corp/vellum/rulesets/24874039 --jq '.rules[]|select(.type=="merge_queue")|.parameters'`
and compare it with the `merge_queue` object in that file. Every other merge-queue parameter is unchanged: `max_entries_to_build: 3`,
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
batch the merge itself. GitHub's "Managing a merge queue" page says that merge limits "do not
combine `merge_group` builds" and only affect merges once a group has passed. Its REST rules
reference defines `max_entries_to_build` as the number of queued pull requests "requesting checks
and workflow runs at the same time", which is concurrency, not batching:
<https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/managing-a-merge-queue>
and <https://docs.github.com/en/rest/repos/rules>. Raising `max_entries_to_build` from 3 to 5 does not cut CI runs. It puts
more cumulative groups in flight, so one ejection discards and rebuilds up to four groups behind
it instead of two.

Measured over the three days to 2026-12-05 15:00Z. Sources:
- `merge_group` run counts and conclusions:
  `repos/Generous-Corp/vellum/actions/workflows/<file>/runs?event=merge_group&created=>=<start>`;
- merged pull requests: closed pulls with `merged_at` inside the window.

Vellum ran 91 `merge_group` runs of the Product contract workflow for 21 merged pull requests,
4.3 per merge (Pulp, same method: 98 for 86, 1.1).

Each non-merging group was then attributed from its run conclusions, the failing step and
`removed_from_merge_queue` timeline events (2026-12-02 17:50Z to 12-05 18:00Z). Of 100 GPU-proof
groups, 29 merged. Of the 71 that didn't:
- 34 failed their own GPU proof, 30 of them in `plugin-view-host-reentrant-paint`;
- 36 were cancelled or rebuilt because a group ahead failed;
- 1 was still running.

Every other merge-group workflow passed 105 of 105. Taken together, the extra runs came from one
timing test plus the cascade behind each failure, not from failing code. The full attribution is
in the Pulp planning friction report on this class
(`friction/2026-11-29-vellum-pr-that-breaks-the-queue-is-invisible-until-the-queue.md`,
"Measured cost").

Condition to revisit: ejections per merged pull request under 0.1 over 10 consecutive groups,
with every non-merging group attributed to a cause. Until then, fixing the top cause is the
throughput lever, not concurrency.
