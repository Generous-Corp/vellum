# Vellum 0.2.14 release runbook

Run from a clean checkout of the exact reviewed release commit. The dry run
must complete before the signed tag is created.

## Dry run

1. Confirm the version surfaces and release tables.

   ```sh
   git status --short
   python3 -I scripts/version_at_land.py --check
   python3 -I scripts/test_desktop_sdk_release.py
   ```

   Expected duration is 2–5 minutes. Check that both Linux legs are enabled,
   macOS-only older sources still select only the macOS legs, and missing,
   failed or wrong-architecture producer evidence exits non-zero.

2. Run the repository gates.

   ```sh
   tools/scripts/gates.sh origin/main
   ```

   Expected duration is 20–40 minutes on a leased host. Check every required
   suite, especially release policy, provenance, installed-consumer and the
   release-path checks. A host-only failure must be recorded for the lead.

3. Start the dry run through the release tooling.

   ```sh
   python3 -I scripts/release_dry_run.py --help
   shipyard wait run <dry-run-id> --state completed --timeout 1800
   ```

   Expected duration is 45–90 minutes. Check the tag source, both Linux
   producer runs, job records, archive architecture, checksums, sterile bundle,
   renderer documents and the generated release notes. The dry run must fail
   when a Linux leg is absent, failed or has the other architecture.

## Release

1. Re-run the gates at the final reviewed head.

   ```sh
   tools/scripts/gates.sh origin/main
   ```

   Expected duration is 20–40 minutes. Confirm the head has not changed since
   the dry run and that both Linux SDK archives have retained producer evidence.

2. Create the signed tag through the release workflow and wait for completion.

   ```sh
   shipyard wait run <release-tag-run-id> --state completed --timeout 1800
   shipyard wait run <sdk-release-run-id> --state completed --timeout 1800
   ```

   Expected duration is 90–180 minutes. Check the tag points to the reviewed
   commit on `main`, each enabled producer run is successful, each archive has
   the expected ELF machine type, and the published asset list matches the
   generated notes.

3. Verify the published release and records.

   ```sh
   ghread api repos/Generous-Corp/vellum/releases/tags/v0.2.14
   ghread api repos/Generous-Corp/vellum/actions/runs/<sdk-release-run-id>/artifacts
   ```

   Expected duration is 5–10 minutes. Check both Linux SDK archives, their
   checksums and verification JSON, the release notes table and the known Linux
   limits.

## Going back

If the dry run fails, delete only its temporary draft through the release
workflow and fix the named evidence or source commit before starting a new dry
run. Do not reuse a failed producer run.

If the signed tag has not been created, stop the release workflow and return to
the reviewed commit. If the tag exists but publication has not completed, stop
the finalizer and retain its evidence for diagnosis. An immutable published
release is not rewritten. Prepare a follow-up patch and a new version after the
lead records the failed release.

The release work is split into pull requests under 1000 counted changed lines.
Keep Linux leg enablement and its tests together, the tag-content check in its
own pull request, the selected package comparison in its own pull request, and
the notes plus this runbook together. If a diff exceeds the limit, split by
those boundaries and land the parent before opening the child.
