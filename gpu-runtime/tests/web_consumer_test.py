#!/usr/bin/env python3
"""Install this browser build of gpu-runtime, link a page against it and run it.

The page convolves blocks on WebGPU and compares every sample. A second run drops
the page's GPU commands, and must report that every sample is zero: that is what a
command buffer the browser rejects looks like. Exits 77 where Chrome has no WebGPU
adapter, unless GPU_RUNTIME_REQUIRE_ADAPTER=1, which also requires the adapter to
time its passes: an untimed pass never uses the timestamp slots.
"""

from __future__ import annotations

import argparse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading

SOURCE = Path(__file__).resolve().parent
sys.path.insert(0, str(SOURCE.parents[1] / "web/tests"))
from run_text_semantics_browser import (  # noqa: E402
    ProofProgress, headless_mode_arguments, select_chrome, stop_browser, wait_for_proof,
)


def visit(root: Path, page: str) -> dict[str, object]:
    progress = ProofProgress()
    result: dict[str, object] = {}

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args: object, **kwargs: object) -> None:
            super().__init__(*args, directory=str(root), **kwargs)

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

    chrome = select_chrome()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory(prefix="gpu-runtime-web-") as profile:
            process = subprocess.Popen(
                [chrome, *headless_mode_arguments(chrome), "--no-first-run",
                 "--disable-background-networking", f"--user-data-dir={profile}",
                 f"http://127.0.0.1:{server.server_port}/{page}"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=os.name == "posix")
            try:
                wait_for_proof(progress, process)
            finally:
                stop_browser(process, process_group=process.pid if os.name == "posix" else None)
    finally:
        server.shutdown()
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    for name in ("build", "cmake", "toolchain", "generator", "version"):
        parser.add_argument(f"--{name}", required=True)
    args = parser.parse_args()
    required = os.environ.get("GPU_RUNTIME_REQUIRE_ADAPTER") == "1"
    with tempfile.TemporaryDirectory(prefix="gpu-runtime-web-consumer-") as temporary:
        prefix, consumer = Path(temporary, "prefix"), Path(temporary, "consumer")
        subprocess.run([args.cmake, "--install", args.build, "--prefix", str(prefix)],
                       check=True, stdout=subprocess.DEVNULL)
        subprocess.run([
            args.cmake, "-S", str(SOURCE / "web-consumer"), "-B", str(consumer),
            "-G", args.generator, "-DCMAKE_BUILD_TYPE=Release",
            f"-DCMAKE_TOOLCHAIN_FILE={args.toolchain}", f"-DEXPECTED_VERSION={args.version}",
            f"-DVellumGpuRuntime_DIR={prefix}/lib/cmake/VellumGpuRuntime"], check=True)
        subprocess.run([args.cmake, "--build", str(consumer)], check=True)
        shutil.copy2(SOURCE / "web-consumer/index.html", consumer)
        computed = visit(consumer, "index.html")
        print(f"computed: {computed}")
        if computed["verdict"] == "no adapter" and not required:
            return 77
        dropped = visit(consumer, "index.html?drop-commands")
        print(f"control, commands dropped: {dropped}")
    passed = computed["verdict"] == "passed" and not computed["errors"]
    if required and computed.get("timed") is not True:
        print("the adapter has no timestamp-query, so no timed pass ran")
        passed = False
    return 0 if passed and dropped["verdict"] == "every sample is zero" else 1


if __name__ == "__main__":
    raise SystemExit(main())
