#!/usr/bin/env python3
"""Negative controls and reproducibility checks for the sterile job bundle."""

from __future__ import annotations

import importlib.util
import gzip
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock


SCRIPT_DIR = Path(__file__).resolve().parent


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bundle = load("build_sterile_acceptance_bundle", SCRIPT_DIR / "build_sterile_acceptance_bundle.py")
validator = load("validate_installed_sdk", SCRIPT_DIR / "validate_installed_sdk.py")


class SterileAcceptanceBundleTest(unittest.TestCase):
    def _git_source_repo(self, root: Path, script: str | None = None) -> tuple[Path, str]:
        repo = root / "source"
        repo.mkdir()
        for relative in bundle.bundle_input_paths():
            path = repo / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(relative.encode("utf-8"))
        declaration = repo / "scripts/build_sterile_acceptance_bundle.py"
        declaration.parent.mkdir(parents=True, exist_ok=True)
        declaration.write_text(
            script or Path(bundle.__file__).read_text(encoding="utf-8"), encoding="utf-8"
        )
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
        subprocess.run(["git", "add", "."], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-qm", "source"], cwd=repo, check=True)
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=repo, check=True,
            capture_output=True, text=True,
        ).stdout.strip()
        return repo, commit

    def test_bundled_python_support_carries_its_sibling_imports(self) -> None:
        import ast
        root = SCRIPT_DIR.parent
        bundled = set(bundle.SUPPORT_FILES)
        missing = []
        for relative in sorted(bundled):
            if not relative.endswith(".py"):
                continue
            path = root / relative
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                names = []
                if isinstance(node, ast.Import):
                    names = [alias.name.split(".")[0] for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    names = [node.module.split(".")[0]]
                for name in names:
                    sibling = path.parent / f"{name}.py"
                    if sibling.is_file():
                        relative_sibling = sibling.relative_to(root).as_posix()
                        if relative_sibling not in bundled:
                            missing.append(f"{relative} imports {relative_sibling}")
        self.assertEqual(missing, [])

    def test_bundle_is_reproducible_and_source_free(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = root / "first.tar.gz"
            second = root / "second.tar.gz"
            one = bundle.build(first)
            two = bundle.build(second)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            self.assertEqual(one["sha256"], two["sha256"])
            with tarfile.open(first) as archive:
                names = set(archive.getnames())
            self.assertIn(
                "vellum-sterile-acceptance/validate_installed_sdk.py", names
            )
            self.assertIn(
                "vellum-sterile-acceptance/verify_release_tag_ruleset.py", names
            )
            self.assertIn(
                "vellum-sterile-acceptance/collect_release_tag_rulesets.py", names
            )
            self.assertIn(
                "vellum-sterile-acceptance/sterile-support/"
                "fixtures/authoring-phase3/scenarios/phase3.json",
                names,
            )
            self.assertIn(
                "vellum-sterile-acceptance/sterile-support/"
                "web/tests/run_text_semantics_browser.py",
                names,
            )
            self.assertNotIn(
                "vellum-sterile-acceptance/scripts/build_sdk_artifact.py", names
            )
            self.assertFalse(any("/.git/" in name for name in names))

    def test_bundled_android_helper_finds_its_app_without_a_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            packed = root / "bundle.tar.gz"
            bundle.build(packed)
            with tarfile.open(packed) as archive:
                archive.extractall(root, filter="data")
            installed = root / "vellum-sterile-acceptance"
            program = (
                "from sdk_installed_consumer import android_consumer_tools;"
                "print(android_consumer_tools().CONSUMER)"
            )
            result = subprocess.run([sys.executable, "-B", "-c", program], cwd=installed,
                                    text=True, capture_output=True, check=True)
            app = Path(result.stdout.strip())
            self.assertEqual(app, installed / "sterile-support/tools/mirror/consumer/android-installed")
            expected = {path.relative_to(SCRIPT_DIR.parent / "tools/mirror/consumer/android-installed")
                        for path in (SCRIPT_DIR.parent / "tools/mirror/consumer/android-installed").rglob("*")
                        if path.is_file() and path.suffix in {".xml", ".txt", ".java", ".cpp", ".hpp"}}
            self.assertEqual({path.relative_to(app) for path in app.rglob("*") if path.is_file()}, expected)

    def test_two_builds_of_one_tree_are_the_same_bundle(self) -> None:
        # The GPU proof and the finalizer each run build(); same tree, same bytes.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            bundle.build(root / "gpu.tar.gz")
            bundle.build(root / "trusted.tar.gz")
            self.assertEqual((root / "gpu.tar.gz").read_bytes(), (root / "trusted.tar.gz").read_bytes())
            self.assertEqual(bundle.compare(root / "gpu.tar.gz", root / "trusted.tar.gz"), [])
            # The header is fixed: no name, mtime 0, XFL 2 (level 9), OS unknown.
            self.assertEqual((root / "gpu.tar.gz").read_bytes()[:10],
                             b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x02\xff")

    def test_compare_ignores_gzip_bytes_but_not_content(self) -> None:
        # Finalizer run 43302131142: the two runners' bundles differed at the
        # gzip header's XFL byte. Content identity must survive that, and a
        # single changed file must still fail.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            built = root / "built.tar.gz"
            bundle.build(built)
            tar = bundle.tar_stream(built)
            other_level = root / "other-level.tar.gz"
            other_level.write_bytes(gzip.compress(tar, compresslevel=6, mtime=0))
            self.assertNotEqual(other_level.read_bytes(), built.read_bytes())
            self.assertEqual(bundle.compare(built, other_level), [])
            with tarfile.open(built) as archive:
                members = [(m, archive.extractfile(m).read() if m.isfile() else None)
                           for m in archive.getmembers()]
            changed = io.BytesIO()
            with tarfile.open(fileobj=changed, mode="w", format=tarfile.PAX_FORMAT) as archive:
                edited = False
                for member, data in members:
                    if data is not None and not edited and member.name.endswith(".py"):
                        data = data + b"\n# changed\n"
                        member.size = len(data)
                        edited = True
                    archive.addfile(member, io.BytesIO(data) if data is not None else None)
            self.assertTrue(edited)
            tampered = root / "tampered.tar.gz"
            bundle.write_gzip(changed.getvalue(), tampered)
            problems = bundle.compare(built, tampered)
            self.assertEqual(len(problems), 1)
            self.assertIn("hold different tar streams", problems[0])

    def test_the_finalizer_compares_tar_streams(self) -> None:
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/sdk-release.yml").read_text()
        self.assertIn("python3 -I scripts/build_sterile_acceptance_bundle.py --compare", workflow)
        self.assertNotIn('cmp "$RUNNER_TEMP/trusted-sterile-acceptance.tar.gz"', workflow)

    def test_release_workflow_exports_source_commit_for_sterile_rebuild(self) -> None:
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/sdk-release.yml").read_text()
        job = workflow[workflow.index("  validate-sdk-artifacts:"):]
        steps = job[job.index("    steps:"):]
        self.assertIn("      RELEASE_TAG: ${{ github.event.workflow_run.head_branch }}", job[:job.index("    steps:")])
        self.assertIn("      SOURCE_COMMIT: ${{ github.event.workflow_run.head_sha }}", job[:job.index("    steps:")])
        rebuild = steps[steps.index("      - name: Rebuild trusted controls") :]
        self.assertIn('python3 -I "$bundle_source/scripts/build_sterile_acceptance_bundle.py"', rebuild)
        self.assertIn('--output "$RUNNER_TEMP/trusted-sterile-acceptance.tar.gz"', rebuild)

    # -- a tagged release while main moves on: the workflow's own lines, run on a small repository ----------

    def _release_repo(self, root: Path) -> tuple[Path, str]:
        """(repository, tagged commit): afterwards main changed the bundle and both renderer documents."""
        repo, _ = self._git_source_repo(root)
        workflow = repo / ".github/workflows/sdk-release.yml"
        workflow.parent.mkdir(parents=True)
        workflow.write_text("run: python3 scripts/install_core.py\n")
        for name in ("NOTICE.md", "DEPENDENCIES.md"):
            (repo / name).write_text(f"{name} at the tag\n")
        tagged = self._commit(repo)
        for name in ("NOTICE.md", "DEPENDENCIES.md", bundle.bundle_input_paths()[0]):
            (repo / name).write_text(f"{name} changed on main\n")
        self._commit(repo)
        return repo, tagged

    def _commit(self, repo: Path) -> str:
        for command in (["add", "."], ["commit", "-qm", "change"]):
            subprocess.run(["git", *command], cwd=repo, check=True)
        return self._git(repo, "rev-parse", "HEAD")

    def _git(self, repo: Path, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

    def _workflow_lines(self, step: str, first: str, last: str) -> str:
        """The lines from `first` to the next line equal to `last` in the named step of sdk-release.yml."""
        text = (SCRIPT_DIR.parent / ".github/workflows/sdk-release.yml").read_text(encoding="utf-8")
        body = text.split(f"      - name: {step}\n", 1)[1].split("\n      - ", 1)[0]
        lines = [line[10:] for line in body.splitlines()]
        start = next(index for index, line in enumerate(lines) if line.startswith(first))
        return "\n".join(lines[start:lines.index(last, start) + 1]) + "\n"

    def _run(self, script: str, repo: Path, runner: Path, tagged: str) -> subprocess.CompletedProcess[str]:
        runner.mkdir(exist_ok=True)
        return subprocess.run(
            ["bash", "-euo", "pipefail", "-c", script], cwd=repo, capture_output=True, text=True,
            env={**os.environ, "RUNNER_TEMP": str(runner), "SOURCE_COMMIT": tagged, "RELEASE_TAG": "v1.2.3",
                 "GITHUB_SHA": self._git(repo, "rev-parse", "HEAD"), "input": str(runner), "lock_root": str(runner)})

    def test_the_release_rebuilds_its_bundle_from_the_tagged_commit(self) -> None:
        script = self._workflow_lines("Rebuild trusted controls and run the complete installed journey",
                                      "bundle_source=", "fi")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo, tagged = self._release_repo(root)
            for commit, accepted in ((tagged, True), ("HEAD", False)):
                with self.subTest(source_run_built=commit):
                    checkout, runner = root / f"built-{commit}", root / f"runner-{commit}"
                    self._git(repo, "worktree", "add", "-q", "--detach", str(checkout), commit)
                    runner.mkdir()
                    subprocess.run([sys.executable, "-I", str(checkout / "scripts/build_sterile_acceptance_bundle.py"),
                                    "--output", str(runner / "vellum-sterile-acceptance.tar.gz")],
                                   check=True, capture_output=True,
                                   env={k: v for k, v in os.environ.items() if k != "SOURCE_COMMIT"})
                    done = self._run(script, repo, runner, tagged)
                    self.assertEqual(done.returncode == 0, accepted, done.stderr)
                    if not accepted:
                        self.assertIn("was not built from the tagged commit", done.stdout)
                    self.assertFalse((runner / "release-source-bundle").exists())

    def test_the_renderer_documents_come_from_the_tagged_commit(self) -> None:
        step = "Require renderer release eligibility at the release source"
        script = self._workflow_lines(step, 'mkdir "$lock_root/documents"', "done")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo, tagged = self._release_repo(root)
            done = self._run(script, repo, root / "runner", tagged)
            self.assertEqual(done.returncode, 0, done.stderr)
            for name in ("NOTICE.md", "DEPENDENCIES.md"):
                self.assertEqual((root / "runner/documents" / name).read_text(), f"{name} at the tag\n")
                self.assertIn("changed on main", (repo / name).read_text())  # control
        call = self._workflow_lines(step, "python3 -I tools/provenance/verify_renderer_dependency.py",
                                    '  > "$RUNNER_TEMP/release-renderer-eligibility.json"')
        self.assertIn('--documents "$lock_root/documents" \\\n', call)

    def test_a_tag_whose_commit_is_not_on_main_is_refused(self) -> None:
        for step in ("Bind the artifact run to an owner-signed tag before execution",
                     "Bind the exact successful build run and signed tag"):
            script = self._workflow_lines(step, "git merge-base --is-ancestor", "}")
            with self.subTest(step=step), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                repo, tagged = self._release_repo(root)
                self.assertEqual(self._run(script, repo, root / "runner", tagged).returncode, 0)
                self.assertEqual(self._run(script, repo, root / "runner",
                                           self._git(repo, "rev-parse", "HEAD")).returncode, 0)
                side = self._git(repo, "commit-tree", "-p", tagged, "-m", "side", f"{tagged}^{{tree}}")
                refused = self._run(script, repo, root / "runner", side)
                self.assertNotEqual(refused.returncode, 0)
                self.assertIn("which is not on main", refused.stdout)

    def test_the_first_job_names_the_checks_that_changed_since_the_tag(self) -> None:
        script = self._workflow_lines("List the release checks that changed on main since the tag",
                                      "workflow=", "fi")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo, tagged = self._release_repo(root)
            quiet = self._run(script, repo, root / "runner", tagged)
            self.assertEqual((quiet.returncode, "::notice::" in quiet.stdout), (0, False), quiet.stderr)
            (repo / "scripts/install_core.py").write_text("changed\n")
            self._commit(repo)
            named = self._run(script, repo, root / "runner", tagged)
            self.assertEqual(named.returncode, 0, named.stderr)
            self.assertIn("::notice::Release checks changed on main since the tag: scripts/install_core.py", named.stdout)

    def test_the_first_job_names_the_bundle_files_a_release_takes_from_its_tag(self) -> None:
        script = self._workflow_lines("List the release checks that changed on main since the tag",
                                      "inputs=", "fi")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo, tagged = self._release_repo(root)  # main changed one bundle file since
            named = self._run(script, repo, root / "runner", tagged)
            self.assertEqual(named.returncode, 0, named.stderr)
            (line,) = [line for line in named.stdout.splitlines() if line.startswith("::notice::")]
            self.assertEqual(line.split("since: ")[1].split(), [bundle.bundle_input_paths()[0]])
            (repo / "scripts/validate_installed_sdk.py").write_text("changed\n")
            self._commit(repo)
            self.assertIn("scripts/validate_installed_sdk.py",
                          self._run(script, repo, root / "runner", tagged).stdout)
            # Control: a tag at main's head has nothing to report.
            head = self._run(script, repo, root / "runner", self._git(repo, "rev-parse", "HEAD"))
            self.assertEqual((head.returncode, "::notice::" in head.stdout), (0, False), head.stderr)

    def test_compare_command_accepts_different_gzip_headers(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            built = root / "built.tar.gz"
            alternate = root / "alternate.tar.gz"
            bundle.build(built)
            alternate.write_bytes(gzip.compress(bundle.tar_stream(built), compresslevel=6, mtime=0))
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT_DIR / "build_sterile_acceptance_bundle.py"),
                    "--compare",
                    str(built),
                    str(alternate),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_compare_command_rejects_changed_content(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            built = root / "built.tar.gz"
            tampered = root / "tampered.tar.gz"
            bundle.build(built)
            stream = bytearray(bundle.tar_stream(built))
            marker = b"vellum.sterile-acceptance-bundle.v1"
            offset = stream.index(marker)
            stream[offset] ^= 1
            bundle.write_gzip(bytes(stream), tampered)
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT_DIR / "build_sterile_acceptance_bundle.py"),
                    "--compare",
                    str(built),
                    str(tampered),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("hold different tar streams", result.stderr)

    def test_changed_release_bundle_inputs_fail_with_retry_rule(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            current = root / "main"
            source = root / "tag"
            for relative in bundle.bundle_input_paths():
                for checkout in (current, source):
                    path = checkout / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(relative.encode("utf-8"))
            changed = source / bundle.bundle_input_paths()[0]
            changed.write_bytes(b"tag-version-of-input")

            with self.assertRaisesRegex(
                bundle.BundleInputMismatch,
                r"Bundle inputs changed after v0\.2\.7: scripts/.*Cut the next version",
            ):
                bundle.ensure_bundle_inputs_match(
                    bundle.bundle_input_hashes(current),
                    bundle.bundle_input_hashes(source),
                    "v0.2.7",
                )

            bundle.ensure_bundle_inputs_match(
                bundle.bundle_input_hashes(current),
                bundle.bundle_input_hashes(current),
                "v0.2.7",
            )

    def test_main_rejects_changed_source_commit_before_building(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo, commit = self._git_source_repo(root)
            changed = repo / bundle.bundle_input_paths()[0]
            changed.write_bytes(b"tag-version-of-input")
            output = root / "bundle.tar.gz"
            stderr = io.StringIO()
            with (
                mock.patch.object(bundle, "ROOT", repo),
                mock.patch.dict(
                    os.environ,
                    {"SOURCE_COMMIT": commit, "RELEASE_TAG": "v0.2.7"},
                    clear=False,
                ),
                mock.patch.object(
                    sys, "argv", [str(Path(bundle.__file__)), "--output", str(output)]
                ),
                mock.patch("sys.stderr", stderr),
            ):
                self.assertEqual(bundle.main(), 1)
            self.assertIn("::error::Bundle inputs changed after v0.2.7", stderr.getvalue())
            self.assertFalse(output.exists())

    def test_git_hashes_report_missing_source_inputs_and_reject_bad_declarations(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo, commit = self._git_source_repo(
                root,
                "SCRIPT_FILES = ()\nSUPPORT_FILES = ('missing.txt',)\n",
            )
            self.assertEqual(bundle.git_bundle_input_hashes(commit, repo), {"missing.txt": "<missing>"})
        with self.assertRaises(ValueError):
            bundle.bundle_input_paths_from_source("SCRIPT_FILES = []\nSUPPORT_FILES = ()\n")

    def test_checkout_negative_control_is_observed_red(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            checkout = root / "vellum"
            (checkout / ".git").mkdir(parents=True)
            (checkout / "provenance").mkdir()
            (checkout / "provenance/pulp-extraction.json").write_text("{}\n")
            findings = validator.checkout_contamination_findings([root])
            self.assertEqual(findings, [str(checkout.resolve())])

    def test_empty_workspace_is_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            self.assertEqual(
                validator.checkout_contamination_findings([Path(temporary)]),
                [],
            )


def release_claims(gpu: bool = True, native: bool = True) -> dict[str, object]:
    return {
        "gpu_renderer": gpu,
        "targets": {"macos": {"commands": {
            name: native for name in ("build", "run", "test", "capture", "package")
        }}},
    }


class RequireGpuClaimsTest(unittest.TestCase):
    """--require-gpu-claims asserts the claims instead of reading them."""

    def validate_with_claims(self, claims: object, require: bool, transform=lambda text: text) -> list[list[str]]:
        calls: list[list[str]] = []
        verification = json.dumps({"schema": "vellum.sdk-artifact-verification.v1", "ok": True,
            "artifact": "vellum-sdk-9.8.7-darwin-arm64.tar.gz", "sha256": "a" * 64,
            "framework_version": "9.8.7", "cli_version": "9.8.7", "source_commit": "b" * 40,
            "source_tree_clean": True, "target": "darwin-arm64", "claims": claims,
            "file_count": 3, "contamination_free": True, "contamination_findings": []})

        verification = transform(verification)

        def fake_run(command, *args, **kwargs):
            calls.append([str(part) for part in command])
            if any(str(part).endswith("verify_sdk_artifact.py") for part in command):
                return subprocess.CompletedProcess(command, 0, verification, "")
            raise RuntimeError("installation reached")

        with mock.patch.object(validator, "run", fake_run):
            with tempfile.TemporaryDirectory() as temporary:
                validator.validate(
                    Path(temporary) / "a.tar.gz", Path(temporary) / "SHA256SUMS",
                    None, (), None, require_gpu_claims=require,
                )
        return calls

    def test_complete_claims_have_nothing_missing(self) -> None:
        self.assertEqual(validator.missing_release_claims(release_claims()), [])

    def test_missing_gpu_and_native_claims_are_each_named(self) -> None:
        self.assertEqual(
            validator.missing_release_claims(release_claims(gpu=False)),
            ["gpu_renderer"],
        )
        missing = validator.missing_release_claims(release_claims(native=False))
        self.assertEqual(missing, [
            f"targets.macos.commands.{name}"
            for name in ("build", "run", "test", "capture", "package")
        ])
        claims = release_claims()
        claims["gpu_renderer"] = 1  # truthy is not a claim
        self.assertEqual(validator.missing_release_claims(claims), ["gpu_renderer"])
        self.assertEqual(validator.missing_release_claims(None), ["claims"])
        self.assertEqual(
            len(validator.missing_release_claims({"gpu_renderer": True})), 5
        )

    def test_required_claims_fail_before_any_check_is_skipped(self) -> None:
        for claims in (release_claims(gpu=False), release_claims(native=False)):
            with self.assertRaisesRegex(validator.ValidationError, "does not claim"):
                self.validate_with_claims(claims, require=True)

    def test_unrequired_claims_keep_the_previous_behaviour(self) -> None:
        # Without the flag a no-GPU artifact proceeds to installation, as it
        # did before; the fake runner stops it there.
        with self.assertRaisesRegex(RuntimeError, "installation reached"):
            self.validate_with_claims(release_claims(gpu=False), require=False)

    def test_complete_claims_proceed_to_installation(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "installation reached"):
            self.validate_with_claims(release_claims(), require=True)

    def test_verifier_receipt_is_checked_before_installation(self) -> None:
        for transform in (
            lambda text: text[:-1] + ', "ok": true}',
            lambda text: text.replace('"gpu_renderer": true', '"gpu_renderer": false, "gpu_renderer": true'),
            *(lambda text, field=field, bad=bad: json.dumps({**json.loads(text), field: bad})
              for field in ("ok", "source_tree_clean", "contamination_free") for bad in (False, 1, 1.0)),
        ):
            with self.subTest(transform=transform), self.assertRaises(ValueError):
                self.validate_with_claims(release_claims(), require=True, transform=transform)

    def test_android_command_line_arguments_reach_validate(self) -> None:
        with mock.patch.object(validator, "validate", return_value={"artifact": "sdk"}) as validate, \
                mock.patch("sys.stdout"):
            self.assertEqual(validator.main(["--archive", "a", "--checksums", "b",
                                             "--android-ndk", "ndk", "--android-abi", "arm64-v8a"]), 0)
        self.assertEqual(validate.call_args.kwargs["android_ndk"], Path("ndk").resolve())
        self.assertEqual(validate.call_args.kwargs["android_abi"], "arm64-v8a")

    def test_command_line_flag_reaches_validate(self) -> None:
        seen: dict[str, object] = {}

        def fake_validate(*args, **kwargs):
            seen.update(kwargs)
            raise validator.ValidationError("stop")

        with mock.patch.object(validator, "validate", fake_validate), \
                mock.patch("sys.stderr"):
            validator.main(["--archive", "a", "--checksums", "b", "--require-gpu-claims"])
            self.assertIs(seen["require_gpu_claims"], True)
            seen.clear()
            validator.main(["--archive", "a", "--checksums", "b"])
            self.assertIs(seen["require_gpu_claims"], False)


class RmlUiConsumerControlTest(unittest.TestCase):
    """The consumer's package lookup is red when the archive drops VellumRmlUi."""

    def fake_sdk(self, root: Path) -> Path:
        sdk = root / "sdk"
        package = sdk / "lib/cmake/VellumRmlUi"
        package.mkdir(parents=True)
        (package / "VellumRmlUiConfig.cmake").write_text("set(VellumRmlUi_FOUND TRUE)\n")
        (package / "VellumRmlUiConfigVersion.cmake").write_text(
            "set(PACKAGE_VERSION_COMPATIBLE TRUE)\n"
        )
        (sdk / "lib/cmake/Vellum").mkdir()
        (sdk / "lib/cmake/Vellum/VellumConfig.cmake").write_text("\n")
        (sdk / "lib/libvellum.a").write_text("\n")
        (sdk / "include").mkdir()
        return sdk

    def configure(self, prefix: Path, root: Path, name: str) -> subprocess.CompletedProcess:
        source = root / f"{name}-src"
        source.mkdir()
        (source / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.24)\nproject(P LANGUAGES NONE)\n"
            "find_package(VellumRmlUi CONFIG REQUIRED)\n"
        )
        return subprocess.run([
            "cmake", "-S", str(source), "-B", str(root / f"{name}-build"),
            f"-DCMAKE_PREFIX_PATH={prefix}",
            "-DCMAKE_FIND_USE_PACKAGE_REGISTRY=FALSE",
            "-DCMAKE_FIND_USE_SYSTEM_PACKAGE_REGISTRY=FALSE",
        ], text=True, capture_output=True, check=False)

    def test_view_keeps_everything_but_the_package(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            sdk = self.fake_sdk(root)
            view = validator.prefix_without_rmlui_package(sdk, root / "view")
            self.assertFalse((view / "lib/cmake/VellumRmlUi").exists())
            self.assertTrue((view / "lib/cmake/Vellum/VellumConfig.cmake").is_file())
            self.assertTrue((view / "lib/libvellum.a").is_file())
            self.assertTrue((view / "include").is_dir())

    def test_package_lookup_is_green_with_and_red_without_the_package(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            sdk = self.fake_sdk(root)
            present = self.configure(sdk, root, "present")
            self.assertEqual(present.returncode, 0, present.stderr)
            view = validator.prefix_without_rmlui_package(sdk, root / "view")
            absent = self.configure(view, root, "absent")
            self.assertNotEqual(absent.returncode, 0)
            self.assertIn("VellumRmlUi", absent.stderr)

    def test_bundle_carries_the_rmlui_consumer(self) -> None:
        for relative in ("tools/rmlui/sterile-consumer/CMakeLists.txt",
                         "tools/rmlui/sterile-consumer/main.cpp"):
            self.assertIn(relative, bundle.SUPPORT_FILES)
            self.assertTrue((SCRIPT_DIR.parent / relative).is_file())


if __name__ == "__main__":
    unittest.main()
