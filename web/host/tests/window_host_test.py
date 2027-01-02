#!/usr/bin/env python3
"""Drives the editor of window_host_test.cpp in a real browser."""

from __future__ import annotations

from pathlib import Path
import sys

from page_driver import Page, run

RED, GREEN, BLUE = [200, 0, 0], [0, 200, 0], [0, 0, 200]


def leaves(page: Page) -> None:
    """A view may destroy the window while the window lays it out or paints it."""
    for what, cause in (("resized", "style('width', '320px')"), ("resized", "call('host_design', null, 100, 100)"),
                        ("painted", "call('host_repaint_tree', 'number')"), ("painted", "call('host_capture_bytes', 'number')")):
        page.expect("call('host_open', 'number', '#canvas')", 1, "a window opens")
        page.fixture("framesIn(10)")
        page.fixture(f"call('host_drop_window_when_{what}', null)")
        page.fixture(cause)
        page.fixture("framesIn(100)")
        page.expect("call('host_has_window', 'number')", 0, f"a view that is {what} by {cause} destroys it")
        page.expect("call('host_repaint_tree', 'number')", 0, "and the tree forgets it")
        page.expect("fields()", 0, "with all it had in the page")
        page.expect("framesIn(100)", 0, "or in the frame queue")
        page.fixture("style('width', '300px')")
    page.expect("errors", [], "none of it raises an error")

    page.expect("call('host_open', 'number', '#canvas')", 1, "and one more")
    page.expect("call('host_fail_capture', 'number')", 1, "an error in a view reaches who asked for a capture")
    page.check(page.fixture("call('host_capture_bytes', 'number')") > 100, "the next capture works")
    before = page.fixture("call('host_paints', 'number')")
    page.fixture("call('host_repaint_tree', 'number')")
    page.fixture("framesIn(10)")
    page.expect(f"call('host_paints', 'number') - {before}", 1, "and so does the next frame")
    page.fixture("call('host_drop', null)")


def verify(page: Page) -> None:
    size = Path(__file__).with_name("window_host_test.html").stat().st_size
    page.expect("call('host_asset_bytes', 'number', '/window@host.html')", size, "the editor opens its asset")
    page.expect("call('host_asset_bytes', 'number', '/absent')", -1, "and no other")
    for kind in ("wasm", "data"):
        page.expect(f"loaded('/other/vellum-web-window-host-test.{kind}')", True,
                    f"an editor elsewhere, created with the same options, loads its own {kind}")
    message, cause = page.fixture("refusal('./index.html')")
    page.check(message.startswith("This editor cannot run here. ") and "CompileError" in cause,
               "a module the browser cannot compile gives a readable message", [message, cause])
    message, cause = page.fixture("refusal('./absent.wasm')")
    page.check("This editor" not in message and cause == "undefined", "a missing file keeps its own error", [message, cause])
    page.expect("asked()", ["vellum-web-window-host-test.data", "vellum-web-window-host-test.wasm"],
                "a page may say itself where they are")
    page.expect("call('host_stack_bytes', 'number')", 512 * 1024, "the editor has the helper's stack")
    page.expect("call('host_open', 'number', '#absent')", 0, "a missing canvas opens no window")
    page.fixture("style('display', 'block')")
    closed = [page.fixture("written('canvas')")[0] + " width: 400px;", "", ""]
    page.expect("call('host_open', 'number', '#canvas')", 1, "a window opens")
    page.expect("shown()", "block", "and leaves the page's own display alone")
    page.expect("call('host_open_second', 'number', '#canvas')", 0, "a second one in its canvas is refused")
    page.expect("call('host_open_second', 'number', 'canvas')", 0, "whatever the canvas is called")
    page.expect("pixel(10, 10)", BLUE, "it paints without being asked")
    page.expect("pixel(200, 100)", RED, "on its own background")
    page.expect("framesIn(500)", 0, "an idle editor asks for no frames")

    page.expect("call('host_read_theme', 'string', '{}')", "read", "it reads a theme")
    page.expect("call('host_read_theme', 'string', '{')", "error", "and catches the error in a broken one")
    nested = """call('host_read_theme', 'string', '{{"a":'.repeat({0}) + '1' + '}}'.repeat({0}))"""
    page.expect(nested.format(512), "read", "it reads a document 512 levels deep")
    page.expect(nested.format(513), "error", "and catches the error one level deeper")
    leak = "call('host_theme_leak', 'number', {}, 1000)"
    page.expect(leak.format("""'{"a":[1,"b",{"c":'"""), 0, "a thousand broken themes leave no memory behind")
    page.expect(leak.format("'['.repeat(513)"), 0, "nor do a thousand too deep")
    page.fixture("call('host_fail_recordings', null, 1000)")
    page.fixture("framesIn(500)")
    page.expect("call('host_recording_leak', 'number')", 0, "nor do a thousand recordings whose painting throws")
    page.click(10, 10)
    page.expect("pixel(10, 10)", GREEN, "a press reaches the view and shows")
    page.click(100, 10)
    page.key("a", "a")
    page.check(page.fixture("framesIn(1500)") > 0, "a blinking caret keeps frames coming")
    page.click(10, 10)
    page.expect("framesIn(500)", 0, "and leaving it stops them")

    page.fixture("call('host_animate', null, 1)")
    page.fixture("call('host_show', null, 1)")
    page.check(page.fixture("framesIn(500)") > 10, "an animation keeps frames coming")
    page.fixture("call('host_show', null, 0)")
    page.expect("shown()", "none", "a hidden window hides its canvas")
    page.expect("framesIn(500)", 0, "and draws nothing")
    page.fixture("call('host_show', null, 1)")
    page.expect("shown()", "block", "shown again it has its display back")
    page.check(page.fixture("framesIn(500)") > 10, "and goes on")
    page.fixture("call('host_animate', null, 0)")
    page.expect("framesIn(500)", 0, "until the animation ends")
    before = page.fixture("call('host_paints', 'number')")
    page.fixture("call('host_repaint_while_painting', null, 3)")
    page.fixture("framesIn(10)")
    page.expect(f"call('host_paints', 'number') - {before}", 4,
                "a repaint asked for while painting gets the next frame")

    page.fixture("call('host_seen', 'string')")
    page.fixture("style('width', '400px')")
    page.expect("buffer()", [400, 200], "the window follows its canvas")
    page.expect("call('host_root_size', 'string')", "400x200", "and so does the tree")
    page.expect("call('host_seen', 'string')", "size 400x200;", "which is told once")
    page.size(820, 620, 2)
    page.expect("buffer()", [800, 400], "a denser screen gets more pixels")
    page.expect("pixel(99, 99)", BLUE, "at the same size")
    page.expect("pixel(101, 101)", RED, "and no larger")

    page.fixture("call('host_design', null, 100, 100)")
    page.expect("pixel(210, 10)", BLUE, "a design viewport is scaled and centred")
    page.expect("pixel(190, 10)", RED, "between bars")
    page.click(110, 90)
    page.expect("pixel(210, 10)", GREEN, "and its input is mapped back")
    page.click(110, 90)
    page.fixture("call('host_design', null, 0, 0)")
    page.check(page.fixture("call('host_capture_bytes', 'number')") > 100, "the window can be captured")

    page.fixture("lose()")
    page.expect("call('host_has_gpu', 'number')", 0, "a lost context is reported")
    page.click(10, 10)
    page.expect("framesIn(300)", 0, "and asks for no frames, whatever a view asks for")
    page.fixture("restore()")
    page.expect("call('host_has_gpu', 'number')", 1, "and so is its return")
    page.expect("pixel(10, 10)", GREEN, "with what changed meanwhile")
    page.expect("framesIn(500)", 0, "and then the window is idle again")
    page.fixture("lose()")
    page.fixture("restore()")
    page.expect("pixel(10, 10)", GREEN, "a window that was idle meanwhile paints again too")

    page.expect("posted('now', 0, 50)", [1, "", "now;"], "a posted task runs in a later turn")
    page.expect("posted('later', 200, 100)", [1, "", ""], "a delayed one waits")
    page.fixture("framesIn(200)")
    page.expect("call('host_seen', 'string')", "later;", "for its delay")

    page.fixture("call('host_post', 'number', 'last', 5000)")
    page.expect("shown()", "block", "the canvas is shown until the window closes")
    page.expect("waiting()", 1, "work for later waits in the browser")
    page.fixture("call('host_close', null)")
    page.expect("call('host_seen', 'string')", "last;closed;", "closing runs what was accepted")
    page.expect("waiting()", 0, "and the browser no longer waits for it")
    page.expect("call('host_is_open', 'number')", 0, "and the callback may drop the window")
    page.expect("fields()", 0, "which leaves nothing in the page")
    page.expect("call('host_has_dispatcher', 'number')", 0, "or in the dispatcher")
    page.expect("framesIn(300)", 0, "or in the frame queue")

    page.expect("shown()", "block", "and its canvas is shown again")
    page.expect("written('canvas')", closed, "with the buffer and the styles it had")

    unsized = page.fixture("written('unsized')")
    page.expect("call('host_open', 'number', '#unsized')", 1, "a canvas without a size in CSS works")
    page.expect("buffer('unsized')", [240, 120], "at the screen's density")
    page.expect("laidOut('unsized')", [120, 60], "without growing")
    page.expect("call('host_open_second', 'number', '#canvas')", 1, "two canvases hold two windows")
    page.fixture("call('host_drop', null)")
    page.expect("framesIn(300)", 0, "a window dropped without closing stops")
    page.expect("written('unsized')", unsized, "and gives its canvas back as it was")

    fluid = page.fixture("written('fluid')")
    page.expect("call('host_open', 'number', '#fluid')", 1, "a canvas with only a width in CSS works")
    page.expect("laidOut('fluid')", [200, 100], "at its own proportions")
    page.fixture("frameWidth('300px')")
    page.expect("buffer('fluid')", [600, 300], "it follows its parent")
    page.expect("laidOut('fluid')", [300, 150], "in those proportions")
    page.fixture("call('host_drop', null)")
    page.expect("written('fluid')", fluid, "and is given back as it was")

    drawn = page.fixture("written('drawn')")
    page.expect("call('host_open', 'number', '#drawn')", 0, "a canvas the page draws in opens no window")
    page.expect("pixel(10, 10, 'drawn')", GREEN, "and keeps its drawing")
    page.expect("written('drawn')", drawn, "and its size")

    leaves(page)

    page.expect("call('host_open', 'number', '#late')", 1, "a window opens in a hidden part of the page")
    page.expect("framesIn(300)", 0, "and waits without asking for frames")
    page.fixture("reveal()")
    page.expect("buffer('late')", [240, 120], "shown, it has the screen's density")
    page.expect("laidOut('late')", [120, 60], "and does not grow")
    page.expect("pixel(10, 10, 'late')", BLUE, "and paints")
    for what in ("animate", "idle"):
        page.fixture(f"call('host_{what}', null, 1)")
        page.fixture("call('host_repaint_tree', 'number')")
        page.check(page.fixture("framesIn(300)") > 5, f"with {what} it asks for frames")
        for hide in ("reveal", "veil"):
            page.fixture(f"{hide}(false)")
            page.expect("framesIn(300)", 0, f"but not in a part of the page that is hidden again ({hide})")
            page.fixture("call('host_repaint_tree', 'number')")
            page.expect("framesIn(300)", 0, "whatever a view asks for")
            page.fixture(f"{hide}()")
            page.check(page.fixture("framesIn(300)") > 5, "and goes on when it is shown at the same size")
        page.fixture(f"call('host_{what}', null, 0)")
        page.expect("framesIn(300)", 0, "until that ends")

    page.expect("call('host_open', 'number', '#canvas')", 1, "a canvas is free once its window is gone")
    page.expect("shown()", "block", "and is shown again")
    page.fixture("framesIn(10)")
    page.fixture("call('host_seen', 'string')")
    page.fixture("call('host_close_dropping', null)")
    page.expect("call('host_is_open', 'number')", 0, "a posted task may drop the window as it closes")
    page.expect("call('host_seen', 'string')", "",
                "which is then not told that it closed, and the task behind does not run")

    page.fixture("fit()")
    page.expect("call('host_open', 'number', '#canvas')", 1, "a window opens on a buffer of its own size")
    page.fixture("inline('block', 'important')")
    page.fixture("call('host_show', null, 0)")
    page.expect("shown()", "none", "it hides a canvas with an important display")
    page.fixture("call('host_show', null, 1)")
    page.expect("shown()", "block", "and gives that back")
    page.expect("priority()", "important", "with its priority")
    page.fixture("call('host_show', null, 0)")
    page.fixture("inline('inline-block', '')")
    page.fixture("call('host_show', null, 1)")
    page.expect("shown()", "inline-block", "or leaves what the page set meanwhile")
    page.fixture("inline('block', '')")
    page.fixture("force(true)")
    page.fixture("call('host_show', null, 0)")
    page.expect("look()", "none", "it hides a canvas that a rule of the page forces to show")
    page.fixture("call('host_show', null, 1)")
    page.expect("look()", "block", "and shows it")
    page.fixture("force(false)")
    page.click(100, 10)
    page.expect("typing()", True, "its editor takes the keyboard")
    page.fixture("call('host_show', null, 0)")
    page.expect("typing()", False, "and a hidden window gives it up")
    page.fixture("framesIn(10)")
    page.fixture("showAndPress(100, 10)")
    page.expect("typing()", True, "a press right after it is shown reaches the editor")
    page.fixture("call('host_show', null, 0)")
    page.fixture("call('host_show', null, 1)")
    for hide, show in (("'display', 'none'", "'display', 'block'"), ("'visibility', 'hidden'", "'visibility', ''")):
        page.click(100, 10)
        page.expect("typing()", True, "shown, its editor takes the keyboard again")
        page.fixture(f"style({hide})")
        page.fixture("framesIn(1000)")
        page.expect("typing()", False, f"and gives it up when the page sets {hide}")
        page.fixture(f"style({show})")
        page.fixture("framesIn(10)")
    page.fixture("call('host_animate', null, 1)")
    page.fixture("replace()")
    page.expect("framesIn(300)", 0, "it asks for no frames while another canvas has its place")
    page.fixture("call('host_design', null, 100, 100)")
    page.check(page.fixture("call('host_capture_bytes', 'number')") > 100, "a capture still works")
    page.expect("returned()", [300, 150], "and leaves the other canvas alone")
    page.check(page.fixture("framesIn(300)") > 5, "back in the page it goes on")
    page.fixture("call('host_design', null, 0, 0)")
    page.fixture("call('host_animate', null, 0)")
    page.expect("pixel(10, 10)", BLUE, "with its picture")
    page.fixture("call('host_seen', 'string')")
    page.fixture("call('host_post', 'number', 'dropped', 5000)")
    page.fixture("call('host_drop', null)")
    page.expect("call('host_seen', 'string')", "", "a window dropped with work waiting does not run it")
    page.expect("waiting()", 0, "and leaves no timer")
    page.expect("pixel(10, 10)", [0, 0, 0], "or picture, though the buffer has its size already")

    page.expect("call('host_open', 'number', '#canvas')", 1, "the next window opens")
    page.fixture("framesIn(10)")
    page.fixture("call('host_seen', 'string')")
    page.fixture("call('host_close_twice', null)")
    page.expect("call('host_seen', 'string')", "closed;", "one closed again while it closes is told once")
    for _ in range(2):
        page.fixture("call('host_close_in_callback', null)")
        page.expect("call('host_seen', 'string')", "closed;", "so is one closed again by its close callback, each time")
    page.fixture("call('host_drop', null)")

    page.expect("call('host_open', 'number', '#canvas')", 1, "one more window opens")
    page.expect("listeners()", 1, "and listens for its context")
    page.fixture("takeOut()")
    page.fixture("call('host_drop', null)")
    page.expect("listeners()", 0, "dropped after its canvas left the page, it stops listening")
    page.fixture("putBack()")
    page.expect("call('host_open', 'number', '#canvas')", 1, "and the canvas is free when it returns")


if __name__ == "__main__":
    raise SystemExit(run(Path(sys.argv[1]), verify))
