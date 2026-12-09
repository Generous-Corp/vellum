#!/usr/bin/env python3
from __future__ import annotations
import importlib.util, os, subprocess, tempfile, unittest
import hashlib
import json
import re
import shlex
import shutil
import stat
import sys
from pathlib import Path
from unittest import mock
P=Path(__file__).with_name("readme_exec.py"); S=importlib.util.spec_from_file_location("r",P)
assert S and S.loader
r=importlib.util.module_from_spec(S); S.loader.exec_module(r)
class Tests(unittest.TestCase):
    def temp(self,text):
        path=Path(tempfile.mkdtemp())/"README.md"; path.write_text(text); return path
    def test_repository_readme(self):
        blocks=r.parse(r.README)
        self.assertEqual([b["id"] for b in blocks if b.get("profile")=="clean-release"],
                         ["release-prerequisites","release-install-create-run"])
        workflow=(r.ROOT/".github/workflows/readme-quick-start.yml").read_text()
        self.assertIn("  attestations: read\n",workflow)
        self.assertIn("  contents: read\n",workflow)
        self.assertIn(
            "if: (github.event_name == 'pull_request' || github.event_name == 'merge_group') && "
            "steps.classify.outputs.unaffected != 'true'\n"
            "        run: |\n"
            "          python3 scripts/test_readme_exec.py\n"
            "          python3 scripts/readme_exec.py --lint",
            workflow,
        )
        trusted_expression = (
            "github.event_name != 'pull_request' && "
            "github.event_name != 'merge_group' && "
            "github.ref == 'refs/heads/main'"
        )
        self.assertEqual(workflow.count(trusted_expression), 2)
        secret_position = workflow.index(
            "secrets.VELLUM_CANONICAL_READ_TOKEN || github.token"
        )
        self.assertLess(workflow.index(trusted_expression), secret_position)
        pull_request_step = workflow[
            workflow.index("Validate the README release contract without credentials"):
            workflow.index("Refuse authenticated execution outside trusted main")
        ]
        self.assertNotIn("VELLUM_CANONICAL_READ_TOKEN", pull_request_step)
    def test_unclassified_fails_closed(self):
        with self.assertRaisesRegex(r.Error,"every sh"):
            r.parse(self.temp("```sh\ntrue\n```\n"))
    def test_non_adjacent_marker_fails_closed(self):
        with self.assertRaisesRegex(r.Error,"every sh"):
            r.parse(self.temp("<!-- readme-exec: id=x manual=requires-user-supplied-export -->\ntext\n```sh\ntrue\n```\n"))
    def test_profile_xor_manual(self):
        with self.assertRaisesRegex(r.Error,"exactly one"):
            r.parse(self.temp("<!-- readme-exec: id=x profile=p manual=requires-user-supplied-export -->\n```sh\ntrue\n```\n"))
    def test_arbitrary_manual_reason_fails_closed(self):
        with self.assertRaisesRegex(r.Error,"unknown manual reason"):
            r.parse(self.temp("<!-- readme-exec: id=x manual=whatever -->\n```sh\ntrue\n```\n"))
    def test_auth_required(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ,{"GH_TOKEN":"","GITHUB_TOKEN":""}):
            with self.assertRaisesRegex(r.Error,"requires"):
                r.execute([{"id":"x","profile":"p","language":"sh","command":"true"}],"p",Path(d))
    def test_evidence_and_failure(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ,{"GH_TOKEN":"x"}):
            path=Path(d); code=r.execute([{"id":"x","profile":"p","language":"sh",
                "command":"printf output; exit 7"}],"p",path)
            self.assertEqual(code,1)
            self.assertIn("output",(path/"transcript.log").read_text())
            self.assertIn('"exitCode": 7',(path/"timings.json").read_text())
            self.assertTrue((path/"environment.json").is_file())
    def test_manual_annotations_are_retained(self):
        blocks=[
            {"id":"x","profile":"p","language":"sh","command":"true"},
            {"id":"y","manual":"requires-user-supplied-export",
             "language":"sh","command":"false"},
        ]
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ,{"GH_TOKEN":"x"}):
            path=Path(d)
            self.assertEqual(r.execute(blocks,"p",path),0)
            evidence=(path/"timings.json").read_text()
            self.assertIn('"manualBlockCount": 1',evidence)
            self.assertIn('"requires-user-supplied-export"',evidence)
    def run_quick_start(self, *, releases, shell, verify_ok=True, lookup_ok=True, mktemp_ok=True):
        """Exercise the actual README block with stubbed release metadata and downloads."""
        block = next(b for b in r.parse(r.README) if b["id"] == "release-install-create-run")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            marker = root / "installer-ran"
            calls = root / "gh-calls"
            (root / "releases.json").write_text(json.dumps(releases))
            self.stub(bin_dir / "gh", f"""#!{sys.executable}
import json
from pathlib import Path
import sys

args = sys.argv[1:]
releases = json.loads(Path("releases.json").read_text())
with Path("gh-calls").open("a") as log:
    log.write(" ".join(args) + "\\n")
if args[:2] == ["release", "list"]:
    if not {lookup_ok!r}:
        print("v1.2.3" if "--jq" in args else json.dumps([{{"tagName": "v1.2.3"}}]))
        sys.exit(2)
    if "--exclude-drafts" in args:
        releases = [item for item in releases if not item.get("isDraft")]
    if "--exclude-pre-releases" in args:
        releases = [item for item in releases if not item.get("isPrerelease")]
    limit = int(args[args.index("--limit") + 1])
    tags = [{{"tagName": item["tagName"]}} for item in releases[:limit]]
    if "--jq" in args:
        assert args[args.index("--jq") + 1] == ".[0].tagName"
        print(tags[0]["tagName"] if tags else "")
    else:
        print(json.dumps(tags))
elif args[0] == "api":
    assert args[1:3] == ["--hostname", "github.com"]
    tag = args[3].removeprefix("repos/Generous-Corp/vellum/releases/tags/")
    release = next(item for item in releases if item["tagName"] == tag)
    names = release.get("assetNames", ["install.sh", "install_core.py", "SHA256SUMS",
                                       f"vellum-sdk-{{tag[1:]}}-darwin-arm64.tar.gz"])
    print(json.dumps({{"immutable": release.get("immutable", True),
                      "assets": [{{"name": name, "state": "uploaded"}} for name in names]}}))
    sys.exit(release.get("metadataExit", 0))
elif args[:2] == ["release", "download"]:
    directory = Path(args[args.index("--dir") + 1])
    (directory / "install.sh").write_text(
        'touch installer-ran\\nprintf "%s\\\\n" "$VELLUM_RELEASE_BASE_URL" "$@" > installer-args\\n')
elif args[:2] == ["release", "verify-asset"]:
    sys.exit({0 if verify_ok else 1})
else:
    sys.exit(2)
""")
            self.stub(bin_dir / "vellum",
                      '#!/bin/sh\n[ "$1" = create ] && mkdir -p "$4"\nexit 0\n')
            if not mktemp_ok:
                self.stub(bin_dir / "mktemp", "#!/bin/sh\nexit 3\n")
            args = ["bash", "-euo", "pipefail"] if shell == "exec" else ["bash"]
            run = subprocess.run(
                [*args, "-c", block["command"]], cwd=root,
                env={**self.stub_env(root), "VELLUM_RELEASE_BASE_URL": "https://mirror.invalid"},
                capture_output=True, text=True,
            )
            installer_args = (root / "installer-args").read_text().splitlines() if marker.exists() else []
            return run, installer_args, calls.read_text()

    @staticmethod
    def stub(path, content):
        path.write_text(content)
        path.chmod(0o755)

    @staticmethod
    def stub_env(root):
        return {
            "PATH": f"{root / 'bin'}:{Path(sys.executable).parent}:/usr/bin:/bin",
            "HOME": str(root),
            "TMPDIR": str(root),
        }

    def test_figma_walkthrough_leaves_an_existing_project_untouched(self):
        guide = (r.ROOT / "docs/app-project.md").read_text(encoding="utf-8")
        walkthrough = guide.split("```sh\n", 1)[1].split("\n```", 1)[0]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            artifact = root / "myapp/artifacts/smoke.png"
            artifact.parent.mkdir(parents=True)
            artifact.write_bytes(b"previous capture")
            bin_dir = root / "bin"
            bin_dir.mkdir()
            cli = shlex.join([sys.executable, "-B", str(r.ROOT / "cli/vellum_cli.py"), "--json"])
            self.stub(bin_dir / "vellum", f"""#!/bin/sh
if [ "$1" = create ]; then
    exec {cli} "$@"
fi
printf '%s\n' "$1" >> "$HOME/walkthrough-calls"
""")

            run = subprocess.run(
                ["/bin/sh", "-c", walkthrough + '\nstatus=$?\npwd\nexit "$status"'],
                cwd=root, env=self.stub_env(root), text=True, capture_output=True, timeout=20,
            )
            response, working_directory = run.stdout.splitlines()
            self.assertEqual(json.loads(response)["status"], "destination_not_empty")
            calls = root / "walkthrough-calls"
            self.assertEqual(calls.read_text().splitlines() if calls.exists() else [], [])
            self.assertNotEqual(run.returncode, 0)
            self.assertEqual(working_directory, str(root))
            self.assertEqual(artifact.read_bytes(), b"previous capture")

    def test_quick_start_installs_after_verification(self):
        releases = [
            {"tagName": "v3.0.0", "isDraft": True},
            {"tagName": "v2.2.0", "isPrerelease": True},
            {"tagName": "v2.1.0-rc.1", "isPrerelease": True},
            {"tagName": "v2.0.0", "isLatest": False},
            {"tagName": "v1.9.0", "isLatest": True},
        ]
        for shell in ("exec", "interactive"):
            with self.subTest(shell=shell):
                run, installer_args, calls = self.run_quick_start(releases=releases, shell=shell)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertEqual(installer_args, ["https://mirror.invalid", "--version", "2.0.0",
                                                  "--release-base-url",
                                                  "https://github.com/Generous-Corp/vellum/releases/download"])
                self.assertIn("release download v2.0.0", calls)
                self.assertIn("release verify-asset v2.0.0", calls)

    def test_quick_start_skips_newer_stable_non_sdk_releases(self):
        releases = [
            {"tagName": "v4.0.0", "isDraft": True},
            {"tagName": "v3.0.0", "isPrerelease": True},
            {"tagName": "authority/v2.1.0"},
            {"tagName": "publish-rehearsal/v2.1.0"},
            {"tagName": "v2.1.0", "assetNames": []},
            {"tagName": "v2.0.1", "immutable": False},
            {"tagName": "v2.0.0", "isLatest": False},
            {"tagName": "v1.9.0", "isLatest": True},
        ]
        for shell in ("exec", "interactive"):
            with self.subTest(shell=shell):
                run, ran, calls = self.run_quick_start(releases=releases, shell=shell)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertTrue(ran)
                release_calls = [call for call in calls.splitlines()[1:] if call.startswith("release ")]
                self.assertEqual([call.split()[:3] for call in release_calls], [
                    ["release", "download", "v2.0.0"],
                    ["release", "verify-asset", "v2.0.0"],
                ])
                self.assertIn("/releases/tags/v2.1.0", calls)
                self.assertIn("/releases/tags/v2.0.0", calls)

    def test_quick_start_refuses_failed_asset_metadata(self):
        releases = [{"tagName": "v2.1.0", "metadataExit": 1}, {"tagName": "v2.0.0"}]
        for shell in ("exec", "interactive"):
            with self.subTest(shell=shell):
                run, ran, calls = self.run_quick_start(releases=releases, shell=shell)
                self.assertNotEqual(run.returncode, 0)
                self.assertFalse(ran)
                self.assertIn("/releases/tags/v2.1.0", calls)
                self.assertNotIn("v2.0.0", calls)
                self.assertNotIn("release download", calls)

    def test_quick_start_bounds_the_release_search(self):
        releases = [{"tagName": f"authority/v2.0.{patch}"} for patch in range(100)]
        releases.append({"tagName": "v1.2.3"})
        run, ran, calls = self.run_quick_start(releases=releases, shell="interactive")
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("No stable Vellum SDK tag found", run.stderr)
        self.assertFalse(ran)
        self.assertNotIn("release download", calls)

    def test_failed_verification_never_runs_the_installer(self):
        for shell in ("exec", "interactive"):
            with self.subTest(shell=shell):
                run, ran, calls = self.run_quick_start(
                    releases=[{"tagName": "v1.2.3"}], verify_ok=False, shell=shell,
                )
                self.assertNotEqual(run.returncode, 0)
                self.assertFalse(ran)
                self.assertIn("release verify-asset v1.2.3", calls)

    def test_missing_tag_downloads_nothing(self):
        for shell in ("exec", "interactive"):
            for options in (
                {"releases": []},
                {"releases": [{"tagName": "v1.2.3-rc.1"}]},
                {"releases": [{"tagName": "not-a-version"}]},
                {"releases": [{"tagName": "authority/v1.2.3"},
                              {"tagName": "publish-rehearsal/v1.2.3"}]},
                {"releases": [{"tagName": "v1.2.3", "isDraft": True},
                              {"tagName": "v1.2.2", "isPrerelease": True}]},
                {"releases": [{"tagName": "v1.2.3"}], "lookup_ok": False},
                {"releases": [{"tagName": "v1.2.3"}], "mktemp_ok": False},
            ):
                with self.subTest(shell=shell, options=options):
                    run, ran, calls = self.run_quick_start(shell=shell, **options)
                    self.assertNotEqual(run.returncode, 0)
                    self.assertFalse(ran)
                    self.assertNotIn("release download", calls)

    @staticmethod
    def source_recipes():
        blocks = r.parse(r.README)
        yield "README configure", next(b["command"] for b in blocks if b["id"] == "source-sdk-build")
        for path in ("docs/build-from-source.md", "docs/cli/install-artifact.md"):
            document = (r.ROOT / path).read_text()
            for block in re.findall(r"^```sh\n(.*?)^```", document, re.MULTILINE | re.DOTALL):
                if "cmake -S" in block:
                    yield f"{path} configure", block
                if "scripts/build_sdk_artifact.py" in block and "--skia-archive" in block:
                    yield f"{path} artifact", block.replace("<version>", "1.2.3")

    def run_source_recipe(self, command, *, archive_bytes):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for relative in ("bin", "provenance", "scripts"):
                (root / relative).mkdir()
            (root / "archive-fixture").write_bytes(archive_bytes)
            shutil.copy2(r.ROOT / "scripts/fetch_pinned_renderer.py", root / "scripts")
            lock = json.loads((r.ROOT / "provenance/third-party-lock.json").read_text())
            artifact = lock["runtime_toolchain_dependencies"]["renderer"]["artifact"]
            artifact["sha256"] = hashlib.sha256(b"renderer fixture").hexdigest()
            (root / "provenance/third-party-lock.json").write_text(json.dumps(lock))
            self.stub(root / "bin/curl", f"""#!{sys.executable}
from pathlib import Path
import shutil
import sys

args = sys.argv[1:]
output = Path(args[args.index("-o") + 1])
assert Path.cwd() in output.resolve().parents
assert {artifact["url"]!r} in args
shutil.copyfile("archive-fixture", output)
Path("downloaded").write_text(str(output))
""")
            consumer = f"""#!{sys.executable}
from pathlib import Path
import sys

args = sys.argv[1:]
if args[0] == "--build":
    sys.exit(0)
candidate = Path(args[args.index("--skia-archive") + 1] if "--skia-archive" in args
                 else next(arg.split("=", 1)[1] for arg in args
                           if arg.startswith("-DVELLUM_SKIA_ARCHIVE=")))
Path("consumed").write_text(str(candidate))
"""
            self.stub(root / "bin/cmake", consumer)
            self.stub(root / "scripts/build_sdk_artifact.py", consumer)
            self.stub(root / "bin/ctest", "#!/bin/sh\nexit 0\n")
            self.stub(root / "scripts/verify_sdk_artifact.py", "# no live artifact in this test\n")
            self.stub(root / "scripts/install.sh", "#!/bin/sh\nexit 0\n")
            run = subprocess.run(
                ["bash", "-c", command], cwd=root, env=self.stub_env(root),
                capture_output=True, text=True,
            )
            downloaded, consumed = root / "downloaded", root / "consumed"
            if not downloaded.exists():
                return run, consumed.exists(), None, None
            archive = Path(downloaded.read_text())
            mode = stat.S_IMODE(archive.parent.stat().st_mode) if archive.parent.exists() else None
            same_archive = consumed.exists() and Path(consumed.read_text()) == archive
            return run, consumed.exists(), mode, same_archive

    def test_renderer_recipes_gate_each_consumer_on_the_archive_digest(self):
        recipes = dict(self.source_recipes())
        self.assertEqual(set(recipes), {
            "README configure",
            "docs/build-from-source.md configure",
            "docs/build-from-source.md artifact",
            "docs/cli/install-artifact.md artifact",
        })
        for name, command in recipes.items():
            with self.subTest(recipe=name):
                run, consumed, _, _ = self.run_source_recipe(command, archive_bytes=b"wrong bytes")
                self.assertIn("pinned Skia/Dawn archive digest mismatch", run.stderr)
                self.assertNotEqual(run.returncode, 0)
                self.assertFalse(consumed)

    def test_renderer_recipes_use_the_verified_archive_in_a_private_directory(self):
        for name, command in self.source_recipes():
            with self.subTest(recipe=name):
                run, consumed, mode, same_archive = self.run_source_recipe(
                    command, archive_bytes=b"renderer fixture",
                )
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertTrue(consumed)
                self.assertEqual(mode, 0o700)
                self.assertTrue(same_archive)


if __name__ == "__main__":
    unittest.main(verbosity=2)
