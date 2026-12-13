#!/usr/bin/env python3

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import unittest


PATH = Path(__file__).with_name("readme_lint.py")
sys.path.insert(0, str(PATH.parent))
SPEC = importlib.util.spec_from_file_location("readme_lint", PATH)
assert SPEC and SPEC.loader
readme_lint = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(readme_lint)


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.readme = readme_lint.README.read_text(encoding="utf-8")
        cls.features = (readme_lint.ROOT / "docs/features.md").read_text(encoding="utf-8")
        cls.platforms = (readme_lint.ROOT / "docs/status/platforms.md").read_text(encoding="utf-8")
        cls.quick_start = (readme_lint.ROOT / "docs/getting-started.md").read_text(encoding="utf-8")

    def test_pulp_claims_stay_within_the_documented_integration_boundary(self) -> None:
        self.assertIn("PluginViewHost", self.features)
        for document in (self.readme, self.features):
            for claim in ("default UI", "PULP_UI", "stages that SDK", "configure finds or fetches",
                          "format adapters", "Pulp builds without Vellum", "/pulp/blob/main/"):
                with self.subTest(claim=claim):
                    self.assertNotIn(claim, document)

    def test_opening_states_what_vellum_is_before_anything_else(self) -> None:
        opening = " ".join(self.readme.split("\n## ", 1)[0].split("\n\n", 1)[1].split())
        self.assertIn("fast GPU graphics", opening)
        self.assertIn("where you don't want a web browser inside your app", opening)
        above_the_fold = self.readme.split("\n## How it works\n", 1)[0]
        self.assertNotEqual(above_the_fold, self.readme)
        for internal in ("Graphite", "Dawn", "mirror", "receipt", "observatory"):
            with self.subTest(internal=internal):
                self.assertNotIn(internal, above_the_fold)

    def test_origin_states_platform_reach_as_an_aim(self) -> None:
        origin = " ".join(readme_lint.section(self.readme, "Why Vellum exists").split())
        self.assertIn("It aims to serve desktop apps, plug-ins, the web and mobile", origin)
        self.assertNotIn("designed to serve", origin)

    def test_import_list_names_only_routes_the_support_manifest_offers(self) -> None:
        sys.path.insert(0, str(readme_lint.ROOT / "tools/agent_instructions"))
        from verify import source_channels
        channel = source_channels(readme_lint.ROOT / "product/source-support.yaml")
        why = " ".join(readme_lint.section(self.readme, "Why use it").split())
        bullet = next(item for item in why.split(" - ") if "Bring your design" in item)
        self.assertEqual(channel["figma"], "supported")
        self.assertIn("Figma frames exported by the Pulp Figma plugin", bullet)
        experimental = {"Pencil": "pencil", "v0": "v0", "Stitch": "stitch",
                        "DESIGN.md": "designmd", "SVG": "preconverted-svg"}
        for label, source in experimental.items():
            with self.subTest(label=label):
                self.assertIn(label, bullet)
                self.assertEqual(channel[source], "experimental")
        self.assertIn("are experimental", bullet)
        unavailable_labels = {"html": "HTML", "claude-design": "Claude Design",
                              "illustrator": "Illustrator", "react-project": "React",
                              "figma-rest": "REST", "figma-file": "Figma file"}
        for source, state in channel.items():
            if state != "unavailable":
                continue
            with self.subTest(source=source):
                self.assertIn(source, unavailable_labels, "name the README label for this route")
                self.assertNotIn(unavailable_labels[source], why)

    def test_capture_architecture_says_the_routes_are_not_shipped(self) -> None:
        how = " ".join(readme_lint.section(self.readme, "How it works").split())
        self.assertIn("For HTML/CSS and Claude Design, the importer renders the page once in "
                      "headless Chrome to capture exact layout and styles.", how)
        self.assertIn("Chrome runs only at import time and never ships in your app.", how)
        sys.path.insert(0, str(readme_lint.ROOT / "tools/agent_instructions"))
        from verify import source_channels
        channel = source_channels(readme_lint.ROOT / "product/source-support.yaml")
        if "unavailable" in (channel["html"], channel["claude-design"]):
            self.assertIn("These two routes are not shipped yet.", how)
        self.assertIn("[import guide](docs/cli/import-reimport.md)", how)
        guide = (readme_lint.ROOT / "docs/cli/import-reimport.md").read_text(encoding="utf-8")
        illustrator = readme_lint.section(guide, "Illustrator conversion")
        self.assertIn("Poppler's", illustrator)
        capture = " ".join(guide.split("## Claude Design and local HTML capture", 1)[1].split())
        self.assertIn("An arbitrary React project has no importer.", capture)
        self.assertIn("until a real browser and native Skia/Dawn output are verified in the same run.", capture)

    def test_status_scopes_the_web_target(self) -> None:
        status = " ".join(readme_lint.section(self.readme, "Status").split())
        self.assertIn("macOS on Apple silicon", status)
        self.assertIn("Canvas2D rather than the GPU", status)

    def test_native_output_and_renderer_claims_link_to_sources(self) -> None:
        features = self.features
        self.assertEqual(re.findall(r"^## (.+)$", features, re.M), ["Build UIs", "Draw", "Check"])
        for destination in (
            "cli/import-reimport.md#baked-c-and-swiftui-views",
            "../framework/core/render/include/vellum/render/gpu_capabilities.hpp",
            "../tools/framework-tests/gpu_capabilities_test.cpp",
            "../framework/core/canvas/include/vellum/canvas/canvas.hpp",
            "../framework/core/canvas/src/named_shader_effects.hpp",
            "../DEPENDENCIES.md#active-renderer-dependency",
            "../framework/core/canvas/src/skia_canvas_text.cpp",
            "../framework/core/canvas/include/vellum/canvas/emoji_segmenter.hpp",
            "../framework/core/canvas/include/vellum/canvas/bundled_fonts.hpp",
            "../framework/core/canvas/include/vellum/canvas/font_options.hpp",
        ):
            with self.subTest(destination=destination):
                self.assertIn(f"]({destination})", features)
                path = destination.split("#", 1)[0]
                self.assertTrue((readme_lint.ROOT / "docs" / path).resolve().exists())

    def test_review_summary_scopes_pngs_generated_drift_and_code(self) -> None:
        features = " ".join(self.features.split())
        for claim in (
            "[capture PNGs](cli/capture.md)",
            "source-built [`vellum-design-ab`](../tools/fidelity/README.md)",
            "[on the host you ship](plugin-editor-performance.md#measuring)",
            "reports deterministic generated-file drift.",
            "Use Git diffs to review code changes.",
            "#remotion-composition)",
            "optional Remotion review clips outside the Vellum SDK.",
        ):
            with self.subTest(claim=claim):
                self.assertIn(claim, features)

    def test_published_sdk_feature_list_scopes_the_native_app_engine(self) -> None:
        features = self.features
        scripted_ui = next(item for item in features.split("\n\n") if "`@vellum/ui`" in item)
        scripted_ui = " ".join(scripted_ui.split())
        self.assertIn("macOS app host runs JavaScriptCore through `Vellum::Authoring`.", scripted_ui)
        self.assertIn("Mirror builds can use [Three.js](../assets/threejs/README.md) and opt into "
                      "[V8](../DEPENDENCIES.md#optional-v8-provider)", scripted_ui)
        self.assertNotIn("QuickJS", features)

    def test_documented_macos_floors_match_the_app_and_library_sources(self) -> None:
        root = readme_lint.ROOT
        backend = (root / "cli/vellum_native_backend.py").read_text(encoding="utf-8")
        cmake = (root / "CMakeLists.txt").read_text(encoding="utf-8")
        self.assertIn('"LSMinimumSystemVersion": MACOS_MINIMUM_VERSION', backend)
        app_minimum = re.findall(r'^MACOS_MINIMUM_VERSION = "([0-9.]+)"$', backend, re.M)
        library_minimum = re.findall(
            r'^set\(VELLUM_MACOS_DEPLOYMENT_TARGET "([0-9.]+)"\)$', cmake, re.M,
        )
        self.assertEqual(len(app_minimum), 1)
        self.assertEqual(len(library_minimum), 1)
        quick_start = " ".join(self.quick_start.replace("`", "").split())
        self.assertIn(f"CMake libraries built from current source target macOS {library_minimum[0]} or later.",
                      quick_start)
        macos_row = next(
            line for line in self.platforms.splitlines()
            if line.startswith("| macOS on Apple silicon | shipped |")
        )
        what_ships = macos_row.split("|")[3]
        self.assertIn(
            "[Vellum v0.2.6](https://github.com/Generous-Corp/vellum/releases/tag/v0.2.6)",
            what_ships,
        )
        self.assertIn(f"CLI-generated `.app` bundles require macOS {app_minimum[0]} or later.", macos_row)
        self.assertNotIn("The installer and", macos_row)
        guide = (root / "docs/cli/install-artifact.md").read_text(encoding="utf-8")
        self.assertIn(f"Current source's CLI-generated `.app` bundles require macOS {app_minimum[0]} or later.", guide)
        self.assertNotIn("refuses older hosts", guide)

    def test_installer_example_uses_the_tagged_cmake_floor(self) -> None:
        root = readme_lint.ROOT
        guide = (root / "docs/cli/install-artifact.md").read_text(encoding="utf-8")
        tag = re.search(r"^ +gh release download (v[0-9.]+)", guide, re.M)
        self.assertIsNotNone(tag)
        from published_release_fixture import TAG, tagged_blob
        self.assertEqual(tag[1], TAG)
        cmake = tagged_blob("CMakeLists.txt").decode()
        floors = re.findall(r'^\s*set\(CMAKE_OSX_DEPLOYMENT_TARGET "([0-9.]+)"', cmake, re.M)
        self.assertEqual(len(floors), 1)
        prose = " ".join(guide.split())
        self.assertIn("CMake library deployment targets vary by release.", prose)
        self.assertIn(f"The `{tag[1]}` SDK in this example targets macOS {floors[0]} or later.", prose)

    def test_published_source_prerequisite_matches_ci_checkout(self) -> None:
        from published_release_fixture import ROOT, TAG, tagged_blob
        for name in ("product-quality.yml", "readme-quick-start.yml"):
            workflow = (ROOT / ".github/workflows" / name).read_text()
            checkout = workflow.split("uses: actions/checkout@", 1)[1].split("      - name:", 1)[0]
            self.assertIn("fetch-depth: 0", checkout)
            self.assertIn("persist-credentials: false", checkout)
        # A fresh full-history checkout obtains the same tag source without
        # depending on the test process's working directory or branch.
        with tempfile.TemporaryDirectory() as directory:
            clone = Path(directory) / "repo"
            subprocess.run(["git", "clone", "--shared", "--no-checkout", str(ROOT), str(clone)],
                           check=True, capture_output=True)
            self.assertEqual(subprocess.check_output(
                ["git", "rev-parse", "--is-shallow-repository"], cwd=clone, text=True).strip(), "false")
            self.assertEqual(tagged_blob("scripts/install.sh", clone), tagged_blob("scripts/install.sh"))
            self.assertEqual(tagged_blob("CMakeLists.txt", clone), tagged_blob("CMakeLists.txt"))
            subprocess.run(["git", "update-ref", "-d", f"refs/tags/{TAG}"], cwd=clone, check=True)
            with self.assertRaisesRegex(ValueError, "git fetch origin tag v0.1.6"):
                tagged_blob("CMakeLists.txt", clone)

    def test_quick_start_documents_the_release_bound_and_exact_version_install(self) -> None:
        limit = re.search(r"--limit ([0-9]+) --json tagName", self.quick_start)
        self.assertIsNotNone(limit)
        prose = " ".join(self.quick_start.split())
        self.assertIn(f"up to {limit[1]} recent releases, excluding drafts and prereleases", prose)
        self.assertIn(
            "[exact-version install instructions](cli/install-artifact.md#tagged-release-installation)",
            prose,
        )
        readme = " ".join(readme_lint.section(self.readme, "Getting started").split())
        self.assertIn("[Getting started](docs/getting-started.md)", readme)
        self.assertIn(
            "[exact-version install instructions](docs/cli/install-artifact.md#tagged-release-installation)",
            readme,
        )

    def test_release_install_docs_require_immutable_sdk_assets(self) -> None:
        guide = (readme_lint.ROOT / "docs/cli/install-artifact.md").read_text(encoding="utf-8")
        for document in (self.quick_start, guide):
            prose = " ".join(document.split())
            with self.subTest(document=document.splitlines()[0]):
                self.assertIn("published, immutable SDK release", prose)
                self.assertIn(
                    "`vMAJOR.MINOR.PATCH` tag and the required assets (`install.sh`, "
                    "`install_core.py`, `SHA256SUMS`, and the target SDK archive)",
                    prose,
                )
                self.assertNotIn("any tag", prose)
        examples = guide.split("## Tagged-release installation", 1)[1].split("\n## ", 1)[0]
        versions = re.findall(r'install\.sh"? --version (\S+)', examples)
        self.assertEqual(len(versions), 2)
        self.assertRegex(versions[0], r"^[0-9]+\.[0-9]+\.[0-9]+$")
        self.assertEqual(versions, [versions[0]] * 2)
        official_base = "https://github.com/Generous-Corp/vellum/releases/download"
        invocations = re.findall(r'install\.sh"? --version [^\n]* \\\n(?:\s*--install-dir "[^"]+" \\\n)?\s*--release-base-url (\S+)', examples)
        self.assertEqual(invocations, [official_base] * 2)
        for command, count in (("download", 2), ("verify-asset", 3)):
            tags = re.findall(rf"gh release {command} (\S+)", examples)
            self.assertEqual(tags, [f"v{versions[0]}"] * count)

    def test_app_guide_scopes_the_renderer_requirement_to_macos(self) -> None:
        guide = (readme_lint.ROOT / "docs/app-project.md").read_text(encoding="utf-8")
        prose = " ".join(guide.split())
        self.assertIn("Native macOS application commands require the pinned renderer", prose)
        self.assertIn("`capabilities.targets`", prose)
        self.assertIn(
            "A complete WebAssembly payload supports `--target web` without the native renderer.",
            prose,
        )
        self.assertIn("`build` and `package` produce a static site.", prose)
        self.assertIn("`test` requires Chrome.", prose)
        self.assertIn("`run` gives local serving instructions", prose)
        self.assertIn("`--json` includes the serve command.", prose)
        self.assertIn("Web capture requires a capture backend and a compatible browser.", prose)
        self.assertNotIn("only import and reimport", prose)
        self.assertIn("With a runnable target in the installed SDK, `vellum create`", prose)

    def test_app_guide_uses_the_imported_starter_scenario(self) -> None:
        root = readme_lint.ROOT
        guide = (root / "docs/app-project.md").read_text(encoding="utf-8")
        walkthrough = guide.split("```sh\n", 1)[1].split("\n```", 1)[0]
        commands = [shlex.split(line) for line in walkthrough.splitlines()]
        create = commands[0]
        self.assertEqual(create[:2], ["vellum", "create"])
        self.assertIn("--from", create)
        source_type, source = create[create.index("--from") + 1:create.index("--from") + 3]
        self.assertEqual(source_type, "figma")
        self.assertTrue(source.endswith(".pulp.zip"))
        self.assertFalse(any(command[:2] in (["vellum", "import"], ["vellum", "reimport"])
                             for command in commands))

        starter = root / "templates/basic"
        scenario = json.loads((starter / "tests/scenarios/smoke.json.template").read_text(encoding="utf-8"))
        for verb in ("test", "capture"):
            with self.subTest(verb=verb):
                command = next(command for command in commands
                               if command[:2] == ["vellum", verb] and "--scenario" in command)
                self.assertEqual(command[command.index("--scenario") + 1], scenario["name"])
        montage = next(command for command in commands if "--matrix" in command)
        matrix_path = montage[montage.index("--matrix") + 1]
        matrix = json.loads((starter / f"{matrix_path}.template").read_text(encoding="utf-8"))
        self.assertEqual({capture["scenario"] for capture in matrix["captures"]}, {scenario["name"]})

    def test_app_guide_scopes_create_launch_and_links_web_serving(self) -> None:
        root = readme_lint.ROOT
        guide = (root / "docs/app-project.md").read_text(encoding="utf-8")
        prose = " ".join(guide.split())
        self.assertIn("On macOS, pass `--run` to launch the app after validation.", prose)
        self.assertIn(
            "[`vellum run --target web`](web/browser-wasm-proof.md#installed-application-lane)",
            prose,
        )
        web_guide = (root / "docs/web/browser-wasm-proof.md").read_text(encoding="utf-8")
        installed = web_guide.split("## Installed application lane\n", 1)[1].split("\n## ", 1)[0]
        self.assertIn("vellum run --target web", installed)
        servers = re.findall(r"`(python3 -m http\.server [^`]+)`", installed)
        self.assertEqual([shlex.split(command) for command in servers], [
            ["python3", "-m", "http.server", "8000", "--bind", "127.0.0.1", "--directory", "DIR"],
        ])

    def test_repository_readme(self) -> None:
        readme_lint.validate(self.readme)

    def test_title_negative_control(self) -> None:
        self.assertTrue(self.readme.startswith("# Vellum\n\n"))
        changed = self.readme.replace("# Vellum\n", "# Vellum SDK\n", 1)
        with self.assertRaisesRegex(readme_lint.Error, "title"):
            readme_lint.validate(changed)

    def test_section_order_negative_control(self) -> None:
        changed = self.readme.replace(
            "## Status\n",
            "## __swap__\n",
            1,
        ).replace(
            "## Getting started\n",
            "## Status\n",
            1,
        ).replace(
            "## __swap__\n",
            "## Getting started\n",
            1,
        )
        self.assertNotEqual(changed, self.readme)
        with self.assertRaisesRegex(readme_lint.Error, "section order"):
            readme_lint.validate(changed)

    def test_boundary_negative_control(self) -> None:
        self.assertEqual(self.readme.count("audio DesignIR extensions"), 1)
        changed = self.readme.replace("audio DesignIR extensions", "format extensions", 1)
        with self.assertRaisesRegex(readme_lint.Error, "boundary"):
            readme_lint.validate(changed)

    def test_forbidden_claim_negative_control(self) -> None:
        changed = self.readme.replace(
            "# Vellum\n\n",
            "# Vellum\n\nVellum imports arbitrary web apps. ",
            1,
        )
        self.assertNotEqual(changed, self.readme)
        with self.assertRaisesRegex(readme_lint.Error, "forbidden claim"):
            readme_lint.validate(changed)


if __name__ == "__main__":
    unittest.main(verbosity=2)
