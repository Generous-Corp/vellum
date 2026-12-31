#!/usr/bin/env python3
"""The commands of `vellum` build, test, open, reload and package a Linux or
Windows application with this build's host and libraries.

usage: test_desktop_commands.py HOST LIBRARY_DIRECTORY...

The package is moved away from the project and the SDK before it is opened,
read from the screen, clicked and closed. Exits 77 on Linux without a display.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import test_app_window as window

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "cli"))
sys.path.insert(0, str(REPO / "scripts"))
from vellum_manifest import HOST_TARGET  # noqa: E402
import vellum_native_backend as backend  # noqa: E402
from vellum_png import read_png  # noqa: E402

NAME = "Näive App"
SUFFIX = ".exe" if os.name == "nt" else ""
# Stands in for the bundler, which needs packages from the network.
BUNDLER = """import { copyFileSync, writeFileSync } from 'node:fs';
copyFileSync(new URL('app.js', import.meta.url), process.argv[3]);
writeFileSync(process.argv[3] + '.map', '{}');
"""


def developer_shell() -> None:
    """Put Microsoft's compiler on PATH, as a Developer Command Prompt does."""
    from desktop_sdk_producer import MSVC_TOOLS, developer_environment

    component, script = MSVC_TOOLS["windows-arm64" if os.environ["PROCESSOR_ARCHITECTURE"] == "ARM64"
                                   else "windows-x64"]
    installer = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio/Installer/vswhere.exe"
    found = subprocess.run([str(installer), "-latest", "-products", "*", "-requires",
                            f"Microsoft.VisualStudio.Component.{component}", "-property", "installationPath"],
                           check=True, capture_output=True, text=True).stdout.strip()
    listing = subprocess.run(f'cmd /d /s /c ""{Path(found) / "VC/Auxiliary/Build" / script}" >nul && set"',
                             check=True, capture_output=True, text=True).stdout
    variables, entries = developer_environment(os.environ, listing)
    os.environ.update(variables)
    os.environ["PATH"] = os.pathsep.join([*entries, os.environ["PATH"]])


def make_sdk(sdk: Path, host: Path, directories: list[Path]) -> None:
    """An SDK folder with this build's files in the places an installed SDK has them."""
    node = shutil.which("node")
    if node is None:
        raise SystemExit("FAILED: this test needs Node.js")
    directory = "bin" if os.name == "nt" else "lib"
    patterns = ("*vellum*.dll", "icudtl.dat") if os.name == "nt" else ("libvellum*.so",)
    libraries = [path for folder in directories for pattern in patterns for path in folder.glob(pattern)]
    files = {f"bin/vellum-app-host{SUFFIX}": host,
             "include/vellum/components/abi.h": REPO / "components/include/vellum/components/abi.h",
             **{f"{directory}/{library.name}": library for library in libraries},
             **{f"share/vellum/fonts/{name}": REPO / "assets/fonts" / name for name in backend.PACKAGED_FONT_NAMES},
             **{f"share/doc/Vellum/{name}": REPO / name for name in backend.LEGAL_DOCUMENT_NAMES}}
    for name, source in ({f"sdk/{name}": source for name, source in files.items()} |
                         {f"node/bin/node{SUFFIX}": Path(node)}).items():
        (sdk / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, sdk / name)
    scripts = sdk / "ui/scripts"
    scripts.mkdir(parents=True)
    (scripts / "build-project.mjs").write_text(BUNDLER, encoding="utf-8")
    (scripts / "app.js").write_text(window.BUNDLE, encoding="utf-8")
    (sdk / "metadata.json").write_text(json.dumps({
        "schema": "vellum.sdk-artifact.v1", "target": f"{HOST_TARGET}-x64",
        "capabilities": {"gpu_renderer": True, "custom_components": True,
                         "targets": {HOST_TARGET: {"commands": {"build": True}}}}}), encoding="utf-8")


def make_project(project: Path) -> None:
    subprocess.run([sys.executable, str(REPO / "cli/vellum_cli.py"), "create", NAME, "-d", str(project), "--json"],
                   check=True, stdout=subprocess.DEVNULL)
    (project / "tests/scenarios/click.json").write_text(json.dumps({
        "schema": "vellum.scenario.v1", "name": "click", "viewport": {"width": 240, "height": 160},
        "steps": [{"action": "press", "target": "button"}]}), encoding="utf-8")
    shutil.copy2(REPO / "apps/app-host/tests/sheen_component.cpp", project / "native/sheen.cpp")
    (project / "native/components.toml").write_text(
        '[manifest]\nschema = "vellum.components.v1"\ncomponents = ["sheen"]\n\n[component.sheen]\n'
        'native_source = "native/sheen.cpp"\nweb = "fallback"\n', encoding="utf-8")


def main() -> int:
    if sys.platform != "win32" and not os.environ.get("DISPLAY"):
        print("SKIP no display (run under xvfb-run)")
        return 77
    if os.name == "nt":
        developer_shell()
    window.TITLE = NAME
    screen = window.Win32() if os.name == "nt" else window.X11()

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
        root = Path(temporary).resolve()
        sdk, project = root / "sdk", root / "project"
        make_sdk(sdk, Path(sys.argv[1]), [Path(name) for name in sys.argv[2:]])
        make_project(project)
        environment = {**os.environ, "VELLUM_SDK_ROOT": str(sdk)}

        def vellum(command: str, *arguments: str, refused: str | None = None) -> dict:
            done = subprocess.run(
                [sys.executable, str(REPO / "cli/vellum_native_backend.py"), command, "--project", str(project),
                 "--json", *arguments], env=environment, capture_output=True, check=False, timeout=240)
            answer = json.loads(done.stdout)
            print(f"{command} {' '.join(arguments)}: {answer['status']}", flush=True)
            if answer["ok"] != (refused is None) or (refused and answer["status"] != refused):
                raise SystemExit(f"FAILED: {command}: {answer['message']}\n{done.stderr.decode(errors='replace')}")
            return answer["data"]

        def process() -> int:
            record = project / ".vellum/build" / HOST_TARGET / "running.json"
            return json.loads(record.read_text(encoding="utf-8"))["process"]

        def ended(number: int) -> bool:
            return backend.program_of(number, HOST_TARGET) == ""

        built = vellum("build")
        assert built["components"] == ["sheen"], built
        vellum("test", "--scenario", "click")
        captured = read_png(Path(vellum("capture", "--scenario", "click", "--output", "artifacts/click.png")["output"]))
        at = 4 * (captured.width * (captured.height * 7 // 8) + captured.width // 2)
        pressed = int.from_bytes(captured.pixels[at:at + 3], "big")
        assert pressed == window.PRESSED, f"the capture shows #{pressed:06X}"

        vellum("run", "--no-build")
        first = process()
        if os.name == "nt":
            # Windows cannot replace what is running; the application stays.
            vellum("build", refused="app_running")
            assert not ended(first), "a refused build closed the application"
        vellum("build", "--dev-reload")
        assert window.wait_for(lambda: ended(first), 5), "the reload left the old application open"
        vellum("run", "--no-build", "--dev-reload")
        second = process()
        assert second != first and not ended(second), "the reload opened no application"
        screen.window = 0
        assert window.wait_for(lambda: screen.find(second), 30), "the reloaded application has no window"
        screen.close()
        assert window.wait_for(lambda: ended(second), 30), "the application did not close"

        package = Path(vellum("package", "--output", "dist")["output"])
        away = root / "somewhere else" / package.name
        away.parent.mkdir()
        package.rename(away)
        sdk.rename(root / "sdk-gone")
        project.rename(root / "project-gone")
        # The libraries of a build tree look for each other there first; installed
        # ones look beside themselves. The check below still names any that the
        # package lacks.
        alone = {**os.environ, **({} if os.name == "nt" else {"LD_LIBRARY_PATH": str(away / "lib")})}
        with open(root / "output", "w+", encoding="utf-8") as output:
            application = subprocess.Popen([str(away / f"{package.name}{SUFFIX}")], cwd=root, env=alone,
                                           stdout=output, stderr=subprocess.STDOUT)
            try:
                screen.window = 0
                assert window.wait_for(lambda: screen.find(application.pid) or application.poll() is not None, 60) \
                    and application.poll() is None, "the package opened no window"
                if os.name != "nt":
                    loaded = {line.split(maxsplit=5)[5] for line in
                              Path(f"/proc/{application.pid}/maps").read_text(encoding="utf-8").splitlines()
                              if "libvellum" in line}
                    assert loaded and all(name.startswith(str(away)) for name in loaded), loaded
                width, height = screen.size()
                button = width // 2, height * 7 // 8

                def shows(color: int) -> bool:
                    seen = screen.pixel(*button)
                    return seen is not None and all(
                        abs((seen >> shift & 255) - (color >> shift & 255)) <= 3 for shift in (0, 8, 16))
                assert window.wait_for(lambda: shows(window.IDLE), 30), "the package draws no button"
                screen.click(*button)
                assert window.wait_for(lambda: shows(window.PRESSED), 10), "a click reaches no button"
                screen.close()
                assert application.wait(30) == 0, f"the package ended with {application.returncode}"
            finally:
                if application.poll() is None:
                    application.kill()
                application.wait()
                output.seek(0)
                print(output.read(), end="")
        assert (away / "components").is_dir() and "sheen" in next((away / "components").iterdir()).name
        print("the moved package opened, drew, took a click and closed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
