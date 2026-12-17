"""The Windows font lookup finds fonts from the running image, not the working directory."""
import pathlib
import re
import unittest

SOURCE = pathlib.Path(__file__).resolve().parents[2] / "graphics" / "src" / "text_paragraph.cpp"


def windows_branch(text):
    match = re.search(r"#else\n(.*?)#endif\n    return \{\};", text, re.S)
    return match.group(1) if match else ""


class WindowsFontDirectoryTest(unittest.TestCase):
    def test_uses_the_module_location(self):
        branch = windows_branch(SOURCE.read_text())
        self.assertIn("GetModuleHandleExW", branch)
        self.assertIn("GetModuleFileNameW", branch)

    def test_searches_share_in_the_image_and_its_parents(self):
        branch = windows_branch(SOURCE.read_text())
        self.assertIn('"share" / "vellum" / "fonts"', branch)
        self.assertIn("parent_path()", branch)

    def test_control_old_lookup_fails(self):
        old = "    const auto installed = std::filesystem::current_path() /\n"
        self.assertNotIn("GetModuleHandleExW", old)
        self.assertEqual(windows_branch("#else\n" + old + "#endif\n    return {};"), old)


if __name__ == "__main__":
    unittest.main()
