#!/usr/bin/env python3
"""One CLI test per offline `vellum design` verb, each with a negative control.

The verbs run in the native vellum-design-tool. By default the suite drives the
checkout CLI with VELLUM_DESIGN_TOOL naming the built tool. With
VELLUM_TEST_PREFIX set it drives an installed `<prefix>/bin/vellum` instead,
which finds the tool in the installed SDK.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

CLI = Path(__file__).resolve().parents[1] / "vellum_cli.py"
PREFIX = os.environ.get("VELLUM_TEST_PREFIX")
TOOL = os.environ.get("VELLUM_DESIGN_TOOL")

SCENE_CASES = Path(__file__).resolve().parents[2] / "fixtures/design-ir/renderer-cases.json"

VALID_DESIGN_MD = """---
name: Sample
colors:
  primary: "#123456"
  surface: "#fafafa"
typography:
  body:
    fontFamily: Sample Sans
    fontSize: 14px
components:
  panel:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.primary}"
    typography: "{typography.body}"
---
# Sample
"""

# Two spellings of one token path are a parse error, which every DESIGN.md
# consumer must refuse with exit 3 before analysis.
COLLISION_DESIGN_MD = """---
name: Collision
colors:
  brand-primary: "#111111"
  brand:
    primary: "#222222"
---
"""


def command() -> list[str]:
    if PREFIX:
        return [str(Path(PREFIX) / "bin" / "vellum")]
    return [sys.executable, str(CLI)]


@unittest.skipUnless(PREFIX or TOOL, "set VELLUM_DESIGN_TOOL or VELLUM_TEST_PREFIX")
class DesignToolCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="vellum-design-tool-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def write(self, name: str, text: str) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def design(self, *args: str, global_json: bool = False) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        if PREFIX:
            env.pop("VELLUM_DESIGN_TOOL", None)
        return subprocess.run(
            [*command(), *(["--json"] if global_json else []), "design", *args],
            cwd=self.root, env=env,
            text=True, capture_output=True, check=False, encoding="utf-8",
        )

    def assert_parse_error(self, completed: subprocess.CompletedProcess[str]) -> None:
        self.assertEqual(completed.returncode, 3, completed.stdout + completed.stderr)
        self.assertIn("[error] token-name-collision at ", completed.stderr)

    def test_md_lint(self) -> None:
        valid = self.write("DESIGN.md", VALID_DESIGN_MD)
        clean = self.design("md-lint", str(valid))
        self.assertEqual(clean.returncode, 0, clean.stderr)
        self.assertIn("Lint summary:", clean.stdout)
        invalid = self.write("bad.md", COLLISION_DESIGN_MD)
        rejected = self.design("md-lint", str(invalid))
        self.assert_parse_error(rejected)
        self.assertNotIn("Lint summary:", rejected.stdout)

    def test_md_diff(self) -> None:
        before = self.write("before.md", VALID_DESIGN_MD)
        same = self.design("md-diff", str(before), str(before))
        self.assertEqual(same.returncode, 0, same.stderr)
        self.assertIn("regression: false", same.stdout)
        after = self.write("after.md", VALID_DESIGN_MD.replace('  surface: "#fafafa"\n', ""))
        removed = self.design("md-diff", str(before), str(after))
        self.assertEqual(removed.returncode, 1, removed.stdout + removed.stderr)
        self.assertIn("  - surface", removed.stdout)
        self.assertIn("regression: true", removed.stdout)
        invalid = self.write("bad.md", COLLISION_DESIGN_MD)
        self.assert_parse_error(self.design("md-diff", str(before), str(invalid)))

    def test_compile(self) -> None:
        valid = self.write("DESIGN.md", VALID_DESIGN_MD)
        compiled = self.design("compile", "--design-md", str(valid), "--stdout", "--json")
        self.assertEqual(compiled.returncode, 0, compiled.stderr)
        manifest = json.loads(compiled.stdout)
        self.assertIn("manifest_version", manifest)
        self.assertTrue(manifest["tokens"])
        written = self.design("compile", "--out-dir", "out")
        self.assertEqual(written.returncode, 0, written.stderr)
        self.assertTrue((self.root / "out/design-manifest.json").is_file())
        self.assertTrue((self.root / "out/design-binding-prompt.md").is_file())
        invalid = self.write("bad.md", COLLISION_DESIGN_MD)
        rejected = self.design("compile", "--design-md", str(invalid), "--stdout", "--json")
        self.assert_parse_error(rejected)
        self.assertNotIn('"manifest_version"', rejected.stdout)

    def test_global_json_compile_preserves_artifacts_and_prompt(self) -> None:
        self.write("DESIGN.md", VALID_DESIGN_MD)
        for flags, expected in (
            ([], {"design-manifest.json", "design-binding-prompt.md"}),
            (["--prompt"], {"design-binding-prompt.md"}),
            (["--json"], {"design-manifest.json"}),
        ):
            with self.subTest(flags=flags):
                out = "out-" + str(len(flags)) + "-" + (flags[-1] if flags else "both")
                completed = self.design("compile", "--out-dir", out, *flags, global_json=True)
                self.assertEqual(completed.returncode, 0, completed.stderr)
                payload = json.loads(completed.stdout)
                self.assertTrue(payload["ok"])
                self.assertEqual(payload["data"]["exit_code"], 0)
                self.assertIn("Wrote ", payload["data"]["stdout"])
                self.assertEqual({p.name for p in (self.root / out).iterdir()}, expected)
        streamed = self.design("compile", "--stdout", "--json", global_json=True)
        self.assertEqual(streamed.returncode, 0, streamed.stderr)
        self.assertIn("manifest_version", json.loads(json.loads(streamed.stdout)["data"]["stdout"]))

    def test_global_json_record_captures_text_and_list_json(self) -> None:
        self.write("ui.js", "export const el = 1;\n")
        recorded = self.design("record", "--name", "panel", "--asset", "ui.js", global_json=True)
        self.assertEqual(recorded.returncode, 0, recorded.stderr)
        payload = json.loads(recorded.stdout)
        self.assertTrue(payload["ok"])
        self.assertIn("Recorded panel@", payload["data"]["stdout"])
        listed = self.design("record", "--list", "--json", global_json=True)
        self.assertEqual(listed.returncode, 0, listed.stderr)
        assets = json.loads(json.loads(listed.stdout)["data"]["stdout"])["assets"]
        self.assertEqual([a["name"] for a in assets], ["panel"])

    @unittest.skipIf(os.name == "nt", "symlink pre-creation is POSIX-only")
    def test_write_does_not_follow_predictable_temp_symlink(self) -> None:
        # A pre-created symlink at the old predictable sibling temp path must
        # not redirect compile output to an arbitrary target.
        victim = self.write("victim.txt", "KEEP")
        out = self.root / "out"
        out.mkdir()
        for name in ("design-manifest.json", "design-binding-prompt.md"):
            (out / (name + ".vellum-tmp")).symlink_to(victim)
        written = self.design("compile", "--out-dir", "out")
        self.assertEqual(written.returncode, 0, written.stderr)
        self.assertEqual(victim.read_text(encoding="utf-8"), "KEEP")
        manifest = out / "design-manifest.json"
        self.assertTrue(manifest.is_file() and not manifest.is_symlink())
        json.loads(manifest.read_text(encoding="utf-8"))

    def test_record_refuses_malformed_ledger_assets(self) -> None:
        self.write("ui.js", "export const el = 1;\n")
        ledger = self.write(".pulp-design-meta.json", '{"assets":"corrupt"}')
        refused = self.design("record", "--name", "new", "--asset", "ui.js")
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(ledger.read_text(encoding="utf-8"), '{"assets":"corrupt"}')

    def test_record_refuses_ledger_with_trailing_content(self) -> None:
        self.write("ui.js", "export const el = 1;\n")
        body = '{"assets":[]} trailing'
        ledger = self.write(".pulp-design-meta.json", body)
        refused = self.design("record", "--name", "new", "--asset", "ui.js")
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(ledger.read_text(encoding="utf-8"), body)

    def test_record_refuses_ledger_with_nameless_asset(self) -> None:
        self.write("ui.js", "export const el = 1;\n")
        body = '{"assets":[{"version":"1"}]}'
        ledger = self.write(".pulp-design-meta.json", body)
        refused = self.design("record", "--name", "new", "--asset", "ui.js")
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(ledger.read_text(encoding="utf-8"), body)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root reads any file")
    @unittest.skipIf(os.name == "nt", "chmod cannot make a file unreadable on Windows")
    def test_record_refuses_unreadable_ledger(self) -> None:
        self.write("ui.js", "export const el = 1;\n")
        ledger = self.write(".pulp-design-meta.json", '{"assets":[]}')
        ledger.chmod(0)
        self.addCleanup(ledger.chmod, 0o644)
        refused = self.design("record", "--name", "new", "--asset", "ui.js")
        self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
        self.assertIn("cannot read ledger", refused.stderr)
        ledger.chmod(0o644)
        self.assertEqual(ledger.read_text(encoding="utf-8"), '{"assets":[]}')
        listed = self.design("record", "--list", "--json")
        self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)

    def test_record_refuses_directory_ledger(self) -> None:
        self.write("ui.js", "export const el = 1;\n")
        (self.root / ".pulp-design-meta.json").mkdir()
        refused = self.design("record", "--name", "new", "--asset", "ui.js")
        self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
        self.assertTrue((self.root / ".pulp-design-meta.json").is_dir())

    def test_export_tokens_rejects_malformed_theme_json(self) -> None:
        bad = self.write("bad.json", "{not json")
        completed = self.design("export-tokens", "--file", str(bad), "--dry-run")
        self.assertEqual(completed.returncode, 1, completed.stdout + completed.stderr)
        self.assertIn("not valid theme JSON", completed.stderr)

    def test_lint_adherence(self) -> None:
        clean = self.write("ui.js", "export const el = 1;\n")
        passed = self.design("lint-adherence", str(clean))
        self.assertEqual(passed.returncode, 0, passed.stdout + passed.stderr)
        raw = self.write("raw.js", 'el.style.color = "#ff0000";\n')
        flagged = self.design("lint-adherence", str(raw))
        self.assertEqual(flagged.returncode, 1, flagged.stdout + flagged.stderr)
        self.assertIn("[error] raw-color at raw.js:1:", flagged.stdout)
        invalid = self.write("bad.md", COLLISION_DESIGN_MD)
        self.assert_parse_error(self.design("lint-adherence", str(clean), "--design-md", str(invalid)))

    def test_lint_adherence_refuses_unreadable_input(self) -> None:
        clean = self.write("ui.js", "export const el = 1;\n")
        self.assertEqual(self.design("lint-adherence", str(clean)).returncode, 0)
        (self.root / "dir.js").mkdir()
        as_dir = self.design("lint-adherence", str(self.root / "dir.js"))
        self.assertEqual(as_dir.returncode, 1, as_dir.stdout + as_dir.stderr)
        self.assertIn("cannot read", as_dir.stderr)
        self.assertNotIn("Adherence:", as_dir.stdout)
        if hasattr(os, "geteuid") and os.geteuid() != 0:
            hidden = self.write("hidden.js", 'el.style.color = "#ff0000";\n')
            hidden.chmod(0)
            self.addCleanup(hidden.chmod, 0o644)
            denied = self.design("lint-adherence", str(hidden))
            self.assertEqual(denied.returncode, 1, denied.stdout + denied.stderr)
            self.assertNotIn("Adherence:", denied.stdout)

    def test_record(self) -> None:
        self.write("ui.js", "export const el = 1;\n")
        recorded = self.design("record", "--name", "panel", "--asset", "ui.js", "--source", "fig")
        self.assertEqual(recorded.returncode, 0, recorded.stderr)
        listed = self.design("record", "--list", "--json")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        assets = json.loads(listed.stdout)["assets"]
        self.assertEqual([(a["name"], a["version"], a["source"]) for a in assets], [("panel", "v1", "fig")])
        missing = self.design("record", "--name", "ghost")
        self.assertNotEqual(missing.returncode, 0)
        self.assertEqual(json.loads(self.design("record", "--list", "--json").stdout)["assets"], assets)

    def test_gallery(self) -> None:
        self.write("cards/knob.js", "// @dsCard group=knobs viewport=120x140\nexport const k = 1;\n")
        self.write("cards/plain.js", "export const p = 1;\n")
        inventory = self.design("gallery", "--root", ".", "--json")
        self.assertEqual(inventory.returncode, 0, inventory.stderr)
        manifest = json.loads(inventory.stdout)
        self.assertEqual(manifest["total"], 1)
        self.assertEqual(manifest["groups"][0]["cards"][0]["file"], "cards/knob.js")
        written = self.design("gallery", "--root", ".", "--no-render")
        self.assertEqual(written.returncode, 0, written.stderr)
        self.assertTrue((self.root / ".pulp-gallery/gallery.html").is_file())
        # Rendering needs an offscreen capture tool the SDK does not ship, so it
        # is refused instead of producing a gallery without its PNGs.
        render = self.design("gallery", "--root", ".", "--out", "rendered")
        self.assertEqual(render.returncode, 2)
        self.assertIn("card rendering is not available", render.stderr)
        self.assertFalse((self.root / "rendered/gallery.html").exists())

    def test_handoff(self) -> None:
        self.write("proj/README.md", "# Handoff\n\nFidelity: hi-fi\n\n## Screens\n\n### Main\n"
                   "- Background: #101010\n")
        contract = self.design("handoff", "proj", "--json")
        self.assertEqual(contract.returncode, 0, contract.stderr)
        parsed = json.loads(contract.stdout)
        self.assertEqual(parsed["fidelity"], "hifi")
        self.assertEqual(parsed["screens"][0]["specs"], {"Background": "#101010"})
        missing = self.design("handoff", "absent", "--json")
        self.assertNotEqual(missing.returncode, 0)

    def test_variants(self) -> None:
        names = self.write("variants.txt", "# Button\nSize=Small, State=Default\n\nSize=Large, State=Hover\n")
        contract = self.design("variants", "--component", "Button", str(names), "--json")
        self.assertEqual(contract.returncode, 0, contract.stderr)
        parsed = json.loads(contract.stdout)
        self.assertEqual(parsed["variant_count"], 2)
        self.assertEqual({p["name"]: sorted(p["values"]) for p in parsed["props"]},
                         {"Size": ["Large", "Small"], "State": ["Default", "Hover"]})
        unnamed = self.design("variants", str(names), "--json")
        self.assertNotEqual(unnamed.returncode, 0)

    def test_tweak(self) -> None:
        artifact = self.write(
            "art.js", 'const cfg = /*EDITMODE-BEGIN*/{"accent":"#33aaff","radius":8}/*EDITMODE-END*/;\n')
        updated = self.design("tweak", str(artifact), "--set", "radius=12", "--set", "accent=#fff")
        self.assertEqual(updated.returncode, 0, updated.stderr)
        self.assertEqual(
            artifact.read_text(encoding="utf-8"),
            'const cfg = /*EDITMODE-BEGIN*/{"accent":"#fff","radius":12}/*EDITMODE-END*/;\n')
        listed = self.design("tweak", str(artifact), "--json")
        self.assertEqual(json.loads(listed.stdout), {"accent": "#fff", "radius": 12})
        plain = self.write("plain.js", "const cfg = {};\n")
        refused = self.design("tweak", str(plain), "--set", "radius=1")
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(plain.read_text(encoding="utf-8"), "const cfg = {};\n")

    def test_export_tokens(self) -> None:
        w3c = self.design("export-tokens", "--dry-run")
        self.assertEqual(w3c.returncode, 0, w3c.stderr)
        self.assertIn('"$type": "color"', w3c.stdout)
        css = self.design("export-tokens", "--format", "css-variables")
        self.assertEqual(css.returncode, 0, css.stderr)
        self.assertIn(":root {", (self.root / "theme.css").read_text(encoding="utf-8"))
        theme = self.write("theme.json", json.dumps({"colors": {"accent": "#123456"}}))
        exported = self.design("export-tokens", "--file", str(theme), "--tokens", "t.json")
        self.assertEqual(exported.returncode, 0, exported.stderr)
        self.assertIn("#123456", (self.root / "t.json").read_text(encoding="utf-8"))
        tailwind = self.design("export-tokens", "--format", "tailwind", "--dry-run")
        self.assertEqual(tailwind.returncode, 2)
        self.assertIn("requires DESIGN.md section context", tailwind.stderr)


class DesignToolDiscoveryTests(unittest.TestCase):
    def test_missing_tool_reports_capability_unavailable(self) -> None:
        env = {k: v for k, v in os.environ.items() if k not in {"VELLUM_SDK_ROOT"}}
        env["VELLUM_DESIGN_TOOL"] = "/nonexistent/vellum-design-tool"
        completed = subprocess.run(
            [sys.executable, str(CLI), "design", "md-lint", "DESIGN.md", "--json"],
            env=env, text=True, capture_output=True, check=False,
        )
        self.assertEqual(completed.returncode, 4)
        self.assertEqual(json.loads(completed.stdout)["status"], "capability_unavailable")

    @unittest.skipIf(os.name == "nt", "POSIX file modes")
    def test_non_executable_tool_reports_capability_unavailable(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="vellum-not-exec-")
        self.addCleanup(tmp.cleanup)
        tool = Path(tmp.name) / "not-exec"
        tool.write_text("x", encoding="utf-8")
        tool.chmod(0o644)
        env = {k: v for k, v in os.environ.items() if k not in {"VELLUM_SDK_ROOT"}}
        env["VELLUM_DESIGN_TOOL"] = str(tool)
        completed = subprocess.run(
            [sys.executable, str(CLI), "design", "md-lint", "DESIGN.md", "--json"],
            env=env, text=True, capture_output=True, check=False,
        )
        self.assertEqual(completed.returncode, 4, completed.stderr)
        self.assertNotIn("Traceback", completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["status"], "capability_unavailable")

    @unittest.skipIf(os.name == "nt", "POSIX file modes")
    def test_global_json_preserves_native_arguments_and_captures_every_verb(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="vellum-fake-tool-")
        self.addCleanup(tmp.cleanup)
        tool = Path(tmp.name) / "fake-design-tool"
        # This protocol probe reports argv without assuming that a native --json
        # flag selects JSON stdout. Native artifact behavior is tested above.
        tool.write_text(
            f"#!{sys.executable}\n"
            "import json, sys\n"
            "print(json.dumps(sys.argv[1:]))\n"
            "print('native diagnostic', file=sys.stderr)\n"
            "sys.exit(3 if '--fail' in sys.argv else 0)\n",
            encoding="utf-8")
        tool.chmod(0o755)
        env = {k: v for k, v in os.environ.items() if k != "VELLUM_SDK_ROOT"}
        env["VELLUM_DESIGN_TOOL"] = str(tool)
        cases = (
            ("md-lint", "DESIGN.md"),
            ("md-diff", "before.md", "after.md"),
            ("lint-adherence", "ui.js"),
            ("export-tokens", "--dry-run"),
            ("compile", "--out-dir", "out"),
            ("compile", "--out-dir", "out", "--prompt"),
            ("compile", "--stdout", "--json"),
            ("record", "--name", "panel", "--asset", "ui.js"),
            ("record", "--list", "--json"),
            ("compile", "--fail"),
            ("record", "--fail"),
        )
        for args in cases:
            for global_json in (False, True):
                with self.subTest(args=args, global_json=global_json):
                    completed = subprocess.run(
                        [sys.executable, str(CLI), *(["--json"] if global_json else []),
                         "design", *args], env=env, text=True, capture_output=True, check=False,
                    )
                    expected_code = 3 if "--fail" in args else 0
                    self.assertEqual(completed.returncode, expected_code, completed.stderr)
                    if global_json:
                        payload = json.loads(completed.stdout)
                        self.assertEqual(payload["ok"], expected_code == 0)
                        self.assertEqual(payload["data"]["exit_code"], expected_code)
                        self.assertEqual(payload["status"], "ok" if expected_code == 0 else "backend_failed")
                        self.assertEqual(json.loads(payload["data"]["stdout"]), list(args))
                        self.assertEqual(payload["data"]["stderr"], "native diagnostic\n")
                        self.assertEqual(completed.stderr, "")
                    else:
                        self.assertEqual(json.loads(completed.stdout), list(args))
                        self.assertEqual(completed.stderr, "native diagnostic\n")

    def test_help_lists_every_design_verb(self) -> None:
        completed = subprocess.run(
            [sys.executable, str(CLI), "design", "--help"],
            text=True, capture_output=True, check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        for verb in ("check", "diff", "md-lint", "md-diff", "compile", "lint-adherence",
                     "record", "gallery", "handoff", "variants", "tweak", "export-tokens", "scene"):
            self.assertIn(verb, completed.stdout)


class Image:
    """The straight-alpha pixels of an 8-bit RGBA PNG."""

    def __init__(self, path: Path) -> None:
        data = path.read_bytes()
        chunks: dict[bytes, bytes] = {}
        at = 8
        while at < len(data):
            size, kind = struct.unpack_from(">I4s", data, at)
            chunks[kind] = chunks.get(kind, b"") + data[at + 8:at + 8 + size]
            at += size + 12
        self.width, self.height, *form = struct.unpack(">IIBBBBB", chunks[b"IHDR"])
        assert form == [8, 6, 0, 0, 0], form
        raw, stride = zlib.decompress(chunks[b"IDAT"]), self.width * 4
        above = bytearray(stride)
        self.rows: list[list[tuple[int, ...]]] = []
        for y in range(self.height):
            start = y * (stride + 1)
            method, row = raw[start], bytearray(raw[start + 1:start + 1 + stride])
            for i in range(stride):
                left, up, corner = (row[i - 4], above[i], above[i - 4]) if i >= 4 else (0, above[i], 0)
                guess = left + up - corner
                paeth = min((left, up, corner), key=lambda v: abs(guess - v))
                row[i] = (row[i] + (0, left, up, (left + up) // 2, paeth)[method]) & 255
            above = row
            self.rows.append([tuple(row[i:i + 4]) for i in range(0, stride, 4)])

    def box(self, colour: str, covered: int = 0) -> tuple[int, int, int, int] | None:
        """x, y, width and height of the rectangle painted in `colour`, solid but for `covered` pixels."""
        wanted = (*bytes.fromhex(colour[1:]), 255)
        found = [(x, y) for y, row in enumerate(self.rows) for x, pixel in enumerate(row) if pixel == wanted]
        if not found:
            return None
        left, top = min(x for x, _ in found), min(y for _, y in found)
        width, height = max(x for x, _ in found) - left + 1, max(y for _, y in found) - top + 1
        assert len(found) + covered == width * height, f"{colour} is not a solid rectangle"
        return left, top, width, height

    def text_lines(self) -> int:
        """Bands of rows with dark ink on a light or clear ground."""
        inked = [any(p[3] > 127 and min(p[:3]) < 128 for p in row) for row in self.rows]
        return sum(now and not before for before, now in zip([False, *inked], inked))


@unittest.skipUnless(PREFIX or TOOL, "set VELLUM_DESIGN_TOOL or VELLUM_TEST_PREFIX")
class DesignSceneTests(unittest.TestCase):
    """Draws DesignIR documents with the real tool and reads the PNG it writes."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="vellum-design-scene-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "scene.png"
        self.cases = json.loads(SCENE_CASES.read_text(encoding="utf-8"))

    def scene(self, document: object, *args: str) -> subprocess.CompletedProcess[str]:
        path = self.root / "document.json"
        path.write_text(document if isinstance(document, str) else json.dumps(document), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not (PREFIX and k == "VELLUM_DESIGN_TOOL")}
        return subprocess.run([*command(), "design", "scene", str(path), "--out", str(self.out), *args],
                              cwd=self.root, env=env, text=True, capture_output=True, check=False, encoding="utf-8")

    def draw(self, document: object, *args: str) -> tuple[Image, list[str]]:
        """The picture, and the findings a user reads on stderr."""
        self.out.unlink(missing_ok=True)
        done = self.scene(document, *args)
        self.assertEqual(done.returncode, 0, done.stderr)
        findings = done.stderr.splitlines()
        self.assertIn(f"(findings: {len(findings)})", done.stdout)
        return Image(self.out), findings

    def test_layout_is_painted_where_it_is_solved(self) -> None:
        colours = ["#ff0000", "#00ff00", "#0000ff", "#ff00ff", "#00ffff", "#ffff00"]
        # Pixels a later child lies over.
        covered = {"edges": {0: 21}, "absolute": {0: 700, 2: 700}}
        for name, expected in {
            "wrap": [(10, 5, 95, 40), (115, 5, 95, 40), (10, 245, 95, 40)],
            "grow": [(0, 30, 40, 40), (60, 40, 180, 20), (260, 70, 40, 30)],
            "sizing": [(0, 0, 60, 25), (0, 25, 200, 145), (0, 170, 60, 30)],
            "limits": [(0, 0, 50, 15), (0, 15, 35, 10)],
            "shrink": [(0, 0, 80, 20), (80, 0, 20, 20)],
            "edges": [(143, 67, 40, 20), (108, 14, 30, 20), (176, 84, 20, 10)],
            # The fourth child is display: none.
            "grid": [(0, 0, 100, 100), (110, 110, 210, 100), (220, 0, 100, 100), None],
            "constraints": [(100, 0, 100, 40), (200, 40, 100, 40), (0, 80, 100, 120)],
            "absolute": [(0, 0, 100, 50), (20, 200, 80, 40), (0, 60, 100, 60), (140, 10, 120, 30),
                         (30, 40, 90, 30), (300, 270, 80, 20)],
        }.items():
            with self.subTest(name):
                document = self.cases[name]
                for child, colour in zip(document["root"]["children"], colours):
                    child["properties"]["paint"] = {"backgroundColor": colour}
                image, _ = self.draw(document)
                self.assertEqual([image.box(colour, covered.get(name, {}).get(i, 0))
                                  for i, colour in enumerate(colours[:len(expected)])], expected)

    def test_shapes_are_painted(self) -> None:
        document = self.cases["shapes"]
        bar, _, card = document["root"]["children"]
        image, findings = self.draw(document)
        self.assertEqual(findings, [])
        for got, want in zip(image.rows[25][5], (136, 144, 153, 255)):
            self.assertAlmostEqual(got, want, delta=2, msg="a translucent fill is blended")
        bar["properties"]["paint"]["backgroundColor"] = "#0000ff"
        card["children"][0]["properties"]["paint"] = {"backgroundColor": "#00ff00"}
        rows = self.draw(document)[0].rows
        red, green, blue, white = (255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255), (255,) * 4
        for x, y, colour, what in (
            (100, 145, blue, "the bar is turned upright"), (60, 100, white, "the bar is not drawn unturned"),
            (92, 75, blue, "the bar turns about its centre"), (108, 75, blue, "the bar keeps its thickness"),
            (112, 100, white, "the bar is no wider"), (100, 152, white, "the bar is no longer"),
            (100, 40, red, "the ellipse is filled"), (125, 13, white, "the ellipse is round"),
            (25, 25, green, "the card's child is drawn"), (48, 25, green, "up to the card's edge"),
            (52, 40, red, "and is clipped to it"), (0, 0, white, "with rounded corners"),
        ):
            self.assertEqual(rows[y][x], colour, what)

    def test_text_is_painted_and_missing_glyphs_are_listed(self) -> None:
        document = self.cases["text"]
        document["root"]["children"].pop()
        image, findings = self.draw(document)
        self.assertEqual(image.text_lines(), 2)
        self.assertEqual({p[:3] for row in image.rows for p in row if p[3] == 255}, {(0, 0, 255)})
        self.assertEqual(len(findings), 1, findings)
        self.assertTrue(findings[0].startswith("[warning] VELLUM_TEXT_GLYPH_MISSING at renderer/1:46 text: "))
        self.assertIn("U+1F600", findings[0])

        def ink(picture: Image) -> tuple[int, int]:
            """The last column with ink in the first line, and its painted pixels."""
            found = [x for row in picture.rows[:28] for x, pixel in enumerate(row) if pixel[3] > 127]
            return max(found), len(found)

        style = document["root"]["children"][0]["properties"]["text"]
        right, pixels = ink(image)
        style["letterSpacing"] = 0
        tight = self.draw(document)[0]
        self.assertAlmostEqual(right - ink(tight)[0], 7, delta=1, msg="each of 8 letters is a pixel apart")
        style["fontWeight"] = 400
        self.assertGreater(ink(tight)[1], ink(self.draw(document)[0])[1] * 1.2, "bold text has more ink")

        fonts = self.cases["fonts"]
        node = fonts["root"]["children"][0]
        del fonts["root"]["children"][1:]
        inter = self.draw(fonts)[0].rows
        node["properties"]["text"]["fontFamily"] = "IBM Plex Mono"
        plex, findings = self.draw(fonts)
        self.assertEqual(plex.rows, inter)
        self.assertTrue(any("IBM Plex Mono is not packaged; the text is drawn in Inter" in f for f in findings))
        node["properties"]["text"]["fontFamily"] = "Jost"
        self.assertNotEqual(self.draw(fonts)[0].rows, inter)

    def test_every_finding_is_shown(self) -> None:
        fonts = [("warning", "VELLUM_NODE_CONTENT_DROPPED", "", "source.provenance.fontFamilyAssets"),
                 ("info", "VELLUM_STYLE_DROPPED", "renderer/1:83", "properties.text.fontWeight")]
        for name, expected in (("fonts", fonts), ("unlowered", None)):
            with self.subTest(name):
                shown = self.draw(self.cases[name])[1]
                done = self.scene(self.cases[name], "--json")
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                result = json.loads(done.stdout)
                self.assertTrue(result["ok"])
                found = result["diagnostics"]
                self.assertEqual(shown, [f"[{d['severity']}] {d['code']} at {d['node'] or '<document>'} "
                                         f"{d['property']}: {d['message']}" for d in found])
                if expected:
                    self.assertEqual([(d["severity"], d["code"], d["node"], d["property"]) for d in found], expected)
                else:
                    # Every node of this document has something that is not drawn.
                    self.assertEqual({d["node"] for d in found}, {f"renderer/1:{n}" for n in range(49, 57)})

    def test_another_size_follows_the_resize_constraints(self) -> None:
        colours = ("#ff0000", "#00ff00", "#0000ff", "#000000", "#ff00ff", "#00ffff")
        for size, panel, expected in (
            ((200, 100), (10, 70, 180), [(10, 10, 20, 10), (170, 10, 20, 10), (90, 45, 20, 10), (180, 75, 5, 10),
                                         (40, 20, 40, 10), (10, 30, 10, 30)]),
            ((300, 160), (10, 130, 280), [(10, 10, 20, 10), (270, 10, 20, 10), (140, 75, 20, 10), (280, 135, 5, 10),
                                          (60, 32, 60, 16), (10, 30, 10, 90)]),
            ((160, 100), (10, 70, 140), [(10, 10, 20, 10), (130, 10, 20, 10), (70, 45, 20, 10), (140, 75, 5, 10),
                                         (32, 20, 32, 10), (10, 30, 10, 30)]),
        ):
            with self.subTest(size):
                image, findings = self.draw(self.cases["resize"], "--width", str(size[0]), "--height", str(size[1]))
                self.assertEqual((image.width, image.height, findings), (*size, []))
                self.assertEqual([image.box(colour) for colour in colours], expected)
                left, top, width = panel
                yellow = [x for x, pixel in enumerate(image.rows[top]) if pixel == (255, 255, 0, 255)]
                self.assertEqual(yellow, list(range(left, left + width)))
                self.assertNotEqual(image.rows[top - 1][left], (255, 255, 0, 255))

        flow = self.cases["grow"]
        for child, colour in zip(flow["root"]["children"], colours):
            child["properties"]["paint"] = {"backgroundColor": colour}
        image, _ = self.draw(flow, "--width", "600", "--height", "200")
        self.assertEqual([image.box(colour) for colour in colours[:3]],
                         [(0, 80, 40, 40), (60, 90, 480, 20), (560, 170, 40, 30)])
        flow["root"]["extensions"]["dev.vellum.figma-plugin.v1"]["unmaterialized"]["style"] = {"max_width": 400}
        image, findings = self.draw(flow, "--width", "600", "--height", "200")
        self.assertEqual(image.box("#00ff00"), (60, 90, 480, 20))
        self.assertEqual(len(findings), 1, findings)
        self.assertIn("outside the root's own limits", findings[0])

        self.assertEqual(self.draw(self.cases["reflow"])[0].text_lines(), 1)
        self.assertEqual(self.draw(self.cases["reflow"], "--width", "100", "--height", "100")[0].text_lines(), 2)
        doubled = self.draw(self.cases["resize"], "--scale", "2")[0]
        self.assertEqual((doubled.width, doubled.box("#0000ff")), (400, (180, 90, 40, 20)))

    def test_pulp_font_goldens(self) -> None:
        """Pulp's digests from test_font_rendering_goldens.cpp, to its 5%.

        FreeType on Linux and DirectWrite on Windows draw the edges of the same
        letters lighter than CoreText, so each has its own pair; Pulp has one for
        Linux too. Enlarged 8 times the edges hardly count, and the text must then
        fill the same box everywhere, to a quarter pixel. A different font does not.

        Its third string, Japanese in Inter, is left out: it does not match.
        """
        hello, mono = {"linux": ((197, 23436), (332, 34617)), "win32": ((194, 24748), (286, 38121))}.get(
            sys.platform, ((210, 30518), (355, 47560)))
        for index, size, ascent, descent, (ink, darkness), box in (
            (0, 14, 0.96875, 0.2412, hello, (5.125, 11.5, 37.125, 22.125)),
            (2, 12, 1.02, 0.3, mono, (5.0, 12.75, 82.25, 21.75)),
        ):
            document = self.cases["fonts"]
            node = json.loads(json.dumps(document["root"]["children"][index]))
            with self.subTest(node["text"]):
                # Black on white from x 4, on a baseline at 22, as Pulp draws it.
                baseline = (20 + size * (ascent - descent)) / 2
                node["properties"]["layout"] = {"x": 4, "y": 22 - baseline}
                node["properties"]["text"]["color"] = "#000000"
                node["extensions"]["dev.vellum.figma-plugin.v1"]["unmaterialized"]["style"]["line_height"] = 20
                root = {**document["root"], "children": [node]}
                root["properties"] = {"layout": {"width": 128, "height": 32}, "paint": {"backgroundColor": "#ffffff"}}
                rows = self.draw({**document, "root": root})[0].rows
                self.assertEqual((len(rows[0]), len(rows)), (128, 32))
                reds = [pixel[0] for row in rows for pixel in row]
                drawn = (sum(red < 255 for red in reds), sum(255 - red for red in reds))
                self.assertAlmostEqual(drawn[0], ink, delta=ink * 0.05, msg=f"drew {drawn}")
                self.assertAlmostEqual(drawn[1], darkness, delta=darkness * 0.05, msg=f"drew {drawn}")
                enlarged = self.draw({**document, "root": root}, "--scale", "8")[0].rows
                xs = [x for row in enlarged for x, pixel in enumerate(row) if pixel[0] < 255]
                ys = [y for y, row in enumerate(enlarged) if any(pixel[0] < 255 for pixel in row)]
                filled = (min(xs) / 8, min(ys) / 8, (max(xs) + 1) / 8, (max(ys) + 1) / 8)
                for found, expected in zip(filled, box):
                    self.assertAlmostEqual(found, expected, delta=0.25, msg=f"filled {filled}")

    def test_refusals_write_nothing(self) -> None:
        good = self.cases["shapes"]
        token = json.dumps(good).replace("#ffffff", "{color.surface}")
        for document, code in (("{", "VELLUM_INVALID_DESIGN_IR"), (token, "VELLUM_INVALID_TOKEN_REFERENCE")):
            done = self.scene(document)
            self.assertEqual(done.returncode, 1)
            self.assertIn(f"[error] {code} at ", done.stderr)
            result = json.loads(self.scene(document, "--json").stdout)
            self.assertFalse(result["ok"])
            self.assertEqual(result["diagnostics"][0]["code"], code)
        huge = self.scene(good, "--scale", "1e6")
        self.assertEqual(huge.returncode, 1)
        self.assertIn("Error: cannot draw", huge.stderr)
        for args in (("--width", "10"), ("--width", "0", "--height", "10"), ("--scale", "nan"), ("--scale",),
                     ("--width", "10px", "--height", "10"), ("--unknown",), ("second.json",)):
            self.assertEqual(self.scene(good, *args).returncode, 2, args)
        self.assertFalse(self.out.exists())
        missing = self.root / "missing" / "scene.png"
        unwritable = self.scene(good, "--out", str(missing))
        self.assertEqual((unwritable.returncode, missing.exists()), (1, False))
        self.assertIn("cannot write", unwritable.stderr)


if __name__ == "__main__":
    unittest.main()
