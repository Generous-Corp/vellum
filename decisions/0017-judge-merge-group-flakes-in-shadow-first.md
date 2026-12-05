# Decision 0017: judge merge-group test failures as flakes, in shadow first

- Date: 2026-12-05
- Status: proposed. It is accepted when its pull request lands. The tooling
  starts in shadow mode; moving it to `enforce` is a later pull request that
  must pass the graduation check below.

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
lanes: Vellum's gate has no JUnit report and runs the suite without retries,
so the evidence is ctest's own output and the job logs.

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
     the test source's directory;
   - and, on either path, it then passes 3 reruns in a row in the same build.
     A failure that recurs, or a test that cannot be rerun, blocks.
     Corroboration shows the failure also happens elsewhere; the rerun shows
     it does not happen every time here, which is what rules out a change
     that breaks the test outright.

   Merge-group runs never corroborate. A group carries every entry ahead of it
   in the queue, so a broken entry fails each group it joins, and those
   failures are one cause counted many times. A pull request's failure on its
   own head never corroborates its own group for the same reason.

2. **Quarantine.** `scripts/flake_quarantine.py sweep` (the hourly
   `flake-quarantine.yml`) counts the verdict records the gate uploads. A
   signature excused by corroboration on 3 or more merge-group runs in 7 days
   gets a new issue labelled `ci:flake` and `flake-quarantine`. The issue
   quarantines exactly that signature only while it is open, carries both
   labels, was opened by the workflow's bot, has an assignee (the owner), its
   body was never edited, its marker starts within 10 minutes of the issue's
   creation, the expiry has not passed, and the runs its marker cites are
   trusted merge-group verdicts that excused exactly that signature by
   corroboration in the 7 days before it began. Every workflow's
   `GITHUB_TOKEN` writes issues as the same bot, so the cited records, not
   the issue's author, prove that the sweep wrote it. Excusals count once
   per distinct set of group pull requests, so requeueing one entry three
   times is one excusal. The expiry is at most 14 days after the issue was
   created; the sweep then removes the
   `flake-quarantine` label and comments, and a new quarantine needs 3 fresh
   excusals and a new issue. The quarantined test still runs in the gate, and
   a failure with exactly its signature is reported as advisory by the judge
   step. Any other failure in that test, and any failure in any other test,
   blocks.

3. **Shadow first.** `scripts/flake_policy.json` is the only switch. In
   `shadow`, the default, the judge computes and records every verdict as the
   `vellum-flake-verdict` artifact, the job fails exactly as before, and the
   sweep writes no issue. `enforce` takes effect only when
   `scripts/flake_policy.py check` passes, which needs:
   - `shadow_since` at least 5 days before now; and
   - at least 8 distinct would-excuse decisions in `confirmed`, each a
     merge-group run whose shadow verdict would have excused it, paired with
     a later merge-group run carrying the same pull request at the same head
     that passed the test, decided after `shadow_since`; and
   - no false excusal after them: an entry in `false_excusals` (a
     would-excuse decision later shown to be a real failure) resets the count
     to the confirmations decided after it.

   The check runs in the `release-policy` lane, so a pull request that flips
   the mode early fails its required checks. Before an excused failure may
   pass in `enforce`, the judge step runs `flake_policy.py verify` first,
   before any rerun. It re-reads every confirmed pair through the GitHub
   API: the decision
   run's uploaded verdict record must have excused the test at the recorded
   time in a group carrying the recorded head, and the later passing run's
   tree must carry every pull request head of that group. It also refuses a
   `shadow_since` earlier than the commit that added the policy file.

4. **The base decides.** The gate reads the judge, the quarantine reader and
   the policy from main's tip below the queue entry (`git show`), never from
   the entry's own tree, so a pull request cannot change them by editing
   them. The mode is read before the tests run; the judge's scripts are read
   again after them, and the judge runs with the PATH recorded before them.
   Code the tests run executes as the job's user, as it always could, and
   is trusted no further than ctest itself: the token the judge needs is
   never in the tests' environment, a rerun test does not see it, and what
   that code could forge (a verdict record) only opens an issue that a
   person must assign before it does anything. A base that predates the
   scripts judges nothing.

5. **Fail closed.** Every doubt means not excused: an unreadable or truncated
   API answer, a missing log or status file, a ctest summary that disagrees
   with the results it printed, a ctest exit other than 0 or 8, a run-first
   failure, an ambiguous pull request for a commit, a corroborating head whose
   ancestry cannot be read, a file list at GitHub's cap, an unreadable main
   proof, an expired, unowned, edited or over-long quarantine or one whose
   cited records do not hold, a malformed policy, graduation evidence that
   does not verify, or a judgement past its 4-minute read budget.

## Consequences

Replayed against the captured history (the fixtures in
`scripts/fixtures/flake`), the rule would have excused six of the eight
ejections, corroborated by #990 and #997 (#997 and #1014 for the last), had
their reruns passed; the logs cannot show that, since the test ran once. It would
not have excused the first (06:27), because no other pull request had failed
that way yet, nor the second, because `vellum.framework.design-ir-assets`
failed in the same run with two failed checks. Each of the controls in
`scripts/test_flake_exoneration.py`, `test_flake_quarantine.py` and
`test_flake_workflow.py` turns one real input into a real failure and must
come out not excused.

Deviation from Pulp's row 34: Pulp requires the test to have passed by name
in main's tip JUnit report. Vellum has no JUnit report, so the judge reads
the merge-group run that proved main's tip and requires its log to show the
test `Passed`; a reused or unreadable proof means not excused. Pulp also runs
the tests `--stop-on-failure` skipped; Vellum's suite does not stop on a
failure, so every test has already run when the judge reads the output.

In `enforce`, the tests step continues on error and the judge step right
after it fails the job unless the verdict excuses the run, and the native
self-test runs only after that. In `shadow` the tests step fails the job as
before; the only difference is that a failed run waits for the judge (at most
its 10-minute step limit, usually well under a minute) before the job ends.

Known limits, all on the side of not excusing: a failure in a `run-first`
test ends the step before the rest of the suite runs, so it is never judged;
the search for corroborating runs reads failed runs only, so a pull request
run that failed and then passed on a re-run attempt is not counted; and the
main-tip requirement is unreadable when main's tip was proved by a reused
pull-request proof.

Rejected alternatives: retrying a failed test (it hides real intermittent
regressions and doubles the cost of a real failure); counting merge-group
runs as corroboration (see point 1); a repository variable as the switch (it
would bypass the graduation check and leave no reviewed record).
