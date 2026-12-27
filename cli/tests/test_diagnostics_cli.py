"""`vellum diagnose-gpu` and `vellum screenshot` against stand-in tools.

Every tool here is a synthetic script, so no run touches a GPU, a window or an
installed SDK. The app-host stand-in writes a real PNG through vellum_png.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[2]
CLI = REPO / "cli" / "vellum_cli.py"
sys.path.insert(0, str(CLI.parent))
try:
    from vellum_png import RgbaImage, encode_png
finally:
    sys.path.pop(0)

GOOD_REPORT = {
    "schema": "pulp.gpu-adapter-probe.v1", "verdict": "pass", "reason": "ok",
    "evidence": {"available": True, "native_surface": True, "fallback": False,
                 "renderer": "Skia Graphite", "backend": "Metal",
                 "adapter": "Apple M5", "texture_format": "BGRA8Unorm"},
    "swatches_checked": 2, "swatches_mismatched": 0,
}
UNAVAILABLE_REPORT = {**GOOD_REPORT, "verdict": "unavailable", "reason": "gpu-unavailable",
                      "evidence": {**GOOD_REPORT["evidence"], "available": False, "adapter": ""}}


def vellum(*arguments: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    base = {k: v for k, v in os.environ.items() if not k.startswith("VELLUM_")}
    return subprocess.run([sys.executable, str(CLI), *arguments], text=True,
                          capture_output=True, check=False, env={**base, **env})


@unittest.skipIf(os.name == "nt", "executable script fixtures require POSIX")
class DiagnosticsCliBase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def script(self, name: str, body: str) -> Path:
        path = self.root / name
        path.write_text(f"#!{sys.executable}\nimport json, os, sys\n{body}\n", encoding="utf-8")
        path.chmod(0o755)
        return path

    def payload(self, completed: subprocess.CompletedProcess[str]) -> dict:
        self.assertEqual(completed.stderr, "")
        self.assertEqual(len(completed.stdout.splitlines()), 1, completed.stdout)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["schema"], "vellum.cli.result.v1")
        return payload


class DiagnoseGpuTests(DiagnosticsCliBase):
    def probe(self, report: dict | str, code: int = 0) -> Path:
        text = report if isinstance(report, str) else json.dumps(report)
        self.probe_count = getattr(self, "probe_count", 0) + 1
        # Each call gets its own file so several fixtures in one test never overwrite each other.
        return self.script(f"probe{self.probe_count}", (
            "empty = '--simulate-empty-adapter' in sys.argv\n"
            f"report = json.loads({json.dumps(text)}) if {json.dumps(text)}.startswith('{{') else None\n"
            "if report and empty: report['evidence']['adapter'] = ''; report['verdict'] = 'pass'\n"
            f"print(json.dumps(report) if report else {json.dumps(text)})\n"
            f"sys.exit({code})"))

    def run_diagnose(self, probe: Path | None, *extra: str) -> subprocess.CompletedProcess[str]:
        env = {"VELLUM_GPU_ADAPTER_PROBE": str(probe)} if probe else {}
        return vellum("--json", "diagnose-gpu", *extra, env=env)

    def test_discovery_lists_the_command(self) -> None:
        completed = vellum("diagnose-gpu", "--help", env={})
        self.assertEqual(completed.returncode, 0)
        self.assertIn("--simulate-empty-adapter", completed.stdout)

    def test_success(self) -> None:
        completed = self.run_diagnose(self.probe(GOOD_REPORT))
        self.assertEqual(completed.returncode, 0)
        payload = self.payload(completed)
        self.assertEqual((payload["ok"], payload["status"], payload["command"]), (True, "ok", "diagnose-gpu"))
        self.assertEqual(payload["data"]["evidence"]["adapter"], "Apple M5")

    def test_sdk_bin_fallback_and_probe_flag(self) -> None:
        (self.root / "sdk/bin").mkdir(parents=True)
        self.script("sdk/bin/vellum-gpu-adapter-probe", f"print({json.dumps(json.dumps(GOOD_REPORT))})")
        completed = vellum("--json", "diagnose-gpu", env={"VELLUM_SDK_ROOT": str(self.root)})
        self.assertEqual(completed.returncode, 0, completed.stdout)
        completed = vellum("--json", "diagnose-gpu", "--probe", str(self.root / "sdk/bin/vellum-gpu-adapter-probe"), env={})
        self.assertEqual(completed.returncode, 0, completed.stdout)
        # The archive root's bin/ is not where the SDK installs it.
        (self.root / "sdk/bin/vellum-gpu-adapter-probe").rename(self.root / "elsewhere")
        (self.root / "bin").mkdir()
        self.script("bin/vellum-gpu-adapter-probe", f"print({json.dumps(json.dumps(GOOD_REPORT))})")
        completed = vellum("--json", "diagnose-gpu", env={"VELLUM_SDK_ROOT": str(self.root)})
        self.assertEqual(completed.returncode, 4, completed.stdout)

    def test_an_unpacked_sdk_finds_its_own_probe(self) -> None:
        """The launcher in an archive sets no VELLUM_SDK_ROOT: the CLI's own folder is the SDK."""
        for module in (REPO / "cli").glob("*.py"):
            shutil.copy2(module, self.root / module.name)
        (self.root / "sdk/bin").mkdir(parents=True)
        self.script("sdk/bin/vellum-gpu-adapter-probe", f"print({json.dumps(json.dumps(GOOD_REPORT))})")
        env = {name: value for name, value in os.environ.items() if not name.startswith("VELLUM_")}
        env["PATH"] = str(self.root / "empty")

        def unpacked(*arguments: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run([sys.executable, str(self.root / "vellum_cli.py"), *arguments],
                                  env=env, check=False, text=True, capture_output=True)

        # Beside a CLI with no SDK metadata the folder is not an SDK.
        self.assertEqual(unpacked("--json", "diagnose-gpu").returncode, 4)
        (self.root / "metadata.json").write_text("{}", encoding="utf-8")
        completed = unpacked("--json", "diagnose-gpu")
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(self.payload(completed)["data"]["evidence"]["adapter"], "Apple M5")
        # The folder has no backend launchers and no install manifest, so the
        # dispatcher beside the CLI stays its backend and doctor asks for neither.
        located = subprocess.run(
            [sys.executable, "-c", "import vellum_cli; print(vellum_cli.locate_backend()); print(vellum_cli.load_sdk_metadata())"],
            env=env, cwd=self.root, check=False, text=True, capture_output=True)
        self.assertEqual(located.stdout.split(), [str(self.root.resolve() / "vellum_backend.py"), "None"], located.stderr)

    def test_missing_probe_is_unavailable(self) -> None:
        completed = vellum("--json", "diagnose-gpu", env={"VELLUM_GPU_ADAPTER_PROBE": str(self.root / "absent")})
        self.assertEqual(completed.returncode, 4)
        self.assertEqual(self.payload(completed)["status"], "capability_unavailable")

    def test_unavailable_verdict_exits_four(self) -> None:
        completed = self.run_diagnose(self.probe(UNAVAILABLE_REPORT, code=2))
        self.assertEqual(completed.returncode, 4)
        self.assertEqual(self.payload(completed)["status"], "capability_unavailable")

    def test_probe_failure_carries_diagnostics(self) -> None:
        report = {**GOOD_REPORT, "verdict": "fail", "reason": "software-fallback"}
        completed = self.run_diagnose(self.probe(report, code=1))
        self.assertEqual(completed.returncode, 5)
        payload = self.payload(completed)
        self.assertEqual(payload["status"], "gpu_probe_failed")
        self.assertIn("software-fallback", payload["diagnostics"][0]["message"])

    def test_empty_adapter_negative_control_fails(self) -> None:
        """A probe that still says pass with no adapter name must not pass the command."""
        completed = self.run_diagnose(self.probe(GOOD_REPORT), "--simulate-empty-adapter")
        self.assertEqual(completed.returncode, 5)
        payload = self.payload(completed)
        self.assertEqual(payload["status"], "gpu_probe_failed")
        self.assertEqual(payload["data"]["reason"], "empty-adapter")

    def test_negative_control_must_not_pass_when_the_probe_ignores_the_flag(self) -> None:
        ignoring = self.script("ignoring-probe", f"print({json.dumps(json.dumps(GOOD_REPORT))})")
        completed = self.run_diagnose(ignoring, "--simulate-empty-adapter")
        self.assertEqual(completed.returncode, 5)
        payload = self.payload(completed)
        self.assertEqual(payload["status"], "gpu_probe_failed")
        self.assertEqual(payload["data"]["reason"], "negative-control-ignored")
        # Without the flag the same probe is a real pass.
        self.assertEqual(self.run_diagnose(ignoring).returncode, 0)

    def test_missing_required_field_is_rejected(self) -> None:
        for field in ("adapter", "available"):
            with self.subTest(field=field):
                report = json.loads(json.dumps(GOOD_REPORT))
                del report["evidence"][field]
                completed = self.run_diagnose(self.probe(report))
                self.assertEqual(completed.returncode, 5)
                self.assertEqual(self.payload(completed)["status"], "invalid_probe_output")
        report = {k: v for k, v in GOOD_REPORT.items() if k != "swatches_checked"}
        self.assertEqual(self.payload(self.run_diagnose(self.probe(report)))["status"], "invalid_probe_output")

    def test_non_json_wrong_schema_and_exit_mismatch_are_rejected(self) -> None:
        cases = {
            "non-json": self.probe("not json"),
            "wrong-schema": self.probe({**GOOD_REPORT, "schema": "other.v1"}),
            "verdict-list": self.probe({**GOOD_REPORT, "verdict": []}),
            "verdict-object": self.probe({**GOOD_REPORT, "verdict": {}}),
            "exit-mismatch": self.probe(GOOD_REPORT, code=1),
        }
        for name, probe in cases.items():
            with self.subTest(name):
                completed = self.run_diagnose(probe)
                self.assertEqual(completed.returncode, 5)
                self.assertEqual(self.payload(completed)["status"], "invalid_probe_output")

    def test_bad_timeout_is_usage_error(self) -> None:
        for value in ("0", "-1", "nan", "inf", "-inf"):
            with self.subTest(value):
                completed = self.run_diagnose(self.probe(GOOD_REPORT), "--timeout", value)
                self.assertEqual(completed.returncode, 2)
                self.assertEqual(self.payload(completed)["status"], "invalid_arguments")


class ScreenshotTests(DiagnosticsCliBase):
    def setUp(self) -> None:
        super().setUp()
        self.bundle = self.root / "app.bundle"
        self.bundle.write_text("bundle", encoding="utf-8")
        self.output = self.root / "out" / "shot.png"
        pixels = bytes([10, 20, 30, 255]) * 6
        self.png = encode_png(RgbaImage(3, 2, pixels))
        self.log = self.root / "args.json"

    def host(self, body: str = "") -> Path:
        return self.script("host", (
            "a = sys.argv[1:]\n"
            f"open({json.dumps(str(self.log))}, 'w').write(json.dumps(a))\n"
            f"{body}\n"
            "if '--dump-tree' in a: open(a[a.index('--dump-tree') + 1], 'w').write('{\"nodes\": []}')\n"
            f"open(a[a.index('--capture') + 1], 'wb').write(bytes.fromhex({self.png.hex()!r}))"))

    def run_shot(self, host: Path | None, *extra: str) -> subprocess.CompletedProcess[str]:
        env = {"VELLUM_APP_HOST": str(host)} if host else {}
        return vellum("--json", "screenshot", "--bundle", str(self.bundle),
                      "--output", str(self.output), *extra, env=env)

    def test_discovery_lists_the_command(self) -> None:
        completed = vellum("screenshot", "--help", env={})
        self.assertEqual(completed.returncode, 0)
        self.assertIn("--bundle", completed.stdout)

    def test_success_is_headless_and_scaled(self) -> None:
        completed = self.run_shot(self.host(), "--scale", "2")
        self.assertEqual(completed.returncode, 0, completed.stdout)
        payload = self.payload(completed)
        self.assertEqual((payload["ok"], payload["status"]), (True, "captured"))
        self.assertEqual((payload["data"]["width"], payload["data"]["height"]), (3, 2))
        self.assertEqual(self.output.read_bytes(), self.png)
        arguments = json.loads(self.log.read_text())
        self.assertIn("--no-window", arguments)
        self.assertEqual(arguments[arguments.index("--capture-scale") + 1], "2")
        self.assertEqual(arguments[arguments.index("--bundle") + 1], str(self.bundle.resolve()))

    def test_tree_dump_is_copied(self) -> None:
        tree = self.root / "tree.json"
        completed = self.run_shot(self.host(), "--dump-tree", str(tree))
        self.assertEqual(completed.returncode, 0, completed.stdout)
        self.assertEqual(json.loads(tree.read_text()), {"nodes": []})

    def test_sdk_root_discovery(self) -> None:
        (self.root / "sdk/bin").mkdir(parents=True)
        self.host().rename(self.root / "sdk/bin/vellum-app-host")
        completed = vellum("--json", "screenshot", "--bundle", str(self.bundle),
                           "--output", str(self.output), env={"VELLUM_SDK_ROOT": str(self.root)})
        self.assertEqual(completed.returncode, 0, completed.stdout)

    def test_missing_host_is_unavailable(self) -> None:
        completed = self.run_shot(self.root / "absent")
        self.assertEqual(completed.returncode, 4)
        self.assertEqual(self.payload(completed)["status"], "capability_unavailable")
        self.assertFalse(self.output.exists())

    def test_host_failure_is_capture_failed(self) -> None:
        completed = self.run_shot(self.host("print('boom', file=sys.stderr); sys.exit(3)"))
        self.assertEqual(completed.returncode, 5)
        payload = self.payload(completed)
        self.assertEqual(payload["status"], "capture_failed")
        self.assertIn("boom", payload["diagnostics"][0]["message"])
        self.assertFalse(self.output.exists())

    def test_host_success_without_png_is_not_success(self) -> None:
        host = self.script("empty-host", "sys.exit(0)")
        self.output.parent.mkdir()
        self.output.write_bytes(self.png)  # a stale file must not count
        completed = self.run_shot(host)
        self.assertEqual(completed.returncode, 5)
        self.assertEqual(self.payload(completed)["status"], "capture_failed")

    def test_refusals(self) -> None:
        host = self.host()
        missing = vellum("--json", "screenshot", "--bundle", str(self.root / "none"),
                         "--output", str(self.output), env={"VELLUM_APP_HOST": str(host)})
        notpng = vellum("--json", "screenshot", "--bundle", str(self.bundle),
                        "--output", str(self.root / "shot.jpg"), env={"VELLUM_APP_HOST": str(host)})
        badscale = self.run_shot(host, "--scale", "3")
        notimeout = self.run_shot(host, "--timeout", "-1")
        nantimeout = self.run_shot(host, "--timeout", "nan")
        infinitetimeout = self.run_shot(host, "--timeout", "inf")
        same = self.run_shot(host, "--dump-tree", str(self.output))
        for name, completed in {"bundle": missing, "extension": notpng,
                                "scale": badscale, "timeout": notimeout,
                                "nan-timeout": nantimeout, "inf-timeout": infinitetimeout,
                                "tree-is-output": same}.items():
            with self.subTest(name):
                self.assertEqual(completed.returncode, 2)
                self.assertEqual(self.payload(completed)["status"], "invalid_arguments")
        self.assertFalse(self.log.exists(), "a refused request must never reach the host")


if __name__ == "__main__":
    unittest.main()
