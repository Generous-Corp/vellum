#!/usr/bin/env python3
"""Sends real browser input to the View tree of input_web_test.cpp."""

from __future__ import annotations

from pathlib import Path
import sys
import time

from page_driver import Page, run

# The canvas is at (40, 30) and shows the tree at twice its size.
KNOB = (40 + 2 * 30, 30 + 2 * 60)
CONTROL = 2


def heard(page: Page, wanted: str, what: str) -> None:
    """Some events, such as a wheel, arrive after DevTools has answered."""
    seen = page.fixture("events()")
    deadline = time.monotonic() + (2 if wanted else 0.2)
    while (seen != wanted or not wanted) and time.monotonic() < deadline:
        time.sleep(0.05)
        seen += page.fixture("events()")
    page.check(seen == wanted, what, seen)


def pointers(page: Page) -> None:
    page.fixture("events()")
    page.mouse("mousePressed", *KNOB)
    page.mouse("mouseMoved", 700, 500)
    page.mouse("mouseReleased", 700, 500)
    heard(page, "down 30,30;drag 330,205;up 330,205;",
                "a drag goes on outside the canvas, in the tree's coordinates")
    page.expect("cursor()", "default", "away from the tree the cursor is the default")
    page.command("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": KNOB[0], "y": KNOB[1]})
    page.expect("cursor()", "grab", "over a view it is the view's own")

    page.touch("touchStart", [KNOB])
    page.touch("touchMove", [(KNOB[0], KNOB[1] - 20)])
    page.touch("touchEnd", [])
    heard(page, "down 30,30;drag 30,20;up 30,20;", "a touch drags a control")
    page.expect("scrolled()", 0, "and does not scroll the page")

    page.mouse("mousePressed", *KNOB)
    page.mouse("mouseMoved", *KNOB)  # The capture takes effect with the next event.
    page.fixture("loseCapture(1)")
    page.mouse("mouseMoved", KNOB[0] + 2, KNOB[1])
    heard(page, "down 30,30;drag 30,30;cancel;", "losing the capture ends the press")
    page.mouse("mouseReleased", *KNOB)
    heard(page, "", "once")

    page.wheel(*KNOB, 40)
    heard(page, "wheel 0,40;", "a wheel turns the knob")
    page.expect("scrolled()", 0, "and does not scroll the page")
    page.fixture("style('touchAction', 'pan-y')")
    page.wheel(*KNOB, 40)
    page.fixture("events()")
    page.check(page.fixture("scrolled()") > 0, "on a canvas that pans it scrolls the page too")
    page.fixture("style('touchAction', 'none')")


def keys(page: Page) -> None:
    page.click(*KNOB)
    page.expect("active()", "canvas", "a press gives the canvas the keyboard")
    page.fixture("events()")
    page.key("g", modifiers=CONTROL)
    page.check(page.fixture("events()").startswith("shortcut"), "Control makes a shortcut")


def focus(page: Page) -> None:
    page.click(*KNOB)
    page.key("Tab", "\t")
    page.expect("active()", "after", "Tab leaves the canvas")
    page.key("Tab", modifiers=8)
    page.key("Tab", modifiers=8)
    page.expect("active()", "before", "Shift-Tab goes back past it")

    page.fixture("events()")
    page.mouse("mousePressed", *KNOB)
    page.fixture("give('before')")
    heard(page, "down 30,30;cancel;", "a press ends when the page takes the keyboard")
    page.mouse("mouseReleased", *KNOB)


def box(page: Page) -> None:
    page.fixture("events()")
    page.fixture("style('width', '200.5px')")
    heard(page, "size 200.5,200;ratio 1,0;", "a new size is reported, with its fraction")
    page.fixture("style('width', '100%')")
    page.fixture("events()")
    page.fixture("hideParent(true)")
    heard(page, "size 0,0;ratio 1,0;", "a canvas in a hidden parent has no size")
    page.fixture("hideParent(false)")
    page.fixture("style('width', '300px')")
    page.fixture("events()")
    # The emulated ratio reaches a page only along with a new window size.
    page.size(820, 620, 2)
    heard(page, "size 300,200;ratio 2,0;", "so is a new pixel ratio")
    page.size(800, 600, 1.5)
    heard(page, "size 300,200;ratio 1.5,0;", "and the one after it")

    page.fixture("style('transform', 'scale(0.5)')")
    page.fixture("events()")
    # Halved about its centre, which is (190, 130).
    page.click((KNOB[0] + 190) / 2, (KNOB[1] + 130) / 2)
    heard(page, "down 30,30;up 30,30;", "a scaled canvas maps its input")
    page.fixture("style('transform', '')")


def teardown(page: Page) -> None:
    page.fixture("destroyOnPress()")
    page.click(*KNOB)
    page.expect("running()", 0, "a view may take the page's host down")
    page.fixture("events()")
    page.click(*KNOB)
    page.key("a", "a")
    heard(page, "", "which removes its listeners")


def alt_graph(page: Page) -> None:
    typed = "key({key: '@', ctrlKey: true, altKey: true, modifierAltGraph: true})"
    for system, ours in (("Win32", False), ("MacIntel", True)):
        page.fixture(f"startOn('{system}')")
        page.click(*KNOB)
        page.fixture("events()")
        page.expect(typed, not ours, f"who has a key with AltGr on {system}")
        page.check(page.fixture("events()").startswith("shortcut") == ours,
                   f"whether it makes a shortcut on {system}")
        page.expect("key({key: '@', ctrlKey: true, altKey: true})", False,
                    f"Control and Alt themselves make one on {system}")


def verify(page: Page) -> None:
    pointers(page)
    keys(page)
    focus(page)
    box(page)
    teardown(page)
    alt_graph(page)


if __name__ == "__main__":
    raise SystemExit(run(Path(sys.argv[1]), verify))
