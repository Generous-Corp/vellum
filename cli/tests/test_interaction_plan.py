from __future__ import annotations

from pathlib import Path
import sys
import unittest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "cli"))
from vellum_cdp_client import CdpClient, CdpClientError
from vellum_interaction import InteractionPlanError, validate_interaction_plan
sys.path.pop(0)


def plan(*steps: dict[str, object]) -> dict[str, object]:
    return {"schema": "vellum.browser-interaction-plan.v1", "name": "smoke", "steps": list(steps)}


class InteractionPlanTests(unittest.TestCase):
    def test_validation_normalizes_snapshot_defaults(self) -> None:
        value = validate_interaction_plan(plan({"action": "snapshot"}))
        self.assertEqual(value["steps"][0]["computedStyles"], ["display", "visibility", "color", "font-size"])

    def test_validation_accepts_bounded_viewport_dimensions(self) -> None:
        base = plan({"action": "snapshot"})
        viewport = {"width": 1280, "height": 800}
        self.assertEqual(validate_interaction_plan({**base, "viewport": viewport})["viewport"], viewport)
        for invalid in (None, [1280, 800], {"width": 1280}, {**viewport, "height": 4097},
                        {**viewport, "width": True}, {**viewport, "height": 0}):
            with self.assertRaises(InteractionPlanError):
                validate_interaction_plan({**base, "viewport": invalid})

    def test_validation_accepts_only_numeric_loopback_navigation(self) -> None:
        value = validate_interaction_plan(plan({"action": "navigate", "url": "http://127.0.0.1:8000/"}))
        self.assertEqual(value["steps"][0]["url"], "http://127.0.0.1:8000/")
        for url in ("https://example.com/", "http://localhost:8000/", "http://127.0.0.1:8000/?x=1", "http://127.0.0.1:bad/"):
            with self.assertRaises(InteractionPlanError):
                validate_interaction_plan(plan({"action": "navigate", "url": url}))

    def test_form_navigation_and_activation_keys(self) -> None:
        for key in ("PageUp", "PageDown", " "):
            with self.subTest(key=key):
                value = validate_interaction_plan(plan({"action": "key", "target": "#control", "key": key}))
                self.assertEqual(value["steps"][0]["key"], key)

    def test_validation_rejects_unknown_actions_and_unbounded_values(self) -> None:
        for step in (
            {"action": "evaluate", "expression": "document.body"},
            {"action": "key", "target": "#title", "key": "Control+A"},
            {"action": "input", "target": "#title", "value": "x" * (64 * 1024 + 1)},
        ):
            with self.assertRaises(InteractionPlanError):
                validate_interaction_plan(plan(step))

    def test_assert_text_validates_and_checks_visible_rendered_text(self) -> None:
        visible_snapshot = {
            "strings": ["Visible", "visible", "1"],
            "documents": [{
                "nodes": {"parentIndex": [-1, 0, 1], "nodeType": [9, 1, 3]},
                "layout": {
                    "nodeIndex": [0, 1, 2], "text": [-1, -1, 0],
                    "styles": [[], [1, 2], []],
                },
            }],
        }
        hidden_snapshot = {
            "strings": ["Hidden", "visible", "1", "0"],
            "documents": [{
                "nodes": {"parentIndex": [-1, 0, 1], "nodeType": [9, 1, 3]},
                "layout": {
                    "nodeIndex": [0, 1, 2], "text": [-1, -1, 0],
                    "styles": [[], [1, 3], []],
                },
            }],
        }
        client = object.__new__(CdpClient)
        client.capture_dom_snapshot = lambda _styles: visible_snapshot
        self.assertEqual(
            validate_interaction_plan(plan({"action": "assert-text", "text": "Visible"}))["steps"],
            [{"action": "assert-text", "text": "Visible"}],
        )
        client.assert_rendered_text("Visible")
        evidence = client.execute_interaction_plan(plan({"action": "assert-text", "text": "Visible"}))
        self.assertEqual(evidence["steps"][0]["result"], {"text": "Visible"})
        with self.assertRaisesRegex(CdpClientError, "expected rendered text"):
            client.assert_rendered_text("Missing")

        client.capture_dom_snapshot = lambda _styles: hidden_snapshot
        with self.assertRaisesRegex(CdpClientError, "expected rendered text"):
            client.assert_rendered_text("Hidden")
        for value in ("", "x" * 513, "bad\x00text", None):
            with self.assertRaises(InteractionPlanError):
                validate_interaction_plan(plan({"action": "assert-text", "text": value}))

    def test_drag_dispatches_pressed_moves_and_release(self) -> None:
        client = object.__new__(CdpClient)
        client._target_point = lambda _target, u, v: (200 * u, 200 * v)
        events = []
        client.command = lambda method, params: events.append((method, params))
        step = {"action": "drag", "target": "#knob", "dx": 0, "dy": -40}
        client.execute_interaction_plan(plan(step))
        self.assertEqual([event[1]["type"] for event in events],
                         ["mousePressed"] + ["mouseMoved"] * 4 + ["mouseReleased"])
        self.assertEqual([event[1]["y"] for event in events], [100, 90, 80, 70, 60, 60])
        self.assertEqual([event[1]["button"] for event in events], ["left"] * 6)
        self.assertEqual([event[1]["buttons"] for event in events[1:5]], [1] * 4)
        events.clear()
        client.execute_interaction_plan(plan({**step, "startX": 0.75, "startY": 0.4}))
        self.assertEqual(events[0][1]["x"], 150)
        self.assertEqual(events[0][1]["y"], 80)
        for offset in (0, True, -1025, 3.5):
            with self.assertRaises(InteractionPlanError):
                validate_interaction_plan(plan({**step, "dy": offset}))

        for value in (-0.1, True, 1.0, 1.1, float("nan")):
            with self.assertRaises(InteractionPlanError):
                validate_interaction_plan(plan({**step, "startX": value, "startY": 0.5}))

    def test_execution_is_limited_to_fixed_cdp_operations(self) -> None:
        client = object.__new__(CdpClient)
        calls: list[tuple[str, dict[str, object]]] = []

        def command(method: str, params: dict[str, object] | None = None) -> dict[str, object]:
            calls.append((method, params or {}))
            if method == "DOM.getDocument":
                return {"root": {"nodeId": 1}}
            if method == "DOM.querySelector":
                return {"nodeId": 2}
            if method == "DOM.getBoxModel":
                return {"model": {"content": [0, 0, 100, 0, 100, 50, 0, 50]}}
            if method == "DOMSnapshot.captureSnapshot":
                return {"documents": []}
            return {}

        client.command = command  # type: ignore[method-assign]
        evidence = client.execute_interaction_plan(plan(
            {"action": "focus", "target": "[data-vellum-id='title']"},
            {"action": "input", "target": "[data-vellum-id='title']", "value": "Roadmap"},
            {"action": "key", "target": "[data-vellum-id='title']", "key": "Enter"},
            {"action": "click", "target": "[data-vellum-id='save']"},
            {"action": "snapshot", "name": "saved"},
        ))
        self.assertEqual(evidence["schema"], "vellum.browser-interaction-evidence.v1")
        self.assertNotIn("Runtime.evaluate", [method for method, _ in calls])
        self.assertIn("DOMSnapshot.captureSnapshot", [method for method, _ in calls])

    def test_execution_rejects_malformed_plan_as_cdp_error(self) -> None:
        client = object.__new__(CdpClient)
        with self.assertRaises(CdpClientError):
            client.execute_interaction_plan({"schema": "vellum.browser-interaction-plan.v1"})


if __name__ == "__main__":
    unittest.main()
