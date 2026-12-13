#!/usr/bin/env python3
"""A Claude Design export imports through real Chrome and renders natively.

The fixture is a synthetic export: a small loader shell around an inert
``__bundler/template`` script, whose visible app exists only after the bundle
runs. Importing it as ``claude-design`` must therefore capture the executed
page, not the shell. A real export is an owner decision; this one is authored
here and carries no producer name, so only the bundler script tag identifies it.

Checks, each against the real pipeline (Chrome capture, import, build, native
app host):
- the file is fingerprinted ``claude-design`` and the backend accepts it as
  that source type;
- the static HTML holds a handful of elements while the imported design holds
  the executed page's, including text only the bundle produces;
- every box of the executed page is rendered natively where Chrome put it.

Control: the same page with its bundle removed, which is what a static parse
sees, imports as the shell alone. The checks above fail against it.
"""

from __future__ import annotations

from html.parser import HTMLParser
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_html_import_geometry as geometry  # noqa: E402
sys.path.pop(0)
sys.path.insert(0, str(geometry.REPO / "cli"))
from vellum_html_source import fingerprint_html  # noqa: E402
from vellum_web_backend import BackendFailure, chrome_path  # noqa: E402
sys.path.pop(0)

FIXTURE = geometry.REPO / "fixtures" / "claude-design-export"
ROW_TEXT = ("Region 1", "Region 8")
GENERATED_TEXT = ("Quarterly revenue", "Revenue", "Orders", "Churn", "$4.2M") + ROW_TEXT
MIN_EXECUTED_NODES = 40
MAX_SHELL_ELEMENTS = 12
EXPECTED_COMPARED = 40


class ElementCounter(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.elements = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        self.elements += 1


def static_element_count(path: Path) -> int:
    counter = ElementCounter()
    counter.feed(path.read_text(encoding="utf-8"))
    return counter.elements


def design_nodes(design: Path) -> tuple[int, str]:
    """Node count and all text of the materialized design."""
    document = json.loads(design.read_text(encoding="utf-8"))
    count, pending, text = 0, [document["root"]], []
    while pending:
        current = pending.pop()
        count += 1
        text.append(json.dumps(current["properties"], sort_keys=True))
        pending.extend(current["children"])
    return count, "\n".join(text)


def import_copy(name: str, work: Path, *, bundle: bool) -> tuple[dict, Path]:
    source = work / name / "source"
    shutil.copytree(FIXTURE, source)
    if not bundle:
        page = source / "index.html"
        text = page.read_text(encoding="utf-8")
        start = text.index("<script>")
        page.write_text(text[:start] + "</body>\n</html>\n", encoding="utf-8")
    return geometry.capture_and_import(source, work / name, "node", source_type="claude-design")


def main() -> int:
    host = sys.argv[1]
    node = sys.argv[2] if len(sys.argv) > 2 else "node"
    reason = geometry.live_browser_skip_reason()
    if reason is not None:
        print(f"SKIP: {reason}")
        return 77
    if not os.environ.get("VELLUM_CHROME_PATH"):
        try:
            chrome_path()
        except BackendFailure as error:
            print(f"SKIP: {error}")
            return 77

    page = FIXTURE / "index.html"
    assert fingerprint_html(page)["producer"] == "claude-design"
    shell = static_element_count(page)
    assert shell <= MAX_SHELL_ELEMENTS, shell
    assert not any(item in page.read_text(encoding="utf-8").split("<script>")[0]
                   for item in ROW_TEXT), "row text must come from the bundle"

    with tempfile.TemporaryDirectory(prefix="vellum-claude-design-") as temporary:
        work = Path(temporary)
        envelope, design = import_copy("executed", work, bundle=True)
        nodes, text = design_nodes(design)
        missing = [item for item in GENERATED_TEXT if item not in text]
        print(f"executed: shellElements={shell} importedNodes={nodes} missingText={missing}")
        assert nodes >= MIN_EXECUTED_NODES and not missing, (nodes, missing)

        result = geometry.compare(
            geometry.build_and_dump(host, node, design, work / "executed" / "native"), envelope,
            "claude-design")
        geometry.report("executed", result)
        assert result["compared"] >= EXPECTED_COMPARED, result
        assert result["mismatches"] == [] and result["missing"] == [], result

        # Control: with the bundle removed the import is the shell alone.
        _, bare = import_copy("static", work, bundle=False)
        bare_nodes, bare_text = design_nodes(bare)
        print(f"static: importedNodes={bare_nodes} generatedTextPresent="
              f"{[item for item in GENERATED_TEXT if item in bare_text]}")
        assert bare_nodes < MIN_EXECUTED_NODES, bare_nodes
        assert not any(item in bare_text for item in ROW_TEXT), bare_text
    return 0


if __name__ == "__main__":
    sys.exit(main())
