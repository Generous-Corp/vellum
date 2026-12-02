#!/usr/bin/env python3
"""Tests for scripts/sterile_proof_vm.py on a fake runner layout."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "sterile_proof_vm.py"
SPEC = importlib.util.spec_from_file_location("sterile_proof_vm", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)

STEP_SCRIPT = "0f8c8a52-6f0e-4b1a-9d55-3c2b1a0e9f7d.sh"


def write_env(path: Path, environment: dict[str, str]) -> None:
    path.write_bytes(b"".join(f"{key}={value}".encode() + b"\0"
                              for key, value in environment.items()))


class Layout:
    """_work/{vellum/vellum (checkout), _temp, _tool} plus a fake HOME."""

    def __init__(self, root: Path) -> None:
        self.work = root / "_work"
        self.runner_workspace = self.work / "vellum"
        self.workspace = self.runner_workspace / "vellum"
        self.temp = self.work / "_temp"
        self.quarantine = self.work / "_vellum-sterile-quarantine-1"
        self.stage = self.temp / "vellum-sterile-vm"
        self.home = root / "home"
        for directory in (self.workspace / ".git", self.workspace / "scripts",
                          self.workspace / "build-gpu", self.temp / "_runner_file_commands",
                          self.temp / "_github_workflow", self.temp / "sdk-first",
                          self.temp / "vellum-mirror-deps", self.stage, self.home):
            directory.mkdir(parents=True)
        (self.workspace / "scripts/build_sdk_artifact.py").write_text("")
        (self.workspace / "build-gpu/libvellum-gpu.dylib").write_text("")
        (self.temp / "sdk-first/vellum-sdk.tar.gz").write_text("")
        (self.temp / "skia.tar.gz").write_text("")
        (self.temp / STEP_SCRIPT).write_text("")
        (self.temp / "_runner_file_commands/set_env_1").write_text("")
        self.baseline = {
            "HOME": str(self.home),
            "TMPDIR": str(root / "tmp"),
            "PATH": "/usr/bin:/bin",
            "GITHUB_WORKSPACE": str(self.workspace),
            "RUNNER_TEMP": str(self.temp),
            "GITHUB_ENV": str(self.temp / "_runner_file_commands/set_env_0"),
            "GITHUB_ACTION": "__run",
            "VELLUM_UNLISTED_TEST_POLICY": "gpu",
        }
        self.baseline_file = self.stage / "baseline.env"
        write_env(self.baseline_file, self.baseline)
        self.receipt = self.stage / "quarantine.json"
        # What the proof job's environment looks like after the build.
        self.proof_env = {
            **self.baseline,
            "PATH": f"{self.work}/_tool/node/bin:/usr/bin:/bin",
            "VELLUM_SKIA_ARCHIVE": str(self.temp / "skia.tar.gz"),
            "VELLUM_MIRROR_DEPS_DIR": str(self.temp / "vellum-mirror-deps"),
            "GITHUB_ENV": str(self.temp / "_runner_file_commands/set_env_9"),
            "GITHUB_ACTION": "sterile-seal",
        }

    def seal_args(self) -> list[str]:
        return ["seal", "--workspace", str(self.workspace), "--runner-temp", str(self.temp),
                "--runner-workspace", str(self.runner_workspace),
                "--quarantine", str(self.quarantine), "--keep", "vellum-sterile-vm",
                "--baseline", str(self.baseline_file), "--receipt", str(self.receipt)]

    def journey_env(self, **sets: str) -> dict[str, str]:
        fresh_home, fresh_tmp = self.stage / "home", self.stage / "tmp"
        fresh_home.mkdir(exist_ok=True)
        fresh_tmp.mkdir(exist_ok=True)
        return tool.journey_environment(self.baseline, self.proof_env, sets, fresh_home, fresh_tmp)


def quiet(function, *args):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
        status = function(*args)
    return status, err.getvalue()


class SterileProofVmTest(unittest.TestCase):
    def setUp(self) -> None:
        if os.getuid() == 0:
            self.skipTest("root reads a mode-000 directory")
        self.directory = tempfile.TemporaryDirectory()
        self.layout = Layout(Path(self.directory.name).resolve())
        self.no_processes = mock.patch.object(tool, "process_table", return_value=[])
        self.no_processes.start()

    def tearDown(self) -> None:
        self.no_processes.stop()
        if self.layout.quarantine.exists():
            self.layout.quarantine.chmod(0o700)
        self.directory.cleanup()

    def seal(self) -> int:
        with mock.patch.dict(os.environ, self.layout.proof_env, clear=True):
            status, err = quiet(tool.main, self.layout.seal_args())
        self.assertEqual(status, 0, err)
        return status

    def sealed_findings(self, environment: dict[str, str] | None = None) -> list[dict[str, str]]:
        receipt = tool.load_receipt(self.layout.receipt)
        environment = self.layout.journey_env() if environment is None else environment
        return tool.isolation_findings(receipt, environment, self.layout.baseline, sealed=True)

    def test_seal_leaves_a_fresh_job_view_and_restore_puts_it_back(self) -> None:
        layout = self.layout
        self.seal()
        receipt = tool.load_receipt(layout.receipt)
        self.assertEqual(receipt["state"], "sealed")
        self.assertEqual(set(receipt["negative_control"]),
                         {"build-output-reachable", "checkout-present", "env-leak"})
        self.assertEqual(list(layout.workspace.iterdir()), [])
        self.assertEqual(sorted(entry.name for entry in layout.temp.iterdir()),
                         sorted([STEP_SCRIPT, "_github_workflow", "_runner_file_commands",
                                 "vellum-sterile-vm"]))
        with self.assertRaises(PermissionError):
            os.listdir(layout.quarantine)
        self.assertEqual(self.sealed_findings(), [])

        status, err = quiet(tool.main, ["restore", "--receipt", str(layout.receipt)])
        self.assertEqual(status, 0, err)
        self.assertFalse(layout.quarantine.exists())
        self.assertTrue((layout.workspace / "build-gpu/libvellum-gpu.dylib").is_file())
        self.assertTrue((layout.temp / "sdk-first/vellum-sdk.tar.gz").is_file())
        self.assertTrue((layout.temp / "skia.tar.gz").is_file())

    def test_negative_control_refuses_a_check_that_cannot_see_the_checkout(self) -> None:
        layout = self.layout
        (layout.workspace / ".git").rmdir()
        with mock.patch.dict(os.environ, layout.proof_env, clear=True):
            status, err = quiet(tool.main, layout.seal_args())
        self.assertEqual(status, 2)
        self.assertIn("negative control did not fail closed", err)
        self.assertIn("checkout-present", err)
        # Nothing moved.
        self.assertFalse(layout.quarantine.exists())
        self.assertTrue((layout.workspace / "build-gpu").is_dir())

    def test_negative_control_refuses_an_environment_it_cannot_see_leak(self) -> None:
        layout = self.layout
        with mock.patch.dict(os.environ, layout.journey_env(), clear=True):
            status, err = quiet(tool.main, layout.seal_args())
        self.assertEqual(status, 2)
        self.assertIn("env-leak", err)
        self.assertFalse(layout.quarantine.exists())

    def test_a_reachable_build_output_is_found(self) -> None:
        self.seal()
        (self.layout.temp / "sdk-first").mkdir()
        self.assertEqual([f["rule"] for f in self.sealed_findings()], ["build-output-reachable"])

    def test_a_file_in_the_empty_workspace_is_found(self) -> None:
        self.seal()
        (self.layout.workspace / "CMakeLists.txt").write_text("")
        self.assertEqual([f["rule"] for f in self.sealed_findings()], ["build-output-reachable"])

    def test_a_readable_quarantine_is_found(self) -> None:
        self.seal()
        self.layout.quarantine.chmod(0o700)
        self.assertEqual([f["rule"] for f in self.sealed_findings()], ["quarantine-readable"])

    def test_a_checkout_in_a_searched_root_is_found(self) -> None:
        self.seal()
        other = self.layout.runner_workspace / "copy"
        (other / ".git").mkdir(parents=True)
        (other / "provenance").mkdir()
        (other / "provenance/pulp-extraction.json").write_text("{}")
        self.assertEqual([f["rule"] for f in self.sealed_findings()], ["checkout-present"])

    def test_each_environment_leak_is_found(self) -> None:
        self.seal()
        layout = self.layout
        clean = layout.journey_env()
        cases = {
            "proof variable": {**clean, "VELLUM_SKIA_ARCHIVE": "/elsewhere/skia.tar.gz"},
            "moved path": {**clean, "CMAKE_PREFIX_PATH": str(layout.temp / "sdk-first")},
            "below the workspace": {**clean, "SOME_DIR": str(layout.workspace / "build-gpu")},
            "quarantine": {**clean, "SOME_DIR": str(layout.quarantine)},
            "original HOME": {**clean, "HOME": layout.baseline["HOME"]},
            "original TMPDIR": {**clean, "TMPDIR": layout.baseline["TMPDIR"]},
            "no TMPDIR": {key: value for key, value in clean.items() if key != "TMPDIR"},
            "PATH": {**clean, "PATH": layout.proof_env["PATH"]},
        }
        for name, environment in cases.items():
            with self.subTest(name):
                self.assertEqual([f["rule"] for f in self.sealed_findings(environment)], ["env-leak"])
        # The empty workspace itself and the separate job's variables are fine.
        allowed = {**clean, "GITHUB_WORKSPACE": str(layout.workspace),
                   "VELLUM_STERILE_ROOT": str(layout.stage / "sterile")}
        self.assertEqual(self.sealed_findings(allowed), [])

    def test_a_live_build_process_is_found_but_not_this_commands_own_shell(self) -> None:
        self.seal()
        receipt = tool.load_receipt(self.layout.receipt)
        uid = os.getuid()
        rows = [
            (100, 1, uid, f"/bin/bash -e {self.layout.temp}/{STEP_SCRIPT}"),
            (101, 100, uid, "python3 sterile_proof_vm.py exec"),
            (200, 1, uid, f"{self.layout.temp}/sdk-first/bin/vellum serve"),
            (300, 1, uid + 1, f"{self.layout.temp}/sdk-first/bin/other-user"),
        ]
        findings = tool.isolation_findings(receipt, self.layout.journey_env(), self.layout.baseline,
                                           sealed=True, rows=rows, self_pid=101)
        self.assertEqual([f["rule"] for f in findings], ["build-process-alive"])
        self.assertIn("pid 200", findings[0]["detail"])

    def test_journey_environment_is_the_starting_one_plus_the_journey_variables(self) -> None:
        layout = self.layout
        environment = layout.journey_env(VELLUM_RELEASE_ARCHIVE="vellum-sdk.tar.gz")
        self.assertNotIn("VELLUM_SKIA_ARCHIVE", environment)
        self.assertEqual(environment["PATH"], "/usr/bin:/bin")
        self.assertEqual(environment["GITHUB_ENV"], layout.proof_env["GITHUB_ENV"])
        self.assertEqual(environment["GITHUB_ACTION"], "sterile-seal")
        self.assertEqual(environment["VELLUM_RELEASE_ARCHIVE"], "vellum-sdk.tar.gz")
        self.assertEqual(environment["HOME"], str(layout.stage / "home"))
        with self.assertRaises(tool.SterileError):
            layout.journey_env(VELLUM_MIRROR_DEPS_DIR="/x")

    def test_quarantine_inside_a_searched_root_is_refused(self) -> None:
        layout = self.layout
        arguments = layout.seal_args()
        arguments[arguments.index("--quarantine") + 1] = str(layout.runner_workspace / "q")
        with mock.patch.dict(os.environ, layout.proof_env, clear=True):
            status, err = quiet(tool.main, arguments)
        self.assertEqual(status, 2)
        self.assertIn("overlaps searched root", err)

    def test_exec_runs_in_the_fresh_environment_and_refuses_a_leak(self) -> None:
        layout = self.layout
        self.seal()
        (layout.stage / "home").mkdir()
        (layout.stage / "tmp").mkdir()
        report = layout.stage / "check.json"
        base = [sys.executable, "-I", str(SCRIPT), "exec", "--baseline", str(layout.baseline_file),
                "--receipt", str(layout.receipt), "--home", str(layout.stage / "home"),
                "--tmpdir", str(layout.stage / "tmp"), "--report", str(report)]
        probe = ["--", sys.executable, "-I", "-c",
                 "import json,os; print(json.dumps(dict(os.environ)))"]
        environment = {**layout.proof_env, "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        environment.pop("VELLUM_SKIA_ARCHIVE")
        environment.pop("VELLUM_MIRROR_DEPS_DIR")
        completed = subprocess.run([*base, "--set", "VELLUM_RELEASE_ARCHIVE=a.tar.gz", *probe],
                                   env=environment, text=True, capture_output=True, check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        seen = json.loads(completed.stdout)
        self.assertEqual(seen["PATH"], "/usr/bin:/bin")
        self.assertEqual(seen["HOME"], str(layout.stage / "home"))
        self.assertEqual(seen["VELLUM_RELEASE_ARCHIVE"], "a.tar.gz")
        self.assertNotIn("VELLUM_SKIA_ARCHIVE", seen)
        # A build output put back where the journey can reach it stops exec.
        (layout.workspace / "build-gpu").mkdir()
        completed = subprocess.run([*base, *probe], env=environment, text=True,
                                   capture_output=True, check=False)
        self.assertEqual(completed.returncode, 3)
        self.assertIn("build-output-reachable", completed.stderr)
        self.assertEqual([entry["ok"] for entry in json.loads(report.read_text())], [True, False])


if __name__ == "__main__":
    unittest.main()
