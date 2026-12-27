from __future__ import annotations

import base64
import hashlib
import json
import shutil
import subprocess
from pathlib import Path
import socket
import socketserver
import struct
import sys
import tempfile
import threading
import unittest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "cli"))
from vellum_cdp import CdpAdmission
from vellum_cdp_client import (CANVAS_DATA_URLS_EXPRESSION, IMAGE_DATA_URLS_EXPRESSION,
                               CdpClient, CdpClientError, FIXED_EXPRESSIONS, STATIC_SVG_EXPRESSION)
sys.path.pop(0)


def vellum_cdp_client_module():
    import vellum_cdp_client
    return vellum_cdp_client


def _read_headers(connection: socket.socket) -> bytes:
    value = bytearray()
    while b"\r\n\r\n" not in value:
        chunk = connection.recv(4096)
        if not chunk:
            return bytes(value)
        value.extend(chunk)
    return bytes(value)


def _read_client_frame(connection: socket.socket) -> bytes:
    first, second = connection.recv(2)
    del first
    length = second & 0x7F
    if length == 126:
        length = struct.unpack("!H", connection.recv(2))[0]
    mask = connection.recv(4)
    payload = connection.recv(length)
    return bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))


def _send_server_frame(connection: socket.socket, payload: bytes) -> None:
    connection.sendall(bytes([0x81, len(payload)]) + payload)


class _FakeCdpHandler(socketserver.BaseRequestHandler):
    screenshot_delay = 0.0
    listing_delay = 0.0
    loading_polls = 0
    evaluations = 0
    empty_listings = 0

    def handle(self) -> None:
        headers = _read_headers(self.request)
        first_line = headers.split(b"\r\n", 1)[0]
        target = first_line.split(b" ", 2)[1].decode()
        if target == "/json/version":
            body = json.dumps({
                "Browser": "Chrome/151",
                "webSocketDebuggerUrl": (
                    "ws://127.0.0.1:0/devtools/browser/test"
                ),
            }, separators=(",", ":")).encode()
            self.request.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Length: "
                + str(len(body)).encode()
                + b"\r\nConnection: close\r\n\r\n"
                + body
            )
            return
        if target == "/json/list":
            if _FakeCdpHandler.listing_delay:
                import time
                time.sleep(_FakeCdpHandler.listing_delay)
            if _FakeCdpHandler.empty_listings > 0:
                _FakeCdpHandler.empty_listings -= 1
                listed = []
            else:
                listed = [{
                "type": "page",
                "url": "http://127.0.0.1:8000/index.html",
                "webSocketDebuggerUrl": (
                    "ws://127.0.0.1:0/devtools/page/test"
                ),
                }]
            body = json.dumps(listed, separators=(",", ":")).encode()
            self.request.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Length: "
                + str(len(body)).encode()
                + b"\r\nConnection: close\r\n\r\n"
                + body
            )
            return
        key = next(
            line.split(b":", 1)[1].strip()
            for line in headers.split(b"\r\n")
            if line.lower().startswith(b"sec-websocket-key:")
        )
        accept = base64.b64encode(hashlib.sha1(
            key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
        ).digest())
        self.request.sendall(
            b"HTTP/1.1 101 Switching Protocols\r\n"
            b"Upgrade: websocket\r\nConnection: Upgrade\r\n"
            b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n"
        )
        paused = False
        while True:
            try:
                command = json.loads(_read_client_frame(self.request))
            except (OSError, ValueError):
                return
            method = command["method"]
            if method == "Emulation.setVirtualTimePolicy":
                paused = command["params"].get("policy") != "advance"
            if method == "Page.captureScreenshot" and paused:
                # Chrome never produces the frame while virtual time is paused.
                import time
                time.sleep(5)
                continue
            if method == "Page.captureScreenshot":
                # A loaded VM's software compositor: a healthy browser that
                # answers this one command slowly.
                import time
                time.sleep(_FakeCdpHandler.screenshot_delay)
            if method == "Runtime.evaluate":
                _FakeCdpHandler.evaluations += 1
                ready = _FakeCdpHandler.evaluations > _FakeCdpHandler.loading_polls
                result = {"result": {"type": "boolean", "value": ready}}
            elif method == "Page.navigate":
                result = {"frameId": "frame-1"}
            elif method == "DOMSnapshot.captureSnapshot":
                result = {"documents": [{"computedStyles": ["color"]}]}
            else:
                result = {}
            _send_server_frame(self.request, json.dumps({"id": command["id"], "result": result}).encode())


class CdpClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.socket_path = Path(self.temporary.name) / "upstream.sock"
        self.server = socketserver.UnixStreamServer(str(self.socket_path), _FakeCdpHandler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        self.socket_path.unlink(missing_ok=True)
        self.temporary.cleanup()

    def test_authenticated_discovery_navigation_and_snapshot(self) -> None:
        with CdpAdmission(str(self.socket_path)) as admission:
            client = CdpClient(admission.endpoint)
            discovery = client.discover()
            self.assertEqual(discovery["Browser"], "Chrome/151")
            client.connect()
            try:
                self.assertEqual(client.navigate("http://127.0.0.1:8000/"), {"frameId": "frame-1"})
                snapshot = client.capture_dom_snapshot(["color"])
                self.assertIn("documents", snapshot)
            finally:
                client.close()

    def test_connect_waits_for_a_page_target_the_browser_has_not_listed_yet(self) -> None:
        # A browser launched with a URL opens its DevTools port before the
        # first page target is listed; the one-shot listing came back empty.
        _FakeCdpHandler.empty_listings = 3
        self.addCleanup(setattr, _FakeCdpHandler, "empty_listings", 0)
        with CdpAdmission(str(self.socket_path)) as admission:
            client = CdpClient(admission.endpoint)
            client.connect(page_wait=5.0)
            client.close()
            self.assertEqual(_FakeCdpHandler.empty_listings, 0)

    def test_connect_without_a_wait_still_fails_on_the_first_empty_listing(self) -> None:
        _FakeCdpHandler.empty_listings = 1
        self.addCleanup(setattr, _FakeCdpHandler, "empty_listings", 0)
        with CdpAdmission(str(self.socket_path)) as admission:
            client = CdpClient(admission.endpoint)
            with self.assertRaisesRegex(CdpClientError, "omitted a page target$"):
                client.connect()

    def test_connect_names_the_wait_when_no_page_target_ever_appears(self) -> None:
        _FakeCdpHandler.empty_listings = 10_000
        self.addCleanup(setattr, _FakeCdpHandler, "empty_listings", 0)
        with CdpAdmission(str(self.socket_path)) as admission:
            client = CdpClient(admission.endpoint)
            with self.assertRaisesRegex(CdpClientError, "omitted a page target after waiting 0.3s"):
                client.connect(page_wait=0.3)

    def test_connect_rejects_an_unbounded_page_wait(self) -> None:
        with CdpAdmission(str(self.socket_path)) as admission:
            client = CdpClient(admission.endpoint)
            with self.assertRaises(CdpClientError):
                client.connect(page_wait=61)

    def test_a_slow_command_names_itself_and_a_longer_bound_waits_for_it(self) -> None:
        # The HTML import failures said only "timed out": the 2 s readiness
        # poll bound also bounded every capture command. A command now names
        # itself and its bound, and the capture's longer bound waits for it.
        # The short bound is for the capture alone: on a loaded host the fake
        # takes longer than that to answer discovery, as the delay here does.
        _FakeCdpHandler.screenshot_delay = 0.6
        _FakeCdpHandler.listing_delay = 0.3
        log = Path(self.temporary.name) / "timings.jsonl"
        try:
            with CdpAdmission(str(self.socket_path)) as admission:
                client = CdpClient(admission.endpoint)
                client.connect()
                client.set_timeout(0.2)
                try:
                    with self.assertRaisesRegex(
                        CdpClientError, r"CDP Page.captureScreenshot got no response within 0.2 s"
                    ):
                        client.capture_screenshot()
                finally:
                    client.close()
                # The fake serves one connection at a time; let it finish the
                # slow answer to the closed session before connecting again.
                client = CdpClient(admission.endpoint)
                client.connect()
                try:
                    client.set_timeout(0.2)
                    client.set_timeout(15.0)
                    import os
                    os.environ["VELLUM_CDP_TIMING_LOG"] = str(log)
                    try:
                        with self.assertRaisesRegex(CdpClientError, "not a PNG|omitted PNG"):
                            client.capture_screenshot()
                    finally:
                        del os.environ["VELLUM_CDP_TIMING_LOG"]
                finally:
                    client.close()
        finally:
            _FakeCdpHandler.screenshot_delay = 0.0
            _FakeCdpHandler.listing_delay = 0.0
        rows = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual([row["method"] for row in rows], ["Page.captureScreenshot"])
        self.assertGreaterEqual(rows[-1]["seconds"], 0.5)
        with self.assertRaises(CdpClientError):
            client.set_timeout(0)

    def test_settling_then_a_screenshot_is_answered(self) -> None:
        # settle_idle no longer pauses virtual time, so the surface screenshot
        # that follows it is answered.
        with CdpAdmission(str(self.socket_path)) as admission:
            client = CdpClient(admission.endpoint, timeout=1.0)
            client.connect()
            try:
                client.settle_idle(quiet_period=0.05, timeout=2, budget_ms=50)
                with self.assertRaisesRegex(CdpClientError, "not a PNG|omitted PNG"):
                    client.capture_screenshot()
            finally:
                client.close()

    def test_settle_waits_for_the_page_to_finish_loading(self) -> None:
        _FakeCdpHandler.loading_polls = 3
        _FakeCdpHandler.evaluations = 0
        try:
            with CdpAdmission(str(self.socket_path)) as admission:
                client = CdpClient(admission.endpoint, timeout=1.0)
                client.connect()
                try:
                    client.settle_idle(quiet_period=0.05, timeout=2, budget_ms=50)
                    self.assertEqual(_FakeCdpHandler.evaluations, 4)
                    _FakeCdpHandler.loading_polls = 10 ** 6
                    with self.assertRaisesRegex(CdpClientError, "did not finish loading"):
                        client.settle_idle(quiet_period=0.05, timeout=0.3, budget_ms=50)
                finally:
                    client.close()
        finally:
            _FakeCdpHandler.loading_polls = 0

    def test_runtime_evaluate_accepts_only_fixed_capture_expressions(self) -> None:
        client = object.__new__(CdpClient)
        client._socket = None
        for params in ({"expression": "fetch('/x')", "returnByValue": True},
                       {"expression": vellum_cdp_client_module().READINESS_EXPRESSION},
                       {"expression": vellum_cdp_client_module().READINESS_EXPRESSION,
                        "returnByValue": True, "awaitPromise": True},
                       {"expression": vellum_cdp_client_module().STATIC_SVG_EXPRESSION,
                        "returnByValue": True}):
            with self.subTest(params=params):
                with self.assertRaisesRegex(CdpClientError, "limited to the fixed capture expressions"):
                    client.command("Runtime.evaluate", params)

    def test_paused_virtual_time_hangs_the_screenshot(self) -> None:
        # The negative control: what the old settle left behind.
        import vellum_cdp_client
        vellum_cdp_client.ALLOWED_COMMANDS.add("Emulation.setVirtualTimePolicy")
        try:
            with CdpAdmission(str(self.socket_path)) as admission:
                client = CdpClient(admission.endpoint)
                client.connect()
                try:
                    client.command("Emulation.setVirtualTimePolicy", {
                        "policy": "pauseIfNetworkFetchesPending", "budget": 1000,
                    })
                    client.set_timeout(0.5)
                    with self.assertRaisesRegex(CdpClientError, "Page.captureScreenshot got no response"):
                        client.capture_screenshot()
                finally:
                    client.close()
        finally:
            vellum_cdp_client.ALLOWED_COMMANDS.discard("Emulation.setVirtualTimePolicy")

    def test_wait_for_dom_is_bounded_and_retries_until_document_is_ready(self) -> None:
        client = object.__new__(CdpClient)
        responses = iter(({}, {"root": {"childNodeCount": 1}}))
        calls: list[str] = []

        def command(method: str, params: dict[str, object] | None = None) -> dict[str, object]:
            del params
            calls.append(method)
            if method == "DOM.getDocument":
                return next(responses)
            return {}

        client.command = command  # type: ignore[method-assign]
        client.wait_for_dom(timeout=1)
        self.assertEqual(calls, ["DOM.enable", "DOM.getDocument", "DOM.getDocument"])

    def test_wait_for_dom_rejects_unbounded_timeout(self) -> None:
        client = object.__new__(CdpClient)
        with self.assertRaises(CdpClientError):
            client.wait_for_dom(timeout=121)

    def documents(self, *shown: tuple[str, str], navigated: dict[str, str] | None = None) -> CdpClient:
        """A client whose page shows these (loader id, URL) documents in turn, the last one for good."""
        client = object.__new__(CdpClient)
        rest = list(shown)

        def command(method: str, params: dict[str, object] | None = None) -> dict[str, object]:
            if method == "Page.navigate":
                return navigated or {}
            if method == "Page.getFrameTree":
                loader, url = rest.pop(0) if len(rest) > 1 else rest[0]
                return {"frameTree": {"frame": {"loaderId": loader, "url": url}}}
            return {}

        client.command = command  # type: ignore[method-assign]
        client.shown = rest  # type: ignore[attr-defined]
        return client

    def test_a_started_page_is_not_ready_while_it_is_blank(self) -> None:
        client = self.documents(("1", "about:blank"), ("1", "about:blank"), ("2", "http://127.0.0.1:8000/index.html"))
        client.wait_for_document(timeout=5)
        self.assertEqual(len(client.shown), 1)

    def test_navigation_waits_for_the_new_document_whatever_its_url(self) -> None:
        # Chrome adds the slash, and a page's own script can change its address.
        client = self.documents(("1", "http://127.0.0.1:8000/a"), ("1", "http://127.0.0.1:8000/a"),
                                ("2", "http://127.0.0.1:8000/home"), navigated={"loaderId": "2"})
        client.navigate("http://127.0.0.1:8000")
        self.assertEqual(len(client.shown), 1)

    def test_a_page_that_never_opens_is_refused_and_names_what_is_shown(self) -> None:
        client = self.documents(("1", "about:blank"))
        with self.assertRaisesRegex(CdpClientError, "still showed 'about:blank' after waiting 0.05s"):
            client.wait_for_document(timeout=0.05)

    def test_navigation_rejects_browser_error_result(self) -> None:
        client = object.__new__(CdpClient)
        client.command = lambda method, params=None: (
            {"errorText": "net::ERR_CONNECTION_REFUSED"}
            if method == "Page.navigate" else {}
        )  # type: ignore[method-assign]
        with self.assertRaisesRegex(CdpClientError, "navigation failed"):
            client.navigate("http://127.0.0.1:8000/")

    def test_viewport_requires_bounded_integer_metrics(self) -> None:
        client = object.__new__(CdpClient)
        client.command = lambda method, params=None: {
            "visualViewport": {"clientWidth": 1280, "clientHeight": 720},
        }  # type: ignore[method-assign]
        self.assertEqual(client.viewport(), {"width": 1280, "height": 720})

    def test_screenshot_rejects_non_png_data(self) -> None:
        client = object.__new__(CdpClient)
        client.command = lambda method, params=None: {"data": "bm90LXB u".replace(" ", "")}  # type: ignore[method-assign]
        with self.assertRaisesRegex(CdpClientError, "not a PNG"):
            client.capture_screenshot()

    def test_canvas_capture_reads_uncomposited_rgba_data_urls(self) -> None:
        client = object.__new__(CdpClient)
        calls = []
        encoded = base64.b64encode(b"\x89PNG\r\n\x1a\n").decode("ascii")
        client.command = lambda method, params=None: (
            calls.append((method, params)) or {
                "result": {"value": [f"data:image/png;base64,{encoded}"]},
            }
        )  # type: ignore[method-assign]
        captures = client.capture_canvas_data_urls()
        self.assertEqual(captures, [{"mimeType": "image/png", "data": encoded}])
        self.assertEqual(calls[0][0], "Runtime.evaluate")
        self.assertTrue(calls[0][1]["returnByValue"])

    def test_canvas_capture_keeps_unreadable_canvases_as_none(self) -> None:
        client = object.__new__(CdpClient)
        encoded = base64.b64encode(b"\x89PNG\r\n\x1a\n").decode("ascii")
        client.command = lambda method, params=None: {
            "result": {"value": [None, f"data:image/png;base64,{encoded}"]},
        }  # type: ignore[method-assign]
        self.assertEqual(client.capture_canvas_data_urls(),
                         [None, {"mimeType": "image/png", "data": encoded}])

    def test_static_svg_capture_awaits_the_bounded_image_decode(self) -> None:
        client = object.__new__(CdpClient)
        encoded = base64.b64encode(b"\x89PNG\r\n\x1a\n").decode("ascii")
        calls = []
        client.command = lambda method, params=None: (
            calls.append((method, params)) or {
                "result": {"value": [f"data:image/png;base64,{encoded}", None]},
            }
        )  # type: ignore[method-assign]
        self.assertEqual(client.capture_static_svg_data_urls(), [
            {"mimeType": "image/png", "data": encoded}, None])
        self.assertEqual(calls[0][1], {
            "expression": STATIC_SVG_EXPRESSION, "returnByValue": True, "awaitPromise": True,
        })

    @unittest.skipIf(shutil.which("node") is None, "node is not installed")
    def test_canvas_expression_yields_null_for_tainted_and_empty_canvases(self) -> None:
        # Run the page expression against canvases that behave like the
        # browser's: a tainted canvas throws SecurityError from toDataURL, and
        # a zero-area canvas returns "data:,".
        script = """
const canvas = (width, height, read) => ({ width, height, toDataURL: read });
const canvases = [
  canvas(4, 4, () => 'data:image/png;base64,AAAA'),
  canvas(4, 4, () => { throw new Error('SecurityError'); }),
  canvas(0, 4, () => 'data:,'),
];
globalThis.document = { querySelectorAll: () => canvases };
process.stdout.write(JSON.stringify(eval(process.argv[1])));
"""
        result = subprocess.run(
            ["node", "-e", script, CANVAS_DATA_URLS_EXPRESSION],
            capture_output=True, text=True, timeout=30, check=True,
        )
        self.assertEqual(json.loads(result.stdout),
                         ["data:image/png;base64,AAAA", None, None])

    def test_image_capture_uses_its_own_fixed_expression(self) -> None:
        client = object.__new__(CdpClient)
        calls = []
        encoded = base64.b64encode(b"\x89PNG\r\n\x1a\n").decode("ascii")
        client.command = lambda method, params=None: (
            calls.append(params) or {"result": {"value": [None, f"data:image/png;base64,{encoded}"]}}
        )  # type: ignore[method-assign]
        self.assertEqual(client.capture_image_data_urls(),
                         [None, {"mimeType": "image/png", "data": encoded}])
        self.assertEqual(calls[0]["expression"], IMAGE_DATA_URLS_EXPRESSION)
        self.assertIn(IMAGE_DATA_URLS_EXPRESSION, FIXED_EXPRESSIONS)

    def test_image_capture_total_is_bounded(self) -> None:
        import vellum_cdp_client as module
        client = object.__new__(CdpClient)
        encoded = base64.b64encode(b"\x89PNG\r\n\x1a\n" + bytes(1000)).decode("ascii")
        client.command = lambda method, params=None: {
            "result": {"value": [f"data:image/png;base64,{encoded}"] * 3}}  # type: ignore[method-assign]
        original = module.MAX_IMAGE_CAPTURE_BYTES
        module.MAX_IMAGE_CAPTURE_BYTES = 2000
        try:
            with self.assertRaisesRegex(CdpClientError, "bounded total"):
                client.capture_image_data_urls()
        finally:
            module.MAX_IMAGE_CAPTURE_BYTES = original

    @unittest.skipIf(shutil.which("node") is None, "node is not installed")
    def test_image_expression_captures_only_plain_loaded_images(self) -> None:
        script = """
const style = (over) => Object.assign({ paddingTop: '0px', paddingRight: '0px', paddingBottom: '0px',
  paddingLeft: '0px', borderTopWidth: '0px', borderRightWidth: '0px', borderBottomWidth: '0px',
  borderLeftWidth: '0px', objectFit: 'fill', transform: 'none', filter: 'none', opacity: '1',
  borderRadius: '0px', clipPath: 'none', visibility: 'visible', mixBlendMode: 'normal',
  contentVisibility: 'visible' }, over);
const image = (over, complete = true, width = 10) => ({ complete, naturalWidth: width,
  style: style(over), getBoundingClientRect: () => ({ width: 8, height: 4 }) });
const under = (over, parentOver) => Object.assign(image(over), { parentElement: { style: style(parentOver) } });
const nested = image({});
nested.parentElement = { style: style({ opacity: '0.5' }), parentElement: { style: style({ opacity: '0.5' }) } };
const deep = image({});
deep.parentElement = { style: style({}), parentElement: { style: style({ opacity: '0' }) } };
const images = [image({}), image({ objectFit: 'cover' }), image({ borderRadius: '4px' }),
  image({ paddingTop: '2px' }), image({}, false), image({}, true, 0), image({ opacity: '0.5' }),
  image({ visibility: 'hidden' }), image({ visibility: 'collapse' }),
  under({}, { opacity: '0' }), nested, under({}, { filter: 'opacity(0)' }),
  under({}, { display: 'none' }), under({}, {}), deep, image({ mixBlendMode: 'multiply' }),
  image({ contentVisibility: 'hidden' }), under({}, { mixBlendMode: 'screen' }),
  under({}, { contentVisibility: 'hidden' })];
let drawn = null;
globalThis.window = { devicePixelRatio: 2 };
globalThis.getComputedStyle = (node) => node.style;
globalThis.document = {
  querySelectorAll: () => images,
  createElement: () => ({ getContext: () => ({ drawImage: (...a) => { drawn = a.slice(1); } }),
    toDataURL: function () { return 'data:image/png;base64,' + this.width + 'x' + this.height; } }),
};
process.stdout.write(JSON.stringify([eval(process.argv[1]), drawn]));
"""
        result = subprocess.run(["node", "-e", script, IMAGE_DATA_URLS_EXPRESSION],
                                capture_output=True, text=True, timeout=30, check=True)
        urls, drawn = json.loads(result.stdout)
        self.assertEqual(urls, ["data:image/png;base64,16x8"] + [None] * 8 + [None] * 4
                         + ["data:image/png;base64,16x8", None, None, None, None, None])
        self.assertEqual(drawn, [0, 0, 16, 8])

    def test_canvas_capture_rejects_non_png_data_urls(self) -> None:
        client = object.__new__(CdpClient)
        client.command = lambda method, params=None: {
            "result": {"value": ["data:image/png;base64,bm90LXB u".replace(" ", "")]},
        }  # type: ignore[method-assign]
        with self.assertRaisesRegex(CdpClientError, "invalid or oversized PNG"):
            client.capture_canvas_data_urls()

    def test_settle_idle_uses_real_time_and_returns_stable_snapshot(self) -> None:
        client = object.__new__(CdpClient)
        client._events = []
        calls: list[str] = []

        def command(method: str, params: dict[str, object] | None = None) -> dict[str, object]:
            del params
            calls.append(method)
            if method == "Runtime.evaluate":
                return {"result": {"value": calls.count("Runtime.evaluate") > 2}}
            if method == "DOMSnapshot.captureSnapshot":
                return {"documents": [{"nodes": {"nodeName": ["HTML"]}}]}
            return {}

        client.command = command  # type: ignore[method-assign]
        snapshot = client.settle_idle(quiet_period=0.05, timeout=2, budget_ms=50)
        self.assertIn("documents", snapshot)
        self.assertNotIn("Emulation.setVirtualTimePolicy", calls)
        # It polled the load and font readiness until it held, then settled.
        self.assertEqual(calls.count("Runtime.evaluate"), 3)
        self.assertLess(calls.index("Runtime.evaluate"), calls.index("DOMSnapshot.captureSnapshot"))

    def test_client_rejects_public_navigation_and_unbounded_styles(self) -> None:
        with CdpAdmission(str(self.socket_path)) as admission:
            client = CdpClient(admission.endpoint)
            with self.assertRaises(CdpClientError):
                client.navigate("https://example.com/")
            with self.assertRaises(CdpClientError):
                client.capture_dom_snapshot([])
            with self.assertRaises(CdpClientError):
                client.capture_dom_snapshot(["color"] * 129)

    def test_client_rejects_unapproved_commands_and_timeout(self) -> None:
        with CdpAdmission(str(self.socket_path)) as admission:
            client = CdpClient(admission.endpoint)
            with self.assertRaises(CdpClientError):
                client.command("Runtime.evaluate")
            with self.assertRaises(CdpClientError):
                CdpClient(admission.endpoint, timeout=121)


class AuthoredEventProbeBoundTests(unittest.TestCase):
    def _client(self, result):
        client = CdpClient.__new__(CdpClient)
        client.command = lambda method, params=None: {"result": result}
        return client

    def test_over_bound_probe_is_not_captured_instead_of_failing(self) -> None:
        # The probe returns null above 8192 elements; the import must not abort.
        null = {"type": "object", "subtype": "null", "value": None}
        self.assertIsNone(self._client(null).capture_authored_events())

    def test_malformed_probe_result_still_raises(self) -> None:
        with self.assertRaises(CdpClientError):
            self._client({"type": "string", "value": "nope"}).capture_authored_events()

    def test_bounded_probe_rows_are_returned(self) -> None:
        rows = [["div", ["click"]]]
        self.assertEqual(self._client({"type": "object", "value": rows}).capture_authored_events(), rows)


if __name__ == "__main__":
    unittest.main()
