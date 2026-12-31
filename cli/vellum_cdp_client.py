#!/usr/bin/env python3
"""Bounded, dependency-free CDP client for the Vellum capture lane."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import secrets
import socket
import struct
import time
from typing import Any
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, ProxyHandler, urlopen

from vellum_cdp import CdpEndpoint
from vellum_interaction import InteractionPlanError, validate_interaction_plan


MAX_DISCOVERY_BYTES = 64 * 1024
MAX_MESSAGE_BYTES = 8 * 1024 * 1024
MAX_SCREENSHOT_BYTES = 16 * 1024 * 1024
MAX_COMPUTED_STYLES = 128
CAPTURE_STYLE_NAMES = (
    "display", "visibility", "color", "font-size", "background-image",
    "list-style-image", "content", "background-color", "font-family", "font-weight", "box-shadow",
    *(f"border-{side}-{field}" for side in ("top", "right", "bottom", "left")
      for field in ("width", "style", "color")),
    *(f"border-{corner}-radius" for corner in
      ("top-left", "top-right", "bottom-right", "bottom-left")),
    "font-style", "letter-spacing", "opacity", "appearance", "accent-color", "color-scheme",
    "mask", "clip-path", "transform", "rotate", "scale", "zoom", "text-transform",
    "text-align", "align-items", "justify-content", "justify-items", "flex-direction", "white-space",
    "padding-left", "padding-right",
)
DEFAULT_TIMEOUT = 15.0
ALLOWED_COMMANDS = {
    "DOM.enable",
    "Emulation.setDeviceMetricsOverride",
    "DOM.focus",
    "DOM.getBoxModel",
    "DOM.getDocument",
    "DOM.querySelector",
    "DOM.scrollIntoViewIfNeeded",
    "Emulation.setDeviceMetricsOverride",
    "Input.dispatchKeyEvent",
    "Input.dispatchMouseEvent",
    "Input.insertText",
    "Page.enable",
    "Page.getFrameTree",
    "Page.getLayoutMetrics",
    "Page.navigate",
    "DOMSnapshot.captureSnapshot",
    "Page.captureScreenshot",
    "Runtime.evaluate",
}
DOCUMENT_CANVAS_EXPRESSION = """(() => {
  const root = document.documentElement;
  if (!root) return null;
  const probe = document.createElement('vellum-document-canvas-probe');
  probe.style.setProperty('display', 'none', 'important');
  probe.style.setProperty('color-scheme', getComputedStyle(root).colorScheme, 'important');
  probe.style.setProperty('background-color', 'Canvas', 'important');
  root.appendChild(probe);
  try {
    return getComputedStyle(probe).backgroundColor;
  } finally {
    probe.remove();
  }
})()"""

# Runtime.evaluate runs only these fixed expressions, never caller code.
READINESS_EXPRESSION = (
    "document.readyState === 'complete' && "
    "(!document.fonts || document.fonts.status === 'loaded')"
)
# A canvas that cannot be read (tainted by cross-origin pixels, or empty)
# yields null rather than failing the whole capture.
CANVAS_DATA_URLS_EXPRESSION = (
    "Array.from(document.querySelectorAll('canvas')).map(canvas => { "
    "try { return canvas.width > 0 && canvas.height > 0 ? "
    "canvas.toDataURL('image/png') : null; } catch (error) { return null; } })"
)
# An <img> painted by the browser (SVG in particular, which the native
# renderer cannot decode) is read back at its own box size and device pixel
# ratio. Only a plain image is captured: padding, border, rounding, object-fit,
# transform, filter or opacity would change what the browser composites, and
# such an image stays an ordinary element, and so does one that is not
# visible (computed `visibility` is inherited, so a hidden ancestor counts).
# An ancestor with opacity, filter or display:none is checked too, since the
# image's own computed style does not reflect it; so do mix-blend-mode and
# content-visibility:hidden on the image or an ancestor. A page with more than 128 images
# yields an empty list, which pairs with nothing.
IMAGE_DATA_URLS_EXPRESSION = (
    "(() => { const images = Array.from(document.querySelectorAll('img')); "
    "if (images.length > 128) return []; "
    "const plain = ['paddingTop', 'paddingRight', 'paddingBottom', 'paddingLeft', "
    "'borderTopWidth', 'borderRightWidth', 'borderBottomWidth', 'borderLeftWidth']; "
    "return images.map(image => { try { "
    "if (!image.complete || image.naturalWidth <= 0) return null; "
    "const style = getComputedStyle(image); "
    "if (!plain.every(name => parseFloat(style[name]) === 0) || "
    "style.objectFit !== 'fill' || style.transform !== 'none' || "
    "style.filter !== 'none' || style.opacity !== '1' || "
    "style.borderRadius !== '0px' || style.clipPath !== 'none' || "
    "style.visibility !== 'visible' || "
    "style.mixBlendMode !== 'normal' || style.contentVisibility === 'hidden') return null; "
    "for (let up = image.parentElement; up; up = up.parentElement) { "
    "const outer = getComputedStyle(up); "
    "if (outer.opacity !== '1' || outer.filter !== 'none' || outer.display === 'none' || "
    "outer.mixBlendMode !== 'normal' || outer.contentVisibility === 'hidden') "
    "return null; } "
    "const box = image.getBoundingClientRect(), scale = window.devicePixelRatio || 1; "
    "const width = Math.round(box.width * scale), height = Math.round(box.height * scale); "
    "if (width < 1 || height < 1 || width > 4096 || height > 4096) return null; "
    "const canvas = document.createElement('canvas'); "
    "canvas.width = width; canvas.height = height; "
    "canvas.getContext('2d').drawImage(image, 0, 0, width, height); "
    "return canvas.toDataURL('image/png'); } catch (error) { return null; } }); })()"
)
# Only explicitly static artwork can be captured as a single PNG. SVG in
# image mode does not execute scripts or load external resources.
STATIC_SVG_EXPRESSION = r"""(async () => {
    const layers = Array.from(document.querySelectorAll('svg[data-vellum-static-art]'));
    if (layers.length > 16) return [];
    return Promise.all(layers.map(async layer => {
        const box = layer.getBoundingClientRect();
        const width = Math.round(box.width), height = Math.round(box.height);
        if (width < 1 || height < 1 || width > 2048 || height > 2048) return null;
        const copy = layer.cloneNode(true);
        // Standalone SVG images cannot see paint servers in sibling SVGs.
        // Copy only referenced local definitions, including gradient inheritance.
        const ns = 'http://www.w3.org/2000/svg';
        const defs = document.createElementNS(ns, 'defs');
        const known = new Set(Array.from(copy.querySelectorAll('[id]'), el => el.id));
        if (copy.id) known.add(copy.id);
        const pending = [copy];
        const allowed = new Set(['linearGradient', 'radialGradient', 'pattern', 'filter',
                                 'clipPath', 'mask', 'marker', 'symbol']);
        const include = id => {
            if (known.has(id)) return;
            known.add(id);
            const target = document.getElementById(id);
            if (!target || target.namespaceURI !== ns || !allowed.has(target.localName)) return;
            const clone = target.cloneNode(true);
            for (const child of clone.querySelectorAll('[id]')) known.add(child.id);
            defs.appendChild(clone);
            pending.push(clone);
        };
        let budget = 512 * 1024;
        while (pending.length) {
            const tree = pending.pop();
            budget -= tree.outerHTML.length;
            if (budget < 0) return null;
            for (const el of [tree, ...tree.querySelectorAll('*')]) {
                for (const attr of el.attributes) {
                    if (attr.localName === 'href' && attr.value.startsWith('#'))
                        include(attr.value.slice(1));
                    for (const match of attr.value.matchAll(/url\(\s*['"]?#([^\s'")]+)['"]?\s*\)/g))
                        include(match[1]);
                    if (defs.childElementCount > 128) return null;
                }
            }
        }
        if (defs.childElementCount) copy.prepend(defs);
        copy.setAttribute('width', String(width));
        copy.setAttribute('height', String(height));
        const source = new XMLSerializer().serializeToString(copy);
        if (source.length > 512 * 1024) return null;
        const url = URL.createObjectURL(new Blob([source], {type: 'image/svg+xml'}));
        try {
            const image = new Image();
            image.src = url;
            await image.decode();
            const canvas = document.createElement('canvas');
            canvas.width = width;
            canvas.height = height;
            canvas.getContext('2d').drawImage(image, 0, 0);
            return canvas.toDataURL('image/png');
        } catch {
            return null;
        } finally {
            URL.revokeObjectURL(url);
        }
    }));
})()"""
AUTHORED_EVENT_NAMES = (
    "Click", "PointerDown", "PointerMove", "PointerUp", "PointerCancel",
    "LostPointerCapture", "MouseDown", "MouseMove", "MouseUp", "Wheel", "KeyDown", "KeyUp",
)
AUTHORED_EVENTS_EXPRESSION = r"""(() => {
    const elements = document.querySelectorAll('*');
    if (elements.length > 8192) return null;
    const names = """ + json.dumps(AUTHORED_EVENT_NAMES) + r""";
    return Array.from(elements, element => {
        const reactKey = Object.keys(element).find(key => key.startsWith('__reactProps$'));
        const props = reactKey && Object.getOwnPropertyDescriptor(element, reactKey)?.value;
        const types = [];
        for (const name of names) {
            const type = name.toLowerCase();
            const attr = 'on' + type;
            const direct = element[attr];
            // React may install an empty DOM onclick as a delegation shim.
            // Keep authored attributes and props even when their body is empty.
            const shim = type === 'click' && typeof direct === 'function' &&
                /^function(?:\s+[\w$]+)?\s*\(\s*\)\s*\{\s*\}$/.test(Function.prototype.toString.call(direct));
            if (element.hasAttribute(attr) || (typeof direct === 'function' && !shim) ||
                (props && typeof Object.getOwnPropertyDescriptor(props, 'on' + name)?.value === 'function')) {
                types.push(type);
            }
        }
        return [element.localName, types];
    });
})()"""
FIXED_EXPRESSIONS = {READINESS_EXPRESSION, CANVAS_DATA_URLS_EXPRESSION, IMAGE_DATA_URLS_EXPRESSION,
                     AUTHORED_EVENTS_EXPRESSION, DOCUMENT_CANVAS_EXPRESSION}
MAX_IMAGE_CAPTURE_BYTES = 64 * 1024 * 1024


class CdpClientError(RuntimeError):
    """Raised when a bounded CDP operation cannot complete safely."""


def _loopback_url(value: str) -> None:
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password or parsed.fragment:
        raise CdpClientError("CDP navigation requires a credential-free HTTP(S) URL")
    if parsed.hostname is None:
        raise CdpClientError("CDP navigation URL has no host")
    try:
        port = parsed.port
        if port is not None and not 0 < port <= 65535:
            raise CdpClientError("CDP navigation port is outside the valid range")
        import ipaddress
        if not ipaddress.ip_address(parsed.hostname).is_loopback:
            raise CdpClientError("CDP navigation is loopback-only")
    except ValueError as error:
        raise CdpClientError("CDP navigation requires a numeric loopback host") from error


def _bounded_json(raw: bytes, *, label: str, limit: int, object_required: bool = True) -> Any:
    if len(raw) > limit:
        raise CdpClientError(f"CDP {label} exceeds the bounded response size")
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as error:
        raise CdpClientError(f"CDP {label} is not valid JSON") from error
    if object_required and not isinstance(value, dict):
        raise CdpClientError(f"CDP {label} must be an object")
    return value


def _record_timing(method: str, seconds: float) -> None:
    """Append one command's duration to VELLUM_CDP_TIMING_LOG, when set."""
    path = os.environ.get("VELLUM_CDP_TIMING_LOG")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"method": method, "seconds": round(seconds, 3)}) + "\n")
    except OSError:
        pass


class CdpClient:
    """Authenticated loopback CDP session with a narrow command surface."""

    def __init__(self, endpoint: CdpEndpoint, *, timeout: float = DEFAULT_TIMEOUT) -> None:
        if timeout <= 0 or timeout > 120:
            raise CdpClientError("CDP timeout is outside the bounded range")
        self.endpoint = endpoint
        self.timeout = timeout
        self._socket: socket.socket | None = None
        self._next_id = 0
        self._events: list[dict[str, Any]] = []

    def __enter__(self) -> "CdpClient":
        self.connect()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def set_timeout(self, timeout: float) -> None:
        """Bound each later socket read; a connected session keeps its socket."""
        if timeout <= 0 or timeout > 120:
            raise CdpClientError("CDP timeout is outside the bounded range")
        self.timeout = timeout
        if self._socket is not None:
            self._socket.settimeout(timeout)

    def discover(self) -> dict[str, Any]:
        value = self._discover_path("/json/version")
        if not isinstance(value, dict):
            raise CdpClientError("CDP version discovery must be an object")
        return value

    def _discover_path(self, path: str) -> Any:
        request = Request(self.endpoint.url(path), headers={
            "Authorization": self.endpoint.authorization(),
        })
        opener = build_opener(ProxyHandler({}))
        try:
            with opener.open(request, timeout=self.timeout) as response:
                return _bounded_json(
                    response.read(MAX_DISCOVERY_BYTES + 1), label="discovery",
                    limit=MAX_DISCOVERY_BYTES, object_required=path != "/json/list",
                )
        except CdpClientError:
            raise
        except OSError as error:
            raise CdpClientError(f"CDP discovery failed: {error}") from error

    def _page_target(self, page_wait: float) -> dict[str, Any] | None:
        """Return the page target to drive, waiting up to page_wait seconds for one.

        A browser launched with a URL publishes its DevTools port before the
        first page target is listed, so one listing can legitimately be empty.
        """
        deadline = time.monotonic() + page_wait
        while True:
            raw_targets = self._discover_path("/json/list")
            if not isinstance(raw_targets, list):
                raise CdpClientError("CDP target discovery did not return a target list")
            candidates = [target for target in raw_targets if isinstance(target, dict)]
            page_targets = [target for target in candidates if target.get("type") == "page"]
            loopback_pages = [target for target in page_targets if isinstance(target.get("url"), str)
                              and target["url"].startswith(("http://127.0.0.1:", "http://localhost:"))]
            chosen = loopback_pages or page_targets
            if chosen:
                return chosen[-1]
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.05)

    def connect(self, *, page_wait: float = 0.0) -> None:
        if self._socket is not None:
            raise CdpClientError("CDP client is already connected")
        if page_wait < 0 or page_wait > 60:
            raise CdpClientError("CDP page wait is outside the bounded range")
        # /json/version identifies the browser, but its WebSocket is the
        # browser-level target and does not accept page DOM/Input commands.
        # Select the contained loopback page target from /json/list instead.
        target = self._page_target(page_wait)
        if target is None:
            waited = f" after waiting {page_wait:g}s" if page_wait else ""
            raise CdpClientError(f"CDP target discovery omitted a page target{waited}")
        raw_ws_url = target.get("webSocketDebuggerUrl")
        if not isinstance(raw_ws_url, str):
            raise CdpClientError("CDP discovery omitted webSocketDebuggerUrl")
        parsed = urlsplit(raw_ws_url)
        if parsed.scheme != "ws" or not parsed.path.startswith("/devtools/"):
            raise CdpClientError("CDP websocket URL is not a browser devtools path")
        if parsed.query or parsed.fragment:
            raise CdpClientError("CDP websocket URL must not contain query or fragment data")
        sock = socket.create_connection((self.endpoint.host, self.endpoint.port), timeout=self.timeout)
        sock.settimeout(self.timeout)
        key = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
        request = (
            f"GET {parsed.path} HTTP/1.1\r\n"
            f"Host: {self.endpoint.host}:{self.endpoint.port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            f"Authorization: {self.endpoint.authorization()}\r\n\r\n"
        ).encode("ascii")
        try:
            sock.sendall(request)
            headers = self._read_headers(sock)
            if not headers.startswith(b"HTTP/1.1 101 "):
                raise CdpClientError("CDP websocket admission did not return 101")
            expected = base64.b64encode(hashlib.sha1(
                key.encode("ascii") + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
            ).digest()).decode("ascii").encode("ascii")
            if b"\r\nsec-websocket-accept: " + expected.lower() + b"\r\n" not in headers.lower():
                raise CdpClientError("CDP websocket handshake failed validation")
            self._socket = sock
        except Exception:
            sock.close()
            raise

    def close(self) -> None:
        sock, self._socket = self._socket, None
        if sock is None:
            return
        try:
            self._send_frame(sock, 0x8, b"")
        except OSError:
            pass
        finally:
            sock.close()

    def navigate(self, url: str) -> dict[str, Any]:
        _loopback_url(url)
        self.command("Page.enable")
        previous, _ = self._document()
        result = self.command("Page.navigate", {"url": url})
        error_text = result.get("errorText")
        if isinstance(error_text, str) and error_text:
            raise CdpClientError(f"browser navigation failed: {error_text}")
        # No loader id: the navigation stayed in the same document.
        if result.get("loaderId"):
            self.wait_for_document(previous)
        return result

    def viewport(self) -> dict[str, int]:
        metrics = self.command("Page.getLayoutMetrics")
        visual = metrics.get("visualViewport")
        layout = metrics.get("layoutViewport")
        candidate = visual if isinstance(visual, dict) else layout
        if not isinstance(candidate, dict):
            raise CdpClientError("CDP response omitted viewport metrics")
        width = candidate.get("clientWidth", candidate.get("width"))
        height = candidate.get("clientHeight", candidate.get("height"))
        def bounded_integer(value: object) -> int | None:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None
            if isinstance(value, float) and not value.is_integer():
                return None
            integer = int(value)
            return integer if 1 <= integer <= 16384 else None
        width_int = bounded_integer(width)
        height_int = bounded_integer(height)
        if width_int is None or height_int is None:
            raise CdpClientError("CDP viewport metrics are malformed or unbounded")
        return {"width": width_int, "height": height_int}

    def capture_dom_snapshot(self, computed_styles: list[str]) -> dict[str, Any]:
        if not isinstance(computed_styles, list) or not computed_styles or len(computed_styles) > MAX_COMPUTED_STYLES:
            raise CdpClientError("computed style list is outside the bounded range")
        if not all(isinstance(name, str) and 0 < len(name) <= 128 and "\0" not in name for name in computed_styles):
            raise CdpClientError("computed style names are malformed")
        return self.command("DOMSnapshot.captureSnapshot", {"computedStyles": computed_styles})

    def settle_idle(
        self, *, budget_ms: int = 1000, quiet_period: float = 0.25,
        timeout: float = 20.0,
    ) -> dict[str, Any]:
        """Let the page run for its budget, then wait for a stable DOM snapshot.

        This used to advance a virtual-time budget. Chrome's virtual time left
        some pages unable to produce a frame afterwards, so the surface
        screenshot that follows hung: 2 of 6 local captures and most m5
        captures (2026-11-04), and still 4 of 8 after resetting the policy to
        `advance`. Real time with the same budget passed 20 of 20 under load.
        """
        if not isinstance(budget_ms, int) or isinstance(budget_ms, bool) or not 1 <= budget_ms <= 10000:
            raise CdpClientError("virtual-time budget is outside the bounded range")
        if quiet_period <= 0 or quiet_period > 5 or timeout <= 0 or timeout > 120:
            raise CdpClientError("idle settling bounds are invalid")
        self.command("Page.enable")
        deadline = time.monotonic() + timeout
        # What the virtual-time policy's pauseIfNetworkFetchesPending gave:
        # every subresource and web font is in before the budget starts, so a
        # slow stylesheet cannot be captured as an unstyled page.
        while True:
            result = self.command("Runtime.evaluate", {
                "expression": READINESS_EXPRESSION, "returnByValue": True,
            })
            if (result.get("result") or {}).get("value") is True:
                break
            if time.monotonic() >= deadline:
                raise CdpClientError("page did not finish loading before the bounded timeout")
            time.sleep(0.05)
        time.sleep(min(budget_ms / 1000, max(0.0, deadline - time.monotonic())))
        previous_digest: str | None = None
        stable_since: float | None = None
        snapshot: dict[str, Any] = {}
        while time.monotonic() < deadline:
            snapshot = self.capture_dom_snapshot(list(CAPTURE_STYLE_NAMES))
            digest = hashlib.sha256(
                json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            now = time.monotonic()
            if digest == previous_digest:
                if stable_since is None:
                    stable_since = now
                elif now - stable_since >= quiet_period:
                    return snapshot
            else:
                previous_digest = digest
                stable_since = now
            time.sleep(0.05)
        raise CdpClientError("browser DOM did not settle before the bounded timeout")

    def capture_screenshot(self) -> dict[str, Any]:
        """Capture one bounded PNG from the current browser surface."""
        return self._decode_screenshot(self.command("Page.captureScreenshot", {
            "format": "png", "fromSurface": True, "captureBeyondViewport": False,
        }))

    def capture_canvas_data_urls(self) -> list[dict[str, Any] | None]:
        """Capture each canvas's own RGBA pixels without the page behind it.

        Entries follow document order; an unreadable canvas is None.
        """
        return self._capture_data_urls(CANVAS_DATA_URLS_EXPRESSION)

    def capture_image_data_urls(self) -> list[dict[str, Any] | None]:
        """Capture each plain <img> as the browser painted it, in document order.

        An image the expression declines (see IMAGE_DATA_URLS_EXPRESSION) is
        None. The total of all images is bounded.
        """
        captures = self._capture_data_urls(IMAGE_DATA_URLS_EXPRESSION)
        total = sum(len(item["data"]) * 3 // 4 for item in captures if item is not None)
        if total > MAX_IMAGE_CAPTURE_BYTES:
            raise CdpClientError("CDP image capture exceeds the bounded total size")
        return captures

    def capture_static_svg_data_urls(self) -> list[dict[str, Any] | None]:
        return self._capture_data_urls(STATIC_SVG_EXPRESSION)

    def capture_document_canvas(self) -> str | None:
        """Read the browser's Canvas system color after all frame captures."""
        result = self.command("Runtime.evaluate", {
            "expression": DOCUMENT_CANVAS_EXPRESSION, "returnByValue": True,
        }).get("result", {})
        value = result.get("value")
        return value if isinstance(value, str) and len(value) <= 64 else None

    def capture_authored_events(self) -> list[list[Any]] | None:
        """Return one [tag, events] row per element, or None when the page is over the probe bound.

        None is "not captured", not a failure: an ordinary import keeps working and the
        strict interaction check fails closed on the missing evidence.
        """
        result = self.command("Runtime.evaluate", {
            "expression": AUTHORED_EVENTS_EXPRESSION, "returnByValue": True,
        }).get("result")
        values = result.get("value") if isinstance(result, dict) else None
        if isinstance(result, dict) and result.get("subtype") == "null":
            return None
        allowed = {event.lower() for event in AUTHORED_EVENT_NAMES}
        if not isinstance(values, list) or len(values) > 8192 or any(
                not isinstance(row, list) or len(row) != 2 or
                not isinstance(row[0], str) or len(row[0]) > 128 or
                not isinstance(row[1], list) or len(row[1]) > len(allowed) or
                any(not isinstance(event, str) or event not in allowed for event in row[1])
                for row in values):
            raise CdpClientError("CDP authored event evidence is malformed or unbounded")
        return values

    def _capture_data_urls(self, expression: str) -> list[dict[str, Any] | None]:
        parameters = {"expression": expression, "returnByValue": True}
        if expression == STATIC_SVG_EXPRESSION:
            parameters["awaitPromise"] = True
        result = self.command("Runtime.evaluate", parameters).get("result")
        values = result.get("value") if isinstance(result, dict) else None
        if not isinstance(values, list) or len(values) > 128:
            raise CdpClientError("CDP canvas capture response is malformed or unbounded")
        captures: list[dict[str, Any] | None] = []
        for value in values:
            if value is None:
                captures.append(None)
                continue
            if not isinstance(value, str) or not value.startswith("data:image/png;base64,"):
                raise CdpClientError("CDP canvas capture did not return a PNG data URL")
            encoded = value[len("data:image/png;base64,"):]
            try:
                data = base64.b64decode(encoded, validate=True)
            except (ValueError, base64.binascii.Error) as error:
                raise CdpClientError("CDP canvas capture returned invalid base64") from error
            if not data.startswith(b"\x89PNG\r\n\x1a\n") or len(data) > MAX_SCREENSHOT_BYTES:
                raise CdpClientError("CDP canvas capture returned an invalid or oversized PNG")
            captures.append({"mimeType": "image/png", "data": encoded})
        return captures

    @staticmethod
    def _decode_screenshot(result: dict[str, Any]) -> dict[str, Any]:
        encoded = result.get("data")
        if not isinstance(encoded, str) or not encoded:
            raise CdpClientError("CDP screenshot response omitted PNG data")
        try:
            data = base64.b64decode(encoded, validate=True)
        except (ValueError, base64.binascii.Error) as error:
            raise CdpClientError("CDP screenshot data is not valid base64") from error
        if len(data) > MAX_SCREENSHOT_BYTES or not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise CdpClientError("CDP screenshot is oversized or not a PNG")
        return {"mimeType": "image/png", "data": encoded, "byteLength": len(data)}

    def wait_for_dom(self, timeout: float = 20.0) -> None:
        """Wait until the isolated page has a non-empty document tree."""
        if timeout <= 0 or timeout > 120:
            raise CdpClientError("DOM readiness timeout is outside the bounded range")
        deadline = time.monotonic() + timeout
        self.command("DOM.enable")
        while time.monotonic() < deadline:
            document = self.command("DOM.getDocument", {"depth": 0, "pierce": False})
            root = document.get("root")
            if isinstance(root, dict) and root.get("childNodeCount", 0) > 0:
                return
            time.sleep(0.05)
        raise CdpClientError("browser DOM did not become ready before the bounded timeout")

    def _document(self) -> tuple[object, object]:
        """The loader id and URL of the document the page shows now."""
        tree = self.command("Page.getFrameTree").get("frameTree")
        frame = tree.get("frame") if isinstance(tree, dict) else None
        return (frame.get("loaderId"), frame.get("url")) if isinstance(frame, dict) else (None, None)

    def wait_for_document(self, previous: object = None, timeout: float = 20.0) -> None:
        """Wait until the page shows a document other than `previous` and the blank first one.

        A blank page is complete and never changes, so without this a slow
        navigation can be captured as an empty page. The URL is not compared:
        Chrome normalizes it, and a page may change its own.
        """
        if timeout <= 0 or timeout > 120:
            raise CdpClientError("navigation timeout is outside the bounded range")
        deadline = time.monotonic() + timeout
        while True:
            loader, url = self._document()
            if loader and loader != previous and url and url != "about:blank":
                return
            if time.monotonic() >= deadline:
                raise CdpClientError(f"browser still showed {url!r} after waiting {timeout:g}s for the page")
            time.sleep(0.05)

    @staticmethod
    def _node_id(value: object, label: str = "DOM node") -> int:
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise CdpClientError(f"CDP response did not provide a valid {label} id")
        return value

    def _query_node(self, target: str) -> int:
        self.command("DOM.enable")
        document = self.command("DOM.getDocument", {"depth": 0, "pierce": False})
        root = self._node_id(document.get("root", {}).get("nodeId"))
        response = self.command("DOM.querySelector", {"nodeId": root, "selector": target})
        return self._node_id(response.get("nodeId"), "matching DOM node")

    def focus_target(self, target: str) -> None:
        self.command("DOM.focus", {"nodeId": self._query_node(target)})

    def _target_point(self, target: str, u: float = 0.5, v: float = 0.5) -> tuple[float, float]:
        node = self._query_node(target)
        self.command("DOM.scrollIntoViewIfNeeded", {"nodeId": node})
        box = self.command("DOM.getBoxModel", {"nodeId": node}).get("model", {})
        content = box.get("content")
        if not isinstance(content, list) or len(content) != 8 or not all(isinstance(value, (int, float)) for value in content):
            raise CdpClientError("CDP response did not provide a bounded element box")
        weights = ((1 - u) * (1 - v), u * (1 - v), u * v, (1 - u) * v)
        x = sum(point * weight for point, weight in zip(content[::2], weights))
        y = sum(point * weight for point, weight in zip(content[1::2], weights))
        if not (0 <= x <= 16384 and 0 <= y <= 16384):
            raise CdpClientError("CDP element box is outside the bounded viewport")
        return x, y

    def click_target(self, target: str) -> None:
        x, y = self._target_point(target)
        self.command("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
        self.command("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})

    def drag_target(
        self, target: str, dx: int, dy: int, u: float = 0.5, v: float = 0.5,
    ) -> None:
        x, y = self._target_point(target, u, v)
        end_x, end_y = x + dx, y + dy
        if not (0 <= end_x <= 16384 and 0 <= end_y <= 16384):
            raise CdpClientError("CDP drag endpoint is outside the bounded viewport")
        self.command("Input.dispatchMouseEvent", {
            "type": "mousePressed", "x": x, "y": y, "button": "left", "buttons": 1, "clickCount": 1})
        try:
            for fraction in (0.25, 0.5, 0.75, 1.0):
                self.command("Input.dispatchMouseEvent", {
                    "type": "mouseMoved", "x": x + dx * fraction, "y": y + dy * fraction,
                    "button": "left", "buttons": 1})
        finally:
            self.command("Input.dispatchMouseEvent", {
                "type": "mouseReleased", "x": end_x, "y": end_y, "button": "left", "clickCount": 1})

    def input_target(self, target: str, value: str) -> None:
        self.focus_target(target)
        self.command("Input.insertText", {"text": value})

    def key_target(self, target: str, key: str) -> None:
        self.focus_target(target)
        self.command("Input.dispatchKeyEvent", {"type": "keyDown", "key": key})
        self.command("Input.dispatchKeyEvent", {"type": "keyUp", "key": key})

    def assert_rendered_text(self, expected: str) -> None:
        snapshot = self.capture_dom_snapshot(["visibility", "opacity"])
        strings = snapshot["strings"]
        for document in snapshot["documents"]:
            layout = document["layout"]
            styles_by_node = dict(zip(layout["nodeIndex"], layout["styles"]))
            parents = document["nodes"]["parentIndex"]
            node_types = document["nodes"].get("nodeType", [])
            for node, text in zip(layout["nodeIndex"], layout["text"]):
                if text < 0 or strings[text] != expected:
                    continue
                # Text rows have no style array. Check their element and every ancestor.
                owner = node if styles_by_node.get(node) else parents[node]
                visible = True
                seen: set[int] = set()
                while owner >= 0:
                    if owner in seen:
                        visible = False
                        break
                    seen.add(owner)
                    # Document and shadow-root nodes do not have computed element styles.
                    if owner < len(node_types) and node_types[owner] in (9, 11):
                        owner = parents[owner]
                        continue
                    styles = styles_by_node.get(owner)
                    if not isinstance(styles, list) or len(styles) < 2:
                        visible = False
                        break
                    visibility_index, opacity_index = styles[:2]
                    if (not isinstance(visibility_index, int) or visibility_index < 0
                            or visibility_index >= len(strings)
                            or strings[visibility_index] != "visible"):
                        visible = False
                        break
                    if (not isinstance(opacity_index, int) or opacity_index < 0
                            or opacity_index >= len(strings)):
                        visible = False
                        break
                    try:
                        opacity = float(strings[opacity_index])
                    except (TypeError, ValueError):
                        visible = False
                        break
                    if not math.isfinite(opacity) or opacity <= 0:
                        visible = False
                        break
                    owner = parents[owner]
                if visible:
                    return
        raise CdpClientError(f"Browser interaction expected rendered text {expected!r}")

    def execute_interaction_plan(self, plan: object) -> dict[str, Any]:
        try:
            normalized = validate_interaction_plan(plan)
        except InteractionPlanError as error:
            raise CdpClientError(str(error)) from error
        evidence: list[dict[str, Any]] = []
        for step in normalized["steps"]:
            action = step["action"]
            if action == "navigate":
                value = self.navigate(step["url"])
                self.wait_for_dom()
            elif action == "assert-text":
                self.assert_rendered_text(step["text"])
                value = {"text": step["text"]}
            elif action == "click":
                value = self.click_target(step["target"]); value = {"target": step["target"]}
            elif action == "drag":
                self.drag_target(
                    step["target"], step["dx"], step["dy"],
                    step.get("startX", 0.5), step.get("startY", 0.5),
                )
                value = {key: value for key, value in step.items() if key != "action"}
            elif action == "focus":
                value = self.focus_target(step["target"]); value = {"target": step["target"]}
            elif action == "input":
                value = self.input_target(step["target"], step["value"]); value = {"target": step["target"], "valueBytes": len(step["value"].encode("utf-8"))}
            elif action == "key":
                value = self.key_target(step["target"], step["key"]); value = {"target": step["target"], "key": step["key"]}
            else:
                value = self.capture_dom_snapshot(step["computedStyles"])
            evidence.append({"action": action, "name": step.get("name"), "result": value})
        return {"schema": "vellum.browser-interaction-evidence.v1", "plan": normalized["name"], "steps": evidence}

    def command(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if method not in ALLOWED_COMMANDS:
            raise CdpClientError(f"CDP command is not allowed: {method}")
        if method == "Runtime.evaluate":
            parameters = params or {}
            expression = parameters.get("expression")
            allowed = (
                isinstance(expression, str) and expression in FIXED_EXPRESSIONS
                and set(parameters) == {"expression", "returnByValue"}
            ) or (
                expression == STATIC_SVG_EXPRESSION
                and set(parameters) == {"expression", "returnByValue", "awaitPromise"}
                and parameters.get("awaitPromise") is True
            )
            if not allowed or parameters.get("returnByValue") is not True:
                raise CdpClientError("Runtime.evaluate is limited to the fixed capture expressions")
        sock = self._socket
        if sock is None:
            raise CdpClientError("CDP client is not connected")
        self._next_id += 1
        command_id = self._next_id
        payload = json.dumps({"id": command_id, "method": method, "params": params or {}}, separators=(",", ":")).encode()
        if len(payload) > MAX_DISCOVERY_BYTES:
            raise CdpClientError("CDP command exceeds the bounded request size")
        self._send_frame(sock, 0x1, payload)
        started = time.monotonic()
        try:
            return self._await_response(sock, command_id)
        except OSError as error:
            # A bare socket timeout reads as "timed out"; name the command and
            # the bound so a slow browser is told apart from a broken one.
            raise CdpClientError(
                f"CDP {method} got no response within {self.timeout:g} s: {error}"
            ) from error
        finally:
            _record_timing(method, time.monotonic() - started)

    def _await_response(self, sock: socket.socket, command_id: int) -> dict[str, Any]:
        while True:
            opcode, data = self._read_frame(sock)
            if opcode == 0x9:
                self._send_frame(sock, 0xA, data)
                continue
            if opcode == 0x8:
                raise CdpClientError("CDP websocket closed before command response")
            if opcode != 0x1:
                continue
            response = _bounded_json(data, label="command response", limit=MAX_MESSAGE_BYTES)
            if response.get("id") != command_id:
                event_method = response.get("method")
                if isinstance(event_method, str):
                    if len(self._events) >= 128:
                        del self._events[0]
                    self._events.append(response)
                continue
            if "error" in response:
                raise CdpClientError(f"CDP command failed: {response['error']}")
            value = response.get("result")
            return value if isinstance(value, dict) else {}

    @staticmethod
    def _read_headers(sock: socket.socket) -> bytes:
        value = bytearray()
        while b"\r\n\r\n" not in value and len(value) <= 16 * 1024:
            chunk = sock.recv(4096)
            if not chunk:
                break
            value.extend(chunk)
        if b"\r\n\r\n" not in value:
            raise CdpClientError("CDP websocket headers are missing or oversized")
        return bytes(value)

    @staticmethod
    def _send_frame(sock: socket.socket, opcode: int, payload: bytes) -> None:
        if len(payload) > MAX_MESSAGE_BYTES:
            raise CdpClientError("CDP websocket frame is oversized")
        first = 0x80 | (opcode & 0x0F)
        length = len(payload)
        if length < 126:
            header = bytes([first, 0x80 | length])
        elif length <= 0xFFFF:
            header = bytes([first, 0x80 | 126]) + struct.pack("!H", length)
        else:
            header = bytes([first, 0x80 | 127]) + struct.pack("!Q", length)
        mask = secrets.token_bytes(4)
        sock.sendall(header + mask + bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload)))

    @staticmethod
    def _read_frame(sock: socket.socket) -> tuple[int, bytes]:
        first, second = sock.recv(2)
        opcode = first & 0x0F
        length = second & 0x7F
        if length == 126:
            length = struct.unpack("!H", sock.recv(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", sock.recv(8))[0]
        if length > MAX_MESSAGE_BYTES:
            raise CdpClientError("CDP websocket frame is oversized")
        mask = sock.recv(4) if second & 0x80 else None
        payload = bytearray()
        while len(payload) < length:
            chunk = sock.recv(min(64 * 1024, length - len(payload)))
            if not chunk:
                raise CdpClientError("CDP websocket frame ended early")
            payload.extend(chunk)
        if mask:
            payload = bytearray(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        return opcode, bytes(payload)
