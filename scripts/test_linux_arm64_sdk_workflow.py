#!/usr/bin/env python3
import unittest
from pathlib import Path

import yaml


class LinuxArm64SdkWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.workflow = yaml.safe_load(
            (Path(__file__).resolve().parents[1] / ".github/workflows/sdk-linux-arm64.yml").read_text()
        )

    def test_dispatch_only_and_read_only_permissions(self):
        self.assertEqual(set(self.workflow[True]), {"workflow_dispatch"})
        self.assertEqual(self.workflow["permissions"], {"actions": "read", "contents": "read"})
        job = self.workflow["jobs"]["build-and-validate"]
        self.assertEqual(job["permissions"], {"actions": "read", "contents": "read"})

    def test_runner_uses_reviewed_variable_with_hosted_fallback(self):
        selector = self.workflow["jobs"]["build-and-validate"]["runs-on"]
        self.assertEqual(
            selector,
            '${{ fromJSON(vars.VELLUM_LINUX_ARM64_SDK_RUNS_ON_JSON || '
            '\'["ubuntu-24.04-arm"]\') }}',
        )

    def test_checkout_uses_dispatched_commit_and_validates_ancestry(self):
        checkout = self.workflow["jobs"]["build-and-validate"]["steps"][0]
        self.assertEqual(checkout["with"]["ref"], "${{ github.sha }}")
        self.assertNotIn("inputs.ref", str(checkout))
        validation = self.workflow["jobs"]["build-and-validate"]["steps"][1]
        self.assertIn("git fetch --no-tags origin main", validation["run"])
        self.assertIn('git merge-base --is-ancestor "$GITHUB_SHA" FETCH_HEAD', validation["run"])

    def test_validation_uses_the_verified_linux_view_audio_archive(self):
        steps = self.workflow["jobs"]["build-and-validate"]["steps"]
        names = [step.get("name") for step in steps]
        fetch = steps[names.index("Fetch and verify the pinned Pulp view-audio archive")]["run"]
        self.assertIn("python3 -I tools/mirror/fetch_view_audio_archive.py", fetch)
        self.assertIn("--platform linux-arm64 ", fetch)
        self.assertNotIn("--check", fetch)
        self.assertIn("printf 'VELLUM_VIEW_AUDIO_ARCHIVE=%s\\n' \\\n  "
                      '"$RUNNER_TEMP/pulp-view-audio/libpulp-view-audio.a" >> "$GITHUB_ENV"', fetch)
        build = steps[names.index("Build and validate the SDK")]["run"]
        self.assertIn('"$GITHUB_WORKSPACE" "$VELLUM_VIEW_AUDIO_ARCHIVE" <<\'PY\'', build)
        self.assertIn("view_audio_archive=Path(sys.argv[5])", build)
        self.assertLess(names.index("Fetch and verify the pinned Pulp view-audio archive"),
                        names.index("Build and validate the SDK"))


if __name__ == "__main__":
    unittest.main()
