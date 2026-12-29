#!/usr/bin/env python3
"""When the full proof builds the SDK twice, and the path filter that decides it
for a pull request or queue run under VELLUM_SDK_REPRO_PER_CHANGE=on."""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys
import shutil
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import sdk_repro_inputs as inputs  # noqa: E402

WORKFLOW = ROOT / ".github/workflows/gpu-macos.yml"


def verdict(*paths: str) -> bool:
    return inputs.required(list(paths))[0]


class SdkReproInputsTests(unittest.TestCase):
    def test_link_and_toolchain_inputs_require_both_builds(self) -> None:
        for path in ("cmake/VellumSkiaDawn.cmake", "cmake/skia_dawn_provider.exports",
                     "CMakeLists.txt", "cmake/toolchains/arm64.cmake", "gpu-runtime/renderer-lock.json",
                     "gpu-runtime/CMakeLists.txt", "scripts/build_sdk_artifact.py",
                     "scripts/build-sdk-artifact.sh", "scripts/compare_sdk_archives.py", "tools/mirror/mirror_package.py",
                     "tools/ci/Apple-Toolchain.json", ".github/workflows/gpu-macos.yml",
                     "scripts/sdk_repro_inputs.py"):
            with self.subTest(path=path):
                self.assertTrue(verdict(path))

    def test_a_change_that_cannot_reach_the_link_builds_once(self) -> None:
        self.assertFalse(verdict("docs/guide.md"))
        self.assertFalse(verdict("docs/guide.md", "README.md"))

    def test_unknown_build_source_and_payload_paths_require_both_builds(self) -> None:
        for path in ("framework/core/CMakeLists.txt", "new/CMakeLists.txt",
                     "framework/core/new.cpp", "framework/include/new.hpp",
                     "scripts/new_builder.py", "cli/vellum_cli.py", "new/input.dat",
                     "packages/ui/README.md", "docs/new.cpp", "docs/CMakeLists.txt"):
            with self.subTest(path=path):
                self.assertTrue(verdict(path))
                self.assertTrue(verdict("docs/guide.md", path))

    def test_one_matching_path_among_many_requires_both_builds(self) -> None:
        self.assertTrue(verdict("docs/a.md", "cli/b.py", "cmake/VellumSkiaDawn.cmake"))

    def test_anything_unknown_requires_both_builds(self) -> None:
        for paths in ([], [""], ["/etc/passwd"], ["../x"], ["a/../cmake/x.txt"]):
            with self.subTest(paths=paths):
                self.assertTrue(verdict(*paths))

    def test_cli_fails_closed(self) -> None:
        script = str(ROOT / "scripts/sdk_repro_inputs.py")
        with tempfile.TemporaryDirectory() as temporary:
            listing = Path(temporary) / "paths"
            listing.write_bytes(b"docs/a.md\0README.md\0")
            quiet = subprocess.run([sys.executable, "-I", script, "--files0-from", str(listing)],
                                   capture_output=True, text=True, check=True)
            self.assertEqual(quiet.stdout.strip(), "not-required")
            listing.write_bytes(b"docs/a.md\0cmake/VellumSkiaDawn.cmake\0")
            loud = subprocess.run([sys.executable, "-I", script, "--files0-from", str(listing)],
                                  capture_output=True, text=True, check=True)
            self.assertEqual(loud.stdout.strip(), "required")  # negative control
            listing.write_bytes(b"")
            self.assertEqual(subprocess.run([sys.executable, "-I", script, "--files0-from", str(listing)],
                                            capture_output=True, text=True, check=True).stdout.strip(),
                             "required")
            missing = subprocess.run([sys.executable, "-I", script, "--files0-from", str(listing) + ".none"],
                                     capture_output=True, text=True)
            self.assertEqual((missing.returncode, missing.stdout), (2, ""))

    def test_the_workflow_builds_twice_off_pull_requests_and_runs_nightly(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertRegex(text, r"(?m)^  schedule:\n    - cron: ")
        step = text.split("      - name: Prove the installed SDK artifact is reproducible\n", 1)[1]
        step = step.split("\n      - name: ", 1)[0]
        # The only code that can turn single_build on is the pull_request and
        # merge_group arm, and it starts false: pushes, tags, the nightly run and
        # dispatches always build twice.
        self.assertEqual(step.count("single_build=true"), 1)
        self.assertLess(step.index("single_build=false"), step.index("case \"$GITHUB_EVENT_NAME\" in"))
        arm = step.split('case "$GITHUB_EVENT_NAME" in', 1)[1].split("esac", 1)[0]
        self.assertTrue(arm.lstrip().startswith("pull_request|merge_group)"), arm[:60])
        self.assertEqual(arm.count(")\n"), arm.count("pull_request|merge_group)\n"))  # no other arm
        self.assertIn('scripts/build-sdk-artifact.sh "$single_build"', step)
        # The judge is the base's copy and any doubt leaves single_build false.
        self.assertIn('git show "$base:scripts/sdk_repro_inputs.py"', arm)
        self.assertIn('[ "$repro_verdict" = not-required ]', arm)
        # The comparison runs whenever the SDK was built twice.
        self.assertIn('if [ "$single_build" != true ]; then\n            comparison_failed=0\n            python3 scripts/compare_sdk_archives.py', step)
        for asset in ("sdk", "sidecar"):
            self.assertIn(f'test "$first_{asset}_sum" = "$second_{asset}_sum"', step)
        self.assertIn('test -n "$first_sdk_sum"', step)
        # The rollback is a repository variable, passed through the environment.
        self.assertIn("SDK_REPRO_PER_CHANGE: ${{ vars.VELLUM_SDK_REPRO_PER_CHANGE }}", step)
        self.assertIn('if [ "${SDK_REPRO_PER_CHANGE:-}" = on ]; then', arm)


    def decide(self, event: str, changed: str, *, base_has_decider: bool = True,
               origin_main: str = "", decider_source: str | None = None, ahead: str = "",
               stale_event_base: bool = False, per_change: str | None = "on") -> str:
        """Run the workflow's own decision block against a throwaway repository.

        ``origin_main`` is the revision ``refs/remotes/origin/main`` points at
        (unset when empty). ``ahead`` is a path changed by a queue entry ahead
        of this one, committed between the base and this change. With
        ``stale_event_base`` the environment also carries the event's base as
        the parent group, which the step must ignore. ``per_change`` is the
        value of VELLUM_SDK_REPRO_PER_CHANGE (unset when None).
        """
        text = WORKFLOW.read_text(encoding="utf-8")
        step = text.split("      - name: Prove the installed SDK artifact is reproducible\n", 1)[1]
        block = step.split("          single_build=false\n", 1)[1].split("          esac\n", 1)[0]
        block = "single_build=false\n" + block + "esac\n"
        block = "\n".join(line[10:] if line.startswith(" " * 10) else line for line in block.splitlines())
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary) / "repo"
            (repo / "scripts").mkdir(parents=True)
            git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
            subprocess.run([*git[:3], "init", "-q"], check=True)
            (repo / "README.md").write_text("x\n", encoding="utf-8")
            if base_has_decider:
                if decider_source is None:
                    shutil.copy(ROOT / "scripts/sdk_repro_inputs.py", repo / "scripts/sdk_repro_inputs.py")
                else:
                    (repo / "scripts/sdk_repro_inputs.py").write_text(decider_source, encoding="utf-8")
            subprocess.run([*git, "add", "-A"], check=True)
            subprocess.run([*git, "commit", "-q", "-m", "base"], check=True)
            if ahead:
                (repo / ahead).parent.mkdir(parents=True, exist_ok=True)
                (repo / ahead).write_text("ahead\n", encoding="utf-8")
                subprocess.run([*git, "add", "-A"], check=True)
                subprocess.run([*git, "commit", "-q", "-m", "entry ahead"], check=True)
            target = repo / changed
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("changed\n", encoding="utf-8")
            subprocess.run([*git, "add", "-A"], check=True)
            subprocess.run([*git, "commit", "-q", "-m", "change"], check=True)
            head = subprocess.run([*git[:3], "rev-parse", "HEAD"], check=True, capture_output=True,
                                  text=True).stdout.strip()
            if origin_main:
                subprocess.run([*git[:3], "update-ref", "refs/remotes/origin/main", origin_main], check=True)
            parent = subprocess.run([*git[:3], "rev-parse", "HEAD^"], check=True, capture_output=True,
                                    text=True).stdout.strip()
            environment = {**os.environ, "GITHUB_EVENT_NAME": event, "GITHUB_SHA": head,
                           "RUNNER_TEMP": temporary,
                           "QUEUE_BASE": parent if stale_event_base else ""}
            environment.pop("SDK_REPRO_PER_CHANGE", None)
            if per_change is not None:
                environment["SDK_REPRO_PER_CHANGE"] = per_change
            result = subprocess.run(["bash", "-c", f"set -euo pipefail\n{block}\necho single=$single_build"],
                                    cwd=repo, env=environment, capture_output=True, text=True, check=True)
            return result.stdout.strip().splitlines()[-1]

    def test_decision_block_builds_once_only_for_unrelated_pull_requests(self) -> None:
        self.assertEqual(self.decide("pull_request", "docs/a.md"), "single=true")
        self.assertEqual(self.decide("pull_request", "cmake/VellumSkiaDawn.cmake"), "single=false")

    def test_decider_output_cannot_override_failure(self) -> None:
        for ending in ("raise SystemExit(1)",
                       "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"):
            for event in ("pull_request", "merge_group"):
                with self.subTest(ending=ending, event=event):
                    source = 'print("not-required", flush=True)\n' + ending + '\n'
                    self.assertEqual(self.decide(event, "docs/a.md", origin_main="HEAD^",
                                                 decider_source=source), "single=false")
        self.assertEqual(self.decide("pull_request", "docs/a.md",
                                    decider_source='print("not-required")\n'), "single=true")

    def test_decision_block_fails_closed(self) -> None:
        # Every one of these must build twice even though the diff is harmless.
        self.assertEqual(self.decide("pull_request", "docs/a.md", base_has_decider=False), "single=false")
        self.assertEqual(self.decide("merge_group", "docs/a.md"), "single=false")  # no origin/main
        # main's tip that is not strictly below the queue commit is no base.
        self.assertEqual(self.decide("merge_group", "docs/a.md", origin_main="HEAD"), "single=false")
        for event in ("push", "schedule", "workflow_dispatch"):
            with self.subTest(event=event):
                self.assertEqual(self.decide(event, "docs/a.md"), "single=false")
        # Control: the same harmless diff with a base builds once on a queue run.
        self.assertEqual(self.decide("merge_group", "docs/a.md", origin_main="HEAD^"), "single=true")


    def test_proposals_build_once_unless_per_change_is_on(self) -> None:
        # Unset, empty or any other value: a pull request or queue run builds
        # once whatever it changes, with or without a base or a decider.
        for per_change in (None, "", "off", "ON", "true"):
            for event in ("pull_request", "merge_group"):
                with self.subTest(per_change=per_change, event=event):
                    self.assertEqual(self.decide(event, "cmake/VellumSkiaDawn.cmake",
                                                 per_change=per_change), "single=true")
                    self.assertEqual(self.decide(event, "docs/a.md", base_has_decider=False,
                                                 per_change=per_change), "single=true")
        # Control: `on` brings the double build back for the same change.
        self.assertEqual(self.decide("pull_request", "cmake/VellumSkiaDawn.cmake"), "single=false")
        self.assertEqual(self.decide("merge_group", "cmake/VellumSkiaDawn.cmake",
                                     origin_main="HEAD^"), "single=false")

    def test_backstop_events_build_twice_whatever_the_variable(self) -> None:
        for per_change in (None, "on", "off"):
            for event in ("push", "schedule", "workflow_dispatch"):
                with self.subTest(per_change=per_change, event=event):
                    self.assertEqual(self.decide(event, "docs/a.md", per_change=per_change),
                                     "single=false")

    def test_a_queue_entry_behind_a_code_entry_is_judged_against_main(self) -> None:
        # The entry ahead changes SDK build input and has not landed; this entry
        # changes only documentation. Judged against its parent group it would
        # build once, so the entry ahead would land on one build.
        self.assertEqual(self.decide("merge_group", "docs/a.md", origin_main="HEAD~2",
                                     ahead="cmake/VellumSkiaDawn.cmake", stale_event_base=True),
                         "single=false")
        # Control: once the entry ahead is main's tip, the same commit builds once.
        self.assertEqual(self.decide("merge_group", "docs/a.md", origin_main="HEAD^",
                                     ahead="cmake/VellumSkiaDawn.cmake", stale_event_base=True),
                         "single=true")


if __name__ == "__main__":
    unittest.main()
