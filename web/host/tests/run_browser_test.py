#!/usr/bin/env python3
"""Open a test page in headless Chrome and take its verdict.

The page posts {"checks": n, "failures": [...], "error": ...} to /result. It
passes with at least one check, no failure and no error.
"""

from __future__ import annotations

import argparse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from run_text_semantics_browser import (  # noqa: E402
    ProofProgress, ProofTimeout, headless_mode_arguments, select_chrome, stop_browser, wait_for_proof,
)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True, type=Path, help="directory to serve")
    parser.add_argument("--page", required=True)
    args = parser.parse_args()
    chrome = select_chrome()
    progress = ProofProgress()
    result: dict[str, object] = {}

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *handler_args: object, **handler_kwargs: object) -> None:
            super().__init__(*handler_args, directory=str(args.root), **handler_kwargs)

        def log_message(self, format: str, *values: object) -> None:
            pass

        def do_GET(self) -> None:  # noqa: N802
            progress.request(self.path)
            super().do_GET()

        def do_POST(self) -> None:  # noqa: N802
            result.update(json.loads(self.rfile.read(int(self.headers["content-length"]))))
            self.send_response(204)
            self.end_headers()
            progress.deliver()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory(
                prefix="vellum-web-host-") as profile:
            chrome_stderr = Path(profile) / "chrome.stderr"
            with chrome_stderr.open("w+b") as stderr:
                process = subprocess.Popen([
                    chrome, *headless_mode_arguments(chrome), "--no-first-run",
                    "--disable-background-networking", "--enable-unsafe-swiftshader",
                    f"--user-data-dir={profile}",
                    f"http://127.0.0.1:{server.server_port}/{args.page}",
                ], stdout=subprocess.DEVNULL, stderr=stderr,
                    start_new_session=os.name == "posix")
                try:
                    wait_for_proof(progress, process)
                except ProofTimeout as timeout:
                    stderr.flush()
                    stderr.seek(0)
                    diagnostic = stderr.read().decode(errors="replace").strip()
                    raise SystemExit(
                        f"{args.page}: {timeout}\nChrome stderr:\n{diagnostic or '(empty)'}") from None
                finally:
                    stop_browser(process, process_group=process.pid if os.name == "posix" else None)
    finally:
        server.shutdown()

    for failure in result.get("failures", []):
        print(f"FAIL {failure}")
    if result.get("error"):
        print(f"ERROR {result['error']}")
    print(f"{args.page}: {result.get('checks', 0)} checks")
    passed = result.get("checks") and not result.get("failures") and not result.get("error")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
