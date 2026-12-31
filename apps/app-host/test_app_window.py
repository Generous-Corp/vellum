#!/usr/bin/env python3
"""Black-box proof of a host's window: it opens, draws, runs a timer, takes
clicks and typing from the window system, and ends when it is closed.

usage: test_app_window.py HOST BACKEND

Reads the window's pixels from the screen. Exits 77 on Linux without a display.
"""

from __future__ import annotations

import ctypes
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

TITLE = "Vellum Application"
WIDTH, HEIGHT = 240, 160
DONE, PRESSED, IDLE = 0x30A030, 0xF0D020, 0xC02010
# Rows of 40 points: the timer, a text field, what was typed, and a button.
BUNDLE = r"""
(() => {
  let fired = false, dirty = false, name = "", cursor = 0, pressed = false;
  setTimeout(() => { fired = true; dirty = true; }, 200);
  // The first three letters of the field, as the parts of a color.
  const letters = () => "#" + [0, 1, 2].map(
    (index) => (name.charCodeAt(index) || 0).toString(16).padStart(2, "0")).join("");
  const row = (id, backgroundColor, events = {}) => ({ type: "stack", id, children: [], events,
    style: { width: 240, height: 40, backgroundColor } });
  const tree = () => { dirty = false; return JSON.stringify({
    protocol: "vellum.authoring-host.v1", tree: { type: "stack", id: "screen",
      style: { width: 240, height: 160, backgroundColor: "#000000" }, children: [
        row("timer", fired ? "#30A030" : "#803010"),
        { type: "text-input", id: "name", primitiveVersion: 1, value: name, placeholder: "",
          selection: { start: cursor, end: cursor }, style: { width: 240, height: 40 },
          children: [], events: { change: "change" } },
        row("typed", name === "" ? "#C02010" : letters()),
        row("button", pressed ? "#F0D020" : "#C02010", { press: "press" })] } }); };
  globalThis.__vellum = {
    protocol: "vellum.authoring-host.v1", renderJSON: tree, pumpJSON: tree, isDirty: () => dirty,
    dispatchJSON(request) {
      const { action, payload } = JSON.parse(request);
      if (action === "press") pressed = true;
      else { name = payload.value; cursor = payload.selection.end; }
      return tree();
    },
  };
})();
"""


class X11:
    """The window as another client of the X server sees it. XTest makes the
    server itself send the clicks and keys."""

    KEYS = {"a": 0x61, "b": 0x62, "x": 0x78, "Backspace": 0xFF08}

    class ClientMessage(ctypes.Structure):
        _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong), ("send_event", ctypes.c_int),
                    ("display", ctypes.c_void_p), ("window", ctypes.c_ulong),
                    ("message_type", ctypes.c_ulong), ("format", ctypes.c_int),
                    ("data", ctypes.c_long * 5), ("rest", ctypes.c_long * 24)]

    def __init__(self) -> None:
        self.x, self.test = ctypes.CDLL("libX11.so.6"), ctypes.CDLL("libXtst.so.6")
        pointer, number, window = ctypes.c_void_p, ctypes.c_int, ctypes.c_ulong
        for library, name, result, arguments in (
                (self.x, "XOpenDisplay", pointer, [ctypes.c_char_p]),
                (self.x, "XDefaultRootWindow", window, [pointer]),
                (self.x, "XQueryTree", number, [pointer, window] + [pointer] * 4),
                (self.x, "XFetchName", number, [pointer, window, pointer]),
                (self.x, "XFree", number, [pointer]),
                (self.x, "XSync", number, [pointer, number]),
                (self.x, "XGetGeometry", number, [pointer, window] + [pointer] * 7),
                (self.x, "XTranslateCoordinates", number,
                 [pointer, window, window, number, number] + [pointer] * 3),
                (self.x, "XGetImage", pointer, [pointer, window, number, number, ctypes.c_uint,
                                                ctypes.c_uint, ctypes.c_ulong, number]),
                (self.x, "XGetPixel", ctypes.c_ulong, [pointer, number, number]),
                (self.x, "XDestroyImage", number, [pointer]),
                (self.x, "XInternAtom", ctypes.c_ulong, [pointer, ctypes.c_char_p, number]),
                (self.x, "XSendEvent", number, [pointer, window, number, ctypes.c_long, pointer]),
                (self.x, "XSetInputFocus", number, [pointer, window, number, ctypes.c_ulong]),
                (self.x, "XKeysymToKeycode", ctypes.c_ubyte, [pointer, ctypes.c_ulong]),
                (self.test, "XTestFakeMotionEvent", number, [pointer, number, number, number, ctypes.c_ulong]),
                (self.test, "XTestFakeButtonEvent", number, [pointer, ctypes.c_uint, number, ctypes.c_ulong]),
                (self.test, "XTestFakeKeyEvent", number, [pointer, ctypes.c_uint, number, ctypes.c_ulong])):
            function = getattr(library, name)
            function.restype, function.argtypes = result, arguments
        # A window can close between two requests; Xlib would end this process.
        self.on_error = ctypes.CFUNCTYPE(number, pointer, pointer)(lambda *_: 0)
        self.x.XSetErrorHandler(self.on_error)
        # The server refuses clients for a moment after its last one left.
        self.display = wait_for(lambda: self.x.XOpenDisplay(None), 5)
        if not self.display:
            raise SystemExit("FAILED: the X server does not answer")
        self.root = self.x.XDefaultRootWindow(self.display)
        self.window = 0

    def find(self, _process: int) -> bool:
        root, parent, count = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_uint()
        children = ctypes.POINTER(ctypes.c_ulong)()
        self.x.XQueryTree(self.display, self.root, ctypes.byref(root), ctypes.byref(parent),
                          ctypes.byref(children), ctypes.byref(count))
        for window in children[:count.value]:
            name = ctypes.c_char_p()
            if self.x.XFetchName(self.display, window, ctypes.byref(name)):
                if name.value == TITLE.encode():
                    self.window = window
                self.x.XFree(name)
        if children:
            self.x.XFree(children)
        return self.window != 0

    def size(self) -> tuple[int, int]:
        root, x, y = ctypes.c_ulong(), ctypes.c_int(), ctypes.c_int()
        width, height, border, depth = (ctypes.c_uint() for _ in range(4))
        self.x.XGetGeometry(self.display, self.window, *map(
            ctypes.byref, (root, x, y, width, height, border, depth)))
        return width.value, height.value

    def pixel(self, x: int, y: int) -> int | None:
        image = self.x.XGetImage(self.display, self.window, x, y, 1, 1, 0xFFFFFFFF, 2)
        if not image:
            return None
        color = self.x.XGetPixel(image, 0, 0) & 0xFFFFFF
        self.x.XDestroyImage(image)
        return color

    def click(self, x: int, y: int) -> None:
        at_x, at_y, child = ctypes.c_int(), ctypes.c_int(), ctypes.c_ulong()
        self.x.XTranslateCoordinates(self.display, self.window, self.root, x, y,
                                     ctypes.byref(at_x), ctypes.byref(at_y), ctypes.byref(child))
        self.test.XTestFakeMotionEvent(self.display, -1, at_x, at_y, 0)
        for down in (1, 0):
            self.test.XTestFakeButtonEvent(self.display, 1, down, 0)
        self.x.XSync(self.display, 0)

    def focus(self) -> None:
        # No window manager runs here, so nothing else gives the keyboard away.
        self.x.XSetInputFocus(self.display, self.window, 2, 0)
        self.x.XSync(self.display, 0)

    def key(self, name: str) -> None:
        code = self.x.XKeysymToKeycode(self.display, self.KEYS[name])
        for down in (1, 0):
            self.test.XTestFakeKeyEvent(self.display, code, down, 0)
        self.x.XSync(self.display, 0)

    def close(self) -> None:
        atoms = [self.x.XInternAtom(self.display, name, 0)
                 for name in (b"WM_PROTOCOLS", b"WM_DELETE_WINDOW")]
        event = self.ClientMessage(type=33, window=self.window, message_type=atoms[0], format=32)
        event.data[0] = atoms[1]
        self.x.XSendEvent(self.display, self.window, 0, 0, ctypes.byref(event))
        self.x.XSync(self.display, 0)


class Win32:
    """The window as the desktop shows it, with input from the system's queue."""

    KEYS = {"a": 0x41, "b": 0x42, "x": 0x58, "Backspace": 0x08}

    def __init__(self) -> None:
        from ctypes import wintypes
        self.types = wintypes
        self.user, self.gdi = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
        handle, number, point = wintypes.HWND, ctypes.c_int, ctypes.POINTER(wintypes.POINT)
        for library, name, result, arguments in (
                (self.user, "FindWindowW", handle, [wintypes.LPCWSTR, wintypes.LPCWSTR]),
                (self.user, "GetWindowThreadProcessId", wintypes.DWORD,
                 [handle, ctypes.POINTER(wintypes.DWORD)]),
                (self.user, "IsWindowVisible", number, [handle]),
                (self.user, "GetClientRect", number, [handle, ctypes.POINTER(wintypes.RECT)]),
                (self.user, "ClientToScreen", number, [handle, point]),
                (self.user, "WindowFromPoint", handle, [wintypes.POINT]),
                (self.user, "GetAncestor", handle, [handle, ctypes.c_uint]),
                (self.user, "GetDC", wintypes.HDC, [handle]),
                (self.user, "ReleaseDC", number, [handle, wintypes.HDC]),
                (self.user, "SetWindowPos", number, [handle, handle] + [number] * 4 + [ctypes.c_uint]),
                (self.user, "SetProcessDpiAwarenessContext", number, [wintypes.HANDLE]),
                (self.user, "PostMessageW", number,
                 [handle, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]),
                (self.gdi, "GetPixel", wintypes.DWORD, [wintypes.HDC, number, number])):
            function = getattr(library, name)
            function.restype, function.argtypes = result, arguments
        # Pixels, not the points Windows shows to a program that ignores scaling.
        self.user.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        self.window = None

    def find(self, process: int) -> bool:
        window = self.user.FindWindowW(None, TITLE)
        owner = self.types.DWORD()
        if window and self.user.IsWindowVisible(window):
            self.user.GetWindowThreadProcessId(window, ctypes.byref(owner))
        if owner.value != process:
            return False
        self.window = window
        self.show_above()
        return True

    def show_above(self) -> None:
        # Above every other window, without moving or resizing it.
        self.user.SetWindowPos(self.window, self.types.HWND(-1), 0, 0, 0, 0, 0x13)

    def size(self) -> tuple[int, int]:
        area = self.types.RECT()
        self.user.GetClientRect(self.window, ctypes.byref(area))
        return area.right, area.bottom

    def on_screen(self, x: int, y: int) -> tuple[int, int]:
        point = self.types.POINT(x, y)
        self.user.ClientToScreen(self.window, ctypes.byref(point))
        # A dialog of the system can come up over the application at any time.
        over = self.user.GetAncestor(self.user.WindowFromPoint(point), 2)
        if over != self.window:
            self.show_above()
            self.count = getattr(self, "count", 0) + 1
            if self.count < 6:
                text, kind = ctypes.create_unicode_buffer(99), ctypes.create_unicode_buffer(99)
                self.user.GetWindowTextW(self.types.HWND(over), text, 99); self.user.GetClassNameW(self.types.HWND(over), kind, 99)
                after = self.user.GetAncestor(self.user.WindowFromPoint(point), 2)
                print("PROBE covered by", over, repr(text.value), repr(kind.value), "style", hex(self.user.GetWindowLongW(self.types.HWND(over), -20) & 0xFFFFFFFF), "after raising", after, "ours", self.window, "point", point.x, point.y, flush=True)
        return point.x, point.y

    def pixel(self, x: int, y: int) -> int | None:
        screen = self.user.GetDC(None)
        color = self.gdi.GetPixel(screen, *self.on_screen(x, y))
        self.user.ReleaseDC(None, screen)
        if color == 0xFFFFFFFF:
            return None
        return (color & 0xFF) << 16 | color & 0xFF00 | color >> 16

    def click(self, x: int, y: int) -> None:
        self.user.SetCursorPos(*self.on_screen(x, y))
        for button in (0x2, 0x4):
            self.user.mouse_event(button, 0, 0, 0, 0)

    def focus(self) -> None:
        """The click on the window gave it the keyboard."""

    def key(self, name: str) -> None:
        # With the scan code, as from a keyboard.
        for released in (0, 2):
            self.user.keybd_event(self.KEYS[name], self.user.MapVirtualKeyW(self.KEYS[name], 0), released, 0)

    def close(self) -> None:
        self.user.PostMessageW(self.window, 0x10, 0, 0)


def wait_for(condition, seconds: float):
    end = time.monotonic() + seconds
    while not (value := condition()) and time.monotonic() < end:
        time.sleep(0.02)
    return value


def main() -> int:
    host, backend = sys.argv[1:3]
    if sys.platform != "win32" and not os.environ.get("DISPLAY"):
        print("SKIP no display (run under xvfb-run)")
        return 77
    screen = Win32() if sys.platform == "win32" else X11()
    failures: list[str] = []

    def expect(condition: object, message: str) -> None:
        if not condition:
            failures.append(message)

    def position(row: int) -> tuple[int, int]:
        width, height = screen.size()
        return 200 * width // WIDTH, (40 * row + 20) * height // HEIGHT

    def shows(row: int, color: int, message: str, seconds: float = 10) -> None:
        seen: list[int | None] = [None]

        def matches() -> bool:
            seen[0] = screen.pixel(*position(row))
            return seen[0] is not None and all(
                abs((seen[0] >> shift & 255) - (color >> shift & 255)) <= 3 for shift in (0, 8, 16))
        if not wait_for(matches, seconds):
            failures.append(f"{message}: the screen shows "
                            f"{'nothing' if seen[0] is None else f'#{seen[0]:06X}'}, not #{color:06X}")

    with tempfile.TemporaryDirectory() as temporary:
        bundle = Path(temporary) / "app.js"
        bundle.write_text(BUNDLE, encoding="utf-8")
        with open(Path(temporary) / "output", "w+", encoding="utf-8") as output:
            process = subprocess.Popen([host, "--bundle", str(bundle)],
                                       stdout=output, stderr=subprocess.STDOUT)
            try:
                if not wait_for(lambda: screen.find(process.pid) or process.poll() is not None, 60) \
                        or process.poll() is not None:
                    failures.append("no window opened")
                else:
                    shows(0, DONE, "the timer runs and is drawn", 30)
                    shows(2, IDLE, "nothing was typed yet")
                    shows(3, IDLE, "nothing was clicked yet")
                    screen.click(*position(3))
                    shows(3, PRESSED, "a click reaches the button")
                    screen.click(*position(1))
                    time.sleep(0.5)
                    if sys.platform == "win32":
                        screen.user.SetCursorPos(*screen.on_screen(*position(1)))
                        time.sleep(0.2)
                        for button in (0x2, 0x4):
                            screen.user.mouse_event(button, 0, 0, 0, 0)
                    screen.focus()
                    # The window takes text only once it has seen the click.
                    time.sleep(0.5)
                    for key, field in (("a", 0x610000), ("x", 0x617800), ("Backspace", 0x610000), ("b", 0x616200)):
                        screen.key(key)
                        shows(2, field, f"the key {key} reaches the field", 5)
                    expect(process.poll() is None, "the application runs until its window closes")
                    screen.close()
                    try:
                        expect(process.wait(30) == 0, f"it ends cleanly, not with {process.returncode}")
                    except subprocess.TimeoutExpired:
                        failures.append("closing the window ends the application")
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait()
            output.seek(0)
            text = output.read()
        expect(f"vellum window=ok backend={backend} " in text, f"it draws with {backend}")
        expect("application error" not in text and "frame failed" not in text, "it reports no error")
        print(text, end="")
    for failure in failures:
        sys.stderr.write(f"FAILED: {failure}\n")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
