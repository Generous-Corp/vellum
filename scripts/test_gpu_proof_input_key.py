#!/usr/bin/env python3
"""Tests for the GPU test input key and the shadow step that records it."""

from __future__ import annotations

import importlib.util
import io
import json
import os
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


def current_version() -> str:
    """Read the framework version from the CMake project declaration."""
    text = (ROOT / "CMakeLists.txt").read_text(encoding="utf-8")
    found = re.findall(
        r"^project\(vellum\s+VERSION\s+([0-9]+\.[0-9]+\.[0-9]+)\b",
        text,
        re.MULTILINE | re.IGNORECASE,
    )
    if len(found) != 1:
        raise RuntimeError("CMakeLists.txt must declare exactly one project(Vellum VERSION ...)")
    return found[0]


VERSION = current_version()


def macho(code: bytes, uuid: bytes, signature: bytes, identity: str) -> bytes:
    """A thin arm64 Mach-O: LC_UUID, LC_CODE_SIGNATURE, a body naming the
    provider by its identity, then the signature blob."""
    body = code + b"@rpath/libvellum-skia-dawn-provider-" + identity.encode() + b".dylib\0"
    sizeofcmds = 24 + 16
    sig_offset = 32 + sizeofcmds + len(body)
    header = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x0100000C, 0, 6, 2, sizeofcmds, 0, 0)
    commands = struct.pack("<II16s", 0x1B, 24, uuid) + struct.pack("<IIII", 0x1D, 16, sig_offset, len(signature))
    return header + commands + body + signature


def archive(directory: Path, name: str, members: dict[str, bytes], infos: list | None = None) -> Path:
    path = directory / name
    with tarfile.open(path, "w:gz") as tar:
        for member, data in members.items():
            info = tarfile.TarInfo(member)
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))
        for info in infos or []:
            tar.addfile(info)
    return path


def link(name: str, target: str, kind: bytes, mode: int = 0o777) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type, info.linkname, info.mode = kind, target, mode
    return info


class Build:
    """One proof's inputs, written to their own directory."""

    def __init__(self, root: Path, *, commit=COMMIT_A, identity="800cce9af8a1", uuid=b"\1" * 16,
                 signature=b"S1" * 8, code=b"CODE", lock=b"lock-1", test_data=b"data",
                 build_name="build-gpu", argument_form="absolute", sdk_mode=0o644, sdk_links=None):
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
        data_argument = {"absolute": ["--data", str(self.build / "data.bin")],
                         "relative": ["--data", "data.bin"],
                         "option": ["--data=" + str(self.build / "data.bin")]}[argument_form]
        metadata = json.dumps({"source_commit": commit, "files": [
            {"path": f"sdk/lib/libvellum-skia-dawn-provider-{identity}.dylib",
             "sha256": hashlib_hex(uuid + signature)}]}).encode()
        self.sdk = archive(root, f"vellum-sdk-{VERSION}-darwin-arm64.tar.gz", {
            "metadata.json": metadata,
            f"sdk/lib/libvellum-skia-dawn-provider-{identity}.dylib": macho(code, uuid, signature, identity),
            "web/manifest.json": json.dumps({"source_commit": commit}).encode(),
        }, infos=sdk_links)
        if sdk_mode != 0o644:
            # Rewrite the archive with one member's permission bits changed.
            with tarfile.open(self.sdk) as tar:
                members = [(m, tar.extractfile(m).read() if m.isfile() else None) for m in tar]
            with tarfile.open(self.sdk, "w:gz") as tar:
                for m, data in members:
                    if m.name == "web/manifest.json":
                        m.mode = sdk_mode
                    tar.addfile(m, io.BytesIO(data) if data is not None else None)
        self.ctest = root / "gpu.json"
        self.ctest.write_text(json.dumps({"tests": [{
            "name": "vellum.gpu.effects",
            "command": [str(binary)] + data_argument,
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


    def test_relative_and_option_value_file_arguments_count(self):
        for form in ("relative", "option"):
            with self.subTest(form=form):
                self.assertNotEqual(self.key(argument_form=form), self.key(argument_form=form, test_data=b"other"))

    def test_archive_permission_bits_count(self):
        self.assertNotEqual(self.key(), self.key(sdk_mode=0o755))

    def test_a_symlink_and_a_hard_link_to_the_same_target_differ(self):
        sym = self.key(sdk_links=[link("sdk/lib/alias", "web/manifest.json", tarfile.SYMTYPE)])
        hard = self.key(sdk_links=[link("sdk/lib/alias", "web/manifest.json", tarfile.LNKTYPE)])
        self.assertNotEqual(sym, hard)

    def test_a_name_twice_in_an_archive_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            build = Build(Path(tmp) / "b", sdk_links=[link("web/manifest.json", "metadata.json", tarfile.SYMTYPE)])
            self.assertEqual(build.key(), "")
            self.assertEqual(build.status, 1)

    def test_an_empty_environment_value_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            build = Build(Path(tmp) / "b")
            args = ["--source-commit", COMMIT_A, "--workspace", str(build.workspace), "--build-dir", str(build.build),
                    "--archive", str(build.sdk), "--ctest-json", str(build.ctest), "--environment", "xcode= ",
                    "--output", str(Path(tmp) / "k.json")]
            with self.assertRaises(SystemExit):
                keyer.main(args)


class MachOValidationTests(unittest.TestCase):
    """normalize_macho zeroes only a well-formed UUID and signature."""

    GOOD = macho(b"X", b"\1" * 16, b"S1" * 8, "800cce9af8a1")

    def patched(self, offset: int, fmt: str, *values) -> bytes:
        data = bytearray(self.GOOD)
        struct.pack_into(fmt, data, offset, *values)
        return bytes(data)

    def refused(self, data: bytes) -> None:
        with self.assertRaises(ValueError):
            keyer.normalize_macho(data)

    def test_control_the_well_formed_binary_normalizes(self):
        self.assertEqual(len(keyer.normalize_macho(self.GOOD)), len(self.GOOD))

    def test_a_table_larger_than_the_file_is_refused(self):
        self.refused(self.patched(20, "<I", len(self.GOOD)))

    def test_an_undersized_or_oversized_uuid_command_is_refused(self):
        self.refused(self.patched(32, "<II", 0x1B, 16))
        self.refused(self.patched(32, "<II", 0x1B, 32))

    def test_a_wrong_size_signature_command_is_refused(self):
        self.refused(self.patched(56, "<II", 0x1D, 24))

    def test_a_signature_inside_the_load_commands_is_refused(self):
        self.refused(self.patched(64, "<II", 32, 16))

    def test_a_signature_that_does_not_end_the_file_is_refused(self):
        dataoff, datasize = struct.unpack_from("<II", self.GOOD, 64)
        self.refused(self.patched(64, "<II", dataoff - 4, datasize))
        self.refused(self.GOOD + b"tail")

    def test_commands_that_do_not_fill_the_table_are_refused(self):
        self.refused(self.patched(16, "<I", 1))

    def test_a_second_uuid_command_is_refused(self):
        self.refused(self.patched(56, "<II", 0x1B, 16))


class ShadowStepTests(unittest.TestCase):
    """The shadow step records a key without credentials; a hosted job looks
    it up; neither can skip anything."""

    @classmethod
    def setUpClass(cls):
        text = WORKFLOW.read_text()
        cls.workflow = text
        start = text.index(f"      - name: {STEP}\n")
        end = text.index("\n      - name: ", start + 1)
        cls.step = text[start:end]
        start = text.index("\n  gpu-input-key-lookup:\n")
        cls.lookup = text[start:text.index("\n  cancel-destroyed-groups:\n", start)]

    def test_step_runs_before_the_gpu_tests_and_never_fails_the_proof(self):
        self.assertLess(self.workflow.index(STEP),
                        self.workflow.index("      - name: Run native, capture, and sterile-consumer tests"))
        self.assertIn("\n        continue-on-error: true\n", self.step)

    def test_step_runs_the_base_copy_of_the_key_script(self):
        self.assertIn('git show "$base:scripts/gpu_proof_input_key.py"', self.step)
        self.assertNotIn("python3 -I scripts/gpu_proof_input_key.py", self.step)

    def test_the_record_step_holds_no_credential(self):
        # ctest reads the change's build in this step, and the keyer runs from
        # a directory that build could write: no token may be in reach.
        for forbidden in ("GH_TOKEN", "GITHUB_TOKEN", "github.token", "secrets.", "gh api", "curl "):
            self.assertNotIn(forbidden, self.step, forbidden)
        self.assertNotRegex(self.step, r"\n        env:")

    def test_the_lookup_runs_main_rules_on_a_clean_hosted_runner_with_read_scopes(self):
        self.assertIn("    runs-on: ubuntu-24.04\n", self.lookup)
        self.assertIn("    needs: gpu-macos-arm64\n", self.lookup)
        self.assertIn("    continue-on-error: true\n", self.lookup)
        self.assertIn("    permissions:\n      actions: read\n      contents: read\n    steps:\n", self.lookup)
        self.assertIn("          ref: main\n          persist-credentials: false\n", self.lookup)
        self.assertIn("python3 -I scripts/gpu_proof_input_key.py tiers", self.lookup)
        # It reads nothing the change built: no build tree, no artifact, no ctest.
        for forbidden in ("build-gpu", "ctest", "download-artifact", "upload-artifact", "GITHUB_WORKSPACE"):
            self.assertNotIn(forbidden, self.lookup, forbidden)
        # Both strings from the proof job are validated before any use.
        self.assertLess(self.lookup.index('[[ ! "$INPUT_KEY" =~ ^[0-9a-f]{64}$ ]]'), self.lookup.index("gh api"))
        self.assertIn('[[ ! "$PR_HEAD" =~ ^[0-9a-f]{40}$ ]]', self.lookup)
        # Each failure ends the step cleanly, and an incomplete search says so.
        self.assertNotIn("exit 1", self.lookup)
        self.assertIn("--paginate", self.lookup)
        self.assertEqual(self.lookup.count("complete=0"), 6)
        self.assertIn('incomplete=(--incomplete)', self.lookup)
        self.assertIn(".run_started_at", self.lookup)
        # Each candidate carries the producer's own start, which the age window uses.
        self.assertIn("created_at, run_started_at, updated_at", self.lookup)
        # ... and when main first carried the producer's commit, from the push runs on main.
        self.assertIn("workflows/gpu-macos.yml/runs?event=push&branch=main", self.lookup)
        self.assertIn("--main-pushes", self.lookup)

    def tiers(self, candidates: list[dict], pr_head: str = "", as_of: str | None = None,
              incomplete: bool = False, pushes: list[dict] | None = None) -> dict:
        """Run the tier rules against a repository whose main has one landed
        commit, beside one commit main never received."""
        from datetime import datetime, timezone
        as_of = as_of or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "landed"], check=True)
            landed = subprocess.run(git + ["rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
            subprocess.run(git + ["update-ref", "refs/remotes/origin/main", landed], check=True)
            subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "ejected"], check=True)
            ejected = subprocess.run(git + ["rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
            subprocess.run(git + ["checkout", "-q", landed], check=True)
            subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "queue tip"], check=True)
            tip = subprocess.run(git + ["rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
            shas = {"landed": landed, "ejected": ejected, "tip": tip}
            if pushes is None:
                # By default main moved to the landed commit well before this run started.
                pushes = [{"created_at": "2000-01-01T00:00:00Z", "head_sha": "landed"}]
            (repo / "pushes.jsonl").write_text("".join(
                json.dumps(dict(x, head_sha=shas.get(x["head_sha"], x["head_sha"]))) + "\n" for x in pushes))
            rows = repo / "candidates.jsonl"
            rows.write_text("".join(json.dumps(dict(c, head_sha=shas.get(c["head_sha"], c["head_sha"]))) + "\n"
                                    for c in candidates))
            out = subprocess.run(["python3", "-I", str(SCRIPT), "tiers", "--candidates", str(rows),
                                  "--repository", "o/r", "--as-of", as_of, "--pr-head", pr_head,
                                  "--main-pushes", str(repo / "pushes.jsonl"),
                                  "--git-dir", str(repo)] + (["--incomplete"] if incomplete else []),
                                 check=True, capture_output=True, text=True).stdout
        result = json.loads(out)
        self.last_complete = result["complete"]
        return {tier: value["run"] for tier, value in result["tiers"].items()}

    @staticmethod
    def candidate(run_id: int, **overrides) -> dict:
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc) - timedelta(minutes=1)
        row = {"id": run_id, "event": "merge_group", "path": ".github/workflows/gpu-macos.yml",
               "conclusion": "success", "run_attempt": 1, "head_sha": "landed",
               "head_branch": "gh-readonly-queue/main/pr-1-x", "repo": "o/r", "head_repo": "o/r",
               "created_at": (now - timedelta(minutes=40)).strftime("%Y-%m-%dT%H:%M:%SZ"),
               "run_started_at": (now - timedelta(minutes=40)).strftime("%Y-%m-%dT%H:%M:%SZ"),
               "updated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ")}
        row.update(overrides)
        return row

    def test_a_landed_queue_receipt_is_trusted(self):
        self.assertEqual(self.tiers([self.candidate(1)])["trusted"], "1")

    def test_a_matching_receipt_from_an_unlanded_commit_is_never_trusted(self):
        tiers = self.tiers([self.candidate(2, head_sha="ejected"),
                            self.candidate(3, head_sha="0" * 40)])
        self.assertEqual(tiers["trusted"], "")
        self.assertEqual(tiers["unlanded"], "2")

    def test_retried_stale_failed_or_foreign_receipts_are_ignored(self):
        tiers = self.tiers([self.candidate(4, run_attempt=2),
                            self.candidate(5, run_started_at="2020-01-01T00:00:00Z"),
                            self.candidate(6, conclusion="failure"),
                            self.candidate(7, head_repo="fork/r")])
        self.assertTrue(all(run == "" for run in tiers.values()), tiers)

    def test_pull_request_proofs_are_measured_apart(self):
        tiers = self.tiers([self.candidate(8, event="pull_request", head_sha="a" * 40, head_branch="b"),
                            self.candidate(9, event="pull_request", head_sha="c" * 40, head_branch="b")],
                           pr_head="a" * 40)
        self.assertEqual((tiers["trusted"], tiers["same_pr"], tiers["other_pr"]), ("", "8", "9"))

    def test_a_receipt_from_the_future_or_finished_after_this_run_started_is_ignored(self):
        from datetime import datetime, timedelta, timezone
        as_of = datetime.now(timezone.utc)
        stamp = lambda delta: (as_of + delta).strftime("%Y-%m-%dT%H:%M:%SZ")
        text = stamp(timedelta(0))
        # Created ten minutes after this run started: beyond the skew allowance.
        self.assertEqual(self.tiers([self.candidate(10, run_started_at=stamp(timedelta(minutes=10)),
                                                    updated_at=stamp(timedelta(minutes=10)))], as_of=text)["trusted"], "")
        # Finished while this run was proving: not a receipt this run could have used.
        self.assertEqual(self.tiers([self.candidate(11, run_started_at=stamp(-timedelta(minutes=30)),
                                                    updated_at=stamp(timedelta(minutes=1)))], as_of=text)["trusted"], "")
        # Control: finished just before this run started.
        self.assertEqual(self.tiers([self.candidate(12, run_started_at=stamp(-timedelta(minutes=30)),
                                                    updated_at=stamp(-timedelta(seconds=1)))], as_of=text)["trusted"], "12")

    def test_a_producer_that_landed_after_this_run_started_is_not_trusted_at_startup(self):
        # 1192-r2-f1: the queue fast-forwards main to a commit created before its
        # proof ran, so a producer can finish before this run starts, land during
        # it, and carry an old commit date. Only the push to main says when.
        from datetime import datetime, timedelta, timezone
        as_of = datetime.now(timezone.utc).replace(microsecond=0)
        stamp = lambda delta: (as_of + delta).strftime("%Y-%m-%dT%H:%M:%SZ")
        row = dict(self.candidate(14), updated_at=stamp(-timedelta(minutes=5)))
        late = self.tiers([row], as_of=stamp(timedelta(0)),
                          pushes=[{"created_at": stamp(timedelta(minutes=3)), "head_sha": "landed"}])
        self.assertEqual((late["trusted"], late["unlanded"]), ("", "14"))
        # Control: the same producer landed before this run started.
        early = self.tiers([row], as_of=stamp(timedelta(0)),
                           pushes=[{"created_at": stamp(-timedelta(minutes=3)), "head_sha": "landed"}])
        self.assertEqual((early["trusted"], early["unlanded"]), ("14", ""))
        # No push to main at all fails closed.
        self.assertEqual(self.tiers([row], as_of=stamp(timedelta(0)), pushes=[])["trusted"], "")

    def test_a_producer_that_landed_as_an_ancestor_in_a_batch_is_trusted(self):
        # 1192-r2-f1, round 3: a later queue group can advance main over earlier
        # groups in one push, so the push names only the tip, not the producer.
        from datetime import datetime, timedelta, timezone
        as_of = datetime.now(timezone.utc).replace(microsecond=0)
        stamp = lambda delta: (as_of + delta).strftime("%Y-%m-%dT%H:%M:%SZ")
        row = dict(self.candidate(18), updated_at=stamp(-timedelta(minutes=5)))
        batch = self.tiers([row], as_of=stamp(timedelta(0)),
                           pushes=[{"created_at": stamp(-timedelta(minutes=3)), "head_sha": "tip"}])
        self.assertEqual((batch["trusted"], batch["unlanded"]), ("18", ""))
        # Control: the same batch push that started after this run is not startup landing.
        after = self.tiers([row], as_of=stamp(timedelta(0)),
                           pushes=[{"created_at": stamp(timedelta(minutes=3)), "head_sha": "tip"}])
        self.assertEqual((after["trusted"], after["unlanded"]), ("", "18"))
        # An ejected commit is on no push's history.
        ejected = self.tiers([dict(row, id=19, head_sha="ejected")], as_of=stamp(timedelta(0)),
                             pushes=[{"created_at": stamp(-timedelta(minutes=3)), "head_sha": "tip"}])
        self.assertEqual((ejected["trusted"], ejected["unlanded"]), ("", "19"))

    def test_queue_time_does_not_use_up_the_producers_24_hour_window(self):
        # 1192-r2-f1: the window runs from the producer's run_started_at. A run
        # created 26 h ago that sat queued for 3 h started 23 h ago and counts.
        from datetime import datetime, timedelta, timezone
        as_of = datetime.now(timezone.utc).replace(microsecond=0)
        stamp = lambda delta: (as_of + delta).strftime("%Y-%m-%dT%H:%M:%SZ")
        queued = self.candidate(15, created_at=stamp(-timedelta(hours=26)),
                                run_started_at=stamp(-timedelta(hours=23)), updated_at=stamp(-timedelta(hours=22)))
        self.assertEqual(self.tiers([queued], as_of=stamp(timedelta(0)))["trusted"], "15")
        # Control: started 25 h ago is outside the window whatever its creation time.
        stale = dict(queued, id=16, run_started_at=stamp(-timedelta(hours=25)))
        self.assertEqual(self.tiers([stale], as_of=stamp(timedelta(0)))["trusted"], "")

    def test_an_incomplete_search_reports_unknown_never_a_miss(self):
        tiers = self.tiers([self.candidate(13)], incomplete=True)
        self.assertFalse(self.last_complete)
        self.assertTrue(all(run == "" for run in tiers.values()), tiers)
        self.tiers([self.candidate(13)])
        self.assertTrue(self.last_complete)

    def test_only_the_key_upload_and_the_job_outputs_read_the_shadow_outputs(self):
        readers = [line.strip() for line in self.workflow.splitlines() if "steps.input-key.outputs" in line]
        self.assertEqual(readers, [
            "input_key: ${{ steps.input-key.outputs.key }}",
            "input_key_pr_head: ${{ steps.input-key.outputs.pr_head }}",
            "if: steps.classify.outputs.unaffected != 'true' && steps.depth.outputs.cheap != 'true' && "
            "steps.reuse.outputs.run_id == '' && steps.input-key.outputs.key != ''",
            "name: vellum-gpu-input-key-${{ steps.input-key.outputs.key }}"])
        job_readers = [line.strip() for line in self.workflow.splitlines() if "outputs.input_key" in line]
        self.assertEqual(job_readers, [
            "if: ${{ !cancelled() && needs.gpu-macos-arm64.outputs.input_key != '' }}",
            "INPUT_KEY: ${{ needs.gpu-macos-arm64.outputs.input_key }}",
            "PR_HEAD: ${{ needs.gpu-macos-arm64.outputs.input_key_pr_head }}"])
        upload = "      - name: Upload the GPU test input key (shadow)\n"
        start = self.workflow.index(upload)
        end = self.workflow.index("\n      - name: ", start + 1)
        self.assertIn("\n        continue-on-error: true\n", self.workflow[start:end])


if __name__ == "__main__":
    unittest.main()
