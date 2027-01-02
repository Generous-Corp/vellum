from __future__ import annotations

from contextlib import redirect_stderr
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock
from urllib.request import urlopen


REPO = Path(__file__).resolve().parents[2]
CLI = REPO / "cli/vellum_cli.py"
sys.path.insert(0, str(CLI.parent))
try:
    import vellum_dev
finally:
    sys.path.pop(0)


def invoke(*arguments: str, cwd: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI), *arguments],
        cwd=cwd, text=True, capture_output=True, check=False,
        env={**os.environ, **(env or {})},
    )


class PublicationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.context = {"root": self.root, "lock": {"project": {"id": "a" * 24}}}
        self.app = self.root / ".vellum/build/web"
        self.old = self.app.with_name(".web.previous")
        mode = mock.patch.object(vellum_dev, "_TWO_RENAMES", True)
        mode.start()
        self.addCleanup(mode.stop)

    def stage(self):
        return vellum_dev.stage_build(self.context, Path("web"), vellum_dev.DevError)

    def publish(self, version):
        with self.stage() as (staging, publication):
            (staging / "index").write_text(version)
            digest = vellum_dev.build_input_digest(self.root)
            vellum_dev.commit_build(self.context, staging, publication, digest)

    def test_failed_stage_keeps_unreceipted_files(self):
        with self.assertRaisesRegex(OSError, "builder failed"):
            with self.stage() as (staging, _):
                unexpected = staging / "personal"
                unexpected.write_text("keep")
                raise OSError("builder failed")
        self.assertEqual(unexpected.read_text(), "keep")
        self.assertFalse(self.app.exists())

    @unittest.skipUnless(os.name == "posix", "writes through an open directory descriptor")
    def test_late_file_survives_retirement_on_both_paths(self):
        self.publish("original")
        verified = vellum_dev._Publication.verified
        for windows in (False, True):
            saved = []
            fd = os.open(self.app, os.O_RDONLY | os.O_DIRECTORY)

            def insert(publication, path, entries=None):
                owner = verified(publication, path, entries)
                if entries is not None and os.path.samestat(os.fstat(fd), path.stat()):
                    with os.fdopen(os.open("personal", os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                                           0o600, dir_fd=fd), "w") as stream:
                        stream.write("keep")
                    saved.append(path / "personal")
                return owner

            try:
                with mock.patch.object(vellum_dev, "_TWO_RENAMES", windows), \
                        mock.patch.object(vellum_dev._Publication, "verified", insert), \
                        redirect_stderr(io.StringIO()) as log:
                    self.publish(str(windows))
                self.assertIn("cleanup incomplete", log.getvalue())
                self.assertEqual(saved[0].read_text(), "keep")
                self.assertEqual((self.app / "index").read_text(), str(windows))
            finally:
                os.close(fd)

    @unittest.skipUnless(os.name == "posix", "Windows pins directories against rename")
    def test_changed_parent_refused_before_lock_recovery_and_exchange(self):
        self.publish("first")
        parent = self.app.parent
        saved = self.root / "moved"
        lock = parent / ".publish.lock"
        publish = vellum_dev.publish_app
        recover = vellum_dev._Publication.recover

        def substitute():
            parent.rename(saved)
            parent.symlink_to(saved, target_is_directory=True)

        def before_recovery(publication):
            if phase == "recovery":
                substitute()
            recover(publication)

        def late(*args, **kwargs):
            substitute()
            publish(*args, **kwargs)

        for windows in (False, True):
            for phase in ("lock", "recovery", "exchange"):
                lock.unlink(missing_ok=True)
                expected = self.old if phase == "recovery" else self.app
                try:
                    with mock.patch.object(vellum_dev, "_TWO_RENAMES", windows), \
                            self.assertRaisesRegex(vellum_dev.DevError, "linked app"):
                        with self.stage() as (staging, publication):
                            (staging / "index").write_text("second")
                            digest = vellum_dev.build_input_digest(self.root)
                            if phase == "recovery":
                                self.app.rename(self.old)
                            if phase == "lock":
                                substitute()
                            with mock.patch.object(vellum_dev, "publish_app", late), \
                                    mock.patch.object(vellum_dev._Publication, "recover", before_recovery):
                                vellum_dev.commit_build(self.context, staging, publication, digest)
                    self.assertEqual((saved / expected.name / "index").read_text(), "first")
                    self.assertEqual((saved / lock.name).exists(), phase != "lock")
                    self.assertEqual((staging / "index").read_text(), "second")
                finally:
                    if parent.is_symlink():
                        parent.unlink()
                        saved.rename(parent)
                    if self.old.exists():
                        self.old.rename(self.app)

    @unittest.skipUnless(os.name == "posix", "requires directory-relative exchange")
    def test_exchange_into_detached_build_directory_is_not_success(self):
        self.publish("first")
        parent = self.app.parent
        saved = self.root / "detached"
        name = "renameatx_np" if sys.platform == "darwin" else "renameat2"
        exchange = getattr(vellum_dev.ctypes.CDLL(None, use_errno=True), name)

        def move_at_exchange(*args):
            parent.rename(saved)
            parent.mkdir()
            return exchange(*args)

        library = SimpleNamespace(**{name: move_at_exchange})
        with mock.patch.object(vellum_dev, "_TWO_RENAMES", False), \
                mock.patch.object(vellum_dev.ctypes, "CDLL", return_value=library), \
                redirect_stderr(io.StringIO()), self.assertRaises(vellum_dev.DevError) as caught:
            self.publish("second")
        self.assertEqual(caught.exception.status, "unsafe_destination")
        self.assertFalse(self.app.exists())
        self.assertEqual((saved / self.app.name / "index").read_text(), "second")

    def test_lost_candidate_after_retirement_is_not_a_cleanup_warning(self):
        self.publish("first")
        saved = self.root / "detached"

        def detach(*args):
            self.app.rename(saved)
            self.app.mkdir()
            (self.app / "index").write_text("foreign")
            raise OSError("retirement interrupted")

        with mock.patch.object(vellum_dev._Publication, "retire", detach), \
                redirect_stderr(io.StringIO()), self.assertRaises(vellum_dev.DevError) as caught:
            self.publish("second")
        self.assertEqual(caught.exception.status, "unsafe_destination")
        self.assertEqual((saved / "index").read_text(), "second")
        self.assertEqual((self.app / "index").read_text(), "foreign")

    @unittest.skipUnless(os.name == "posix", "Windows pins the scratch directory")
    def test_retirement_losing_only_scratch_keeps_public_success(self):
        self.publish("first")

        def detach(publication, *args):
            publication.scratch.rename(self.root / "moved")
            raise OSError("retirement interrupted")

        with mock.patch.object(vellum_dev._Publication, "retire", detach), redirect_stderr(io.StringIO()) as log:
            self.publish("second")
        self.assertIn("cleanup incomplete", log.getvalue())
        self.assertEqual((self.app / "index").read_text(), "second")

    def test_two_rename_failures_before_and_after_commit(self):
        self.publish("first")
        original = self.app.stat()
        rename = Path.rename

        def fail(path, target):
            publishing = target == self.app and path != self.old
            if (before and publishing) or (not before and path == self.old):
                raise PermissionError("sharing violation")
            return rename(path, target)

        for before in (True, False):
            with mock.patch.object(Path, "rename", fail), redirect_stderr(io.StringIO()) as log:
                if before:
                    with self.assertRaises(PermissionError):
                        self.publish("second")
                    self.assertFalse(self.old.exists())
                    self.assertTrue(os.path.samestat(original, self.app.stat()))
                    self.assertEqual((self.app / "index").read_text(), "first")
                else:
                    self.publish("second")
                    self.assertIn("cleanup incomplete", log.getvalue())
                    self.assertTrue(os.path.samestat(original, self.old.stat()))
                    self.assertEqual((self.old / "index").read_text(), "first")
                    self.assertEqual((self.app / "index").read_text(), "second")
        with self.stage():
            self.assertFalse(self.old.exists())
            self.assertEqual((self.app / "index").read_text(), "second")
        self.publish("third")
        self.assertEqual((self.app / "index").read_text(), "third")

    def test_recover_interrupted_rename_and_failed_rollback_before_build(self):
        self.publish("first")
        original = self.app.stat()
        rename = Path.rename

        def interrupt(path, target):
            if target == self.app:
                raise PermissionError("publication and rollback blocked")
            result = rename(path, target)
            if stop and target == self.old:
                raise KeyboardInterrupt
            return result

        for stop in (True, False):
            with mock.patch.object(Path, "rename", interrupt):
                with self.assertRaises(KeyboardInterrupt if stop else PermissionError):
                    self.publish("second")
            self.assertFalse(self.app.exists())
            self.assertTrue(os.path.samestat(original, self.old.stat()))
            extra = self.old / "personal"
            extra.write_text("keep")
            with self.assertRaises(vellum_dev.DevError):
                self.publish("third")
            self.assertFalse(self.app.exists())
            self.assertEqual(extra.read_text(), "keep")
            extra.unlink()
            with self.stage():
                self.assertTrue(os.path.samestat(original, self.app.stat()))
                self.assertEqual((self.app / "index").read_text(), "first")
                self.assertFalse(self.old.exists())

    def test_reparse_attributes_without_path_junction_api(self):
        self.publish("first")
        lstat = Path.lstat

        def reparse(path):
            info = lstat(path)
            if path == linked:
                return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=0x400,
                                       st_dev=info.st_dev, st_ino=info.st_ino)
            return info

        nested = self.app / "nested"
        nested.mkdir()
        for linked in (self.app.parent.parent, self.app.parent, self.app, nested):
            with self.subTest(path=linked), mock.patch.object(Path, "lstat", reparse):
                with self.assertRaisesRegex(vellum_dev.DevError, "linked app"):
                    self.publish("second")
                self.assertEqual((self.app / "index").read_text(), "first")

    @unittest.skipUnless(os.name == "nt", "requires a Windows junction")
    def test_windows_junction_in_parent_and_owned_output(self):
        outside = self.root / "outside"
        outside.mkdir()

        self.app.parent.parent.mkdir()
        for path in (self.app.parent, self.app / "nested"):
            subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(path.relative_to(self.root)), "outside"],
                           cwd=self.root, capture_output=True, check=True)
            try:
                self.assertTrue(path.lstat().st_file_attributes & 0x400)
                with self.assertRaisesRegex(vellum_dev.DevError, "linked app"):
                    self.publish("blocked")
                self.assertEqual(list(outside.iterdir()), [])
            finally:
                path.rmdir()
            if path == self.app.parent:
                self.publish("first")
        self.assertEqual((self.app / "index").read_text(), "first")
        with self.stage():
            with self.assertRaises(PermissionError):
                self.app.parent.rename(self.root / "moved")


class DevLoopTests(unittest.TestCase):
    def _fixture(self, root: Path) -> tuple[Path, dict[str, str], Path]:
        project = root / "app"
        created = invoke("create", "Reload Proof", "-d", str(project), "--json", cwd=REPO)
        self.assertEqual(created.returncode, 0, created.stderr)

        sdk = root / "sdk"
        sdk.mkdir()
        commands = {
            "import": False, "reimport": False, "build": True, "run": True,
            "test": True, "capture": False, "package": True,
        }
        (sdk / "metadata.json").write_text(json.dumps({
            "schema": "vellum.sdk-artifact.v1",
            "framework_version": "0.2.17",
            "cli_version": "0.2.17",
            "cli_api": 1,
            "source_commit": None,
            "target": "local-development",
            "capabilities": {
                "authoring_cli": True,
                "cmake_sdk": False,
                "gpu_renderer": False,
                "custom_components": False,
                "commands": commands,
                "targets": {
                    "macos": {"commands": commands},
                    "web": {"commands": commands},
                },
            },
        }), encoding="utf-8")
        (sdk / "install-manifest.json").write_text(json.dumps({
            "schema": "vellum.sdk-install.v1",
            "verified": False,
            "artifact": None,
            "artifact_sha256": None,
            "framework_version": "0.2.17",
            "target": "local-development",
            "source_commit": None,
        }), encoding="utf-8")

        calls = root / "backend-calls.jsonl"
        backend = root / "vellum-backend"
        backend.write_text(
            f"#!{sys.executable}\n"
            "import json, os, pathlib, sys\n"
            "record = {'command': sys.argv[1], 'argv': sys.argv[2:]}\n"
            "with pathlib.Path(os.environ['VELLUM_DEV_TEST_CALLS']).open('a') as stream:\n"
            "    stream.write(json.dumps(record, sort_keys=True) + '\\n')\n"
            "status = 'built' if sys.argv[1] == 'build' else 'tests_passed'\n"
            "print(json.dumps({'schema':'vellum.backend.result.v1','ok':True,"
            "'status':status,'message':'fixture ok','data':{},'diagnostics':[]}))\n",
            encoding="utf-8",
        )
        backend.chmod(0o755)
        environment = {
            "VELLUM_SDK_ROOT": str(sdk),
            "VELLUM_BACKEND": str(backend),
            "VELLUM_DEV_TEST_CALLS": str(calls),
        }
        return project, environment, calls

    def test_source_edit_triggers_one_bounded_verified_reload(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project, environment, calls = self._fixture(root)
            transcript = root / "dev.jsonl"
            process = subprocess.Popen(
                [
                    sys.executable, str(CLI), "dev", "--target", "macos",
                    "--test-mode", "--max-reloads", "1", "--timeout", "10",
                    "--poll-interval", "0.02", "--debounce", "0.02",
                    "--transcript", str(transcript), "--json",
                ],
                cwd=project, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env={**os.environ, **environment},
            )
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if transcript.is_file() and '"event":"build-finished"' in transcript.read_text():
                    break
                time.sleep(0.02)
            else:
                process.kill()
                self.fail("dev loop did not finish its initial build")

            source = project / "src/App.tsx"
            source.write_text(source.read_text(encoding="utf-8") + "\n// reload proof\n", encoding="utf-8")
            stdout, stderr = process.communicate(timeout=10)
            self.assertEqual(process.returncode, 0, stdout + stderr)
            payload = json.loads(stdout)
            self.assertEqual(payload["status"], "dev_completed")
            self.assertEqual(payload["data"]["reloads"], 1)
            self.assertEqual(payload["data"]["continuity"], "none")

            events = [json.loads(line) for line in transcript.read_text().splitlines()]
            self.assertTrue(all(event["schema"] == "vellum.dev.transcript.v1" for event in events))
            self.assertEqual([event["sequence"] for event in events], list(range(1, len(events) + 1)))
            change = next(event for event in events if event["event"] == "change-detected")
            self.assertEqual(change["data"]["paths"], ["src/App.tsx"])
            reload_event = next(event for event in events if event["event"] == "reload-completed")
            self.assertEqual(reload_event["data"]["adapter"], "verification")
            self.assertTrue(reload_event["data"]["ok"])
            self.assertEqual(events[-1]["data"]["reason"], "reload-limit")

            backend_calls = [json.loads(line) for line in calls.read_text().splitlines()]
            self.assertEqual([call["command"] for call in backend_calls], ["build", "build", "run"])
            self.assertEqual(backend_calls[-1]["argv"][-3:], ["--target", "macos", "--no-build", "--no-window"][-3:])

    def test_interactive_native_adapter_launches_then_requests_restart(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project, environment, calls = self._fixture(root)
            transcript = root / "native-dev.jsonl"
            process = subprocess.Popen(
                [
                    sys.executable, str(CLI), "dev", "--target", "macos",
                    "--max-reloads", "1", "--timeout", "10",
                    "--poll-interval", "0.02", "--debounce", "0.02",
                    "--transcript", str(transcript), "--json",
                ],
                cwd=project, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env={**os.environ, **environment},
            )
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if calls.is_file():
                    records = [json.loads(line) for line in calls.read_text().splitlines()]
                    if [record["command"] for record in records] == ["build", "run"]:
                        break
                time.sleep(0.02)
            else:
                process.kill()
                self.fail("native dev adapter did not launch after its initial build")
            source = project / "src/App.tsx"
            source.write_text(source.read_text() + "\n// restart proof\n", encoding="utf-8")
            stdout, stderr = process.communicate(timeout=10)
            self.assertEqual(process.returncode, 0, stdout + stderr)
            records = [json.loads(line) for line in calls.read_text().splitlines()]
            self.assertEqual(
                [record["command"] for record in records],
                ["build", "run", "build", "run"],
            )
            self.assertEqual(records[-1]["argv"][-2:], ["--no-build", "--dev-reload"])

    def test_test_mode_is_required_to_be_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project, environment, _ = self._fixture(root)
            completed = invoke("dev", "--test-mode", "--json", cwd=project, env=environment)
            self.assertEqual(completed.returncode, 2)
            self.assertEqual(json.loads(completed.stdout)["status"], "invalid_arguments")

    def test_snapshot_is_content_based_and_excludes_build_state(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "src").mkdir()
            source = root / "src/main.tsx"
            source.write_text("export default 1;\n", encoding="utf-8")
            first_digest, first_files = vellum_dev.snapshot(root)
            (root / ".vellum/build").mkdir(parents=True)
            (root / ".vellum/build/app.js").write_text("generated", encoding="utf-8")
            second_digest, second_files = vellum_dev.snapshot(root)
            self.assertEqual((first_digest, first_files), (second_digest, second_files))
            source.write_text("export default 2;\n", encoding="utf-8")
            third_digest, third_files = vellum_dev.snapshot(root)
            self.assertNotEqual(first_digest, third_digest)
            self.assertEqual(vellum_dev.changed(first_files, third_files), ["src/main.tsx"])

    def test_web_adapter_injects_reload_client_without_editing_build(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            build = Path(temporary)
            index = build / "index.html"
            original = b"<!doctype html><body>app</body>"
            index.write_bytes(original)
            server = vellum_dev.WebReloadServer(build, 0)
            server.start(open_browser=False)
            try:
                with urlopen(server.url, timeout=2) as response:
                    served = response.read()
                self.assertIn(b"data-vellum-dev", served)
                self.assertIn(b"EventSource('/__vellum_dev_events')", served)
                self.assertIn(b"snapshotStateJSON", served)
                self.assertIn(b"restoreStateJSON", served)
                self.assertIn(b"sessionStorage", served)
                self.assertIn(b"finally{location.reload();}", served)
                self.assertLess(
                    served.index(b"sessionStorage.removeItem(k)"),
                    served.index(b"restoreStateJSON(s)"),
                )
                self.assertEqual(index.read_bytes(), original)
            finally:
                server.close()


if __name__ == "__main__":
    unittest.main()
