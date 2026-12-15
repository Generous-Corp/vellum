#!/usr/bin/env python3
"""Tests for the GPU test input key and the shadow step that records it."""

from __future__ import annotations

import importlib.util
import io
import json
import re
import struct
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "gpu-macos.yml"
SCRIPT = Path(__file__).with_name("gpu_proof_input_key.py")
SPEC = importlib.util.spec_from_file_location("gpu_proof_input_key", SCRIPT)
assert SPEC and SPEC.loader
keyer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(keyer)

COMMIT_A = "a" * 40
COMMIT_B = "b" * 40
STEP = "Record the GPU test input key (shadow)"


def macho(code: bytes, uuid: bytes, signature: bytes, identity: str) -> bytes:
    """A thin arm64 Mach-O: LC_UUID, LC_CODE_SIGNATURE, a body naming the
    provider by its identity, then the signature blob."""
    body = code + b"@rpath/libvellum-skia-dawn-provider-" + identity.encode() + b".dylib\0"
    sizeofcmds = 24 + 16
    sig_offset = 32 + sizeofcmds + len(body)
    header = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x0100000C, 0, 6, 2, sizeofcmds, 0, 0)
    commands = struct.pack("<II16s", 0x1B, 24, uuid) + struct.pack("<IIII", 0x1D, 16, sig_offset, len(signature))
    return header + commands + body + signature


def archive(directory: Path, name: str, members: dict[str, bytes]) -> Path:
    path = directory / name
    with tarfile.open(path, "w:gz") as tar:
        for member, data in members.items():
            info = tarfile.TarInfo(member)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


class Build:
    """One proof's inputs, written to their own directory."""

    def __init__(self, root: Path, *, commit=COMMIT_A, identity="800cce9af8a1", uuid=b"\1" * 16,
                 signature=b"S1" * 8, code=b"CODE", lock=b"lock-1", test_data=b"data",
                 build_name="build-gpu"):
        self.commit = commit
        root.mkdir(parents=True)
        self.workspace = root / "ws"
        self.workspace.mkdir()
        (self.workspace / "renderer-lock.json").write_bytes(lock)
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True)
        (self.workspace / "fixtures").mkdir()
        (self.workspace / "fixtures" / "f.txt").write_text("fixture")
        subprocess.run(["git", "-C", str(self.workspace), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.workspace), "-c", "user.name=t", "-c", "user.email=t@t",
                        "commit", "-qm", "t"], check=True)
        self.build = self.workspace / build_name
        self.build.mkdir()
        binary = self.build / "gpu_test"
        binary.write_bytes(macho(code, uuid, signature, identity))
        (self.build / "data.bin").write_bytes(test_data)
        metadata = json.dumps({"source_commit": commit, "files": [
            {"path": f"sdk/lib/libvellum-skia-dawn-provider-{identity}.dylib",
             "sha256": hashlib_hex(uuid + signature)}]}).encode()
        self.sdk = archive(root, "vellum-sdk-0.2.7-darwin-arm64.tar.gz", {
            "metadata.json": metadata,
            f"sdk/lib/libvellum-skia-dawn-provider-{identity}.dylib": macho(code, uuid, signature, identity),
            "web/manifest.json": json.dumps({"source_commit": commit}).encode(),
        })
        self.ctest = root / "gpu.json"
        self.ctest.write_text(json.dumps({"tests": [{
            "name": "vellum.gpu.effects",
            "command": [str(binary), "--data", str(self.build / "data.bin")],
            "properties": [{"name": "WORKING_DIRECTORY", "value": str(self.build)}],
        }]}))

    def key(self) -> str:
        out = self.workspace.parent / "key.json"
        args = ["--source-commit", self.commit, "--workspace", str(self.workspace),
                "--build-dir", str(self.build), "--archive", str(self.sdk),
                "--ctest-json", str(self.ctest), "--repo-file", "renderer-lock.json",
                "--tree", "fixtures", "--environment", "macos=25A1", "--output", str(out)]
        self.status = keyer.main(args)
        if self.status != 0:
            return ""
        return json.loads(out.read_text())["key"]


def hashlib_hex(data: bytes) -> str:
    import hashlib
    return hashlib.sha256(data).hexdigest()


class KeyTests(unittest.TestCase):
    def key(self, **changes) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            build = Build(Path(tmp) / "b", **changes)
            key = build.key()
            self.assertEqual(build.status, 0)
            return key

    def test_rebuild_of_the_same_sources_keeps_the_key(self):
        same = self.key(commit=COMMIT_B, identity="9a4f99fc32ee", uuid=b"\2" * 16, signature=b"S2" * 8)
        self.assertEqual(self.key(), same)

    def test_build_directory_location_does_not_count(self):
        self.assertEqual(self.key(), self.key(build_name="other-build"))

    def test_code_change_changes_the_key(self):
        self.assertNotEqual(self.key(), self.key(code=b"EDIT"))

    def test_renderer_lock_change_changes_the_key(self):
        # The identity tag hashes the lock; normalizing the tag must not hide it.
        self.assertNotEqual(self.key(), self.key(lock=b"lock-2"))

    def test_file_named_by_a_test_command_counts(self):
        self.assertNotEqual(self.key(), self.key(test_data=b"other"))

    def test_identity_alone_is_normalized_not_ignored(self):
        # A different identity with a different code byte still differs.
        self.assertNotEqual(self.key(), self.key(identity="9a4f99fc32ee", code=b"EDIT"))

    def test_uuid_and_signature_are_zeroed_in_place(self):
        a = keyer.normalize_macho(macho(b"X", b"\1" * 16, b"S1" * 8, "800cce9af8a1"))
        b = keyer.normalize_macho(macho(b"X", b"\2" * 16, b"S2" * 8, "800cce9af8a1"))
        self.assertEqual(a, b)
        self.assertEqual(len(a), len(macho(b"X", b"\1" * 16, b"S1" * 8, "800cce9af8a1")))

    def test_non_macho_is_hashed_as_is(self):
        fat = b"\xca\xfe\xba\xbe" + b"\0" * 40
        self.assertEqual(keyer.normalize_macho(fat), fat)

    def test_malformed_macho_fails_instead_of_keying(self):
        broken = struct.pack("<IIIIIIII", 0xFEEDFACF, 0, 0, 6, 3, 400, 0, 0)
        with self.assertRaises(ValueError):
            keyer.normalize_macho(broken)

    def test_a_listing_without_gpu_tests_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            build = Build(Path(tmp) / "b")
            build.ctest.write_text(json.dumps({"tests": []}))
            self.assertEqual(build.key(), "")
            self.assertEqual(build.status, 1)


class ShadowStepTests(unittest.TestCase):
    """The shadow step records and looks up a key and can never skip anything."""

    @classmethod
    def setUpClass(cls):
        text = WORKFLOW.read_text()
        cls.workflow = text
        start = text.index(f"      - name: {STEP}\n")
        end = text.index("\n      - name: ", start + 1)
        cls.step = text[start:end]

    def test_step_runs_before_the_gpu_tests_and_never_fails_the_proof(self):
        self.assertLess(self.workflow.index(STEP),
                        self.workflow.index("      - name: Run native, capture, and sterile-consumer tests"))
        self.assertIn("\n        continue-on-error: true\n", self.step)

    def test_step_runs_the_base_copy_of_the_key_script(self):
        self.assertIn('git show "$base:scripts/gpu_proof_input_key.py"', self.step)
        self.assertNotIn("python3 -I scripts/gpu_proof_input_key.py", self.step)

    def test_only_a_landed_fresh_first_attempt_counts_as_trusted(self):
        for rule in ('r["conclusion"] == "success"', 'r["run_attempt"] == 1',
                     'r["head_repo"] == repo', 'timedelta(hours=24)',
                     'r["head_branch"].startswith("gh-readonly-queue/main/")',
                     'r["event"] == "push" and r["head_branch"] == "main"',
                     '"merge-base", "--is-ancestor"',
                     'r["path"] == ".github/workflows/gpu-macos.yml"'):
            self.assertIn(rule, self.step)
        # Pull-request runs are measured in their own tiers, never trusted.
        self.assertIn('tier = "same_pr" if pr_head', self.step)

    def test_only_the_key_upload_reads_the_shadow_outputs(self):
        upload = "      - name: Upload the GPU test input key (shadow)\n"
        start = self.workflow.index(upload)
        end = self.workflow.index("\n      - name: ", start + 1)
        outside = self.workflow[:start] + self.workflow[end:]
        self.assertIsNone(re.search(r"steps\.input-key\.outputs", outside))
        self.assertIn("\n        continue-on-error: true\n", self.workflow[start:end])


if __name__ == "__main__":
    unittest.main()
