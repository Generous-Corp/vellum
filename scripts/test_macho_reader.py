"""Bounds checks for the shared Mach-O load-command reader."""
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from macho_reader import load_commands


def image(commands, count=1):
    return struct.pack('<8I', 0xfeedfacf, 0x100000c, 0, 2, count, len(commands), 0, 0) + commands


class MachoReaderTests(unittest.TestCase):
    def test_command_bounds(self):
        valid = image(struct.pack('<2I', 0x1b, 24) + b'a' * 16)
        self.assertEqual(load_commands(valid), [(0x1b, 32, 24)])
        for invalid in (valid[:31], valid[:-1], image(b'', 1),
                        image(struct.pack('<2I', 0x1b, 7)),
                        image(struct.pack('<2I', 0x1b, 16)),
                        image(struct.pack('<3I', 0x1b, 12, 0))):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                load_commands(invalid)

    def test_two_commands_are_walked_in_order(self):
        data = struct.pack('<2I', 0x1b, 24) + b'a' * 16 + struct.pack('<2I', 0x32, 8)
        self.assertEqual(load_commands(image(data, 2)), [(0x1b, 32, 24), (0x32, 56, 8)])

    def test_a_count_larger_than_the_commands_is_refused(self):
        data = struct.pack('<2I', 0x1b, 24) + b'a' * 16
        with self.assertRaises(ValueError):
            load_commands(image(data, 2))


if __name__ == '__main__':
    unittest.main()
