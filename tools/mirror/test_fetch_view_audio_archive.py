#!/usr/bin/env python3
"""Negative controls for the pinned Pulp view-audio archive fetch."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import stat
import sys
import tempfile
import unittest
from pathlib import Path


HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("fetch_view_audio_archive", HERE / "fetch_view_audio_archive.py")
assert spec and spec.loader
fva = importlib.util.module_from_spec(spec)
sys.modules["fetch_view_audio_archive"] = fva
spec.loader.exec_module(fva)

REPO = "Generous-Corp/pulp"
PULP_SHA = "a" * 40
WORKFLOW_SHA = PULP_SHA
RECEIPT = "provenance/mirror/receipts/20990101-aaaaaaaaaaaa.json"
TAG = f"artifact/pulp-view-audio/{PULP_SHA}"
ARCHIVE = b"!<arch>\npublished pulp-view-audio\n"
BUNDLE = b'{"mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json"}\n'
FLOOR = b"pulp::view::Meter::set_level(float, float)\ntypeinfo for pulp::view::Meter\n"
GATE = b"archive-symbol-closure: view-core: clean\n"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FetchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "vellum"
        receipts = self.root / "provenance/mirror/receipts"
        receipts.mkdir(parents=True)
        (receipts / "index.json").write_text(json.dumps(
            {"schema": fva.INDEX_SCHEMA, "receipts": [RECEIPT]}), encoding="utf-8")
        (self.root / RECEIPT).write_text(json.dumps(
            {"schema": fva.RECEIPT_SCHEMA, "pulp_repository": REPO, "pulp_sha": PULP_SHA}),
            encoding="utf-8")
        self.manifest = {
            "schema": fva.MANIFEST_SCHEMA,
            "source": {"repository": REPO, "sha": PULP_SHA},
            "target": "pulp-view-audio",
            "archive": {"name": "libpulp-view-audio.a", "sha256": sha(ARCHIVE), "size": len(ARCHIVE)},
            "workflow": {"run_id": "4242", "workflow_sha": WORKFLOW_SHA},
            "symbol_floor": {"name": "pulp-view-audio-symbol-floor.txt", "sha256": sha(FLOOR), "symbols": 2},
            "symbol_floor_gate": {"exit_code": 0, "sha256": sha(GATE)},
            "rebuild": {"kind": "separate-build-dir", "identical": True, "sha256": sha(ARCHIVE)},
        }
        self.floor, self.gate = FLOOR, GATE
        self.assets: dict[str, bytes] = {}
        self.publish()
        self.out = Path(self.tmp.name) / "out"
        self.gh_log = Path(self.tmp.name) / "gh.log"
        self.gh_status = Path(self.tmp.name) / "gh.status"
        self.gh_status.write_text("0", encoding="utf-8")
        self.gh = Path(self.tmp.name) / "gh"
        self.gh.write_text(
            f"#!{sys.executable}\nimport pathlib, sys\n"
            "import os\n"
            "token = 'token' if os.environ.get('GH_TOKEN') or os.environ.get('GITHUB_TOKEN') else 'no-token'\n"
            f"pathlib.Path({str(self.gh_log)!r}).open('a').write(token + ' ' + ' '.join(sys.argv[1:]) + '\\n')\n"
            "rejected = os.environ.get('FAKE_GH_REJECT')\n"
            "if rejected and sys.argv[3].endswith(rejected):\n"
            "    raise SystemExit(1)\n"
            f"raise SystemExit(int(pathlib.Path({str(self.gh_status)!r}).read_text()))\n",
            encoding="utf-8")
        self.gh.chmod(self.gh.stat().st_mode | stat.S_IXUSR)
        self.urls: list[str] = []

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def publish(self, **overrides: object) -> None:
        """Serve the release assets and pin them in the descriptor."""
        floor = getattr(self, "floor", FLOOR)
        gate = getattr(self, "gate", GATE)
        manifest_bytes = (json.dumps(self.manifest, sort_keys=True) + "\n").encode()
        sums = "".join(f"{sha(data)}  {name}\n" for name, data in (
            ("libpulp-view-audio.a", ARCHIVE), ("pulp-view-audio-archive.manifest.json", manifest_bytes),
            ("pulp-view-audio-symbol-floor.txt", floor), ("pulp-view-audio-symbol-floor-gate.txt", gate))).encode()
        self.assets = {"libpulp-view-audio.a": ARCHIVE,
                       "pulp-view-audio-archive.manifest.json": manifest_bytes,
                       "pulp-view-audio-symbol-floor.txt": floor,
                       "pulp-view-audio-symbol-floor-gate.txt": gate,
                       "SHA256SUMS": sums,
                       "pulp-view-audio-archive.sigstore.json": BUNDLE}
        descriptor = {
            "schema": fva.DESCRIPTOR_SCHEMA,
            "pulp_repository": REPO,
            "source_sha": PULP_SHA,
            "export_receipt": RECEIPT,
            "release_tag": TAG,
            "workflow_run_id": 4242,
            "workflow_sha": WORKFLOW_SHA,
            "archive": {"name": "libpulp-view-audio.a", "sha256": sha(ARCHIVE), "size": len(ARCHIVE)},
            "manifest": {"name": "pulp-view-audio-archive.manifest.json", "sha256": sha(manifest_bytes)},
            "symbol_floor": {"name": "pulp-view-audio-symbol-floor.txt", "sha256": sha(floor)},
            "symbol_floor_gate": {"name": "pulp-view-audio-symbol-floor-gate.txt", "sha256": sha(gate)},
            "checksums": {"name": "SHA256SUMS", "sha256": sha(sums)},
            "attestation_bundle": {"name": "pulp-view-audio-archive.sigstore.json", "sha256": sha(BUNDLE)},
        }
        descriptor.update(overrides)
        self.write_descriptor(descriptor)

    def write_descriptor(self, descriptor: dict, platform: str = "darwin-arm64") -> None:
        (self.root / fva.descriptor_path(platform)).write_text(json.dumps(descriptor), encoding="utf-8")

    def descriptor(self) -> dict:
        return json.loads((self.root / fva.DESCRIPTOR_PATH).read_text(encoding="utf-8"))

    def fetcher(self, url: str, destination: Path) -> None:
        self.urls.append(url)
        name = url.rsplit("/", 1)[-1]
        if name not in self.assets:
            raise OSError(f"404 {url}")
        destination.write_bytes(self.assets[name])

    def fetch(self) -> dict:
        return fva.fetch(self.root, REPO, self.out, str(self.gh), self.fetcher)

    LINUX = "linux-arm64"
    # Another commit than the receipt's, so nothing here can pass on the receipt.
    LINUX_SHA = "b" * 40
    LINUX_TAG = f"artifact/pulp-view-audio-linux-arm64/{LINUX_SHA}"

    def write_record(self, key: str = LINUX, *, listed: bool = True, **overrides: object) -> Path:
        records = self.root / "provenance/framework/platforms"
        (records / key).mkdir(parents=True, exist_ok=True)
        path = records / key / "record.json"
        path.write_text(json.dumps({
            "schema": "vellum.framework-platform-closure.v1", "platform": key,
            "pulp_repository": REPO, "pulp_sha": self.LINUX_SHA, **overrides}), encoding="utf-8")
        (records / "index.json").write_text(json.dumps({
            "schema": "vellum.framework-platform-index.v1",
            "platforms": {key: f"provenance/framework/platforms/{key}/record.json"} if listed else {},
        }), encoding="utf-8")
        return path

    def pin_linux(self, manifest_platform: object = LINUX, **overrides: object) -> None:
        """Pin the served assets as the Linux ARM64 release, beside the darwin one."""
        darwin = (self.root / fva.DESCRIPTOR_PATH).read_bytes()
        self.manifest.pop("platform", None)
        if manifest_platform is not None:
            self.manifest["platform"] = manifest_platform
        self.manifest["source"]["sha"] = self.manifest["workflow"]["workflow_sha"] = self.LINUX_SHA
        self.publish(**{"platform": self.LINUX, "release_tag": self.LINUX_TAG,
                        "source_sha": self.LINUX_SHA, "workflow_sha": self.LINUX_SHA,
                        "platform_record": f"provenance/framework/platforms/{self.LINUX}/record.json",
                        **overrides})
        descriptor = self.descriptor()
        if "export_receipt" not in overrides:
            del descriptor["export_receipt"]
        self.write_descriptor(descriptor, self.LINUX)
        self.write_record()
        (self.root / fva.DESCRIPTOR_PATH).write_bytes(darwin)

    def fetch_linux(self) -> dict:
        return fva.fetch(self.root, REPO, self.out, str(self.gh), self.fetcher, platform=self.LINUX)

    def test_each_platform_is_pinned_by_its_own_descriptor(self) -> None:
        with self.assertRaisesRegex(fva.Unusable, "linux-arm64 archive is not pinned yet"):
            self.fetch_linux()
        self.pin_linux()
        path = self.root / "provenance/mirror/pulp-view-audio-archive-linux-arm64.json"
        result = self.fetch_linux()
        self.assertEqual(result["descriptor_sha256"], sha(path.read_bytes()))
        self.assertTrue(all(url.startswith(f"https://github.com/{REPO}/releases/download/{self.LINUX_TAG}/")
                            for url in self.urls))
        self.assertNotEqual(path.read_bytes(), (self.root / fva.DESCRIPTOR_PATH).read_bytes())
        self.assertEqual(fva.check_descriptor(self.root, REPO)[0]["release_tag"], TAG)

    def assert_linux_refused(self, error: type[Exception], message: str) -> None:
        with self.assertRaisesRegex(error, message):
            self.fetch_linux()
        self.assertEqual(self.urls, [])

    def test_a_platform_without_a_record_is_refused(self) -> None:
        self.pin_linux()
        record = self.write_record(listed=False)
        self.assert_linux_refused(fva.Unusable, "lists no closure record for linux-arm64")
        (self.root / "provenance/framework/platforms/index.json").unlink()
        self.assert_linux_refused(fva.Unusable, "lists no closure record for linux-arm64")
        self.write_record("linux-x64")
        self.assert_linux_refused(fva.Unusable, "lists no closure record for linux-arm64")
        self.write_record()
        record.unlink()
        self.assert_linux_refused(fva.Unusable, "cannot read .*linux-arm64/record.json")

    def test_the_receipt_never_stands_in_for_a_platform_record(self) -> None:
        # Everything a receipt-bound descriptor needs, at the receipt's commit.
        self.pin_linux(source_sha=PULP_SHA, workflow_sha=PULP_SHA, export_receipt=RECEIPT,
                       release_tag=f"artifact/pulp-view-audio-linux-arm64/{PULP_SHA}")
        self.assert_linux_refused(fva.Mismatch, f"source_sha {PULP_SHA} != record pulp_sha {self.LINUX_SHA}")
        self.write_record(listed=False)
        self.assert_linux_refused(fva.Unusable, "lists no closure record")

    def test_the_archive_commit_must_be_the_records(self) -> None:
        self.pin_linux()
        self.write_record(pulp_sha="c" * 40)
        self.assert_linux_refused(fva.Mismatch, "source_sha b{40} != record pulp_sha c{40}")
        self.write_record(pulp_sha=None)
        self.assert_linux_refused(fva.Mismatch, "!= record pulp_sha None")

    def test_platforms_may_be_pinned_at_different_commits(self) -> None:
        windows, windows_sha = "windows-x64", "c" * 40
        self.pin_linux()
        linux = json.loads((self.root / fva.descriptor_path(self.LINUX)).read_text(encoding="utf-8"))
        records = self.root / "provenance/framework/platforms"
        pinned = {**linux, "platform": windows, "source_sha": windows_sha, "workflow_sha": windows_sha,
                  "release_tag": f"artifact/pulp-view-audio-{windows}/{windows_sha}",
                  "platform_record": f"provenance/framework/platforms/{windows}/record.json",
                  "rebuild": "same-path-rebuild"}
        self.write_descriptor(pinned, windows)

        def write_records(linux_sha: str, other_sha: str) -> None:
            self.write_record(pulp_sha=linux_sha)
            self.write_record(windows, pulp_sha=other_sha)
            (records / "index.json").write_text(json.dumps({
                "schema": "vellum.framework-platform-index.v1",
                "platforms": {key: f"provenance/framework/platforms/{key}/record.json"
                              for key in (self.LINUX, windows)}}), encoding="utf-8")

        write_records(self.LINUX_SHA, windows_sha)
        self.assertEqual([fva.check_descriptor(self.root, REPO, platform)[0]["source_sha"]
                          for platform in ("darwin-arm64", self.LINUX, windows)],
                         [PULP_SHA, self.LINUX_SHA, windows_sha])
        # Another platform's commit does not stand in for the platform's own.
        write_records(windows_sha, self.LINUX_SHA)
        for platform in (self.LINUX, windows):
            with self.subTest(platform=platform), \
                    self.assertRaisesRegex(fva.Mismatch, "source_sha .* != record pulp_sha"):
                fva.check_descriptor(self.root, REPO, platform)

    def test_the_record_must_be_this_platforms(self) -> None:
        self.pin_linux()
        for change, error, message in (
                ({"platform": "linux-x64"}, fva.Unusable, "records platform 'linux-x64', not 'linux-arm64'"),
                ({"schema": "vellum.other.v1"}, fva.Unusable, "is not a vellum.framework-platform-closure.v1"),
                ({"pulp_repository": "someone/pulp"}, fva.Mismatch, "record repository 'someone/pulp'")):
            with self.subTest(change=change):
                self.write_record(**change)
                self.assert_linux_refused(error, message)
        self.write_record().write_text("[]", encoding="utf-8")
        self.assert_linux_refused(fva.Unusable, "is not a vellum.framework-platform-closure.v1")

    def test_a_descriptor_must_name_its_own_record(self) -> None:
        for named in (None, "provenance/framework/platforms/linux-x64/record.json", RECEIPT):
            with self.subTest(named=named):
                self.pin_linux(platform_record=named)
                self.assert_linux_refused(fva.Mismatch, "descriptor names record")

    def test_a_platform_record_does_not_move_the_darwin_pin(self) -> None:
        self.write_record()
        self.publish(source_sha=self.LINUX_SHA, workflow_sha=self.LINUX_SHA,
                     release_tag=f"artifact/pulp-view-audio/{self.LINUX_SHA}")
        with self.assertRaisesRegex(fva.Mismatch, "receipt pulp_sha"):
            self.fetch()

    def test_every_recorded_desktop_platform_has_its_own_release_tag(self) -> None:
        for platform in ("linux-arm64", "linux-x64", "windows-arm64", "windows-x64"):
            with self.subTest(platform=platform):
                self.pin_linux(platform=platform,
                               release_tag=f"artifact/pulp-view-audio-{platform}/{self.LINUX_SHA}",
                               platform_record=f"provenance/framework/platforms/{platform}/record.json",
                               **({"rebuild": "same-path-rebuild"} if platform.startswith("windows-") else {}))
                pinned = json.loads((self.root / fva.descriptor_path(self.LINUX)).read_text(encoding="utf-8"))
                self.write_descriptor(pinned, platform)
                self.write_record(platform)
                self.assertEqual(fva.check_descriptor(self.root, REPO, platform)[0], pinned)

    def test_a_linux_descriptor_cannot_pin_the_darwin_archive(self) -> None:
        for change in ({"release_tag": TAG}, {"platform": "darwin-arm64"}, {"platform": "linux-x64"}):
            with self.subTest(change=change):
                self.pin_linux(**change)
                with self.assertRaises(fva.Mismatch):
                    self.fetch_linux()
        self.assertEqual(self.urls, [])
        # The darwin descriptor itself, copied under the Linux name.
        self.write_descriptor(self.descriptor(), self.LINUX)
        with self.assertRaisesRegex(fva.Mismatch, "pins platform 'darwin-arm64', not 'linux-arm64'"):
            self.fetch_linux()

    def test_the_attested_manifest_must_name_the_platform(self) -> None:
        for recorded in (None, "darwin-arm64", "linux-x64"):
            with self.subTest(recorded=recorded):
                self.pin_linux(recorded)
                self.out = Path(self.tmp.name) / f"out-{recorded}"
                with self.assertRaisesRegex(fva.Mismatch, "manifest platform .* != 'linux-arm64'"):
                    self.fetch_linux()
        self.assertFalse(self.gh_log.exists())

    def test_a_darwin_manifest_may_name_its_platform_but_no_other(self) -> None:
        self.manifest["platform"] = "darwin-arm64"
        self.publish()
        self.fetch()
        self.manifest["platform"] = self.LINUX
        self.publish()
        self.out = Path(self.tmp.name) / "other"
        with self.assertRaisesRegex(fva.Mismatch, "manifest platform 'linux-arm64' != 'darwin-arm64'"):
            self.fetch()

    def test_a_pinned_published_archive_is_verified(self) -> None:
        result = self.fetch()
        self.assertEqual(Path(result["archive"]).read_bytes(), ARCHIVE)
        self.assertEqual(result["descriptor_sha256"], sha((self.root / fva.DESCRIPTOR_PATH).read_bytes()))
        self.assertTrue(all(url.startswith(f"https://github.com/{REPO}/releases/download/{TAG}/")
                            for url in self.urls))
        os.environ["GH_TOKEN"] = "must-not-reach-gh"
        try:
            self.gh_log.unlink()
            for path in self.out.iterdir():
                path.unlink()
            self.fetch()
        finally:
            del os.environ["GH_TOKEN"]
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), sorted(self.assets))
        calls = self.gh_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(sorted(call.split()[3].rsplit("/", 1)[-1] for call in calls),
                         sorted(name for name in self.assets if not name.endswith(".sigstore.json")))
        for call in calls:
            self.assertTrue(call.startswith("no-token attestation verify "), call)
            self.assertIn("--bundle ", call)
            self.assertIn(f"--signer-workflow {REPO}/.github/workflows/view-audio-archive.yml", call)
            self.assertIn("--source-ref refs/heads/main", call)
            self.assertIn(f"--source-digest {WORKFLOW_SHA}", call)
            self.assertIn("--deny-self-hosted-runners", call)

    def test_the_committed_descriptor_matches_the_landed_receipt(self) -> None:
        # The real descriptor must name the newest receipt's commit even before
        # it is pinned; until then it is refused as unpinned, never accepted.
        real = HERE.parents[1]
        try:
            fva.check_descriptor(real, REPO)
        except fva.Unusable as error:
            self.assertIn("not pinned yet", str(error))

    def test_the_committed_platform_pins_hold_one_commit_per_family(self) -> None:
        # Families may differ from each other; the two architectures of one may not.
        families: dict[str, dict[str, str]] = {}
        for platform in fva.TAG_PREFIXES:
            with self.subTest(platform=platform):
                try:
                    pin = fva.check_descriptor(HERE.parents[1], REPO, platform)[0]
                except fva.Unusable as error:
                    self.assertIn("not pinned yet", str(error))
                else:
                    families.setdefault(platform.split("-")[0], {})[platform] = pin["source_sha"]
        for family, pins in families.items():
            with self.subTest(family=family):
                self.assertEqual(len(set(pins.values())), 1, pins)

    def test_an_unpinned_descriptor_fails_closed(self) -> None:
        descriptor = self.descriptor()
        descriptor["archive"]["sha256"] = None
        self.write_descriptor(descriptor)
        with self.assertRaisesRegex(fva.Unusable, "not pinned yet"):
            self.fetch()
        self.assertEqual(self.urls, [])

    def test_a_missing_descriptor_fails_closed(self) -> None:
        (self.root / fva.DESCRIPTOR_PATH).unlink()
        with self.assertRaises(fva.Unusable):
            self.fetch()

    def test_descriptor_counts_must_be_positive_integers(self) -> None:
        original = self.descriptor()
        for field, values in (("workflow_run_id", ("4242", True, 0, -1, 4242.0)),
                              ("archive.size", (str(len(ARCHIVE)), True, 0, -1, float(len(ARCHIVE))))):
            for value in values:
                with self.subTest(field=field, value=value):
                    descriptor = json.loads(json.dumps(original))
                    if field == "archive.size":
                        descriptor["archive"]["size"] = value
                    else:
                        descriptor[field] = value
                    self.write_descriptor(descriptor)
                    with self.assertRaisesRegex(fva.Unusable, re.escape(field)):
                        fva.check_descriptor(self.root, REPO)

    def test_manifest_counts_never_coerce_booleans_or_floats(self) -> None:
        for field, document, key, values in (
            ("archive.size", self.manifest["archive"], "size", (float(len(ARCHIVE)),)),
            ("symbol_floor_gate.exit_code", self.manifest["symbol_floor_gate"], "exit_code", (False, 0.0)),
            ("symbol floor", self.manifest["symbol_floor"], "symbols", (2.0,)),
        ):
            original = document[key]
            for value in values:
                with self.subTest(field=field, value=value):
                    self.out = self.root / f"{key}-{type(value).__name__}"
                    document[key] = value
                    self.publish()
                    with self.assertRaisesRegex(fva.Mismatch, re.escape(field)):
                        self.fetch()
            document[key] = original

    def test_another_pulp_commit_is_refused(self) -> None:
        self.publish(source_sha="c" * 40, release_tag=f"artifact/pulp-view-audio/{'c' * 40}")
        with self.assertRaisesRegex(fva.Mismatch, "receipt pulp_sha"):
            self.fetch()
        self.assertEqual(self.urls, [])

    def test_duplicate_descriptor_members_are_refused_before_download(self) -> None:
        path = self.root / fva.DESCRIPTOR_PATH
        original = path.read_text()
        for key, wrong in (("source_sha", "c" * 40), ("sha256", "0" * 64)):
            with self.subTest(key=key):
                self.out = self.root / key
                self.urls.clear()
                path.write_text(original.replace(f'"{key}":', f'"{key}": "{wrong}", "{key}":', 1))
                with self.assertRaisesRegex(fva.Unusable, "duplicate JSON member"):
                    self.fetch()
                self.assertEqual(self.urls, [])

    def test_a_stale_receipt_reference_is_refused(self) -> None:
        self.publish(export_receipt="provenance/mirror/receipts/old.json")
        with self.assertRaisesRegex(fva.Mismatch, "names receipt"):
            self.fetch()

    def test_another_release_tag_is_refused(self) -> None:
        self.publish(release_tag="v0.1.0")
        with self.assertRaisesRegex(fva.Mismatch, "release_tag"):
            self.fetch()

    def test_another_repository_is_refused(self) -> None:
        with self.assertRaisesRegex(fva.Mismatch, "repository"):
            fva.fetch(self.root, "someone/pulp", self.out, str(self.gh), self.fetcher)

    def test_a_substituted_archive_is_refused(self) -> None:
        self.assets["libpulp-view-audio.a"] = b"!<arch>\nlocally built\n"
        with self.assertRaisesRegex(fva.Mismatch, "libpulp-view-audio.a sha256"):
            self.fetch()
        self.assertFalse((self.out / "libpulp-view-audio.a").exists())

    def test_a_missing_asset_is_refused(self) -> None:
        del self.assets["pulp-view-audio-archive.sigstore.json"]
        with self.assertRaisesRegex(fva.Mismatch, "cannot download"):
            self.fetch()

    def test_a_manifest_for_another_commit_is_refused(self) -> None:
        self.manifest["source"]["sha"] = "d" * 40
        self.publish()
        with self.assertRaisesRegex(fva.Mismatch, "manifest source.sha"):
            self.fetch()

    def test_a_manifest_from_another_run_is_refused(self) -> None:
        self.manifest["workflow"]["run_id"] = "1"
        self.publish()
        with self.assertRaisesRegex(fva.Mismatch, "workflow.run_id"):
            self.fetch()

    def test_a_failing_floor_gate_is_refused(self) -> None:
        self.manifest["symbol_floor_gate"]["exit_code"] = 1
        self.publish()
        with self.assertRaisesRegex(fva.Mismatch, "symbol_floor_gate.exit_code"):
            self.fetch()

    def test_a_run_at_another_commit_is_refused(self) -> None:
        self.manifest["workflow"]["workflow_sha"] = "b" * 40
        self.publish(workflow_sha="b" * 40)
        with self.assertRaisesRegex(fva.Mismatch, "workflow_sha"):
            self.fetch()
        self.assertEqual(self.urls, [])

    def test_a_rejected_attestation_on_any_attested_file_is_refused(self) -> None:
        for name in ("libpulp-view-audio.a", "pulp-view-audio-archive.manifest.json",
                     "pulp-view-audio-symbol-floor.txt", "pulp-view-audio-symbol-floor-gate.txt",
                     "SHA256SUMS"):
            with self.subTest(subject=name):
                for path in (self.out.iterdir() if self.out.exists() else ()):
                    path.unlink()
                os.environ["FAKE_GH_REJECT"] = name
                try:
                    with self.assertRaisesRegex(fva.Mismatch, f"attestation rejected {name}"):
                        self.fetch()
                finally:
                    del os.environ["FAKE_GH_REJECT"]

    def test_each_pinned_asset_is_digest_checked(self) -> None:
        for name in self.assets:
            with self.subTest(asset=name):
                for path in (self.out.iterdir() if self.out.exists() else ()):
                    path.unlink()
                saved = self.assets[name]
                self.assets[name] = saved + b"tampered\n"
                try:
                    with self.assertRaisesRegex(fva.Mismatch, f"{name} sha256"):
                        self.fetch()
                finally:
                    self.assets[name] = saved

    def test_checksums_must_list_and_hold_for_the_four_files(self) -> None:
        cases = {
            "missing line": lambda sums: "".join(sums.splitlines(keepends=True)[1:]),
            "wrong digest": lambda sums: sums.replace(sha(FLOOR), "0" * 64),
            "extra line": lambda sums: sums + f"{'1' * 64}  extra.txt\n",
        }
        for label, edit in cases.items():
            with self.subTest(case=label):
                for path in (self.out.iterdir() if self.out.exists() else ()):
                    path.unlink()
                self.publish()
                sums = edit(self.assets["SHA256SUMS"].decode()).encode()
                self.assets["SHA256SUMS"] = sums
                descriptor = self.descriptor()
                descriptor["checksums"]["sha256"] = sha(sums)
                self.write_descriptor(descriptor)
                with self.assertRaisesRegex(fva.Mismatch, "SHA256SUMS"):
                    self.fetch()

    def test_the_floor_and_gate_must_match_the_manifest(self) -> None:
        cases = {
            "floor": ("floor", b"something else\n", "symbol floor sha256"),
            "empty floor": ("floor", b"", "symbol floor"),
            "gate": ("gate", b"archive-symbol-closure: view-core: 3 references\n", "gate output sha256"),
        }
        for label, (attr, data, message) in cases.items():
            with self.subTest(case=label):
                for path in (self.out.iterdir() if self.out.exists() else ()):
                    path.unlink()
                setattr(self, attr, data)
                self.publish()
                try:
                    with self.assertRaisesRegex(fva.Mismatch, message):
                        self.fetch()
                finally:
                    self.floor, self.gate = FLOOR, GATE

    def test_a_manifest_without_an_identical_rebuild_is_refused(self) -> None:
        for rebuild in (None, {"kind": "separate-build-dir", "identical": False},
                        {"kind": "same-build-dir", "identical": True}):
            with self.subTest(rebuild=rebuild):
                for path in (self.out.iterdir() if self.out.exists() else ()):
                    path.unlink()
                self.manifest["rebuild"] = rebuild
                self.publish()
                with self.assertRaisesRegex(fva.Mismatch, "identical separate-build-dir rebuild"):
                    self.fetch()

    def test_each_platform_accepts_only_its_own_kind_of_rebuild(self) -> None:
        # Pulp rebuilds at the first build's path on Windows alone; elsewhere that
        # would not show the archive is independent of where it was built.
        paths = {"symbol_floor": Path(self.tmp.name) / "floor", "symbol_floor_gate": Path(self.tmp.name) / "gate"}
        paths["symbol_floor"].write_bytes(FLOOR)
        paths["symbol_floor_gate"].write_bytes(GATE)
        kinds = {"darwin-arm64": "separate-build-dir", "linux-arm64": "separate-build-dir",
                 "linux-x64": "separate-build-dir", "windows-arm64": "same-path-rebuild",
                 "windows-x64": "same-path-rebuild"}
        for platform, accepted in kinds.items():
            for kind in ("separate-build-dir", "same-path-rebuild"):
                with self.subTest(platform=platform, kind=kind):
                    manifest = dict(self.manifest, rebuild={"kind": kind, "identical": True, "sha256": sha(ARCHIVE)})
                    if kind == accepted:
                        fva.check_floor(manifest, paths, platform)
                    else:
                        with self.assertRaisesRegex(fva.Mismatch, f"identical {accepted.removesuffix('-rebuild')} rebuild"):
                            fva.check_floor(manifest, paths, platform)

    def test_a_macos_or_linux_archive_with_only_a_same_path_proof_is_refused(self) -> None:
        # The whole fetch, not the helper: a release attested with the Windows
        # kind of proof does not pass for another platform.
        self.manifest["rebuild"] = {"kind": "same-path-rebuild", "identical": True, "sha256": sha(ARCHIVE)}
        self.publish()
        with self.assertRaisesRegex(fva.Mismatch, "identical separate-build-dir rebuild"):
            self.fetch()
        self.pin_linux()
        for path in self.out.iterdir():
            path.unlink()
        with self.assertRaisesRegex(fva.Mismatch, "identical separate-build-dir rebuild"):
            self.fetch_linux()

    def test_a_descriptor_must_declare_its_platforms_kind_of_proof(self) -> None:
        self.pin_linux(rebuild="same-path-rebuild")
        with self.assertRaisesRegex(fva.Mismatch, "linux-arm64 requires 'separate-build-dir'"):
            self.fetch_linux()
        self.pin_linux(platform="windows-x64", release_tag=f"artifact/pulp-view-audio-windows-x64/{self.LINUX_SHA}",
                       platform_record="provenance/framework/platforms/windows-x64/record.json")
        pinned = json.loads((self.root / fva.descriptor_path(self.LINUX)).read_text(encoding="utf-8"))
        self.write_record("windows-x64")
        self.write_descriptor(pinned, "windows-x64")
        with self.assertRaisesRegex(fva.Mismatch, "windows-x64 requires 'same-path-rebuild'"):
            fva.check_descriptor(self.root, REPO, "windows-x64")
        self.write_descriptor(dict(pinned, rebuild="same-path-rebuild"), "windows-x64")
        fva.check_descriptor(self.root, REPO, "windows-x64")

    def test_a_rebuild_of_other_bytes_is_refused(self) -> None:
        self.manifest["rebuild"]["sha256"] = "0" * 64
        self.publish()
        with self.assertRaisesRegex(fva.Mismatch, "is not the archive's"):
            self.fetch()

    def test_an_empty_floor_the_manifest_agrees_with_is_still_refused(self) -> None:
        self.floor = b""
        self.manifest["symbol_floor"] = {"name": "pulp-view-audio-symbol-floor.txt",
                                         "sha256": sha(b""), "symbols": 0}
        self.publish()
        with self.assertRaisesRegex(fva.Mismatch, "symbol floor has 0 symbols"):
            self.fetch()

    def test_a_stray_file_written_during_the_fetch_is_refused(self) -> None:
        def fetcher(url: str, destination: Path) -> None:
            self.fetcher(url, destination)
            (destination.parent / "stray.a").write_bytes(b"x")
        with self.assertRaisesRegex(fva.Mismatch, "not exactly the six assets"):
            fva.fetch(self.root, REPO, self.out, str(self.gh), fetcher)

    def test_a_dirty_output_directory_is_refused(self) -> None:
        self.out.mkdir(parents=True)
        (self.out / "stray.a").write_bytes(b"x")
        with self.assertRaisesRegex(fva.Unusable, "not empty"):
            self.fetch()
        self.assertEqual(self.urls, [])

    def test_a_rejected_attestation_is_refused(self) -> None:
        self.gh_status.write_text("1", encoding="utf-8")
        with self.assertRaisesRegex(fva.Mismatch, "attestation rejected"):
            self.fetch()

    def test_cli_exit_codes(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fva.main(["--root", str(self.root), "--repository", REPO, "--check"]), 0)
            self.publish(source_sha="c" * 40, release_tag=f"artifact/pulp-view-audio/{'c' * 40}")
            self.assertEqual(fva.main(["--root", str(self.root), "--repository", REPO, "--check"]), 1)
            self.write_descriptor({"schema": "something-else"})
            self.assertEqual(fva.main(["--root", str(self.root), "--repository", REPO, "--check"]), 2)


if __name__ == "__main__":
    unittest.main()
