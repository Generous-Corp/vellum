#!/usr/bin/env python3
"""The installed-consumer gate reads compile_definitions only from a JSON array of strings."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "RuntimeImagesDefinitions.cmake"
SHARED = "VELLUM_RUNTIME_LOG_SHARED_STATE=1"


def read(manifest: object) -> subprocess.CompletedProcess[str]:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "runtime-images.json"
        path.write_text(json.dumps(manifest) if not isinstance(manifest, str) else manifest,
                        encoding="utf-8")
        return subprocess.run(["cmake", f"-DMANIFEST={path}", "-P", str(SCRIPT)],
                              capture_output=True, text=True)


class RuntimeImagesDefinitionsTests(unittest.TestCase):
    def test_the_supported_definition_is_read(self) -> None:
        result = read({"compile_definitions": [SHARED], "provider": "lib/p.dylib"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr.strip(), SHARED)

    def test_a_definition_cmake_would_interpret_is_refused(self) -> None:
        # Each would reach INTERFACE_COMPILE_DEFINITIONS, where CMake evaluates
        # generator expressions, expands variables and splits lists.
        for entry in ("$<$<CONFIG:Debug>:VELLUM_RUNTIME_LOG_SHARED_STATE=1>",
                      "$<TARGET_PROPERTY:foo,COMPILE_DEFINITIONS>",
                      "${CMAKE_COMMAND}", f"{SHARED}\\;EXTRA=1"):
            with self.subTest(entry=entry):
                result = read({"compile_definitions": [SHARED, entry]})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("not a supported definition", result.stderr)

    def test_a_malformed_or_unsupported_definition_is_refused(self) -> None:
        for entry in ("OTHER=2", "VELLUM_RUNTIME_LOG_SHARED_STATE=0", "VELLUM_RUNTIME_LOG_SHARED_STATE",
                      " VELLUM_RUNTIME_LOG_SHARED_STATE=1", "-DVELLUM_RUNTIME_LOG_SHARED_STATE=1", "=1"):
            with self.subTest(entry=entry):
                result = read({"compile_definitions": [entry]})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("not a supported definition", result.stderr)

    def test_a_repeated_definition_is_refused(self) -> None:
        result = read({"compile_definitions": [SHARED, SHARED]})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("repeats", result.stderr)

    def test_an_empty_array_is_no_definitions(self) -> None:
        result = read({"compile_definitions": []})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr.strip(), "")

    def test_an_object_with_a_member_named_0_is_refused(self) -> None:
        # Read by length and numeric index, this object would yield the definition.
        result = read({"compile_definitions": {"0": SHARED}})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not an array of strings", result.stderr)

    def test_a_non_string_entry_is_refused(self) -> None:
        result = read({"compile_definitions": [SHARED, 1]})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not a string", result.stderr)

    def test_an_entry_that_would_split_into_two_definitions_is_refused(self) -> None:
        result = read({"compile_definitions": [f"{SHARED};EXTRA=1"]})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not a supported definition", result.stderr)

    def test_a_missing_member_is_refused(self) -> None:
        result = read({"provider": "lib/p.dylib"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no compile_definitions", result.stderr)

    def test_the_installed_consumer_gate_uses_this_reader(self) -> None:
        gate = (HERE / "RunMirrorConsumer.cmake").read_text(encoding="utf-8")
        self.assertIn('include("${CMAKE_CURRENT_LIST_DIR}/RuntimeImagesDefinitions.cmake")', gate)
        self.assertIn('vellum_runtime_images_definitions("${_runtime_images}" _raw_definitions)', gate)
        self.assertNotIn("string(JSON _raw_definition_count LENGTH", gate)


if __name__ == "__main__":
    unittest.main()
