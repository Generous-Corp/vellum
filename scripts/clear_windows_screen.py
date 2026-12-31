#!/usr/bin/env python3
"""Free the screen of a GitHub-hosted Windows machine for tests that read it.

Windows 11 can start with a full-screen sign-in page, and shows the Start menu once
that page is gone. Both lie above every window a program can open. This ends the
page, closes the menu, and fails when the middle of the screen is still covered.
It does nothing on another machine, where the screen is somebody's.
"""

from __future__ import annotations

import ctypes
import os
from pathlib import PureWindowsPath
import sys
import time

SIGN_IN, START_MENU = "wwahost.exe", "startmenuexperiencehost.exe"


def hosted(env) -> bool:
    return env.get("GITHUB_ACTIONS") == "true" and env.get("RUNNER_ENVIRONMENT") == "github-hosted"


def clear(middle_program, end_program, press_escape, wait=time.sleep, turns: int = 30) -> bool:
    """Whether nothing of the system's covered the screen for three seconds in a row."""
    quiet = 0
    for _ in range(turns):
        process, program = middle_program()
        quiet = 0 if program in (SIGN_IN, START_MENU) else quiet + 1
        if quiet == 3:
            return True
        if program == SIGN_IN:
            end_program(process)
        elif program == START_MENU:
            press_escape()
        wait(1)
    return False


class Desktop:
    def __init__(self) -> None:
        from ctypes import wintypes
        self.types = wintypes
        self.user = ctypes.WinDLL("user32")
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.user.WindowFromPoint.argtypes = [wintypes.POINT]
        self.user.WindowFromPoint.restype = wintypes.HWND
        self.user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self.kernel.OpenProcess.restype = wintypes.HANDLE
        for name in ("CloseHandle", "TerminateProcess", "QueryFullProcessImageNameW"):
            getattr(self.kernel, name).argtypes = {
                "CloseHandle": [wintypes.HANDLE], "TerminateProcess": [wintypes.HANDLE, ctypes.c_uint],
                "QueryFullProcessImageNameW": [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                               ctypes.POINTER(wintypes.DWORD)]}[name]

    def middle_program(self) -> tuple[int, str]:
        point = self.types.POINT(*(self.user.GetSystemMetrics(axis) // 2 for axis in (0, 1)))
        process = self.types.DWORD()
        self.user.GetWindowThreadProcessId(self.user.WindowFromPoint(point), ctypes.byref(process))
        handle = self.kernel.OpenProcess(0x1000, False, process.value)
        if not handle:
            return process.value, ""
        name, length = ctypes.create_unicode_buffer(1024), self.types.DWORD(1024)
        self.kernel.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(length))
        self.kernel.CloseHandle(handle)
        return process.value, PureWindowsPath(name.value).name.lower()

    def end_program(self, process: int) -> None:
        print("ending the full-screen sign-in page")
        handle = self.kernel.OpenProcess(0x1, False, process)
        if handle:
            self.kernel.TerminateProcess(handle, 1)
            self.kernel.CloseHandle(handle)

    def press_escape(self) -> None:
        print("closing the Start menu")
        for released in (0, 2):
            self.user.keybd_event(0x1B, 0x01, released, 0)


def main() -> int:
    if sys.platform != "win32" or not hosted(os.environ):
        print("not a GitHub-hosted Windows machine; nothing to do")
        return 0
    desktop = Desktop()
    if clear(desktop.middle_program, desktop.end_program, desktop.press_escape):
        print(f"the screen is free: {desktop.middle_program()[1] or 'no program'} is in the middle")
        return 0
    print(f"{desktop.middle_program()[1]} still covers the screen", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
