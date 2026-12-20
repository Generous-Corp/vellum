"""Require the complete source port and its ledger coverage."""

from pathlib import Path
import shutil
import subprocess
import tempfile
import textwrap
import unittest

import mirror_package as mirror


class LandedPortTest(unittest.TestCase):
    def test_sources_and_ledger_rows_are_present(self):
        root = Path(__file__).resolve().parents[2]
        expected, added, _, scopes = mirror.framework_file_set_scoped(root)
        sources = (
            "framework/core/render/src/gpu_compute_pool.hpp",
        )
        for source in sources:
            with self.subTest(source=source):
                self.assertTrue((root / source).is_file(), source)
                self.assertIn(source, expected)
                self.assertIn(source, added)
        effective_scope = frozenset(
            scopes.get(sources[0], mirror.framework_ports.DEFAULT_PLATFORMS)
        )
        self.assertEqual(effective_scope, frozenset({"macos-arm64"}))

    def test_pool_compiles_and_reuses_capacity_and_discards(self):
        root = Path(__file__).resolve().parents[2]
        compiler = shutil.which("c++") or shutil.which("clang++")
        self.assertIsNotNone(compiler, "a C++ compiler is required")
        with tempfile.TemporaryDirectory() as work:
            work = Path(work)
            (work / "webgpu").mkdir()
            (work / "webgpu/webgpu_cpp.h").write_text(textwrap.dedent(r'''
                #pragma once
                #include <cstddef>
                #include <cstdint>
                #include <memory>
                namespace wgpu {
                enum class BufferUsage : std::uint64_t { None = 0, Storage = 1, CopySrc = 2 };
                struct BufferDescriptor { std::uint64_t size = 0; BufferUsage usage = BufferUsage::None; };
                struct BufferState { std::uint64_t size; BufferUsage usage; };
                class Buffer {
                public:
                    Buffer() = default;
                    explicit Buffer(std::shared_ptr<BufferState> state) : state_(std::move(state)) {}
                    explicit operator bool() const { return static_cast<bool>(state_); }
                    std::uint64_t GetSize() const { return state_ ? state_->size : 0; }
                    BufferUsage GetUsage() const { return state_ ? state_->usage : BufferUsage::None; }
                    BufferState* Get() const { return state_.get(); }
                private:
                    std::shared_ptr<BufferState> state_;
                };
                class Device {
                public:
                    explicit Device(bool fail = false) : fail_(fail) {}
                    Buffer CreateBuffer(const BufferDescriptor* desc) const {
                        if (fail_) return {};
                        return Buffer(std::make_shared<BufferState>(BufferState{desc->size, desc->usage}));
                    }
                private:
                    bool fail_;
                };
                }
            ''').strip() + "\n")
            source = work / "pool_test.cpp"
            source.write_text(textwrap.dedent(r'''
                #define VELLUM_HAS_DAWN 1
                #include "framework/core/render/src/gpu_compute_pool.hpp"
                #include <cassert>
                int main() {
                    std::size_t created = 0;
                    vellum::render::detail::StagingBufferPool pool(
                        wgpu::Device{}, 2, {&created});
                    auto a = pool.acquire(20, wgpu::BufferUsage::Storage);
                    assert(a && a.GetSize() == 32 && pool.in_flight_count() == 1);
                    pool.release(a);
                    auto b = pool.acquire(20, wgpu::BufferUsage::Storage);
                    assert(b.Get() == a.Get() && created == 1);
                    auto c = pool.acquire(40, wgpu::BufferUsage::Storage);
                    assert(c && c.GetSize() == 64 && pool.in_flight_count() == 2);
                    pool.discard(c);
                    assert(pool.free_count() == 0 && pool.in_flight_count() == 1);
                    pool.release(b);
                    assert(pool.free_count() == 1);
                    assert(!pool.acquire(UINT64_MAX, wgpu::BufferUsage::Storage));
                    std::size_t failed_created = 0;
                    vellum::render::detail::StagingBufferPool failed(
                        wgpu::Device{true}, 2, {&failed_created});
                    assert(!failed.acquire(32, wgpu::BufferUsage::Storage));
                    assert(failed_created == 0 && failed.in_flight_count() == 0);
                }
            ''').strip() + "\n")
            result = subprocess.run(
                [compiler, "-std=c++17", "-I", str(root), "-I", str(work),
                 str(source), "-o", str(work / "pool_test")],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            run = subprocess.run([str(work / "pool_test")], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)

    def test_pool_guard_compiles_without_webgpu_headers(self):
        root = Path(__file__).resolve().parents[2]
        compiler = shutil.which("c++") or shutil.which("clang++")
        self.assertIsNotNone(compiler, "a C++ compiler is required")
        with tempfile.TemporaryDirectory() as work:
            work = Path(work)
            source = work / "guard_test.cpp"
            source.write_text("#define VELLUM_HAS_DAWN 0\n#include \"framework/core/render/src/gpu_compute_pool.hpp\"\nint main() {}\n")
            result = subprocess.run(
                [compiler, "-std=c++17", "-I", str(root), str(source),
                 "-o", str(work / "guard_test")],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
