# Decision 0018: judge merge-group test failures as flakes, in shadow first

- Date: 2026-12-05
- Status: proposed. It is accepted when its pull request lands. The tooling
  starts in shadow mode. Enforcement is unavailable until an isolated trusted
  suite-evidence producer and its verifier exist; a policy change cannot enable it.
- Related: Decision 0017 (merge-queue check timeout and build concurrency)
  sets how long a queue group may hold its place; this decision is about
  which failed groups might be classified as flakes.

## Problem

On 2026-12-04, `vellum.framework.plugin-view-host-reentrant-paint` failed
`CHECK(most_in_one_turn <= 1)` at
`tools/framework-tests/plugin_view_host_reentrant_paint_test.mm:114` in eight
merge-group runs of the `gpu-macos-arm64` job over about 17 hours, from 06:27
to 22:15 UTC (runs 47281471301, 47294219960, 47309585773, 47318600741,
47332852224, 47369395006, 47416266583 and 47427265715). Each failure ejected
its queue entry and rebuilt every group behind it. The same assertion failed
in the full-suite pull_request runs of unrelated pull requests over the same
day (#990, #997, #1014, #1015, #1019, #1020). The test was timing-sensitive,
and its fix changed the test, not the framework. Vellum had nothing to tell
such a flake from a real failure, so every one of them cost a group.

Pulp settled the same question in row 34 of its decisions contract
(`.agents/contract.toml`). Its rule is the model here, adapted to Vellum's
lanes: Vellum's gate has no JUnit report, so the evidence is ctest's own
output and the job logs.

## Decision

1. **Exoneration.** `scripts/flake_exoneration.py` judges a failed
   merge-group run of `gpu-macos-arm64`. It excuses the run only when every
   failing test qualifies and the run is clean otherwise. A failing test
   qualifies when:
   - it has one exact signature: ctest reports it `Failed` (never a timeout,
     crash, exception or not-run), and its output holds exactly one failed
     `CHECK(...)`, one failed case, and a case summary of one failure. The
     signature is the test name, the assertion, its repository-relative file
     and line, and the case;
   - the group does not touch it: no file the group changes (by
     `compare/<main's tip>...<merge sha>`) is its source, and no changed line
     names the test, its short name or its source file. A file GitHub gives
     no patch for counts as touching it;
   - and either it is **corroborated**: the same signature failed in the
     full-suite step of the `pull_request` runs of at least 2 other pull
     requests in the 24 hours before the judgement, counted by pull request
     number, from this repository's `gpu-macos.yml`, targeting main, from a
     pull request outside the group, on a head that does not contain any
     group pull request's head, from a pull request whose own change does not
     touch the test and makes none of the group's changes (no changed line
     of 12 or more characters in common with the group's diff, and no shared
     file without a patch), so a cherry-picked, rebased or superseded copy of
     a group entry never counts; and it passed in the merge-group run that
     proved main's tip;
   - or it is **quarantined** (point 2), and the group changes no file in
     the test source's directory.

   Merge-group runs never corroborate. A group carries every entry ahead of it
   in the queue, so a broken entry fails each group it joins, and those
   failures are one cause counted many times. A pull request's failure on its
   own head never corroborates its own group for the same reason.

   Nothing is retried. As in Pulp (row 34: "No retry is involved", which
   keeps its row 14), the excusal rests on corroboration and the main-tip
   pass, never on running a failed test again until it passes.

2. **Quarantine.** `scripts/flake_quarantine.py sweep` (the hourly
   `flake-quarantine.yml`) counts the verdict records. A signature excused by
   corroboration on 3 or more merge-group runs in 7 days, counted once per
   distinct set of group pull requests, gets a new issue labelled `ci:flake`
   and `flake-quarantine`. The issue quarantines exactly that signature only
   while it is open, carries both labels, was opened by the workflow's bot,
   has an assignee (the owner), its body was never edited, its marker starts
   within 10 minutes of the issue's creation, the expiry has not passed, and
   the runs its marker cites are trusted verdict records that excused
   exactly that signature by corroboration in the 7 days before it began.
   Every workflow's `GITHUB_TOKEN` writes issues as the same bot, so the
   cited records, not the issue's author, prove that the sweep wrote it. The
   expiry is at most 14 days after the issue was created; the sweep then
   removes the `flake-quarantine` label and comments, and a new quarantine
   needs 3 fresh excusals and a new issue. The quarantined test still runs in
   the gate, and a failure with exactly its signature is reported as
   advisory. Any other failure in that test, and any failure in any other
   test, blocks.

3. **Shadow observations cost the queue nothing.**
   A failed suite uploads its output as `vellum-flake-input`, and the job
   fails exactly as before. The separate main-only `flake-shadow-judge.yml`
   reads it after the proof has finished and publishes an observation as
   `vellum-flake-verdict-<run id>`. The artifact name is retained for readers,
   but its schema is `vellum.flake-observation.v1`, its authority is
   `observation-only`, and `acted` is always false. These records cannot
   authorize graduation or quarantine. Old verdicts without authenticated
   suite authority are rejected too.

   The five-day window, eight distinct confirmations and false-excusal reset
   remain necessary historical checks. They are not sufficient to activate
   enforcement: `flake_policy.py check` rejects every request for `enforce`,
   and `verify` reports the missing authenticated producer even if the
   historical checks pass. Changing the policy JSON cannot lift this refusal.
   The quarantine commands therefore remain read-only.

4. **Publisher identity is not suite authenticity.** Only a completed,
   successful `workflow_run` of the separate judge on main can publish a
   record that the trusted-record reader considers. An artifact from the
   judged run itself is always rejected, including a pre-upload with the
   expected name. The reader rejects ambiguous artifacts and observation
   records; the current producer never emits an authenticated verdict.

   Corroboration, main-tip observations and confirmation read the exact
   numbered full-suite step file in GitHub's run-attempt log archive. The
   Jobs API supplies the run, attempt, step number and conclusion. Missing,
   duplicate, skipped or failed confirmation steps do not count. A complete
   ctest summary must agree with the results and the step conclusion.
   Output in other steps or whole-job logs never counts.

   Step scoping prevents unrelated output from entering the observation,
   but tests still execute PR code as the runner user. That code can forge
   stdout and uploaded input. A main-only publisher does not cure that.
   Activation requires a separate producer outside that process identity
   which binds repository, run attempt, head, suite step, completion status
   and results to verifiable evidence. Adding that producer and verifier is
   a code change requiring review, not a policy toggle. Existing shadow
   observations cannot be promoted retrospectively into authenticated proof.

5. **Fail closed.** Every doubt means not excused: an unreadable or truncated
   API answer, a missing log, status file or input, a ctest summary that
   disagrees with the results it printed, a ctest exit other than 0 or 8, a
   run-first failure, an ambiguous pull request for a commit, a corroborating
   head whose ancestry cannot be read, a file list at GitHub's cap, an
   unreadable main proof, an expired, unowned, edited or over-long quarantine
   or one whose cited records do not hold, a malformed policy, graduation
   evidence that does not verify, or a judgement past its 4-minute read
   budget.

## Consequences

Replayed against the captured history (the replay fixtures and
`scripts/test_flake_replay.py`), the rule would have excused six of the
eight ejections, corroborated by #990 and #997 (#997 and #1014 for the
last). It would not have excused the first (06:27), because no other pull
request had failed that way yet, nor the second, because
`vellum.framework.design-ir-assets` failed in the same run with two failed
checks.

Corroboration cannot tell a flake from a change that makes a test fail some
of the time; the main-tip pass, the touch check and the no-shared-change rule
are what keep the culprit's own group, and copies of it, from being excused.
A regression that lands while unrelated pull requests also hit the same
intermittent failure can still be excused once; the main-tip requirement
stops it being excused again after it lands.

Deviation from Pulp's row 34: Pulp requires the test to have passed by name
in main's tip JUnit report. Vellum has no JUnit report, so the observer reads
the merge-group run that proved main's tip and requires its suite step to show the
test `Passed`; a reused or unreadable proof means not excused. Pulp also runs
the tests `--stop-on-failure` skipped; Vellum's suite does not stop on a
failure, so every test has already run when the judge reads the output.

Known limits, all on the side of not excusing: a failure in a `run-first`
test ends the step before the rest of the suite runs, so it is never judged;
the search for corroborating runs reads failed runs only, so a pull request
run that failed and then passed on a re-run attempt is not counted; and the
main-tip requirement is unreadable when main's tip was proved by a reused
pull-request proof.

Rejected alternatives: retrying a failed test (it hides real intermittent
regressions, and Pulp's row 14 forbids retrying terminal failures); judging
inside the gate in shadow mode (it delayed every failed group's ejection by
up to 10 minutes for a verdict that changes nothing); counting merge-group
runs as corroboration (see point 1); a repository variable as the switch (it
would bypass the graduation check and leave no reviewed record).
