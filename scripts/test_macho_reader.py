"""Shared Mach-O bounds and SDK UUID rewriting controls."""
from pathlib import Path
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from macho_reader import load_commands
from build_sdk_artifact import ArtifactError, rewrite_macho_uuid


def image(commands, count=1):
    return struct.pack('<8I', 0xfeedfacf, 0x100000c, 0, 2, count, len(commands), 0, 0) + commands


class MachoReaderTests(unittest.TestCase):
    def test_uuid_rewrite_preserves_other_bytes(self):
        original = image(struct.pack('<2I', 0x1b, 24) + b'a' * 16) + b'section'
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'image'
            path.write_bytes(original)
            rewrite_macho_uuid(path, b'b' * 16)
            self.assertEqual(path.read_bytes(), original[:40] + b'b' * 16 + original[56:])

    def test_duplicate_uuid_is_refused(self):
        command = struct.pack('<2I', 0x1b, 24) + b'a' * 16
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'image'
            path.write_bytes(image(command * 2, 2))
            with self.assertRaisesRegex(ArtifactError, 'exactly one LC_UUID'):
                rewrite_macho_uuid(path, b'b' * 16)

    def test_command_bounds(self):
        valid = image(struct.pack('<2I', 0x1b, 24) + b'a' * 16)
        self.assertEqual(load_commands(valid), [(0x1b, 32, 24)])
        for invalid in (valid[:31], valid[:-1], image(b'', 1),
                        image(struct.pack('<2I', 0x1b, 7)),
                        image(struct.pack('<2I', 0x1b, 16))):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                load_commands(invalid)


if __name__ == '__main__':
    unittest.main()
