# Release signing

A Vellum release tag is signed by CI, never by a person or an agent's host key.

## How a release happens

1. A release is a landed change to the project `VERSION` in `CMakeLists.txt` that is newer than every existing and
   retired `v*` tag. Nobody writes it by hand: after every landing on `main`, `version-at-land.yml` runs
   `scripts/version_at_land.py plan`, which counts the changes landed since the newest release tag:
   - only a change that touches a path that ships in the SDK counts (`SHIP_PATHS`, tests excluded); workflow,
     provenance, documentation and test changes release nothing on their own;
   - a `Version-Bump: vellum=<patch|minor|major>` trailer on any of its commits sets its level, and
     `Version-Bump: skip reason="..."` counts it as nothing; a `Version-Bump:` line it cannot read is skipped with a
     warning (release-policy names it on the pull request, as advice);
   - otherwise its conventional-commit titles decide: a breaking change (`type!:` or a `BREAKING CHANGE:` footer) is
     major, `feat` is minor, anything else that ships is patch;
   - while the major version is `0`, every level moves down one place (Cargo's 0.x rule): breaking is minor, and
     features and fixes are patch; an explicit `vellum=major` is minor too, so 1.0.0 is never proposed
     automatically.

   The next version is one level above the highest version any tag has used, existing or retired, so versions only
   move forward and a retired name is never reused. `scripts/version_at_land.py apply` rewrites every version
   surface (`VERSION_SURFACES`) and regenerates `scripts/INSTALLER_SHA256SUMS`, and the workflow opens the change as
   a pull request from `automation/version-bump` (or updates the one already open). The workflow has two jobs: `plan`
   runs the script with no write token and hands the bump on as a patch; `push` checks out the planned `main` commit,
   applies the patch with hooks off (refusing any path that is not a version surface), and only then mints the App
   token, for `git` and `gh` run with an empty environment. It is reviewed and lands through the merge queue like any
   other change. While `main` declares a version that is not tagged yet, the workflow
   proposes nothing: that release covers what lands meanwhile.

   The plan job asks the exact `Generous-Corp/vellum` release endpoint whether the newest tag is published. Before
   returning a bump, it reads the remote tags again and refuses the bump if they changed. The publication check
   applies when planning a proposal. An open bump follows the normal merge queue checks. The next landing after
   publication, the six-hourly run, or a manual run can propose the bump. When a release is given up, retire its tag
   in `provenance/retired-release-tags.json`. A retired newest tag skips the lookup. To hold back an open bump,
   put `shipyard:hold` on its pull request before it is queued.

   Only that pull request can release. A version changed any other way is never tagged (see step 3); to release a
   higher level, put a `Version-Bump: vellum=<level>` trailer on a landed change and let version-at-land propose it.
2. The commit that lands the version is **not** tagged. A tag's `provenance.yml` run checks the Pulp observatory with
   `--vellum-tail-policy reconciled`: every commit after the cursor's `vellum.last_scanned_commit` must be
   observatory evidence. A commit's tree can never name that same commit as its cursor, so a version commit can never
   pass (this is why `v0.1.8` and `v0.1.9` never published; both are retired).
3. The observatory receiver reconciles the landing and lands its evidence commit through the queue. That push changes
   `provenance/pulp-observatory/cursor.json`, which starts `release-tag.yml`. Its first job,
   `select-release-commit`, holds no secret and no environment; `scripts/release_request.py select` decides whether
   the pushed commit is the one to tag. It is when:
   - the tag of the project version at the pushed commit does not exist yet, is not retired, and is newer than every
     existing and retired `v*` tag (otherwise the push is an ordinary reconcile and the job ends);
   - the commit that landed the version is the version-at-land bot's own bump, exactly
     (`scripts/version_at_land.py verify_bump`): the queue's merge of `automation/version-bump`, one commit authored
     and committed by `vellum-version-at-land` with its trailer, a diff equal byte for byte to the rewrite `apply`
     makes from the merge's first parent, and a version equal to what `plan` derives at that parent. A hand-set
     version, a bump with an extra hunk, a level `plan` would not choose, or a skipped number is refused. The
     signing job checks this again before `check`. The version is re-derived at the bump commit's own parent (the
     `main` it was planned from), so a change landed ahead of it in the queue does not make it unreleasable; when the
     merged tree no longer equals the rewrite, `plan` treats that number as used and proposes the next one, but only
     past a number one step above the newest tag, and only when that landing is the bot's own merge (a hand-set
     version stops `plan` until a person reverts it or retires it); the bump pull request states the number it
     passes over;
   - the version covers everything the release would ship: it is at least one required level above the highest
     existing or retired tag, where the level is the highest of every shipped change landed since the newest
     release tag through the pushed commit, including changes that landed after the bump
     (`version_at_land.coverage_problem`). A patch bump followed by a breaking change is refused, and
     version-at-land proposes the sufficient version past it;
   - the cursor at the pushed commit is, or descends from, the commit that landed the version: the newest commit on
     the pushed commit's first-parent history whose project `VERSION` differs from its first parent's, which on
     `main` is the merge queue's merge of the bump;
   - every commit after the cursor is observatory evidence, by the same rule the tag's provenance run applies: a
     linear chain that only modifies the cursor and the two reports and only adds event files, where a merge counts
     only when its tree equals the commit before it (the queue's merge of the receiver's commit).

   Any other push tags nothing: the bump merge itself, a reconcile whose cursor predates the bump, or a reconcile
   that landed behind other changes. A later reconcile then tags the release. The job's pre-tag checks
   (`scripts/pretag_checks.py`) then run the tag pipeline's content checks before any tag exists.

   A mirror-promotion waiver is the exact tag name in `MIRROR_PROMOTION_RELEASE_TAGS`
   (`tools/provenance/verify_authority_expansion.py`); a neighbouring name is refused. The verifier takes the tag
   from a tag ref (`default_release_tag`), and `validate_mirror_promotion_release` reads the receipt index and the
   parity record at the tagged commit, not the working tree, so the receipts must be in the tree being tagged.
   If the waiver lands after the commit a reconcile selected, `select` (`scripts/release_request.py`) tags nothing
   until a reconcile whose cursor is the bump or later and whose tail is evidence only. A non-evidence commit after
   the cursor, such as a product change, stops the tag until a later reconcile moves the cursor past it.
   A manual dry run tags the newest reconciled commit in the last 200 first-parent commits of `main`
   (`release_dry_run.reconciled_target`) and refuses when there is none. It checks that commit out before
   `check_release_policy.py` runs (`dry-run-policy-check`), so the policy applied is the one at that commit, not
   main's tip. `WaiverDocClaims` in `scripts/test_release_request.py` asserts each of these statements.
4. The `sign-release-tag` job runs only for a selected commit, in the `release` environment. It decides again and
   requires the same answer, then `scripts/release_request.py check` refuses unless all of these hold for the project
   version at that commit:
   - the version is not retired (`provenance/retired-release-tags.json`);
   - the tag does not exist yet (only git's "no such ref" answer counts as absent; a failed lookup refuses);
   - the version is newer than every existing and retired `v*` tag;
   - the live `GET /repos/Generous-Corp/vellum/immutable-releases` answer, read with the release App token, says
     immutable releases are enabled (`scripts/verify_immutable_release_preflight.py` validates it);
   - every status check the `main` rules require concluded `success` on the selected commit. A required check bound
     to GitHub Actions (app 15368) is met by a check run from that app or by a commit status from the
     `github-actions[bot]` account (login, type `Bot` and id 41898282 must all match), the way main's rules accept
     either; `release-path-review` and `framework-trusted-verify` are statuses. A status from any other creator is
     ignored, and a check bound to any other app, or to none, is never met by a status. Each source contributes its
     newest result by id. Check run ids and status ids are different id spaces on different clocks, so the two are
     never ordered against each other: a context that has both is met only when the newest of each is `success` and
     neither is still running, and the worse one decides. A `pending` status or an unfinished run is waited for;
     `failure`, `error` and any other state is not success. A status list that is malformed refuses the release: ids
     must be positive integers (not booleans or floats), the creator needs a string login, a string type and an
     integer id, `created_at` must parse, and a repeated status id is refused. A required check's app binding must be
     a positive integer or null (or absent); any other value refuses.

   The push that lands the reconcile starts those checks on the same commit, so the job first waits, up to 100
   minutes, until none of them is still running, meaning a run not completed or a `pending` status
   (`release_request.py pending`). It then mints a fresh release App token (the same one the push and the freeze use later;
   the steps between take seconds) and reads main's required checks (classic protection and
   rules) and the immutable-release setting again, then reads the check runs and statuses again, and
   `release_request.py check` judges only those fresh reads, so a required check added during the wait counts. Every
   `gh api` call in these steps runs under `timeout 120`, and a timeout takes the same retry and failure path as an
   API error. Check run rows must be objects with positive integer ids, and a non-null `app` must carry a positive
   integer id (a null `app` and a null `conclusion` on a running run are tolerated); anything else refuses.
5. The job signs an annotated tag on that commit with the key in the environment's `RELEASE_TAG_SIGNING_KEY` secret.
   It verifies the tag with `scripts/verify_release_tag.py` against `provenance/release-signers.allowed_signers`
   before pushing anything.
6. It then pushes the tag, with the token minted before the re-read, and creates
   the tag's freeze ruleset (`release_request.py freeze`), which `sdk-release.yml` requires before it finalizes the
   release. The freeze is retried; if every attempt fails, the job prints the exact ruleset for the owner to apply.
   The tag push starts `gpu-macos.yml`, then `sdk-release.yml`, which reads the signer file from the tagged commit,
   not from `main`, and reads the immutable-release setting live again before it publishes.

The cursor file is evidence the receiver writes, not a policy file: it only decides *when* a release is tagged.
*What* is tagged is a commit whose content equals the cursor's commit apart from evidence, and that commit has
passed main's required checks.

Nobody approves a routine release by hand. Authorization is the bot's exact, re-derived version bump, landed through
the queue, plus the required checks on the tagged commit. The version line is parsed in one place
(`version_at_land.project_version`), which reads CMake with comments removed and refuses a second declaration.

### Trust limit

A required context bound to the Actions app is met by a check run from that app, or by a commit status whose
creator is the Actions bot (login `github-actions[bot]`, type `Bot`, id 41898282).

A status carries no link to the run that created it, so the creator identity is the only thing the release job can
check. Any workflow whose token has `statuses: write` can post a status under those contexts on any commit,
including a workflow on an unmerged branch. A check run from the Actions app can be posted the same way by a token
with `checks: write`.

Main's own rules bind the same two contexts to the same identity, so the release job trusts exactly what merging
already trusts and adds no new trust boundary.

Removing the limit takes a dedicated App identity for these two statuses, with the ruleset's integration binding and
this job's identity check both moved to that App. That is an owner-run change to secrets and rulesets.

## Release dry run

A release cannot be undone, so the whole path is rehearsed on GitHub first. A dry run starts by itself when an observatory
reconcile on `main` gives it a new commit to tag, and a release-path file (`release_dry_run.RELEASE_PATHS`: the release
workflows and scripts, the renderer lock and the SDK packaging) differs from the commit before; every Monday as a canary; and optionally by hand (Actions > Sign the release tag > Run
workflow). `dry-run-gate` decides, and refuses while a release tag's GPU proof or provenance run, or any finalizer
run, is not finished. Push runs keep one concurrency group, so a release's select and sign stay together;
scheduled and manual dry runs queue in their own group and never displace a pending release run. The two commits
are compared tree to tree, so a release file changed and changed back between them does not start a dry run.

A reconcile that lands behind other merges gives no new commit, so it starts nothing; the next one that does covers the
same changes. A dry run refused because a release is running is not made up for later. The run's summary says so and
names the commit; start one by hand when the release is done.

### A release tag needs a green dry run

`release-tag.yml` makes a release tag only when a dry run of equivalent source passed every job a pushed tag's own GPU
and provenance runs need (`release_dry_run.REQUIRED_JOBS`), and the SDK finalizer run it started passed every job in
`FINALIZER_JOBS`: each platform's installed SDK, the universal SDK and the draft release. Each Linux, Windows or browser
leg that commit enables in `DESKTOP_RELEASE_LEGS` or `WEB_RELEASE_LEGS` adds its build and its finalizer check (`release_dry_run.required_jobs`). Two commits are equivalent when their trees differ only by
what an observatory reconcile may change: the cursor, the two reports and new event files.

A push whose commit would be tagged starts a dry run of that commit, unless the newest dry run of equivalent source is
known to be green already, and `select-release-commit` waits for it after the content checks pass, up to five hours.
When it is green, the same workflow run signs that commit in the `release` environment, so no later reconcile is
needed. When a leg fails, no tag is made, and the error names each failed leg, its step and its run. Then:

- to fix the cause, land the fix; the reconcile that covers it starts the next dry run by itself;
- to retry an infrastructure failure, use **Re-run all jobs** on that `Sign the release tag` run. Re-running the dry
  run's own GPU run cannot work, because its tag is already deleted;
- when the dry run was green and a later job failed, use **Re-run failed jobs**, which keeps the green dry run.

A dry run can only tag a reconciled commit on `main`: the release key signs nothing else, and a tag runs the workflows
of the commit it names, so signing a branch would run unreviewed code under a release-key signature. To rehearse a
change before it lands, run `gpu-macos.yml` by hand on its branch with `release_legs` on. It builds the Intel leg too, with no
tag, key or draft. It does not count as the green dry run; the push that would sign the release starts that itself.
The Intel leg also builds nightly on `main`. The Linux and Windows legs do not: start `sdk-desktop-release.yml` by hand
for one, on a commit already on `main`.

A commit at or before `sdk-release.yml`'s `legacy_boundary`, or one for which that workflow's own platform selection
step does not pick the Intel SDK, is refused before any run is read. A new release must ship the Intel and universal SDKs; the finalizer's legacy-only path only serves
tags that already exist, and finalizing one of those does not come through here.

The finalizer run is matched by the GPU run id and attempt in the first step name of its `release-platforms` job, so
an earlier attempt's finalizer never counts. A Linux or Windows validation counts
only when exactly one step of its job names a producer run, and it is the judged run and the attempt that built that
SDK. After a rerun of that leg, start a new dry run: re-run all jobs of the Sign the release tag run, because the old
dry run's tag may already be deleted. The GPU run, the provenance run and the finalizer each check the tag's
signature and then run a step named `Signed tag object <sha>`, which stays readable after the tag is deleted. All
three must name the same object, on the same commit. Evidence that is missing or does not match counts as unfinished,
so the tag is refused at the deadline. `clean-dry-run` is not required: it
only deletes the dry run's draft and tag.

1. `sign-dry-run-tag`, in the `release` environment, picks the newest observatory-reconciled commit on `main`
   (`scripts/release_dry_run.py plan`) and signs `dry-run/v<version>/<run>-<attempt>` on it with the release key. The
   tag message is the promotion attestation of `v<version>`, the release it rehearses. No freeze is created.
2. `provenance.yml` and `gpu-macos.yml` run on it as on a release tag, judging release readiness as `v<version>`.
   The tag verifier accepts the `dry-run/` namespace only for exactly that name shape, against the release key.
3. `sdk-release.yml` validates the artifacts with the sterile consumer, builds the draft with every release asset,
   verifies it as a release would be, and stops before the only call that publishes. A published release on a
   dry-run tag is refused.
4. `clean-dry-run` deletes the draft and the tag whatever happened before, acting only on a well-formed `dry-run/`
   tag and only on draft releases. The release cadence check reports a dry-run tag older than six hours, and any
   published release on one.

What a dry run cannot show: the immutable-release attestation GitHub writes after publication.



Two workflows make a missing release loud instead of silent:

- `release-watchdog.yml` opens one issue per workflow (`Release pipeline failed: <name>`) when `version-at-land.yml`
  or `release-tag.yml` fails on `main`, or when the GPU proof, provenance, desktop SDK producer or SDK finalizer
  fails for a release tag, and closes it on the next successful run of the same kind: a green dry run never closes a
  real release's issue. A failed dry run has its own issue (`Release rehearsal failed: <name>`),
  and so has the nightly GPU proof when a release leg or the reproducibility check fails
  (`Nightly release legs failed`). The issue names each failed job, its step, its first error and an owner (the
  `VELLUM_PIPELINE_OWNER` repository variable), and every further failure adds a comment.
- `release-cadence-check.yml` runs every hour and judges the outcome (`scripts/release_cadence.py`): a version on
  `main` with no tag six hours after it landed, a newest unretired tag with no published release six hours after it
  was tagged, a version on `main` that is retired, or one older than the newest tag. It keeps one issue
  (`Release cadence: a Vellum version is not released`) open until a run finds nothing.

A pushed tag is frozen. When its own pipeline cannot pass, retire it in `provenance/retired-release-tags.json` (an
owner-reviewed change); the next shipped change then bumps past it.

## What the tag message attests

The signed tag message is a promotion attestation that `release_request.py attestation` builds and checks with the
verifier's own validators before anything is signed. Its `attested_by` is `release-pipeline:Generous-Corp/vellum`.
`provenance.yml` reads it from the tag, and `tools/provenance/verify_authority_expansion.py --release-readiness`
accepts exactly one of two closed shapes:

- **Authority promotion** (`vellum-authority-promotion-attestation`). It binds:
  - the promoted commit and tree;
  - the exact-boundary acknowledgement;
  - `parity-completion-1.json` at the release commit.

  The release must also show the required parity check runs and their `vellum-parity-proof-execution` receipts.
- **Mirror promotion** (`vellum-mirror-promotion-attestation`). Only `v0.1.10`, the Phase 4 promotion release
  (owner decision 2026-10-31, third sitting; `v0.1.9` was retired unpublished, owner decision 2026-11-02), and
  `v0.1.11`, the release carrying everything since 2026-10-25 under the same parity waiver (owner decision
  2026-11-01), may carry it. The owner also waived `v0.2.0`, which carries the same parity state as `v0.1.11`,
  and `v0.2.1` (2026-11-18), `v0.2.2` (2026-11-21), `v0.2.3` (2026-11-25) and `v0.2.4` (2026-11-26), which ship
  the same way while the parity re-freeze remains open. `v0.2.5` ships the same way by a Vellum lead ruling
  (2026-12-02) under the owner's 2026-11-30 delegation. `v0.2.6` ships the same way by the owner's decision
  (2026-12-06: the c4a lead recommended "waive v0.2.6" among the owner's pending decisions, and the owner replied
  "i agree with your recommendations"). `v0.2.7` ships the same way by the owner's decision (2026-12-15: the drain
  lead recommended waiving `v0.2.7`, and the owner replied "go with recommendation"). `v0.2.8` ships the same way
  by a Vellum lead ruling (2026-12-19) under the owner's delegation of release rulings to the drain lead, `v0.2.9`
  by the same delegation (2026-12-20), `v0.2.11` by the same delegation (2026-12-21; `v0.2.10` is retired),
  `v0.2.12` by the same delegation (2026-12-23; the parity ports are not finished, so it claims no parity),
  `v0.2.13` by the same delegation (2026-12-24; owner `@vellum-lead`; same terms, for this version only, and the
  release notes must say that it claims no parity and name the known limits per platform),
  `v0.2.14` by the same delegation (2026-12-25; owner `@vellum-lead`; the terms of `v0.2.13`, for this version
  only, because it carries the first Linux SDK and the parity record is not finished), `v0.2.15` by the same
  delegation (2026-12-27; owner `@vellum-lead`; the terms of `v0.2.14`, for this version only, because it carries
  the first Windows SDKs and the parity record is not finished), `v0.2.16` by the same delegation
  (2026-12-29; owner `@vellum-lead`; the terms of `v0.2.15`, for this version only, because the parity record is
  not finished), and `v0.2.17` by the same delegation (2026-12-31; owner `@vellum-lead`; the terms of `v0.2.16`,
  for this version only, because it carries the first Android and Web SDKs and the parity record is not finished).
  The list is exact tag names; every later release needs `parity-completion-1.json`.
  It binds:
  - the promoted commit and tree;
  - the exact-boundary acknowledgement;
  - the newest export receipt in `provenance/mirror/receipts/index.json` at the release commit, by SHA-256.

  It states `"parity": "not-proven-deferred-to-matrix-refreeze"`. Parity completion, parity check runs and proof
  receipts are not required. Every other release-readiness check still applies.

  The verifier refuses this shape whenever a binding above or another release-readiness check fails, for example:
  - for any other tag;
  - when a parity completion record exists at the release commit;
  - when Git cannot tell whether that record exists;
  - when the receipt is not the newest one in the index;
  - when the exact-boundary acknowledgement ID or SHA-256 digest does not match its checked-in artifact;
  - when `attested_by` is neither the release pipeline identity nor an individual GitHub handle.

## The open pull request audit

On a release or dry-run tag, `provenance.yml` reads every open pull request in `Generous-Corp/pulp` and
`Generous-Corp/vellum` and records the paths each one changes
(`tools/provenance/collect_release_evidence.py open-pr-snapshot`). The verifier refuses the tag while a landable
pull request changes an exact route and the Pulp acceptance does not list it.

A pull request is landable when it could land before the tag:

- it is in its repository's merge queue (GraphQL `pullRequest.mergeQueueEntry`; REST `auto_merge` reads null for a
  queued pull request), or
- it carries a counted APPROVE naming its exact current head: a fleet App comment whose last line is
  `verdict: APPROVE head:<sha>`, with the session stamp and `reviewer:` signer that repository's
  `.shipyard/config.toml` counts. This is the rule `release-path-review` counts by (`scripts/counted_verdicts.py`).
  An APPROVE of an older head, or from any other author, does not count.

Every other open pull request is recorded as `not_landable`, with the reason, and blocks nothing. When the merge-queue
read, the comment read or the reviewer policy cannot be read, the pull request counts as landable, so a failed lookup
blocks the tag. A HOLD or any other comment is never consulted, so no author can take their own pull request out of
the audit by commenting on it. A pull request the acceptance lists is still checked against its live head, merge base
and paths whether or not it is landable.

Reading every pull request takes minutes, so `provenance.yml` lists them again before and after the verifier runs. The
read starts over, at most three times in all, when a pull request that changes an exact route was opened, pushed to
or closed in between. A pull request that is new or has another head or base has its paths read again for this; if
they cannot be read, it counts as such a change. Movement of any other pull request does not restart the read. The
signed snapshot says so in `unrouted_rows`: the row of a pull request without an exact route can be out of date, and
one can be missing or already closed. An approval or a merge-queue entry that arrives after a pull request was read,
without a push, is not noticed.

The parity re-freeze to the mirror is the next milestone. Every release after `v0.2.0` must carry the authority
promotion attestation and prove full-matrix parity, except the exact tags in `MIRROR_PROMOTION_RELEASE_TAGS`, the
last of which is `v0.2.17`. Those carry the mirror-promotion attestation instead and claim no parity.

## Who can do what

- **The key** exists only as a secret of the `release` environment, whose deployment policy allows only `main`. Pull
  request and branch workflows cannot read it, and no fleet host holds it.
- **Only `release-tag.yml` may use the environment.** The required `release-policy` check
  (`scripts/check_release_policy.py`) fails when any other workflow names it.
- **The signing policy needs two automated reviews.** `.github/CODEOWNERS` lists these files. A pull request that
  changes one, or any workflow, local action or file under `tools/mirror/`, needs the `release-path-review` status: two counted reviewer APPROVEs
  of its exact head, from `pulp-review` and the adversarial pass `infra-review2`, with no HOLD
  ([Decision 0014](../../decisions/0014-release-path-accident-guard.md)). This is an accident guard, not a security
  boundary: anyone holding the fleet App's key can post the verdicts it counts. Code-owner review stays on until the
  owner turns it off, after the status has gated one release-path pull request. The list covers:
  - the signer files: release, authority and renderer;
  - the release workflows: `release-tag.yml`, `release-policy.yml` and `version-at-land.yml`, which holds the App
    token that pushes the bump branch;
  - the release scripts;
  - the verifiers, including the immutable-release verifier;
  - the committed record the release decision trusts: the retired tags;
  - the release-path review's rule, its two workflows, and `.shipyard/config.toml`, which names the reviewer signers
    and sessions it counts;
  - the framework transfer's judges, `tools/provenance/verify_extraction.py` and
    `tools/provenance/framework_trusted_verify.py`, the modules and rule tables the judge loads
    (`content_scan_policy.py`, `verify_mirror_export.py`, `mirror_edge_patterns.json` and its pin, all under
    `tools/provenance/`, plus `provenance/mirror/link-policy.json`), the mirror tooling under `tools/mirror/` they run, and the records
    they hold the transfer to: `provenance/framework/transfer.json`, `provenance/framework/external-updates.json` and
    `provenance/framework-name-debt.json`, owned before they exist so the change that adds them needs both reviews;
  - CODEOWNERS itself.
  `release-policy` keeps that list complete: CODEOWNERS and the check's own list must name the same files, and a
  policy script may import only modules that are themselves on the list. That includes a module it
  loads by file path (`importlib`'s `spec_from_file_location`) rather than with an `import` statement; one under
  `tools/mirror/` or a workflow directory is accepted because the review already protects that whole prefix. It then runs the base branch's copy of the
  check on the pull request's tree (`--from-base`), so a pull request cannot weaken the check that judges it.
- **Checked-out code never runs next to a secret.** In `release-tag.yml` and `version-at-land.yml`, each secret
  lives in a step that runs no repository Python:
  - signing runs only `git tag`;
  - verifying runs without the key;
  - the steps that hold an App token only call `gh` and `git`; every minted token counts, whatever its step id.
  Every release script runs as `python3 -I`, so no file in the checkout can shadow a standard-library module.
  `release-policy` enforces all of this, and it also refuses a repository Python file named like a
  standard-library module.
- **The policy check's YAML parser never shares a job with a secret.** `check_release_policy.py` reads workflows with
  PyYAML, so `release-tag.yml` runs it in `release-policy-check` and `dry-run-policy-check`, jobs that hold no secret
  and mint no token; the signing jobs wait for them and never load the parser. Wherever PyYAML is installed (those
  two jobs and `release-policy.yml`), it comes from `scripts/release_policy_requirements.txt` with
  `pip --require-hashes` into a venv whose `python3` is called by path. Nothing goes on `GITHUB_PATH`, and no
  reviewed job may name `GITHUB_PATH` or `GITHUB_ENV`, so no earlier step can change which `git`, `gh` or
  `ssh-keygen` a later step runs. Locally, `scripts/gates.sh` builds the same pinned venv once per requirements
  digest and interpreter under its cache and runs the release-policy checks with it, so they never depend on a
  user site that `python3 -I` ignores.
- **Every job of a release workflow runs only reviewed steps.** An action can receive the Actions token through a
  default input without the workflow naming it, so no job of the three release workflows is classified: each runs exactly
  one of the step sequences `RUN_ALLOWLIST` in `scripts/check_release_policy.py` lists for it: every step in order,
  every key but `name` as written, preceded by the settings every step inherits (the workflow's and the job's `env`,
  `runs-on`, `permissions`, `environment` and every other key but `name`, `run-name`, `jobs` and `steps`), so an
  inherited `BASH_ENV` or `BASH_FUNC_*` is a change to reviewed text too. The check reads no shell, so a bypass spelled in shell is simply a body that is not
  on the list. Run bodies in those jobs hold no `${{ }}` expressions; inputs come through the step's `env:` and are
  read as `"$NAME"`. A step that names an Administration-only endpoint must hold the App token minted earlier in its
  job, no step sets `GITHUB_TOKEN`, and the signing step has no GitHub token in scope. At run time each
  Administration-only read fails on a non-2xx answer (`gh api` exits non-zero) and on a body of the wrong shape
  (`jq -e`). Workflows outside the release path are not covered.
- **Changing one of those steps takes two pull requests**, because `release-policy` also judges each pull request
  with the base branch's list. The first adds the new step sequence as another variant of its job and changes no
  workflow; the second changes the workflow and removes the old variant. Both are release-path changes.
- **One key per tag namespace.** `v*` release tags are verified against `release-signers.allowed_signers` (the
  pipeline's key); `authority/*` tags against `authority-signers.allowed_signers` (the owner key that signed them).
  `verify_release_tag.py` picks the file from the tag name itself, refuses abbreviated or repeated flags, so a
  caller cannot verify a release tag against the other key. Tags `v0.1.0`–`v0.1.8` were signed by the owner key,
  so re-running a release workflow on one of them now fails verification by design. The renderer has no signer file: skia-builder's build provenance vouches for it (`renderer-release-attestation.md`).
- **Every verifier call pins its file's key.** `release-policy` reads each `verify_release_tag.py` call and fails
  when it names another signer file, pins a principal or fingerprint other than that file's (in either `--flag value`
  or `--flag=value` form), pins through a variable outside `release-tag.yml`, or when a workflow that verifies tags
  has fewer calls than it must.
- **No reusable workflow from another repository.** A called workflow can name the `release` environment where this
  check cannot read it, so `release-policy` refuses any job that `uses:` a workflow outside this repository.
- **Only the release App can create a release tag.** `create-release-tags` refuses `v*` tag creation to everyone but
  integration 3878000 ("Shipyard Local"), the App `release-tag.yml` mints from `RELEASE_APP_ID`. The repository secret
  `SHIPYARD_APP_PRIVATE_KEY`, which the observatory receiver and version-at-land use, mints tokens for the same App, so
  a workflow holding it could create a `v*` tag. It cannot sign one, but a stray tag would burn that version name.
  Every job that reads that key declares the `app-key` environment, and `scripts/test_app_key_environment.py` fails
  when one does not. The environment's main-only branch policy is an owner-verified repository configuration
  precondition that this gate cannot inspect. A repository-level copy of the secret still reaches a workflow that
  names no environment; deleting it is an optional later hardening step.

Owner authorization (owner decisions in the planning repository), release signing (this key) and ordinary commit
signing (each host's own key) are three separate keys.

## Rehearse before you change the release path

A release cannot be undone: the tag, its immutable release and its frozen inputs are final, so a downstream failure
loses the version. Before changing anything on the release path, or asking for a release, replay the tag's own
pipeline against the exact commit using the checked-in entry points from `.github/workflows/release-tag.yml`
(`scripts/release_request.py` for `select`, `pending` and `check`, plus
`scripts/verify_immutable_release_preflight.py`) and `.github/workflows/sdk-release.yml`
(`scripts/verify_release_assets.py`). Dispatch the checked-in `.github/workflows/provenance.yml` and
`.github/workflows/gpu-macos.yml` at that ref, and let the successful tag run invoke `.github/workflows/sdk-release.yml`,
using the real artifacts where they exist. Include tags that must fail (`v0.1.8`, `v0.1.9`) and one that published
(`v0.1.6`), so the replay is shown able to fail.

When you verify the repository's rules, read them back (`GET /repos/Generous-Corp/vellum/rulesets/<id>`); GitHub
stores rules differently than they were posted (an `update` rule comes back without its parameters), so a POST
payload is not evidence. `gh attestation verify --bundle` accepts only files named `*.json` or `*.jsonl`.
