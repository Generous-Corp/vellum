#!/usr/bin/env python3

from __future__ import annotations

import importlib.util
from pathlib import Path
import shutil
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("verify_current_state_docs.py")
SPEC = importlib.util.spec_from_file_location("verify_current_state_docs", SCRIPT)
assert SPEC and SPEC.loader
verifier = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verifier)
ROOT = SCRIPT.parents[2]


class Tests(unittest.TestCase):
    def test_workflow_checks_documents_only_after_active_phase_resolution(self) -> None:
        workflow = (ROOT / ".github/workflows/provenance.yml").read_text(
            encoding="utf-8"
        )
        phase = workflow.index("- name: Resolve the exact authority lifecycle phase")
        documents = workflow.index("- name: Verify active repository documentation")
        self.assertGreater(documents, phase)
        self.assertIn(
            "if: steps.authority-phase.outputs.phase == 'active'",
            workflow[documents : documents + 240],
        )

    def test_repository_documents_match_active_state(self) -> None:
        verifier.verify_documents(ROOT)

    def test_stale_active_claim_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            required = {
                *verifier.ACTIVE_REQUIRED,
                "provenance/ownership-map.yaml",
                "provenance/pulp-observatory/provenance.lock",
                "provenance/pulp-extraction.json",
                "docs/architecture/gpu-boundary.md",
                "docs/cli/contract.md",
            }
            for relative in required:
                destination = root / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / relative, destination)
            readme = root / "README.md"
            readme.write_text(
                readme.read_text(encoding="utf-8")
                + "\nAuthority is not active.\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                verifier.VerificationError, "stale claim"
            ):
                verifier.verify_documents(root)

    def copy_document_set(self, root: Path) -> None:
        required = {
            *verifier.ACTIVE_REQUIRED,
            "provenance/ownership-map.yaml",
            "provenance/pulp-observatory/provenance.lock",
            "provenance/pulp-extraction.json",
            "docs/architecture/gpu-boundary.md",
            "docs/cli/contract.md",
        }
        for relative in required:
            destination = root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / relative, destination)

    def test_retired_release_claims_are_rejected(self) -> None:
        for stale in (
            "The following is the exact published, immutable `v0.1.7` release.",
            "gh release download v0.1.6 --repo danielraffel/vellum",
            "The source tree identifies as `0.1.8` and is unreleased.",
            "Once `v0.1.8` is published, the checkout installer installs it.",
            "./scripts/install.sh --version 0.1.8",
            "The source tree identifies as `0.1.9` and is unreleased.",
            "Once `v0.1.9` is published, the checkout installer installs it.",
            "./scripts/install.sh --version 0.1.9",
        ):
            with self.subTest(stale=stale), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                self.copy_document_set(root)
                verifier.verify_documents(root)
                readme = root / "README.md"
                readme.write_text(
                    readme.read_text(encoding="utf-8") + "\n" + stale + "\n",
                    encoding="utf-8",
                )
                with self.assertRaisesRegex(
                    verifier.VerificationError, "stale claim"
                ):
                    verifier.verify_documents(root)

    def test_missing_retirement_statement_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.copy_document_set(root)
            guide = root / "docs/cli/install-artifact.md"
            guide.write_text(
                guide.read_text(encoding="utf-8").replace(
                    "The name `v0.1.7` is retired", "The name is reserved", 1
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                verifier.VerificationError, "missing active-state claim"
            ):
                verifier.verify_documents(root)

    def test_missing_superseded_release_statement_is_rejected(self) -> None:
        for relative in ("docs/cli/install-artifact.md",):
            with self.subTest(relative=relative), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                self.copy_document_set(root)
                verifier.verify_documents(root)
                document = root / relative
                text = document.read_text(encoding="utf-8")
                self.assertIn("`v0.1.8` and `v0.1.9` are retired too", text)
                document.write_text(
                    text.replace("`v0.1.8` and `v0.1.9` are retired too", "`v0.1.9` is pending", 1),
                    encoding="utf-8",
                )
                with self.assertRaisesRegex(
                    verifier.VerificationError, "missing active-state claim"
                ):
                    verifier.verify_documents(root)

    def test_readme_without_its_extraction_statement_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.copy_document_set(root)
            readme = root / "README.md"
            text = readme.read_text(encoding="utf-8")
            self.assertIn("Vellum was extracted from Pulp", text)
            readme.write_text(text.replace("Vellum was extracted from Pulp", "Vellum exists"),
                              encoding="utf-8")
            with self.assertRaisesRegex(
                verifier.VerificationError, "missing active-state claim"
            ):
                verifier.verify_documents(root)

    # The targets are spelled out so that dropping one from the verifier
    # cannot also drop its case here.
    def test_readme_must_link_each_canonical_document(self) -> None:
        for target in ("docs/ownership.md", "docs/cli/install-artifact.md"):
            for label, replacement in (
                ("removed", "](docs/elsewhere.md)"),
                ("label kept, wrong destination", f" {target}](docs/elsewhere.md)"),
            ):
                with self.subTest(target=target, case=label), \
                        tempfile.TemporaryDirectory() as temporary:
                    root = Path(temporary)
                    self.copy_document_set(root)
                    verifier.verify_documents(root)
                    readme = root / "README.md"
                    text = readme.read_text(encoding="utf-8")
                    self.assertIn(f"]({target})", text)
                    changed = text.replace(f"]({target})", replacement)
                    if label == "label kept, wrong destination":
                        self.assertIn(target, changed)
                    readme.write_text(changed, encoding="utf-8")
                    with self.assertRaisesRegex(
                        verifier.VerificationError, f"does not link to {target}"
                    ):
                        verifier.verify_documents(root)

    def test_readme_ignores_canonical_destinations_in_non_link_markup(self) -> None:
        for target in ("docs/ownership.md", "docs/cli/install-artifact.md"):
            link = f"[canonical document]({target})"
            for hidden in (
                f"<!--\n{link}\n-->",
                f"Comment <!-- {link} -->",
                f"```md\n{link}\n```",
                f"~~~md\n{link}\n~~~",
                f"    {link}",
                f"`{link}`",
                f"\\{link}",
                f"![canonical document]({target})",
                f"![alt text {link}](image.png)",
            ):
                with self.subTest(target=target, hidden=hidden), \
                        tempfile.TemporaryDirectory() as temporary:
                    root = Path(temporary)
                    self.copy_document_set(root)
                    verifier.verify_documents(root)
                    readme = root / "README.md"
                    text = readme.read_text(encoding="utf-8")
                    self.assertIn(f"]({target})", text)
                    readme.write_text(text.replace(f"]({target})", "](elsewhere.md)")
                                      + f"\n\n{hidden}\n", encoding="utf-8")
                    with self.assertRaisesRegex(
                        verifier.VerificationError, f"does not link to {target}"
                    ):
                        verifier.verify_documents(root)

    def test_canonical_links_require_visible_labels(self) -> None:
        for target in ("docs/ownership.md", "docs/cli/install-artifact.md"):
            for label in ("", " ", "\t", "&nbsp;", "<!-- hidden -->", "![]()", "![](#)", "![](javascript:bad)"):
                with self.subTest(target=target, label=label):
                    self.assertNotIn(target, verifier.markdown_destinations(f"[{label}]({target})"))
            for label in ("document", "*document*", "**document**", "`document`", "![](image.png)"):
                with self.subTest(target=target, label=label):
                    self.assertIn(target, verifier.markdown_destinations(f"[{label}]({target})"))

    def test_canonical_links_require_visible_unicode_labels(self) -> None:
        invisible = (
            0x00AD,  # Soft hyphen
            0x0301,  # Combining acute accent
            0x034F,  # Combining grapheme joiner
            0x115F, 0x1160, 0x3164, 0xFFA0,  # Hangul fillers
            0x180B, 0xFE0F, 0xE0100,  # Variation selectors
            0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF,  # Format controls
        )
        for target in ("docs/ownership.md", "docs/cli/install-artifact.md"):
            for codepoint in invisible:
                for label in (chr(codepoint), f"&#{codepoint};", f"&#x{codepoint:X};"):
                    with self.subTest(target=target, label=ascii(label)):
                        self.assertNotIn(target, verifier.markdown_destinations(f"[{label}]({target})"))
            for label in ("*&#8203;* &zwnj;", "` \u200b\u0301 `"):
                with self.subTest(target=target, label=ascii(label)):
                    self.assertNotIn(target, verifier.markdown_destinations(f"[{label}]({target})"))
            for label in (
                "資料", "é ©", "cafe\u0301&nbsp;\u200b資料", "👩\u200d💻",
                "&nbsp", r"\&nbsp;", "`&nbsp;`", "`&#8203;`",
            ):
                with self.subTest(target=target, label=ascii(label)):
                    self.assertIn(target, verifier.markdown_destinations(f"[{label}]({target})"))

    def test_canonical_links_require_visible_rendered_gfm_labels(self) -> None:
        image = "graphics/tests/fixtures/images/quadrants.png"
        cases = (
            ("~~&#8203;~~", False),
            ("~~\u200b~~", False),
            ("~~document~~", True),
            ("`~~&#8203;~~`", True),
            ("\u2800", False),
            ("&#x2800;", False),
            ("⠁", True),
            (f"![]({image})", True),
            (f'<img src="{image}" alt="Guide">', True),
            (f"<IMG SRC='{image}' />", True),
            (f"<IMG HEIGHT=' 0024 ' SRC={image} WIDTH=32 ALT=''>", True),
            (f'<img src="{image}" width="32">', True),
            (f'<img src="{image}" height="24">', True),
            (f'<img src="{image}" width="0" height="24">', False),
            (f'<img src="{image}" width="32" height="0">', False),
            (f'<img src="{image}" WiDtH=" &#48;00 ">', False),
            (f'<img src="{image}" width="-1">', False),
            (f'<img src="{image}" height>', False),
            (f'<img src="{image}" width="0" WIDTH="32">', False),
            (f'<img src="{image}" hidden="false">', False),
            (f'<img src="{image}" style="display:none">', False),
            (f'<img src="{image}" aria-hidden="true">', False),
            (f"<!-- <img src='{image}'> -->", False),
            (f"<span title='{image}'></span>", False),
            ('<img alt="Guide">', False),
            ('<img src="" alt="Guide">', False),
            ('<img src="#" alt="Guide">', False),
            ('<img src="javascript&#58;bad" alt="Guide">', False),
            ('<img src="data:image/png;base64,AA" alt="Guide">', False),
            ('<img src="https://&#91;" alt="Guide">', False),
        )
        for target in ("docs/ownership.md", "docs/cli/install-artifact.md"):
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                self.copy_document_set(root)
                (root / image).parent.mkdir(parents=True)
                shutil.copy2(ROOT / image, root / image)
                readme = root / "README.md"
                original = readme.read_text(encoding="utf-8")
                self.assertIn(f"]({target})", original)
                without_link = original.replace(f"]({target})", "](elsewhere.md)")
                for label, visible in cases:
                    with self.subTest(target=target, label=ascii(label)):
                        readme.write_text(f"{without_link}\n\n[{label}]({target})\n", encoding="utf-8")
                        if visible:
                            verifier.verify_documents(root)
                        else:
                            with self.assertRaisesRegex(
                                verifier.VerificationError, f"does not link to {target}"
                            ):
                                verifier.verify_documents(root)

    def test_coordinate_disagreement_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for relative in (
                "provenance/ownership-map.yaml",
                "provenance/pulp-observatory/provenance.lock",
                "provenance/pulp-extraction.json",
            ):
                destination = root / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / relative, destination)
            ownership = root / "provenance/ownership-map.yaml"
            ownership.write_text(
                ownership.read_text(encoding="utf-8").replace(
                    "a106a02816a0cde53daac83f36a6630d664f6637",
                    "f" * 40,
                    1,
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                verifier.VerificationError, "ownership map disagrees"
            ):
                verifier.active_coordinates(root)


if __name__ == "__main__":
    unittest.main(verbosity=2)
