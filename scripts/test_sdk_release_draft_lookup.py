#!/usr/bin/env python3
"""The SDK finalizer finds its draft release through the releases list.

GitHub's by-tag release endpoint returns 404 for a draft. These tests run the
finalizer's own release-selection shell against a fake `gh` that behaves that
way, so a lookup that depends on the by-tag endpoint fails here.
"""

from __future__ import annotations

import hashlib
import json
import io
import tarfile
import re
import os
import stat
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path
from zipfile import ZipFile

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
import sdk_release_matrix as release_matrix  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/sdk-release.yml"
TAG = "v9.9.9"
NAME = "Vellum 9.9.9 SDK"
OTHER_PLATFORM_ROWS = (
    ("macOS", "x86_64 (Intel)"),
    ("macOS", "Universal (arm64 and x86_64)"),
    ("Windows", "x64"),
    ("Windows", "arm64"),
    ("Linux", "x64"),
    ("Linux", "arm64"),
    ("iOS device", "arm64"),
    ("iOS simulator", "arm64"),
    ("Android", "arm64-v8a"),
    ("Android", "x86_64"),
    ("Web/Wasm", "wasm32"),
)

LEGACY_NAME = "Vellum 9.9.9 experimental SDK"
LEGACY_NOTES = (
    "Private experimental Vellum SDK with converged native rendering and attributed text.\n\n"
    "This release is intentionally limited to the documented macOS 13.3+ arm64\n"
    "native and browser-Wasm proof lanes. It is not a Pulp dependency or a\n"
    "broad platform support claim.\n"
)

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
state_path = os.environ["FAKE_GH_STATE"]
state = json.load(open(state_path))
args = sys.argv[1:]
log = open(os.environ["FAKE_GH_LOG"], "a")
log.write(" ".join(args) + "\n")
if args[:2] == ["release", "create"]:
    state["releases"].append({
        "id": 100 + len(state["releases"]), "tag_name": args[2],
        "name": args[args.index("--title") + 1],
        "body": open(args[args.index("--notes-file") + 1]).read(),
        "draft": True, "immutable": False, "prerelease": False,
        "published_at": None, "assets": [],
    })
    state["created"] = state["releases"][-1]["id"]
    json.dump(state, open(state_path, "w"))
    print("https://github.com/o/r/releases/tag/untagged-0000")
    sys.exit(0)
if args and args[0] == "api":
    path = [a for a in args[1:] if not a.startswith("-")][0]
    if "/releases/tags/" in path:
        tag = path.rsplit("/", 1)[1]
        rows = [r for r in state["releases"] if r["tag_name"] == tag and not r["draft"]]
        if not rows:
            print("gh: Not Found (HTTP 404)", file=sys.stderr)
            sys.exit(1)
        print(json.dumps(rows[0]))
        sys.exit(0)
    if "/releases?" in path:
        lag = int(os.environ.get("FAKE_GH_LIST_LAG", "0"))
        rows = state["releases"]
        if state.get("created") and state.get("list_reads_since_create", 0) < lag:
            rows = [r for r in rows if r["id"] != state["created"]]
        if state.get("created"):
            state["list_reads_since_create"] = state.get("list_reads_since_create", 0) + 1
            json.dump(state, open(state_path, "w"))
        print(json.dumps([rows]))
        sys.exit(0)
print(f"fake gh: unexpected call {args}", file=sys.stderr)
sys.exit(2)
'''


# One lookup reads an unchanging list twice: read_releases.sh wants two reads that agree.
READS = 2


class AndroidReleaseMatrixContractTest(unittest.TestCase):
    MATRIX = json.dumps({
        "include": [
            {"platform": "darwin-arm64", "source_artifact": "vellum-gpu-macos-arm64-evidence"},
            {"platform": "android-arm64-v8a", "source_artifact": "vellum-gpu-android-arm64-v8a-evidence"},
            {"platform": "android-x86_64", "source_artifact": "vellum-gpu-android-x86_64-evidence"},
        ]
    })

    def test_release_contract_contains_both_android_abis(self) -> None:
        self.assertEqual(
            release_matrix.require_android_release_legs(self.MATRIX),
            [("darwin-arm64", "vellum-gpu-macos-arm64-evidence"), *release_matrix.ANDROID_RELEASE_LEGS],
        )

    def test_release_contract_refuses_a_missing_android_abi(self) -> None:
        missing = json.dumps({
            "include": [
                {"platform": "darwin-arm64", "source_artifact": "vellum-gpu-macos-arm64-evidence"},
                {"platform": "android-arm64-v8a", "source_artifact": "vellum-gpu-android-arm64-v8a-evidence"},
            ]
        })
        with self.assertRaisesRegex(ValueError, "missing android-x86_64"):
            release_matrix.require_android_release_legs(missing)


def selection_shell(workflow_text: str) -> str:
    """The finalizer's shell from the asset list through release selection."""
    lines = workflow_text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == "verify_release_guard"
                 and i > 0 and lines[i - 1].strip().startswith("while IFS= read -r asset;"))
    end = next(
        i for i in range(start, len(lines))
        if lines[i].strip().startswith("release_id=")
    )
    return textwrap.dedent("\n".join(lines[start + 1:end])) + "\n"


class DraftLookupTest(unittest.TestCase):
    def run_selection(self, releases: list[dict], workflow_text: str | None = None, list_lag: int = 0,
                      *, tag: str = TAG, mode: str = "false"):
        text = workflow_text if workflow_text is not None else WORKFLOW.read_text()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            gh = bin_dir / "gh"
            gh.write_text(FAKE_GH)
            gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
            state = tmp_path / "state.json"
            state.write_text(json.dumps({"releases": releases}))
            log = tmp_path / "gh.log"
            log.write_text("")
            script = (
                "set -euo pipefail\n"
                "verify_release_guard() { :; }\n"
                "sleep() { :; }\n"
                "allowed=(\"SHA256SUMS=/dev/null\")\n"
                + selection_shell(text)
                + 'echo "@@selected@@"; cat "$RUNNER_TEMP/release.json"\n'
            )
            env = dict(
                os.environ,
                PATH=f"{bin_dir}:{os.environ['PATH']}",
                FAKE_GH_STATE=str(state),
                FAKE_GH_LOG=str(log),
                RUNNER_TEMP=str(tmp_path),
                GITHUB_REPOSITORY="o/r",
                GITHUB_SHA=subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
                RELEASE_TAG=tag,
                RELEASE_NAME=NAME,
                DRY_RUN=mode,
                FAKE_GH_LIST_LAG=str(list_lag),
            )
            result = subprocess.run(
                ["bash", "-c", script], cwd=ROOT, env=env,
                capture_output=True, text=True,
            )
            final_state = json.loads(state.read_text())
            result.stdout = result.stdout.split("@@selected@@\n")[-1]
            return result, final_state, log.read_text()

    def draft_row(self) -> dict:
        return {
            "id": 7, "tag_name": TAG, "name": NAME, "body": NOTES,
            "draft": True, "immutable": False, "prerelease": False,
            "published_at": None, "assets": [],
        }

    def test_creates_draft_and_selects_it(self) -> None:
        result, state, log = self.run_selection([])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(log.count("release create"), 1)
        self.assertEqual(len(state["releases"]), 1)
        self.assertTrue(json.loads(result.stdout)["draft"])
        self.assertEqual(state["releases"][0]["body"], NOTES)

    def test_rehearsal_reuses_link_free_notes_between_modes(self) -> None:
        tag = "publish-rehearsal/123-1"
        first, state, _ = self.run_selection([], tag=tag, mode="true")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(state["releases"][0]["body"],
                         "Publish rehearsal: synthetic assets, not an SDK. Deleted when the run ends.\n")
        second, _, log = self.run_selection(state["releases"], tag=tag, mode="publish-rehearsal")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertNotIn("release create", log)

    def test_waits_for_a_new_draft_the_list_shows_late(self) -> None:
        # Run 42121922317: the list read 0.7 s after creation did not show the draft.
        result, state, log = self.run_selection([], list_lag=3 * READS)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(log.count("release create"), 1)
        self.assertEqual(len(state["releases"]), 1)
        self.assertEqual(json.loads(result.stdout)["id"], state["created"])
        self.assertEqual(log.count("/releases?"), (1 + 4) * READS)  # the probe, three misses, then the hit

    def test_a_draft_that_never_appears_still_fails_without_a_second_create(self) -> None:
        result, state, log = self.run_selection([], list_lag=100)
        self.assertEqual(result.returncode, 4)
        self.assertEqual(log.count("release create"), 1)
        self.assertEqual(log.count("/releases?"), (1 + 12) * READS)

    def test_resumes_existing_draft_without_creating_another(self) -> None:
        result, state, log = self.run_selection([self.draft_row()])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("release create", log)
        self.assertEqual(len(state["releases"]), 1)
        self.assertEqual(json.loads(result.stdout)["id"], 7)

    def test_selection_error_other_than_missing_stops(self) -> None:
        wrong = self.draft_row() | {"name": "someone else's draft"}
        result, state, log = self.run_selection([wrong])
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("release create", log)
        self.assertEqual(len(state["releases"]), 1)

    def test_body_mismatch_stops_retries_for_draft_and_published_release(self) -> None:
        for draft in (True, False):
            with self.subTest(draft=draft):
                existing = self.draft_row() | {
                    "body": NOTES.rstrip("\n"),
                    "draft": draft,
                    "immutable": not draft,
                    "published_at": None if draft else "2026-12-08T02:44:38Z",
                }
                result, state, log = self.run_selection([existing])
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("GitHub release body does not match the expected value", result.stderr)
                self.assertEqual(log.count("/releases?"), READS)
                self.assertNotIn("release create", log)
                self.assertEqual(state["releases"], [existing])

    def test_retries_accept_the_exact_legacy_pair_without_rewriting_it(self) -> None:
        for draft in (True, False):
            with self.subTest(draft=draft):
                existing = self.draft_row() | {
                    "name": LEGACY_NAME, "body": LEGACY_NOTES,
                    "draft": draft, "immutable": not draft,
                    "published_at": None if draft else "2026-12-08T02:44:38Z",
                }
                result, state, log = self.run_selection([existing])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), existing)
                self.assertEqual(state["releases"], [existing])
                self.assertNotIn("release create", log)

    def test_legacy_metadata_cannot_mix_formats_or_bypass_other_checks(self) -> None:
        legacy = self.draft_row() | {"name": LEGACY_NAME, "body": LEGACY_NOTES}
        for overrides, reason in (
            ({"name": NAME}, "body does not match"),
            ({"body": NOTES}, "name does not match"),
            ({"body": LEGACY_NOTES.rstrip("\n")}, "name does not match"),
            ({"draft": False, "published_at": "2026-12-08T02:44:38Z"}, "invalid immutable state"),
            ({"immutable": True}, "invalid publication state"),
            ({"prerelease": True}, "malformed prerelease state"),
            ({"assets": [{"name": "not-staged.zip"}]}, "unexpected resumable assets"),
        ):
            with self.subTest(overrides=overrides):
                existing = legacy | overrides
                result, state, log = self.run_selection([existing])
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(reason, result.stderr)
                self.assertEqual(state["releases"], [existing])
                self.assertNotIn("release create", log)

    def test_no_by_tag_lookup_before_publication(self) -> None:
        text = WORKFLOW.read_text()
        publish = text.index("-F draft=false")
        self.assertNotIn(
            "releases/tags/$RELEASE_TAG", text[text.index('assets="$(python3 -I scripts/sdk_release_matrix.py assets)"'):publish]
        )


UPLOAD_GH = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
state_path = os.environ["FAKE_GH_STATE"]
state = json.load(open(state_path))
if args[:2] == ["release", "upload"]:
    # Like the real gh: the asset is named after the uploaded file.
    state["assets"].append({"id": len(state["assets"]) + 1, "name": os.path.basename(args[3])})
    json.dump(state, open(state_path, "w"))
    sys.exit(0)
if args and args[0] == "api" and "/releases/" in args[-1] and "--method" not in args:
    print(json.dumps({"id": 7, "assets": state["assets"]}))
    sys.exit(0)
print(f"fake gh: unexpected call {args}", file=sys.stderr)
sys.exit(2)
'''


def replace_asset_shell(workflow_text: str) -> str:
    """The finalizer's own replace_asset function."""
    lines = workflow_text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == "replace_asset() {")
    indent = len(lines[start]) - len(lines[start].lstrip())
    end = next(i for i in range(start + 1, len(lines))
               if lines[i].strip() == "}" and len(lines[i]) - len(lines[i].lstrip()) == indent)
    return textwrap.dedent("\n".join(lines[start:end + 1])) + "\n"


class AssetNameTest(unittest.TestCase):
    def test_assets_publish_under_their_listed_names(self) -> None:
        text = WORKFLOW.read_text()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            gh = bin_dir / "gh"
            gh.write_text(UPLOAD_GH)
            gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
            state = tmp_path / "state.json"
            state.write_text(json.dumps({"assets": []}))
            trusted = tmp_path / "trusted"
            trusted.mkdir()
            (trusted / "trusted-sdk-verification.json").write_text("{}\n")
            (trusted / "SHA256SUMS").write_text("sums\n")
            script = (
                "set -euo pipefail\n"
                "verify_release_guard() { :; }\n"
                "release_id=7\n"
                + replace_asset_shell(text)
                + f'replace_asset sdk-verification.json "{trusted}/trusted-sdk-verification.json"\n'
                + f'replace_asset SHA256SUMS "{trusted}/SHA256SUMS"\n'
            )
            env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}",
                       FAKE_GH_STATE=str(state), RUNNER_TEMP=str(tmp_path),
                       GITHUB_REPOSITORY="o/r", RELEASE_TAG=TAG)
            result = subprocess.run(["bash", "-c", script], cwd=ROOT, env=env,
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            names = [a["name"] for a in json.loads(state.read_text())["assets"]]
            self.assertEqual(names, ["sdk-verification.json", "SHA256SUMS"])


VERIFY_GH = r'''#!/usr/bin/env python3
import os, sys
counter = os.environ["FAKE_GH_COUNTER"]
n = int(open(counter).read() or 0) + 1
open(counter, "w").write(str(n))
if sys.argv[1:3] == ["release", "verify"]:
    ready = int(os.environ["FAKE_ATTESTATION_AFTER"])
    if ready and n >= ready:
        sys.exit(0)
    print("no attestations for tag", file=sys.stderr)
    sys.exit(1)
sys.exit(2)
'''


def attestation_wait_shell(workflow_text: str) -> str:
    """The finalizer's wait for the release attestation plus its strict verify."""
    lines = workflow_text.splitlines()
    start = next(i for i, line in enumerate(lines)
                 if line.strip().startswith("for attempt in $(seq 1 12); do"))
    end = next(i for i in range(start, len(lines))
               if lines[i].strip() == 'gh release verify "$RELEASE_TAG" --repo "$GITHUB_REPOSITORY"')
    return textwrap.dedent("\n".join(lines[start:end + 1])) + "\n"


class AttestationWaitTest(unittest.TestCase):
    def run_wait(self, ready_after: int):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            gh = bin_dir / "gh"
            gh.write_text(VERIFY_GH)
            gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
            counter = tmp_path / "count"
            counter.write_text("0")
            script = ("set -euo pipefail\nsleep() { :; }\n"
                      + attestation_wait_shell(WORKFLOW.read_text()))
            env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}",
                       FAKE_GH_COUNTER=str(counter), FAKE_ATTESTATION_AFTER=str(ready_after),
                       GITHUB_REPOSITORY="o/r", RELEASE_TAG=TAG)
            result = subprocess.run(["bash", "-c", script], cwd=ROOT, env=env,
                                    capture_output=True, text=True)
            return result, int(counter.read_text())

    def test_waits_for_an_attestation_that_appears_after_publication(self) -> None:
        result, calls = self.run_wait(ready_after=3)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, 4)  # three polls, then the strict verify

    def test_missing_attestation_still_fails_after_the_wait(self) -> None:
        result, calls = self.run_wait(ready_after=0)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, 13)  # twelve bounded polls, then the strict verify



import sys

sys.path.insert(0, str(ROOT / "scripts"))
import extract_workflow_step as ews  # noqa: E402
import render_release_notes as release_notes  # noqa: E402

NOTES = release_notes.render("o/r", TAG, {"SHA256SUMS", "release-assets-verification.json"})

class ReleaseNotesTest(unittest.TestCase):
    maxDiff = None
    REPOSITORY = "Generous-Corp/vellum"
    DARWIN_ASSETS = {
        "SHA256SUMS", "install.sh", "install_core.py", "release-assets-verification.json",
        "web-payload.json", "vellum-sdk-0.2.8-darwin-arm64-provider.dSYM.zip",
        "vellum-gpu-runtime-0.2.8-darwin-arm64.tar.gz", "vellum-gpu-runtime.sha256",
        "vellum-rmlui-sdk-0.2.8-darwin-arm64.tar.gz", "vellum-rmlui-sdk.sha256",
        "vellum-sdk-0.2.8-darwin-arm64.tar.gz",
    }
    DOWNLOAD_BASE = f"https://github.com/{REPOSITORY}/releases/download/v0.2.8"

    SMALL_SDK = ("bin/vellum", "lib/libvellum-gpu.so", "lib/cmake/VellumMirrorTargets.cmake")
    UNIVERSAL_SDK = (*SMALL_SDK, "lib/libvellum-authoring.dylib", "bin/vellum-app-host", "lib/libvellum-host-c.dylib",
                     "lib/cmake/VellumRmlUiConfig.cmake", "node/bin/node", "bin/vellum-design-tool")
    FULL_SDK = (*UNIVERSAL_SDK, "web/manifest.json")
    RUNTIME = ("lib/libdawn_combined.a", "lib/cmake/VellumGpuRuntimeConfig.cmake")
    RMLUI = ("lib/cmake/VellumRmlUiNativeConfig.cmake", "lib/cmake/VellumRmlUiMetalTargets.cmake")

    def package_files(self, name):
        """The files that show the parts of the package of this name, as the published v0.2.14 packages have them."""
        if name.startswith("vellum-gpu-runtime-"):
            return self.RUNTIME
        if name.startswith("vellum-rmlui-sdk-"):
            return self.RMLUI
        return (self.FULL_SDK if "darwin-arm64" in name else
                self.UNIVERSAL_SDK if "darwin-universal" in name else self.SMALL_SDK)

    def render_fixture(self, tag, assets, files=None):
        """Render from real archives; `files` replaces the contents of single packages."""
        with tempfile.TemporaryDirectory() as directory:
            paths = {}
            for name in assets:
                if not (name.endswith(".tar.gz") or name.endswith(".zip")):
                    continue
                path = Path(directory) / name
                package_files = (files or {}).get(name, self.package_files(name))
                if name.endswith(".zip"):
                    with ZipFile(path, "w") as archive:
                        for file in package_files:
                            archive.writestr(file, b"x")
                else:
                    with tarfile.open(path, "w:gz") as archive:
                        for file in package_files:
                            info = tarfile.TarInfo(file)
                            info.size = 1
                            archive.addfile(info, io.BytesIO(b"x"))
                paths[name] = path
            return release_notes.render(self.REPOSITORY, tag, assets, package_paths=paths)

    @staticmethod
    def release_assets(version, desktop=()):
        platforms = ["darwin-arm64", "darwin-x64", "darwin-universal", "linux-x64", "linux-arm64", *desktop]
        return {*release_matrix.asset_rows(Path("/unused"), version, platforms), "release-assets-verification.json"}

    def test_windows_runtime_links_and_limits_follow_the_archives(self):
        targets = ("windows-x64", "windows-arm64")
        files = {f"vellum-gpu-runtime-0.2.18-{target}.tar.gz":
                 ("lib/dawn_combined.lib", "lib/cmake/VellumGpuRuntime/VellumGpuRuntimeConfig.cmake")
                 for target in targets}
        assets = self.release_assets("0.2.18", targets)
        page = self.render_fixture("v0.2.18", assets, files)
        for name in files:
            self.assertIn(f"[{name}](https://github.com/{self.REPOSITORY}/releases/download/v0.2.18/{name})", page)
        self.assertNotIn("This GPU runtime is smaller", page)
        self.assertIn("D3D12 software adapter", page)
        self.assertIn("offscreen surface", page)
        self.assertIn("`initialize_standalone()` found no adapter", page)
        self.assertIn("PC without a graphics card", page)
        self.assertIn("Physical graphics hardware was not tested", page)
        self.assertNotIn("D3D12 software adapter", self.render_fixture("v0.2.18", assets - files.keys()))
        self.assertNotIn("D3D12 software adapter", self.render_fixture("v0.2.17", self.release_assets("0.2.17", targets)))

    def test_each_release_has_one_layout(self) -> None:
        # The pages of v0.2.14 and v0.2.15 are published with the new layout, as the next two tests show, and no
        # later release existed when it came. So a draft with a page in the older layout is not one of ours.
        for tag, new in (("v0.2.8", False), ("v0.2.13", False), ("v0.2.14", True), ("v0.2.15", True), ("v0.2.16", True), ("v0.3.0", True)):
            with self.subTest(tag=tag):
                page = self.render_fixture(tag, self.release_assets(tag[1:]))
                self.assertEqual("What is in each column:" in page, new)
                self.assertEqual("Use the same version of all three." in page, not new)

    def test_the_published_page_of_v0_2_13_renders_again_without_a_change(self) -> None:
        # The older layout. As below, for https://github.com/Generous-Corp/vellum/releases/tag/v0.2.13.
        published = "755e02c0f5bf44bed5a88d19e4659b748f7bdd3d54098134e38dda87e11e85af"
        assets = {name for name in self.release_assets("0.2.13") if "linux" not in name} | {"install.sh", "install_core.py"}
        page = self.render_fixture("v0.2.13", assets)
        self.assertEqual(hashlib.sha256(page.encode()).hexdigest(), published, page)

    def test_the_published_page_of_v0_2_14_renders_again_without_a_change(self) -> None:
        # SHA-256 of the body GitHub's API returns for https://github.com/Generous-Corp/vellum/releases/tag/v0.2.14.
        published = "aebfcb6f7b425c1c4f5de7e76e5bb9308e68c994e6f5be28469e2564ebe5b82c"
        page = self.render_fixture("v0.2.14", self.release_assets("0.2.14"))
        self.assertEqual(hashlib.sha256(page.encode()).hexdigest(), published, page)

    def test_the_published_page_of_v0_2_15_renders_again_without_a_change(self) -> None:
        # As above, for https://github.com/Generous-Corp/vellum/releases/tag/v0.2.15.
        published = "13a909c8daca8a199a4d0400fc8e4745e81dc48ec1f5bcb497771bc2c814626b"
        page = self.render_fixture("v0.2.15", self.release_assets("0.2.15", ("windows-x64", "windows-arm64")))
        self.assertEqual(hashlib.sha256(page.encode()).hexdigest(), published, page)

    def test_the_published_page_of_v0_2_12_does_not_change(self) -> None:
        # The renderer changed its first paragraph after v0.2.12 was published, so this is what it wrote since then.
        assets = {name for name in self.release_assets("0.2.12") if "linux" not in name} | {"install.sh", "install_core.py"}
        page = self.render_fixture("v0.2.12", assets)
        self.assertEqual(hashlib.sha256(page.encode()).hexdigest(),
                         "260a10502c59faafc811543451e3243349b50cc536026366969e7210b646128c", page)

    V0216_TARGETS = ("windows-x64", "windows-arm64", "ios-device-arm64", "ios-simulator-arm64")
    V0216_TEXT = """\
— means not available yet, planned. n/a means does not apply: the browser provides the graphics and page layout.

What is in each column:

- **Vellum SDK**: The `vellum` CLI, the GPU renderer, the framework libraries that Pulp uses, the authoring and C host libraries, the application host, RmlUi editor support, Node, the native design tools and the files for web output.
- **GPU runtime**: Dawn and a small GPU library for surfaces and compute.
- **RmlUi SDK**: RmlUi with a Metal renderer.

\\* This Vellum SDK is smaller:

- **macOS Universal**: everything except the files for web output.
- **macOS Intel, Windows, Linux and iOS**: only the `vellum` CLI (for iOS, it runs on your Mac), the GPU renderer and the framework libraries that Pulp uses.

New: the first SDKs for iPhone, iPad and the iOS simulator. Fixed on macOS: missing dots on imported knobs, edges cut off by opacity, solid blocks where shaders cannot run, and lost text alignment in imported browser designs (import them again).

Main limits:

- **macOS**: Do not destroy an editor or close a window inside its own callback: the program can crash. If the GPU hangs while an editor closes, the host can freeze ([issue 1585](https://github.com/Generous-Corp/vellum/issues/1585)).
- **macOS**: Plug-ins with different Vellum versions older than v0.2.13 can crash one host. Rebuild them.
- **macOS**: `pulp ship` in Pulp v1.312.0 and older refuses plug-ins with a scripted editor.
- **Windows**: Build with `/MT`, also for debugging. `/MD` and `/MTd` do not link.
- **Windows**: After catching an exception from Skia or Dawn, stop using them: they can hang. A C++ stream set to throw can end the process.
- **Linux**: The x64 SDK needs glibc 2.35, and GCC 13 to build on Ubuntu 22.04.
- **iOS**: You cannot type into text fields in editors yet, and VoiceOver does not work yet.

[All known limits by platform](https://github.com/Generous-Corp/vellum/blob/v0.2.16/docs/platforms/known-limits.md).

This release does not claim to match Pulp's own UI.

- On Apple silicon (macOS 15+), use the [macOS installer](DOWNLOAD/install.sh).
- On Windows, download [install_core.py](DOWNLOAD/install_core.py) and `SHA256SUMS`, then run `python install_core.py unpack --archive ARCHIVE --checksums SHA256SUMS --directory FOLDER`.
- Check an SDK with [SHA256SUMS](DOWNLOAD/SHA256SUMS), another package with its `.sha256` file.
"""

    def v0216_page(self) -> str:
        return self.render_fixture("v0.2.16", self.release_assets("0.2.16", self.V0216_TARGETS))

    def test_the_exact_text_of_v0_2_16(self) -> None:
        def blob(name: str) -> str:
            return f"https://github.com/{self.REPOSITORY}/releases/download/v0.2.16/{name}"

        first, table, text = re.fullmatch(r"([^\n]*\n)\n((?:\|[^\n]*\n)+)\n(.*)", self.v0216_page(), re.S).groups()
        self.assertEqual(first, "Choose the package for your platform. If you combine packages, use the same version.\n")
        expected = self.V0216_TEXT
        for name in ("install.sh", "install_core.py", "SHA256SUMS"):
            expected = expected.replace(f"(DOWNLOAD/{name})", f"({blob(name)})")
        self.assertEqual(text, expected)
        # The links apart, as a reader sees it.
        self.assertLess(len(re.sub(r"\]\([^)]*\)", "]", first + text).split()), 390)

        def sdk(target: str, star: str = "\\*") -> str:
            name = f"vellum-sdk-0.2.16-{target}.tar.gz"
            return f"[{name}]({blob(name)}){star}"

        mac = "13.3+ for libraries; 15+ for packaged CLI or apps"
        rows = [[cell.strip() for cell in line.strip("|").split(" | ")] for line in table.splitlines()[2:]]
        self.assertEqual([row[:4] for row in rows[:3]], [
            ["macOS", "arm64 (Apple silicon)", mac, sdk("darwin-arm64", "")],
            ["macOS", "x86_64 (Intel)", mac, sdk("darwin-x64")],
            ["macOS", "Universal (arm64 and x86_64)", mac, sdk("darwin-universal")]])
        for row, target in zip(rows[:3], ("darwin-arm64", "darwin-x64", "darwin-universal")):
            names = [f"vellum-{kind}-0.2.16-{target}.tar.gz" for kind in ("gpu-runtime", "rmlui-sdk")]
            self.assertEqual(row[4:], [f"[{name}]({blob(name)})" for name in names])
        self.assertEqual(rows[3:], [
            ["Windows", "x64", "Windows 10+", sdk("windows-x64"), "—", "—"],
            ["Windows", "arm64", "Windows 10+", sdk("windows-arm64"), "—", "—"],
            ["Linux", "x64", "Ubuntu 22.04+", sdk("linux-x64"), "—", "—"],
            ["Linux", "arm64", "Ubuntu 24.04+", sdk("linux-arm64"), "—", "—"],
            ["iOS device", "arm64", "iOS 16.3+", sdk("ios-device-arm64"), "—", "—"],
            ["iOS simulator", "arm64", "iOS 16.3+", sdk("ios-simulator-arm64"), "—", "—"],
            ["Android", "arm64-v8a", "API 26+", "—", "—", "—"],
            ["Android", "x86_64", "API 26+", "—", "—", "—"],
            ["Web/Wasm", "wasm32", "WebAssembly-capable browser", "—", "n/a", "n/a"]])

    def test_a_package_that_does_not_apply_is_marked_only_from_v0_2_16(self) -> None:
        self.assertEqual(release_notes.NOT_APPLICABLE,
                         {("Web/Wasm", "vellum-gpu-runtime"), ("Web/Wasm", "vellum-rmlui-sdk")})
        for version, marks in (("0.2.14", 0), ("0.2.15", 0), ("0.2.16", 2), ("0.3.0", 2)):
            page = self.render_fixture(f"v{version}", self.release_assets(version))
            self.assertEqual(page.count("| n/a "), marks)
            self.assertEqual(page.count("n/a means"), int(marks > 0))
        # A package that ships is linked, whatever the mark says.
        runtime = "vellum-gpu-runtime-0.2.16-wasm32.tar.gz"
        self.assertIn(f"| — | [{runtime}](", self.render_fixture("v0.2.16", {runtime}))

    def test_a_short_page_names_the_limits_of_its_own_platforms(self) -> None:
        names = {"macOS": "darwin-arm64", "Windows": "windows-x64", "Linux": "linux-x64", "iOS": "ios-device-arm64"}
        for family, target in names.items():
            page = self.render_fixture("v0.2.16", {f"vellum-sdk-0.2.16-{target}.tar.gz"})
            for other in names:
                self.assertEqual(f"- **{other}**: " in page, other == family)
        # A release without a parity record must name a limit of every platform it ships.
        page = self.v0216_page()
        shipped = {re.split(r"[ |]+", line)[1] for line in page.splitlines() if line.startswith("| ") and "[vellum-sdk-" in line}
        self.assertEqual(shipped, {line.split("**")[1] for line in page.split("Main limits:")[1].splitlines() if line.startswith("- **")})
        # A later release says the same until it gets its own entry, and links its own page. What was fixed stays with its tag.
        later = self.render_fixture("v0.2.17", self.release_assets("0.2.17"))
        self.assertIn("- **macOS**: Do not destroy an editor", later)
        self.assertIn(f"/blob/v0.2.17/{release_notes.KNOWN_LIMITS_PAGE})", later)
        self.assertNotIn("Fixed on macOS", later)

    def test_a_short_page_refuses_an_sdk_without_a_main_limit(self) -> None:
        for family, target in (("Android", "android-arm64-v8a"), ("Android", "android-x86_64"), ("Web/Wasm", "wasm32")):
            sdk = f"vellum-sdk-0.2.16-{target}.tar.gz"
            with self.subTest(target=target):
                with self.assertRaisesRegex(ValueError, f"no main limit for {family}, "):
                    self.render_fixture("v0.2.16", self.release_assets("0.2.16") | {sdk})
        # An older release keeps its page.
        self.assertIn("vellum-sdk-0.2.15-android-x86_64.tar.gz",
                      self.render_fixture("v0.2.15", {"vellum-sdk-0.2.15-android-x86_64.tar.gz"}))

    def test_every_platform_a_release_builds_has_a_main_limit(self) -> None:
        # Turning a platform on without its line fails here, not when its release is published.
        # The finalizer takes Android and iOS from the jobs of this workflow, and the desktop and browser SDKs from their tables.
        jobs = (ROOT / ".github/workflows/gpu-macos.yml").read_text(encoding="utf-8")
        built = {"darwin-arm64", *(name for name, row in release_matrix.PRODUCER_LEGS.items() if row["enabled"])}
        for job, platforms in (("sdk-android-release", release_matrix.ANDROID_PLATFORMS),
                               ("sdk-ios-device-release", release_matrix.IOS_PLATFORMS)):
            if re.search(rf"(?m)^  {job}:", jobs):
                built.update(platforms)
        families = {platform.split()[0] for platform, _, targets in release_notes.PLATFORMS if built & set(targets)}
        self.assertLessEqual({"macOS", "iOS", "Android", "Linux", "Windows", "Web/Wasm"}, families)
        self.assertEqual(built - {target for _, _, targets in release_notes.PLATFORMS for target in targets}, set())
        latest = release_notes.SHORT_LIMITS[max(release_notes.SHORT_LIMITS)]
        self.assertEqual(families - {family for family, _ in latest}, set())

    def test_the_ios_sdks_are_named_only_when_both_are_there(self) -> None:
        full = self.release_assets("0.2.16", self.V0216_TARGETS)
        device, simulator = (f"vellum-sdk-0.2.16-ios-{kind}-arm64.tar.gz" for kind in ("device", "simulator"))
        for missing, new in ((set(), True), ({device}, False), ({simulator}, False), ({device, simulator}, False)):
            page = self.render_fixture("v0.2.16", full - missing)
            with self.subTest(missing=missing):
                self.assertEqual("New: the first SDKs for iPhone" in page, new)
                self.assertIn("Fixed on macOS: ", page)
                self.assertEqual("(for iOS, it runs on your Mac)" in page, missing != {device, simulator})
                self.assertEqual("**iOS**" in page, missing != {device, simulator})
        self.assertNotIn("New: the first SDKs", self.render_fixture("v0.2.17", self.release_assets("0.2.17", self.V0216_TARGETS)))

    def test_the_android_sdks_are_new_in_v0_2_17_with_their_limits(self) -> None:
        targets = (*self.V0216_TARGETS, *release_matrix.ANDROID_PLATFORMS)
        full = self.release_assets("0.2.17", targets)
        arm, x86 = (f"vellum-sdk-0.2.17-{platform}.tar.gz" for platform in release_matrix.ANDROID_PLATFORMS)
        for missing in (set(), {arm}, {x86}, {arm, x86}):
            page = self.render_fixture("v0.2.17", full - missing)
            with self.subTest(missing=missing):
                self.assertEqual("New: the first SDKs for Android." in page, not missing)
                self.assertEqual("- **Android**: An app cannot take text" in page, missing != {arm, x86})
                self.assertIn("- **iOS**: You cannot type into text fields", page)

    def test_android_and_web_limits_appear_together_when_both_ship(self) -> None:
        for version in ("0.2.17", "0.2.18", "0.3.0"):
            with self.subTest(version=version):
                web = f"vellum-sdk-{version}-web-wasm32.tar.gz"
                assets = self.release_assets(version, release_matrix.ANDROID_PLATFORMS)
                page = self.render_fixture(f"v{version}", assets | {web}, {web: ("web/manifest.json",)})
                self.assertIn("- **Android**: An app cannot take text", page)
                self.assertIn("- **Web/Wasm**: Screen readers cannot read an editor", page)
                self.assertIn(f"/v{version}/{web})", page)
                self.assertNotIn("- **Web/Wasm**:", self.render_fixture(f"v{version}", assets))

    def test_scripted_editor_fixes_are_announced_only_for_v0_2_18(self) -> None:
        for version in ("0.2.17", "0.2.18", "0.2.19"):
            page = self.render_fixture("v" + version, self.release_assets(version))
            self.assertEqual("Scripts can reload" in page, version == "0.2.18")
            self.assertIn(f"/blob/v{version}/{release_notes.KNOWN_LIMITS_PAGE})", page)
        limits = (ROOT / release_notes.KNOWN_LIMITS_PAGE).read_text(encoding="utf-8")
        for text in ("something else causes a repaint", "cannot be reloaded"):
            self.assertNotIn(text, limits.split("## macOS")[1].split("## ")[0])

    def test_macos_window_close_guidance_starts_in_v0_2_18(self) -> None:
        for version in ("0.2.17", "0.2.18"):
            page = self.render_fixture("v" + version, self.release_assets(version))
            self.assertEqual("or close a window inside" in page, version == "0.2.17")
            self.assertEqual("`WindowHost::close()`" in page, version == "0.2.18")
            self.assertIn("issues/1585", page)
        limits = (ROOT / release_notes.KNOWN_LIMITS_PAGE).read_text(encoding="utf-8")
        self.assertNotIn("Call `set_size()`", limits)
        self.assertNotIn("`PluginViewHost::set_idle_callback()` does nothing", limits)

    def test_window_memory_limit_stays_on_historical_pages(self) -> None:
        old = self.render_fixture("v0.2.15", self.release_assets("0.2.15"))
        self.assertIn("A hidden editor keeps GPU memory", old)
        self.assertIn("until the process ends", old)
        page = self.render_fixture("v0.2.18", self.release_assets("0.2.18"))
        self.assertIn(f"/blob/v0.2.18/{release_notes.KNOWN_LIMITS_PAGE})", page)
        limits = (ROOT / release_notes.KNOWN_LIMITS_PAGE).read_text(encoding="utf-8")
        mac = limits.split("## macOS")[1].split("## ")[0]
        self.assertNotIn("A hidden editor keeps GPU memory", mac)
        self.assertNotIn("until the process ends", mac)
        self.assertIn("directly through AppKit", mac)
        self.assertIn("`WindowHost::hide()`", mac)

    def test_the_known_limits_page_has_what_left_the_release_page(self) -> None:
        text = (ROOT / release_notes.KNOWN_LIMITS_PAGE).read_text(encoding="utf-8")
        sections = {part.split("\n")[0]: part for part in text.split("\n## ")[1:]}
        self.assertEqual(list(sections), ["macOS", "Linux and Windows", "Linux", "Windows", "iOS", "Android", "Web/Wasm"])
        for section, said in {
            "macOS": ("Pulp v1.312.0 and older", "rebuilt with v0.2.13 or later", "not with VST3 or CLAP", "issues/1585",
                      "use `PluginViewHost::close()`", "`WindowHost::close()`",
                      "`acceptsMouseMovedEvents`"),
            "Linux and Windows": ("no app host, JavaScript app runtime", "import HTML or Claude Design files", "C interface to the app host",
                                  "packaged Node runtime", "design debug runner", "timeline editor library",
                                  "no design import tools"),
            "Linux": ("does not accept dropped files", "about two seconds", "not tested in a DAW or on graphics hardware", "glibc 2.35", "glibc 2.38",
                      "ppa:ubuntu-toolchain-r/test", "Scales other than 1, 1.25, 1.5 and 2 were not tested", "libdbus-1.so.3", "RTLD_GLOBAL", "no color emoji font",
                      "while `avahi-daemon` runs"),
            "Windows": ("cannot decode Draco-compressed meshes", "python install_core.py unpack --archive",
                        "`MSVC_RUNTIME_LIBRARY` property to `MultiThreaded`",
                        "`vellum_copy_windows_runtime` copies them", "set `Options::use_gpu`, or it stays white", "takes no dropped files",
                        "only a `TextEditor` shows text while",
                        "`SdlWindowHost` opens windows. `WindowHost::create()` returns null", "(`/MD`)", "Apple's Bonjour for Windows",
                        "software graphics adapter", "Windows Server 2022", "did not run on ARM64", "exception can pass through", "`exceptions()`"),
            "iOS": ("read plug-in editor labels and values",
                    "VoiceOver speech",
                    "physical device",
                    "You cannot type into text fields in editors yet."),
            "Android": ("text or key presses from a keyboard", "TalkBack does not work yet", "no plug-in editors", "draws on the CPU",
                        "No phone or tablet was tested", "no emoji font", "its own Java classes"),
            "Web/Wasm": ("Tested with Chrome on macOS", "Android keyboard", "cannot be dropped", "only during a paste", "screen readers",
                         "shadow root", "no border or padding", "single-threaded", "scalar build"),
        }.items():
            for limit in said:
                with self.subTest(section=section, limit=limit):
                    self.assertEqual(sections[section].count(limit), 1)
        # The Linux SDK decodes them.
        for section in ("Linux and Windows", "Linux"):
            self.assertNotIn("Draco", sections[section])

    def test_v0217_keeps_the_published_ios_limit_and_v0218_gets_the_new_caveat(self) -> None:
        old = self.render_fixture("v0.2.17", self.release_assets("0.2.17", self.V0216_TARGETS))
        self.assertIn("You cannot type into text fields in editors yet, and VoiceOver does not work yet.", old)
        self.assertNotIn("An iPhone simulator test", old)

        web = "vellum-sdk-0.2.18-web-wasm32.tar.gz"
        assets = self.release_assets("0.2.18", (*self.V0216_TARGETS, *release_matrix.ANDROID_PLATFORMS))
        next_release = self.render_fixture("v0.2.18", assets | {web}, {web: ("web/manifest.json",)})
        self.assertIn("- **Android**:", next_release)
        self.assertIn("- **Web/Wasm**:", next_release)
        self.assertIn("adjusted a control through the accessibility API", next_release)
        self.assertIn("VoiceOver speech", next_release)
        self.assertNotIn("VoiceOver does not work yet", next_release)
        self.assertIn("You cannot type into text fields in editors yet", next_release)
        self.assertIn(f"/blob/v0.2.18/{release_notes.KNOWN_LIMITS_PAGE})", next_release)

    def test_the_page_passes_the_text_check(self) -> None:
        import crisp_writing_check

        # The dash is the page's sign for a package that does not exist yet: a whole cell, and the line that explains it.
        def findings(page, legend):
            # A marker that turns the check off for a line belongs in source files, never on the page.
            found = [line for line in page.splitlines() if crisp_writing_check.SKIP in line]
            for number, line in enumerate(page.splitlines(), 1):
                if line == legend:
                    continue
                if line.startswith("| ") and line.endswith(" |"):
                    line = " | ".join("" if cell == "—" else cell for cell in line[2:-2].split(" | "))
                crisp_writing_check.scan_line("page.md", number, line, found)
            return found

        for version, desktop in (("0.2.14", ()), ("0.2.15", ("windows-x64", "windows-arm64")), ("0.2.16", ("windows-x64", "windows-arm64"))):
            legend = self.V0216_TEXT.splitlines()[0] if version == "0.2.16" else "— means not available yet."
            page = self.render_fixture(f"v{version}", self.release_assets(version, desktop))
            self.assertEqual(findings(page, legend), [])
            self.assertEqual(page.splitlines().count(legend), 1)
            for bad in ("A part — and more.", f"A part. <!-- {crisp_writing_check.SKIP} -->", f"A part — more. {crisp_writing_check.SKIP}",
                        legend + " |", "| " + legend + " |", " " + legend, "| a — b | — |"):
                with self.subTest(version=version, bad=bad):
                    self.assertEqual(len(findings(page + bad + "\n", legend)), 1)

    def test_a_cell_holds_only_the_link_named_after_its_file(self) -> None:
        notes = self.render_fixture("v0.2.15", self.release_assets("0.2.15", ("windows-x64", "windows-arm64")))
        rows = [line.strip("|").strip().split(" | ") for line in notes.splitlines() if line.startswith("| ")][2:]
        linked = set()
        for row in rows:
            for cell in row[3:]:
                if cell == "—":
                    continue
                name, starred = re.fullmatch(
                    r"\[([^]]+)\]\(https://github\.com/Generous-Corp/vellum/releases/download/v0\.2\.15/\1\)(\\\*)?", cell).groups()
                linked.add(name)
                self.assertEqual(bool(starred), self.package_files(name) in (self.SMALL_SDK, self.UNIVERSAL_SDK), name)
        self.assertEqual(len(linked), 13)
        self.assertEqual(notes.count("— means not available yet."), 1)

    def test_the_text_below_the_table_follows_the_archives(self) -> None:
        assets = self.release_assets("0.2.15", ("windows-x64", "windows-arm64"))
        small = "only the `vellum` CLI, the GPU renderer and the framework libraries that Pulp uses."
        notes = self.render_fixture("v0.2.15", assets)
        self.assertIn("\\* This Vellum SDK has fewer parts:\n\n"
                      "- **macOS Universal**: everything except the files for web output.\n"
                      f"- **macOS Intel, Linux x64 and Linux arm64**: {small}\n"
                      f"- **Windows x64 and Windows arm64**: {small}\n\n", notes)
        self.assertIn("The Vellum SDK for Linux and Windows contains the GPU renderer", notes)

        # A part that no package has is not named.
        arm = "vellum-sdk-0.2.15-darwin-arm64.tar.gz"
        without_web = self.render_fixture("v0.2.15", assets, {arm: self.UNIVERSAL_SDK})
        self.assertIn("RmlUi editor support, Node and the native design tools.\n", without_web)
        self.assertNotIn("files for web output", without_web)
        self.assertNotIn("**macOS Universal**", without_web)

        # A package with other parts than the rest of its platform gets its own line, and the
        # sentences about its platform no longer hold.
        x64 = "vellum-sdk-0.2.16-windows-x64.tar.gz"
        assets = self.release_assets("0.2.16", ("windows-x64", "windows-arm64"))
        more = self.render_fixture("v0.2.16", assets, {x64: (*self.SMALL_SDK, "bin/vellum-app-host.exe", "bin/vellum-design-tool.exe")})
        self.assertIn("- **Windows x64**: only the `vellum` CLI, the GPU renderer, the framework libraries that Pulp uses, "
                      "the application host and the native design tools.\n", more)
        self.assertIn(f"- **macOS Intel, Windows arm64 and Linux**: {small}\n", more)

    def test_the_application_host_is_a_program_and_not_a_library(self) -> None:
        # The two published pages keep their old words, as the tests of their hashes show.
        for tag, words in (("v0.2.15", "the authoring, application host and C host libraries, "),
                           ("v0.2.16", "the authoring and C host libraries, the application host, ")):
            arm = f"vellum-sdk-{tag[1:]}-darwin-arm64.tar.gz"
            with self.subTest(tag=tag):
                self.assertIn(words + "RmlUi editor support, Node", self.render_fixture(tag, {arm}))

    def test_a_companion_package_names_only_the_parts_it_has(self) -> None:
        arm, intel = (f"vellum-gpu-runtime-0.2.15-darwin-{arch}.tar.gz" for arch in ("arm64", "x64"))
        config = self.RUNTIME[1:]
        notes = self.render_fixture("v0.2.15", {arm, intel}, {intel: config})
        self.assertIn("- **GPU runtime**: Dawn and a small GPU library for surfaces and compute, without the rest of Vellum.", notes)
        self.assertIn("\\* This GPU runtime has fewer parts:\n\n- **macOS Intel**: only a small GPU library for surfaces and compute.\n", notes)
        self.assertNotIn("Dawn", self.render_fixture("v0.2.15", {arm, intel}, {arm: config, intel: config}))
        rmlui = "vellum-rmlui-sdk-0.2.15-linux-x64.tar.gz"
        self.assertIn("- **RmlUi SDK**: RmlUi with a Metal renderer, without", self.render_fixture("v0.2.15", {rmlui}))
        self.assertIn("- **RmlUi SDK**: RmlUi, without", self.render_fixture("v0.2.15", {rmlui}, {rmlui: self.RMLUI[:1]}))

    def test_equal_packages_need_no_asterisk(self) -> None:
        notes = self.render_fixture("v0.2.15", {f"vellum-sdk-0.2.15-linux-{arch}.tar.gz" for arch in ("x64", "arm64")})
        self.assertIn("- **Vellum SDK**: the `vellum` CLI, the GPU renderer and the framework libraries that Pulp uses.\n", notes)
        self.assertNotIn("\\*", notes)
        for label in ("GPU runtime", "RmlUi SDK"):
            self.assertNotIn(f"**{label}**", notes)

    def test_different_archives_with_one_row_keep_their_identity(self) -> None:
        tar_name = "vellum-sdk-0.2.15-darwin-x64.tar.gz"
        zip_name = "vellum-sdk-0.2.15-darwin-x86_64.zip"
        notes = self.render_fixture("v0.2.15", {tar_name, zip_name}, {
            tar_name: self.SMALL_SDK,
            zip_name: self.UNIVERSAL_SDK,
        })
        self.assertIn(f"- **{tar_name}**: only the `vellum` CLI, the GPU renderer and the framework libraries that Pulp uses.", notes)
        self.assertNotIn(f"- **{zip_name}**:", notes)
        self.assertNotIn("macOS Intel, macOS Intel", notes)

    def test_windows_executables_are_matched_at_archive_root(self) -> None:
        name = "vellum-sdk-0.2.15-windows-x64.zip"
        notes = self.render_fixture("v0.2.15", {name}, {
            name: ("bin/vellum.exe", "node/bin/node.exe", "bin/vellum-gpu.dll",
                   "lib/cmake/VellumMirrorTargets.cmake"),
        })
        row = next(line for line in notes.splitlines() if "Windows | x64" in line)
        self.assertIn(f"({self.DOWNLOAD_BASE.replace('0.2.8', '0.2.15')}/{name})", row)
        self.assertNotIn("The Vellum SDK for Windows contains", notes)
        self.assertIn("- **Vellum SDK**: the `vellum` CLI, the GPU renderer, the framework libraries that Pulp uses and Node.", notes)
        # The limits agree with it: they still name the C interface, but no longer Node.
        self.assertIn("The SDK also has no C interface to the app host, design debug runner, service discovery library", notes)
        self.assertNotIn("packaged Node runtime", notes)

    def test_limits_follow_full_linux_and_windows_inventories(self) -> None:
        assets = {
            "vellum-sdk-0.2.15-linux-x64.tar.gz",
            "vellum-sdk-0.2.15-windows-x64.tar.gz",
        }
        notes = self.render_fixture("v0.2.15", assets, {
            name: self.UNIVERSAL_SDK for name in assets
        })
        self.assertNotIn("The SDK has no app host", notes)
        for part in ("C interface to the app host", "packaged Node runtime", "design debug runner", "RmlUi package", "design import tools"):
            self.assertNotIn(part, notes)
        self.assertNotIn("The Vellum SDK for Linux also has no design import tools", notes)

    def test_an_sdk_with_only_the_native_rmlui_lacks_its_editor_support(self) -> None:
        for platform in ("linux-x64", "windows-x64"):
            name = f"vellum-sdk-0.2.15-{platform}.tar.gz"
            for extra, missing in (((), "RmlUi package"), (("lib/cmake/VellumRmlUiNativeConfig.cmake",), "RmlUi editor support")):
                with self.subTest(platform=platform, missing=missing):
                    notes = self.render_fixture("v0.2.15", {name}, {name: ("bin/vellum", "node/bin/node", *extra)})
                    self.assertIn(f"The SDK has no app host, JavaScript app runtime, @vellum/ui, {missing} or design import tools.", notes)
                    self.assertEqual("RmlUi package" in notes, not extra)

    def test_the_written_limits_name_the_missing_parts_where_the_archives_replace_them(self) -> None:
        for limits, lines in ((release_notes.LINUX_LIMITS, 2), *((row, 1) for row in release_notes.WINDOWS_LIMITS.values())):
            self.assertEqual(sum(line.startswith(release_notes.MISSING_PARTS) for line in limits), lines)
            self.assertEqual(release_notes.sdk_limits(limits, release_notes.SMALL_SDK), limits)

    def test_the_parts_are_read_from_the_archive(self) -> None:
        name = "vellum-sdk-0.2.14-darwin-x64.tar.gz"
        with self.assertRaisesRegex(ValueError, "package contents required"):
            release_notes.render(self.REPOSITORY, "v0.2.14", {name})
        headers_only = self.render_fixture("v0.2.14", {name}, {name: ("bin/vellum", "include/vellum-gpu.h")})
        self.assertIn("- **Vellum SDK**: the `vellum` CLI.\n", headers_only)
        for files, message in (((), "empty package"), (("README",), "no recognized components")):
            with self.assertRaisesRegex(ValueError, message):
                self.render_fixture("v0.2.14", {name}, {name: files})

    def test_published_notes_ignore_local_package_inputs(self) -> None:
        for version in ("0.2.12", "0.2.13"):
            name = f"vellum-sdk-{version}-darwin-x64.tar.gz"
            notes = release_notes.render(self.REPOSITORY, "v" + version, {name})
            self.assertEqual(notes, release_notes.render(self.REPOSITORY, "v" + version, {name},
                                                        package_paths={name: Path("missing")}))
            self.assertIn("includes everything", notes)

    def test_the_windows_limits_appear_only_with_an_archive_that_carries_skia_or_dawn(self) -> None:
        limit = "Known limits on Windows"
        self.assertNotIn(limit, release_notes.render(self.REPOSITORY, "v0.2.8", self.DARWIN_ASSETS))
        self.assertNotIn(limit, release_notes.render(
            self.REPOSITORY, "v0.2.8", {"vellum-rmlui-sdk-0.2.8-windows-x64.zip"}))
        for name in ("vellum-sdk-0.2.8-windows-x64.zip", "vellum-sdk-0.2.8-windows-arm64.zip",
                     "vellum-gpu-runtime-0.2.8-windows-x64.tar.gz"):
            with self.subTest(name=name):
                notes = release_notes.render(self.REPOSITORY, "v0.2.8", {name})
                self.assertIn(limit, notes)
                self.assertIn("do not go on using Skia or Dawn", notes)

    def test_the_notes_say_how_to_install_the_sdk_on_windows(self) -> None:
        said = "`python install_core.py unpack --archive ARCHIVE --checksums SHA256SUMS --directory FOLDER`"
        for name, stated in (("vellum-sdk-0.2.8-windows-x64.tar.gz", True), ("vellum-sdk-0.2.8-windows-arm64.tar.gz", True),
                             ("vellum-gpu-runtime-0.2.8-windows-x64.tar.gz", False), ("vellum-sdk-0.2.8-linux-x64.tar.gz", False)):
            with self.subTest(name=name):
                self.assertEqual(said in release_notes.render(self.REPOSITORY, "v0.2.8", {name}), stated)

    def test_the_macos_fixes_and_limits_belong_to_one_release(self) -> None:
        headings = ("Fixed on macOS:", "Known limits on macOS:")

        def notes(tag: str, names: set[str]) -> str:
            return self.render_fixture(tag, {name.replace("0.2.8", tag[1:]) for name in names})

        shipped = notes("v0.2.13", self.DARWIN_ASSETS)
        for text in (*headings, "built with this release no longer do this", "not with VST3 or CLAP",
                     "tested only under Rosetta", "issues/1585"):
            self.assertEqual(shipped.count(text), 1, text)
        # A published release's notes must render again without a change, and
        # v0.2.14 must carry the inherited macOS limits even when Linux assets
        # are present in the same release.
        for heading in headings:
            self.assertNotIn(heading, notes("v0.2.12", self.DARWIN_ASSETS))
        v0214_assets = self.DARWIN_ASSETS | {
            "vellum-sdk-0.2.8-linux-x64.tar.gz",
            "vellum-sdk-0.2.8-linux-arm64.tar.gz",
        }
        shipped_v0214 = notes("v0.2.14", v0214_assets)
        for text in ("Known limits on macOS:", "pulp ship", "can mix up each other's graphics code", "not with VST3 or CLAP", "issues/1585",
                     "Linux toolchain floor not declared"):
            self.assertIn(text, shipped_v0214, text)
        self.assertNotIn(headings[1], notes("v0.2.13", {"vellum-sdk-0.2.8-linux-x64.tar.gz"}))

    def test_a_release_without_a_parity_record_says_so(self) -> None:
        sys.path.insert(0, str(ROOT / "tools/provenance"))
        self.addCleanup(sys.path.remove, str(ROOT / "tools/provenance"))
        from verify_authority_expansion import MIRROR_PROMOTION_RELEASE_TAGS

        # The notes of v0.2.12 and older are published and stay as they are.
        def version(tag: str) -> tuple[int, ...]:
            return tuple(int(part) for part in tag[1:].split("."))

        self.assertEqual(release_notes.NO_PARITY_CLAIM,
                         {tag for tag in MIRROR_PROMOTION_RELEASE_TAGS if version(tag) > (0, 2, 12)})
        disclaimers = ("This release does not claim that Vellum matches Pulp's own UI", "This release does not claim to match Pulp's own UI.")
        for tag, stated in (("v0.2.13", True), ("v0.2.14", True), ("v0.2.15", True), ("v0.2.16", True), ("v0.2.17", True), ("v0.2.18", False)):
            with self.subTest(tag=tag):
                assets = {name.replace("0.2.8", tag[1:]) for name in self.DARWIN_ASSETS}
                page = self.render_fixture(tag, assets)
                self.assertEqual(sum(page.count(text) for text in disclaimers), int(stated))

    def test_a_behavior_change_appears_only_in_the_release_that_has_it(self) -> None:
        change = "`this` in an `on()` handler is now `undefined`"
        self.assertIn(change, self.render_fixture("v0.2.14", {"vellum-sdk-0.2.14-darwin-arm64.tar.gz"}))
        self.assertNotIn(change, release_notes.render(
            self.REPOSITORY, "v0.2.13", {"vellum-sdk-0.2.13-darwin-arm64.tar.gz"}))
        self.assertNotIn(change, release_notes.render(self.REPOSITORY, "v0.2.8", self.DARWIN_ASSETS))

    def test_six_platform_matrix_links_only_the_final_allowlist(self) -> None:
        import sdk_release_matrix as matrix

        platforms = ("darwin-arm64", "darwin-x64", "windows-x64", "windows-arm64",
                     "linux-x64", "linux-arm64")
        assets = set(matrix.asset_rows(Path("/unused"), "0.2.8", list(platforms)))
        assets.add("release-assets-verification.json")
        done = subprocess.run(
            [sys.executable, "-I", str(ROOT / "scripts/render_release_notes.py"),
             "--repository", self.REPOSITORY, "--tag", "v0.2.8",
             *(arg for name in sorted(assets) for arg in ("--allowed-asset", name))],
            capture_output=True, text=True, check=True,
        )
        notes = done.stdout
        self.assertEqual(notes, release_notes.render(self.REPOSITORY, "v0.2.8", assets))
        links = re.findall(r"\]\(([^)]+)\)", notes)
        references = {"https://dawn.googlesource.com/dawn", "https://mikke89.github.io/RmlUiDoc/"}
        self.assertTrue(references <= set(links))
        downloads = [url for url in links if url not in references]
        self.assertTrue(all(url.startswith(self.DOWNLOAD_BASE + "/") for url in downloads))
        linked = [url.removeprefix(self.DOWNLOAD_BASE + "/") for url in downloads]
        self.assertEqual(len(linked), len(set(linked)))
        self.assertTrue(set(linked) <= assets)
        archives = {name for platform in platforms for name in matrix.archives("0.2.8", platform)}
        self.assertEqual({name for name in linked if name.endswith(".tar.gz")}, archives)
        self.assertEqual(sum(line.startswith("| ") for line in notes.splitlines()), len(platforms) + 2)
        self.assertEqual({name for name in linked if name.endswith(".sha256")},
                         {name for name in assets if name.endswith(".sha256")})
        self.assertIn("release-assets-verification.json", linked)
        self.assertNotIn("experimental", notes)

    def test_only_shipping_platforms_get_rows_and_missing_families_have_one_line(self) -> None:
        notes = release_notes.render(self.REPOSITORY, "v0.2.8", self.DARWIN_ASSETS)
        rows = [line for line in notes.splitlines() if line.startswith("| macOS |")]
        self.assertEqual(len(rows), 1)
        self.assertNotIn("Not in this release", notes)
        self.assertIn("Not yet available: Windows, Linux, iOS, Android.", notes)
        self.assertIn("Most people want the Vellum SDK for their platform; it includes everything.", notes)

    def test_notes_show_every_platform_row_with_a_dash_for_a_missing_package(self) -> None:
        for version in ("0.2.14", "0.2.15"):
            with self.subTest(version=version):
                assets = {name.replace("0.2.8", version) for name in self.DARWIN_ASSETS}
                assets.update(f"vellum-sdk-{version}-linux-{arch}.tar.gz" for arch in ("x64", "arm64"))
                notes = self.render_fixture(f"v{version}", assets)
                table = [line for line in notes.splitlines() if line.startswith("| ")]
                rows = [line.strip("|").strip().split(" | ") for line in table[2:]]
                self.assertEqual([tuple(row[:2]) for row in rows],
                                 [("macOS", "arm64 (Apple silicon)"), *OTHER_PLATFORM_ROWS])
                for platform, arch, minimum, *cells in rows:
                    with self.subTest(platform=platform, architecture=arch):
                        self.assertTrue(minimum)
                        shipped = 3 if arch == "arm64 (Apple silicon)" else 1 if platform == "Linux" else 0
                        self.assertTrue(all(cell.startswith("[vellum-") for cell in cells[:shipped]), cells)
                        self.assertEqual(cells[shipped:], ["—"] * (3 - shipped))
                self.assertNotIn("includes everything", notes)

    def test_linux_limits_follow_the_sdk_to_later_releases(self) -> None:
        for version in ("0.2.14", "0.2.15"):
            with self.subTest(version=version):
                notes = self.render_fixture(f"v{version}", {f"vellum-sdk-{version}-linux-arm64.tar.gz"})
                self.assertEqual(notes.count("Known limits on Linux:"), 1)
                self.assertEqual("you cannot type into its text fields" in notes, version == "0.2.15")
                self.assertIn("display scale 1", notes)
                self.assertIn("libdbus-1.so.3", notes)
                self.assertIn("contains no color emoji font", notes)
                self.assertIn(
                    "The SDK also has no C interface to the app host, packaged Node runtime, design debug runner, "
                    "service discovery library or timeline editor library, and it cannot decode "
                    "Draco-compressed meshes.", notes)
                self.assertIn("The Vellum SDK for Linux also has no design import tools", notes)
                self.assertIn("If it uses RTLD_GLOBAL, one plug-in can end up running the other's copy", notes)

    def test_the_linux_minimum_is_named_from_the_first_sdk_built_on_ubuntu_22_04(self) -> None:
        for version, declared in (("0.2.14", False), ("0.2.15", False), ("0.2.16", True), ("0.3.0", True)):
            with self.subTest(version=version):
                notes = self.render_fixture(f"v{version}", {f"vellum-sdk-{version}-linux-x64.tar.gz"})
                self.assertEqual("| Linux | x64 | Ubuntu 22.04+ |" in notes, declared)
                self.assertEqual("| Linux | arm64 | Ubuntu 24.04+ |" in notes, declared)
                self.assertEqual("The x64 SDK needs glibc 2.35, and GCC 13 to build on Ubuntu 22.04." in notes, declared)
                self.assertEqual("does not declare a toolchain floor" in notes, not declared)
                self.assertEqual("Linux toolchain floor not declared" in notes, not declared)

    def test_a_release_without_a_parity_record_names_its_limits_on_macos(self) -> None:
        for tag in sorted(release_notes.NO_PARITY_CLAIM):
            with self.subTest(tag=tag):
                notes = self.render_fixture(tag, {name.replace("0.2.8", tag[1:]) for name in self.DARWIN_ASSETS})
                if tag not in {"v0.2.16", "v0.2.17"}:
                    self.assertEqual(notes.count("Known limits on macOS:"), 1)
                    continue
                self.assertEqual(notes.count("- **macOS**: "), 3)
                self.assertIn(f"/blob/{tag}/{release_notes.KNOWN_LIMITS_PAGE})", notes)

    def test_each_windows_sdk_names_its_own_limits(self) -> None:
        heading = "Known limits on Windows {}:"
        version = "0.2.15"
        both = [f"vellum-sdk-{version}-windows-{arch}.tar.gz" for arch in ("x64", "arm64")]
        for shipped in (both[:1], both[1:], both):
            with self.subTest(version=version, shipped=shipped):
                notes = self.render_fixture(f"v{version}", set(shipped))
                for arch, name in zip(("x64", "arm64"), both):
                    self.assertEqual(notes.count(heading.format(arch)), int(name in shipped))
                for text in ("takes mouse, wheel and keyboard input and runs animations, but no dropped files", "Build your program with `/MT`",
                             "The SDK has no C interface to the app host, packaged Node runtime, design debug runner"):
                    self.assertEqual(notes.count(text), len(shipped), text)
                self.assertEqual("The GPU and plug-in editor tests did not run on ARM64" in notes, both[1] in shipped)
                self.assertEqual("Windows Server 2022" in notes, both[0] in shipped)
        companion = self.render_fixture("v0.2.15", {"vellum-gpu-runtime-0.2.15-windows-x64.tar.gz"})
        self.assertNotIn(heading.format("x64"), companion)

    def test_linux_limits_require_the_sdk_not_just_a_companion(self) -> None:
        name = "vellum-gpu-runtime-0.2.15-linux-x64.tar.gz"
        notes = self.render_fixture("v0.2.15", {name})
        self.assertIn(name, notes)
        self.assertNotIn("Known limits on Linux:", notes)
        self.assertNotIn("The Vellum SDK for Linux", notes)

    def test_a_linux_or_windows_sdk_is_not_said_to_include_everything(self) -> None:
        for targets, named in ((("linux-x64",), "Linux"), (("windows-arm64",), "Windows"),
                               (("windows-x64", "linux-arm64"), "Linux and Windows")):
            with self.subTest(targets=targets):
                assets = self.DARWIN_ASSETS | {f"vellum-sdk-0.2.8-{target}.tar.gz" for target in targets}
                notes = release_notes.render(self.REPOSITORY, "v0.2.8", assets)
                self.assertIn("SDK for their platform; on macOS it includes everything.", notes)
                self.assertIn(f"The Vellum SDK for {named} contains the GPU renderer", notes)
                self.assertIn("It has no app host, JavaScript app runtime, `@vellum/ui` or RmlUi", notes)
                self.assertIn("or import HTML or Claude Design files into a project.", notes)
        self.assertNotIn("It has no app host", release_notes.render(self.REPOSITORY, "v0.2.8", self.DARWIN_ASSETS))

    def test_missing_platform_asset_does_not_create_a_dead_link(self) -> None:
        assets = self.DARWIN_ASSETS | {"vellum-sdk-0.2.8-darwin-x64.tar.gz"}
        notes = release_notes.render(self.REPOSITORY, "v0.2.8", assets)
        intel = next(line for line in notes.splitlines() if "x86_64 (Intel)" in line)
        self.assertIn("vellum-sdk-0.2.8-darwin-x64.tar.gz", intel)
        self.assertNotIn("vellum-gpu-runtime-0.2.8-darwin-x64", intel)
        self.assertNotIn("vellum-rmlui-sdk-0.2.8-darwin-x64", intel)
        self.assertIn("Windows, Linux, iOS, Android", notes)

    def test_unrecognized_web_payload_does_not_claim_web_support(self) -> None:
        assets = (self.DARWIN_ASSETS - {"web-payload.json"}) | {"web-payload-bad.json"}
        notes = release_notes.render(self.REPOSITORY, "v0.2.8", assets)
        self.assertIn("Not yet available: Windows, Linux, iOS, Android, Web/Wasm.", notes)
        self.assertNotIn("web-payload-bad.json", notes)

    def test_installer_claim_stays_on_supported_target_with_other_archives(self) -> None:
        assets = self.DARWIN_ASSETS | {
            "vellum-sdk-0.2.8-windows-x64.tar.gz",
            "vellum-sdk-0.2.8-linux-x64.tar.gz",
        }
        notes = release_notes.render(self.REPOSITORY, "v0.2.8", assets)
        self.assertIn("macOS installer", notes)
        self.assertIn("on Apple silicon with macOS 15 or later.", notes)
        self.assertNotIn("installer) installs the full Vellum SDK for Windows", notes)
        self.assertNotIn("installer) installs the full Vellum SDK for Linux", notes)

    def test_missing_family_line_includes_macos_without_darwin_archives(self) -> None:
        notes = release_notes.render(self.REPOSITORY, "v0.2.8",
                                     {"vellum-sdk-0.2.8-windows-x64.tar.gz"})
        self.assertIn("Not yet available: macOS, Linux, iOS, Android, Web/Wasm.", notes)

    def test_published_ios_table_keeps_its_original_minimum(self) -> None:
        for tag in ("v0.2.14", "v0.2.15"):
            with self.subTest(tag=tag):
                notes = self.render_fixture(tag, {f"vellum-sdk-{tag[1:]}-darwin-arm64.tar.gz"})
                for kind in ("device", "simulator"):
                    self.assertIn(f"| iOS {kind} | arm64 | iOS 16+ |", notes)

    def test_first_ios_release_lists_both_archives(self) -> None:
        ios = {f"vellum-sdk-0.2.16-ios-{kind}-arm64.tar.gz" for kind in ("device", "simulator")}
        darwin = {"vellum-sdk-0.2.16-darwin-arm64.tar.gz"}
        for archives in (darwin, darwin | ios):
            with self.subTest(archives=archives):
                notes = self.render_fixture("v0.2.16", archives)
                for name in ios:
                    self.assertEqual(f"/releases/download/v0.2.16/{name}" in notes, name in archives)
                self.assertEqual(notes.count("| iOS 16.3+ |"), 2)

    def test_all_shipping_families_remove_not_yet_available_line(self) -> None:
        platforms = ("darwin-arm64", "windows-x64", "linux-x64", "ios-device-arm64",
                     "android-arm64-v8a", "wasm32")
        assets = {f"vellum-sdk-0.2.8-{platform}.tar.gz" for platform in platforms}
        notes = release_notes.render(self.REPOSITORY, "v0.2.8", assets)
        self.assertNotIn("Not yet available:", notes)
        rows = [line for line in notes.splitlines() if line.startswith("| ") and not line.startswith("| ---")]
        self.assertEqual(len(rows), len(platforms) + 1)
        self.assertTrue(all(row.split("|")[3].strip() for row in rows))

    def test_platform_rows_link_each_archive_once(self) -> None:
        platforms = (
            "darwin-arm64", "darwin-x64", "darwin-universal", "windows-x64",
            "windows-arm64", "linux-x64", "linux-arm64", "ios-device-arm64",
            "ios-simulator-arm64", "android-arm64-v8a", "android-x86_64", "wasm32",
        )
        assets = {f"{package}-0.2.8-{platform}.tar.gz"
                  for platform in platforms
                  for package in ("vellum-sdk", "vellum-gpu-runtime", "vellum-rmlui-sdk")}
        notes = release_notes.render(self.REPOSITORY, "v0.2.8", assets)
        table_lines = [line for line in notes.splitlines() if line.startswith("| ")]
        rows = table_lines[2:]
        self.assertEqual(len(rows), len(platforms))
        for row, platform in zip(rows, platforms):
            links = re.findall(r"\]\(([^)]+)\)", row)
            self.assertEqual(len(links), 3, row)
            for link in links:
                self.assertTrue(link.endswith(f"-0.2.8-{platform}.tar.gz"), link)

    def test_all_package_links_are_exact_assets(self) -> None:
        assets = {f"{package}-0.2.8-windows-x64.tar.gz"
                  for package in ("vellum-sdk", "vellum-gpu-runtime", "vellum-rmlui-sdk")}
        notes = release_notes.render(self.REPOSITORY, "v0.2.8", assets)
        row = next(line for line in notes.splitlines() if "Windows | x64" in line)
        self.assertEqual(row.count(self.DOWNLOAD_BASE), 3)
        self.assertIn("Windows 10+", row)

    def test_unknown_archive_stops_rendering(self) -> None:
        for name in (
            "vellum-sdk-0.2.8-unknown.tar.gz",
            "vellum-gpu-runtime-9.9.9-darwin-arm64.tar.gz",
            "vellum-rmlui-sdk-0.2.8-ios-arm64.zip",
            "other.zip",
        ):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, re.escape(name)):
                release_notes.render(self.REPOSITORY, "v0.2.8", self.DARWIN_ASSETS | {name})

    def test_one_package_can_offer_multiple_formats_and_platform_aliases(self) -> None:
        archives = (
            "vellum-sdk-0.2.8-darwin-x64.tar.gz",
            "vellum-sdk-0.2.8-darwin-x64.zip",
            "vellum-sdk-0.2.8-darwin-x86_64.tar.gz",
        )
        notes = release_notes.render(self.REPOSITORY, "v0.2.8", set(archives))
        row = next(line for line in notes.splitlines() if line.startswith("| macOS | x86_64 (Intel) |"))
        for name in archives:
            self.assertIn(f"({self.DOWNLOAD_BASE}/{name})", row)
        self.assertTrue(row.endswith(" | — | — |"))
        self.assertNotIn("- **GPU runtime**", notes)
        self.assertNotIn("- **RmlUi SDK**", notes)

    def test_nonproduction_tags_have_no_links_even_with_real_asset_names(self) -> None:
        for tag, expected in (
            ("dry-run/v0.2.6/123-1", "Release dry run: this draft is never published and is deleted when the run ends.\n"),
            ("publish-rehearsal/123-1", "Publish rehearsal: synthetic assets, not an SDK. Deleted when the run ends.\n"),
        ):
            with self.subTest(tag=tag):
                self.assertEqual(release_notes.render(self.REPOSITORY, tag, self.DARWIN_ASSETS), expected)
                self.assertEqual(release_notes.render(self.REPOSITORY, tag, self.DARWIN_ASSETS, legacy=True),
                                 LEGACY_NOTES + "\n" + expected)

    def test_release_title_uses_validated_version_and_keeps_dry_run_label(self) -> None:
        script = ews.step_script(WORKFLOW.read_text(), "finalize-sdk-release",
                                 "Derive the release name from the tag")
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "env"
            for tag, mode, title in (
                ("v0.2.6", "false", "Vellum 0.2.6 SDK"),
                ("dry-run/v0.2.6/123-1", "true", "Vellum 0.2.6 experimental SDK (release dry run)"),
            ):
                output.write_text("")
                env = dict(os.environ, GITHUB_ENV=str(output), RELEASE_TAG=tag, DRY_RUN=mode,
                           RELEASE_VERSION="0.2.6", RELEASE_IDENTITY="v0.2.6")
                subprocess.run(["bash", "-c", script], cwd=ROOT, env=env, check=True)
                self.assertEqual(output.read_text(), f"RELEASE_NAME={title}\n")

REHEARSAL = ROOT / ".github/workflows/release-publish-rehearsal.yml"
PUBLISH_STEP = "Publish only through live no-bypass controls"

LOGGING_GH = r"""#!/usr/bin/env python3
import os, sys
open(os.environ["FAKE_GH_LOG"], "a").write(" ".join(sys.argv[1:]) + "\n")
sys.exit(2)
"""


class StepExtractionTest(unittest.TestCase):
    def test_matches_a_yaml_parser_on_every_finalizer_step(self) -> None:
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is not installed; the shape checks below still run")
        text = WORKFLOW.read_text()
        steps = yaml.safe_load(text)["jobs"]["finalize-sdk-release"]["steps"]
        compared = 0
        for step in steps:
            run = step.get("run")
            if not isinstance(run, str) or "${{" in run:
                continue
            with self.subTest(step=step["name"]):
                self.assertEqual(ews.step_script(text, "finalize-sdk-release", step["name"]), run)
                compared += 1
        self.assertGreaterEqual(compared, 5)

    def test_publish_step_is_the_whole_publish_path(self) -> None:
        script = ews.step_script(WORKFLOW.read_text(), "finalize-sdk-release", PUBLISH_STEP)
        self.assertTrue(script.startswith("set -euo pipefail\n"))
        for needle in ("gh release create", "-F draft=false", "for attempt in $(seq 1 12); do",
                       "gh release verify-asset", "--require-published --require-immutable"):
            self.assertIn(needle, script)
        subprocess.run(["bash", "-n"], input=script, text=True, check=True)

    def test_refuses_what_it_cannot_reproduce(self) -> None:
        text = WORKFLOW.read_text()
        with self.assertRaises(ews.StepError):
            ews.step_script(text, "finalize-sdk-release", "No such step")
        with self.assertRaises(ews.StepError):
            ews.step_script(text, "no-such-job", PUBLISH_STEP)
        expression = text.replace(
            'python3 -I scripts/sdk_release_matrix.py download-source --platform "$RELEASE_PLATFORM"',
            'python3 -I scripts/sdk_release_matrix.py download-source --platform "${{ matrix.platform }}"',
            1,
        )
        with self.assertRaises(ews.StepError):
            ews.step_script(expression, "validate-sdk-artifacts", "Download the exact source-run GPU artifact")
        twice = text.replace(f"- name: {PUBLISH_STEP}\n", f"- name: {PUBLISH_STEP}\n        run: |\n          :\n"
                             f"      - name: {PUBLISH_STEP}\n", 1)
        self.assertNotEqual(twice, text)
        with self.assertRaises(ews.StepError):
            ews.step_script(twice, "finalize-sdk-release", PUBLISH_STEP)


class PublishModeGateTest(unittest.TestCase):
    """The publish step refuses a mode that does not match its tag before any API call."""

    def run_step(self, dry_run: str, tag: str):
        script = ews.step_script(WORKFLOW.read_text(), "finalize-sdk-release", PUBLISH_STEP)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            gh = bin_dir / "gh"
            gh.write_text(LOGGING_GH)
            gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
            log = tmp_path / "gh.log"
            log.write_text("")
            env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", FAKE_GH_LOG=str(log),
                       RUNNER_TEMP=str(tmp_path), GITHUB_REPOSITORY="o/r", GITHUB_STEP_SUMMARY=str(tmp_path / "s"),
                       RELEASE_TAG=tag, RELEASE_NAME=NAME, RELEASE_VERSION="9.9.9",
                       RELEASE_MATRIX='{"include":[{"platform":"darwin-arm64",'
                                      '"source_artifact":"vellum-gpu-macos-arm64-evidence"}]}',
                       TAG_OBJECT_SHA="0" * 40, DRY_RUN=dry_run)
            result = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
                                    cwd=ROOT, env=env, capture_output=True, text=True)
            return result, log.read_text()

    def test_mismatched_modes_stop_before_any_api_call(self) -> None:
        for dry_run, tag in (("bogus", TAG), ("", TAG), ("publish-rehearsal", TAG),
                             ("false", "publish-rehearsal/1-1"), ("false", "dry-run/v9.9.9/1-1"),
                             ("true", TAG), ("publish-rehearsal", "dry-run/v9.9.9/1-1")):
            with self.subTest(dry_run=dry_run, tag=tag):
                result, log = self.run_step(dry_run, tag)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(log, "")

    def test_matching_modes_reach_the_live_guard(self) -> None:
        # Control: each accepted pairing gets past the gate to its first API read.
        for dry_run, tag in (("false", TAG), ("true", "dry-run/v9.9.9/1-1"),
                             ("true", "publish-rehearsal/1-1"), ("publish-rehearsal", "publish-rehearsal/1-1")):
            with self.subTest(dry_run=dry_run, tag=tag):
                _, log = self.run_step(dry_run, tag)
                self.assertIn("immutable-releases", log)

    def test_only_a_dry_run_stops_before_publication(self) -> None:
        script = ews.step_script(WORKFLOW.read_text(), "finalize-sdk-release", PUBLISH_STEP)
        before = script[:script.index("-F draft=false")]
        stop = before.rindex("exit 0")
        self.assertIn('if [ "$DRY_RUN" = true ]; then', before[before.rindex("if [", 0, stop) - 2:stop])

    def test_the_finalizer_itself_never_selects_the_rehearsal_mode(self) -> None:
        text = WORKFLOW.read_text()
        self.assertIn('"DRY_RUN": "true" if dry_run else "false",', text)
        self.assertNotIn("DRY_RUN: publish-rehearsal", text)
        self.assertNotIn("DRY_RUN=publish-rehearsal", text)


class TrustedCheckoutTest(unittest.TestCase):
    def test_finalizer_pins_controls_and_the_notes_renderer(self) -> None:
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is not installed")
        for path, job_name, step_name, ref in (
            (WORKFLOW, "finalize-sdk-release", "Check out trusted finalizer controls", "${{ github.sha }}"),
            (REHEARSAL, "rehearse-publication", "Check out main", "${{ github.sha }}"),
        ):
            with self.subTest(workflow=path.name):
                job = yaml.safe_load(path.read_text())["jobs"][job_name]
                self.assertIn("github.ref == 'refs/heads/main'", job["if"])
                checkouts = [step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@")]
                self.assertEqual(len(checkouts), 1)
                checkout = checkouts[0]
                self.assertEqual(checkout["name"], step_name)
                self.assertEqual(checkout["with"]["ref"], ref)
                self.assertIs(checkout["with"]["persist-credentials"], False)
        shell = ews.step_script(WORKFLOW.read_text(), "finalize-sdk-release", PUBLISH_STEP)
        self.assertIn('git show "$GITHUB_SHA:scripts/render_release_notes.py" > "$notes_renderer"', shell)
        self.assertEqual(shell.count('python3 -I "$notes_renderer"'), 2)


class PublishRehearsalWiringTest(unittest.TestCase):
    def test_runs_the_finalizer_step_twice_then_cleans_up(self) -> None:
        text = REHEARSAL.read_text()
        triggers = text.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertEqual(triggers.strip(), "workflow_dispatch:")
        self.assertEqual(text.count("if: github.ref == 'refs/heads/main'"), 1)
        self.assertIn("if: always() && github.ref == 'refs/heads/main'", text)
        self.assertIn("--workflow .github/workflows/sdk-release.yml", text)
        self.assertIn("--job finalize-sdk-release", text)
        self.assertIn(f'--step "{PUBLISH_STEP}"', text)
        pass1 = text.index('DRY_RUN: "true"')
        stale = text.index("- name: Leave a stale asset on the draft")
        pass2 = text.index("DRY_RUN: publish-rehearsal")
        clean = text.index("  clean-rehearsal:")
        self.assertLess(pass1, stale)
        self.assertLess(stale, pass2)
        self.assertLess(pass2, clean)
        self.assertEqual(text.count('bash --noprofile --norc -eo pipefail "$RUNNER_TEMP/publish-step.sh"'), 2)
        self.assertEqual(text.count("RELEASE_TAG: publish-rehearsal/${{ github.run_id }}-${{ github.run_attempt }}"), 2)
        self.assertNotIn("refs/tags/v", text)

    def test_no_other_workflow_runs_on_a_rehearsal_tag(self) -> None:
        for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
            if path == REHEARSAL:
                continue
            with self.subTest(workflow=path.name):
                for line in path.read_text().splitlines():
                    if line.strip().startswith("tags:"):
                        self.assertNotIn("publish-rehearsal", line)
                        self.assertNotIn("'**'", line)



class GpuReleaseStepGateTest(unittest.TestCase):
    """gpu-macos's release-tag steps keep the classifier gate and the authority exclusion."""

    STEPS = ("Record private-release trust controls",
             "Gate every release mutation on exact provenance readiness")

    @staticmethod
    def step_if(text: str, step: str) -> str:
        lines = text.splitlines()
        starts = [i for i, line in enumerate(lines) if line.strip() == f"- name: {step}"]
        if len(starts) != 1:
            raise AssertionError(f"{len(starts)} steps named {step!r}")
        condition = lines[starts[0] + 1].strip()
        if not condition.startswith("if: "):
            raise AssertionError(f"{step!r} has no if: on its next line")
        return condition

    def problems(self, text: str) -> list[str]:
        found = []
        for step in self.STEPS:
            condition = self.step_if(text, step)
            for clause in ("steps.classify.outputs.unaffected != 'true'",
                           "startsWith(github.ref, 'refs/tags/')",
                           "!startsWith(github.ref, 'refs/tags/authority/')"):
                if clause not in condition:
                    found.append(f"{step}: missing {clause}")
        return found

    def test_both_conditions_hold(self) -> None:
        text = (ROOT / ".github/workflows/gpu-macos.yml").read_text()
        self.assertEqual(self.problems(text), [])
        # Controls: dropping either clause is detected.
        for clause in ("steps.classify.outputs.unaffected != 'true' && ",
                       " && !startsWith(github.ref, 'refs/tags/authority/')"):
            with self.subTest(dropped=clause):
                broken = text.replace(clause, "")
                self.assertNotEqual(broken, text)
                self.assertNotEqual(self.problems(broken), [])



import sys as _sys

_sys.path.insert(0, str(ROOT / "scripts"))
import verify_release_attestation as vra  # noqa: E402


def attestation(tag: str, uri_tag: str, sha: str, repository: str = "Generous-Corp/vellum") -> dict:
    """The shape `gh release verify --format json` returns, as read on runs."""
    return {"attestation": {}, "verificationResult": {"statement": {
        "predicate": {"repository": repository, "tag": tag},
        "subject": [
            {"uri": f"pkg:github/{repository}@{uri_tag}", "digest": {"sha1": sha}},
            {"name": "SHA256SUMS", "digest": {"sha256": "0" * 64}},
        ],
    }}}


class ReleaseAttestationTest(unittest.TestCase):
    # Publish rehearsal run 42636906801: GitHub recorded the slashed tag
    # percent-encoded in the package URL, with the tag object as its digest.
    REHEARSAL_TAG = "publish-rehearsal/42636906801-1"
    REHEARSAL_SHA = "23a4d30025496795390cb11e4069eb3633fab73f"

    def problems(self, value, tag, sha):
        return vra.attestation_problems(value, repository="Generous-Corp/vellum", tag=tag, tag_object_sha=sha)

    def test_a_slashed_tag_matches_its_percent_encoded_package_url(self) -> None:
        value = attestation(self.REHEARSAL_TAG, "publish-rehearsal%2F42636906801-1", self.REHEARSAL_SHA)
        self.assertEqual(self.problems(value, self.REHEARSAL_TAG, self.REHEARSAL_SHA), [])
        self.assertEqual(vra.tag_purl("Generous-Corp/vellum", self.REHEARSAL_TAG),
                         "pkg:github/Generous-Corp/vellum@publish-rehearsal%2F42636906801-1")

    def test_a_release_tag_matches_its_plain_package_url(self) -> None:
        # v0.1.10's attestation named pkg:github/Generous-Corp/vellum@v0.1.10.
        sha = "1769dedfd5655adf7093d1445bccb3ec6d17455b"
        self.assertEqual(self.problems(attestation("v0.1.10", "v0.1.10", sha), "v0.1.10", sha), [])
        self.assertEqual(vra.tag_purl("Generous-Corp/vellum", "v0.1.10"), "pkg:github/Generous-Corp/vellum@v0.1.10")

    def test_a_wrong_tag_object_or_coordinates_is_refused(self) -> None:
        value = attestation(self.REHEARSAL_TAG, "publish-rehearsal%2F42636906801-1", self.REHEARSAL_SHA)
        self.assertEqual(self.problems(value, self.REHEARSAL_TAG, "f" * 40),
                         ["immutable release attestation tag object differs"])
        release = attestation("v0.1.10", "v0.1.10", "a" * 40)
        self.assertEqual(self.problems(release, "v0.1.10", "b" * 40),
                         ["immutable release attestation tag object differs"])
        # The raw, unencoded URL is not what GitHub writes; it never matches a slashed tag.
        raw = attestation(self.REHEARSAL_TAG, self.REHEARSAL_TAG, self.REHEARSAL_SHA)
        self.assertNotEqual(self.problems(raw, self.REHEARSAL_TAG, self.REHEARSAL_SHA), [])
        self.assertEqual(self.problems(release, "v0.1.11", "a" * 40),
                         ["immutable release attestation coordinates differ"])
        other_repo = attestation("v0.1.10", "v0.1.10", "a" * 40, repository="someone/vellum")
        self.assertEqual(self.problems(other_repo, "v0.1.10", "a" * 40),
                         ["immutable release attestation coordinates differ"])
        twice = attestation("v0.1.10", "v0.1.10", "a" * 40)
        twice["verificationResult"]["statement"]["subject"].append(
            {"uri": "pkg:github/Generous-Corp/vellum@v0.1.10", "digest": {"sha1": "a" * 40}})
        self.assertNotEqual(self.problems(twice, "v0.1.10", "a" * 40), [])
        for broken in (None, [], {"verificationResult": {}}, {"verificationResult": {"statement": {}}}):
            with self.subTest(value=broken):
                self.assertNotEqual(self.problems(broken, "v0.1.10", "a" * 40), [])
        self.assertNotEqual(self.problems(release, "v0.1.10", "short"), [])

    def test_the_finalizer_runs_this_check_on_its_attestation(self) -> None:
        script = ews.step_script(WORKFLOW.read_text(), "finalize-sdk-release", PUBLISH_STEP)
        call = script[script.index("python3 -I scripts/verify_release_attestation.py"):]
        call = call[:call.index("\n", call.index("--tag-object-sha"))]
        self.assertIn('--input "$RUNNER_TEMP/immutable-release-attestation.json"', call)
        self.assertIn('--repository "$GITHUB_REPOSITORY" --tag "$RELEASE_TAG"', call)
        self.assertIn('--tag-object-sha "$TAG_OBJECT_SHA"', call)
        self.assertLess(script.index('--format json > "$RUNNER_TEMP/immutable-release-attestation.json"'),
                        script.index("python3 -I scripts/verify_release_attestation.py"))
        self.assertLess(script.index("python3 -I scripts/verify_release_attestation.py"),
                        script.index("--require-published --require-immutable"))

    def test_the_command_line_exits_by_the_result(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.json"
            path.write_text(json.dumps(attestation(self.REHEARSAL_TAG, "publish-rehearsal%2F42636906801-1",
                                                   self.REHEARSAL_SHA)))
            base = ["--input", str(path), "--repository", "Generous-Corp/vellum", "--tag", self.REHEARSAL_TAG]
            self.assertEqual(vra.main(base + ["--tag-object-sha", self.REHEARSAL_SHA]), 0)
            self.assertEqual(vra.main(base + ["--tag-object-sha", "f" * 40]), 1)

    def test_sha256_tag_object_ids_remain_rejected_until_attestation_format_is_confirmed(self) -> None:
        sha = "a" * 64
        value = attestation("v0.1.10", "v0.1.10", sha)
        self.assertEqual(self.problems(value, "v0.1.10", sha),
                         ["the expected tag object is not a full SHA-1"])


if __name__ == "__main__":
    unittest.main()
