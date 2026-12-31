#!/usr/bin/env python3
"""Make an application with an unpacked Linux or Windows SDK, as its user would.

The SDK's own `vellum` creates, builds, tests, captures, opens and packages it.
The package is then moved, opened without the SDK or the project, read from the
screen, clicked, closed, and opened again to see that it kept its state.

usage: installed_desktop_application.py --open PACKAGE

opens a package the check left behind, for a system without the SDK.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import runpy
import subprocess
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
SUPPORT_ROOT = SCRIPT_DIR / "sterile-support" if (SCRIPT_DIR / "sterile-support").is_dir() else SCRIPT_DIR.parent
sys.path.insert(0, str(SUPPORT_ROOT / "apps/app-host"))
import test_app_window as window  # noqa: E402

NAME = "Desk App"
PACKAGE = "desk-app"
FIRST, SECOND = window.IDLE, window.PRESSED
# The template's scenario presses the button by name. It expects this size, and refuses
# a picture of one color, so there is a line of text below the button.
APP = f"""import {{ useState }} from "@vellum/ui";

export function App() {{
  const [presses, setPresses] = useState(0);
  return (
    <stack id="home" style={{{{ width: 640, height: 400, backgroundColor: "#000000" }}}}>
      <button id="increment" onPress={{() => setPresses((value) => value + 1)}}
        style={{{{ width: 640, height: 300, backgroundColor: presses === 0 ? "#{FIRST:06X}" : "#{SECOND:06X}" }}}} />
      <text id="name" style={{{{ height: 60, fontSize: 32, color: "#FFFFFF" }}}}>{NAME}</text>
    </stack>
  );
}}
"""


class ApplicationError(RuntimeError):
    pass


def require(condition: object, message: str) -> None:
    if not condition:
        raise ApplicationError(message)


def open_screen():
    """The screen, and the virtual display started for it when Linux has none."""
    if sys.platform == "win32":
        return window.Win32(), None
    display = None
    if not os.environ.get("DISPLAY"):
        reading, writing = os.pipe()
        display = subprocess.Popen(["Xvfb", "-displayfd", str(writing), "-screen", "0", "1280x1024x24",
                                    "-nolisten", "tcp"], pass_fds=(writing,), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.close(writing)
        with os.fdopen(reading, encoding="ascii") as number:
            os.environ["DISPLAY"] = f":{number.readline().strip()}"
        require(os.environ["DISPLAY"] != ":", "Xvfb started no display")
    return window.X11(), display


def color_near(seen: int | None, color: int) -> bool:
    return seen is not None and all(abs((seen >> at & 255) - (color >> at & 255)) <= 3 for at in (0, 8, 16))


def shows(screen, color: int, message: str) -> None:
    def matches() -> bool:
        width, height = screen.size()
        return color_near(screen.pixel(width // 2, height // 2), color)
    require(window.wait_for(matches, 60), message)


def find_window(screen, process: int, alive) -> bool:
    screen.window = 0
    return bool(window.wait_for(lambda: screen.find(process) or not alive(), 60)) and alive()


def open_package(screen, package: Path, environment: dict[str, str], directory: Path) -> None:
    """Open a package twice: the first press changes its color, the second opening still shows that."""
    program = package / (PACKAGE + (".exe" if sys.platform == "win32" else ""))
    for before, press in ((FIRST, True), (SECOND, False)):
        application = subprocess.Popen([str(program)], cwd=directory, env=environment, stdin=subprocess.DEVNULL)
        try:
            require(find_window(screen, application.pid, lambda: application.poll() is None),
                    "the packaged application opened no window")
            shows(screen, before, "the packaged application " + (
                "does not draw its button" if press else "did not keep its state"))
            if press:
                width, height = screen.size()
                screen.click(width // 2, height // 2)
                shows(screen, SECOND, "a click does not reach the packaged application's button")
            screen.close()
            require(application.wait(60) == 0, f"the packaged application ended with {application.returncode}")
        finally:
            if application.poll() is None:
                application.kill()
            application.wait()


def private_environment(root: Path) -> dict[str, str]:
    """The caller's environment without its tools or Vellum settings, and with a home of its own."""
    kept = {name: value for name, value in os.environ.items()
            if not name.startswith(("VELLUM_", "NODE_")) and name not in ("LD_LIBRARY_PATH", "PYTHONPATH")}
    home = root / "home"
    home.mkdir(exist_ok=True)
    python = str(Path(sys.executable).parent)
    if sys.platform == "win32":
        kept.update(PATH=os.pathsep.join((python, os.path.join(os.environ["SystemRoot"], "System32"))),
                    LOCALAPPDATA=str(home), APPDATA=str(home))
    else:
        kept.update(PATH=f"{python}:/usr/bin:/bin", HOME=str(home), XDG_STATE_HOME=str(home / "state"))
    return kept


def check(sdk: Path, root: Path, target: str) -> Path:
    """Run the journey with the SDK unpacked in `sdk`; the package it returns stays in `root`."""
    environment = private_environment(root)
    launcher = sdk / "sdk/bin" / ("vellum.cmd" if sys.platform == "win32" else "vellum")
    project = root / "desktop project"

    def vellum(*arguments: str, cwd: Path = project) -> dict:
        done = subprocess.run([str(launcher), "--json", *arguments], cwd=cwd, env=environment,
                              capture_output=True, check=False, timeout=600)
        try:
            answer = json.loads(done.stdout)
        except ValueError:
            answer = {}
        require(done.returncode == 0 and answer.get("ok") is True,
                f"vellum {' '.join(arguments)} failed: {(done.stdout + done.stderr).decode(errors='replace')[-4000:]}")
        print(f"vellum {arguments[0]}: {answer['status']}", file=sys.stderr, flush=True)
        return answer["data"]

    def output(name: str) -> dict:
        return json.loads((project / ".vellum/build" / target.partition("-")[0] / name).read_text(encoding="utf-8"))

    # The unchanged template first, then an application whose colors the screen can be checked for.
    vellum("create", NAME, "--directory", str(project), cwd=root)
    lock = json.loads((project / "framework.lock").read_text(encoding="utf-8"))["framework"]
    require(lock["artifact"]["verified"] and lock["artifact"]["target"] == target,
            f"the project does not pin the unpacked SDK: {lock}")
    vellum("doctor")
    vellum("build")
    vellum("test", "--scenario", "smoke")
    (project / "src/App.tsx").write_text(APP, encoding="utf-8")
    manifest = project / "app.toml"
    text = manifest.read_text(encoding="utf-8")
    require('persistence = "denied"' in text, "the template's app.toml has no persistence setting")
    manifest.write_text(text.replace('persistence = "denied"', 'persistence = "state-v1"'), encoding="utf-8")
    vellum("build")
    vellum("test", "--scenario", "smoke")
    picture = project / "artifacts/pressed.png"
    vellum("capture", "--scenario", "smoke", "--output", "artifacts/pressed.png")
    image = runpy.run_path(str(sdk / "vellum_png.py"))["read_png"](picture)
    at = 4 * (image.width * 80 + 120)
    require(color_near(int.from_bytes(image.pixels[at:at + 3], "big"), SECOND), "the capture shows no pressed button")

    window.TITLE = NAME
    screen, display = open_screen()
    environment.update({name: os.environ[name] for name in ("DISPLAY",) if name in os.environ})
    away = root / "desktop application" / PACKAGE
    hidden = sdk.with_name(sdk.name + "-hidden")
    try:
        vellum("run", "--no-build")
        process = output("running.json")["process"]
        require(find_window(screen, process, lambda: True), "vellum run opened no window")
        shows(screen, FIRST, "the opened application does not draw its button")
        screen.close()

        def gone() -> bool:
            screen.window = 0
            return not screen.find(process)
        require(window.wait_for(gone, 60), "the opened application did not close")
        vellum("package", "--output", "dist")
        away.parent.mkdir()
        (project / "dist" / PACKAGE).rename(away)
        project.rename(root / "desktop project-hidden")
        sdk.rename(hidden)
        try:
            open_package(screen, away, environment, root)
        finally:
            hidden.rename(sdk)
    finally:
        if display is not None:
            display.terminate()
            display.wait()
            del os.environ["DISPLAY"]
    return away


def main() -> int:
    if len(sys.argv) != 3 or sys.argv[1] != "--open":
        print(__doc__, file=sys.stderr)
        return 2
    root = Path(os.environ["HOME"])
    window.TITLE = NAME
    screen, display = open_screen()
    try:
        open_package(screen, Path(sys.argv[2]).resolve(), private_environment(root), root)
    finally:
        if display is not None:
            display.terminate()
            display.wait()
    print("the packaged application opened, drew, took a click, closed and kept its state")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
