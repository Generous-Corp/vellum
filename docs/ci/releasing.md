# Releasing an SDK version

The release version lives only in `CMakeLists.txt` (and the matching
`FRAMEWORK_VERSION` constants and the other version surfaces that
`scripts/version_at_land.py` lists). Workflows derive the version, tag, archive
and release name from it, and a tag that differs from `v<version>` is
refused. Never hard-code a version in a workflow.

1. **Nothing, usually.** After every landing on `main`, `version-at-land.yml`
   counts the changes since the newest release tag. The plan job checks the
   exact `Generous-Corp/vellum` release endpoint for that tag and reads the
   remote tags again before returning a bump. It refuses the bump if the tags
   changed. When something that ships in the SDK has changed, the separate
   push job opens or updates a pull request from `automation/version-bump`
   that moves every version surface to the next version. It lands through the
   queue like any other change. To steer
   the level, put `Version-Bump: vellum=<patch|minor|major>` or
   `Version-Bump: skip reason="..."` on a commit of the change. No bump is
   proposed while the plan job sees an unpublished newest tag. A retired
   newest tag skips the lookup. The publication check applies when planning
   a proposal. An open bump follows the normal merge queue checks.
2. The Pulp observatory receiver reconciles the landing and lands its evidence
   commit; `release-tag.yml` tags that commit, signs it, freezes the tag, and
   the tag push runs `gpu-macos.yml` and then `sdk-release.yml`. See
   `docs/provenance/release-signing.md`.

The release publishes three macOS SDK targets, `darwin-arm64`, `darwin-x64`
and `darwin-universal`. The universal archives are assembled from the two
verified per-architecture legs with `lipo`, never rebuilt. Each target publishes
`vellum-gpu-runtime-<version>-<target>.tar.gz` beside the SDK archive, with
`vellum-gpu-runtime.sha256` and
`gpu-runtime-verification.json`. `sdk-release.yml` does not take the GPU run's
word for it: `scripts/verify_gpu_runtime_release.py validate` uses main's
verifiers against a checkout of the tagged commit to check every file, rebuild
and run the audio-only consumer with a GPU adapter, and check the device API
closure. `finalize` then ties the bytes it publishes to that record. Like the
SDK archive, it is covered by the immutable release's attestation.

CMake writes four of that archive's package files, and their text changes
between CMake releases. The GPU run and `sdk-release.yml` run on different
hosts, so both generate those files with the CMake `gpu-runtime/cmake-lock.json`
pins (`scripts/pinned_cmake.py` fetches it and checks its SHA-256), not the one
installed on the runner. To move to another CMake, change the version and
digest in that lock; the next GPU run builds with it and the finalizer
regenerates with it. `scripts/build_sdk_artifact.py` builds both macOS SDKs with
the same CMake: they come from different hosts, and the universal SDK needs
their exported targets files to match.

The Linux and Windows SDKs come from a second workflow,
`sdk-desktop-release.yml`, that the same tag push starts.
`DESKTOP_RELEASE_LEGS` in `scripts/sdk_target_profile.py` lists the four legs
(`linux-x64`, `linux-arm64`, `windows-x64`, `windows-arm64`). All four are
enabled, so a release carries all of them. `sdk-release.yml` reads that table at
the tagged commit. For each enabled leg it waits up to three hours for
the producer run, holds that run and its job to the tag, the commit and the
runner, then validates the SDK on the same kind of runner. A leg that is
missing, failed or late fails the release; it is never left out. A tagged table
that has no row for a leg `main` enables fails it too; a disabled leg needs a
row that says so. Each leg publishes the SDK archive and its two verification records.

From 0.2.18, each Windows leg also builds the GPU runtime twice with the
same locked renderer and the static MSVC runtime. The archives must match
byte for byte. A consumer links the extracted package and dispatches a
magnitude calculation on an offscreen surface's D3D12 software device. Release validation
repeats the installed check on a separate runner. For each Windows target,
the release includes `vellum-gpu-runtime-<version>-<target>.tar.gz`,
`vellum-gpu-runtime-<target>.sha256` and `gpu-runtime-verification-<target>.json`.
This evidence covers software graphics only.

The same workflow builds the browser SDK, `web-wasm32`, whose row is in
`WEB_RELEASE_LEGS` and is disabled too. The release treats its run, job and
artifact the same way. It has no native library to install, so the release
reads the archive and the producer's browser run instead, and publishes one
verification record.

To check a leg before enabling it, start `sdk-desktop-release.yml` by hand and
name the platform. It builds the commit you start it on, which must be on main.
A manual run never supplies a release. Every producer run, by hand or for a tag,
installs the SDK it built and runs a consumer against it. To enable a leg, set
`enabled` in both copies of its table (`scripts/sdk_release_matrix.py` holds the
other, and a test keeps them equal). That also makes the leg a required part of
the green dry run a release tag needs. A dry run whose producer failed needs a
new dry run, because its tag is deleted at the end.

Only the bot's pull request can release: `release-tag.yml` re-derives the bump
from main's history and tags nothing when the landed version differs from it in
any way (a hand-set number, an extra hunk, a skipped version). To release a
higher level, put the trailer on a landed change and let version-at-land
propose it.

Whether immutable releases are enabled is read live, with the release App
token, both before tagging and when `sdk-release.yml` finalizes. There is no
committed preflight to refresh. `release-watchdog.yml` and
`release-cadence-check.yml` open an issue when a release fails or does not
appear.

### Retrying SDK release validation or finalization

Both jobs check out the protected default-branch commit recorded for the
[`workflow_run` event][workflow-run]. [Rerunning that SDK release run][rerun]
keeps its event SHA and uses the same controls when the original workflow
already pins its checkouts. A finalizer-only rerun needs its retained trusted
validation and the original GPU source artifact. Rerunning validation also
needs the original source artifact. An SDK run created before the checkout
pin keeps its original workflow and can still read moving `main`.

A fresh SDK release run selects the default-branch commit at its own event.
Rerunning the tagged GPU proof retains its source commit and can trigger a
fresh SDK release run. "Re-run failed jobs" is enough: for each leg the
finalizer takes the newest attempt that ran the leg's job, and refuses the
release if that attempt failed. GitHub's job listing shows which attempt that
was, and the leg's artifact name ends in the same attempt number. A tag from
before artifact names had that number cannot be released by this finalizer.

The checks come from the default branch, but the content
they compare comes from the tagged commit: the sterile bundle, including the
installed-journey scripts in it, and `NOTICE.md` and `DEPENDENCIES.md` for the
renderer lock. A change to those on `main` does not affect a release that is
already tagged. The tagged commit must be on `main`. The first job lists, as
notices, the checks that changed on `main` since the tag, and the bundle files
for which this release still uses the tag's version. A fix to one of those,
such as `scripts/validate_installed_sdk.py`, needs a new tag to take effect.

Supporting an older format in a new run would require a trusted compatibility
protocol. The baseline requires the exact successful tagged GPU push run,
the frozen annotated tag with the pinned signer identity and fingerprint, and
the same source commit throughout. The sterile tar stream must match a bundle
rebuilt from the tagged commit, and both fetch receipts must match the descriptor
bytes at the tagged commit. An immutable replay verifies the published asset
digests and tag attestation against those exact inputs.

[workflow-run]: https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_run
[rerun]: https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs
