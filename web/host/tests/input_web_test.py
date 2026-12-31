#!/usr/bin/env python3
"""Sends real browser input to the View tree of input_web_test.cpp."""

from __future__ import annotations

from pathlib import Path
import sys
import time

from page_driver import Page, run

# The canvas is at (40, 30) and shows the tree at twice its size.
KNOB = (40 + 2 * 30, 30 + 2 * 60)
FIRST = (40 + 2 * 35, 30 + 2 * 10)
SECOND = (40 + 2 * 115, 30 + 2 * 10)
CONTROL = 2


def compose(page: Page, marked: str) -> None:
    end = len(marked)
    page.command("Input.imeSetComposition", {"text": marked, "selectionStart": end, "selectionEnd": end})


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


def text(page: Page) -> None:
    page.click(*FIRST)
    page.expect("active()", "TEXTAREA", "an editor takes the keyboard through the text field")
    page.expect("cursor()", "text", "and shows a text cursor")
    for letter in "hi":
        page.key(letter, letter)
    page.expect("text(0)", "hi", "typed characters arrive once")
    left, top, height = page.fixture("fieldBox()")
    page.check(50 < left < 110 and 30 <= top < 70 and 10 < height <= 40,
               "the text field is at the caret", [left, top, height])
    page.key("Backspace")
    page.expect("text(0)", "h", "an editing key acts once")

    page.fixture("events()")
    page.key("g", modifiers=CONTROL)
    page.check(page.fixture("events()").startswith("shortcut"), "Control makes a shortcut")
    page.command("Input.insertText", {"text": "@"})
    page.expect("text(0)", "h@", "inserted text arrives once")

    compose(page, "\u306b")
    compose(page, "\u306b\u307b")
    page.expect("text(0)", "h@\u306b\u307b*", "a composition shows while it is edited")
    page.expect("key({key: 'g', ctrlKey: true, isComposing: true})", True,
                "its keys are the input method's")
    heard(page, "", "and make no shortcut")
    page.command("Input.insertText", {"text": "\u65e5\u672c"})
    page.expect("text(0)", "h@\u65e5\u672c", "the result replaces it once")
    compose(page, "\u00b4")
    compose(page, "")
    page.expect("text(0)", "h@\u65e5\u672c", "a dropped composition leaves nothing")

    compose(page, "\u306b")
    page.fixture("focusBeforeFrame(1)")
    compose(page, "\u306b\u307b")
    page.expect("text(0)", "h@\u65e5\u672c\u306b", "the tree moving the focus ends a composition")
    page.expect("text(1)", "", "and the next editor gets none of it")
    compose(page, "\u6728")
    page.expect("text(1)", "\u6728*", "the browser starts the next one afresh")
    compose(page, "")
    page.fixture("focus(0)")
    page.key("Backspace")
    compose(page, "\u6728")
    page.fixture("focusBeforeFrame(2)")
    compose(page, "\u6728\u6797")
    page.expect("text(0)", "h@\u65e5\u672c\u6728", "a control taking the focus ends one too")
    page.expect("active()", "canvas", "and gives the keyboard back to the canvas")
    page.fixture("focus(0)")
    page.key("Backspace")

    compose(page, "\u00e9")
    page.click(*SECOND)
    page.expect("text(0)", "h@\u65e5\u672c\u00e9", "a press elsewhere keeps what was composed")
    page.expect("text(1)", "", "and takes none of it along")
    page.key("b", "b")
    page.expect("text(1)", "b", "the next editor then takes keys")

    held = "ctrlKey: true, metaKey: true, shiftKey: true"
    page.expect(f"key({{key: 'V', {held}}})", True, "a paste key is left to the browser")
    page.expect("text(1)", "b", "nothing is pasted before the text is there")
    page.fixture("paste('one two')")
    page.expect("text(1)", "bone two", "the paste event pastes once")
    plain = "paste 26,0;" if sys.platform == "darwin" else "paste 2,0;"
    with_shift = page.fixture("events()")
    page.check(with_shift.startswith("paste ") and with_shift.count(";") == 1 and with_shift != plain,
               "with the keys held, and makes no shortcut", with_shift)
    page.fixture("paste('!')")
    page.expect("text(1)", "bone two!", "a paste from a menu needs no key")
    heard(page, plain, "and has the plain shortcut's modifiers")
    page.fixture(f"key({{key: 'V', {held}}})")
    page.fixture("key({key: 'V'}, 'keyup')")
    page.fixture("paste('?')")
    heard(page, plain, "also after a paste key that pasted nothing")
    page.fixture(f"key({{key: 'V', {held}}})")
    page.fixture("give('before')")
    page.fixture("give('canvas')")
    page.fixture("paste('.')")
    heard(page, plain, "or one whose release the page got")


def focus(page: Page) -> None:
    for spot, what in ((SECOND, "an editor"), (KNOB, "a control")):
        page.click(*spot)
        page.key("Tab", "\t")
        page.expect("active()", "after", f"Tab leaves {what}")
        page.key("Tab", modifiers=8)
        page.key("Tab", modifiers=8)
        page.expect("active()", "before", f"Shift-Tab goes back past {what}")
    page.expect("text(1)", "bone two!?.", "Tab types nothing")
    page.fixture("give('after')")
    page.fixture("focus(0)")
    page.expect("active()", "after", "the tree does not take the keyboard from the page")
    page.key("Tab", modifiers=8)
    page.expect("active()", "TEXTAREA", "coming back reaches the focused editor")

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
    page.fixture("style('width', '300px')")
    for events, seen in (("'pointerdown', 'pointerup'", "down 30,30;up 30,30;"), ("'wheel'", "wheel 0,40;")):
        page.fixture("settle()")
        page.fixture("hideParent(true)")
        page.fixture("events()")
        page.expect(f"showAnd({KNOB[0]}, {KNOB[1]}, {events})", f"size 300,200;ratio 1,0;{seen}",
                    f"shown again, it maps {events} before the next frame")
    page.fixture("events()")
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
    page.expect("fields()", 0, "which removes its text field")
    page.fixture("events()")
    page.click(*KNOB)
    page.key("a", "a")
    heard(page, "", "and its listeners")


def teardown_in_callbacks(page: Page) -> None:
    for cause, spot in (("destroyOnFocus()", KNOB), ("destroyOnPlacement(1)", KNOB), ("destroyOnPlacement(2)", SECOND)):
        page.fixture("startOn(navigator.platform)")
        page.fixture("give('before')")
        page.fixture("events()")
        page.fixture(cause)
        page.click(*spot)
        page.expect("running()", 0, f"{cause} takes the host down")
        page.expect("fields()", 0, "with its text field")
        heard(page, "", "and no view hears of the press")
    page.fixture("startOn(navigator.platform)")
    page.fixture("hideParent(true)")
    page.fixture("events()")
    page.fixture("destroyOnResize()")
    page.expect(f"showAnd({KNOB[0]}, {KNOB[1]}, 'pointerdown')", "size 300,200;ratio 1.5,0;",
                "no view hears of a press whose new size takes the host down")
    page.expect("running()", 0, "which it does")
    page.expect("errors.length", 0, "none of it raises an error")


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


def stop_while_typing(page: Page) -> None:
    page.fixture("stop()")
    page.expect("tabAttribute()", None, "a canvas without a place in the tab order gets none")
    page.fixture("style('cursor', 'help')")
    page.fixture("style('userSelect', 'text')")
    before = page.fixture("styles()")
    page.fixture("startOn(navigator.platform)")
    page.click(*FIRST)
    page.expect("cursor()", "text", "the host shows its own cursor")
    page.fixture("stop()")
    page.expect("styles()", before, "a host taken down leaves the page's styles as they were")

    page.fixture("tabAttribute('0')")
    page.fixture("startOn(navigator.platform)")
    page.fixture("style('touchAction', 'pan-x')")
    page.click(*FIRST)
    page.expect("tabIndex()", -1, "while an editor types, Tab skips the canvas")
    page.fixture("stop()")
    page.expect("tabIndex()", 0, "a host taken down then gives the canvas its place back")
    page.expect("active()", "canvas", "and the keyboard")
    page.check("touch-action: pan-x" in page.fixture("styles()"), "but keeps what the page set meanwhile")


def verify(page: Page) -> None:
    pointers(page)
    text(page)
    focus(page)
    box(page)
    teardown(page)
    teardown_in_callbacks(page)
    alt_graph(page)
    stop_while_typing(page)


if __name__ == "__main__":
    raise SystemExit(run(Path(sys.argv[1]), verify))
