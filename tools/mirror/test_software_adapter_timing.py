"""GPU timing is requested for Metal hardware adapters only (Dawn drops the timed recording elsewhere)."""
import pathlib
import re
import unittest

BACKENDS = ("Undefined", "Null", "WebGPU", "D3D11", "D3D12", "Metal", "Vulkan", "OpenGL", "OpenGLES")
ADAPTERS = ("DiscreteGPU", "IntegratedGPU", "CPU", "Unknown")
SOURCE = pathlib.Path(__file__).resolve().parents[2] / "graphics" / "src" / "skia_dawn_surface.cpp"


def timestamp_request(text):
    match = re.search(r"if \(([^{}]*?)adapter\.HasFeature\(wgpu::FeatureName::TimestampQuery\)\) \{", text, re.S)
    return match.group(1) if match else None


def timed_adapters(text):
    """The (backend, adapter type) pairs that `text` requests timing on when all offer it."""
    condition = timestamp_request(text) + "True"
    condition = re.sub(r"wgpu::(?:BackendType|AdapterType)::(\w+)", r"'\1'", condition)
    condition = condition.replace("timing_info.", "").replace("&&", " and ").replace("||", " or ")
    expression = compile(" ".join(condition.split()), "timestamp request", "eval")
    return {(backend, adapter) for backend in BACKENDS for adapter in ADAPTERS
            if eval(expression, {"__builtins__": {}},
                    {"backendType": backend, "adapterType": adapter})}


class SoftwareAdapterTimingTest(unittest.TestCase):
    def test_timestamp_query_is_not_requested_on_a_cpu_adapter(self) -> None:
        condition = timestamp_request(SOURCE.read_text())
        self.assertIsNotNone(condition)
        self.assertIn("adapterType != wgpu::AdapterType::CPU", condition)

    def test_timestamp_query_is_requested_on_metal_only(self) -> None:
        condition = timestamp_request(SOURCE.read_text())
        self.assertIsNotNone(condition)
        self.assertIn("backendType == wgpu::BackendType::Metal &&", condition)

    def test_no_backend_but_metal_requests_timing(self) -> None:
        self.assertEqual(timed_adapters(SOURCE.read_text()),
                         {("Metal", adapter) for adapter in ADAPTERS if adapter != "CPU"})

    def test_no_other_code_requests_the_feature(self) -> None:
        text = SOURCE.read_text()
        self.assertEqual(text.count("HasFeature(wgpu::FeatureName::TimestampQuery)"), 1)
        self.assertEqual(text.count("device_descriptor.requiredFeatures ="), 1)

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
        self.assertIn(("D3D12", "DiscreteGPU"), timed_adapters(old))
        self.assertIn(("Vulkan", "IntegratedGPU"), timed_adapters(old))


if __name__ == "__main__":
    unittest.main()
