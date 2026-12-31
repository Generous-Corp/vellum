#!/usr/bin/env python3
"""Tests for verify_gpu_runtime_release.py: the finalizer's gate on the gpu-runtime archive."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import verify_gpu_runtime_release as release  # noqa: E402

VERSION = "0.1.11"
COMMIT = "a" * 40
NAME = f"vellum-gpu-runtime-{VERSION}-darwin-arm64.tar.gz"
BYTES = b"gpu-runtime archive bytes"
DIGEST = hashlib.sha256(BYTES).hexdigest()
LOCK_BYTES = b'{"renderer": "lock committed at the release source"}\n'
LOCK_DIGEST = hashlib.sha256(LOCK_BYTES).hexdigest()
CONSUMER = "gpu-runtime artifact consumer: ok (Dawn abc123, compute up)"


WINDOWS_CONSUMER = "gpu-runtime artifact consumer: ok (Dawn abc123, compute up, D3D12 cpu, magnitude 5)"


def source_record(**overrides):
    record = {"archive": NAME, "sha256": DIGEST, "version": VERSION, "target": "darwin-arm64",
              "source_commit": COMMIT, "checked_against_source": True, "consumer": CONSUMER,
              "renderer_lock_sha256": LOCK_DIGEST, "files_verified": 40, "package_files_cmake": "4.3.3"}
    record.update(overrides)
    return record


class Fixture(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="gpu-runtime-release-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.gpu = self.root / "gpu"
        self.gpu.mkdir()
        (self.gpu / NAME).write_bytes(BYTES)
        (self.gpu / release.CHECKSUM_NAME).write_text(f"{DIGEST}  {NAME}\n")
        (self.gpu / release.SOURCE_RECORD).write_text(json.dumps(source_record()))
        self.source = self.root / "source"
        (self.source / "gpu-runtime/include").mkdir(parents=True)
        self.pins = self.root / "pins"
        (self.pins / "gpu-runtime").mkdir(parents=True)
        (self.pins / release.LOCK).write_bytes(LOCK_BYTES)
        shutil.copyfile(ROOT / "gpu-runtime/cmake-lock.json", self.pins / "gpu-runtime/cmake-lock.json")
        self.calls = []

    def finalize(self, *args, **kwargs):
        return release.finalize(*args, **{"source_pins": self.pins, **kwargs})

    def verify(self, **overrides):
        def fn(archive, source_root, renderer):
            self.calls.append(("verify", archive.name, source_root, renderer.name))
            return {**source_record(), "renderer_lock_sha256": LOCK_DIGEST, "files_verified": 40,
                    "package_files_cmake": "4.3.3", **overrides}
        return fn

    def run_validate(self, verify=None, closure=None, head=COMMIT, version=VERSION, commit=COMMIT,
                     platform="darwin-arm64"):
        def fetch(lock, directory, *, platform):
            self.calls.append(("fetch", lock, platform))
            path = directory / "renderer.zip"
            path.write_bytes(b"renderer")
            return path
        return release.validate(self.gpu, self.source, version, commit, platform=platform, verify_fn=verify or self.verify(),
                                closure_fn=closure or (lambda include: []), fetch_fn=fetch,
                                head_fn=lambda root: head)


class Validate(Fixture):
    def test_each_companion_target_validates_and_binds_its_own_record(self):
        for target in release.COMPANION_TARGETS:
            with self.subTest(target=target):
                version = {"linux": "0.2.17", "windows": "0.2.18"}.get(target.split("-")[0], VERSION)
                consumer = WINDOWS_CONSUMER if target.startswith("windows-") else CONSUMER
                name = release.archive_name(version, target)
                (self.gpu / name).write_bytes(BYTES)
                (self.gpu / release.CHECKSUM_NAME).write_text(f"{DIGEST}  {name}\n")
                source = source_record(archive=name, target=target, version=version, consumer=consumer)
                (self.gpu / release.SOURCE_RECORD).write_text(json.dumps(source))
                record = self.run_validate(platform=target, version=version, verify=self.verify(archive=name, target=target, version=version, consumer=consumer))
                record_path = self.root / "record.json"
                record_path.write_text(json.dumps(record))
                output = self.root / "checksum"
                self.assertEqual(self.finalize(self.gpu, record_path, version, COMMIT, output,
                                              platform=target), DIGEST)
                record["target"] = {"windows-x64": "windows-arm64", "windows-arm64": "windows-x64"}.get(
                    target, "wrong-target")
                record_path.write_text(json.dumps(record))
                with self.assertRaisesRegex(release.ReleaseError, "target differs"):
                    self.finalize(self.gpu, record_path, version, COMMIT, output, platform=target)

    def test_windows_requires_native_compute_evidence_and_version(self):
        for target in ("windows-x64", "windows-arm64"):
            with self.assertRaisesRegex(release.ReleaseError, "unqualified"):
                self.run_validate(version="0.2.17", platform=target)
            with self.assertRaisesRegex(release.ReleaseError, "unqualified"):
                self.finalize(self.gpu, self.root / "absent.json", "0.2.17", COMMIT,
                              self.root / "absent.sha256", platform=target)
            for consumer in (CONSUMER, WINDOWS_CONSUMER.replace("cpu", "gpu"),
                             WINDOWS_CONSUMER.replace("magnitude 5", "magnitude 0")):
                with self.assertRaisesRegex(release.ReleaseError, "successful consumer"):
                    release.check_proof(source_record(target=target, consumer=consumer))

    def test_older_linux_release_is_refused_before_reading_artifacts(self):
        for target in ("linux-x64", "linux-arm64"):
            with self.subTest(target=target):
                with self.assertRaisesRegex(release.ReleaseError, "unqualified"):
                    self.run_validate(version="0.2.16", platform=target)
                with self.assertRaisesRegex(release.ReleaseError, "unqualified"):
                    self.finalize(self.gpu, self.root / "absent.json", "0.2.16", COMMIT,
                                  self.root / "absent.sha256", platform=target)
        self.assertEqual(self.calls, [])

    def test_cli_writes_the_record_without_logging_it(self):
        record = self.run_validate()
        output = self.root / "trusted-verification.json"
        stdout = io.StringIO()
        with patch.object(release, "validate", return_value=record), redirect_stdout(stdout):
            status = release.main([
                "validate", "--gpu-dir", str(self.gpu), "--source-root", str(self.source),
                "--version", VERSION, "--source-commit", COMMIT, "--output", str(output),
            ])
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output.read_text()), record)
        self.assertEqual(stdout.getvalue(), "verify-gpu-runtime-release: validation passed\n")

    def test_a_release_archive_held_to_its_source_validates(self):
        record = self.run_validate()
        self.assertEqual((record["schema"], record["ok"], record["sha256"], record["archive"]),
                         (release.SCHEMA, True, DIGEST, NAME))
        self.assertTrue(record["gpu_adapter_required"])
        self.assertEqual(record["device_api_closure"], "ok")
        self.assertEqual(record["package_files_cmake"], "4.3.3")
        self.assertIn(("fetch", self.source / release.LOCK, "darwin-arm64"), self.calls)
        self.assertEqual([c[0] for c in self.calls], ["fetch", "verify"])

    def test_a_verification_that_names_no_pinned_cmake_refuses(self):
        for value in (None, "", "cmake on PATH"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(release.ReleaseError, "names no pinned CMake"):
                    self.run_validate(verify=self.verify(package_files_cmake=value))

    def test_the_source_checkout_must_be_the_release_commit(self):
        with self.assertRaisesRegex(release.ReleaseError, "release source commit"):
            self.run_validate(head="b" * 40)

    def test_a_missing_or_linked_archive_is_refused(self):
        (self.gpu / NAME).unlink()
        with self.assertRaisesRegex(release.ReleaseError, "did not upload"):
            self.run_validate()
        target = self.root / "elsewhere.tar.gz"
        target.write_bytes(BYTES)
        (self.gpu / NAME).symlink_to(target)
        with self.assertRaisesRegex(release.ReleaseError, "did not upload"):
            self.run_validate()

    def test_a_checksum_file_that_disagrees_or_holds_more_is_refused(self):
        for text in (f"{'0' * 64}  {NAME}\n", f"{DIGEST}  other.tar.gz\n", f"{DIGEST}  {NAME}\n{DIGEST}  x\n", "junk\n"):
            with self.subTest(text=text):
                (self.gpu / release.CHECKSUM_NAME).write_text(text)
                with self.assertRaises(release.ReleaseError):
                    self.run_validate()

    def test_the_source_runs_own_record_must_agree(self):
        for key, value in (("sha256", "0" * 64), ("version", "0.1.10"), ("source_commit", "b" * 40),
                           ("checked_against_source", False), ("checked_against_source", 1), ("checked_against_source", 1.0), ("consumer", "")):
            with self.subTest(key=key):
                self.calls.clear()
                (self.gpu / release.SOURCE_RECORD).write_text(json.dumps(source_record(**{key: value})))
                with self.assertRaises(release.ReleaseError):
                    self.run_validate()
                self.assertEqual(self.calls, [])

    def test_source_duplicate_members_refuse_before_fetch(self):
        valid = json.dumps(source_record())
        for key in source_record():
            with self.subTest(key=key):
                self.calls.clear()
                (self.gpu / release.SOURCE_RECORD).write_text(valid[:-1] + ", " + json.dumps(key) + ": " + json.dumps(source_record()[key]) + "}")
                with self.assertRaisesRegex(release.ReleaseError, "duplicate JSON key"):
                    self.run_validate()
                self.assertEqual(self.calls, [])

    def test_the_trusted_verification_must_agree_and_run_the_consumer(self):
        for key, value in (("sha256", "0" * 64), ("source_commit", "b" * 40), ("checked_against_source", False),
                           ("checked_against_source", 1), ("checked_against_source", 1.0), ("consumer", ""), ("target", "linux-x64")):
            with self.subTest(key=key):
                with self.assertRaisesRegex(release.ReleaseError, "gpu-runtime verification"):
                    self.run_validate(verify=self.verify(**{key: value}))

    def test_proof_fields_are_required_at_both_consumers(self):
        good = self.run_validate()
        for key, values in {"consumer": [None, True, 1, {}, " ", CONSUMER.replace("compute up", "compute no adapter"),
                                         "unrelated output"],
                            "files_verified": [None, True, 0, -1, 1.0],
                            "renderer_lock_sha256": [None, True, "x"], "package_files_cmake": [None, True, "x"], "unknown": [False]}.items():
            for value in values:
                for phase in ("source", "trusted", "final"):
                    with self.subTest(key=key, value=value, phase=phase):
                        self.calls.clear()
                        (self.gpu / release.SOURCE_RECORD).write_text(json.dumps(source_record()))
                        if phase == "source":
                            (self.gpu / release.SOURCE_RECORD).write_text(json.dumps(source_record(**{key: value})))
                        record = self.root / "record.json"; out = self.root / "out"
                        out.unlink(missing_ok=True)
                        record.write_text(json.dumps({**good, key: value}))
                        with self.assertRaises(release.ReleaseError):
                            if phase == "final":
                                self.finalize(self.gpu, record, VERSION, COMMIT, out)
                            else:
                                self.run_validate(verify=self.verify(**({key: value} if phase == "trusted" else {})))
                        self.assertFalse(out.exists())
                        if phase == "source":
                            self.assertEqual(self.calls, [])

    def test_a_verifier_failure_is_never_a_pass(self):
        def broken(archive, source_root, renderer):
            raise RuntimeError("consumer did not find an adapter")
        with self.assertRaises(RuntimeError):
            self.run_validate(verify=broken)

    def test_a_device_api_closure_problem_refuses(self):
        with self.assertRaisesRegex(release.ReleaseError, "closure"):
            self.run_validate(closure=lambda include: ["gpu_runtime/x.hpp:3: names 'pulp'"])

    def test_bad_versions_and_commits_are_refused(self):
        for version, commit in (("v0.1.11", COMMIT), ("0.1", COMMIT), (VERSION, "abc")):
            with self.subTest(version=version, commit=commit), self.assertRaises(release.ReleaseError):
                self.run_validate(version=version, commit=commit)


class Renderer(unittest.TestCase):
    def lock(self, **overrides):
        lock = {"builder": {"repository": release.BUILDER}, "milestone": "chrome/m147",
                "platforms": {"macos-arm64": {"asset": "skia.zip", "sha256": hashlib.sha256(b"zip").hexdigest()}}}
        for key, value in overrides.items():
            if key in ("asset", "sha256"):
                lock["platforms"]["macos-arm64"][key] = value
            elif key == "release":
                lock["platforms"]["macos-arm64"]["release"] = value
            elif key == "repository":
                lock["builder"]["repository"] = value
            else:
                lock[key] = value
        path = Path(tempfile.mkdtemp(prefix="lock-")) / "renderer-lock.json"
        path.write_text(json.dumps(lock))
        return path

    def test_only_the_pinned_builder_asset_is_fetched(self):
        url, asset, _ = release.renderer_asset(self.lock())
        self.assertEqual(url, f"{release.BUILDER}/releases/download/chrome/m147/skia.zip")
        for bad in ({"repository": "https://evil.example/skia-builder"}, {"milestone": "chrome/m147/../x"},
                    {"asset": "--output=/etc/x"}, {"sha256": "nope"}):
            with self.subTest(bad=bad), self.assertRaises(release.ReleaseError):
                release.renderer_asset(self.lock(**bad))

    def test_renderer_duplicate_members_refuse(self):
        path = self.lock()
        path.write_text(path.read_text().replace('"asset":', '"asset": "other.zip", "asset":'))
        with self.assertRaisesRegex(release.ReleaseError, "duplicate JSON key"):
            release.renderer_asset(path)

    def test_the_macos_rows_own_release_forms_the_url(self):
        url, _, _ = release.renderer_asset(self.lock(release="chrome/m147-attested.2"))
        self.assertEqual(url, f"{release.BUILDER}/releases/download/chrome/m147-attested.2/skia.zip")
        url, _, _ = release.renderer_asset(self.lock(release="chrome/m147"))
        self.assertTrue(url.endswith("/chrome/m147/skia.zip"))
        for bad in ("chrome/m148-attested.2", "chrome/m147-attested", "latest", "chrome/m147/../x",
                    "-K/etc/passwd", None, 7):
            with self.subTest(release=bad), self.assertRaises(release.ReleaseError):
                release.renderer_asset(self.lock(release=bad))

    def test_a_download_that_does_not_match_the_lock_is_refused(self):
        directory = Path(tempfile.mkdtemp(prefix="fetch-"))
        opener = lambda url: io.BytesIO(b"zip")  # noqa: E731
        self.assertEqual(release.fetch_renderer(self.lock(), directory, opener).read_bytes(), b"zip")
        with self.assertRaisesRegex(release.ReleaseError, "locked digest"):
            release.fetch_renderer(self.lock(), directory, lambda url: io.BytesIO(b"other"))

    def test_fetch_downloads_and_checks_the_requested_platform_row(self):
        with tempfile.TemporaryDirectory(prefix="renderer-platform-") as temporary:
            directory = Path(temporary)
            lock = self.lock()
            document = json.loads(lock.read_text())
            payload = b"linux renderer"
            document["platforms"]["linux-x64"] = {
                "asset": "skia-linux.zip", "release": "chrome/m147-attested.2",
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
            lock.write_text(json.dumps(document))

            def opener(url):
                self.assertEqual(url, f"{release.BUILDER}/releases/download/chrome/m147-attested.2/skia-linux.zip")
                return io.BytesIO(payload)

            path = release.fetch_renderer(lock, directory, opener, platform="linux-x64")
            self.assertEqual((path.name, path.read_bytes()), ("skia-linux.zip", payload))
            with self.assertRaisesRegex(release.ReleaseError, "no row for windows-x64"):
                release.fetch_renderer(lock, directory, opener, platform="windows-x64")
            with self.assertRaisesRegex(release.ReleaseError, "locked digest"):
                release.fetch_renderer(lock, directory, lambda url: io.BytesIO(b"zip"), platform="linux-x64")

    def test_the_committed_lock_reads(self):
        url, asset, sha256 = release.renderer_asset(ROOT / release.LOCK)
        self.assertTrue(url.startswith(release.BUILDER + "/releases/download/chrome/m"))
        self.assertRegex(sha256, r"^[0-9a-f]{64}$")


class TrustedControls(unittest.TestCase):
    """The default verifiers are main's own, with the signatures the gate calls."""

    def test_the_closure_check_is_mains_and_passes_on_mains_headers(self):
        self.assertEqual(release.trusted_closure(ROOT / release.HEADERS), [])

    def test_the_artifact_verifier_exposes_what_the_gate_calls(self):
        verifier = release.load_sibling("verify_gpu_runtime_artifact",
                                        release.HERE / "verify_gpu_runtime_artifact.py")
        for name in ("regenerate_package_files", "verify", "run_consumer"):
            self.assertTrue(callable(getattr(verifier, name)), name)


class Finalize(Fixture):
    def record(self, **overrides):
        record = self.run_validate()
        record.update(overrides)
        path = self.root / "record.json"
        path.write_text(json.dumps(record))
        return path

    def test_the_published_checksum_comes_from_the_published_bytes(self):
        out = self.root / release.CHECKSUM_NAME
        self.assertEqual(self.finalize(self.gpu, self.record(), VERSION, COMMIT, out), DIGEST)
        self.assertEqual(out.read_text(), f"{DIGEST}  {NAME}\n")

    def test_record_pins_must_match_the_release_source(self):
        """A well-formed digest or CMake version that the tagged source never pinned is refused."""
        cmake = json.loads((self.pins / "gpu-runtime/cmake-lock.json").read_text())["version"]
        self.assertEqual(cmake, "4.3.3")
        for field, value, message in (("renderer_lock_sha256", "0" * 64, "renderer_lock_sha256 differs"),
                                      ("package_files_cmake", "4.3.4", "package_files_cmake differs")):
            with self.subTest(field=field):
                out = self.root / "out"
                out.unlink(missing_ok=True)
                with self.assertRaisesRegex(release.ReleaseError, message):
                    self.finalize(self.gpu, self.record(**{field: value}), VERSION, COMMIT, out)
                self.assertFalse(out.exists())

    def test_legacy_macos_finalization_with_macos_only_lock(self):
        record = self.record()
        lock_path = self.pins / "gpu-runtime/cmake-lock.json"
        lock = json.loads(lock_path.read_text())
        lock["platforms"] = {"macos-arm64": lock["platforms"]["macos-arm64"]}
        lock_path.write_text(json.dumps(lock))
        output = self.root / "published.sha256"
        self.assertEqual(self.finalize(self.gpu, record, VERSION, COMMIT, output), DIGEST)
        self.assertEqual(output.read_text(), f"{DIGEST}  {NAME}\n")

    def test_finalization_requires_the_target_cmake_pin(self):
        lock_path = self.pins / "gpu-runtime/cmake-lock.json"
        lock = json.loads(lock_path.read_text())
        macos = {"macos-arm64": lock["platforms"]["macos-arm64"]}
        for target in ("darwin-arm64", "linux-x64", "linux-arm64", "windows-x64", "windows-arm64"):
            version = "0.2.18" if target.startswith("windows-") else "0.2.17"
            consumer = WINDOWS_CONSUMER if target.startswith("windows-") else CONSUMER
            for platforms in ({}, macos):
                if target == "darwin-arm64" and platforms:
                    continue
                with self.subTest(target=target, platforms=platforms):
                    lock_path.write_text(json.dumps({**lock, "platforms": platforms}))
                    record = source_record(archive=release.archive_name(version, target),
                                           version=version, target=target, ok=True, consumer=consumer,
                                           gpu_adapter_required=True, device_api_closure="ok",
                                           schema=release.SCHEMA)
                    record_path = self.root / "record.json"
                    record_path.write_text(json.dumps(record))
                    (self.gpu / record["archive"]).write_bytes(BYTES)
                    (self.gpu / release.CHECKSUM_NAME).write_text(f"{DIGEST}  {record['archive']}\n")
                    output = self.root / "out"
                    error = f"no archive for {target}" if platforms else "must pin exactly"
                    with self.assertRaisesRegex(release.ReleaseError, error):
                        self.finalize(self.gpu, record_path, version, COMMIT, output, platform=target)
                    self.assertFalse(output.exists())

    def test_unqualified_platform_cannot_validate_or_finalize(self):
        platform = "linux-x64"
        archive = f"vellum-gpu-runtime-{VERSION}-{platform}.tar.gz"
        fields = {"archive": archive, "target": platform}
        record = self.record(**fields)
        self.calls.clear()
        (self.gpu / NAME).rename(self.gpu / archive)
        (self.gpu / release.CHECKSUM_NAME).write_text(f"{DIGEST}  {archive}\n")
        (self.gpu / release.SOURCE_RECORD).write_text(json.dumps(source_record(**fields)))
        with self.assertRaisesRegex(release.ReleaseError, "validation is unqualified for linux-x64"):
            self.run_validate(platform=platform, verify=self.verify(**fields))
        self.assertEqual(self.calls, [])

        with self.assertRaisesRegex(release.ReleaseError, "finalization is unqualified for linux-x64"):
            self.finalize(self.gpu, record, VERSION, COMMIT, self.root / "out", platform=platform)

    def test_an_archive_other_than_the_validated_one_is_refused(self):
        record = self.record()
        (self.gpu / NAME).write_bytes(b"swapped after validation")
        with self.assertRaisesRegex(release.ReleaseError, "not the archive the validation job verified"):
            self.finalize(self.gpu, record, VERSION, COMMIT, self.root / "out")

    def test_a_record_for_another_release_or_without_its_checks_is_refused(self):
        out = self.root / "out"
        for key, value in (("version", "0.1.10"), ("source_commit", "b" * 40), ("ok", False),
                           ("gpu_adapter_required", False), ("device_api_closure", "skipped"), ("schema", "x"),
                           ("ok", 1.0), ("checked_against_source", 1.0), ("gpu_adapter_required", 1.0)):
            with self.subTest(key=key, value=value):
                with self.assertRaisesRegex(release.ReleaseError, f"{key} differs"):
                    self.finalize(self.gpu, self.record(**{key: value}), VERSION, COMMIT, out)
                self.assertFalse(out.exists())

    def test_a_record_with_duplicate_members_is_refused(self):
        out = self.root / "out"
        for member in ('"ok": false', '"target": "linux-x64"'):
            with self.subTest(member=member):
                record = self.record()
                record.write_text("{" + member + ", " + record.read_text()[1:])
                with self.assertRaisesRegex(release.ReleaseError, "duplicate JSON key"):
                    self.finalize(self.gpu, record, VERSION, COMMIT, out)
                self.assertFalse(out.exists())


class Workflow(unittest.TestCase):
    """The finalizer publishes the gpu-runtime archive, its checksum and its record, and gates both jobs."""

    text = (ROOT / ".github/workflows/sdk-release.yml").read_text(encoding="utf-8")

    def test_the_validation_job_holds_the_archive_to_the_release_source(self):
        self.assertIn('git worktree add --detach "$source_root" "$SOURCE_COMMIT"', self.text)
        self.assertIn("python3 scripts/verify_gpu_runtime_release.py validate", self.text)
        self.assertIn("${{ runner.temp }}/trusted-gpu-runtime-verification.json", self.text)

    def test_the_finalizer_binds_and_publishes_all_three(self):
        self.assertIn("python3 -I scripts/verify_gpu_runtime_release.py finalize", self.text)
        self.assertIn('--platform "$platform"', self.text)
        self.assertIn('--source-pins "$pins"', self.text)
        self.assertIn('git show "$SOURCE_COMMIT:gpu-runtime/$pin"', self.text)
        self.assertIn('--output "$trusted/vellum-gpu-runtime.sha256"', self.text)
        self.assertIn("python3 -I scripts/sdk_release_matrix.py assets", self.text)


if __name__ == "__main__":
    unittest.main()
