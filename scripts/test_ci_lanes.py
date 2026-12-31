#!/usr/bin/env python3
"""Every test file runs somewhere, and the workflows run the manifest's lanes."""

from __future__ import annotations

import fnmatch
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import run_ci_lane as lanes  # noqa: E402
import check_release_policy as policy  # noqa: E402

# Each workflow step that runs a lane, by the lane it runs.
LANE_WORKFLOWS = {
    "release-policy": ".github/workflows/release-policy.yml",
    "release-source": ".github/workflows/gpu-macos.yml",
    "product-quality": ".github/workflows/product-quality.yml",
}


# The Linux checks that are required on main and run on pull_request and
# merge_group. This mirrors the repository's branch protection, which a test
# cannot read, so a change to that list is a change to this one.
REQUIRED_LINUX_CHECKS = {
    "product-quality": ".github/workflows/product-quality.yml",
    "provenance-verify": ".github/workflows/provenance.yml",
    "forbidden-deps": ".github/workflows/provenance.yml",
}


def workflow_document(text: str) -> dict:
    """Use the release policy's strict YAML subset, including shell defaults.

    Its node validation rejects aliases, duplicate and non-plain keys before
    loading strings. Both callers run in the pinned release-policy environment.
    """
    policy.parse_workflow(text)
    return policy.yaml.load(text, Loader=policy.yaml.BaseLoader)


def workflow_events(text: str) -> dict:
    return workflow_document(text).get("on", {})


def job_block(text: str, job: str) -> dict | None:
    return workflow_document(text)["jobs"].get(job)


LINUX_RUNNER = "${{ fromJSON(vars.VELLUM_LINUX_RUNS_ON_JSON || '[\"ubuntu-latest\"]') }}"
# Coverage only supports literal Python script invocations. Shell setup, command
# substitutions, environment assignments and other interpreters need a separate
# step so they cannot disable or bypass the covering command.
PYTHON_SCRIPT = re.compile(r"python3(?: -I)? [A-Za-z0-9_./-]+\.py(?: [A-Za-z0-9_./=-]+)*")


def runs_command(step: dict, arguments: list[str], isolated: bool = True) -> bool:
    run = step.get("run")
    if (not isinstance(run, str) or "${{" in run
            or step.get("shell", "bash") != "bash"):
        return False
    if "working-directory" in step:
        return False
    wanted = ["python3", *(["-I"] if isolated else []), *arguments]
    found = False
    for line in run.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if PYTHON_SCRIPT.fullmatch(line) is None:
            return False
        if not found:
            if shlex.split(line) != wanted:
                return False
            found = True
    return found


def failure_suppressed(value: str) -> bool:
    return value.lower() != "false"


# A push to main may report the merge_group run of the same commit instead of
# repeating it (scripts/select_merge_group_run.py). The reuse step runs only on
# a push to main, so on the events a `linux_covered` claim may name
# (pull_request, merge_group) its output is empty and a step gated on
# SKIP_WHEN_REUSED always runs. Matched exactly, like the judge step: it writes
# only GITHUB_OUTPUT, never the source or GITHUB_ENV.
REUSE_STEP_IF = "github.event_name == 'push' && github.ref == 'refs/heads/main'"
SKIP_WHEN_REUSED = "steps.reuse.outputs.run_id == ''"
REUSE_STEP_RUNS = {
    "product-quality": (
        "set -uo pipefail\n"
        "if run_id=\"$(python3 -I scripts/select_merge_group_run.py \\\n"
        "    --repository \"$GITHUB_REPOSITORY\" --sha \"$GITHUB_SHA\" \\\n"
        "    --workflow product-quality.yml --job product-quality \\\n"
        "    --step \"Set up Node.js\" \\\n"
        "    --step \"Verify CLI, installer, artifact, and agent contracts\" \\\n"
        "    --step \"Run source-only mirror tests\" \\\n"
        "    --step \"Fetch the pinned CHOC checkout for mirror parser tests\" \\\n"
        "    --step \"Run the real CHOC JSON parser bounds regression\" \\\n"
        "    --step \"Test Chromium capture modules\" \\\n"
        "    --step \"Verify DesignIR and UI packages\" \\\n"
        "    --step \"Upload product-contract evidence\" \\\n"
        "    --summary \"${GITHUB_STEP_SUMMARY:-/dev/null}\")\" && [[ \"$run_id\" =~ ^[1-9][0-9]*$ ]]; then\n"
        "  echo \"::notice::product-quality passed on this commit in merge-queue run "
        "$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$run_id\"\n"
        "  echo \"run_id=$run_id\" >> \"$GITHUB_OUTPUT\"\n"
        "else\n"
        "  echo \"::notice::no reusable merge-queue run; running product-quality in full\"\n"
        "fi\n"
    ),
}


def is_reuse_step(step: dict, job: str | None) -> bool:
    return (job in REUSE_STEP_RUNS
            and set(step) == {"name", "id", "if", "env", "run"}
            and step["name"] == "Reuse the merge-queue run of this exact commit"
            and step["id"] == "reuse"
            and step["if"] == REUSE_STEP_IF
            and step["env"] == {"GH_TOKEN": "${{ github.token }}"}
            and step["run"] == REUSE_STEP_RUNS[job])


def unconditional_step(block: dict, arguments: list[str], isolated: bool = True,
                       job: str | None = None) -> dict | None:
    reuse_seen = False
    for step in block.get("steps", []):
        if is_reuse_step(step, job):
            reuse_seen = True
            continue
        condition = step.get("if")
        if ((condition is None or (reuse_seen and condition == SKIP_WHEN_REUSED))
                and not failure_suppressed(step.get("continue-on-error", "false"))
                and runs_command(step, arguments, isolated)):
            return step
    return None


def job_skip_problem(block: dict) -> str | None:
    suppression = block.get("continue-on-error", "false")
    if failure_suppressed(suppression):
        return f"continue-on-error: {suppression}"
    condition = block.get("if")
    if condition is not None and condition != "${{ !cancelled() }}":
        return f"conditional: {condition}"
    if "needs" in block and condition is None:
        return "it needs another job and has no `if: ${{ !cancelled() }}`, so a skipped prerequisite skips it"
    if any(key in block for key in ("strategy", "container", "services", "uses")):
        return "unsupported job execution settings"
    return None


CHECKOUT_ACTION = "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"


SETUP_NODE_ACTION = "actions/setup-node@820762786026740c76f36085b0efc47a31fe5020"
COVERAGE_ENV = {
    "VELLUM_UNLISTED_TEST_POLICY": "${{ github.event_name == 'pull_request' && 'fail' || 'gpu' }}",
    "VELLUM_TARGET_SHA": "${{ github.sha }}",
    "VELLUM_GIT_BASE": "${{ github.event.pull_request.base.sha || github.event.before }}",
}
# The one shell step allowed before the covering command: a queue entry is
# judged against main's tip, so the step sets VELLUM_GIT_BASE from it (see
# .github/workflows/provenance.yml). Matched exactly; any other shell step is
# still unsupported because it could rewrite source or the execution settings.
JUDGE_STEP_NAME = "Judge a queue entry against main's tip"
JUDGE_STEP_RUN = (
    "set -euo pipefail\n"
    "base=\"$(git rev-parse -q --verify 'refs/remotes/origin/main^{commit}')\"\n"
    "[ \"$base\" != \"$(git rev-parse 'HEAD^{commit}')\" ]\n"
    "git merge-base --is-ancestor \"$base\" HEAD\n"
    "echo \"VELLUM_GIT_BASE=$base\" >> \"$GITHUB_ENV\"\n"
)


def is_judge_step(step: dict) -> bool:
    return (set(step) == {"name", "if", "run"}
            and step["name"] == JUDGE_STEP_NAME
            and step["if"] == "github.event_name == 'merge_group'"
            and step["run"] == JUDGE_STEP_RUN)


def coverage_environment_problem(scope: dict) -> bool:
    environment = scope.get("env", {})
    return (not isinstance(environment, dict)
            or any(key not in COVERAGE_ENV or value != COVERAGE_ENV[key]
                   for key, value in environment.items()))


def is_checkout_retry(first: dict, second: dict) -> bool:
    step_id = first.get("id", "")
    return (
        re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", step_id) is not None
        and set(first) <= {"name", "id", "timeout-minutes", "continue-on-error", "uses", "with"}
        and first.get("continue-on-error") == "true"
        and set(second) <= {"name", "if", "timeout-minutes", "uses", "with"}
        and second.get("if") == f"steps.{step_id}.outcome == 'failure'"
        and second.get("uses") == first["uses"]
        and second.get("with", {}) == first.get("with", {})
    )


def checkout_problem(block: dict, covering_step: dict, job: str | None = None) -> str | None:
    """Prove the prefix cannot replace the event checkout or bypass the command.

    Only pinned checkout and Node setup actions may precede the test. Shell
    commands and other actions can mutate source or write execution settings
    through GITHUB_ENV, so their effects cannot establish coverage here.
    """
    source_seen = False
    steps = iter(block.get("steps", []))
    for step in steps:
        if source_seen and step is not covering_step and is_reuse_step(step, job):
            continue
        if coverage_environment_problem(step):
            return "unsupported coverage execution environment"
        if step is covering_step:
            break
        if source_seen and is_judge_step(step):
            continue
        if source_seen and step == {
            "name": "Merge current main into the pull request head",
            "if": "github.event_name == 'pull_request'",
            "run": "git fetch --no-tags origin main\ngit -c user.name=vellum-ci -c user.email=vellum-ci@users.noreply.github.com merge --no-commit --no-ff origin/main\n",
        }:
            continue
        uses = step.get("uses", "")
        inputs = step.get("with", {})
        if uses == SETUP_NODE_ACTION:
            if set(inputs) - {"node-version", "cache", "cache-dependency-path"}:
                return "unsupported Node setup before covering command"
            if inputs.get("node-version") != "20" or inputs.get("cache", "npm") != "npm":
                return "unsupported Node setup before covering command"
            continue
        if uses != CHECKOUT_ACTION:
            return "unsupported step before covering command; event checkout is not proved"
        if inputs.get("path", ".") != ".":
            return "checkout must use the expected workspace"
        if "if" in step or failure_suppressed(step.get("continue-on-error", "false")):
            if not is_checkout_retry(step, next(steps, {})):
                return "source checkout can be skipped or fail without failing the job"
        if set(inputs) - {"fetch-depth", "persist-credentials", "ref", "repository", "path", "clean"}:
            return "unsupported source checkout inputs"
        if inputs.get("ref", "${{ github.sha }}") != "${{ github.sha }}":
            return "source checkout must use the event commit"
        if inputs.get("repository", "${{ github.repository }}") != "${{ github.repository }}":
            return "source checkout must use the event repository"
        if inputs.get("clean", "true") != "true":
            return "source checkout must clean the workspace"
        source_seen = True
    if not source_seen:
        return "no unconditional event checkout before the covering command"
    return None


def linux_claim_problems(manifest: dict, root: Path = ROOT) -> list[str]:
    """Every `linux_covered` claim must be backed by a required Linux check.

    An entry the Mac lane skips on an event is only skipped because a required
    Linux check runs the same test on that event, unconditionally. Returns one
    line per claim that is not provably backed; empty means every claim holds.
    """
    problems: list[str] = []
    documents: dict[str, dict | str] = {}
    for lane_name, entries in manifest["lanes"].items():
        for entry in entries:
            try:
                claim = lanes.linux_covered(entry)
            except lanes.LaneError as error:
                problems.append(f"{lane_name}: {error}")
                continue
            if claim is None:
                continue
            label = f"{lane_name}: {json.dumps(entry, sort_keys=True)}"
            isolated = True
            if "lane" in claim:
                backing_lane = claim["lane"]
                workflow = LANE_WORKFLOWS.get(backing_lane)
                if backing_lane == lane_name or workflow is None:
                    problems.append(f"{label}: `{backing_lane}` is not a different workflow lane")
                    continue
                twin = {k: v for k, v in entry.items() if k != "linux_covered"}
                runs = [other for other in manifest["lanes"].get(backing_lane, [])
                        if {k: v for k, v in other.items() if k != "linux_covered"} == twin]
                if not runs:
                    problems.append(f"{label}: lane `{backing_lane}` has no identical entry")
                elif any(skip in other.get("linux_covered", {}).get("events", [])
                         for other in runs for skip in claim["events"]):
                    problems.append(f"{label}: the covering entry is itself skipped on a claimed event")
                job, needle = backing_lane, f"scripts/run_ci_lane.py --lane {backing_lane}"
                arguments = ["scripts/run_ci_lane.py", "--lane", backing_lane]
            else:
                workflow, job = claim["workflow"], claim["job"]
                needle = entry.get("script", "")
                arguments = [needle]
                # Arguments can expand environment variables in the lane runner.
                # Workflow claims support only the bare script, with exact isolation.
                if entry.get("args"):
                    problems.append(f"{label}: workflow claims do not support arguments")
                    continue
                isolated = entry.get("isolated", False)
                if not needle:
                    problems.append(f"{label}: a workflow claim needs a `script` entry")
                    continue
            if job not in REQUIRED_LINUX_CHECKS:
                problems.append(f"{label}: job `{job}` is not a required Linux check")
            if REQUIRED_LINUX_CHECKS.get(job) != workflow:
                problems.append(f"{label}: not a registered workflow/job pair: {workflow}, {job}")
                continue
            if workflow not in documents:
                try:
                    path = root / workflow
                    if any(parent.is_symlink() for parent in (path, path.parent, path.parent.parent)):
                        raise OSError("registered workflow must not use a symlink")
                    documents[workflow] = workflow_document(path.read_text(encoding="utf-8"))
                except (OSError, policy.PolicyError) as error:
                    documents[workflow] = str(error)
            document = documents[workflow]
            if isinstance(document, str):
                problems.append(f"{label}: {workflow}: {document}")
                continue
            events = document.get("on", {})
            for event in claim["events"]:
                if not isinstance(events, dict) or event not in events:
                    problems.append(f"{label}: {workflow} does not run on {event}")
                elif event == "pull_request" and events[event] not in (None, "", {}):
                    problems.append(f"{label}: {workflow} filters pull_request runs")
                elif event == "merge_group" and events[event] not in (None, "", {}, {"branches": ["main"]}):
                    problems.append(f"{label}: {workflow} filters merge_group runs")
            block = document["jobs"].get(job)
            if block is None:
                problems.append(f"{label}: {workflow} has no job `{job}`")
                continue
            if block.get("name") != job:
                problems.append(f"{label}: job `{job}` does not report as `{job}`")
            if block.get("runs-on") != LINUX_RUNNER:
                problems.append(f"{label}: job `{job}` does not run on a Linux runner")
            skip = job_skip_problem(block)
            if skip:
                problems.append(f"{label}: job `{job}` can pass without running the test: {skip}")
            for scope in (document, block):
                if coverage_environment_problem(scope):
                    problems.append(f"{label}: unsupported coverage execution environment")
                if "working-directory" in scope.get("defaults", {}).get("run", {}):
                    problems.append(f"{label}: unsupported default working-directory")
            covering_step = unconditional_step(block, arguments, isolated, job)
            if covering_step is None:
                problems.append(f"{label}: job `{job}` has no unconditional step running `{needle}`")
            else:
                checkout = checkout_problem(block, covering_step, job)
                if checkout:
                    problems.append(f"{label}: job `{job}`: {checkout}")
    return problems


def tracked_tests() -> list[str]:
    listed = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z"], check=True, capture_output=True
    ).stdout.decode("utf-8").split("\0")
    return sorted(
        path for path in listed
        if path and not path.startswith("mirror/")
        and fnmatch.fnmatch(PurePosixPath(path).name, "test_*.py")
    )


def covered_by(entry: dict, path: str) -> bool:
    if "script" in entry:
        return entry["script"] == path
    if "module" in entry:
        return entry["module"] == path.removesuffix(".py").replace("/", ".")
    parent = str(PurePosixPath(path).parent)
    return parent == entry["discover"].rstrip("/") and fnmatch.fnmatch(
        PurePosixPath(path).name, entry["pattern"]
    )


def uncovered(manifest: dict, tests: list[str]) -> list[str]:
    entries = [entry for lane in manifest["lanes"].values() for entry in lane]
    return [
        path for path in tests
        if path not in manifest["elsewhere"]
        and not any(covered_by(entry, path) for entry in entries)
    ]


class CiLaneTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manifest = lanes.load()

    def test_every_tracked_test_file_is_run_somewhere(self) -> None:
        tests = tracked_tests()
        self.assertIn("scripts/test_ci_lanes.py", tests)  # control: the listing sees tests
        self.assertEqual(uncovered(self.manifest, tests), [])

    def test_an_unlisted_test_is_reported(self) -> None:
        # Negative control: removing one script entry makes its file uncovered.
        manifest = json.loads(json.dumps(self.manifest))
        policy = manifest["lanes"]["release-policy"]
        policy[:] = [e for e in policy if e.get("script") != "scripts/test_verify_release_tag_ruleset.py"]
        self.assertEqual(uncovered(manifest, tracked_tests()), ["scripts/test_verify_release_tag_ruleset.py"])

    def test_release_path_tests_run_in_release_policy(self) -> None:
        scripts = {e.get("script") for e in self.manifest["lanes"]["release-policy"]}
        for path in ("scripts/test_verify_release_tag_ruleset.py",
                     "scripts/test_sdk_release_draft_lookup.py",
                     "scripts/test_release_dry_run.py",
                     "scripts/test_release_path_review.py",
                     "scripts/test_collect_release_tag_rulesets.py",
                     "tools/provenance/test_mint_github_app_jwt.py",
                     "scripts/test_retired_release_tags.py"):
            self.assertIn(path, scripts)

    def test_every_entry_names_a_real_target(self) -> None:
        for name, entries in self.manifest["lanes"].items():
            for entry in entries:
                with self.subTest(lane=name, entry=entry):
                    lanes.command(entry)
                    target = entry.get("script") or entry.get("discover")
                    if target is None:
                        target = entry["module"].replace(".", "/") + ".py"
                    self.assertTrue((ROOT / target).exists(), target)

    def test_elsewhere_names_a_runner_that_mentions_the_file(self) -> None:
        for path, where in self.manifest["elsewhere"].items():
            with self.subTest(path=path):
                kind, _, runner = where.partition(":")
                self.assertIn(kind, ("workflow", "cmake"))
                runner_path = ROOT / (f".github/workflows/{runner}" if kind == "workflow" else runner)
                text = runner_path.read_text(encoding="utf-8")
                self.assertTrue(path in text or PurePosixPath(path).name in text, where)

    def test_android_gpu_surface_is_run_by_android_workflow(self) -> None:
        text = (ROOT / ".github/workflows/android.yml").read_text(encoding="utf-8")
        self.assertIn("tools/android/test_android_gpu_surface.cmake", text)

    def test_each_lane_workflow_calls_the_runner_and_lists_no_tests(self) -> None:
        self.assertEqual(set(LANE_WORKFLOWS), set(self.manifest["lanes"]))
        for lane, workflow in LANE_WORKFLOWS.items():
            with self.subTest(lane=lane):
                text = (ROOT / workflow).read_text(encoding="utf-8")
                self.assertIn(f"scripts/run_ci_lane.py --lane {lane}", text)
                # A hand-written test command beside the runner is the drift
                # this manifest replaces.
                for entry in self.manifest["lanes"][lane]:
                    if "script" in entry and PurePosixPath(entry["script"]).name.startswith("test_"):
                        self.assertNotIn(f" {entry['script']}", text, entry["script"])

    def test_every_linux_covered_claim_is_backed_by_a_required_linux_check(self) -> None:
        claims = [(name, entry) for name, lane in self.manifest["lanes"].items()
                  for entry in lane if "linux_covered" in entry]
        self.assertGreaterEqual(len(claims), 29)  # control: the claims are being read
        self.assertEqual(linux_claim_problems(self.manifest), [])

    def test_mac_only_entries_are_never_skipped(self) -> None:
        # CLI discovery includes native macOS toolchain tests. Keep that suite,
        # the mirror toolchain and iOS tests on macOS on every event.
        for entry in self.manifest["lanes"]["release-source"]:
            if (entry.get("discover") in ("cli/tests", "tools/mirror")
                    or "metal_ios" in entry.get("script", "")
                    or entry.get("script", "").startswith("scripts/test_select_exact_provenance")):
                self.assertNotIn("linux_covered", entry, entry)
                for event in ("pull_request", "merge_group"):
                    self.assertFalse(lanes.skipped_on(entry, event), entry)

    def test_a_claim_with_its_linux_twin_removed_is_reported(self) -> None:
        # Negative control: drop one covered entry from product-quality only.
        manifest = json.loads(json.dumps(self.manifest))
        quality = manifest["lanes"]["product-quality"]
        quality[:] = [e for e in quality if e.get("script") != "scripts/test_docs_sync.py"]
        problems = linux_claim_problems(manifest)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("scripts/test_docs_sync.py", problems[0])
        self.assertIn("has no identical entry", problems[0])

    def test_an_entry_removed_from_both_lanes_is_reported(self) -> None:
        # Negative control: a test dropped from the Mac lane AND the Linux lane
        # runs nowhere, and the coverage test names the file.
        manifest = json.loads(json.dumps(self.manifest))
        for lane in ("release-source", "product-quality"):
            entries = manifest["lanes"][lane]
            entries[:] = [e for e in entries if e.get("script") != "scripts/test_docs_sync.py"]
        self.assertEqual(linux_claim_problems(manifest), [])
        self.assertEqual(uncovered(manifest, tracked_tests()), ["scripts/test_docs_sync.py"])

    def test_a_workflow_claim_fails_when_the_linux_step_is_gone_or_conditional(self) -> None:
        manifest = json.loads(json.dumps(self.manifest))
        workflow = ".github/workflows/provenance.yml"
        text = (ROOT / workflow).read_text(encoding="utf-8")
        job = job_block(text, "provenance-verify")
        self.assertIsNotNone(job)  # control: the parser finds the job
        needle = "tools/provenance/test_verify_extraction.py"
        self.assertIsNotNone(unconditional_step(job, [needle]))  # control: and the step
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / ".github/workflows").mkdir(parents=True)
            for broken in (text.replace(needle, "tools/provenance/other.py"),
                           text.replace("      - name: Test extraction and active-source quarantine\n",
                                        "      - name: Test extraction and active-source quarantine\n"
                                        "        if: false\n")):
                (root / workflow).write_text(broken, encoding="utf-8")
                problems = linux_claim_problems(manifest, root)
                self.assertTrue(any("no unconditional step" in p and needle in p for p in problems), problems)

    def claim_problems_after(self, workflow: str, transform) -> list[str]:
        """linux_claim_problems over copies of the claim workflows, one of them transformed."""
        manifest = json.loads(json.dumps(self.manifest))
        names = set(LANE_WORKFLOWS.values()) | {".github/workflows/provenance.yml"}
        self.assertIn(workflow, names)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in names:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                text = (ROOT / name).read_text(encoding="utf-8")
                (root / name).write_text(transform(text) if name == workflow else text, encoding="utf-8")
            return linux_claim_problems(manifest, root)

    def test_claim_requires_the_registered_workflow_job_pair(self) -> None:
        self.assertEqual(linux_claim_problems(self.manifest), [])
        source = ".github/workflows/provenance.yml"
        for destination in ("docs/coverage.yml", ".github/workflows/unused.yml",
                            ".github/workflows/nested/provenance.yml"):
            with self.subTest(destination=destination), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                names = set(LANE_WORKFLOWS.values()) | {source, destination}
                for name in names:
                    path = root / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text((ROOT / (source if name == destination else name)).read_text())
                manifest = json.loads(json.dumps(self.manifest))
                entry = next(e for e in manifest["lanes"]["release-source"]
                             if "workflow" in e.get("linux_covered", {}))
                entry["linux_covered"]["workflow"] = destination
                self.assertTrue(any("registered workflow/job" in p
                                    for p in linux_claim_problems(manifest, root)))

    def test_registered_workflow_must_not_be_a_symlink(self) -> None:
        workflow = ".github/workflows/provenance.yml"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in set(LANE_WORKFLOWS.values()) | {workflow}:
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text((ROOT / name).read_text())
            self.assertEqual(linux_claim_problems(self.manifest, root), [])
            source = root / "unscheduled.yml"
            (root / workflow).rename(source)
            (root / workflow).symlink_to(source)
            self.assertTrue(any("symlink" in p for p in linux_claim_problems(self.manifest, root)))

    def test_covering_checkout_uses_the_event_tree(self) -> None:
        for workflow in (LANE_WORKFLOWS["product-quality"], ".github/workflows/provenance.yml"):
            def check(transform):
                def targeted(text):
                    if workflow.endswith("provenance.yml"):
                        prefix, job = text.split("  provenance-verify:\n", 1)
                        return prefix + "  provenance-verify:\n" + transform(job)
                    return transform(text)
                return self.claim_problems_after(workflow, targeted)

            self.assertEqual(check(lambda t: t), [])
            for option in ("ref: main", "ref: ${{ github.event.pull_request.head.sha }}",
                           "repository: other/repo", "path: other", "path: scripts",
                           "sparse-checkout: scripts", "clean: false"):
                with self.subTest(workflow=workflow, option=option):
                    problems = check(lambda t: t.replace(
                        "          fetch-depth: 0", "          " + option + "\n          fetch-depth: 0", 1))
                    self.assertTrue(any("checkout" in p for p in problems), problems)
            for transform in (
                    lambda t: t.replace("        uses: actions/checkout@", "        if: false\n        uses: actions/checkout@", 1),
                    lambda t: t.replace("        uses: actions/checkout@", "        continue-on-error: true\n        uses: actions/checkout@", 1),
                    lambda t: t.replace("actions/checkout@", "other/checkout@", 1)):
                with self.subTest(workflow=workflow, transform=transform):
                    self.assertTrue(check(transform))
            self.assertEqual(check(lambda t: t.replace(
                "          fetch-depth: 0", "          ref: ${{ github.sha }}\n          fetch-depth: 0",
                2 if workflow.endswith("provenance.yml") else 1)), [])
            merge = (
                "      - name: Merge current main into the pull request head\n"
                "        if: github.event_name == 'pull_request'\n"
                "        run: |\n"
                "          git fetch --no-tags origin main\n"
                "          git -c user.name=vellum-ci -c user.email=vellum-ci@users.noreply.github.com merge --no-commit --no-ff origin/main\n"
            )
            self.assertEqual(check(lambda t: t.replace(
                "      - name: Set up Node.js\n", merge + "      - name: Set up Node.js\n", 1)), [])

    def test_covering_checkout_retry_must_repeat_the_failed_checkout(self) -> None:
        workflow = ".github/workflows/provenance.yml"
        original = (ROOT / workflow).read_text(encoding="utf-8")
        job_start = original.index("\n  provenance-verify:\n")
        retry_start = original.index("      - name: Check out full preserved history, second try\n", job_start)
        retry_end = original.index("\n      - name: ", retry_start + 1)
        retry = original[retry_start:retry_end]
        condition = "        if: steps.source-checkout.outcome == 'failure'\n"
        self.assertEqual(self.claim_problems_after(workflow, lambda text: text), [])
        for label, replacement in (
            ("different inputs", retry.replace("fetch-depth: 0", "fetch-depth: 1")),
            ("different action commit", retry.replace(CHECKOUT_ACTION, "actions/checkout@" + "a" * 40)),
            ("ignored failure", retry.replace(condition, condition + "        continue-on-error: true\n")),
            ("different condition", retry.replace(condition, "        if: steps.other.outcome == 'failure'\n")),
            ("missing condition", retry.replace(condition, "")),
            ("missing second try", ""),
            ("intervening step", "      - uses: " + SETUP_NODE_ACTION + "\n"
             "        with:\n          node-version: 20\n\n" + retry),
        ):
            with self.subTest(label=label):
                self.assertNotEqual(retry, replacement)
                problems = self.claim_problems_after(
                    workflow, lambda text: text[:retry_start] + replacement + text[retry_end:])
                self.assertTrue(any("source checkout can be skipped or fail" in p for p in problems), problems)

    def test_source_mutation_before_coverage_is_rejected(self) -> None:
        quality = LANE_WORKFLOWS["product-quality"]
        anchor = "      - name: Verify CLI, installer, artifact, and agent contracts\n"
        for command in ("git checkout main", "git reset --hard HEAD^", "git apply change.patch",
                        "echo BASH_ENV=skip.sh >> $GITHUB_ENV"):
            with self.subTest(command=command):
                self.assertTrue(self.claim_problems_after(quality, lambda text: text.replace(
                    anchor, "      - run: " + command + "\n" + anchor)))
        self.assertTrue(self.claim_problems_after(quality, lambda text: text.replace(
            anchor, "      - uses: other/mutate-source@v1\n" + anchor)))
        command = "python3 -I scripts/run_ci_lane.py --lane product-quality"
        for prefix in ("python3 scripts/prepare.py", "python3 -I scripts/reset_source.py"):
            with self.subTest(prefix=prefix):
                self.assertTrue(self.claim_problems_after(quality, lambda text: text.replace(
                    command, prefix + "\n          " + command)))

    def test_execution_environment_cannot_bypass_coverage(self) -> None:
        quality = LANE_WORKFLOWS["product-quality"]
        anchor = "      - name: Verify CLI, installer, artifact, and agent contracts\n"
        for key in ("BASH_ENV", "ENV", "PATH", "PYTHONHOME", "SHELLOPTS", "LD_PRELOAD"):
            for transform in (
                    lambda t: t.replace(anchor, anchor + f"        env:\n          {key}: skip.sh\n"),
                    lambda t: t.replace("    steps:\n", f"    env:\n      {key}: skip.sh\n    steps:\n"),
                    lambda t: t.replace("env:\n", f"env:\n  {key}: skip.sh\n", 1)):
                with self.subTest(key=key, transform=transform):
                    problems = self.claim_problems_after(quality, transform)
                    self.assertTrue(any("execution environment" in p for p in problems), problems)

    def test_release_events_cannot_be_exempted(self) -> None:
        for event in ("push", "release", "workflow_dispatch", "pull_request_target"):
            for events in ([event], ["pull_request", event]):
                entry = {"script": "x.py", "linux_covered": {"events": events, "lane": "product-quality"}}
                with self.subTest(events=events), self.assertRaises(lanes.LaneError):
                    lanes.skipped_on(entry, event)
                manifest = json.loads(json.dumps(self.manifest))
                claimed = next(e for e in manifest["lanes"]["release-source"] if "linux_covered" in e)
                claimed["linux_covered"]["events"] = events
                with self.subTest(validator_events=events):
                    self.assertTrue(any("only pull_request and merge_group" in p
                                        for p in linux_claim_problems(manifest)))

    def test_a_covering_step_must_execute_the_command(self) -> None:
        quality = LANE_WORKFLOWS["product-quality"]
        command = "python3 -I scripts/run_ci_lane.py --lane product-quality"
        original = (ROOT / quality).read_text(encoding="utf-8")
        self.assertIn(command, original)  # control: the real command is what is replaced
        self.assertEqual(self.claim_problems_after(quality, lambda text: text), [])  # control: it passes
        for label, replacement in (
                ("echo only", f'echo "{command}"'),
                ("echo of the words", f"echo {command}"),
                ("comment only", f"# {command}"),
                ("expression in a comment", "# ${{ github.event.pull_request.body }}\n          " + command),
                ("expression after the command", command + "\n          # ${{ github.event.pull_request.body }}"),
                ("ignored failure", f"{command} || true"),
                ("followed by a list", f"{command}; true"),
                ("piped", f"{command} | cat"),
                ("skipped by an early exit", f"exit 0\n          {command}"),
                ("errors switched off", f"set +e\n          {command}"),
                ("another lane", "python3 -I scripts/run_ci_lane.py --lane release-policy"),
                ("extra argument", f"{command} --event push")):
            with self.subTest(label):
                problems = self.claim_problems_after(quality, lambda text: text.replace(command, replacement))
                self.assertTrue(any("no unconditional step" in p for p in problems), problems)
        # A step whose name carries the command, running something else, is not a match.
        named = original.replace(
            "      - name: Verify CLI, installer, artifact, and agent contracts\n"
            f"        if: {SKIP_WHEN_REUSED}\n        run: |\n"
            f"          {command}\n",
            f"      - name: {command}\n        if: {SKIP_WHEN_REUSED}\n        run: |\n          echo skipped\n")
        self.assertNotEqual(named, original)
        problems = self.claim_problems_after(quality, lambda text: named)
        self.assertTrue(any("no unconditional step" in p for p in problems), problems)

    def test_only_the_exact_push_only_reuse_step_may_skip_the_covering_step(self) -> None:
        quality = LANE_WORKFLOWS["product-quality"]
        self.assertEqual(self.claim_problems_after(quality, lambda text: text), [])
        reuse_if = f"        if: {REUSE_STEP_IF}\n"
        for label, transform in (
                ("reuse step on every event", lambda t: t.replace(reuse_if, "", 1)),
                ("reuse step on pull requests",
                 lambda t: t.replace(reuse_if, "        if: github.event_name == 'pull_request'\n", 1)),
                ("reuse step writes GITHUB_ENV",
                 lambda t: t.replace('>> "$GITHUB_OUTPUT"', '>> "$GITHUB_ENV"', 1)),
                ("reuse step renamed", lambda t: t.replace(
                    "      - name: Reuse the merge-queue run of this exact commit\n",
                    "      - name: Reuse a run\n", 1)),
                ("another skip condition", lambda t: t.replace(
                    f"        if: {SKIP_WHEN_REUSED}\n        run: |\n          python3 -I scripts/run_ci_lane.py",
                    "        if: github.event_name != 'merge_group'\n        run: |\n"
                    "          python3 -I scripts/run_ci_lane.py", 1))):
            with self.subTest(label):
                problems = self.claim_problems_after(quality, transform)
                self.assertTrue(problems, label)

    def test_a_covering_step_or_job_may_not_ignore_failure(self) -> None:
        quality = LANE_WORKFLOWS["product-quality"]
        step = "      - name: Verify CLI, installer, artifact, and agent contracts\n"
        for label, transform, expected in (
                ("step continue-on-error", lambda t: t.replace(step, step + "        continue-on-error: true\n"),
                 "no unconditional step"),
                ("step continue-on-error expression",
                 lambda t: t.replace(step, step + "        continue-on-error: ${{ github.event_name == 'push' }}\n"),
                 "no unconditional step"),
                ("job continue-on-error",
                 lambda t: t.replace("    name: product-quality\n", "    name: product-quality\n    continue-on-error: true\n"),
                 "continue-on-error"),
                ("custom shell", lambda t: t.replace(step, step + "        shell: true {0}\n"),
                 "no unconditional step")):
            with self.subTest(label):
                problems = self.claim_problems_after(quality, transform)
                self.assertTrue(any(expected in p or "unsupported construct" in p for p in problems), problems)
        # Control: an explicit literal false is what the workflow means by "fails the job".
        self.assertEqual(self.claim_problems_after(
            quality, lambda t: t.replace(step, step + "        continue-on-error: false\n")), [])

    def test_a_job_that_needs_another_job_must_not_inherit_its_skip(self) -> None:
        provenance = ".github/workflows/provenance.yml"
        needs = "    needs: observatory-verify\n    if: ${{ !cancelled() }}\n"
        text = (ROOT / provenance).read_text(encoding="utf-8")
        self.assertIn(needs, text)  # control: the real job names its status condition
        self.assertEqual(self.claim_problems_after(provenance, lambda t: t), [])
        problems = self.claim_problems_after(provenance, lambda t: t.replace(needs, "    needs: observatory-verify\n"))
        self.assertTrue(any("a skipped prerequisite skips it" in p for p in problems), problems)
        problems = self.claim_problems_after(
            provenance, lambda t: t.replace(needs, "    needs: observatory-verify\n    if: ${{ success() }}\n"))
        self.assertTrue(any("conditional" in p for p in problems), problems)

    def test_unreachable_covering_commands_are_rejected(self) -> None:
        quality = LANE_WORKFLOWS["product-quality"]
        command = "python3 -I scripts/run_ci_lane.py --lane product-quality"
        self.assertEqual(self.claim_problems_after(quality, lambda t: t), [])
        for prefix in ("exec true", "set -n", "set -o noexec", "unknown_command",
                       "python3 -c 'raise SystemExit(0)'", "IFS=/", "cd other"):
            with self.subTest(prefix=prefix):
                self.assertTrue(self.claim_problems_after(
                    quality, lambda t: t.replace(command, prefix + "\n          " + command)))

    def test_encoded_suppression_and_inherited_shells_are_rejected(self) -> None:
        quality = LANE_WORKFLOWS["product-quality"]
        step = "      - name: Verify CLI, installer, artifact, and agent contracts\n"
        for transform in (
                lambda t: t.replace(step, step + '        "continue-on-error": true\n'),
                lambda t: t.replace("    name: product-quality\n",
                                    '    name: product-quality\n    "continue-on-error": true\n'),
                lambda t: t.replace(step, step + '        "if": false\n'),
                lambda t: t.replace("jobs:\n", "defaults:\n  run:\n    shell: bash {0}\njobs:\n"),
                lambda t: t.replace("    steps:\n", "    defaults:\n      run:\n        shell: bash {0}\n    steps:\n"),
                lambda t: t.replace("    steps:\n", "    defaults:\n      run:\n        working-directory: other\n    steps:\n"),
                lambda t: t.replace(step, step + "        working-directory: other\n")):
            with self.subTest(transform=transform):
                self.assertTrue(self.claim_problems_after(quality, transform))

    def test_quoted_dependency_keys_cannot_hide_skipped_prerequisites(self) -> None:
        provenance = ".github/workflows/provenance.yml"
        for key in ('"needs"', "'needs'"):
            with self.subTest(key=key):
                self.assertTrue(self.claim_problems_after(provenance, lambda t: t.replace(
                    "    needs: observatory-verify\n    if: ${{ !cancelled() }}\n",
                    f"    {key}: observatory-verify\n")))

    def test_workflow_claim_checks_arguments_and_isolation(self) -> None:
        self.assertEqual(linux_claim_problems(self.manifest), [])
        for options in ({"args": ["--different"]}, {"isolated": False},
                        {"args": ["$UNPROVEN_ARGUMENT"]}):
            manifest = json.loads(json.dumps(self.manifest))
            entry = next(e for e in manifest["lanes"]["release-source"]
                         if "workflow" in e.get("linux_covered", {}))
            entry.update(options)
            with self.subTest(options=options):
                self.assertTrue(linux_claim_problems(manifest))

    def test_workflow_script_path_is_one_argument(self) -> None:
        workflow = ".github/workflows/provenance.yml"
        self.assertEqual(linux_claim_problems(self.manifest), [])
        entry = next(e for e in self.manifest["lanes"]["release-source"]
                     if "workflow" in e.get("linux_covered", {}))
        script = entry["script"]
        for suffix in (" other.py", " --help"):
            entry["script"] = script + suffix
            with self.subTest(suffix=suffix):
                problems = self.claim_problems_after(workflow, lambda text: text.replace(
                    "python3 -I " + script, "python3 -I " + script + suffix))
                self.assertTrue(any("no unconditional step" in p for p in problems), problems)

    def test_only_the_exact_queue_judge_step_may_precede_the_test(self) -> None:
        workflow = ".github/workflows/provenance.yml"
        self.assertIn("      - name: " + JUDGE_STEP_NAME, (ROOT / workflow).read_text())  # control
        edits = {
            "other shell": lambda t: t.replace(
                "echo \"VELLUM_GIT_BASE=$base\" >> \"$GITHUB_ENV\"",
                "echo \"VELLUM_GIT_BASE=$base\" >> \"$GITHUB_ENV\"\n          echo X=1 >> \"$GITHUB_ENV\""),
            "no merge_group guard": lambda t: t.replace(
                "        if: github.event_name == 'merge_group'\n        run: |\n          set -euo pipefail\n"
                "          base=", "        run: |\n          set -euo pipefail\n          base="),
        }
        for label, edit in edits.items():
            with self.subTest(edit=label):
                self.assertTrue(any("before covering command" in p or "unsupported step" in p
                                    for p in self.claim_problems_after(workflow, edit)))

    def test_runner_claim_reads_the_actual_property(self) -> None:
        quality = LANE_WORKFLOWS["product-quality"]
        runner = "${{ fromJSON(vars.VELLUM_LINUX_RUNS_ON_JSON || '[\"ubuntu-latest\"]') }}"
        self.assertIn("    runs-on: " + runner, (ROOT / quality).read_text())
        for replacement in ("windows-latest", "macos-latest", "${{ matrix.runner }}"):
            with self.subTest(runner=replacement):
                self.assertTrue(self.claim_problems_after(quality, lambda t: t.replace(
                    "    runs-on: " + runner,
                    "    # VELLUM_LINUX_RUNS_ON_JSON\n    runs-on: " + replacement)))

    def test_a_claim_fails_when_the_linux_workflow_stops_running_on_an_event(self) -> None:
        manifest = json.loads(json.dumps(self.manifest))
        text = (ROOT / LANE_WORKFLOWS["product-quality"]).read_text(encoding="utf-8")
        self.assertEqual(set(workflow_events(text)) & {"pull_request", "merge_group"},
                         {"pull_request", "merge_group"})  # control
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in {w for w in LANE_WORKFLOWS.values()} | {".github/workflows/provenance.yml"}:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text((ROOT / name).read_text(encoding="utf-8"), encoding="utf-8")
            target = root / LANE_WORKFLOWS["product-quality"]
            target.write_text(text.replace("  merge_group:\n    branches: [main]\n", ""), encoding="utf-8")
            problems = linux_claim_problems(manifest, root)
            self.assertTrue(any("does not run on merge_group" in p for p in problems), problems)
            target.write_text(text.replace("  pull_request:\n", "  pull_request:\n    paths: ['cli/**']\n", 1),
                              encoding="utf-8")
            problems = linux_claim_problems(manifest, root)
            self.assertTrue(any("filters pull_request" in p for p in problems), problems)

    def test_runner_skips_claimed_entries_only_on_the_claimed_events(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in ("a", "b"):
                (root / f"{name}.py").write_text(f"print('ran {name}')\n", encoding="utf-8")
            claim = {"events": ["pull_request", "merge_group"], "lane": "product-quality"}
            manifest = {"schema": lanes.SCHEMA, "elsewhere": {}, "lanes": {"x": [
                {"script": str(root / "a.py"), "linux_covered": claim}, {"script": str(root / "b.py")}]}}
            path = root / "lanes.json"
            path.write_text(json.dumps(manifest), encoding="utf-8")

            def ran(*extra: str) -> str:
                return subprocess.run(
                    [sys.executable, "-I", str(ROOT / "scripts/run_ci_lane.py"), "--lane", "x",
                     "--manifest", str(path), *extra],
                    capture_output=True, text=True, encoding="utf-8", check=True).stdout

            for event in ("pull_request", "merge_group"):
                output = ran("--event", event)
                self.assertNotIn("ran a", output)
                self.assertIn("ran b", output)
            for extra in (["--event", "push"], ["--event", "workflow_dispatch"], []):
                output = ran(*extra)
                self.assertIn("ran a", output)
                self.assertIn("ran b", output)

    def test_malformed_claims_fail_closed(self) -> None:
        for claim in ({}, {"events": []}, {"events": ["push"]}, {"events": ["push"], "lane": ""},
                      {"events": ["push"], "lane": "x", "job": "y"}, "pull_request"):
            with self.subTest(claim=claim), self.assertRaises(lanes.LaneError):
                lanes.command({"script": "x.py", "linux_covered": claim})

    def test_runner_stops_at_the_first_failure(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "ok.py").write_text("print('ran ok')\n", encoding="utf-8")
            (root / "bad.py").write_text("raise SystemExit(3)\n", encoding="utf-8")
            (root / "never.py").write_text("raise SystemExit('reached')\n", encoding="utf-8")
            manifest = {"schema": lanes.SCHEMA, "elsewhere": {}, "lanes": {"x": [
                {"script": str(root / "ok.py")}, {"script": str(root / "bad.py")},
                {"script": str(root / "never.py")}]}}
            path = root / "lanes.json"
            path.write_text(json.dumps(manifest), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, "-I", str(ROOT / "scripts/run_ci_lane.py"), "--lane", "x", "--manifest", str(path)],
                capture_output=True, text=True, encoding="utf-8", check=False)
            self.assertEqual(result.returncode, 3, result.stderr)
            self.assertIn("ran ok", result.stdout)
            self.assertNotIn("reached", result.stderr)

    def test_runner_annotates_the_first_failing_item_in_actions(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "bad.py").write_text(
                "print('missing field: release.sha256')\nraise SystemExit(7)\n",
                encoding="utf-8",
            )
            manifest = {"schema": lanes.SCHEMA, "elsewhere": {}, "lanes": {"release-source": [
                {"script": str(root / "bad.py")}
            ]}}
            path = root / "lanes.json"
            path.write_text(json.dumps(manifest), encoding="utf-8")
            environment = dict(os.environ, GITHUB_ACTIONS="true")
            result = subprocess.run(
                [sys.executable, "-I", str(ROOT / "scripts/run_ci_lane.py"),
                 "--lane", "release-source", "--manifest", str(path)],
                capture_output=True, text=True, encoding="utf-8", check=False,
                env=environment,
            )
            self.assertEqual(result.returncode, 7, result.stderr)
            self.assertIn(
                "::error title=release-source::missing field: release.sha256",
                result.stdout,
            )

    def test_runner_survives_non_utf8_child_output(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "bytes.py").write_text(
                "import sys\nsys.stdout.buffer.write(b'bad \\xff byte\\n')\nsys.stdout.flush()\n",
                encoding="utf-8",
            )
            manifest = {"schema": lanes.SCHEMA, "elsewhere": {}, "lanes": {"x": [
                {"script": str(root / "bytes.py")}
            ]}}
            path = root / "lanes.json"
            path.write_text(json.dumps(manifest), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, "-I", str(ROOT / "scripts/run_ci_lane.py"), "--lane", "x", "--manifest", str(path)],
                capture_output=True, text=True, encoding="utf-8", check=False,
                env=dict(os.environ, PYTHONUTF8="0", LC_ALL="C"))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("Traceback", result.stderr)

    def test_unknown_entries_and_lanes_fail_closed(self) -> None:
        with self.assertRaises(lanes.LaneError):
            lanes.command({"script": "x.py", "shell": "rm"})
        with self.assertRaises(lanes.LaneError):
            lanes.run("no-such-lane", self.manifest)


if __name__ == "__main__":
    unittest.main()
