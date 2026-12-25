# Local-first Actions policy

Vellum should use the local disposable fleet whenever a healthy, repository-
scoped lane is available. GitHub-hosted runners remain the explicit fallback;
they are not the preferred capacity.

## Lane policy

| Work | Preferred local capacity | Fallback |
| --- | --- | --- |
| Unprivileged Linux validation | Mac Pro disposable Linux x64 | `ubuntu-latest` |
| macOS ARM64 validation and GPU proof | M3, M5, then M1 Tart | `macos-15` |
| Intel macOS compatibility canary | Mac mini native Intel | hosted Intel macOS |
| Windows compatibility candidate | Mac Pro disposable Proxmox Windows | `windows-latest` |
| Signing, deployment, finalization, and secret-bearing work | hosted trusted lane | hosted trusted lane |

The local selectors must only be enabled by the Shipyard/TartCI health lease
after a disposable-worker proof has passed. A selector must never be enabled
merely because a runner is registered: no persistent checkout, credentials,
writable host mounts, or cross-job worker state are permitted. Teardown and
credential revocation are part of the proof.

Until each lane has a live proof, the repository variables remain the hosted
fallback values:

```text
VELLUM_LINUX_RUNS_ON_JSON=["ubuntu-latest"]
VELLUM_LOCAL_MACOS_RUNS_ON_JSON=["macos-15"]
VELLUM_MACOS_RUNS_ON_JSON=["macos-15"]
```

When Shipyard enables a proven lane, it updates only the corresponding
repository-scoped variable and records the lease, capacity, selector, and
rollback value. If health expires or capacity disappears, Shipyard restores
the hosted value rather than leaving jobs queued indefinitely.

## Actions-cost controls

- PR workflows use per-ref concurrency and cancel obsolete PR commits.
- Non-PR workflows use a unique run ID in their concurrency key, preventing
  GitHub from silently replacing a pending main, tag, scheduled, or manual
  validation even when cancellation is disabled.
- Main, tag, manually dispatched, signing, and finalizer runs are never
  canceled by PR concurrency.
- Required check names and merge-queue semantics remain unchanged.
- Every workflow that produces a required check also runs on `merge_group`,
  so a merge queue on `main` can admit entries. Admission is the job of the
  Shipyard steward tick only (exact-head approval plus green, then enqueue);
  no workflow in this repository arms auto-merge or merges.
- Pull requests record their own observatory events and leave the cursor to
  the receiver (Decision 0012), so queue entries no longer serialize on
  `provenance/pulp-observatory/cursor.json`.
- Full diagnostic artifacts are retained for release and failed runs; routine
  passing checks should retain only the evidence required by their contract.
- A scheduled or hosted canary may detect local drift, but it is not a reason
  to route ordinary eligible work away from healthy local capacity.

Self-hosted execution reduces GitHub-hosted runner minutes, but it does not
remove the requirement that the GitHub Actions account be in good standing.
Billing failures can prevent dispatch before any runner is selected.


## Required Vellum macOS GPU checks

`gpu-macos-arm64` and `sterile-consumer` use `VELLUM_LOCAL_MACOS_RUNS_ON_JSON`
with `["macos-15"]` as the reversible fallback. The only reviewed local value
is `["self-hosted","macOS","ARM64","vellum-build-macos"]`. The local
profile registers one disposable Tart supervisor on each of M1, M3, M5, and
M5 Studio with that label; each Vellum lane is capped at one VM and uses the
`vm` lease class (priority 60), below Pulp's required `pulp-build-pr-head`
(100) and `pulp-build-merge-group` (110) leases.

The runner group must be restricted to this workflow and the repository must
require approval for outside contributors before the selector is enabled. The
workflow and TartCI admission checks reject fork head repositories. A Vellum
VM does not preempt a running Pulp VM and the `vm` priority does not provide a
cross-repository yield; it can occupy an otherwise free host slot until its
job completes. That bounded exposure is recorded in the fleet evidence.

When the proof job reports a reused or uncovered proof, `sterile-consumer`
only prints a notice and runs on a hosted `ubuntu-24.04` runner. On
`merge_group` runs, the hosted `cancel-destroyed-groups` job cancels the
proofs of merge groups that the queue has destroyed, and on the push to main
it cancels the proofs of groups that have since merged. The first is
described in `decisions/0008-merge-commits-are-load-bearing.md`.

`VELLUM_LOCAL_MACOS_MERGE_GROUP_RUNS_ON_JSON` is optional. When it is set,
only `merge_group` runs of these two jobs select it; `push` and
`pull_request` keep `VELLUM_LOCAL_MACOS_RUNS_ON_JSON`, so a push re-proof can
never queue ahead of a merge-queue entry. The only reviewed value is
`["self-hosted","macOS","ARM64","vellum-build-macos-merge-group"]`, the class
label TartCI's Vellum lanes register for their merge-group tier. Unset it to
roll back; every event then selects the generic class again.

### SDK reproducibility

The full proof builds the installed SDK artifact twice and compares the bytes
only on the nightly run, pushes to main that do not reuse a queue proof,
release tags and dispatches. A pull request or queue run builds it once; that
build still feeds the archive verification and the sterile consumer. The push
to main reuses the queue's proof, so the nightly run is what proves main's tip
reproducible, and a mismatch shows up there rather than on the change that
caused it.

To restore the per-change double build, set the repository variable
`VELLUM_SDK_REPRO_PER_CHANGE` to `on`. Pull requests and queue runs then build
twice unless every changed path is known documentation
(`scripts/sdk_repro_inputs.py`, read from the base). Delete the variable to
go back to one build.

### Proofs of entries already in main

A passing merge group merges every entry ahead of it and leaves their own
groups running, although their commits are now ancestors of main. On the push
to main, the same job runs `scripts/cancel_merged_queue_proofs.py`. It cancels
each unfinished `merge_group` run of `gpu-macos.yml` from this repository, on a
`gh-readonly-queue/main` ref, whose commit GitHub's compare endpoint reports as
strictly behind the pushed commit. It leaves alone the run on the pushed commit
(the push run may be reusing its result), groups that have not merged, and
every `push` and `pull_request` run.

A check run belongs to the commit its run was created for, and branch
protection reads a group's own commit, so cancelling the run of an entry
already in main touches no other group's contexts. All reads finish before the
first cancel, and any error cancels nothing and warns.

### Deciding reporting runs before a Mac is leased

A `gpu-macos-arm64` run that only reports needs no Mac. Besides a pull
request that needs no Mac test (below), that covers three cases: a change the
base's classifier says the proof does not cover, a merge-queue run that reuses its pull request's identical-tree proof, and the
push to `main` that reuses its merge-queue proof. On the fleet such a run
waited 20 to 40 minutes for a lease to print a notice.

When the repository variable `VELLUM_GPU_PREDECIDE` is exactly `on`, the
`decide` job runs first, on `VELLUM_DECIDE_RUNS_ON_JSON` (a JSON label list;
unset, hosted `["ubuntu-24.04"]`). It runs the proof job's own checkout,
classify, Mac choice and reuse steps, copied byte for byte and held equal by
`scripts/test_ci_runner_policy.py`, and outputs `unaffected`, `reused_run`
and `no_mac`. When any is set, `gpu-macos-arm64` runs on decide's runner.
The proof job repeats every decision itself, and its own answer counts.
"Agree with the early decision" fails the job, before any step that builds,
when decide routed it and the job would build; any other difference (a proof
that finished in between, a newer proof of the same tree) only warns.
"Refuse to build off a Mac" fails any build that would run on a non-Mac
runner, whatever routed it. `decide` is first-party only, like the proof
jobs. A runner named in `VELLUM_DECIDE_RUNS_ON_JSON` needs `git`, `tar`, a
current `python3` and a `gh` with `attestation verify`.

Before setting the variable to `on`: cancel one run while `decide` is in
progress and confirm `gpu-macos-arm64` and `sterile-consumer` conclude
`cancelled`, not `skipped`; then watch the first routed run of each kind
(an unaffected pull request, a reused merge group, a reused push).

What still runs on a real Mac GPU is unchanged: the full pull-request proof,
the cheap pull-request lane, the full merge-group proof, push and tag proofs
that build, and the real `sterile-consumer` journey.

A failed or skipped `decide` leaves the proof job on its usual runner. The
guards of both proof jobs name their own status check (`!cancelled()`, and
for `sterile-consumer` the proof job's result), so `decide` can never skip a
required context, which would read as passing.

To roll back, delete `VELLUM_GPU_PREDECIDE` or set it to anything but `on`.
`decide` is then skipped and `gpu-macos-arm64` starts at once on the fleet
selector, as before.
`VELLUM_LOCAL_MACOS_STERILE_RUNS_ON_JSON` is optional and applies to
`sterile-consumer` only, and only while `VELLUM_LOCAL_MACOS_RUNS_ON_JSON` is
set. When the proof was built (not reused, uncovered or the cheap lane), the
journey then selects it for every event, so a VM booted for the journey can
take only a journey and never another run's proof. TartCI's Vellum lanes serve
this class ahead of both proof classes; the journey runs about 1.4 minutes.
All events share this one class, so a `main` or tag journey can queue
ahead of a merge-group journey; the proof job keeps its own selection, so a
push re-proof still never queues ahead of a merge-queue proof.
The only reviewed value is
`["self-hosted","macOS","ARM64","vellum-sterile-consumer"]`. Set it only once
the TartCI release that adds the tier is deployed on every fleet host: a label
no lane serves queues forever. Unset it to roll back; the journey then selects
exactly what the proof job selects. The job name, its `needs`, its steps and
its artifact do not change, so `sdk-release.yml`, `authority-release.yml` and
`release-tag.yml` read the same `sterile-consumer` result.

`VELLUM_STERILE_CONSUMER_MODE` moves the sterile-consumer journey of a
pull-request or queue run into the proof VM. Unset, or any value other than
the two below, nothing changes: `gpu-macos-arm64` runs none of its sterile
steps and `sterile-consumer` boots its own VM. Only a merge-group run's
in-VM journey can stand in for the separate VM. Tag, schedule and dispatch
runs keep the separate VM, and `sdk-release.yml` still runs its own trusted
journey on its own runner before any release. A push to `main` that reuses a
merge-group proof also reuses that proof's `sterile-consumer` result, which
under `proof-vm` can be the in-VM journey; a push that builds its own proof
keeps the separate VM.

- `shadow`: after every proof step passes, `gpu-macos-arm64` also runs the
  journey in its own VM. `scripts/sterile_proof_vm.py` moves the checkout and
  every build output in `RUNNER_TEMP` into an unreadable quarantine outside
  the roots the journey searches, leaves the empty workspace a fresh job has,
  stops build processes still running, and runs each journey command in the
  environment the job started with, recorded before checkout, plus the
  variables `sterile-consumer` sets and a fresh `HOME` and `TMPDIR`. Before it
  moves anything it proves that its isolation check finds the checkout, the
  build outputs and the leaked environment, and it repeats the check before
  every journey command. `sterile-consumer` still runs the journey in its own
  VM, stays the result that counts, and annotates any disagreement between the
  two.
- `proof-vm`: the same in-VM journey, and when it passes `sterile-consumer`
  runs on the hosted Linux runner and only verifies its evidence (the
  validator's result for this commit's archive with every check passed, a
  clean isolation check before every command, and the negative control).
  When the in-VM journey fails, `sterile-consumer` runs the journey in its own
  VM exactly as before and annotates the disagreement if that run passes.

No in-VM step can fail `gpu-macos-arm64`: each has `continue-on-error`, and
the seal, download, journey, evidence and restore steps have timeouts. To roll
back, unset the variable.

Whenever both journeys ran, `sterile-consumer` records the pair: the proof
VM's result (`success`, `failure`, or `error` for the tool or the runner) and
its own whole outcome. The record is a `sterile-journey-pair:` JSON line in the
job summary, an annotation, and the `vellum-sterile-journey-pair` artifact. A
pair counts only when both journeys ran (`success` or `failure` each). Stop
the trial (unset the variable) on any counted pair that disagrees, in either
direction; those carry the annotation "sterile-consumer journeys disagree".
`proof-vm` is for merge-group runs only, and only after the hardening and the
seeded-fault trial listed in the pull request that added it. Tag, nightly,
dispatch, `sdk-release.yml` and any push that builds its own proof keep the
separate VM permanently; a push that reuses a merge-group proof inherits it.

In every mode, `Scan the SDK archive for the builder's own paths` and the
matching step for the gpu-runtime and RmlUi archives
(`scripts/scan_sdk_builder_paths.py`) fail the proof when an archive names
one of the builder's exact roots (the runner directory, the tool cache, the
per-user Darwin directory, or the home's `Library/` and dot entries), or when
the scan read nothing.

`VELLUM_MACOS_RUNS_ON_JSON` remains the hosted selector used by
`readme-quick-start.yml` and the hosted portion of `sdk-release.yml`; it is not
the selector for these two required GPU jobs.

## The cheap pull-request lane

A pull request does not run the full GPU proof by default. `gpu-macos-arm64`
(the same required context, the same job) runs the cheap lane instead: the
release-source contract, a Release configure and build with
`VELLUM_REQUIRE_GPU=ON` that shares most of the full proof's flags (the
pinned Skia/Dawn archive, mirror, Draco, RmlUi with the Vellum renderer and
the pinned Pulp view-audio archive), and `ctest -L pr-fast`, then the slow-class
tests the base lists as `cheap-lane-extra` in `scripts/ctest_classes.json`
(the mirror install consumer and the design emitter conformance test, which
need that archive). Only the full proof
configures V8 (`VELLUM_ENABLE_V8`, `VELLUM_V8_ARCHIVE`) and the installed GPU
runtime prefix (`VELLUM_GPU_RUNTIME_PREFIX`). The list and the script that reads it come from the base,
so a pull request cannot drop a test from the lane. The full proof runs the
manifest's `run-first` tests before the rest of ctest, so the tests that most
often fail end the job early. On a pull request or queue run, the full proof
then runs the gpu-labelled tests in one ctest process and the pr-fast and slow
tests in a second, side by side. The gpu process runs one test at a time, so
no two gpu-labelled tests ever run at once. The second process runs two tests
at a time on a runner with at least 6 build jobs and one on a smaller runner;
the repository variable `VELLUM_CTEST_OTHER_JOBS` (`1` or `2`) overrides that,
and `1` is the rollback. The split runs only when the two
label selections are exactly a partition of the tests by name; otherwise the
whole pass is serial. Pushes, tags and the nightly run are serial by default.
The level is chosen in this order: a workflow dispatch's `ctest_parallel`
input, then the repository variable `VELLUM_CTEST_PARALLEL` (`off`, `split`
or `on`, for every other event), then that default. The split also needs the
registry's scheduling constraints to stay on one side: a `RUN_SERIAL` test, a
`RESOURCE_LOCK` or fixture name used on both sides, or a `DEPENDS` across the
sides (or metadata that cannot be read) runs the whole pass serially. A serial
pass over an empty remainder fails (`--no-tests=error`), unless the run-first
tests were every test.

On the cheap lane only, `sterile-consumer` prints a notice on a hosted runner. The merge group runs the full GPU proof and `sterile-consumer` exactly as before,
on the merged tree, so `main` keeps its guarantee. The cheap lane writes no
`vellum-gpu-proof-tree` receipt, so the merge group never reuses a cheap run in
place of a GPU proof.

A pull request runs the full proof now, as it did before, when any of these hold:

- the base's classifier (`scripts/classify_gpu_proof.py --early-proof`, read
  from the base, never from the change) says a changed path can only be proved
  on a GPU: `graphics/`, `gpu-runtime/`, `apps/`, `packages/vellum-swift/`,
  shader sources, `provenance/third-party-lock.json`, the proof workflow and
  the classifier itself;
- a changed path is a framework test source
  (`tools/framework-tests/<name>_test.mm` or `.cpp`) whose test the base
  classes as `gpu`, or does not class yet, so a pull request runs the GPU
  test it adds or changes before the merge group does;
- the pull request carries the `gpu-proof` label (the labels are read when the
  job starts, so add the label and re-run the job);
- the base has no `--early-proof` flag, the label list cannot be read, or the
  verdict is anything but `cheap`: every doubt takes the full proof.

A test whose result depends on how fast the machine runs (a frame rate,
frames per run-loop turn, a gap between paints) can pass on its pull request
and still fail often on a loaded gate VM. The manifest lists those tests under
`timing`. When a pull request changes one, its full proof runs it 100 times
beside one busy loop per core (`scripts/stress_test.py`), and a single failure
fails the proof. The base's list counts too, so a pull request cannot take its
own test off it. A changed gpu-class framework test that reads a clock must be
on the list or carry a `timing-stress-exempt: <reason>` comment saying, in at least three
words, why the clock cannot change its result; `scripts/timing_tests.py check` fails the proof
otherwise. The check runs on every pull request, in the cheap lane and the
full proof alike. To stress a test by hand:

```sh
python3 scripts/stress_test.py --build-dir build-gpu \
    --regex '^vellum\.framework\.plugin-view-host-reentrant-paint$' --iterations 100 --load 8
```

The cheap lane runs on the same runner class as the old pull-request proof
(`VELLUM_LOCAL_MACOS_RUNS_ON_JSON`). No separate build-only class is
registered with TartCI yet. `decide` routes only runs that report, so the
cheap lane still builds on the fleet.

### Merge-queue mode (owner switch)

The repository variable `VELLUM_GPU_PR_GATING` is the owner's switch; a pull
request cannot set it. When it is exactly `merge-queue`, every pull request
takes the cheap lane, whatever its label or the base's classifier says, and
"Check changed tests that read a clock" runs in that lane too. The merge
group, pushes, tags, the nightly run and dispatches always run the full GPU
proof and the sterile-consumer journey; the cheap-lane guard still fails any
of them that takes the cheap lane. `gpu-macos-arm64` and `sterile-consumer`
report under the same names in both modes. The 100x timing stress needs the
full build, so this mode skips it. Unset, or any other value (the match is
exact and case-sensitive), changes nothing. `VELLUM_PR_GPU_PROOF=full` still
wins over this mode. To turn the mode off, delete `VELLUM_GPU_PR_GATING`.

### Roll back

Set the repository variable `VELLUM_PR_GPU_PROOF` to `full`. Every pull request
then takes the early full proof again, in merge-queue mode too. Delete the
variable to return to the cheap lane. Nothing else changes: the required context names, the merge group
and the receipts are the same either way.

### Pull requests that need no Mac test

While `VELLUM_PR_MAC_SKIP` is exactly `on`, a cheap pull request whose every
changed path is on `NO_MAC` in the base's `scripts/classify_gpu_proof.py`
builds nothing on a Mac. `gpu-macos-arm64` and `sterile-consumer` keep their
names, run on decide's runner and report that no Mac test ran. The merge group
still runs the full GPU proof and the sterile-consumer journey on the merged
tree.

The list is closed: a path that is not on it takes the Mac. It holds files
whose tests run in required Linux checks with no case left out there, and which
no Mac-only test of the cheap lane names; tests that only the merge group runs
may read them. A test with cases for macOS alone is off it, with every module it imports.
`scripts/test_classify_gpu_proof.py` compares it with the CMake files,
`scripts/ci_lanes.json` and what the Mac-only test scripts import and name. It
does not follow indirect reads, so a failure can still appear first in the
merge group. The guard below then names it. To take a file off the Mac, first add its test to
`product-quality`, then list it.

The skip needs `VELLUM_GPU_PR_GATING=merge-queue` and is off while
`VELLUM_PR_GPU_PROOF` is `full`. "Prove the cheap lane was allowed" derives the
answer again from the base and fails a skip it does not allow. Such a run
writes no `vellum-gpu-proof-tree` receipt, so the merge group cannot reuse it.
To turn it off, delete the variable or set it to anything but `on`.

### Retry and alarms

`gpu-proof-guard.yml` re-runs the failed jobs of a pull-request or queue run
once, and only when every failed job failed on infrastructure (a lost runner,
a 5xx or refused download). A failure with a defect signature in its log, a
second attempt and a push are never retried. Every six hours it also checks the
last day of queue runs and opens, or updates, one tracking issue titled
"Cheap pull-request lane: alarm" when more than one queue entry was ejected,
any queue or `main` run failed at a GPU-only step, more than one in ten
queue runs failed, or a queue entry failed whose pull request had run no Mac
test. That last alarm names the entry and the failed steps, whatever step it
was. The issue closes when the alarms clear. Both live in
`scripts/gpu_proof_guard.py`.

A third job, `main-proof-watch`, watches the full proof of `main` that runs on
a schedule: the nightly run, and any periodic run this repository's own
workflows dispatch. When the latest one failed, was cancelled or timed out, or
when none started in the last 30 hours, it opens or updates one issue titled
"Main GPU proof: failed or missing". The issue links the failing runs and the
range from the last green sha to the first bad one, and closes when a later run
passes. It runs after each such proof, after every queue run and push to
`main`, and every six hours. A scheduled run GitHub never started fires no
event of its own, and GitHub delays this repository's scheduled runs by hours.

### Organization settings required before enablement

An organization administrator must update runner group **8**
(`vellum-macos-build`) to:

1. allow public repositories (Vellum is public);
2. restrict access to `Generous-Corp/vellum/.github/workflows/gpu-macos.yml@refs/heads/main`;
3. require approval for all outside contributors, including returning fork
   contributors.

These settings are part of the local runner boundary and must be delta-checked
with the TartCI admission receipt before the repository variable is set.

### Periodic full proof of main (shadow)

`gpu-proof-periodic.yml` proves main's tip with the full GPU proof about every
four hours, so that the merge queue can later run less than the full proof on
every entry. On every push to `main`, whenever a GPU proof is requested or
completes, and on a fallback schedule (GitHub delays this repository's
scheduled runs by hours), it decides whether to dispatch Locked macOS GPU proof
on `main` (the same workflow and job, at the merge queue's ctest level). It
dispatches only when the last periodic proof is at least four hours old, none
is still running, main moved since its last green full proof, main's tip is no
observatory reconcile (release-tag.yml tags those by their newest check runs),
and no merge-queue proof is waiting for a Mac. While pull-request proofs wait for a Mac
it holds back until the last periodic proof is eight hours old. A periodic proof
that has not reached a Mac is cancelled while a merge-queue proof waits.

When a periodic or nightly proof fails, a second job lists the first-parent
merges between the last green full proof of main and the failing sha. It marks
each merge whose exact commit already passed the full proof in the queue, ranks
the rest by the base's GPU classifier, and gives the order in which to prove
them. The report goes to the job summary and, once, to the "Main GPU proof:
failed or missing" issue when it is open. It starts no proof and reverts
nothing. `python3 scripts/gpu_proof_periodic.py report --repository
Generous-Corp/vellum` prints the periodic runs of the last week with their red
rate.

It gates nothing and is no required check. Set the repository variable
`VELLUM_GPU_PERIODIC_PROOF` to `off` to stop it.
