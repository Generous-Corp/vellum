"""GPU timing is requested for Metal hardware adapters only (Dawn drops the timed recording elsewhere)."""
import pathlib
import re
import unittest

SOURCE = pathlib.Path(__file__).resolve().parents[2] / "graphics" / "src" / "skia_dawn_surface.cpp"


def timestamp_request(text):
    match = re.search(r"if \(([^{}]*?)adapter\.HasFeature\(wgpu::FeatureName::TimestampQuery\)\) \{", text, re.S)
    return match.group(1) if match else None


class SoftwareAdapterTimingTest(unittest.TestCase):
    def test_timestamp_query_is_not_requested_on_a_cpu_adapter(self) -> None:
        condition = timestamp_request(SOURCE.read_text())
        self.assertIsNotNone(condition)
        self.assertIn("adapterType != wgpu::AdapterType::CPU", condition)

    def test_timestamp_query_is_requested_on_metal_only(self) -> None:
        condition = timestamp_request(SOURCE.read_text())
        self.assertIsNotNone(condition)
        self.assertIn("backendType == wgpu::BackendType::Metal &&", condition)

    def test_no_other_code_requests_the_feature(self) -> None:
        self.assertEqual(SOURCE.read_text().count("HasFeature(wgpu::FeatureName::TimestampQuery)"), 1)

    def test_the_adapter_type_is_read_before_the_request(self) -> None:
        text = SOURCE.read_text()
        self.assertLess(text.index("timing_info"), text.index("FeatureName::TimestampQuery)) {"))

    def test_control_the_old_request_had_no_adapter_type_check(self) -> None:
        old = "        if (adapter.HasFeature(wgpu::FeatureName::TimestampQuery)) {\n"
        self.assertNotIn("adapterType", timestamp_request(old) or "")

    def test_control_the_hardware_only_request_had_no_backend_check(self) -> None:
        old = ("        if (timing_info.adapterType != wgpu::AdapterType::CPU &&\n"
               "            adapter.HasFeature(wgpu::FeatureName::TimestampQuery)) {\n")
        self.assertIn("adapterType", timestamp_request(old))
        self.assertNotIn("backendType", timestamp_request(old))


if __name__ == "__main__":
    unittest.main()
