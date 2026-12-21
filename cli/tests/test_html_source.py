from __future__ import annotations

import json
import os
from unittest import mock
from pathlib import Path
import re
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "cli"))
import vellum_html_source as html_source
from vellum_html_source import (
    CLAUDE_SCRIPT_TYPES,
    HTMLSourceError,
    MAX_DEPENDENCIES,
    MAX_DESIGN_SYSTEM_DEPTH,
    MAX_DESIGN_SYSTEM_DIRECTORIES,
    MAX_SCAN_BYTES,
    MAX_DEPENDENCY_BYTES,
    discover_dependencies,
    fingerprint_html,
    stage_html_source,
)
sys.path.pop(0)

DETECTION_MANIFEST = REPO / "product" / "source-detection.json"
CLAUDE_FIXTURE = REPO / "fixtures" / "source-detection" / "claude" / "2024.10" / "example.html"
# A Claude Design export as the bundler writes it: the template script is the
# only sign of its producer. Nothing here says "claude" or "anthropic".
BUNDLER_EXPORT = (
    '<!DOCTYPE html><html><head><title>Board</title></head><body>'
    '<div id="root"></div>'
    '<script type="{script_type}">{{"html":"<main></main>"}}</script>'
    '</body></html>'
)


class HTMLSourceTests(unittest.TestCase):
    def write_fixture(self, root: Path, *, claude: bool = False) -> Path:
        (root / "assets").mkdir(parents=True)
        (root / "assets" / "hero.svg").write_text("<svg></svg>\n", encoding="utf-8")
        (root / "assets" / "texture.svg").write_text("<svg id=texture></svg>\n", encoding="utf-8")
        (root / "app.js").write_text("document.body.dataset.ready = 'yes';\n", encoding="utf-8")
        marker = '<meta name="generator" content="Claude Design export">' if claude else ""
        body_marker = ' data-claude-component="board"' if claude else ""
        html = f'''<!doctype html><html><head>{marker}<link rel="stylesheet" href="styles.css"></head>
<body{body_marker}><img src="assets/hero.svg"><script src="app.js"></script></body></html>'''
        (root / "styles.css").write_text("body { color: #123456; background: url('assets/texture.svg'); }\n", encoding="utf-8")
        path = root / ("claude-board.html" if claude else "board.html")
        path.write_text(html, encoding="utf-8")
        return path

    def test_generic_and_claude_fingerprints_are_distinct(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            generic_root = root / "generic"
            claude_root = root / "claude"
            generic = fingerprint_html(self.write_fixture(generic_root))
            claude = fingerprint_html(self.write_fixture(claude_root, claude=True))
            self.assertEqual(generic["fingerprint"], "generic-html-v1")
            self.assertEqual(claude["fingerprint"], "claude-design-v1")
            self.assertIn("attribute:data-claude-component", claude["markers"])
            self.assertEqual(len(discover_dependencies(generic_root / "board.html", generic)), 4)

    def test_staging_is_contained_and_records_hashes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.write_fixture(root / "source")
            receipt = stage_html_source(source, root / "staged")
            self.assertEqual(receipt["entry"], "board.html")
            self.assertEqual(len(receipt["dependencies"]), 4)
            self.assertTrue((root / "staged" / "assets" / "hero.svg").is_file())
            self.assertTrue((root / "staged" / "assets" / "texture.svg").is_file())
            self.assertEqual((root / "staged" / "board.html").read_bytes(), source.read_bytes())

    def test_remote_and_data_references_are_not_local_dependencies(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "remote.html"
            source.write_text(
                '<script src="https://example.invalid/app.js"></script>'
                '<img src="data:image/png;base64,AAAA">', encoding="utf-8",
            )
            fingerprint = fingerprint_html(source)
            self.assertEqual(discover_dependencies(source, fingerprint), [])

    def test_traversal_and_symlink_dependencies_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "unsafe.html"
            source.write_text('<script src="../outside.js"></script>', encoding="utf-8")
            with self.assertRaises(HTMLSourceError):
                discover_dependencies(source, fingerprint_html(source))
            (root / "outside.js").write_text("bad", encoding="utf-8")
            safe = root / "safe"
            safe.mkdir()
            safe_source = safe / "unsafe.html"
            safe_source.write_text('<script src="link.js"></script>', encoding="utf-8")
            try:
                (safe / "link.js").symlink_to(root / "outside.js")
            except OSError:
                self.skipTest("symbolic links unavailable")
            with self.assertRaises(HTMLSourceError):
                discover_dependencies(safe_source, fingerprint_html(safe_source))

    def test_css_relative_inline_and_srcset_dependencies_are_complete(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "css").mkdir()
            (root / "assets").mkdir()
            (root / "assets" / "css.svg").write_text("<svg css></svg>", encoding="utf-8")
            (root / "assets" / "inline.svg").write_text("<svg inline></svg>", encoding="utf-8")
            (root / "css" / "site.css").write_text(
                "body { background: url('../assets/css.svg'); }", encoding="utf-8",
            )
            source = root / "index.html"
            source.write_text(
                '<link rel="stylesheet" href="css/site.css">'
                '<style>.hero { background: url("assets/inline.svg"); }</style>'
                '<img srcset="data:image/png;base64,AAAA 1x, assets/inline.svg 2x">',
                encoding="utf-8",
            )
            paths = {item.path for item in discover_dependencies(source, fingerprint_html(source))}
            self.assertEqual(paths, {"css/site.css", "assets/css.svg", "assets/inline.svg"})

    def test_oversized_dependency_is_rejected_before_read(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dependency = root / "huge.bin"
            with dependency.open("wb") as handle:
                handle.truncate(MAX_DEPENDENCY_BYTES + 1)
            source = root / "index.html"
            source.write_text('<img src="huge.bin">', encoding="utf-8")
            with self.assertRaises(HTMLSourceError):
                discover_dependencies(source, fingerprint_html(source))

    def test_staging_rejects_a_symlink_entrypoint(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            real = root / "real.html"
            real.write_text("<p>real</p>", encoding="utf-8")
            link = root / "link.html"
            try:
                link.symlink_to(real)
            except OSError:
                self.skipTest("symbolic links unavailable")
            with self.assertRaises(HTMLSourceError):
                stage_html_source(link, root / "staged")

    def write_export(self, root: Path, script_type: str) -> Path:
        root.mkdir(parents=True, exist_ok=True)
        path = root / "export.html"
        path.write_text(BUNDLER_EXPORT.format(script_type=script_type), encoding="utf-8")
        return path

    def test_the_bundler_template_alone_identifies_a_claude_design_export(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            fingerprint = fingerprint_html(self.write_export(Path(temporary), "__bundler/template"))
            self.assertEqual(fingerprint["producer"], "claude-design")
            self.assertEqual(fingerprint["fingerprint"], "claude-design-v1")
            self.assertEqual(fingerprint["markers"], ["script-type:__bundler/template"])

    def test_component_export_requires_markup_and_component_suffix(self) -> None:
        cases = (
            ("Instrument.dc.html", '<x-dc><dc-import name="Panel"></dc-import></x-dc>', True),
            ("Panel.dc.html", '<x-dc><script type="text/x-dc" data-dc-script></script></x-dc>', True),
            ("Panel.dc.html", '<x-dc><div>Generic</div></x-dc>', False),
            ("Panel.dc.html", '<dc-import name="Panel"></dc-import>', False),
            ("Panel.html", '<x-dc><dc-import name="Panel"></dc-import></x-dc>', False),
        )
        for name, markup, expected in cases:
            with self.subTest(name=name, markup=markup), tempfile.TemporaryDirectory() as temporary:
                source = Path(temporary) / name
                source.write_text(markup, encoding="utf-8")
                result = fingerprint_html(source)
                self.assertEqual(result["producer"], "claude-design" if expected else "generic-html")

    def test_the_script_type_is_trimmed_and_compared_without_case(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            fingerprint = fingerprint_html(self.write_export(Path(temporary), " __Bundler/Template\t"))
            self.assertEqual(fingerprint["producer"], "claude-design")

    def test_the_first_of_duplicate_type_attributes_decides(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = self.write_export(root / "first", '__bundler/template" type="module')
            last = self.write_export(root / "last", 'module" type="__bundler/template')
            self.assertEqual(fingerprint_html(first)["producer"], "claude-design")
            self.assertEqual(fingerprint_html(last)["producer"], "generic-html")

    def test_any_other_script_type_leaves_the_export_generic(self) -> None:
        # Control for the two tests above: the same document with a different
        # script type carries no Claude sign at all.
        for script_type in ("__bundler/templates", "application/json", "module"):
            with self.subTest(script_type=script_type), tempfile.TemporaryDirectory() as temporary:
                fingerprint = fingerprint_html(self.write_export(Path(temporary), script_type))
                self.assertEqual(fingerprint["producer"], "generic-html")
                self.assertEqual(fingerprint["markers"], [])

    def test_the_fixture_is_identified_by_its_template_not_its_comment(self) -> None:
        text = CLAUDE_FIXTURE.read_text(encoding="utf-8")
        stripped = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
        stripped = re.sub(r"(?i)claude|anthropic", "Board", stripped)
        self.assertNotRegex(stripped, r"(?i)claude|anthropic")
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "example.html"
            source.write_text(stripped, encoding="utf-8")
            self.assertEqual(fingerprint_html(source)["producer"], "claude-design")

    def test_claude_script_types_match_the_detection_manifest(self) -> None:
        manifest = json.loads(DETECTION_MANIFEST.read_text(encoding="utf-8"))
        declared = {
            clause["value"].strip(" \t\r\n").casefold()
            for detected in manifest["imports"]["claude"]["detected-formats"]
            for clause in detected["fingerprint"]
            if clause.get("kind") == "html-script-type"
        }
        self.assertTrue(declared)
        self.assertEqual(set(CLAUDE_SCRIPT_TYPES), declared)


class ComponentBundleTests(unittest.TestCase):
    IMPORT = '<dc-import name="Instrument" profile="bowed"></dc-import>'

    def project(self, root: Path, entry: str | None = None) -> Path:
        (root / "Instrument.dc.html").write_text("<div>component</div>", encoding="utf-8")
        (root / "_runtime").mkdir()
        (root / "_runtime" / "support.js").write_text("globalThis.DCLogic = 1;", encoding="utf-8")
        (root / "sub").mkdir()
        (root / "sub" / "Deep.dc.html").write_text("<div>deep</div>", encoding="utf-8")
        (root / "notes.html").write_text("<p>unrelated</p>", encoding="utf-8")
        (root / "drafts").mkdir()
        (root / "drafts" / "old.html").write_text("<p>draft</p>", encoding="utf-8")
        (root / "secret.txt").write_text("do not stage", encoding="utf-8")
        source = root / "Bowed.dc.html"
        source.write_text(self.IMPORT if entry is None else entry, encoding="utf-8")
        return source

    def paths(self, source: Path) -> set[str]:
        return {item.path for item in discover_dependencies(source, fingerprint_html(source))}

    def test_a_component_import_stages_components_and_the_runtime_only(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = self.project(Path(temporary))
            self.assertEqual(self.paths(source), {
                "Instrument.dc.html", "sub/Deep.dc.html", "_runtime/support.js"})

    def test_component_images_are_staged_from_the_entry_root(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.project(root)
            (root / "sub" / "Deep.dc.html").write_text(
                '<img src="plate.svg"><img src="{{model.image}}">', encoding="utf-8")
            (root / "plate.svg").write_text("<svg/>", encoding="utf-8")
            self.assertIn("plate.svg", self.paths(source))
            self.assertNotIn("secret.txt", self.paths(source))

    def test_without_a_component_import_nothing_extra_is_staged(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = self.project(Path(temporary), entry="<p>plain</p>")
            self.assertEqual(self.paths(source), set())

    def test_an_import_in_a_local_script_stages_the_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.project(root, entry='<script src="boot.js"></script>')
            (root / "boot.js").write_text(f"document.write('{self.IMPORT}')", encoding="utf-8")
            self.assertIn("Instrument.dc.html", self.paths(source))

    def test_hidden_files_and_directories_are_not_staged(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.project(root)
            (root / ".hidden").mkdir()
            (root / ".hidden" / "X.dc.html").write_text("x", encoding="utf-8")
            (root / "_runtime" / ".env").write_text("x", encoding="utf-8")
            self.assertEqual(self.paths(source), {
                "Instrument.dc.html", "sub/Deep.dc.html", "_runtime/support.js"})

    def test_a_symlinked_directory_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "project"
            root.mkdir()
            source = self.project(root)
            outside = Path(temporary) / "outside"
            outside.mkdir()
            (outside / "Evil.dc.html").write_text("x", encoding="utf-8")
            (root / "link").symlink_to(outside, target_is_directory=True)
            with self.assertRaises(HTMLSourceError):
                self.paths(source)

    def test_the_walk_is_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.project(root)
            with mock.patch.object(html_source, "MAX_COMPONENT_WALK_ENTRIES", 3):
                with self.assertRaises(HTMLSourceError):
                    self.paths(source)


class DesignSystemRootTests(unittest.TestCase):
    def write_project(self, root: Path, declaration: str, *, inline: bool = True) -> Path:
        ds = root / "project" / "_ds" / "tokens"
        ds.mkdir(parents=True)
        (ds / "colors.json").write_text("{}", encoding="utf-8")
        (ds / "nested").mkdir()
        (ds / "nested" / "type.css").write_text("p { color: red; }", encoding="utf-8")
        source = root / "project" / "index.html"
        if inline:
            source.write_text(f"<script>{declaration}</script>", encoding="utf-8")
        else:
            (root / "project" / "boot.js").write_text(declaration, encoding="utf-8")
            source.write_text('<script src="boot.js"></script>', encoding="utf-8")
        return source

    def paths(self, source: Path) -> set[str]:
        return {item.path for item in discover_dependencies(source, fingerprint_html(source))}

    def test_declared_design_system_directory_is_staged_recursively(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = self.write_project(Path(temporary), 'const dsBase = "_ds/tokens";')
            self.assertEqual(self.paths(source),
                             {"_ds/tokens/colors.json", "_ds/tokens/nested/type.css"})

    def test_declaration_in_a_nested_script_resolves_against_the_document(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.write_project(root, "")
            project = root / "project"
            (project / "js").mkdir()
            (project / "js" / "_ds" / "tokens").mkdir(parents=True)
            (project / "js" / "_ds" / "tokens" / "decoy.json").write_text("{}", encoding="utf-8")
            (project / "js" / "boot.js").write_text('var base = "_ds/tokens"', encoding="utf-8")
            source.write_text('<script src="js/boot.js"></script>', encoding="utf-8")
            self.assertEqual(self.paths(source), {
                "js/boot.js", "_ds/tokens/colors.json", "_ds/tokens/nested/type.css"})

    def test_a_root_relative_base_is_the_source_root(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = self.write_project(Path(temporary), 'const dsBase = "/_ds/tokens";')
            self.assertEqual(self.paths(source),
                             {"_ds/tokens/colors.json", "_ds/tokens/nested/type.css"})

    def test_without_a_base_declaration_nothing_extra_is_staged(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = self.write_project(Path(temporary), 'const other = "_ds/tokens";')
            self.assertEqual(self.paths(source), set())
            source.write_text('<script>const dsBase = "_ds/tokens";</script>', encoding="utf-8")
            self.assertEqual(len(self.paths(source)), 2)

    def test_missing_design_system_directory_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = self.write_project(
                Path(temporary), 'const absentBase = "_ds/absent"; const dsBase = "_ds/tokens";')
            self.assertEqual(self.paths(source),
                             {"_ds/tokens/colors.json", "_ds/tokens/nested/type.css"})

    def refused(self, declaration: str) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = self.write_project(Path(temporary), declaration)
            with self.assertRaises(HTMLSourceError):
                discover_dependencies(source, fingerprint_html(source))

    def test_a_network_path_base_is_refused(self) -> None:
        self.refused('const dsBase = "//host/_ds/tokens";')

    def test_a_base_that_normalizes_out_of_the_design_system_is_refused(self) -> None:
        self.refused('const dsBase = "_ds/../project/secrets";')

    def test_a_symlinked_root_segment_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.write_project(root, 'const dsBase = "_ds/link";')
            try:
                (root / "project" / "_ds" / "link").symlink_to(root / "project" / "_ds" / "tokens")
            except OSError:
                self.skipTest("symbolic links unavailable")
            with self.assertRaises(HTMLSourceError):
                discover_dependencies(source, fingerprint_html(source))

    def test_a_symlinked_subdirectory_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.write_project(root, 'const dsBase = "_ds/tokens";')
            try:
                (root / "project" / "_ds" / "tokens" / "dir").symlink_to(root, target_is_directory=True)
            except OSError:
                self.skipTest("symbolic links unavailable")
            with self.assertRaises(HTMLSourceError):
                discover_dependencies(source, fingerprint_html(source))

    def test_a_non_utf8_stylesheet_is_a_source_error(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.write_project(root, 'const dsBase = "_ds/tokens";')
            (root / "project" / "_ds" / "tokens" / "bad.css").write_bytes(b"p { content: '\xff'; }")
            with self.assertRaises(HTMLSourceError):
                discover_dependencies(source, fingerprint_html(source))

    def test_the_tree_size_is_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.write_project(root, 'const dsBase = "_ds/tokens";')
            deep = root / "project" / "_ds" / "tokens"
            for index in range(MAX_DESIGN_SYSTEM_DEPTH + 2):
                deep /= f"d{index}"
            deep.mkdir(parents=True)
            with self.assertRaises(HTMLSourceError):
                discover_dependencies(source, fingerprint_html(source))

    def test_the_directory_count_is_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.write_project(root, 'const dsBase = "_ds/tokens";')
            for index in range(MAX_DESIGN_SYSTEM_DIRECTORIES + 1):
                (root / "project" / "_ds" / "tokens" / f"s{index}").mkdir()
            with self.assertRaises(HTMLSourceError):
                discover_dependencies(source, fingerprint_html(source))

    def test_an_unreadable_subdirectory_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.write_project(root, 'const dsBase = "_ds/tokens";')
            locked = root / "project" / "_ds" / "tokens" / "locked"
            locked.mkdir()
            locked.chmod(0)
            try:
                if os.access(locked, os.R_OK):
                    self.skipTest("permissions are not enforced for this user")
                with self.assertRaises(HTMLSourceError):
                    discover_dependencies(source, fingerprint_html(source))
            finally:
                locked.chmod(0o755)

    def test_only_component_html_and_visible_files_are_staged(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.write_project(root, 'const dsBase = "_ds/tokens";')
            tokens = root / "project" / "_ds" / "tokens"
            (tokens / "page.html").write_text("<p>other</p>", encoding="utf-8")
            (tokens / "button.dc.html").write_text("<p>component</p>", encoding="utf-8")
            (tokens / ".hidden").write_text("x", encoding="utf-8")
            paths = self.paths(source)
            self.assertIn("_ds/tokens/button.dc.html", paths)
            self.assertNotIn("_ds/tokens/page.html", paths)
            self.assertNotIn("_ds/tokens/.hidden", paths)

    def test_an_oversized_design_system_file_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.write_project(root, 'const dsBase = "_ds/tokens";')
            with (root / "project" / "_ds" / "tokens" / "huge.bin").open("wb") as handle:
                handle.truncate(MAX_DEPENDENCY_BYTES + 1)
            with self.assertRaises(HTMLSourceError):
                discover_dependencies(source, fingerprint_html(source))

    def test_a_script_too_large_to_scan_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.write_project(root, "", inline=False)
            with (root / "project" / "boot.js").open("wb") as handle:
                handle.truncate(MAX_SCAN_BYTES + 1)
            with self.assertRaises(HTMLSourceError):
                discover_dependencies(source, fingerprint_html(source))

    def test_traversal_in_a_declared_base_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = self.write_project(Path(temporary), 'const dsBase = "../_ds/tokens";')
            with self.assertRaises(HTMLSourceError):
                discover_dependencies(source, fingerprint_html(source))

    def test_symlink_inside_the_design_system_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.write_project(root, 'const dsBase = "_ds/tokens";')
            (root / "secret.txt").write_text("x", encoding="utf-8")
            try:
                (root / "project" / "_ds" / "tokens" / "leak.txt").symlink_to(root / "secret.txt")
            except OSError:
                self.skipTest("symbolic links unavailable")
            with self.assertRaises(HTMLSourceError):
                discover_dependencies(source, fingerprint_html(source))

    def test_design_system_file_count_is_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.write_project(root, 'const dsBase = "_ds/tokens";')
            bulk = root / "project" / "_ds" / "tokens" / "bulk"
            bulk.mkdir()
            for index in range(MAX_DEPENDENCIES):
                (bulk / f"f{index}.txt").write_bytes(b"")
            with self.assertRaises(HTMLSourceError):
                discover_dependencies(source, fingerprint_html(source))

    def test_staging_copies_the_design_system(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.write_project(root, 'const dsBase = "_ds/tokens";')
            stage_html_source(source, root / "staged")
            self.assertTrue((root / "staged" / "_ds" / "tokens" / "nested" / "type.css").is_file())
