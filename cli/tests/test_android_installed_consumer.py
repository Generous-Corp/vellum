#!/usr/bin/env python3
"""The parts of android_installed_consumer.py that need no emulator."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import struct
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("android_installed_consumer",
                                              ROOT / "scripts/android_installed_consumer.py")
aic = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(aic)

LAYOUT = "layout x=0 y=0 width=600 height=800 density=2.0"
RAINBOW = ((255, 0, 0), (255, 255, 0), (0, 255, 0), (0, 255, 255), (0, 0, 255))


def picture(changes=(), header=16) -> aic.Screen:
    """The scene the app draws on a 600x800 screen, with (x, y, width, height, colour) changes."""
    layout = aic.Layout(LAYOUT)
    rows = [[None] * 600 for _ in range(800)]

    def fill(x, y, width, height, colour):
        for row in rows[int(y):int(y + height)]:
            row[int(x):int(x + width)] = [colour] * int(width)

    fill(0, 0, 300, 400, (255, 0, 0))
    fill(300, 0, 300, 400, (0, 255, 0))
    fill(0, 400, 300, 400, (0, 0, 255))
    fill(300, 400, 300, 400, (255, 255, 0))
    fill(*layout.card(0, 0), 480, 600, (255, 255, 255))
    fill(*layout.card(20, 220), 400, 120, aic.GREY)
    x, y = layout.card(30, 30)
    for index, colour in enumerate(RAINBOW):
        fill(x, y + index * 10, 60, 10, colour)
    fill(*layout.card(150, 30), 40, 60, (0, 0, 0))  # the missing-glyph box
    fill(*layout.card(30, 130), 20, 100, (0, 0, 0))  # two different letters
    fill(*layout.card(140, 130), 100, 20, (0, 0, 0))
    for change in changes:
        fill(*change)
    pixels = b"".join(bytes((*colour, 255)) for row in rows for colour in row)
    return aic.Screen(struct.pack("<IIII", 600, 800, 1, 0)[:header] + pixels)


class SceneTest(unittest.TestCase):
    def check(self, *changes, button=aic.GREY):
        return aic.check_scene(picture(changes), aic.Layout(LAYOUT), button)

    def test_the_expected_scene_passes(self) -> None:
        self.assertEqual(self.check(), {"emoji_hues": 5, "unassigned_hues": 0, "thai_difference": 0.78})

    def test_swapped_channels_and_a_flip_are_refused(self) -> None:
        with self.assertRaisesRegex(aic.CheckFailed, "quadrant"):
            self.check((0, 0, 100, 100, (0, 0, 255)))
        with self.assertRaisesRegex(aic.CheckFailed, "quadrant"):
            self.check((0, 0, 100, 100, (0, 255, 0)), (500, 0, 100, 100, (255, 0, 0)))

    def test_wrong_colour_control_rejects_unrelated_failures(self) -> None:
        class Session:
            def __init__(self, screen):
                self.screen = screen
            def restart(self, *args):
                pass
            def wait(self, name):
                return LAYOUT if name == "layout" else "burst"
            def shot(self, name):
                return self.screen

        cyan = (0, 255, 255)
        self.assertIn("quadrant", aic.check_wrong_colour_fails(
            Session(picture(((0, 0, 100, 100, cyan),)))))
        for changes in (((0, 0, 600, 800, (0, 0, 0)),),
                        ((500, 0, 100, 100, (0, 0, 0)),),
                        ((0, 0, 100, 100, cyan), (500, 0, 100, 100, (0, 0, 0)))):
            with self.subTest(changes=changes), self.assertRaises(aic.CheckFailed):
                aic.check_wrong_colour_fails(Session(picture(changes)))

    def test_the_button_colour_is_checked_both_ways(self) -> None:
        with self.assertRaisesRegex(aic.CheckFailed, "button"):
            self.check(button=aic.MAGENTA)

    def test_a_missing_emoji_is_refused(self) -> None:
        x, y = aic.Layout(LAYOUT).card(20, 15)
        with self.assertRaisesRegex(aic.CheckFailed, "emoji"):
            self.check((x, y, 180, 180, (0, 0, 0)))

    def test_a_coloured_control_glyph_is_refused(self) -> None:
        with self.assertRaisesRegex(aic.CheckFailed, "unassigned"):
            self.check((*aic.Layout(LAYOUT).card(150, 30), 40, 60, (255, 0, 0)))


    def test_a_thai_letter_without_a_glyph_is_refused(self) -> None:
        layout = aic.Layout(LAYOUT)
        clear = [(*layout.card(x, 115), 180, 180, (255, 255, 255)) for x in (20, 130)]
        with self.assertRaisesRegex(aic.CheckFailed, "drew nothing"):
            self.check(*clear)
        boxes = [(*layout.card(x, 130), 40, 60, (0, 0, 0)) for x in (40, 150)]
        with self.assertRaisesRegex(aic.CheckFailed, "missing-glyph box"):
            self.check(*clear, *boxes)


class ParsingTest(unittest.TestCase):
    def test_both_screencap_headers_are_read(self) -> None:
        for header in (12, 16):
            self.assertEqual(picture(header=header).at(1, 1), (255, 0, 0))

    def test_a_short_or_foreign_screencap_is_refused(self) -> None:
        for raw in (b"", struct.pack("<IIII", 2, 2, 1, 0), struct.pack("<IIII", 4, 4, 1, 0) + bytes(24), struct.pack("<IIII", 1, 1, 4, 0) + b"abcd"):
            with self.assertRaises(aic.CheckFailed):
                aic.Screen(raw)

    def test_the_last_field_may_hold_spaces(self) -> None:
        self.assertEqual(aic.fields("gpu native=1 backend=vulkan adapter=Apple M3 (sim)"),
                         {"native": "1", "backend": "vulkan", "adapter": "Apple M3 (sim)"})

    def test_the_configuration_number_is_read(self) -> None:
        dump = "  mGlobalConfiguration={1.0 310mcc260mnc [en_US] ldltr mRotation=ROTATION_0} as.2 s.17 fontWeightAdjustment=0}"
        self.assertEqual(aic.configuration_number(dump), "17")
        with self.assertRaisesRegex(aic.CheckFailed, "no global configuration"):
            aic.configuration_number("DISPLAY MANAGER")

    def test_a_device_uses_only_an_installed_system_image_of_its_abi(self) -> None:
        for abi, processor in (("arm64-v8a", "arm64"), ("x86_64", "x86_64")):
            image = aic.IMAGE.format(abi=abi)
            with self.subTest(abi=abi), tempfile.TemporaryDirectory() as directory:
                sdk, home = Path(directory, "sdk"), Path(directory, "avd")
                with self.assertRaisesRegex(aic.CheckFailed, "no system image"):
                    aic.create_device(home, sdk, image)
                (sdk / image.replace(";", "/")).mkdir(parents=True)
                aic.create_device(home, sdk, image)
                config = (home / "vellum.avd/config.ini").read_text()
                self.assertIn(f"image.sysdir.1=system-images/android-34/google_apis/{abi}/\n", config)
                self.assertIn(f"abi.type={abi}\nhw.cpu.arch={processor}\n", config)

    def test_a_touch_is_placed_in_a_letterboxed_tree(self) -> None:
        tall = aic.Layout("layout x=10 y=20 width=600 height=1000 density=2.0")
        self.assertEqual(aic.tree_point(tall, 0, 0), (10, 220))
        self.assertEqual(aic.tree_point(tall, 300, 150), (610, 520))
        aic.expect_touch("touch-press id=1 x=75.4 y=224.0 finger=1", 1, 75, 225)
        for line in ("touch-press id=0 x=75.0 y=225.0 finger=1",
                     "touch-press id=1 x=75.0 y=325.0 finger=1",
                     "touch-press id=1 x=75.0 y=225.0 finger=0"):
            with self.assertRaises(aic.CheckFailed):
                aic.expect_touch(line, 1, 75, 225)

    def test_a_restarted_activity_is_named_as_such(self) -> None:
        session = aic.Session(None, Path("."))
        session.lines = lambda: ["libraries loaded=true", "libraries loaded=true", "burst frames=30"]
        with self.assertRaisesRegex(aic.CheckFailed, "restarted the activity"):
            session.wait("burst")

    def test_nonfinite_touch_coordinates_are_refused(self) -> None:
        for coordinate in ("x", "y"):
            for value in ("nan", "NaN", "inf", "-inf"):
                fields = {"x": "75", "y": "225", coordinate: value}
                line = f"touch-press id=1 x={fields['x']} y={fields['y']} finger=1"
                with self.subTest(coordinate=coordinate, value=value):
                    with self.assertRaises(aic.CheckFailed):
                        aic.expect_touch(line, 1, 75, 225)

    def test_a_wait_ends_and_names_what_never_came(self) -> None:
        session = aic.Session(None, Path("."))
        session.lines = lambda: ["libraries loaded=true", "layout x=0"]
        with self.assertRaisesRegex(aic.CheckFailed, "no 'burst' line number 1 in 0 seconds.*layout x=0"):
            session.wait("burst", seconds=0)
        session.lines = lambda: ["layout x=0", "error the burst did not end in 30 seconds"]
        with self.assertRaisesRegex(aic.CheckFailed, "the burst did not end"):
            session.wait("idle")

    def test_the_newest_line_counts_when_a_passing_size_added_one(self) -> None:
        session = aic.Session(None, Path("."))
        session.lines = lambda: ["burst frames=30", "burst frames=30", "burst frames=12"]
        self.assertEqual(session.newest("burst", 2), "burst frames=12")

    def test_a_wrong_or_absent_field_is_refused(self) -> None:
        aic.expect_fields("hooks after data-dir=set", data_dir="set")
        for line in ("hooks after data-dir=empty", "hooks after"):
            with self.assertRaises(aic.CheckFailed):
                aic.expect_fields(line, data_dir="set")

    def test_the_hosts_readback_is_checked(self) -> None:
        layout = aic.Layout(LAYOUT)
        line = "host-pixels width=600 height=800 colours=255,0,0;0,255,0;0,0,255;255,255,0"
        aic.check_host_pixels(line, layout)
        for wrong in (line.replace("600", "300"), line.replace("255,255,0", "0,0,0"),
                      line.removesuffix(";255,255,0"),
                      "host-pixels width=600 height=800 colours=255;0;0;255"):
            with self.assertRaises(aic.CheckFailed):
                aic.check_host_pixels(wrong, layout)

    def test_the_archive_digest_is_checked_before_unpacking(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "sdk.tar.gz"
            archive.write_bytes(b"not an SDK")
            with self.assertRaisesRegex(aic.CheckFailed, "SHA-256"):
                aic.unpack(archive, "0" * 64, Path(directory) / "out")
            self.assertFalse((Path(directory) / "out").exists())


class LibraryClosureTest(unittest.TestCase):
    def closure(self, needs):
        with tempfile.TemporaryDirectory() as directory:
            prefix = Path(directory)
            for name in ("libvellum-gpu.so", "libvellum-extra.so"):
                (prefix / name).touch()
            original, aic.needed = aic.needed, lambda _, library: needs.get(library.name, [])
            try:
                return {path.name for path in
                        aic.runtime_libraries(Path("readelf"), prefix / "app.so", prefix)}
            finally:
                aic.needed = original

    def test_only_needed_libraries_are_packed(self) -> None:
        self.assertEqual(self.closure({"app.so": ["libvellum-gpu.so", "libc.so"]}),
                         {"app.so", "libvellum-gpu.so"})

    def test_a_library_nobody_ships_is_refused(self) -> None:
        with self.assertRaisesRegex(aic.CheckFailed, r"libvellum-gpu.so needs libc\+\+_shared.so"):
            self.closure({"app.so": ["libvellum-gpu.so"], "libvellum-gpu.so": ["libc++_shared.so"]})


if __name__ == "__main__":
    unittest.main()
