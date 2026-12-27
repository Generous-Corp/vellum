#!/usr/bin/env python3
"""pretag_checks.py runs the tag pipeline's own content checks, and any failure refuses the tag."""

from __future__ import annotations

import os
import re
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pretag_checks as pc  # noqa: E402


# Fixture repositories must not read the developer's git configuration. A
# global tag.gpgsign, for one, turns every bare `git tag` into an annotated tag
# that needs a message; CI runners have no global configuration at all. Every
# git this process starts, in a fixture or in the code under test, inherits this.
os.environ["GIT_CONFIG_GLOBAL"] = os.devnull
os.environ["GIT_CONFIG_NOSYSTEM"] = "1"


COMMIT = "a" * 40
STEPS = {check.step for check in pc.CHECKS}


def fixture_workflows(failing: str | None = None) -> dict[str, str]:
    """Workflows with every checked step, each appending its name to a log; `failing` exits 1."""
    texts: dict[str, list[str]] = {}
    for check in pc.CHECKS:
        jobs = texts.setdefault(check.workflow, [])
        jobs.append((check.job, check))
    result = {}
    for workflow, rows in texts.items():
        lines = ["name: fixture", "on: push", "jobs:"]
        for job in dict.fromkeys(job for job, _ in rows):
            lines += [f"  {job}:", "    runs-on: x", "    steps:"]
            for _, check in [row for row in rows if row[0] == job]:
                step_id = {"Resolve the exact authority lifecycle phase": "authority-phase",
                           "Resolve the committed Pulp observatory cursor": "observatory-cursor",
                           "Select release platforms": "platforms"}.get(check.step)
                lines += [f"      - name: {check.step}"]
                if check.condition:
                    lines += [f"        if: {check.condition}"]
                if step_id:
                    lines += [f"        id: {step_id}"]
                lines += ["        env:", "          SEEN_REF: ${{ github.ref }}", "        run: |",
                          f"          printf '%s|%s|%s|%s|%s\\n' {check.step!r} \"$SEEN_REF\" \"$GITHUB_REF\" \"$GITHUB_REF_NAME\" \"$GITHUB_SHA\" >> \"$LOG\""]
                if step_id == "authority-phase":
                    lines += ["          echo phase=active >> \"$GITHUB_OUTPUT\""]
                if step_id == "observatory-cursor":
                    lines += ["          echo pulp-sha=${CURSOR} >> \"$GITHUB_OUTPUT\""]
                if step_id == "platforms":
                    lines += ["          echo 'matrix={\"include\":[]}' >> \"$GITHUB_OUTPUT\"",
                              "          echo legacy-only=false >> \"$GITHUB_OUTPUT\""]
                if check.step == failing:
                    lines += ["          exit 1"]
        result[workflow] = "\n".join(lines) + "\n"
    return result


class Runner(pc.Runner):
    """The real runner, with the tag signing and checkout checks replaced for a scratch directory."""

    def sign_local_tag(self) -> None:
        self.signed = True


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.log = self.root / "log"
        self.temp = self.root / "temp"
        self.temp.mkdir()
        for args in (["init", "-q"], ["config", "user.name", "t"], ["config", "user.email", "t@t"],
                     ["commit", "-q", "--allow-empty", "-m", "c"]):
            subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True)
        self.commit = pc.git("rev-parse", "HEAD", cwd=self.root)
        pulp = self.root / ".observatory-pulp"
        subprocess.run(["git", "clone", "-q", str(self.root), str(pulp)], check=True, capture_output=True)
        self.cursor = pc.git("rev-parse", "HEAD", cwd=pulp)

    def runner(self, failing: str | None = None) -> Runner:
        (self.root / ".github/workflows").mkdir(parents=True, exist_ok=True)
        for name, text in fixture_workflows(failing).items():
            (self.root / ".github/workflows" / name).write_text(text)
        runner = Runner(self.root, "v0.1.10", self.commit, self.temp)
        runner.environment.update(LOG=str(self.log), CURSOR=self.cursor)
        # main() tags and untags: give it a tag to delete.
        pc.git("tag", "v0.1.10", cwd=self.root)
        return runner

    def ran(self) -> list[str]:
        return [line.split("|")[0] for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def test_every_check_runs_with_the_tag_environment_and_passes(self) -> None:
        runner = self.runner()
        self.assertEqual(runner.main(), 0)
        self.assertEqual(self.ran(), [check.step for check in pc.CHECKS])
        for line in self.log.read_text().splitlines():
            _, expression, ref, name, sha = line.split("|")
            self.assertEqual((expression, ref, name, sha),
                             ("refs/tags/v0.1.10", "refs/tags/v0.1.10", "v0.1.10", self.commit))
        self.assertTrue(runner.signed)
        self.assertEqual(pc.git("tag", "--list", "v0.1.10", cwd=self.root), "", "the local tag is deleted")

    def test_a_planted_readiness_failure_refuses_and_stops_every_later_check(self) -> None:
        runner = self.runner(failing="Test authority protocol and negative controls")
        self.assertEqual(runner.main(), 1)
        ran = self.ran()
        self.assertEqual(ran[-1], "Test authority protocol and negative controls")
        self.assertNotIn("Verify two-way observatory health and negative controls", ran)
        self.assertEqual(pc.git("tag", "--list", "v0.1.10", cwd=self.root), "", "the local tag is deleted")

    def test_any_failing_check_refuses(self) -> None:
        for check in pc.CHECKS:
            with self.subTest(check.step):
                self.log.unlink(missing_ok=True)
                self.assertEqual(self.runner(failing=check.step).main(), 1)
                self.assertEqual(self.ran()[-1], check.step)

    def test_the_observatory_checkout_must_be_the_cursor(self) -> None:
        runner = self.runner()
        runner.environment["CURSOR"] = "b" * 40
        with self.assertRaisesRegex(pc.PretagError, "not the cursor"):
            runner.main()

    def test_a_skipped_condition_is_the_step_own_if(self) -> None:
        runner = self.runner()
        runner.environment["LOG"] = str(self.log)
        text = (self.root / ".github/workflows/provenance.yml").read_text().replace(
            "echo phase=active", "echo phase=tagged-pending")
        (self.root / ".github/workflows/provenance.yml").write_text(text)
        self.assertEqual(runner.main(), 0)
        self.assertNotIn("Test active documentation links", self.ran())
        self.assertNotIn("Verify active repository documentation", self.ran())

    def test_approved_selector_cli_exports_both_audited_inputs(self) -> None:
        self.runner()
        snapshot = self.temp / "open-pr-snapshot.json"
        evidence = self.temp / "release-bump-evidence.json"
        snapshot.write_text('{"repositories": []}\n')
        evidence.write_text('{"pulls": []}\n')
        output = self.root / "selected"

        def runner(*args):
            replay = Runner(*args[:3], self.temp, *args[4:])
            replay.environment.update(LOG=str(self.log), CURSOR=self.cursor)
            return replay

        started = pc.datetime.now(pc.timezone.utc).replace(microsecond=0)
        with mock.patch.object(pc, "Runner", side_effect=runner), \
                mock.patch.object(pc, "require_dry_run") as rehearsed:
            self.assertEqual(pc.main([
                "--root", str(self.root), "--tag", "v0.1.10", "--commit", self.commit,
                "--snapshot-output", str(output / snapshot.name),
                "--release-bump-output", str(output / evidence.name), "--pretag-replay",
            ]), 0)
        rehearsed.assert_called_once_with(self.root.resolve(), "v0.1.10", self.commit)
        exported = json.loads((output / snapshot.name).read_text())
        captured = pc.datetime.fromisoformat(exported.pop("captured_at").replace("Z", "+00:00"))
        self.assertGreaterEqual(captured, started)
        self.assertLessEqual(captured, pc.datetime.now(pc.timezone.utc))
        self.assertEqual(exported, json.loads(snapshot.read_text()))
        self.assertEqual((output / evidence.name).read_bytes(), evidence.read_bytes())
        self.assertEqual(self.ran(), [check.step for check in pc.CHECKS])

    def test_the_selector_refuses_the_tag_without_a_green_dry_run(self) -> None:
        import release_dry_run  # noqa: PLC0415
        selector = ["--tag", "v0.1.10", "--commit", self.commit, "--root", str(self.root)]
        replay = [*selector, "--pretag-replay", "--snapshot-output", str(self.temp / "a"),
                  "--release-bump-output", str(self.temp / "b")]
        refused = release_dry_run.DryRunError("sdk-android-release concluded failure: https://example/runs/1")
        for args, job, checks, expected, asked in (
                (replay, "select-release-commit", 0, 1, True), (replay, "", 0, 1, True),
                (replay, "select-release-commit", 1, 1, False),  # a content failure refuses without the wait
                (replay, "sign-dry-run-tag", 0, 0, False), (selector, "", 0, 0, False)):
            with self.subTest(job=job, checks=checks, replay=args is replay), \
                    mock.patch.dict(os.environ, GITHUB_JOB=job, GITHUB_RUN_ID="41", GITHUB_RUN_ATTEMPT="2"), \
                    mock.patch.object(pc, "Runner") as runner, \
                    mock.patch.object(release_dry_run, "require_green", side_effect=refused) as green, \
                    mock.patch("sys.stderr") as stderr:
                runner.return_value.main.return_value = checks
                self.assertEqual(pc.main(args), expected)
                self.assertEqual(green.called, asked)
                if asked:
                    green.assert_called_once_with(self.root.resolve(), self.commit, "0.1.10", 41, 2)
                    said = "".join(call.args[0] for call in stderr.write.call_args_list)
                    self.assertIn("sdk-android-release concluded failure: https://example/runs/1", said)

    def test_explicit_selector_replay_requires_both_destinations(self) -> None:
        for missing in ("--snapshot-output", "--release-bump-output"):
            remaining = "--release-bump-output" if missing == "--snapshot-output" else "--snapshot-output"
            with self.subTest(missing=missing), mock.patch.object(pc, "Runner") as runner:
                with self.assertRaises(SystemExit):
                    pc.main(["--tag", "v0.1.10", "--commit", self.commit,
                             "--pretag-replay", remaining, str(self.root / "output")])
                runner.assert_not_called()


class ReplayContext(unittest.TestCase):
    """The replay refuses what it cannot reproduce, and decodes YAML block indentation as Actions does."""

    @staticmethod
    def workflow(step_lines: str, header: str = "", job_extra: str = "") -> str:
        return (f"{header}jobs:\n  j:\n{job_extra}    steps:\n      - name: s\n{step_lines}")

    def test_deeper_block_indentation_keeps_a_heredoc_delimiter_at_column_zero(self) -> None:
        text = self.workflow("        run: |\n            cat <<EOF\n            body\n            EOF\n            false\n")
        step = pc.read_step(text, "j", "s")
        self.assertEqual(step.run, "cat <<EOF\nbody\nEOF\nfalse\n")
        spaced = pc.read_step(self.workflow(
            "        run: |\n            cat <<EOF\n              \n            EOF\n"), "j", "s")
        self.assertEqual(spaced.run, "cat <<EOF\n  \nEOF\n")
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / "s.sh"
            script.write_text(step.run)
            ran = subprocess.run(["bash", "-e", str(script)], capture_output=True, text=True)
        self.assertEqual(ran.returncode, 1, ran.stdout)

    def test_unindented_block_refuses(self) -> None:
        with self.assertRaises(pc.PretagError):
            pc.read_step(self.workflow("        run: |\n        echo hi\n"), "j", "s")

    def test_inline_env_mapping_refuses(self) -> None:
        with self.assertRaisesRegex(pc.PretagError, "inline `env`"):
            pc.read_step(self.workflow("        env: { PIP_NO_INDEX: 1 }\n        run: echo hi\n"), "j", "s")

    def test_working_directory_refuses(self) -> None:
        with self.assertRaisesRegex(pc.PretagError, "working-directory"):
            pc.read_step(self.workflow("        working-directory: sub\n        run: echo hi\n"), "j", "s")

    def test_unsupported_shell_refuses_but_bash_is_replayed(self) -> None:
        for shell in ("sh", "pwsh", "python"):
            with self.subTest(shell=shell), self.assertRaisesRegex(pc.PretagError, "cannot be replayed"):
                pc.read_step(self.workflow(f"        shell: {shell}\n        run: echo hi\n"), "j", "s")
        self.assertEqual(pc.read_step(self.workflow("        shell: bash\n        run: echo hi\n"),
                                      "j", "s").shell, "bash")

    def test_workflow_and_job_defaults_refuse(self) -> None:
        run = "        run: echo hi\n"
        with self.assertRaisesRegex(pc.PretagError, "defaults"):
            pc.read_step(self.workflow(run, header="defaults:\n  run:\n    shell: sh\n"), "j", "s")
        with self.assertRaisesRegex(pc.PretagError, "defaults"):
            pc.read_step(self.workflow(run, job_extra="    defaults:\n      run:\n        working-directory: sub\n"),
                         "j", "s")

    def test_refusal_happens_before_a_local_tag_is_created(self) -> None:
        workflows = fixture_workflows()
        name = pc.CHECKS[0]
        text = workflows[name.workflow]
        changed = text.replace(f"      - name: {name.step}\n", f"      - name: {name.step}\n        working-directory: sub\n", 1)
        with self.assertRaisesRegex(pc.PretagError, "working-directory"):
            pc.validate_replay({**workflows, name.workflow: changed})


class CheckRunsCommit(unittest.TestCase):
    SCRIPT = 'gh api "repos/$R/commits/$GITHUB_SHA/check-runs?per_page=100"\n'

    def test_the_check_runs_read_names_the_given_commit(self) -> None:
        self.assertEqual(pc.use_check_runs_commit(self.SCRIPT, "b" * 40),
                         f'gh api "repos/$R/commits/{"b" * 40}/check-runs?per_page=100"\n')

    def test_without_a_commit_the_script_is_unchanged(self) -> None:
        self.assertEqual(pc.use_check_runs_commit(self.SCRIPT, None), self.SCRIPT)

    def test_a_malformed_commit_refuses(self) -> None:
        with self.assertRaises(pc.PretagError):
            pc.use_check_runs_commit(self.SCRIPT, "main")


class Coverage(unittest.TestCase):
    def test_active_docs_replay_prepares_its_interpreter_before_verification(self) -> None:
        provenance_checks = [check for check in pc.CHECKS
                             if (check.workflow, check.job) == ("provenance.yml", "provenance-verify")]
        steps = [check.step for check in provenance_checks]
        prepare = "Test active documentation links"
        verify = "Verify active repository documentation"
        self.assertIn(prepare, steps)
        self.assertLess(steps.index(prepare), steps.index(verify))
        self.assertIn(provenance_checks[steps.index(prepare)].when,
                      (None, provenance_checks[steps.index(verify)].when))
        workflow = (pc.ROOT / ".github/workflows/provenance.yml").read_text()
        self.assertLess(pc.read_step(workflow, "provenance-verify", prepare).position,
                        pc.read_step(workflow, "provenance-verify", verify).position)
        # Quoting and trailing-comment variations use a job-scoped fixture, so the
        # assertions on the real workflow above stay on its parsed positions.
        for spelling in ('"{n}"', "'{n}'", '"{n}"  # trailing comment', "{n}  # trailing comment"):
            fixture = ("jobs:\n  job:\n    steps:\n"
                       + "".join(f"      - name: {spelling.format(n=n)}\n        run: echo {i}\n"
                                 for i, n in enumerate((prepare, verify))))
            with self.subTest(spelling=spelling):
                self.assertLess(pc.read_step(fixture, "job", prepare).position,
                                pc.read_step(fixture, "job", verify).position)

    def test_every_replayed_step_must_carry_the_condition_the_replay_expects(self) -> None:
        workflows = {name: (pc.ROOT / ".github/workflows" / name).read_text()
                     for name in {check.workflow for check in pc.CHECKS}}
        pc.validate_replay(workflows)
        for check in pc.CHECKS:
            if check.condition:
                continue
            step = pc.read_step(workflows[check.workflow], check.job, check.step)
            self.assertIsNone(step.condition, check.step)
            # An unexpected `if:` on an unconditional step: the tag run could skip it.
            fixture = workflows[check.workflow].replace(
                f"- name: {check.step}\n", f"- name: {check.step}\n        if: github.event_name == 'workflow_dispatch'\n", 1)
            if fixture == workflows[check.workflow]:
                continue
            with self.subTest(step=check.step), self.assertRaisesRegex(pc.PretagError, "condition differ"):
                pc.validate_replay({**workflows, check.workflow: fixture})

    def test_aliased_or_anchored_step_values_are_refused(self) -> None:
        for value in ("*shared", "&shared real", "!!str x", "{a: b}", "[a]"):
            workflow = ("jobs:\n  job:\n    steps:\n      - name: s\n        env:\n"
                        f"          TOKEN: {value}\n        run: echo hi\n")
            with self.subTest(value=value), self.assertRaisesRegex(pc.PretagError, "unsupported scalar"):
                pc.read_step(workflow, "job", "s")
        workflow = ("jobs:\n  job:\n    steps:\n      - name: s\n        env:\n"
                    "          TOKEN: plain\n          OTHER: 'quoted'\n        run: echo hi\n")
        self.assertEqual(pc.read_step(workflow, "job", "s").env, {"TOKEN": "plain", "OTHER": "quoted"})

    def test_real_workflow_phase_guard_order_and_replay(self) -> None:
        workflows = {name: (pc.ROOT / ".github/workflows" / name).read_text()
                     for name in {check.workflow for check in pc.CHECKS}}
        pc.validate_replay(workflows)
        text = workflows["provenance.yml"]
        phase_check = next(c for c in pc.CHECKS if c.step == "Resolve the exact authority lifecycle phase")
        gated = [c for c in pc.CHECKS if c.when]
        # Execute the actual resolver, including the authority-tag-only pending state.
        for phase, state, records, ref in (
            ("active", "active", 1, "refs/tags/v0.1.10"),
            ("ready", "prepared", 0, "refs/tags/v0.1.10"),
            ("tagged-pending", "prepared", 1, "refs/tags/authority/start"),
        ):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                lock = root / "provenance/pulp-observatory/provenance.lock"
                lock.parent.mkdir(parents=True)
                lock.write_text(json.dumps({"state": state}))
                record_dir = root / "provenance/authority/records"
                record_dir.mkdir(parents=True)
                if records:
                    (record_dir / "record.json").write_text("{}")
                replay = pc.Runner(root, "v0.1.10", COMMIT, root)
                replay.expressions["github.ref"] = ref
                self.assertTrue(replay.run(phase_check, text))
                self.assertEqual(replay.expressions["steps.authority-phase.outputs.phase"], phase)
                for check in gated:
                    with mock.patch.object(pc.subprocess, "run") as run:
                        run.return_value.returncode = 0
                        self.assertTrue(replay.run(check, text))
                        self.assertEqual(run.called, phase == "active")
        for guard in ("", "        if: steps.authority-phase.outputs.phase != 'active'\n"):
            changed = text.replace("        if: steps.authority-phase.outputs.phase == 'active'\n", guard, 1)
            with self.assertRaisesRegex(pc.PretagError, "condition differ"):
                pc.validate_replay({**workflows, "provenance.yml": changed})
        def header(name: str) -> re.Match[str]:
            found = re.search(rf'^      - name: ["\']?{re.escape(name)}["\']?[ \t]*(?:#.*)?\n', text, re.M)
            assert found, name
            return found
        start = header("Test active documentation links").start()
        end = text.index("      - name:", header("Test active documentation links").end())
        block = text[start:end]
        changed = text[:start] + text[end:]
        phase_header = header("Resolve the exact authority lifecycle phase")
        changed = changed[:phase_header.start()] + block + changed[phase_header.start():]
        with self.assertRaisesRegex(pc.PretagError, "order differ"):
            pc.validate_replay({**workflows, "provenance.yml": changed})
        with tempfile.TemporaryDirectory() as directory:
            replay = pc.Runner(pc.ROOT, "v0.1.10", COMMIT, Path(directory))
            with self.assertRaisesRegex(pc.PretagError, "unresolved"):
                replay.run(gated[0], text)

    def test_every_tag_only_content_check_is_listed(self) -> None:
        # Each of these can refuse a v* tag on the tagged commit's content and
        # runs only on the tag; dropping one reopens the v0.1.9 failure.
        required = {
            ("gpu-macos.yml", "Derive the release identity from CMakeLists.txt"),
            ("provenance.yml", "Resolve exact-boundary and signed-tag promotion evidence"),
            ("provenance.yml", "Test authority protocol and negative controls"),
            ("provenance.yml", "Verify two-way observatory health and negative controls"),
            ("sdk-release.yml", "Fetch and verify the pinned Pulp view-audio archive"),
            ("sdk-release.yml", "Select release platforms"),
            ("sdk-release.yml", "Require renderer release eligibility at the release source"),
        }
        self.assertLessEqual(required, {(check.workflow, check.step) for check in pc.CHECKS})


class ReleaseMatrix(unittest.TestCase):
    """The finalizer's replay reads the matrix the workflow's own release-platforms step selects."""

    SELECT = pc.Check("sdk-release.yml", "release-platforms", "Select release platforms")
    ELIGIBLE = pc.Check("sdk-release.yml", "finalize-sdk-release",
                        "Require renderer release eligibility at the release source")

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)
        self.text = (pc.ROOT / ".github/workflows/sdk-release.yml").read_text()
        self.runner = pc.Runner(pc.ROOT, "v0.1.10", pc.git("rev-parse", "HEAD", cwd=pc.ROOT), self.temp)

    def finalizer(self, run: str) -> str:
        """A finalizer whose replayed step is `run`."""
        return (f"jobs:\n  finalize-sdk-release:\n    steps:\n      - name: {self.ELIGIBLE.step}\n"
                f"        run: |\n          {run}\n")

    def test_the_selected_matrix_reaches_the_finalizer_step(self) -> None:
        # An ambient value must not stand in for the one the workflow selects.
        self.runner.environment.update(RELEASE_MATRIX="ambient", LEGACY_ONLY="ambient")
        self.assertTrue(self.runner.run(self.SELECT, self.text))
        seen = self.temp / "seen"
        self.assertTrue(self.runner.run(self.ELIGIBLE, self.finalizer(
            f"python3 -I scripts/sdk_release_matrix.py legs > '{seen}' && echo \"$LEGACY_ONLY\" >> '{seen}'")))
        lines = seen.read_text().splitlines()
        self.assertEqual(lines[-1], "false")
        platforms = [line.split()[0] for line in lines[:-1]]
        matrix = json.loads(self.runner.expressions["steps.platforms.outputs.matrix"])
        self.assertEqual(platforms, [entry["platform"] for entry in matrix["include"]])
        self.assertIn("darwin-arm64", platforms)

    def test_a_missing_or_empty_selection_refuses_before_the_step_runs(self) -> None:
        for key in ("matrix", "legacy-only"):
            for value in (None, ""):
                outputs = {"steps.platforms.outputs.matrix": "{}", "steps.platforms.outputs.legacy-only": "false"}
                outputs[f"steps.platforms.outputs.{key}"] = value
                self.runner.expressions.update(outputs)
                if value is None:
                    del self.runner.expressions[f"steps.platforms.outputs.{key}"]
                with self.subTest(key=key, value=value), mock.patch.object(pc.subprocess, "run") as run, \
                        self.assertRaisesRegex(pc.PretagError, "is unresolved"):
                    self.runner.run(self.ELIGIBLE, self.text)
                run.assert_not_called()

    def test_every_job_variable_taken_from_another_job_is_replayed(self) -> None:
        # Such a variable reaches a replayed step unset unless JOB_ENV names the step output behind it.
        try:
            import yaml  # noqa: PLC0415
        except ImportError:
            self.skipTest("PyYAML is not installed")
        for workflow, job in dict.fromkeys((check.workflow, check.job) for check in pc.CHECKS):
            document = yaml.safe_load((pc.ROOT / ".github/workflows" / workflow).read_text())
            expected = {}
            for name, value in (document["jobs"][job].get("env") or {}).items():
                needed = re.search(r"needs\.([\w-]+)\.outputs\.([\w-]+)", str(value))
                if needed:
                    expected[name] = document["jobs"][needed[1]]["outputs"][needed[2]]
            with self.subTest(workflow=workflow, job=job):
                self.assertEqual(expected, {name: "${{ %s }}" % output
                                            for name, output in pc.JOB_ENV.get((workflow, job), ())})

    def test_the_eligibility_step_stops_when_the_matrix_is_unreadable(self) -> None:
        # Its platform loop reads the matrix: a failed read must not leave an empty loop that passes.
        run = pc.read_step(self.text, self.ELIGIBLE.job, self.ELIGIBLE.step).run
        self.assertNotIn('<<< "$(', run)
        loop = run[run.index('legs="$('):run.index("python3 -I tools/provenance/verify_renderer_dependency.py")]
        env = {key: value for key, value in os.environ.items() if key != "RELEASE_MATRIX"}
        for matrix in (None, "", "{}", '{"include":[]}'):
            with self.subTest(matrix=matrix):
                done = subprocess.run(["bash", "-e", "-c", "set -euo pipefail\n" + loop + "\necho passed"],
                                      cwd=pc.ROOT, env=env if matrix is None else {**env, "RELEASE_MATRIX": matrix},
                                      capture_output=True, text=True, check=False)
                self.assertNotEqual(done.returncode, 0)
                self.assertNotIn("passed", done.stdout)
                self.assertIn("sdk-release-matrix:", done.stderr)

    def test_the_source_run_bindings_stay_in_the_finalizer_and_out_of_the_replay(self) -> None:
        for check in pc.CHECKS:
            text = (pc.ROOT / ".github/workflows" / check.workflow).read_text()
            run = pc.read_step(text, check.job, check.step).run
            for unavailable in ("verify-renderer-binding", "SOURCE_RUN_ID", "source-run-jobs.json"):
                self.assertNotIn(unavailable, run, check.step)
        job = self.ELIGIBLE.job
        eligible = pc.read_step(self.text, job, self.ELIGIBLE.step)
        binding = pc.read_step(self.text, job, "Bind each renderer leg to its source job")
        publish = pc.read_step(self.text, job, "Publish only through live no-bypass controls")
        self.assertIn("sdk_release_matrix.py verify-renderer-binding", binding.run)
        self.assertIsNone(binding.condition)
        self.assertEqual((binding.position, publish.position), (eligible.position + 1, eligible.position + 2))


class Reader(unittest.TestCase):
    def test_every_check_reads_from_the_real_workflows(self) -> None:
        workflows = Path(pc.ROOT / ".github/workflows")
        for check in pc.CHECKS:
            with self.subTest(check.step):
                step = pc.read_step((workflows / check.workflow).read_text(), check.job, check.step)
                self.assertTrue(step.run.strip())
                self.assertFalse(step.run.startswith(" "), "the block is dedented")

    def test_every_expression_of_every_check_resolves(self) -> None:
        # Runner.run refuses a step whose run block or env holds an expression
        # it cannot resolve, and nothing else runs these steps before a v*
        # tag. Each expression must therefore be one the Runner supplies, or
        # an output of an earlier check's step. A step that is moved, or that
        # starts reading a renamed step's output, fails here, not at the tag.
        with tempfile.TemporaryDirectory() as temporary:
            known = set(pc.Runner(pc.ROOT, "v0.0.1", "a" * 40, Path(temporary)).expressions)
        earlier: set[str] = set()
        seen = 0
        for check in pc.CHECKS:
            workflow = (pc.ROOT / ".github/workflows" / check.workflow).read_text()
            step = pc.read_step(workflow, check.job, check.step)
            for where, text in (("run", step.run), *((f"env {key}", value) for key, value in step.env.items())):
                for expression in re.findall(r"\$\{\{(.*?)\}\}", text):
                    key = expression.strip()
                    seen += 1
                    produced = re.fullmatch(r"steps\.([A-Za-z0-9_-]+)\.outputs\.[A-Za-z0-9_-]+", key)
                    with self.subTest(step=check.step, where=where, expression=key):
                        self.assertTrue(
                            key in known or (produced is not None and produced.group(1) in earlier),
                            f"{check.workflow} / {check.step}: pretag_checks.py cannot resolve "
                            f"${{{{ {key} }}}} in {where}")
            if step.id:
                earlier.add(step.id)
        # The scan found the expressions it exists to judge.
        self.assertGreaterEqual(seen, 5)

    def test_the_content_checks_are_the_tag_specific_ones(self) -> None:
        provenance = (pc.ROOT / ".github/workflows/provenance.yml").read_text()
        readiness = pc.read_step(provenance, "provenance-verify", "Test authority protocol and negative controls")
        self.assertIn('if [[ "$GITHUB_REF" == refs/tags/v[0-9]* || "$GITHUB_REF" == refs/tags/dry-run/v[0-9]* ]]; then',
                      readiness.run)
        self.assertIn("release_readiness+=(--release-readiness)", readiness.run)
        self.assertIn("open-pr-snapshot", readiness.run)
        self.assertEqual(readiness.env["PROMOTION_ATTESTATION_PATH"],
                         "${{ steps.expansion-evidence.outputs.promotion-path }}")
        observatory = pc.read_step(provenance, "observatory-verify",
                                   "Verify two-way observatory health and negative controls")
        self.assertIn("observatory_tail_policy=reconciled", observatory.run)
        gpu = (pc.ROOT / ".github/workflows/gpu-macos.yml").read_text()
        identity = pc.read_step(gpu, "gpu-macos-arm64", "Derive the release identity from CMakeLists.txt")
        self.assertIn('"$GITHUB_REF_NAME" != "v$version"', identity.run)
        sdk = (pc.ROOT / ".github/workflows/sdk-release.yml").read_text()
        renderer = pc.read_step(sdk, "finalize-sdk-release",
                                "Require renderer release eligibility at the release source")
        self.assertIn("--require-release-eligible", renderer.run)

    def test_a_tag_run_cannot_skip_the_step_that_only_a_pull_request_defers(self) -> None:
        gated = [check for check in pc.CHECKS if check.tag_always]
        self.assertEqual([check.tag_always for check in gated], ["steps.pr-mac.outputs.skip != 'true'"])
        workflows = self.real_workflows()
        gpu = workflows["gpu-macos.yml"]
        router = pc.read_step(gpu, gated[0].job, "Validate the Mac routing decision")
        self.assertEqual(router.id, "pr-mac")
        self.assertTrue(router.condition.startswith("github.event_name == 'pull_request' && "), router.condition)
        self.assertNotIn("github.event_name", router.condition.partition("&&")[2])
        gate = f"        if: {gated[0].tag_always}\n"
        head = f"      - name: {gated[0].step}\n"
        self.assertEqual(gpu.count(head + gate), 1)
        for other in ("", "        if: github.event_name == 'pull_request'\n"):
            changed = gpu.replace(head + gate, head + other)
            with self.subTest(other=other), self.assertRaisesRegex(pc.PretagError, "condition differ"):
                pc.validate_replay({**workflows, "gpu-macos.yml": changed})

    def test_the_reader_agrees_with_a_yaml_parser(self) -> None:
        try:
            import yaml  # noqa: PLC0415
        except ImportError:
            self.skipTest("PyYAML is not installed; the content assertions above still run")
        for check in pc.CHECKS:
            with self.subTest(check.step):
                document = yaml.safe_load((pc.ROOT / ".github/workflows" / check.workflow).read_text())
                position, expected = next((index, step) for index, step in
                                          enumerate(document["jobs"][check.job]["steps"])
                                          if step.get("name") == check.step)
                step = pc.read_step((pc.ROOT / ".github/workflows" / check.workflow).read_text(),
                                    check.job, check.step)
                self.assertEqual(step.run, expected["run"])
                self.assertEqual(step.env, {key: str(value) for key, value in (expected.get("env") or {}).items()})
                self.assertEqual(step.id, expected.get("id"))
                self.assertEqual(step.position, position)
                self.assertEqual(step.shell, expected.get("shell"))
                self.assertEqual(step.condition, expected.get("if"))

    def test_replay_refuses_a_continued_plain_command(self) -> None:
        workflows = self.real_workflows()
        text = workflows["provenance.yml"]
        original = '        run: |\n          "$RUNNER_TEMP/docs-venv/bin/python3" -I tools/provenance/verify_current_state_docs.py\n'
        self.assertEqual(text.count(original), 1)
        for separator in ("\n", "\n\n", "\n          \n"):
            changed = text.replace(original, '        run: command' + separator +
                                   '          "$RUNNER_TEMP/docs-venv/bin/python3" -I tools/provenance/verify_current_state_docs.py\n')
            with self.subTest(separator=separator), self.assertRaises(pc.PretagError):
                pc.validate_replay({**workflows, "provenance.yml": changed})

    def test_replay_refuses_unsupported_step_name_representations(self) -> None:
        workflows = self.real_workflows()
        text = workflows["provenance.yml"]
        marker = "  observatory-verify:"
        self.assertEqual(text.count(marker), 1)
        name = "Verify active repository documentation"
        for duplicate in (
            f'      - {{name: "{name}", run: echo duplicate}}\n',
            f'      - {{id: duplicate, name: "{name}", run: echo duplicate}}\n',
            "      - name: >-\n          Verify active repository\n          documentation\n        run: echo duplicate\n",
            f"      - id: duplicate\n        name: >-\n          {name}\n        run: echo duplicate\n",
            "      - name: Verify active repository\n          documentation\n        run: echo duplicate\n",
            f"      - # Step mapping follows.\n          name: {name}\n          run: echo duplicate\n",
            f"      -   id: duplicate\n          name: {name}\n          run: echo duplicate\n",
        ):
            with self.subTest(duplicate=duplicate), self.assertRaises(pc.PretagError):
                pc.validate_replay({**workflows, "provenance.yml": text.replace(marker, duplicate + marker)})

    def test_an_unknown_step_job_or_expression_refuses(self) -> None:
        text = (pc.ROOT / ".github/workflows/provenance.yml").read_text()
        with self.assertRaisesRegex(pc.PretagError, "has no step"):
            pc.read_step(text, "provenance-verify", "No such step")
        with self.assertRaisesRegex(pc.PretagError, "not found"):
            pc.read_step(text, "no-such-job", "x")
        with self.assertRaisesRegex(pc.PretagError, "cannot resolve"):
            pc.resolve("${{ secrets.X }}", {}, "step")
        self.assertEqual(pc.read_step("jobs:\n  j:\n    steps:\n      - name: s\n        run: echo hi\n",
                                      "j", "s").run, "echo hi")
        for value in ('"echo hi"', "> folded", "|- kept", "echo ${{ x }}"):
            flow = f"jobs:\n  j:\n    steps:\n      - name: s\n        run: {value}\n"
            with self.subTest(value=value), self.assertRaisesRegex(pc.PretagError, "neither"):
                pc.read_step(flow, "j", "s")

    def test_reader_keeps_lookup_in_the_requested_job_and_accepts_comments(self) -> None:
        workflow = """jobs: # Workflow jobs.
  first: # Selected job.
    steps:
      # A comment between steps is harmless.
      - name: "quoted # step" # trailing comment
        run: echo first
  second:
    steps:
      - name: "quoted # step"
        run: echo second
"""
        self.assertEqual(pc.read_step(workflow, "first", "quoted # step").run, "echo first")
        self.assertEqual(pc.read_step(workflow, "second", "quoted # step").run, "echo second")

    def test_replay_order_accepts_quoted_step_names_and_comments(self) -> None:
        workflows = fixture_workflows()
        original = "      - name: Test active documentation links\n"
        replacement = '      # Check documentation before verifying it.\n      - name: "Test active documentation links" # replayed\n'
        workflows["provenance.yml"] = workflows["provenance.yml"].replace(original, replacement)
        pc.validate_replay(workflows)

    def test_replay_order_ignores_a_same_named_step_in_another_job(self) -> None:
        workflows = fixture_workflows()
        original = "  provenance-verify:\n"
        decoy = """  unrelated:
    steps:
      - name: Test active documentation links
        run: echo unrelated
"""
        workflows["provenance.yml"] = workflows["provenance.yml"].replace(original, decoy + original)
        pc.validate_replay(workflows)

    def test_reader_does_not_use_a_later_jobs_step_as_a_match(self) -> None:
        workflow = """jobs:
  first:
    steps:
      - name: own step
        run: echo first
  second: # another job
    steps:
      - name: other step
        run: echo second
"""
        self.assertEqual(pc.read_step(workflow, "first", "own step").run, "echo first")
        with self.assertRaisesRegex(pc.PretagError, "first has no step"):
            pc.read_step(workflow, "first", "other step")

    def test_reader_rejects_ambiguous_step_names_in_one_job(self) -> None:
        workflow = """jobs:
  j:
    steps:
      - name: one
        run: echo one
      - name: "one" # same name, different spelling
        run: echo two
"""
        with self.assertRaisesRegex(pc.PretagError, "ambiguous step"):
            pc.read_step(workflow, "j", "one")

    def real_workflows(self) -> dict[str, str]:
        return {name: (pc.ROOT / ".github/workflows" / name).read_text()
                for name in {check.workflow for check in pc.CHECKS}}

    def test_replay_rejects_verification_moved_to_a_quoted_neighboring_job(self) -> None:
        workflows = self.real_workflows()
        pc.validate_replay(workflows)
        text = workflows["provenance.yml"]
        found = list(re.finditer(r'^      - name: ["\']?Verify active repository documentation["\']?[ \t]*(?:#.*)?\n', text, re.M))
        self.assertEqual(len(found), 1)
        marker = found[0].group(0)
        for quote in ("'", '"'):
            changed = text.replace(marker, f"  {quote}neighbor{quote}:\n    steps:\n" + marker)
            with self.subTest(quote=quote), self.assertRaisesRegex(pc.PretagError, "has no step"):
                pc.validate_replay({**workflows, "provenance.yml": changed})

    def test_replay_keeps_intervening_unnamed_and_id_first_steps_separate(self) -> None:
        workflows = self.real_workflows()
        text = workflows["provenance.yml"]
        name = "Verify active repository documentation"
        expected = pc.read_step(text, "provenance-verify", name)
        marker = "      - name: Verify authority-start control plane\n"
        self.assertEqual(text.count(marker), 1)
        for head in ("      - run: echo unrelated\n",
                     "      - id: unrelated\n        run: echo unrelated\n",
                     "      - uses: actions/checkout@v4\n",
                     "      - id: unrelated\n        name: unrelated\n        run: echo unrelated\n"):
            changed = text.replace(marker, head + marker)
            with self.subTest(head=head):
                pc.validate_replay({**workflows, "provenance.yml": changed})
                self.assertEqual(pc.read_step(changed, "provenance-verify", name), expected)
                later = pc.read_step(changed.replace(
                    marker, "      - name: later\n        run: echo later\n" + marker),
                    "provenance-verify", "later")
                self.assertEqual(later.position, expected.position + 2)

    def test_replay_rejects_duplicate_names_after_an_id_first_step(self) -> None:
        workflows = self.real_workflows()
        text = workflows["provenance.yml"]
        marker = "  observatory-verify:"
        self.assertEqual(text.count(marker), 1)
        duplicate = ("      - id: duplicate\n"
                     "        name: Verify active repository documentation\n"
                     "        if: steps.authority-phase.outputs.phase == 'active'\n"
                     "        run: echo duplicate\n")
        with self.assertRaisesRegex(pc.PretagError, "ambiguous step"):
            pc.validate_replay({**workflows, "provenance.yml": text.replace(marker, duplicate + marker)})

    def test_reader_keeps_first_fields_in_id_and_run_first_steps(self) -> None:
        workflow = """jobs:
  "j":
    steps:
      - id: selected
        name: one
        run: echo one
      - run: echo two
        name: two
"""
        self.assertEqual(pc.read_step(workflow, "j", "one").id, "selected")
        self.assertEqual(pc.read_step(workflow, "j", "one").position, 0)
        self.assertEqual(pc.read_step(workflow, "j", "two").run, "echo two")
        self.assertEqual(pc.read_step(workflow, "j", "two").position, 1)

    def test_a_malformed_tag_or_commit_refuses(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            for tag, commit in (("0.1.10", COMMIT), ("v0.1.10", "abc")):
                with self.subTest(tag=tag, commit=commit), self.assertRaises(pc.PretagError):
                    pc.Runner(Path(temporary), tag, commit, Path(temporary))


if __name__ == "__main__":
    unittest.main()
