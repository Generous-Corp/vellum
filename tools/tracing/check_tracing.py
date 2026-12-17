#!/usr/bin/env python3
"""Checks that native Perfetto tracing is off unless asked for, and wired once when on.

    check_tracing.py source <repo>
    check_tracing.py build <repo> <build-dir> --expect off|on

`source` checks what a default configure would do: the option defaults to OFF,
the module returns before it fetches anything when it is off, and the pinned
Perfetto release, digest and licence agree in the module, DEPENDENCIES.md,
provenance/third-party-lock.json and NOTICE.md.

`build` checks a configured and built tree against the option it was configured
with. Off: no Perfetto source or object was fetched or built, nothing compiles
with PULP_TRACING_ENABLED, and no built library holds a Perfetto symbol. On: one
Perfetto source was fetched and exactly one built library defines the Perfetto
runtime, so the process has one trace session. In both, the generated package
config records the tracing state and Perfetto pins a consumer reads. With tests
built, the framework tests' trace consumer, an image linked against the
foundation library only, must reference that runtime and define none of its own.
"""

from __future__ import annotations

import argparse
import json
import posixpath
import re
import shlex
import subprocess
import sys
from pathlib import Path

MODULE = "cmake/VellumTracing.cmake"
OPTION = "VELLUM_ENABLE_TRACING"
RUNTIME_SYMBOL = "TracingMuxer"
# The package libraries the build tree itself links, at its top level; an SDK a
# test installs under the tree holds copies of them.
LIBRARY_GLOBS = ("libvellum-mirror-*.dylib", "libvellum-skia-dawn-provider*.dylib", "libvellum-gpu*.dylib")
PROVIDER_GLOB = "libvellum-skia-dawn-provider*.dylib"
# The framework tests' trace consumer: an image other than the foundation that
# links the foundation library only and traces through its Perfetto, as a
# plug-in's own objects do (tools/framework-tests/trace_consumer_test.cpp).
CONSUMER_IMAGE = Path("tools/framework-tests/vellum-framework-trace-consumer-test")
# The state one Perfetto runtime owns: the muxer, the track-event category
# registry and its per-category enable flags. A consumer image must reference
# them, never define them. Template instantiations that merely name the registry
# as an argument are the consumer's own code and do not match.
CATEGORY_REGISTRY = "__ZN8perfetto20perfetto_track_event8internal17kCategoryRegistryE"
RUNTIME_OWNED = re.compile(
    r"^__Z(?:TV)?N8perfetto8internal(?:12TracingMuxer|16TracingMuxerImpl)"
    r"|^__ZN8perfetto20perfetto_track_event8internal"
    r"(?:17kCategoryRegistry|24g_category_state_storage)E$")
SESSION_API = "__ZN6vellum7runtime7Tracing"


def pins(repo: Path) -> dict[str, str]:
    module = (repo / MODULE).read_text(encoding="utf-8")
    version = re.search(r'set\(VELLUM_PERFETTO_VERSION\s+"([^"]+)"', module)
    digest = re.search(r'set\(VELLUM_PERFETTO_SHA256\s+"([0-9a-f]{64})"', module)
    if not version or not digest:
        raise ValueError(f"{MODULE} does not pin VELLUM_PERFETTO_VERSION and VELLUM_PERFETTO_SHA256")
    return {"version": version.group(1), "sha256": digest.group(1)}


def source_errors(repo: Path) -> list[str]:
    errors: list[str] = []
    root = (repo / "CMakeLists.txt").read_text(encoding="utf-8")
    option = re.search(rf"option\({OPTION}\s+\"[^\"]*\"\s+(\w+)\)", root)
    if not option:
        errors.append(f"CMakeLists.txt does not declare option({OPTION} ...)")
    elif option.group(1) != "OFF":
        errors.append(f"{OPTION} defaults to {option.group(1)}; it must default to OFF")
    if "include(cmake/VellumTracing.cmake)" not in root:
        errors.append("CMakeLists.txt does not include cmake/VellumTracing.cmake")

    module = (repo / MODULE).read_text(encoding="utf-8")
    guard = re.search(rf"if\(NOT {OPTION}\)\s*return\(\)\s*endif\(\)", module)
    fetch = module.find("FetchContent")
    first_target = module.find("add_library(")
    if not guard:
        errors.append(f"{MODULE} does not return early when {OPTION} is off")
    else:
        for what, at in (("FetchContent", fetch), ("add_library", first_target)):
            if 0 <= at < guard.start():
                errors.append(f"{MODULE} uses {what} before its early return")

    try:
        pin = pins(repo)
    except ValueError as error:
        return errors + [str(error)]
    dependencies = (repo / "DEPENDENCIES.md").read_text(encoding="utf-8")
    row = next((line for line in dependencies.splitlines() if line.startswith("| Perfetto ")), "")
    if pin["sha256"] not in row or pin["version"] not in row:
        errors.append(f"the Perfetto row of DEPENDENCIES.md does not carry {pin['version']} "
                      f"and SHA-256 {pin['sha256']}")
    lock = json.loads((repo / "provenance/third-party-lock.json").read_text(encoding="utf-8"))
    entries = [d for d in lock["dependencies"] if d.get("name") == "Perfetto"]
    if len(entries) != 1:
        errors.append("provenance/third-party-lock.json must hold exactly one Perfetto entry")
    elif entries[0].get("sha256") != pin["sha256"] or entries[0].get("version") != pin["version"]:
        errors.append("the Perfetto entry of provenance/third-party-lock.json differs from the module's pin")
    elif entries[0].get("license") != "Apache-2.0":
        errors.append("the Perfetto lock entry must name Apache-2.0")
    notice = (repo / "NOTICE.md").read_text(encoding="utf-8")
    if not re.search(r"^## .*Perfetto", notice, re.MULTILINE):
        errors.append("NOTICE.md has no Perfetto section")
    return errors


class InspectionError(RuntimeError):
    """nm could not inspect an object; that is a failure, never an empty list."""


def run_nm(flags: str, path: Path) -> list[str]:
    if not path.exists():
        raise InspectionError(f"{path} does not exist, so it cannot be inspected")
    result = subprocess.run(["nm", flags, str(path)], capture_output=True, text=True)
    if result.returncode != 0:
        raise InspectionError(f"nm {flags} {path} failed ({result.returncode}): {result.stderr.strip()}")
    return result.stdout.splitlines()


def is_perfetto_symbol(symbol: str) -> bool:
    """Whether a symbol belongs to Perfetto's own `perfetto::` namespace.

    A case-blind substring would also match Skia's own
    `SkAndroidFrameworkTraceUtils::gUsePerfettoTrackEvents`, which the locked
    renderer archive carries in every build.
    """
    return "8perfetto" in symbol


def defined_symbols(library: Path) -> list[str]:
    """Every symbol the image defines, local and private ones included.

    `nm -U` lists defined symbols without the external-only filter of `-g`, so
    a runtime hidden inside an image (local or private-extern) still shows.
    Lines are `<value> <type> <name>`; undefined and debug entries are dropped.
    """
    symbols = []
    for line in run_nm("-U", library):
        parts = line.split(None, 2)
        if len(parts) == 3 and len(parts[0]) >= 8 and parts[1] not in ("U", "-"):
            symbols.append(parts[2])
    return symbols


def undefined_symbols(path: Path) -> list[str]:
    return [line.split()[-1] for line in run_nm("-u", path) if line.strip()]


def _compile_edges(ninja_text: str):
    """Yield (object, edge text) for every Ninja C/C++ compile edge.

    Ninja may wrap a long input list onto continuation lines. Keep the whole
    edge together so source inspection does not depend on where the generator
    placed the input token.
    """
    edges = re.compile(r"(?ms)^build (?P<edge>.*?)(?=^build |\Z)")
    for match in edges.finditer(ninja_text):
        edge = match.group("edge")
        first = edge.splitlines()[0] if edge.splitlines() else ""
        statement = re.match(r"(?P<object>\S+\.o):\s+\S*COMPILER__\S*(?:\s+.*)?$", first)
        if statement:
            yield statement.group("object"), edge


class ArgumentError(ValueError):
    """Compile arguments, or the Ninja text they came from, that the checker's
    closed grammar does not cover. Never an empty result: callers fail closed."""


# Carried in the text of an edge whose bindings could not be read, so a consumer
# that only holds the argument string still refuses it. It cannot occur in a
# compile argument.
UNREADABLE = "\x00unreadable-compile-edge"

# The compile-argument grammar. Every token must be one of these forms; the
# rest of the line is either harmless (not about macros or includes) or refused.
#   define      -D<NAME>  -D<NAME>=<value>   (also as two tokens: -D <NAME>[=<value>])
#   undefine     -U<NAME>                     (also as two tokens: -U <NAME>)
#   include dir  -I<dir>  -isystem <dir>  -iquote <dir>  -idirafter <dir>  (joined or separated)
#   anything else that is not in REFUSED_FORMS is passed over untouched.
# A macro NAME is a plain identifier: a function-like definition (-DX(a)=1),
# an empty name or an operand that is another option is refused.
MACRO_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
DEFINE_BODY = re.compile(r"(?P<name>[A-Za-z_][A-Za-z0-9_]*)(?:=(?P<value>.*))?", re.DOTALL)
# Forms whose effect on macros or includes the checker cannot establish: a
# response file, anything forwarded to the preprocessor, a forced include or a
# macro file, -undef. Refusing them is the contract, not a gap to patch later.
REFUSED_FORMS = re.compile(
    r"^(?:@.*|-Wp,.*|-Xclang|-Xpreprocessor|-imacros.*|-include.*|-undef|-Wl,.*@.*"
    r"|-isystem-after.*)$")
INCLUDE_SEPARATED = ("-isystem", "-iquote", "-idirafter")


BINDING = re.compile(r"^[ \t]+([A-Za-z0-9_.-]+)[ \t]*=[ \t]*(.*)$")


def _logical_lines(edge: str) -> list[str]:
    """The edge's own lines with Ninja continuations joined.

    A physical line that ends in an odd number of `$` continues on the next
    one, whose leading whitespace is dropped. A continuation with no next line,
    or only a blank one, is a cut-off value. Reading stops at the first
    unindented line after the statement: that is the next declaration.
    """
    physical = edge.splitlines()
    logical: list[str] = []
    i = 0
    while i < len(physical):
        line = physical[i]
        i += 1
        while (len(line) - len(line.rstrip("$"))) % 2 == 1:
            if not logical and i < len(physical) and BINDING.match(physical[i]):
                # The statement's own trailing `$` before its first binding:
                # CMake leaves it after a long input list, and the binding
                # that follows is still a binding.
                line = line[:-1]
                break
            if i >= len(physical) or not physical[i].strip():
                raise ArgumentError("a Ninja value ends in a continuation that is not there")
            line = line[:-1] + physical[i].lstrip()
            i += 1
        if logical and line and not line[0].isspace() and line.strip():
            break
        logical.append(line)
    return logical


def edge_bindings(edge: str) -> dict[str, str]:
    """name -> value for the bindings of one edge, `$` escapes resolved.

    Refused (ArgumentError): a name bound twice, and any value that refers to
    another variable (`$name`, `${name}`), because that value is not the text
    the compiler sees.
    """
    bindings: dict[str, str] = {}
    for line in _logical_lines(edge)[1:]:
        found = BINDING.match(line)
        if not found:
            continue
        name, raw = found.groups()
        if name in bindings:
            raise ArgumentError(f"{name} is bound more than once in one edge")
        if "$" in re.sub(r"\$[$ :]", "", raw):
            raise ArgumentError(f"{name} refers to another Ninja variable, so its value is not final")
        bindings[name] = re.sub(r"\$([$ :])", r"\1", raw)
    return bindings


class Arguments:
    """What a compile edge's arguments do to macros and include directories."""

    def __init__(self, macros: list[tuple[str, str | None]], includes: list[str]) -> None:
        self.macros = macros
        self.includes = includes

    def state(self, name: str) -> str | None:
        """The value `name` has after the arguments apply in order (None: undefined)."""
        state: str | None = None
        for macro, value in self.macros:
            if macro == name:
                state = value
        return state


def parse_arguments(arguments: str) -> Arguments:
    """Read compile arguments against the closed grammar above, or raise ArgumentError."""
    if "\x00" in arguments:
        raise ArgumentError("the compile edge could not be read")
    try:
        tokens = shlex.split(arguments)
    except ValueError as error:
        raise ArgumentError(f"unbalanced quoting: {error}") from error
    macros: list[tuple[str, str | None]] = []
    includes: list[str] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        i += 1
        if REFUSED_FORMS.match(token):
            raise ArgumentError(f"{token}: a form whose effect on macros or includes is not established")
        if token in ("-D", "-U", "-I") or token in INCLUDE_SEPARATED:
            if i >= len(tokens):
                raise ArgumentError(f"{token} has no operand")
            operand = tokens[i]
            i += 1
            token = token + operand if token in ("-D", "-U", "-I") else token
            if token in INCLUDE_SEPARATED:
                includes.append(operand)
                continue
        if token.startswith("-D"):
            body = DEFINE_BODY.fullmatch(token[2:])
            if not body:
                raise ArgumentError(f"{token} is not a plain macro definition")
            macros.append((body.group("name"), body.group("value") if body.group("value") is not None else "1"))
        elif token.startswith("-U"):
            if not MACRO_NAME.fullmatch(token[2:]):
                raise ArgumentError(f"{token} is not a plain macro name")
            macros.append((token[2:], None))
        elif token.startswith("-I"):
            includes.append(token[2:])
        else:
            for option in INCLUDE_SEPARATED:
                if token.startswith(option) and len(token) > len(option):
                    includes.append(token[len(option):])  # the joined form: -isystemDIR
                    break
    return Arguments(macros, includes)


def framework_compiles(ninja_text: str) -> list[tuple[str, str]]:
    """(source, DEFINES then FLAGS) of every compile statement of a framework/core source.

    The arguments are UNREADABLE when the edge's bindings cannot be read."""
    found = []
    for object_path, edge in _compile_edges(ninja_text):
        source = re.search(
            r"(?<!\S)(?P<source>(?:\S*/)?framework/core/\S+\.(?:c|cc|cpp|cxx|m|mm|mxx))(?=\s|\$|$)",
            edge,
        )
        # CMake's Ninja generator can omit an explicit input when the source
        # is carried by a generated edge variable.  The object path still
        # preserves the source-relative framework path, so use it as the
        # checked fallback instead of silently treating the build as empty.
        if not source:
            source = re.search(
                r"(?P<source>framework/core/\S+\.(?:c|cc|cpp|cxx|m|mm|mxx))"
                r"(?=\.o(?:\s|$)|\s|\$|$)",
                object_path,
            )
        if not source:
            continue
        # The compiler sees DEFINES and then FLAGS, so a later -U or -D in the
        # flags overrides the generated definitions; keep both, in that order.
        try:
            bindings = edge_bindings(edge)
            arguments = " ".join(part for part in (bindings.get("DEFINES"), bindings.get("FLAGS")) if part)
        except ArgumentError:
            arguments = UNREADABLE
        found.append((source.group("source"), arguments))
    return found


def macro_state(arguments: str, name: str) -> str | None:
    """The value `name` has after the compiler arguments are applied in order.

    None means undefined. Raises ArgumentError (a ValueError) for anything the
    closed grammar does not cover, so no state is ever read from arguments the
    checker cannot fully account for.
    """
    return parse_arguments(arguments).state(name)


def _unreadable(arguments: str) -> bool:
    """Whether the compile arguments fall outside the closed grammar."""
    try:
        parse_arguments(arguments)
    except ArgumentError:
        return True
    return False


def untraced_compiles(compiles: list[tuple[str, str]]) -> list[str]:
    """The framework sources whose effective PULP_TRACING_ENABLED is not 1.

    This reads the arguments CMake generated for each compile edge (DEFINES,
    then FLAGS), so a link made in an inactive branch, with INTERFACE
    visibility, or by a helper for some other target contributes nothing, and
    a later -U or -D in the flags is applied.
    """
    return sorted(source for source, arguments in compiles
                  if _unreadable(arguments) or macro_state(arguments, "PULP_TRACING_ENABLED") != "1")


def traced_compiles(compiles: list[tuple[str, str]]) -> list[str]:
    """The framework sources whose effective definitions carry a trace switch."""
    return sorted(source for source, arguments in compiles
                  if _unreadable(arguments)
                  or macro_state(arguments, "PULP_TRACING_ENABLED") is not None
                  or macro_state(arguments, "VELLUM_NATIVE_TRACING") is not None)


def adapter_errors(ninja_text: str, build: Path) -> list[str]:
    """The framework's trace adapter must not depend on the renderer.

    Every compile edge of the adapter is inspected: a clean instance must not
    mask a second one compiled with renderer includes or references.
    """
    errors: list[str] = []
    seen = 0
    for object_path, edge in _compile_edges(ninja_text):
        if not (
            re.search(r"(?<!\S)(?:\S*/)?frame_trace_adapter\.cpp(?=\s|\$|$)", edge)
            or re.search(r"(?:^|/)frame_trace_adapter\.cpp\.o$", object_path)
        ):
            continue
        seen += 1
        try:
            bindings = edge_bindings(edge)
            parsed = parse_arguments(" ".join(
                part for part in (bindings.get("INCLUDES"), bindings.get("DEFINES"), bindings.get("FLAGS")) if part))
        except ArgumentError as error:
            errors.append(f"the framework trace adapter ({object_path}) has compile arguments the check "
                          f"cannot read: {error}")
            continue
        if any(re.search(r"(?:^|/)graphics/include(?:/|$)", posixpath.normpath(directory))
               for directory in parsed.includes):
            errors.append(f"the framework trace adapter ({object_path}) compiles with the renderer's include directory")
        obj = build / object_path
        try:
            if any("graphics" in symbol for symbol in undefined_symbols(obj)):
                errors.append(f"the framework trace adapter object {object_path} references renderer symbols")
        except InspectionError as error:
            errors.append(str(error))
    if not seen:
        return ["build.ninja has no compile of frame_trace_adapter.cpp"]
    return errors


def package_config_value(config_text: str, name: str) -> str | None:
    # A value is either one quoted string, read without its quotes, or one
    # unquoted word; a quote on only one side is not a line configure writes.
    found = list(re.finditer(rf'^set\({name} (?:"([^"]*)"|([^\s")]+))\)$', config_text, re.MULTILINE))
    if len(found) != 1:
        return None
    quoted, unquoted = found[0].groups()
    return quoted if quoted is not None else unquoted


def package_config_errors(config_text: str, expect: str, pin: dict[str, str] | None) -> list[str]:
    """The generated VellumConfig.cmake records the tracing state a consumer reads.

    On: Vellum_TRACING is ON and the Perfetto pins are the locked ones. Off:
    Vellum_TRACING is OFF and the pins are empty, so no consumer links a
    Perfetto runtime the foundation does not carry.
    """
    tracing = package_config_value(config_text, "Vellum_TRACING")
    version = package_config_value(config_text, "Vellum_PERFETTO_VERSION")
    digest = package_config_value(config_text, "Vellum_PERFETTO_SHA256")
    if tracing is None or version is None or digest is None:
        return ["VellumConfig.cmake does not set Vellum_TRACING, Vellum_PERFETTO_VERSION and "
                "Vellum_PERFETTO_SHA256 exactly once each"]
    want = ("ON", pin["version"], pin["sha256"]) if expect == "on" and pin else ("OFF", "", "")
    if (tracing, version, digest) != want:
        return [f"VellumConfig.cmake records tracing={tracing} perfetto={version or '-'} "
                f"sha256={digest or '-'}, but this {expect} build should record "
                f"tracing={want[0]} perfetto={want[1] or '-'} sha256={want[2] or '-'}"]
    return []


def cmake_true(value: str) -> bool:
    """CMake's truth for a cache variable read as if(<variable>).

    The build reads these options by name (if(VELLUM_BUILD_TESTS)), so a value
    is true unless it is one of CMake's false constants: the empty string, 0,
    OFF, NO, FALSE, N or IGNORE (any case), exactly NOTFOUND, or anything ending
    in -NOTFOUND. Any other value, including an arbitrary word such as `custom`
    or a number such as 0.0, counts as true. The NOTFOUND spellings are
    case-sensitive. CMake drops trailing whitespace when it loads a cache entry
    but keeps leading whitespace, so " OFF" is true and "OFF " is false.
    """
    value = value.rstrip()
    if value.upper() in ("", "0", "OFF", "NO", "FALSE", "N", "IGNORE"):
        return False
    return not (value == "NOTFOUND" or value.endswith("-NOTFOUND"))


def consumer_errors(image: Path) -> list[str]:
    """The consumer image uses the foundation's Perfetto and carries none of its own."""
    try:
        defined = defined_symbols(image)
        undefined = undefined_symbols(image)
    except InspectionError as error:
        return [str(error)]
    errors = []
    owned = sorted({symbol for symbol in defined if RUNTIME_OWNED.search(symbol)})
    if owned:
        errors.append(f"the consumer image {image.name} defines Perfetto runtime state itself "
                      f"({', '.join(owned)}); it must resolve it from the foundation library")
    if CATEGORY_REGISTRY not in undefined:
        errors.append(f"the consumer image {image.name} does not reference the foundation's "
                      "track-event category registry")
    if not any(symbol.startswith(SESSION_API) for symbol in undefined):
        errors.append(f"the consumer image {image.name} does not reference the foundation's "
                      "vellum::runtime::Tracing session API")
    return errors


def ctest_junit_errors(junit_text: str, names: list[str]) -> list[str]:
    """Each expected test ran exactly once and passed, per CTest's JUnit report.

    A disabled or skipped test leaves CTest's exit status at success, so the
    report is read per test name.
    """
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(junit_text)
    except ET.ParseError as error:
        return [f"the CTest JUnit report cannot be read: {error}"]
    cases: dict[str, list] = {}
    for case in root.iter("testcase"):
        cases.setdefault(case.get("name", ""), []).append(case)
    errors = []
    for name in names:
        found = cases.get(name, [])
        if len(found) != 1:
            errors.append(f"expected exactly one result for {name}, found {len(found)}")
            continue
        case = found[0]
        bad = [child.tag for child in case if child.tag in ("failure", "error", "skipped")]
        if case.get("status") != "run" or bad:
            errors.append(f"{name} did not pass (status={case.get('status')}, {', '.join(bad) or 'no failure element'})")
    return errors


def build_errors(repo: Path, build: Path, expect: str) -> list[str]:
    errors: list[str] = []
    cache = (build / "CMakeCache.txt").read_text(encoding="utf-8")
    configured = re.search(rf"^{OPTION}:BOOL=(.*)$", cache, re.MULTILINE)
    value = configured.group(1) if configured else "OFF"
    if cmake_true(value) != (expect == "on"):
        errors.append(f"expected a tracing-{expect} build, but {OPTION}={value}")
        return errors

    if expect == "on":
        pin = pins(repo)
        for name, key in (("VELLUM_PERFETTO_VERSION", "version"), ("VELLUM_PERFETTO_SHA256", "sha256")):
            found = re.search(rf"^{name}:[A-Z]+=(.*)$", cache, re.MULTILINE)
            if not found or found.group(1) != pin[key]:
                errors.append(f"the configured {name} is {found.group(1) if found else 'unset'}, "
                              f"not the locked {pin[key]}; a build on another Perfetto is not the pinned one")

    config = build / "VellumConfig.cmake"
    if config.exists():
        errors += package_config_errors(config.read_text(encoding="utf-8"), expect,
                                        pins(repo) if expect == "on" else None)
    else:
        errors.append("the build has no generated VellumConfig.cmake to check")

    ninja = build / "build.ninja"
    if expect == "on" and not ninja.exists():
        # The tracing-on compile checks below read Ninja's edges; another
        # generator leaves nothing to read, which must not look like a build
        # with no compiles. A tracing-off build (the full GPU proof's
        # build-gpu) may use any generator, as it did before this check.
        errors.append(f"{ninja} does not exist: configure the build with -G Ninja so the compile edges can be checked")
    text = ninja.read_text(encoding="utf-8", errors="replace") if ninja.exists() else ""
    sources = sorted(path.name for path in (build / "_deps").glob("vellum_perfetto*"))
    libraries = sorted({p for pattern in LIBRARY_GLOBS for p in build.glob(pattern)
                        if "CMakeFiles" not in p.parts})
    try:
        defined = {library: defined_symbols(library) for library in libraries}
    except InspectionError as error:
        return errors + [str(error)]
    runtimes = [library.name for library, symbols in defined.items()
                if any(RUNTIME_SYMBOL in symbol for symbol in symbols)]
    perfetto_symbols = [library.name for library, symbols in defined.items()
                        if any(is_perfetto_symbol(symbol) for symbol in symbols)]

    if expect == "off":
        if sources:
            errors.append(f"a tracing-off build fetched Perfetto: {sources} (an earlier tracing-on configure of this directory leaves these behind; check a fresh build directory)")
        if re.search(r"vellum[-_]perfetto|vellum-tracing|/perfetto\.(?:cc|h)\b", text):
            errors.append("build.ninja names the Perfetto library or sources in a tracing-off build")
        leaking = traced_compiles(framework_compiles(text))
        if leaking:
            errors.append(f"a tracing-off build compiles {len(leaking)} framework sources with the trace "
                          f"switches, for example {leaking[0]}")
        if perfetto_symbols:
            errors.append(f"tracing-off libraries define Perfetto symbols: {perfetto_symbols}")
        # The frame trace bridge is compiled out without tracing, so no image
        # may reference the framework adapter's emitters.
        try:
            bridged = [library.name for library in libraries
                       if any(symbol.lstrip("_").startswith("vellum_native_trace_")
                              for symbol in undefined_symbols(library))]
        except InspectionError as error:
            return errors + [str(error)]
        if bridged:
            errors.append(f"tracing-off libraries reference vellum_native_trace_* emitters: {bridged}")
    else:
        if not (build / "_deps/vellum_perfetto-src/perfetto.cc").exists():
            errors.append("a tracing-on build has no fetched perfetto.cc")
        compiles = framework_compiles(text)
        if ninja.exists() and not compiles:
            errors.append("build.ninja holds no compile of a framework source to check")
        missing = untraced_compiles(compiles)
        if missing:
            errors.append(f"{len(missing)} of {len(compiles)} framework compiles lack "
                          f"PULP_TRACING_ENABLED=1, for example {missing[0]}")
        if ninja.exists():
            errors += adapter_errors(text, build)
        if not libraries:
            errors.append("no built mirror library was found to check; build the unit libraries first")
        elif not any(library.match(PROVIDER_GLOB) for library in libraries):
            errors.append("no built Skia/Dawn provider library was found to check; build "
                          "vellum-skia-dawn-provider so its Perfetto symbols are inspected")
        elif len(runtimes) != 1:
            errors.append(f"exactly one library must define the Perfetto runtime, found {runtimes}")
        tests = re.search(r"^VELLUM_BUILD_TESTS:BOOL=(.*)$", cache, re.MULTILINE)
        if tests and cmake_true(tests.group(1)):
            consumer = build / CONSUMER_IMAGE
            if consumer.exists():
                errors += consumer_errors(consumer)
            else:
                errors.append(f"a tracing-on build with tests has no {CONSUMER_IMAGE}; "
                              "build the framework tests first")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="mode", required=True)
    sub.add_parser("source").add_argument("repo", type=Path)
    built = sub.add_parser("build")
    built.add_argument("repo", type=Path)
    built.add_argument("build", type=Path)
    built.add_argument("--expect", choices=("off", "on"), required=True)
    junit = sub.add_parser("ctest")
    junit.add_argument("report", type=Path)
    junit.add_argument("names", nargs="+")
    args = parser.parse_args()

    if args.mode == "ctest":
        try:
            errors = ctest_junit_errors(args.report.read_text(encoding="utf-8"), args.names)
        except OSError as error:
            errors = [f"the CTest JUnit report cannot be read: {error}"]
    else:
        errors = (source_errors(args.repo) if args.mode == "source"
                  else build_errors(args.repo, args.build, args.expect))
    for error in errors:
        print(f"FAIL {error}", file=sys.stderr)
    if not errors:
        print(f"PASS tracing {args.mode} checks")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
