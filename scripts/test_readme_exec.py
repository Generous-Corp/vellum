#!/usr/bin/env python3
from __future__ import annotations
import contextlib, importlib.util, io, os, subprocess, tempfile, unittest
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
sys.path.insert(0, str(P.parent))
assert S and S.loader
r=importlib.util.module_from_spec(S); S.loader.exec_module(r)
class Tests(unittest.TestCase):
    def temp(self,text):
        path=Path(tempfile.mkdtemp())/"README.md"; path.write_text(text); return path
    def test_repository_readme(self):
        blocks=r.parse(r.QUICK_START)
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
    def test_readme_links_the_quick_start_and_holds_no_commands(self):
        readme=r.README.read_text(encoding="utf-8")
        self.assertEqual(r.parse(r.README),[])
        self.assertNotIn("```sh",readme)
        self.assertIn("](docs/getting-started.md)",readme)
    def test_lint_refuses_shell_blocks_in_the_readme(self):
        block="<!-- readme-exec: id=x profile=p -->\n```sh\ntrue\n```\n"
        readme=self.temp(block)
        original=r.README
        r.README=readme
        try:
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(r.main(["--lint"]),1)
        finally:
            r.README=original
        self.assertIn("belong in docs/getting-started.md",err.getvalue())
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(r.main(["--lint","--document",str(readme)]),0)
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
    def run_quick_start(self, *, releases, shell, verify_ok=True, lookup_ok=True, mktemp_ok=True,
                        gh_host="github.com", install_status=0):
        """Exercise the actual README block with stubbed release metadata and downloads."""
        block = next(b for b in r.parse(r.QUICK_START) if b["id"] == "release-install-create-run")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            marker = root / "installer-ran"
            calls = root / "gh-calls"
            (root / "releases.json").write_text(json.dumps(releases))
            self.stub(bin_dir / "gh", f"""#!{sys.executable}
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
releases = json.loads(Path("releases.json").read_text())
with Path("gh-calls").open("a") as log:
    log.write(" ".join(args) + "\\n")
if os.environ.get("GH_HOST") != "github.com":
    sys.exit("unexpected GitHub host")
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
        'gh installer-host-check && touch installer-ran && '
        'printf "%s\\\\n" "$VELLUM_RELEASE_BASE_URL" "$@" > installer-args && exit {install_status}\\n')
elif args[:2] == ["release", "verify-asset"]:
    sys.exit({0 if verify_ok else 1})
elif args == ["installer-host-check"]:
    sys.exit(0)
else:
    sys.exit(2)
""")
            self.stub_installed_launcher(root)
            if not mktemp_ok:
                self.stub(bin_dir / "mktemp", "#!/bin/sh\nexit 3\n")
            args = ["bash", "-euo", "pipefail"] if shell == "exec" else ["bash"]
            run = subprocess.run(
                [*args, "-c", self.install_recipe_command(block["command"])], cwd=root,
                env={**self.stub_env(root), "GH_HOST": gh_host,
                     "VELLUM_RELEASE_BASE_URL": "https://mirror.invalid"},
                capture_output=True, text=True,
            )
            if run.returncode == 0:
                self.assert_app_calls(root, gh_host, ["--json", "create", "run"])
            elif install_status:
                self.assert_app_calls(root, gh_host, [])
            installer_args = (root / "installer-args").read_text().splitlines() if marker.exists() else []
            return run, installer_args, calls.read_text()

    @staticmethod
    def install_recipe_command(recipe, *, convenience=True):
        success_path = "$HOME/.local/bin:$initial_path" if convenience else "$initial_path"
        return f"""initial_path=$PATH
initial_host=$GH_HOST
{recipe}
status=$?
test "$GH_HOST" = "$initial_host" || exit 8
expected_path=$initial_path
if [ "$status" -eq 0 ]; then expected_path="{success_path}"; fi
test "$PATH" = "$expected_path" || {{ echo "unexpected caller PATH: $PATH" >&2; exit 9; }}
exit "$status"
"""

    def stub_installed_launcher(self, root):
        launcher = root / ".local/bin/vellum"
        launcher.parent.mkdir(parents=True)
        self.stub(launcher, """#!/bin/sh
printf '%s %s\\n' "$GH_HOST" "$1" >> "$HOME/app-calls"
if [ "$1" = create ]; then mkdir -p "$4"; fi
""")

    def assert_app_calls(self, root, host, operations):
        calls = root / "app-calls"
        self.assertEqual(calls.read_text().splitlines() if calls.exists() else [],
                         [f"{host} {operation}" for operation in operations])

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

    def test_published_installer_url_precedence_offline(self):
        from published_release_fixture import tagged_blob
        installer = tagged_blob("scripts/install.sh")
        official = "https://github.com/Generous-Corp/vellum/releases/download"
        for flag, expected in ((official, official), (None, "https://mirror.invalid"),
                               ("https://other.invalid", "https://other.invalid")):
            with self.subTest(flag=flag), tempfile.TemporaryDirectory() as outer:
                # The fixture lives inside a test-owned outer directory, so the
                # out-of-fixture negative control can only touch the outer one.
                root = Path(outer).resolve() / "fixture"
                root.mkdir()
                bin_dir = root / "bin"
                bin_dir.mkdir()
                # No inherited PATH, credentials or executable download. Only
                # these commands can run; every write stays in this fixture.
                for name in ("dirname", "basename", "sed", "awk", "tr"):
                    (bin_dir / name).symlink_to(shutil.which(name))
                (bin_dir / "python3").symlink_to(sys.executable)
                command = (r.ROOT / "scripts/installer_fixture_command.py").read_text()
                for name in ("gh", "curl", "uname", "sw_vers", "mktemp", "rm", "sha256sum"):
                    self.stub(bin_dir / name, f"#!{sys.executable}\n" + command)
                script = root / "install.sh"
                script.write_bytes(installer)
                payload = root / "payload"
                payload.mkdir()
                core = b'import os\nfrom pathlib import Path\nPath(os.environ["HOME"], "core-ran").write_text("inert")\n'
                assets = {"install_core.py": core, "vellum-sdk-0.1.6-darwin-arm64.tar.gz": b"inert archive"}
                for name, data in assets.items():
                    (payload / name).write_bytes(data)
                (payload / "SHA256SUMS").write_text("".join(
                    f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in assets.items()))
                args = ["/bin/sh", str(script), "--version", "0.1.6"]
                if flag:
                    args += ["--release-base-url", flag]
                run = subprocess.run(args, cwd=root, capture_output=True, text=True, timeout=30,
                    env={"PATH": str(bin_dir), "HOME": str(root), "TMPDIR": str(root),
                         "GH_HOST": "github.com", "VELLUM_RELEASE_BASE_URL": "https://mirror.invalid",
                         "EXPECTED_BASE": expected})
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertEqual((root / "core-ran").read_text(), "inert")
                calls = [json.loads(line) for line in (root / "calls.jsonl").read_text().splitlines()]
                downloads = [c for c in calls if c[:3] == ["gh", "release", "download"]]
                curls = [c for c in calls if c[0] == "curl"]
                self.assertEqual(len(downloads), int(expected == official))
                self.assertEqual(len(curls), 0 if expected == official else 3)
                self.assertFalse((root / ".local").exists())
                # The download boundary rejects an unexpected host and any
                # write outside this temporary root, even for a known asset.
                for url, destination in (
                    ("https://unexpected.invalid/v0.1.6/SHA256SUMS", root / "rejected"),
                    (expected + "/v0.1.6/SHA256SUMS", root.parent / "outside-fixture-rejected"),
                ):
                    refused = subprocess.run([str(bin_dir / "curl"), "-q", "--proto", "=https,file",
                        "--proto-redir", "=https,file", "-fsSL", url, "-o", str(destination)],
                        env={"HOME": str(root), "EXPECTED_BASE": expected}, capture_output=True)
                    self.assertNotEqual(refused.returncode, 0)
                    self.assertFalse(destination.exists())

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
                                                  "--install-dir", mock.ANY,
                                                  "--release-base-url",
                                                  "https://github.com/Generous-Corp/vellum/releases/download"])
                self.assertTrue(installer_args[4].endswith("/.local"))
                self.assertIn("release download v2.0.0", calls)
                self.assertIn("release verify-asset v2.0.0", calls)

    def test_quick_start_pins_host_through_the_installer(self):
        run, installer_args, calls = self.run_quick_start(
            releases=[{"tagName": "v1.2.3"}], shell="interactive",
            gh_host="enterprise.example.invalid",
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertTrue(installer_args)
        self.assertEqual([line.split()[0] for line in calls.splitlines()],
                         ["release", "api", "release", "release", "installer-host-check"])

    def test_quick_start_leaves_caller_unchanged_when_install_fails(self):
        run, installer_args, _ = self.run_quick_start(
            releases=[{"tagName": "v1.2.3"}], shell="interactive",
            gh_host="enterprise.example.invalid", install_status=5,
        )
        self.assertEqual(run.returncode, 5, run.stderr)
        self.assertTrue(installer_args)

    @staticmethod
    def guide_install_recipes():
        guide = (r.ROOT / "docs/cli/install-artifact.md").read_text(encoding="utf-8")
        tagged = guide.split("## Tagged-release installation", 1)[1]
        recipes = re.findall(r"^```sh\n(.*?)^```", tagged, re.MULTILINE | re.DOTALL)
        return recipes[:2]

    def test_convenience_recipes_launch_from_the_verified_install_prefix(self):
        readme = next(b["command"] for b in r.parse(r.QUICK_START)
                      if b["id"] == "release-install-create-run")
        for recipe in (readme, self.guide_install_recipes()[0]):
            for prefix in (None, "", "custom SDK", "rel/custom SDK"):
                for shell in (["/bin/sh"], ["bash", "-euo", "pipefail"]):
                    with self.subTest(recipe=recipe, prefix=prefix, shell=shell), tempfile.TemporaryDirectory() as directory:
                        root = Path(directory)
                        selected = root / (prefix or ".local")
                        (root / "bin").mkdir()
                        stale = root / ".local/bin/vellum"
                        stale.parent.mkdir(parents=True)
                        self.stub(stale, "#!/bin/sh\nexit 41\n")
                        self.stub(root / "launcher", """#!/bin/sh
printf '%s\\n' "$0" >> "$HOME/launched"
if [ "$1" = create ]; then mkdir -p "$4"; fi
""")
                        (root / "installer").write_text("""test -f "$HOME/verified" || exit 42
printf '%s\\n' "$@" > "$HOME/installer-args"
prefix=${VELLUM_INSTALL_DIR:-$HOME/.local}
while [ "$#" -gt 0 ]; do
  case "$1" in
    --install-dir) prefix=$2; shift 2 ;;
    *) shift ;;
  esac
done
mkdir -p "$prefix/bin" && cp "$HOME/launcher" "$prefix/bin/vellum"
""")
                        self.stub(root / "bin/gh", f"""#!{sys.executable}
import json
import os
from pathlib import Path
import shutil
import sys
root = Path(os.environ["HOME"])
args = sys.argv[1:]
if args[:2] == ["release", "list"]:
    print(json.dumps([{{"tagName": "v0.1.6"}}]))
elif args[0] == "api":
    print(json.dumps({{"immutable": True, "assets": [{{"name": name, "state": "uploaded"}}
          for name in ("install.sh", "install_core.py", "SHA256SUMS", "vellum-sdk-0.1.6-darwin-arm64.tar.gz")]}}))
elif args[:2] == ["release", "download"]:
    shutil.copyfile(root / "installer", Path(args[args.index("--dir") + 1]) / "install.sh")
elif args[:2] == ["release", "verify-asset"]:
    (root / "verified").touch()
else:
    sys.exit(43)
""")
                        env = self.stub_env(root)
                        if prefix is not None:
                            env["VELLUM_INSTALL_DIR"] = (prefix if prefix.startswith("rel/") else str(selected)) if prefix else ""
                        run = subprocess.run([*shell, "-c", recipe], cwd=root, env=env,
                                             capture_output=True, text=True, timeout=20)
                        self.assertEqual(run.returncode, 0, run.stderr)
                        args = (root / "installer-args").read_text().splitlines()
                        self.assertIn("--install-dir", args)
                        self.assertEqual(Path(args[args.index("--install-dir") + 1]).resolve(), selected.resolve())
                        self.assertTrue(Path(args[args.index("--install-dir") + 1]).is_absolute())
                        launched = (root / "launched").read_text().splitlines()
                        self.assertEqual(len(launched), 3 if recipe == readme else 2)
                        self.assertEqual({str(Path(item).resolve()) for item in launched}, {str((selected / "bin/vellum").resolve())})

    def test_guide_install_recipes_stop_at_failed_mktemp(self):
        recipes = self.guide_install_recipes()
        self.assertEqual(len(recipes), 2)
        for index, recipe in enumerate(recipes):
            with self.subTest(recipe=index), tempfile.TemporaryDirectory() as directory:
                trace = """
mktemp() { return 3; }
gh() { echo gh; return 7; }
cd() { echo cd; return 7; }
awk() { echo awk; return 7; }
cat() { echo cat; return 7; }
shasum() { echo shasum; return 7; }
sh() { echo sh; return 7; }
vellum() { echo vellum; return 7; }
"""
                run = subprocess.run(
                    ["/bin/sh", "-c", trace + recipe], cwd=directory,
                    capture_output=True, text=True, timeout=20,
                )
                self.assertEqual(run.stdout, "")
                self.assertEqual(run.returncode, 3, run.stderr)
                self.assertEqual(list(Path(directory).iterdir()), [])

    def test_guide_installer_inherits_only_the_scoped_official_host(self):
        for index, recipe in enumerate(self.guide_install_recipes()):
            for verify_status in (0, 6):
                with self.subTest(recipe=index, verify_status=verify_status):
                    self.check_guide_installer_host(recipe, verify_status, convenience=index == 0)

    def test_convenience_guide_leaves_caller_unchanged_when_install_fails(self):
        self.check_guide_installer_host(self.guide_install_recipes()[0], 0,
                                        convenience=True, install_status=5)

    def test_cautious_guide_rejects_duplicate_and_wrong_bootstrap_checksums(self):
        recipe = self.guide_install_recipes()[1]
        for manifest_case in ("duplicate", "wrong digest"):
            with self.subTest(manifest=manifest_case):
                self.check_guide_installer_host(recipe, 0, manifest_case=manifest_case)

    def check_guide_installer_host(self, recipe, verify_status, *, convenience=False,
                                   manifest_case="valid", install_status=0):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "bin").mkdir()
            installer = (
                'gh installer-host-check && printf "%s\\n" "$@" > "$HOME/installer-args" '
                f'&& exit {install_status}\n'
            ).encode()
            core = b"installer core fixture\n"
            (root / "install.sh").write_bytes(installer)
            (root / "install_core.py").write_bytes(core)
            installer_row = f"{hashlib.sha256(installer).hexdigest()}  install.sh\n"
            manifest = installer_row + f"{hashlib.sha256(core).hexdigest()}  install_core.py\n"
            if manifest_case == "duplicate":
                manifest += installer_row
            elif manifest_case == "wrong digest":
                manifest = manifest.replace(hashlib.sha256(installer).hexdigest(), "0" * 64)
            (root / "SHA256SUMS").write_text(manifest)
            self.stub(root / "bin/gh", f"""#!/bin/sh
[ "$GH_HOST" = github.com ] || exit 7
if [ "$1" = installer-host-check ]; then
    exit 0
fi
case "$2" in
    download)
        while [ "$1" != --dir ]; do shift; done
        cp "$HOME/install.sh" "$HOME/install_core.py" "$HOME/SHA256SUMS" "$2"
        ;;
    verify-asset) exit {verify_status} ;;
    *) exit 7 ;;
esac
""")
            self.stub_installed_launcher(root)
            command = self.install_recipe_command(recipe, convenience=convenience)
            run = subprocess.run(
                ["/bin/sh", "-c", command], cwd=root,
                env={**self.stub_env(root), "GH_HOST": "enterprise.example.invalid",
                     "VELLUM_RELEASE_BASE_URL": "https://mirror.invalid"},
                capture_output=True, text=True, timeout=20,
            )
            expected_status = (verify_status or install_status) if manifest_case == "valid" else 1
            self.assertEqual(run.returncode, expected_status, run.stderr)
            operations = ["create", "run"] if convenience and expected_status == 0 else []
            self.assert_app_calls(root, "enterprise.example.invalid", operations)
            installer_args = root / "installer-args"
            if verify_status or manifest_case != "valid":
                self.assertFalse(installer_args.exists())
            else:
                self.assertEqual(installer_args.read_text().splitlines(), [
                    "--version", "0.1.6",
                    "--install-dir", str(root / ".local"),
                    "--release-base-url",
                    "https://github.com/Generous-Corp/vellum/releases/download",
                ])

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
        blocks = r.parse(r.QUICK_START)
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
            shutil.copy2(r.ROOT / "scripts/release_download.py", root / "scripts")
            lock = json.loads((r.ROOT / "provenance/third-party-lock.json").read_text())
            artifact = lock["runtime_toolchain_dependencies"]["renderer"]["artifact"]
            artifact["sha256"] = hashlib.sha256(b"renderer fixture").hexdigest()
            (root / "provenance/third-party-lock.json").write_text(json.dumps(lock))
            self.stub(root / "bin/curl", f"""#!{sys.executable}
from pathlib import Path
import shutil
import sys

args = sys.argv[1:]
output = Path(args[args.index("--output") + 1])
print(200)
assert Path.cwd() in output.resolve().parents
assert {artifact["url"]!r} in args
shutil.copyfile("archive-fixture", output)
Path("downloaded").write_text(str(output.stat().st_ino))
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
            archive = Path(consumed.read_text()) if consumed.exists() else root / "missing"
            mode = stat.S_IMODE(archive.parent.stat().st_mode) if archive.parent.exists() else None
            same_archive = consumed.exists() and archive.stat().st_ino == int(downloaded.read_text())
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
                self.assertIn("SHA-256 mismatch", run.stderr)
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
