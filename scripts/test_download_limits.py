#!/usr/bin/env python3
"""Every download CMake makes gives up on a silent connection.

A download without a limit waits forever when the server stops answering: the
retries CMake has never start, and the configure hangs until the CI step ends.
"""

from __future__ import annotations

import hashlib
import io
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
CALL = re.compile(r"\b(FetchContent_Declare|FetchContent_Populate|ExternalProject_Add|file)\s*\(", re.IGNORECASE)
CMAKE = shutil.which("cmake")


def calls(text: str) -> list[tuple[str, str]]:
    """(command, arguments) of every CMake call that can download."""
    text = re.sub(r"(?m)(^|\s)#.*$", r"\1", text)
    found = []
    for match in CALL.finditer(text):
        depth, end, quoted = 1, match.end(), False
        while depth and end < len(text):
            char = text[end]
            if char == '"' and text[end - 1] != "\\":
                quoted = not quoted
            elif not quoted:
                depth += (char == "(") - (char == ")")
            end += 1
        found.append((match[1].lower(), text[match.end():end - 1]))
    return found


def unlimited(text: str) -> list[str]:
    """Each download in a CMake file that would wait forever for a silent server."""
    bad = []
    for command, arguments in calls(text):
        words = set(re.findall(r"[^\s\"]+", arguments))
        limits = {"INACTIVITY_TIMEOUT", "TIMEOUT"} & words
        limited = any(re.search(rf"\b{name}\s+\"?[1-9]", arguments) for name in limits)
        if command == "file":
            wrong = arguments.split()[:1] == ["DOWNLOAD"] and not limited
        elif "GIT_REPOSITORY" in words:
            wrong = not ({"http.lowSpeedLimit=1"} <= words and re.search(r"http\.lowSpeedTime=[1-9]", arguments))
        else:
            wrong = bool({"URL", "SVN_REPOSITORY", "HG_REPOSITORY", "DOWNLOAD_COMMAND"} & words) and not limited
        if wrong:
            bad.append(f"{command}({' '.join(arguments.split())[:80]}")
    return bad


class DownloadLimitTests(unittest.TestCase):
    def test_every_cmake_download_has_a_limit(self) -> None:
        listing = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", "*CMakeLists.txt", "*.cmake", "*.cmake.in"],
                                 check=True, capture_output=True, text=True).stdout.split("\0")[:-1]
        downloads, bad = 0, []
        for path in listing:
            text = (ROOT / path).read_text(encoding="utf-8")
            downloads += sum(command != "file" or arguments.split()[:1] == ["DOWNLOAD"]
                             for command, arguments in calls(text))
            bad += [f"{path}: {call}" for call in unlimited(text)]
        self.assertGreaterEqual(downloads, 7)  # control: the search finds what the tree has
        self.assertEqual(bad, [], "give each INACTIVITY_TIMEOUT 60, or for git "
                                  "GIT_CONFIG http.lowSpeedLimit=1 http.lowSpeedTime=60")

    def test_a_download_without_a_limit_is_refused(self) -> None:
        for text in ('FetchContent_Declare(a URL "https://x/a.tar.gz" URL_HASH "SHA256=0")',
                     'fetchcontent_declare(a\n  URL https://x/a)',
                     'FetchContent_Declare(a URL https://x/a # INACTIVITY_TIMEOUT 60\n)',
                     'FetchContent_Declare(a URL https://x/a INACTIVITY_TIMEOUT 0)',
                     'FetchContent_Declare(a GIT_REPOSITORY https://x/a.git GIT_TAG b)',
                     'FetchContent_Declare(a GIT_REPOSITORY https://x/a.git TIMEOUT 60)',
                     'ExternalProject_Add(a URL https://x/a CONFIGURE_COMMAND "")',
                     'file(DOWNLOAD "https://x/a" "${b}" TLS_VERIFY ON STATUS s)',
                     'if(A)\nfile(DOWNLOAD https://x/a b)\nendif()'):
            with self.subTest(text=text):
                self.assertEqual(len(unlimited(text)), 1)
        for text in ('FetchContent_Declare(a URL https://x/a INACTIVITY_TIMEOUT 60)',
                     'FetchContent_Declare(a GIT_REPOSITORY https://x/a.git GIT_CONFIG http.lowSpeedLimit=1 http.lowSpeedTime=60)',
                     'file(DOWNLOAD https://x/a b TIMEOUT 60)', 'file(READ a b)', '# file(DOWNLOAD https://x/a b)'):
            with self.subTest(text=text):
                self.assertEqual(unlimited(text), [])


class Server(ThreadingHTTPServer):
    """Accepts, then says nothing, for the first ``silent`` requests."""

    daemon_threads = True

    def __init__(self, silent: int, half: bool = False) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.silent, self.half, self.requests = silent, half, 0
        self.asked, self.stop = threading.Event(), threading.Event()
        with io.BytesIO() as buffer:
            with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
                archive.addfile(tarfile.TarInfo("source/hello"), io.BytesIO())
            self.archive = buffer.getvalue()
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.stop.set()
        self.shutdown()
        self.server_close()


class Handler(BaseHTTPRequestHandler):
    server: Server

    def log_message(self, *arguments: object) -> None:
        pass

    def do_GET(self) -> None:  # noqa: N802 - the name http.server calls
        self.server.requests += 1
        self.server.asked.set()
        quiet = self.server.requests <= self.server.silent
        if quiet and not self.server.half:
            self.server.stop.wait()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.server.archive)))
        self.end_headers()
        self.wfile.write(self.server.archive[:10] if quiet else self.server.archive)
        if quiet:
            self.wfile.flush()
            self.server.stop.wait()


@unittest.skipUnless(CMAKE, "needs CMake")
class SilentServerTests(unittest.TestCase):
    """Vellum's own Draco declaration, against a server that goes silent."""

    def configure(self, server: Server, limit: bool, seconds: int,
                  shared: Path | None = None) -> subprocess.CompletedProcess[str] | None:
        """The configure's result, or None when it still hangs ``seconds`` after its first request."""
        text = (ROOT / "cmake/VellumDraco.cmake").read_text(encoding="utf-8")
        declaration = re.search(r"set\(_vellum_draco_archives .*?EXCLUDE_FROM_ALL\)", text, re.DOTALL)[0]
        for old, new in ((r'URL "https://[^"]*"', f'URL "http://127.0.0.1:{server.server_port}/a.tar.gz"'),
                         ("INACTIVITY_TIMEOUT 60", "INACTIVITY_TIMEOUT 1" if limit else "")):
            declaration, count = re.subn(old, new, declaration)
            self.assertEqual(count, 1, old)
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            (source / "CMakeLists.txt").write_text(
                "cmake_minimum_required(VERSION 3.24)\nproject(t NONE)\ninclude(FetchContent)\n"
                f'set(VELLUM_DRACO_SHA256 "{hashlib.sha256(server.archive).hexdigest()}")\n'
                f"{declaration}\nFetchContent_MakeAvailable(vellum_draco)\n"
                'file(WRITE "${CMAKE_BINARY_DIR}/done" "")\n', encoding="utf-8")
            command = [str(CMAKE), "-S", directory, "-B", f"{directory}/build", "-DVELLUM_DRACO_VERSION=1"]
            if shared is not None:
                command.append(f"-DVELLUM_MIRROR_DEPS_DIR={shared}")
                server.asked.set()  # a build that finds the archive asks for nothing
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            server.asked.wait(120)
            try:
                output, _ = process.communicate(timeout=seconds)
            except subprocess.TimeoutExpired:
                server.close()  # lets the download, and so every child, end
                process.communicate()
                return None
            if process.returncode == 0:
                self.assertTrue((source / "build/done").is_file())
                self.assertTrue((source / "build/_deps/vellum_draco-src/hello").is_file())
            return subprocess.CompletedProcess(command, process.returncode, output)

    def test_a_silent_server_is_retried(self) -> None:
        for half in (False, True):
            with self.subTest(half=half):
                server = Server(silent=1, half=half)
                self.addCleanup(server.close)
                result = self.configure(server, limit=True, seconds=180)
                self.assertIsNotNone(result, "the configure hung")
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertGreaterEqual(server.requests, 2)

    def test_builds_that_share_a_directory_download_once(self) -> None:
        server = Server(silent=0)
        self.addCleanup(server.close)
        with tempfile.TemporaryDirectory() as directory:
            shared = Path(directory)
            for expected in (1, 1):
                result = self.configure(server, limit=True, seconds=180, shared=shared)
                self.assertEqual(result.returncode if result else None, 0, result and result.stdout)
                self.assertEqual(server.requests, expected)
            # An archive that is not the pinned one is replaced, never used.
            archive = shared / "archives/draco-1.tar.gz"
            archive.write_bytes(archive.read_bytes()[:-1])
            result = self.configure(server, limit=True, seconds=180, shared=shared)
            self.assertEqual(result.returncode if result else None, 0, result and result.stdout)
            self.assertEqual(server.requests, 2)
            self.assertEqual(archive.read_bytes(), server.archive)

    def test_without_the_limit_the_configure_hangs(self) -> None:
        # Control: the server above does hang a download that has no limit.
        server = Server(silent=1)
        self.assertIsNone(self.configure(server, limit=False, seconds=5))
        self.assertEqual(server.requests, 1)


if __name__ == "__main__":
    unittest.main()
