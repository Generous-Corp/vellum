"""Keep byte literals out of normalized Color::rgba calls in first-party C++.

Only arguments consisting of a single numeric literal are checked. The guard
does not evaluate expressions such as casts or conditional operators.
"""

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
# Intentional high-dynamic-range calls only. Each entry must identify the
# source path and exact expression and explain the required headroom.
HDR = {}
CALL = re.compile(r"\bColor\s*::\s*rgba\s*\(")
SKIP = re.compile(
    r'//[^\n]*|/\*.*?\*/|R"([^ ()\\\t\n]*)\(.*?\)\1"'
    # Keep numbers intact so their separators cannot open character literals.
    r"|(?P<separated>\b[0-9][\w.]*'[\w.']+)"
    r"|'(?:\\[^\r\n]|[^'\\\r\n])+'"
    r'|"(?:\\[^\r\n]|[^"\\\r\n])*(?:"|(?=[\r\n]|\Z))',
    re.S,
)
NUMBER = re.compile(r"\+?\s*(0[xX][\da-fA-F]+|0[bB][01]+|(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)[fFlLuU]*")


def excessive(arg):
    arg = arg.strip()
    while arg.startswith("(") and arg.endswith(")"):
        arg = arg[1:-1].strip()
    match = NUMBER.fullmatch(arg.replace("'", ""))
    if not match:
        return False
    literal = match[1]
    return (int(literal, 0) if literal.lower().startswith(("0x", "0b")) else float(literal)) > 1


def violations(source, path, allowed):
    clean = SKIP.sub(lambda m: m["separated"] or " " * len(m[0]), source)
    for match in CALL.finditer(clean):
        start = match.end()
        depth = 0
        bad = False
        for token in re.finditer(r"[(),]", clean[start:]):
            end = match.end() + token.start()
            if depth == 0 and token[0] in ",)":
                bad |= excessive(clean[start:end])
                start = end + 1
                if token[0] == ")":
                    call = source[match.start():start]
                    if bad and not allowed.get((path, call)):
                        line = source.count("\n", 0, match.start()) + 1
                        yield f"{path}:{line} use Color::rgba8 for byte channels: {call}"
                    break
            elif token[0] != ",":
                depth += 1 if token[0] == "(" else -1


class RgbaLiterals(unittest.TestCase):
    def test_guard(self):
        for value in ("255", "(2.0f)", "1.2e1", "0xff", "3U"):
            call = f"Color :: rgba(lookup(a, b), 0, 1, /* alpha */\n{value})"
            self.assertEqual(len(list(violations(call, "a.cpp", {}))), 1)
        good = 'Color::rgba(1.f, 0, .5, v / 255.f) // Color::rgba(20, 30, 40)\n'
        good += 'Color::rgba8(45, 20, 30); "Color::rgba(30, 40, 50)"'
        self.assertEqual(list(violations(good, "a.cpp", {})), [])
        bad = "Color::rgba(200, 200, 200)"
        for source in (
            f"""line.find('"'); {bad}; log("done");""",
            f"""case'"': {bad}; log("done");""",
            f"auto n = 1'000; {bad}; auto m = 2'000;",
            "Color::rgba(1'000'000, 0, 0);",
            f'"unfinished\n{bad}; log("done");',
        ):
            with self.subTest(source=source):
                self.assertEqual(len(list(violations(source, "a.cpp", {}))), 1)
        hdr = "Color::rgba(2.f, 1, 1)"
        allowed = {("a.cpp", hdr): "twice reference white"}
        self.assertEqual(list(violations(hdr, "a.cpp", allowed)), [])
        self.assertTrue(list(violations(hdr, "b.cpp", allowed)))

    def test_sources(self):
        failures = []
        for folder in ("framework/core", "framework/integrations", "web", "graphics", "components",
                       "foundation", "runtime", "apps", "tools", "authoring", "examples"):
            for path in (ROOT / folder).rglob("*"):
                if path.suffix not in {".h", ".hpp", ".cpp", ".cc", ".cxx", ".inl", ".mm", ".m"}:
                    continue
                if not path.is_file() or path.is_symlink():
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
                if "rgba" in text:
                    failures.extend(violations(text, path.relative_to(ROOT).as_posix(), HDR))
        self.assertFalse(failures, "\n".join(failures))


if __name__ == "__main__":
    unittest.main()
