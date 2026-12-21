#pragma once

#include "framework/core/render/src/gpu_compute_pool.hpp"
#include <cassert>

inline void check_gpu_compute_pool() {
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
