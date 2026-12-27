"""Runs a page of the web host's tests in headless Chrome under DevTools.

The browser is VELLUM_CHROME_PATH and nothing else. Without it a run exits 77,
which ctest reports as a skip.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from run_editor_session_browser import (  # noqa: E402
    SKIP, CdpAdmission, CdpClientError, CheckFailure, FixtureCdp, browser,
    headless_mode_arguments, stop_browser,
)


class Page(FixtureCdp):
    """The editor session's client, with composition and plain key input."""

    EXTRA = FixtureCdp.EXTRA | {"Input.imeSetComposition"}
    checks = 0
    failures = 0

    def check(self, ok: bool, what: str, seen: object = None) -> None:
        self.checks += 1
        if not ok:
            self.failures += 1
            print(f"FAIL {what}: {seen!r}")

    def expect(self, call: str, wanted: object, what: str) -> None:
        seen = self.fixture(call)
        self.check(seen == wanted, what, seen)

    def key(self, name: str, text: str = "", modifiers: int = 0) -> None:
        """DevTools modifiers: 1 Alt, 2 Control, 4 Meta, 8 Shift."""
        codes = {"Tab": 9, "Backspace": 8, "Enter": 13, "Escape": 27}
        code = codes.get(name, ord(name.upper()[0]) if len(name) == 1 else 0)
        for kind in ("keyDown", "keyUp"):
            self.command("Input.dispatchKeyEvent", {
                "type": kind, "key": name, "modifiers": modifiers, "windowsVirtualKeyCode": code,
                **({"text": text} if text and kind == "keyDown" else {}),
            })

    def click(self, x: float, y: float) -> None:
        self.mouse("mousePressed", x, y)
        self.mouse("mouseReleased", x, y)

    def wheel(self, x: float, y: float, delta: float) -> None:
        self.command("Input.dispatchMouseEvent", {
            "type": "mouseWheel", "x": x, "y": y, "deltaX": 0, "deltaY": delta})

    def size(self, width: int, height: int, ratio: float) -> None:
        self.command("Emulation.setDeviceMetricsOverride", {
            "width": width, "height": height, "deviceScaleFactor": ratio, "mobile": False})


class QuietHandler(SimpleHTTPRequestHandler):
    log_message = lambda *_: None  # noqa: E731


def wait_until_booted(page: Page) -> None:
    deadline = time.monotonic() + 30
    while True:
        try:
            if page.fixture("booted"):
                return
        except CheckFailure as failure:
            if "is not defined" not in str(failure):
                raise
        if time.monotonic() > deadline:
            raise CheckFailure("the page did not start")
        time.sleep(0.1)


def run(folder: Path, verify: Callable[[Page], None]) -> int:
    chrome = browser()
    if chrome is None:
        print("skipped: VELLUM_CHROME_PATH is not set")
        return SKIP
    # Over HTTP: a module this large does not fit in a DevTools message.
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=str(folder)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory(prefix="vellum-web-host-") as profile:
        process = subprocess.Popen([
            chrome, *headless_mode_arguments(chrome), "--enable-unsafe-swiftshader",
            "--no-first-run", "--disable-background-networking", "--disable-crash-reporter",
            *CdpAdmission.chrome_launch_arguments(), "--window-size=800,600",
            f"--user-data-dir={profile}", "about:blank",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=os.name == "posix")
        page = None
        try:
            port = CdpAdmission.wait_for_desktop_port(profile)
            with CdpAdmission(("127.0.0.1", port)) as admission:
                page = Page(admission.endpoint, timeout=30, files={})
                page.connect(page_wait=20)
                page.size(800, 600, 1)
                page.navigate(f"http://127.0.0.1:{server.server_port}/index.html")
                wait_until_booted(page)
                verify(page)
                page.expect("errors", [], "the page reports no error")
        except (CheckFailure, CdpClientError) as failure:
            print(f"FAIL {failure}")
            return 1
        finally:
            server.shutdown()
            if page is not None:
                page.close()
            stop_browser(process, process_group=process.pid if os.name == "posix" else None)
    print(f"{folder.name}: {page.checks} checks, {page.failures} failed")
    return 1 if page.failures or not page.checks else 0
