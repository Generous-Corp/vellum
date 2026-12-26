#!/usr/bin/env python3
"""Hold the Linux and Windows SDK producer to its table, its locked renderer and its archive checks."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path, PureWindowsPath
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import desktop_sdk_producer as producer
import sdk_release_matrix as release
from sdk_target_profile import ArtifactError

ROOT = Path(__file__).resolve().parents[1]
PRODUCER = ROOT / ".github/workflows/sdk-desktop-release.yml"
PLATFORMS = tuple(release.DESKTOP_RELEASE_LEGS)
REPOSITORY, TAG, SOURCE, RUN = "Generous-Corp/vellum", "dry-run/v0.2.13/7-1", "a" * 40, 41


def matrix_of(*platforms: str) -> str:
    rows = [{"platform": "darwin-arm64", "source_artifact": "vellum-gpu-macos-arm64-evidence"}]
    rows += [{"platform": name, "source_artifact": f"vellum-gpu-{name}-evidence"} for name in platforms]
    return json.dumps({"include": rows}, separators=(",", ":"))


def producer_run(**changes) -> dict:
    return {"id": RUN, "name": "Desktop SDK producer", "path": ".github/workflows/sdk-desktop-release.yml",
            "event": "push", "head_branch": TAG, "head_sha": SOURCE, "status": "completed",
            "conclusion": "success", "run_attempt": 1, **changes}


class Waiting(unittest.TestCase):
    def wait(self, *answers: object) -> tuple[int, float]:
        """Run the wait on a fake clock; the last answer repeats."""
        now = [0.0]
        queue = list(answers)

        def answer(*_):
            value = queue.pop(0) if len(queue) > 1 else queue[0]
            if isinstance(value, Exception):
                raise value
            return [{"workflow_runs": value}]

        with mock.patch.object(release, "gh_json", side_effect=answer), contextlib.redirect_stderr(io.StringIO()):
            result = release.await_desktop_run(REPOSITORY, TAG, SOURCE, clock=lambda: now[0],
                                               sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
        return result, now[0]

    def test_a_run_that_starts_late_or_finishes_later_is_waited_for(self) -> None:
        offline = subprocess.CalledProcessError(1, "gh")
        running = producer_run(status="in_progress", conclusion=None)
        self.assertEqual(self.wait([], offline, [running], [producer_run()]), (RUN, 180.0))

    def test_a_missing_failed_or_late_run_refuses_the_release(self) -> None:
        running = producer_run(status="queued", conclusion=None)
        for name, answer, message in (
                ("absent", [], "no desktop producer run started"),
                ("another tag's", [producer_run(head_branch="v0.2.13")], "no desktop producer run started"),
                ("late", [running], "did not finish in time"),
                ("unreadable", subprocess.CalledProcessError(1, "gh"), "did not finish in time"),
                ("failed", [producer_run(conclusion="failure")], "ended as failure"),
                ("timed out", [producer_run(conclusion="timed_out")], "ended as timed_out"),
                ("two runs", [producer_run(), producer_run(id=42)], "more than one")):
            with self.subTest(name), self.assertRaisesRegex(ValueError, message):
                self.wait(answer)


class ProducerHelper(unittest.TestCase):
    def test_a_tag_builds_the_enabled_legs_and_a_manual_run_the_named_one(self) -> None:
        table = {"linux-x64": {"enabled": True, "runner": "a"}, "windows-x64": {"enabled": False, "runner": "b"}}
        with mock.patch.object(producer, "DESKTOP_RELEASE_LEGS", table):
            self.assertEqual(producer.select("push", ""), ["linux-x64"])
            self.assertEqual(producer.select("workflow_dispatch", "windows-x64"), ["windows-x64"])
            for event, platform in (("workflow_dispatch", ""), ("workflow_dispatch", "darwin-arm64"),
                                    ("pull_request", "linux-x64")):
                with self.subTest(event=event, platform=platform), self.assertRaises(ValueError):
                    producer.select(event, platform)

    def test_the_locked_renderer_is_the_pinned_builders_own_asset(self) -> None:
        lock = json.loads((ROOT / "gpu-runtime/renderer-lock.json").read_text())
        for platform in PLATFORMS:
            row = lock["platforms"][platform]
            url, digest = producer.renderer_coordinates(lock, platform)
            self.assertEqual(url, f"https://github.com/danielraffel/skia-builder/releases/download/{row['release']}/{row['asset']}")
            self.assertEqual(digest, row["sha256"])
            for changes in ({"asset": lock["platforms"]["macos-arm64"]["asset"]}, {"release": "chrome/m1-attested.1"},
                            {"release": "main"}, {"sha256": "0"}):
                bad = {**lock, "platforms": {**lock["platforms"], platform: {**row, **changes}}}
                with self.subTest(platform=platform, changes=changes), self.assertRaisesRegex(ValueError, "unexpected"):
                    producer.renderer_coordinates(bad, platform)
        with self.assertRaisesRegex(ValueError, "unexpected"):
            producer.renderer_coordinates({**lock, "builder": {"repository": "https://example.invalid/x"}}, "linux-x64")

    def test_a_download_with_other_bytes_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as temp, \
                mock.patch.object(producer, "download_with_retry", side_effect=lambda _, path: path.write_bytes(b"x")), \
                self.assertRaisesRegex(ValueError, "does not match its lock row"):
            producer.fetch_renderer("windows-x64", Path(temp) / "renderer")

    def image(self, platform: str) -> bytes:
        if platform.startswith("windows-"):
            data = bytearray(1024)
            data[:2] = b"MZ"
            struct.pack_into("<I", data, 0x3c, 128)
            data[128:132] = b"PE\0\0"
            struct.pack_into("<HHIIIHH", data, 132, {"windows-x64": 0x8664, "windows-arm64": 0xaa64}[platform], 1, 0, 0, 0, 240, 0x2022)
            struct.pack_into("<H", data, 152, 0x20b)
            return bytes(data)
        data = bytearray(128)
        data[:6] = b"\x7fELF\x02\x01"
        struct.pack_into("<H", data, 18, {"linux-x64": 62, "linux-arm64": 183}[platform])
        struct.pack_into("<Q", data, 40, 64)
        struct.pack_into("<HH", data, 58, 64, 1)
        return bytes(data)

    def archive(self, directory: Path, platform: str, data: bytes) -> Path:
        path = directory / f"vellum-sdk-0.2.13-{platform}.tar.gz"
        with tarfile.open(path, "w:gz") as package:
            member = tarfile.TarInfo("sdk/lib/image")
            member.size = len(data)
            package.addfile(member, io.BytesIO(data))
        return path

    def test_an_archive_for_another_machine_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for platform in PLATFORMS:
                system, _, machine = platform.partition("-")
                other = f"{system}-{'arm64' if machine == 'x64' else 'x64'}"
                with self.subTest(platform=platform):
                    self.assertEqual(
                        producer.check_architecture(platform, self.archive(root, platform, self.image(platform))), 1)
                    with self.assertRaises(ArtifactError):
                        producer.check_architecture(platform, self.archive(root, platform, self.image(other)))
            with self.assertRaisesRegex(ValueError, "no native images"):
                producer.check_architecture("windows-x64", self.archive(root, "windows-x64", self.image("linux-x64")))

    def test_staged_checksums_are_the_ones_the_release_requires(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = self.archive(root, "windows-x64", b"x")
            receipt = root / "receipt.json"
            receipt.write_text("{}")
            producer.stage("windows-x64", root, receipt)
            names = (archive.name, "install.sh", "install_core.py")
            self.assertEqual((root / "SHA256SUMS").read_bytes().decode(),
                             "".join(sorted(f"{producer.file_sha256(root / name)}  {name}\n" for name in names)))
            self.assertTrue((root / "pulp-view-audio-archive.json").is_file())
            scripts = root / "scripts"
            scripts.mkdir()
            for name in ("install.sh", "install_core.py", "INSTALLER_SHA256SUMS"):
                (scripts / name).write_bytes((ROOT / "scripts" / name).read_bytes())
            (scripts / "install.sh").write_text("changed")
            with self.assertRaisesRegex(ValueError, "do not match INSTALLER_SHA256SUMS"):
                producer.stage("windows-x64", root, receipt, scripts)

    def test_a_manual_run_checks_the_installed_sdk_on_its_own_machine(self) -> None:
        import sdk_installed_consumer

        good = {"target": "linux-arm64", "claims": {"gpu_renderer": True}, "sha256": "d" * 64}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = self.archive(root, "linux-arm64", b"x")
            receipt = root / "receipt.json"
            receipt.write_text(json.dumps({"archive": "/pinned/view-audio"}))

            def check(value: dict, machine: str = "aarch64") -> mock.Mock:
                done = mock.Mock(stdout=json.dumps(value))
                consumer = root / f"consumer-{len(list(root.iterdir()))}"
                with mock.patch.object(producer.host, "machine", return_value=machine), \
                        mock.patch.object(producer.subprocess, "run", return_value=done) as run, \
                        mock.patch.object(sdk_installed_consumer, "validate_gpu_mirror_sdk",
                                          return_value={"ok": True}) as validate:
                    producer.validate_installed("linux-arm64", root, receipt, consumer)
                self.assertIn(str(root / "SHA256SUMS"), run.call_args.args[0])
                self.assertIs(run.call_args.kwargs["check"], True)
                return validate

            called = check(good).call_args
            self.assertEqual(called.args[:2], (good, archive))
            self.assertEqual(called.kwargs["view_audio_archive"], Path("/pinned/view-audio"))
            self.assertEqual(called.kwargs["forbid_path"], ROOT)
            self.assertEqual(json.loads((root / "sdk-installed-validation.json").read_text()), {"ok": True})
            for value, machine, message in ((good, "x86_64", "cannot be checked"),
                                            ({**good, "target": "linux-x64"}, "aarch64", "is not a linux-arm64 SDK"),
                                            ({**good, "claims": {"gpu_renderer": False}}, "aarch64", "claims its GPU")):
                with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                    check(value, machine)
        self.assertEqual(set(producer.MACHINES), set(PLATFORMS))
        self.assertEqual(set(producer.MSVC_TOOLS), {name for name in PLATFORMS if name.startswith("windows-")})

    def test_the_developer_shell_adds_only_its_compiler_variables(self) -> None:
        listing = "\n".join((r"Path=C:\vs\bin;C:\Windows", r"INCLUDE=C:\vs\include", r"LIB=C:\vs\lib",
                             r"VCToolsInstallDir=C:\vs", "SECRET=x"))
        variables, entries = producer.developer_environment({"PATH": r"c:\windows"}, listing)
        self.assertEqual(entries, [r"C:\vs\bin"])
        self.assertEqual(set(variables), {"INCLUDE", "LIB", "VCToolsInstallDir"})
        with self.assertRaisesRegex(ValueError, "no compiler environment"):
            producer.developer_environment({}, r"Path=C:\Windows")


class Binding(unittest.TestCase):
    """The record a leg writes names its own job and only the locked renderer."""

    def test_a_binding_needs_the_locked_renderer_and_exactly_one_job(self) -> None:
        env = {"GITHUB_RUN_ID": "41", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": SOURCE,
               "GITHUB_REPOSITORY": "Generous-Corp/vellum"}
        for platform in PLATFORMS:
            job = {"id": 52, "name": f"sdk-{platform}-release", "head_sha": SOURCE}
            with self.subTest(platform=platform), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                renderer, lock_path = root / "renderer.zip", root / "renderer-lock.json"
                renderer.write_bytes(platform.encode())
                lock = json.loads((ROOT / "gpu-runtime/renderer-lock.json").read_text())
                lock["platforms"][platform]["sha256"] = producer.file_sha256(renderer)
                lock_path.write_text(json.dumps(lock))

                def bind(*jobs: dict) -> None:
                    with mock.patch.object(release, "gh_json", return_value=[{"jobs": list(jobs)}]), \
                            mock.patch.object(producer, "LOCK", lock_path):
                        producer.bind(platform, root, renderer, env)

                bind(job, {**job, "name": "another"})
                value = json.loads((root / "renderer-binding.json").read_text())
                self.assertEqual((value["platform"], value["source_job"], value["source_job_id"], value["source_commit"]),
                                 (platform, job["name"], 52, SOURCE))
                for jobs in ((), (job, job), ({**job, "head_sha": "b" * 40},), ({**job, "name": "gpu-macos-arm64"},)):
                    with self.assertRaisesRegex(ValueError, "exactly one"):
                        bind(*jobs)
                renderer.write_bytes(b"other")
                with self.assertRaisesRegex(ValueError, "does not match its lock row"):
                    bind(job)


class Receipts(unittest.TestCase):
    def test_a_windows_receipt_is_read_by_windows_path_rules_only_for_windows(self) -> None:
        import fetch_view_audio_archive as fetch

        descriptor = {"source_sha": SOURCE, "archive": {"name": "a.a", "sha256": "b" * 64},
                      "manifest": {"name": "m.json"}, "workflow_run_id": 7}
        directory = PureWindowsPath(r"D:\a\_temp\pulp-view-audio")
        record = fetch.fetch_receipt(descriptor, "c" * 64, directory)
        for platform in ("windows-x64", "windows-arm64"):
            release.check_view_audio_receipt(record, descriptor, "c" * 64, None, platform)
        cases = [(record, "linux-x64"),
                 (fetch.fetch_receipt(descriptor, "c" * 64, Path("/tmp/pulp-view-audio")), "windows-x64"),
                 (fetch.fetch_receipt(descriptor, "c" * 64, PureWindowsPath(r"D:\a\other")), "windows-x64"),
                 (fetch.fetch_receipt(descriptor, "c" * 64, PureWindowsPath(r"D:\a\other")), "windows-arm64"),
                 (fetch.fetch_receipt(descriptor, "c" * 64, PureWindowsPath(r"D:\a\..\pulp-view-audio")), "windows-x64"),
                 ({**record, "archive_sha256": "0" * 64}, "windows-x64")]
        for value, platform in cases:
            with self.subTest(archive=value["archive"], platform=platform), self.assertRaises(ValueError):
                release.check_view_audio_receipt(value, descriptor, "c" * 64, None, platform)


class SourcePin(unittest.TestCase):
    """The release checks each desktop SDK against the archive its own source commit pins."""

    def setUp(self) -> None:
        import platform_closures as records
        import fetch_view_audio_archive as fetch
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo, self.pin = self.root / "repo", self.root / "release-source-pin"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)
        receipts = json.loads((ROOT / fetch.INDEX_PATH).read_text())
        self.export = fetch.newest_receipt_path(receipts)
        self.files = {fetch.INDEX_PATH: json.dumps(receipts), self.export: "{}", fetch.DESCRIPTOR_PATH: "darwin"}
        self.index = records.INDEX
        listed = {name: f"{records.ROOT}/{name}/record.json" for name in PLATFORMS}
        self.files[self.index] = json.dumps({"platforms": listed})
        for name in PLATFORMS:
            self.files |= {listed[name]: f"record {name}", fetch.descriptor_path(name): f"pin {name}"}

    def materialize(self, platform: str | None = None, matrix: str | None = None) -> subprocess.CompletedProcess:
        for name, text in self.files.items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(text)
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        subprocess.run([*git, "add", "-A"], cwd=self.repo, check=True)
        subprocess.run([*git, "commit", "-qm", "fixture", "--allow-empty"], cwd=self.repo, check=True)
        env = {**os.environ, "RUNNER_TEMP": str(self.root),
               "SOURCE_COMMIT": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.repo, text=True).strip()}
        env |= {name: value for name, value in (("RELEASE_PLATFORM", platform), ("RELEASE_MATRIX", matrix)) if value}
        return subprocess.run([sys.executable, "-I", str(ROOT / "scripts/sdk_release_matrix.py"), "materialize-pin"],
                              cwd=self.repo, env=env, capture_output=True, text=True)

    def copied(self) -> set[str]:
        return {path.relative_to(self.pin).as_posix() for path in self.pin.rglob("*.json")}

    def test_a_job_copies_only_the_pins_of_the_platforms_it_checks(self) -> None:
        import fetch_view_audio_archive as fetch
        darwin = {fetch.INDEX_PATH, self.export, fetch.DESCRIPTOR_PATH}
        self.assertEqual(self.materialize("darwin-arm64").returncode, 0)
        self.assertEqual(self.copied(), darwin)
        done = self.materialize("windows-arm64")
        self.assertEqual(done.returncode, 0, done.stderr)
        own = {self.index, fetch.descriptor_path("windows-arm64"), self.index.replace("index", "windows-arm64/record")}
        self.assertEqual(self.copied(), darwin | own)
        self.assertEqual(self.materialize(matrix=matrix_of(*PLATFORMS)).returncode, 0)
        self.assertLessEqual({fetch.descriptor_path(name) for name in PLATFORMS}, self.copied())

    def test_a_missing_record_or_pin_refuses_the_release(self) -> None:
        import fetch_view_audio_archive as fetch
        name = fetch.descriptor_path("linux-x64")
        del self.files[name]
        self.assertNotEqual(self.materialize("linux-x64").returncode, 0)
        for listed in ({}, {"linux-x64": "provenance/framework/platforms/linux-arm64/record.json"}):
            self.files |= {name: "pin", self.index: json.dumps({"platforms": listed})}
            with self.subTest(listed=listed):
                self.assertIn("no linux-x64 closure record", self.materialize("linux-x64").stderr)

    def test_each_desktop_leg_fetches_its_own_archive_and_the_others_the_mac_one(self) -> None:
        wanted = {**{name: name for name in PLATFORMS}, "darwin-arm64": "darwin-arm64", "darwin-x64": "darwin-arm64",
                  "android-arm64": "darwin-arm64"}
        for platform, archive in wanted.items():
            done = subprocess.run([sys.executable, "-I", str(ROOT / "scripts/sdk_release_matrix.py"), "view-audio-platform"],
                                  env={**os.environ, "RELEASE_PLATFORM": platform}, capture_output=True, text=True, check=True)
            self.assertEqual(done.stdout, f"{archive}\n")

    def test_the_archive_path_comes_from_this_jobs_receipt(self) -> None:
        fetched = self.root / "pulp-view-audio"
        fetched.mkdir()
        archive, receipt = fetched / "pulp-view-audio.lib", self.root / "pulp-view-audio-archive.json"
        archive.write_bytes(b"x")
        receipt.write_text(json.dumps({"archive": str(archive)}))
        self.assertEqual(release.view_audio_archive(self.root), archive.as_posix())
        (self.root / "other.lib").write_bytes(b"x")
        for named in (self.root / "other.lib", fetched / "missing.lib"):
            receipt.write_text(json.dumps({"archive": str(named)}))
            with self.subTest(named=named.name), self.assertRaisesRegex(ValueError, "names no archive"):
                release.view_audio_archive(self.root)


class Workflows(unittest.TestCase):
    def test_the_producer_is_the_one_the_release_expects(self) -> None:
        text = PRODUCER.read_text()
        self.assertEqual(str(PRODUCER.relative_to(ROOT)), release.DESKTOP_WORKFLOW)
        self.assertTrue(text.startswith(f"name: {release.DESKTOP_WORKFLOW_NAME}\n"))
        self.assertIn("    tags: ['v[0-9]*', 'dry-run/**']\n", text)
        self.assertIn(f"    name: {release.desktop_job('${{ matrix.platform }}')}\n", text)
        self.assertIn("          name: vellum-gpu-${{ matrix.platform }}-evidence\n", text)
        self.assertIn(f"options: [{', '.join(PLATFORMS)}]", text)
        self.assertNotIn("continue-on-error", text)
        self.assertNotIn("secrets.", text)
        self.assertIn("permissions:\n  actions: read\n  contents: read\n", text)
        self.assertNotIn("inputs.ref", text)

    def step(self, name: str) -> str:
        return PRODUCER.read_text().split(f"      - name: {name}\n", 1)[1].split("\n      - name: ", 1)[0]

    def test_a_manual_run_builds_a_commit_on_main_and_checks_the_installed_sdk(self) -> None:
        manual = "        if: github.event_name == 'workflow_dispatch'"
        ancestry = self.step("Require a manual run's commit to be on main")
        self.assertTrue(ancestry.startswith(f"{manual}\n"))
        self.assertIn("git fetch --no-tags origin main", ancestry)
        self.assertIn('git merge-base --is-ancestor "$GITHUB_SHA" FETCH_HEAD', ancestry)
        for name in ("Prepare the Linux check of a manual run", "Prepare the Windows check of a manual run",
                     "Install and check the SDK of a manual run"):
            self.assertTrue(self.step(name).startswith(manual), name)
        self.assertIn("validate-installed", self.step("Install and check the SDK of a manual run"))

    def test_each_leg_verifies_its_renderer_and_fetches_its_own_view_audio_archive(self) -> None:
        self.assertIn('verify_sdk_renderer_platform.sh gpu-runtime/renderer-lock.json "$SDK_PLATFORM"',
                      self.step("Verify the renderer's build attestation"))
        fetch = self.step("Fetch and verify the pinned Pulp view-audio archive")
        self.assertIn("python3 -I tools/mirror/fetch_view_audio_archive.py", fetch)
        self.assertIn('--platform "$SDK_PLATFORM" ', fetch)
        self.assertNotIn("--check", fetch)

    def test_the_producer_builds_each_leg_on_its_own_runner(self) -> None:
        line = next(line for line in PRODUCER.read_text().splitlines()
                    if "runs-on:" in line and "matrix.platform == 'linux-x64'" in line)
        for platform, row in release.DESKTOP_RELEASE_LEGS.items():
            with self.subTest(platform=platform):
                label = f"""'["{row['runner']}"]'"""
                self.assertIn(f"|| {label}) }}}}" if platform == "windows-arm64"
                              else f"matrix.platform == '{platform}' && {label}", line)


if __name__ == "__main__":
    unittest.main()
