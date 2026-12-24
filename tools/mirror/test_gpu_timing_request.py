"""GPU timing is requested on Metal only: elsewhere Dawn rejects the frame that carries it."""
import pathlib
import re
import unittest

SOURCE = pathlib.Path(__file__).resolve().parents[2] / "graphics" / "src" / "skia_dawn_surface.cpp"


def timestamp_request(text):
    match = re.search(r"if \(([^{}]*?)adapter\.HasFeature\(wgpu::FeatureName::TimestampQuery\)\) \{", text, re.S)
    return match.group(1) if match else None


class GpuTimingRequestTest(unittest.TestCase):
    def test_timestamp_query_is_requested_on_metal_only(self) -> None:
        condition = timestamp_request(SOURCE.read_text(encoding="utf-8"))
        self.assertIsNotNone(condition)
        self.assertIn("platform_backend() == wgpu::BackendType::Metal &&", condition)

    def test_no_other_code_requests_the_feature(self) -> None:
        text = SOURCE.read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"HasFeature\(wgpu::FeatureName::TimestampQuery\)", text)), 1)

    def test_control_a_request_gated_on_the_adapter_type_is_not_enough(self) -> None:
        # Windows WARP can report itself as an integrated GPU.
        old = ("        if (timing_info.adapterType != wgpu::AdapterType::CPU &&\n"
               "            adapter.HasFeature(wgpu::FeatureName::TimestampQuery)) {\n")
        self.assertNotIn("BackendType::Metal", timestamp_request(old))


if __name__ == "__main__":
    unittest.main()
