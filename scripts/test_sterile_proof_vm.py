#!/usr/bin/env python3
"""Tests for scripts/sterile_proof_vm.py on a fake runner layout."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "sterile_proof_vm.py"
SPEC = importlib.util.spec_from_file_location("sterile_proof_vm", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)

STEP_SCRIPT = "0f8c8a52-6f0e-4b1a-9d55-3c2b1a0e9f7d.sh"
START, LATER = "Sun Dec 27 10:00:00 2026", "Sun Dec 27 11:00:00 2026"
RUNNER = (50, START)
# The runner (50, recorded before checkout), the step's shell, this command,
# and what a pipeline of the same step runs beside it.
OWN_ROWS = [
    (50, 1, os.getuid(), START, "/r/bin/Runner.Worker"),
    (100, 50, os.getuid(), LATER, f"/bin/bash -e /r/_temp/{STEP_SCRIPT}"),
    (101, 100, os.getuid(), LATER, "python3 sterile_proof_vm.py"),
    (102, 100, os.getuid(), LATER, "awk {print $1}"),
]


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
        self.tools = self.work / "_tool"
        self.shared = root / "shared"
        for directory in (self.workspace / ".git", self.workspace / "scripts",
                          self.workspace / "build-gpu", self.temp / "_runner_file_commands",
                          self.temp / "_github_workflow", self.temp / "sdk-first",
                          self.temp / "vellum-mirror-deps", self.stage, self.tools / "python/3.12",
                          self.home / "Library/Caches", self.shared):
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
            "RUNNER_TOOL_CACHE": str(self.tools),
            "GITHUB_ENV": str(self.temp / "_runner_file_commands/set_env_0"),
            "GITHUB_ACTION": "__run",
            "VELLUM_UNLISTED_TEST_POLICY": "gpu",
        }
        self.baseline_file = self.stage / "baseline.env"
        write_env(self.baseline_file, self.baseline)
        self.receipt = self.stage / "quarantine.json"
        (self.home / ".zshrc").write_text("")
        self.diag = root / "_diag"
        for path in (self.home / "Library/state.db", self.tools / "python/3.12/lib/os.py",
                     self.diag / "Worker.log"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("")
        self.outside = self.stage / "outside.json"
        self.record()
        # The job installs its browser after that.
        self.browser = self.tools / "chromium/151/arm64/Chrome.app"
        self.executable = self.browser / "Contents/MacOS/Chrome"
        self.executable.parent.mkdir(parents=True)
        self.executable.write_text("browser")
        self.browser_record = self.stage / "browser.json"
        quiet(tool.main, ["record", "--browser", str(self.executable), "--output", str(self.browser_record)])
        self.processes = self.stage / "processes.txt"
        self.processes.write_text(f"   50 {START}\n   50 {START}\n   60 {START}\n")
        # What the proof job's environment looks like after the build.
        self.proof_env = {
            **self.baseline,
            "PATH": f"{self.work}/_tool/node/bin:/usr/bin:/bin",
            "VELLUM_SKIA_ARCHIVE": str(self.temp / "skia.tar.gz"),
            "VELLUM_MIRROR_DEPS_DIR": str(self.temp / "vellum-mirror-deps"),
            "GITHUB_ENV": str(self.temp / "_runner_file_commands/set_env_9"),
            "GITHUB_ACTION": "sterile-seal",
        }

    def record(self) -> None:
        roots = [self.home, self.shared, self.tools, self.work]
        spare = [self.temp, self.runner_workspace, self.diag]
        self.outside.write_text(json.dumps({"roots": [str(root) for root in roots],
                                            "spare": [str(path) for path in spare],
                                            **tool.snapshot(roots, spare)}))

    def seal_args(self) -> list[str]:
        return ["seal", "--workspace", str(self.workspace), "--runner-temp", str(self.temp),
                "--runner-workspace", str(self.runner_workspace),
                "--quarantine", str(self.quarantine), "--keep", "vellum-sterile-vm",
                "--baseline", str(self.baseline_file), "--processes", str(self.processes),
                "--outside", str(self.outside), "--browser", str(self.executable),
                "--browser-record", str(self.browser_record),
                "--receipt", str(self.receipt)]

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
        # Never this machine's processes, and never a signal to one.
        self.no_processes = mock.patch.object(tool, "process_table", return_value=list(OWN_ROWS))
        self.no_files = mock.patch.object(tool, "open_paths", side_effect=lambda: {
            row[0]: {"/"} for row in [*OWN_ROWS, (200,)]})
        self.no_signal = mock.patch.object(tool.os, "kill", side_effect=AssertionError("a real signal"))
        self.self_pid = mock.patch.object(tool.os, "getpid", return_value=101)
        self.no_wait = mock.patch.object(tool.time, "sleep")
        self.no_wait.start()
        self.rows = self.no_processes.start()
        self.no_files.start()
        self.no_signal.start()
        self.self_pid.start()
        self.patches = [self.no_wait, self.no_processes, self.no_files, self.no_signal, self.self_pid]

    def tearDown(self) -> None:
        for patch in self.patches:
            patch.stop()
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
        found = receipt["negative_control"]
        self.assertEqual({finding["rule"] for finding in found},
                         {"build-output-reachable", "checkout-present", "env-leak",
                          "path-differs", "proof-variable"})
        self.assertEqual({finding["detail"] for finding in found
                          if finding["rule"] == "build-output-reachable"},
                         {move["source"] for move in receipt["moves"]})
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
        no_variable = {key: value for key, value in layout.proof_env.items()
                       if key not in ("VELLUM_SKIA_ARCHIVE", "VELLUM_MIRROR_DEPS_DIR")}
        for environment, rule in ((no_variable, "proof-variable"),
                                  ({**layout.proof_env, "PATH": layout.baseline["PATH"]}, "path-differs")):
            with self.subTest(rule), mock.patch.dict(os.environ, environment, clear=True):
                status, err = quiet(tool.main, layout.seal_args())
                self.assertEqual(status, 2)
                self.assertIn(f"it found no ['{rule}']", err)
                self.assertFalse(layout.quarantine.exists())

    def test_negative_control_needs_a_finding_for_every_path_it_moves(self) -> None:
        layout = self.layout
        real = tool.isolation_findings
        blind = str(layout.temp / "skia.tar.gz")
        with mock.patch.object(tool, "isolation_findings", side_effect=lambda *a, **k: [
                finding for finding in real(*a, **k) if finding["detail"] != blind]), \
                mock.patch.dict(os.environ, layout.proof_env, clear=True):
            status, err = quiet(tool.main, layout.seal_args())
        self.assertEqual(status, 2)
        self.assertIn(f"it found no ['{blind}']", err)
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
            "proof variable (proof-variable)": {**clean, "VELLUM_SKIA_ARCHIVE": "/elsewhere/skia.tar.gz"},
            "moved path": {**clean, "CMAKE_PREFIX_PATH": str(layout.temp / "sdk-first")},
            "below the workspace": {**clean, "SOME_DIR": str(layout.workspace / "build-gpu")},
            "quarantine": {**clean, "SOME_DIR": str(layout.quarantine)},
            "original HOME": {**clean, "HOME": layout.baseline["HOME"]},
            "original TMPDIR": {**clean, "TMPDIR": layout.baseline["TMPDIR"]},
            "no TMPDIR": {key: value for key, value in clean.items() if key != "TMPDIR"},
            "PATH (path-differs)": {**clean, "PATH": layout.proof_env["PATH"]},
        }
        for name, environment in cases.items():
            with self.subTest(name):
                rule = name.partition("(")[2].rstrip(")") or "env-leak"
                self.assertEqual([f["rule"] for f in self.sealed_findings(environment)], [rule])
        # The empty workspace itself and the separate job's variables are fine.
        allowed = {**clean, "GITHUB_WORKSPACE": str(layout.workspace),
                   "VELLUM_STERILE_ROOT": str(layout.stage / "sterile")}
        self.assertEqual(self.sealed_findings(allowed), [])

    def leftovers(self, rows: list, opened: dict | None = None, before: float | None = None) -> list[str]:
        return tool.leftover_processes(
            [str(self.layout.temp / "sdk-first")], (RUNNER, {RUNNER, (60, START)}), before,
            rows=[*OWN_ROWS, *rows], opened={**{row[0]: {"/"} for row in rows}, **(opened or {})}, self_pid=101)

    def test_a_leftover_process_is_found_by_command_open_file_or_start(self) -> None:
        uid, tree = os.getuid(), f"{self.layout.temp}/sdk-first"
        server = (201, 1, uid, LATER, "/usr/bin/python3 -m http.server")
        service = (202, 1, uid, LATER, "/System/Library/Frameworks/x.framework/mdworker")
        old = (60, 1, uid, START, "/usr/bin/helper")  # there before checkout
        cases = [
            ("nothing else runs", None, {}, []),
            ("named in the command", (200, 1, uid, LATER, f"{tree}/bin/vellum serve"), {}, ["pid 200 vellum"]),
            ("working directory", server, {201: {tree}}, ["pid 201 python3"]),
            ("open file", server, {201: {f"{tree}/log"}}, ["pid 201 python3"]),
            ("uses no tree, but the job started it", server, {201: {tree + "-other"}}, ["pid 201 python3"]),
            ("a service of macOS", service, {}, []),
            ("a service with a build file open", service, {202: {tree}}, ["pid 202 mdworker"]),
            ("there before checkout", old, {}, []),
            ("there before, with a build file open", old, {60: {f"{tree}/x"}}, ["pid 60 helper"]),
            ("its pid was used again", (60, 1, uid, LATER, "/usr/bin/helper"), {}, ["pid 60 helper"]),
            ("another user's", (203, 1, uid + 1, LATER, f"{tree}/bin/x"), {}, []),
        ]
        for name, row, opened, expected in cases:
            with self.subTest(name):
                self.assertEqual(self.leftovers([row] if row else [], opened), expected)
        # At exec, what started after the second of the seal is the journey's,
        # unless it uses a build tree.
        second = time.mktime(time.strptime(LATER, tool.PS_START))
        self.assertEqual(self.leftovers([server], before=second - 0.5), [])
        self.assertEqual(self.leftovers([server], before=second + 0.5), ["pid 201 python3"])
        self.assertEqual(self.leftovers([server], {201: {tree}}, before=second - 0.5), ["pid 201 python3"])

    def test_processes_are_not_judged_without_the_recorded_runner(self) -> None:
        for runner in ((999, START), (50, LATER)):  # not an ancestor; another process with its pid
            with self.assertRaisesRegex(tool.SterileError, "not started by the recorded runner"):
                tool.leftover_processes(["/x"], (runner, {runner, RUNNER}), rows=list(OWN_ROWS), opened={},
                                        self_pid=101)
        for text in ("", f"50 {START}\n", f"50 {START}\n51 {START}\n", "50\n50\n"):
            self.layout.processes.write_text(text)
            with self.assertRaises(tool.SterileError):
                tool.read_processes(self.layout.processes)

    def refused_seal(self, message: str) -> None:
        with mock.patch.dict(os.environ, self.layout.proof_env, clear=True):
            status, err = quiet(tool.main, self.layout.seal_args())
        self.assertEqual(status, 2)
        self.assertIn(message, err)

    def test_seal_waits_for_a_process_to_end_and_refuses_one_that_stays(self) -> None:
        layout = self.layout
        process = (200, 1, os.getuid(), LATER, f"{layout.temp}/sdk-first/bin/vellum serve")
        self.rows.return_value = [*OWN_ROWS, process]
        with mock.patch.object(tool, "SETTLE_SECONDS", 0):
            self.refused_seal("the job left processes running: pid 200 vellum")
        self.assertFalse(layout.quarantine.exists())
        self.rows.side_effect = [[*OWN_ROWS, process], list(OWN_ROWS), list(OWN_ROWS)]
        self.seal()
        quiet(tool.main, ["restore", "--receipt", str(layout.receipt)])
        # One that appears while the files move.
        self.rows.side_effect = [list(OWN_ROWS), [*OWN_ROWS, process]]
        self.refused_seal("the job left processes running: pid 200 vellum")
        self.assertNotEqual(tool.load_receipt(layout.receipt)["state"], "sealed")

    @unittest.skipUnless(shutil.which("lsof") and shutil.which("ps"), "ps and lsof are required")
    def test_the_real_tables_show_this_process_and_an_incomplete_one_is_refused(self) -> None:
        real = (self.no_processes, self.no_files, self.self_pid)
        for patch in real:
            patch.stop()
        try:
            rows = {row[0]: row for row in tool.process_table()}
            time.strptime(rows[os.getpid()][3], tool.PS_START)
            self.assertIn(os.path.realpath(os.getcwd()), tool.open_paths()[os.getpid()])
            for code, output in ((1, f"p{os.getpid()}\nfcwd\nn/x\n"), (0, "p1\nfcwd\nn/x\n"), (0, ""),
                                 (0, f"p{os.getpid()}\nf3\nn/x\n")):
                answer = mock.Mock(returncode=code, stdout=output)
                with mock.patch.object(tool.subprocess, "run", return_value=answer), \
                        self.assertRaisesRegex(tool.SterileError, "no complete answer"):
                    tool.open_paths()
        finally:
            for patch in real:
                patch.start()

    def test_what_the_job_added_outside_is_moved_wherever_it_is_and_put_back(self) -> None:
        layout = self.layout
        left = [layout.home / ".npm", layout.shared / "marker", layout.home / "Library/Caches/clang",
                layout.tools / "python/3.12/lib/added.py",  # inside a tool that was there
                layout.tools / "python/3.13", layout.tools / "node",
                layout.tools / "chromium/151/arm64.complete", layout.browser.parent / "output.so"]
        for path in left:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("built")
        # Its own runner's log changes all the time.
        (layout.diag / "Worker.log").write_text("more")
        with mock.patch.object(tool, "JOB_FILES", (r"mark.r", r"~/Library/Caches/clang")):
            self.seal()
        receipt = tool.load_receipt(layout.receipt)
        self.assertEqual({move["source"] for move in receipt["moves"] if move["kind"] == "outside"},
                         {str(path) for path in left})
        self.assertEqual([path for path in left if path.exists()], [])
        self.assertTrue(layout.executable.exists() and (layout.tools / "python/3.12/lib/os.py").exists())
        status, err = quiet(tool.main, ["restore", "--receipt", str(layout.receipt)])
        self.assertEqual((status, [path for path in left if not path.exists()]), (0, []), err)
        self.assertFalse(layout.quarantine.exists())

    def test_a_process_that_cannot_be_looked_into_is_refused_after_it_had_time_to_end(self) -> None:
        old, dead = (60, 1, os.getuid(), START, "/usr/bin/helper"), (61, 1, os.getuid(), LATER, "<defunct>")
        recorded = (RUNNER, {RUNNER, (60, START), (61, LATER)})
        tables = {row[0]: {"/"} for row in OWN_ROWS}
        self.rows.return_value = [*OWN_ROWS, old, dead]
        with mock.patch.object(tool, "open_paths", return_value=tables):
            self.assertEqual(tool.leftover_processes(["/x"], recorded),
                             ["pid 60 (its open files cannot be read)"])
        with mock.patch.object(tool, "open_paths", side_effect=[tables, {**tables, 60: {"/"}}]):
            self.assertEqual(tool.leftover_processes(["/x"], recorded), [])

    def test_what_may_be_the_jobs_or_macos_own_is_refused_unless_it_is_listed(self) -> None:
        layout = self.layout
        changed, added = layout.home / "Library/state.db", layout.shared / "scratch/cache"
        changed.write_text("more")
        added.parent.mkdir()
        added.write_text("")
        message = "files that may be the job's or macOS's own: "
        self.refused_seal(f"{message}{[str(changed), str(added.parent)]}")
        self.assertFalse(layout.quarantine.exists())
        with mock.patch.object(tool, "SYSTEM_FILES", (r"~/Library/state\.db", r"scratch")):
            self.seal()
            receipt = tool.load_receipt(layout.receipt)
            self.assertEqual(receipt["system"], [str(changed), str(added.parent)])
            self.assertTrue(added.exists())
            quiet(tool.main, ["restore", "--receipt", str(layout.receipt)])
        for patterns in ((r"~/Library/state", r"scratch"), (r"Library/state\.db", r"~/scratch")):
            with self.subTest(patterns), mock.patch.object(tool, "SYSTEM_FILES", patterns):
                self.refused_seal(message)  # a whole name, below its own root
        with mock.patch.object(tool, "SYSTEM_FILES", (r"~/Library/.*", r"scratch")):
            named = layout.tools / "com.apple.y"  # a directory of the job, a name of macOS
            named.write_text("")
            self.refused_seal(f"{message}{[str(named)]}")
        with mock.patch.object(tool, "JOB_FILES", (r"~/Library/state\.db", r"scratch", r"com\.apple\.y")):
            self.refused_seal(f"there before the job changed: {[str(changed)]}")  # no move takes that away

    def test_another_users_file_is_refused_when_the_journey_could_read_it(self) -> None:
        layout = self.layout
        path = layout.shared / "root-made"
        path.write_text("")
        outside = tool.Outside(json.loads(layout.outside.read_text()), layout.baseline, [layout.browser])
        with mock.patch.object(tool.os, "getuid", return_value=os.getuid() + 1), \
                mock.patch.object(tool, "JOB_FILES", (r"root-made",)):  # it could not be moved
            self.assertIn(str(path), outside.scan(time.time() + 60)["ambiguous"])
            path.chmod(0)
            self.assertNotIn(str(path), outside.scan(time.time() + 60)["ambiguous"])

    def test_a_new_directory_moves_only_when_everything_in_it_is_the_jobs(self) -> None:
        layout = self.layout
        foreign = layout.tools / "node/lib/installed"
        foreign.parent.mkdir(parents=True)
        foreign.write_text("")
        real = os.lstat

        def lstat(path):
            status = real(path)
            if str(path) != str(foreign):
                return status
            return mock.Mock(wraps=status, st_uid=os.getuid() + 1, **{
                name: getattr(status, name) for name in dir(status) if name.startswith("st_") and name != "st_uid"})

        with mock.patch.object(tool.os, "lstat", lstat):
            self.refused_seal(f"may be the job's or macOS's own: ['{foreign}']")
            with mock.patch.object(tool, "JOB_FILES", (r"python.*", r"node", r"node/lib/installed")):
                self.refused_seal(f"may be the job's or macOS's own: ['{foreign}']")  # no name makes it the job's
        self.assertTrue(foreign.exists())
        self.assertFalse(layout.quarantine.exists())
        service = layout.tools / "node/com.apple.x"
        service.write_text("")
        self.refused_seal(f"may be the job's or macOS's own: ['{service}']")
        service.unlink()
        self.seal()
        self.assertFalse(foreign.exists())

    def test_nothing_moves_around_a_directory_that_cannot_be_listed(self) -> None:
        layout = self.layout
        closed = layout.tools / "node/cache/closed"
        closed.mkdir(parents=True)
        closed.chmod(0)
        built = layout.workspace / "build-gpu/closed"
        try:
            with mock.patch.object(tool, "JOB_FILES", (r"node",)):  # no name says what is in it
                self.refused_seal(f"may be the job's or macOS's own: ['{closed}']")
            self.assertFalse(layout.quarantine.exists())
            closed.chmod(0o700)
            built.mkdir()
            built.chmod(0)
            self.refused_seal("reachable by another name: ['workspace/build-gpu/closed']")
            quiet(tool.main, ["restore", "--receipt", str(layout.receipt)])
        finally:
            closed.chmod(0o700)
            built.chmod(0o700)

    def test_a_directory_that_hides_a_readable_file_is_refused(self) -> None:
        layout = self.layout
        hiding = layout.home / "hiding"
        hiding.mkdir()
        (hiding / "output").write_text("")
        layout.record()  # it was there before the job, so the job may have written into it
        try:
            hiding.chmod(0o300)
            self.refused_seal(f"cannot be listed but can be read from: ['{hiding}']")
            hiding.chmod(0)  # closed altogether
            self.assertEqual(tool.snapshot([hiding])["hidden"], [])
            hiding.chmod(0o300)
            with mock.patch.object(tool, "SYSTEM_FILES", (r"~/hiding",)):
                self.seal()
        finally:
            hiding.chmod(0o700)

    def test_seal_refuses_what_it_cannot_take_away(self) -> None:
        layout = self.layout
        tool_file = layout.tools / "python/3.12/lib/os.py"
        with self.subTest("a file changed in place"):
            tool_file.write_text("patched")
            self.refused_seal(f"files that were there before the job changed: ['{tool_file}']")
            self.assertFalse(layout.quarantine.exists())
            layout.record()
        with self.subTest("another name of a moved file, where nothing is recorded"):
            unseen = layout.diag / "libvellum.dylib"
            os.link(layout.workspace / "build-gpu/libvellum-gpu.dylib", unseen)
            os.link(layout.temp / "skia.tar.gz", layout.temp / "sdk-first/skia.tar.gz")  # both move
            self.refused_seal("reachable by another name: ['workspace/build-gpu/libvellum-gpu.dylib']")
            self.assertNotEqual(tool.load_receipt(layout.receipt)["state"], "sealed")
            quiet(tool.main, ["restore", "--receipt", str(layout.receipt)])
            unseen.unlink()
        with self.subTest("a file that appears during the moves"):
            late = layout.home / "late"
            scans = []

            def scan(outside, cutoff, original=tool.Outside.scan):
                if scans:
                    late.write_text("")
                scans.append(cutoff)
                return original(outside, cutoff + 60 if late.exists() else cutoff)

            with mock.patch.object(tool.Outside, "scan", scan):
                self.refused_seal(f"outside the build remain: ['{late}']")
            quiet(tool.main, ["restore", "--receipt", str(layout.receipt)])
            late.unlink()
        with self.subTest("a file added to the browser"):
            (layout.browser / "Contents/added.dylib").write_text("")
            self.refused_seal("the installed browser changed since it was recorded")

    def test_a_stopped_seal_is_undone_from_the_disk(self) -> None:
        layout = self.layout
        real, moved = os.rename, []

        def rename(source: str, destination: str) -> None:
            real(source, destination)
            moved.append(source)
            if len(moved) == 2:
                raise KeyboardInterrupt  # the step's time limit, before anything is written down

        with mock.patch.object(tool.os, "rename", rename), self.assertRaises(KeyboardInterrupt), \
                mock.patch.dict(os.environ, layout.proof_env, clear=True):
            quiet(tool.main, layout.seal_args())
        receipt = tool.load_receipt(layout.receipt)
        self.assertEqual([move["done"] for move in receipt["moves"]], [False] * len(receipt["moves"]))
        self.assertFalse(Path(moved[0]).exists() or Path(moved[1]).exists())
        status, err = quiet(tool.main, ["restore", "--receipt", str(layout.receipt)])
        self.assertEqual((status, tool.load_receipt(layout.receipt)["state"]), (0, "restored"), err)
        self.assertTrue(all(os.path.lexists(move["source"]) for move in receipt["moves"]))
        # A path in neither place, or in both, is named and not called restored.
        self.seal()
        layout.quarantine.chmod(0o700)
        (layout.quarantine / "temp/skia.tar.gz").unlink()
        (layout.temp / "sdk-first").mkdir()
        status, err = quiet(tool.main, ["restore", "--receipt", str(layout.receipt)])
        self.assertEqual((status, tool.load_receipt(layout.receipt)["state"]), (1, "restore-incomplete"))
        self.assertIn("skia.tar.gz is in neither place", err)
        self.assertIn("sdk-first exists again", err)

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
        report = layout.stage / "check.json"
        base = ["exec", "--baseline", str(layout.baseline_file), "--processes", str(layout.processes),
                "--outside", str(layout.outside), "--step", "digest", "--receipt", str(layout.receipt), "--home", str(layout.stage / "home"),
                "--tmpdir", str(layout.stage / "tmp"), "--report", str(report)]

        def run(*sets: str) -> tuple[int, str, mock.Mock]:
            with mock.patch.dict(os.environ, layout.proof_env, clear=True), \
                    mock.patch.object(os, "execvpe") as execute:
                status, err = quiet(tool.main, [*base, *sets, "--", "shasum", "x"])
            return status, err, execute

        _status, _err, execute = run("--set", "VELLUM_RELEASE_ARCHIVE=a.tar.gz")
        (program, arguments, seen), _keywords = execute.call_args
        self.assertEqual((program, arguments), ("shasum", ["shasum", "x"]))
        self.assertEqual(seen["PATH"], "/usr/bin:/bin")
        self.assertEqual({seen["HOME"], seen["CFFIXED_USER_HOME"]}, {str(layout.stage / "home")})
        self.assertEqual(seen["VELLUM_RELEASE_ARCHIVE"], "a.tar.gz")
        self.assertNotIn("VELLUM_SKIA_ARCHIVE", seen)
        # A process the build left stops exec, and so does a build output put
        # back where the journey can reach it.
        self.rows.return_value = [*OWN_ROWS, (200, 1, os.getuid(), START, f"{layout.quarantine}/temp/x")]
        status, err, execute = run()
        self.assertEqual((status, execute.called), (3, False))
        self.assertIn("build-process-alive: pid 200", err)
        self.rows.return_value = list(OWN_ROWS)
        # So does a file from before the seal that nothing planned to move.
        with mock.patch.object(tool, "born", return_value=0.0):
            (layout.home / "back").write_text("")
            status, err, execute = run()
        self.assertEqual((status, execute.called), (3, False))
        self.assertIn(f"build-output-reachable: {layout.home / 'back'}", err)
        status, err, execute = run()  # one the journey made since is its own
        self.assertEqual(execute.called, True, err)
        python = layout.tools / "python/3.12/lib/os.py"
        python.write_text("patched")  # changed after the seal
        status, err, execute = run()
        self.assertEqual((status, execute.called), (3, False))
        self.assertIn(f"outside-changed: files that were there before the job changed: ['{python}']", err)
        layout.record()
        (layout.workspace / "build-gpu").mkdir()
        status, err, execute = run()
        self.assertEqual((status, execute.called), (3, False))
        self.assertIn("build-output-reachable", err)
        entries = json.loads(report.read_text())
        self.assertEqual([entry["ok"] for entry in entries], [True, False, False, True, False, False])
        self.assertEqual({(entry["step"], entry["command"]) for entry in entries}, {("digest", "shasum")})


if __name__ == "__main__":
    unittest.main()
