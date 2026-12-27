#include <array>
#include <chrono>
#include <gpu_runtime/gpu_render_time.hpp>
#include <gpu_runtime/gpu_startup_report.hpp>
#include <gpu_runtime/gpu_surface.hpp>
#include "detail/log.hpp"
#include <string>
#include <vector>

#if defined(__APPLE__)
#include <TargetConditionals.h>
#endif

#if defined(_WIN32) && defined(GPU_RUNTIME_HAS_DAWN)
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#endif

#ifdef GPU_RUNTIME_HAS_DAWN
// Dawn's C++ API, the one a Skia Graphite renderer shares the device through.

#include "dawn/native/DawnNative.h"
#include "detail/dawn_blob_cache.hpp"
#include "dawn/dawn_version.h"
#include <cstdlib>
#include "webgpu/webgpu_cpp.h"
#include <gpu_runtime/gpu_diagnostics.hpp>
#include <gpu_runtime/gpu_proc_installer.hpp>
#include "detail/dawn_errors.hpp"
#include "detail/device_release.hpp"
#include "detail/log.hpp"

#include <cassert>
#include <memory>

#if GPU_RUNTIME_SKIA_MILESTONE >= 160
#include <atomic>
#include "detail/dawn_surface_recovery.hpp"
#endif

namespace gpu_runtime {

namespace {

double elapsed_ms(std::chrono::steady_clock::time_point since) {
    return std::chrono::duration<double, std::milli>(
               std::chrono::steady_clock::now() - since)
        .count();
}

const char* dawn_present_mode_name(wgpu::PresentMode m) {
    switch (m) {
        case wgpu::PresentMode::Fifo:      return "Fifo(vsync-blocking)";
        case wgpu::PresentMode::FifoRelaxed: return "FifoRelaxed";
        case wgpu::PresentMode::Immediate: return "Immediate";
        case wgpu::PresentMode::Mailbox:   return "Mailbox";
        default:                           return "unknown";
    }
}

std::string dawn_backend_type_name(wgpu::BackendType type) {
    switch (type) {
        case wgpu::BackendType::Metal: return "Metal";
        case wgpu::BackendType::D3D12: return "D3D12";
        case wgpu::BackendType::Vulkan: return "Vulkan";
        case wgpu::BackendType::OpenGL: return "OpenGL";
        case wgpu::BackendType::OpenGLES: return "OpenGLES";
        case wgpu::BackendType::Null: return "Null";
        case wgpu::BackendType::WebGPU: return "WebGPU";
        default: return "Unknown";
    }
}

GpuSurface::AdapterType dawn_adapter_type(wgpu::AdapterType type) {
    switch (type) {
        case wgpu::AdapterType::IntegratedGPU:
            return GpuSurface::AdapterType::integrated_gpu;
        case wgpu::AdapterType::DiscreteGPU:
            return GpuSurface::AdapterType::discrete_gpu;
        case wgpu::AdapterType::CPU:
            return GpuSurface::AdapterType::cpu;
        default:
            return GpuSurface::AdapterType::unknown;
    }
}

std::string dawn_texture_format_name(wgpu::TextureFormat format) {
    switch (format) {
        case wgpu::TextureFormat::BGRA8Unorm: return "bgra8unorm";
        case wgpu::TextureFormat::RGBA8Unorm: return "rgba8unorm";
        case wgpu::TextureFormat::BGRA8UnormSrgb: return "bgra8unorm-srgb";
        case wgpu::TextureFormat::RGBA8UnormSrgb: return "rgba8unorm-srgb";
        default: return "bgra8unorm";
    }
}

std::string dawn_string_view_to_string(wgpu::StringView view) {
    if (view.data == nullptr || view.length == 0) {
        return {};
    }
    return std::string(view.data, view.length);
}

wgpu::BackendType dawn_backend_preference(
    GpuSurface::AdapterBackendPreference preference) {
    switch (preference) {
        case GpuSurface::AdapterBackendPreference::null_backend:
            return wgpu::BackendType::Null;
        case GpuSurface::AdapterBackendPreference::vulkan:
            return wgpu::BackendType::Vulkan;
        case GpuSurface::AdapterBackendPreference::d3d12:
            return wgpu::BackendType::D3D12;
        case GpuSurface::AdapterBackendPreference::default_backend:
            return wgpu::BackendType::Undefined;
    }
    return wgpu::BackendType::Undefined;
}

// VELLUM_DAWN_BLOB_CACHE=0 turns the shared shader cache off, for a cold-cache
// measurement or to rule the cache out when diagnosing a shader problem.
// What produced this device's cache entries (see dawn_cache_namespace).
detail::DawnCacheIdentity dawn_cache_identity(const wgpu::Adapter& adapter) {
    detail::DawnCacheIdentity id;
    id.dawn_version = std::to_string(DAWN_MAJOR_VERSION) + "." + std::to_string(DAWN_MINOR_VERSION);
#ifdef GPU_RUNTIME_SKIA_MILESTONE
    id.skia_milestone = std::to_string(GPU_RUNTIME_SKIA_MILESTONE);
#endif
    wgpu::AdapterInfo info{};
    if (adapter && adapter.GetInfo(&info) == wgpu::Status::Success) {
        id.backend = std::to_string(static_cast<int>(info.backendType));
        id.vendor = dawn_string_view_to_string(info.vendor) + ":" + std::to_string(info.vendorID);
        id.device = dawn_string_view_to_string(info.device) + ":" + std::to_string(info.deviceID);
        id.architecture = dawn_string_view_to_string(info.architecture);
        id.driver = dawn_string_view_to_string(info.description);
    }
    id.os_build = detail::os_build_identity();
    return id;
}

bool dawn_blob_cache_enabled() {
    const char* env = std::getenv("VELLUM_DAWN_BLOB_CACHE");
    return !(env && std::string(env) == "0");
}

} // namespace

class DawnGpuSurface : public GpuSurface {
public:
    ~DawnGpuSurface() override;

private:
    void release_device() {
        current_texture_ = nullptr;
        if (surface_ && surface_configured_) surface_.Unconfigure();
        surface_ = nullptr;
        surface_configured_ = false;
        initialized_ = false;
        if (!device_) {
            queue_ = nullptr;
            adapter_ = nullptr;
            instance_ = nullptr;
            native_instance_.reset();
            return;
        }
        // Release in reverse order: the native instance last, because it owns
        // the backend.
        auto native = std::shared_ptr<dawn::native::Instance>(std::move(native_instance_));
        detail::release_device_in_background(
            [queue = std::move(queue_), device = std::move(device_), adapter = std::move(adapter_),
             instance = std::move(instance_), native = std::move(native)]() mutable {
                queue = nullptr;
                device = nullptr;
                adapter = nullptr;
                instance = nullptr;
                native.reset();
            });
        assert(!device_ && !queue_ && !surface_ && !current_texture_ &&
               "the device-release queue must hold the last reference to the device");
    }

public:
    bool initialize(const Config& config) override {
#if GPU_RUNTIME_SKIA_MILESTONE >= 160
        recovery_config_ = config;
#if defined(__linux__) && !defined(__ANDROID__)
        if (config.native_surface_handle) {
            recovery_x11_ = *static_cast<const X11NativeHandle*>(config.native_surface_handle);
            recovery_config_.native_surface_handle = &recovery_x11_;
        }
#endif
        signals_ = std::make_shared<DeviceSignals>();
#endif
        swapchain_ = {};
        swapchain_.request(config.width, config.height);
        swapchain_stats_ = {};
        timings_ = {};
        auto stage_start = std::chrono::steady_clock::now();

        // Dawn's proc table is image-global; the bootstrap coordinator (the
        // native default unless a host bootstrapped its own) owns it.
        std::string proc_error;
        if (!ensure_dawn_procs(&proc_error)) {
            detail::log_error("GpuSurface: Dawn proc table unavailable: {}", proc_error);
            return false;
        }

        // Create Dawn native instance — must stay alive for the lifetime of
        // all adapters and devices created from it. The wgpu::Instance wrapper
        // does not retain ownership of the native instance.
        //
        // Enable TimedWaitAny so Skia Graphite's timed waits work correctly.
        wgpu::InstanceDescriptor inst_desc{};
        wgpu::InstanceFeatureName required_features[] = {
            wgpu::InstanceFeatureName::TimedWaitAny,
        };
        inst_desc.requiredFeatureCount = 1;
        inst_desc.requiredFeatures = required_features;

        native_instance_ = std::make_unique<dawn::native::Instance>(
            reinterpret_cast<const WGPUInstanceDescriptor*>(&inst_desc));
        instance_ = wgpu::Instance(native_instance_->Get());
        if (!instance_) {
            detail::log_error("GpuSurface: failed to create Dawn instance");
            return false;
        }
        timings_.instance_ms = elapsed_ms(stage_start);

        // Create native surface from platform layer (if provided)
        double surface_ms = 0.0;
        if (config.native_surface_handle) {
            stage_start = std::chrono::steady_clock::now();
            create_native_surface(config.native_surface_handle);
            surface_ms += elapsed_ms(stage_start);
        }
        stage_start = std::chrono::steady_clock::now();

        // workaround(dawn-software-adapter-selection): explicit software
        // backends must enumerate CPU adapters instead of trusting Dawn's
        // fallback-adapter hint.
        // Request adapter (compatible with surface if we have one). The
        // software proof lane selects a concrete backend and enumerates CPU
        // adapters. Dawn's forceFallbackAdapter hint asks for SwiftShader on
        // some builds, which is not the hosted Linux/Windows software path
        // (lavapipe/WARP) and can therefore return no adapter at all.
        wgpu::RequestAdapterOptions adapter_opts{};
        adapter_opts.powerPreference = wgpu::PowerPreference::HighPerformance;
        adapter_opts.forceFallbackAdapter = config.force_fallback_adapter;
        adapter_opts.backendType = dawn_backend_preference(
            config.backend_preference);
        if (surface_) {
            adapter_opts.compatibleSurface = surface_;
        }

        const bool explicit_software_backend =
            config.backend_preference == AdapterBackendPreference::vulkan ||
            config.backend_preference == AdapterBackendPreference::d3d12;
        if (explicit_software_backend) {
            // Enumerate instead of relying on RequestAdapter's power
            // preference. The hosted proof must reject a hardware adapter if
            // one is present and bind to the CPU adapter from the requested
            // backend (lavapipe on Vulkan, WARP on D3D12).
            adapter_opts.forceFallbackAdapter = false;
            const auto candidates = native_instance_->EnumerateAdapters(&adapter_opts);
            for (const auto& candidate : candidates) {
                wgpu::Adapter selected(candidate.Get());
                wgpu::AdapterInfo info{};
                if (selected.GetInfo(&info) == wgpu::Status::Success &&
                    info.adapterType == wgpu::AdapterType::CPU) {
                    adapter_ = std::move(selected);
                    break;
                }
            }
        } else {
            instance_.RequestAdapter(
                &adapter_opts, wgpu::CallbackMode::AllowProcessEvents,
                [this](wgpu::RequestAdapterStatus status, wgpu::Adapter result, wgpu::StringView) {
                    if (status == wgpu::RequestAdapterStatus::Success) {
                        adapter_ = std::move(result);
                    }
                });
            instance_.ProcessEvents();
        }

        if (!adapter_) {
            detail::log_error("GpuSurface: no suitable GPU adapter found");
            return false;
        }
        timings_.adapter_ms = elapsed_ms(stage_start);
        stage_start = std::chrono::steady_clock::now();

        // Request device
        wgpu::DeviceDescriptor device_desc{};
        device_desc.label = "gpu-runtime GPU Device";

        // Opt the device into useful features when the adapter advertises
        // them. Strictly gated: requesting a feature the adapter lacks
        // fails RequestDevice, so only add it when advertised. Feature
        // array must outlive the synchronous RequestDevice call below —
        // it does (same scope).
        //
        // - TimestampQuery: lets Skia Graphite report per-recording GPU
        //   render time via GpuStats(kElapsedTime).
        // - IndirectFirstInstance: lets WebGPU consumers (notably
        //   Three.js's WebGPURenderer) issue drawIndexed / draw calls
        //   with non-zero firstInstance. Without this the Three.js
        //   render path validates as "First instance must be zero" and
        //   every command buffer is dropped — every frame paints nothing.
        //   Apple Metal supports the feature; iOS Sim with the Metal backend
        //   typically advertises it.
        std::vector<wgpu::FeatureName> required_device_features;
        bool timestamp_query_requested = false;
        // Adapter SUPPORT is not consent. Requesting this feature forces the
        // `allow_unsafe_apis` toggle on below, which changes the device's
        // validation posture for ordinary rendering — so it is gated on the
        // caller explicitly asking for timing, not on the adapter offering it.
        if (config.enable_gpu_timing &&
            adapter_.HasFeature(wgpu::FeatureName::TimestampQuery)) {
            required_device_features.push_back(wgpu::FeatureName::TimestampQuery);
            timestamp_query_requested = true;
            detail::log_info("GpuSurface: enabling timestamp-query (GPU render time gated on Graphite supportedGpuStats)");
        } else if (adapter_.HasFeature(wgpu::FeatureName::TimestampQuery)) {
            detail::log_info(
                "GpuSurface: adapter offers timestamp-query but GPU timing was "
                "not requested — keeping full device validation");
        }
        if (adapter_.HasFeature(wgpu::FeatureName::IndirectFirstInstance)) {
            required_device_features.push_back(wgpu::FeatureName::IndirectFirstInstance);
            detail::log_info("GpuSurface: enabling indirect-first-instance (Three.js / non-zero firstInstance draws)");
        }
        if (!required_device_features.empty()) {
            device_desc.requiredFeatureCount = required_device_features.size();
            device_desc.requiredFeatures = required_device_features.data();
        }

        // Enable Dawn's `skip_validation` + `allow_unsafe_apis` toggles on iOS
        // Simulator only. The Sim's Metal SoftwareRenderer advertises
        // IndirectFirstInstance but Dawn's spec validator still rejects
        // Skia/Graphite's per-frame instanced draws every frame; the rejected
        // CommandBuffer poisons the queue and the visible CAMetalLayer never
        // gets painted. The toggle bypasses the spec validator so the actual
        // Metal draw runs. Production iPad keeps validation on because Apple
        // GPU honors the feature natively.
        std::vector<const char*> enabled_toggles;
        wgpu::DawnTogglesDescriptor toggles_desc{};
        bool needs_unsafe_apis = false;
#if defined(TARGET_OS_SIMULATOR) && TARGET_OS_SIMULATOR
        enabled_toggles.push_back("skip_validation");
        needs_unsafe_apis = true;
        detail::log_info("GpuSurface: iOS Sim — enabling skip_validation + allow_unsafe_apis Dawn toggles");
#endif
        // TimestampQuery is only half the story: Skia Graphite records GPU
        // elapsed time with writeTimestamp, and Dawn gates writeTimestamp
        // behind allow_unsafe_apis on every backend. Requesting the FEATURE
        // without the TOGGLE makes Dawn reject the timestamp write — and, with
        // it, the entire command buffer — on EVERY frame. Nothing is ever
        // presented, so the editor stays black while rendering itself looks
        // healthy: offscreen readback still shows a correct frame, which is
        // exactly how this hid behind a "first-frame readback" probe that
        // appeared to fix it.
        //
        // Observed on the D3D12 adapter an x64 plug-in gets when hosted under
        // Windows-on-ARM emulation, whose uncaptured-error callback repeats:
        //   "writeTimestamp requires enabling toggle allow_unsafe_apis"
        //
        // Same failure shape as the iOS Simulator case above — an advertised
        // feature that Dawn's validator then refuses to let Skia use.
        if (timestamp_query_requested) needs_unsafe_apis = true;
        if (needs_unsafe_apis) enabled_toggles.push_back("allow_unsafe_apis");

        // Dawn quantizes timestamp-query results to 65536 ns unless this
        // toggle is disabled, which leaves the GPU render-time metric with
        // about four distinct values and an upward bias. See
        // gpu_render_time.hpp for the full contract.
        std::vector<const char*> disabled_toggles =
            gpu_surface_disabled_toggles(timestamp_query_requested);

        // Dawn's shader parse and WGSL-to-MSL translation results go to one
        // process-wide store, so a device created for a later editor (or a
        // later process, through the store's directory) skips them.
        // The C struct: Dawn's C++ callback helper has no converter for these
        // two callback types.
        WGPUDawnCacheDeviceDescriptor cache_desc = WGPU_DAWN_CACHE_DEVICE_DESCRIPTOR_INIT;
        const auto* cache_chain = reinterpret_cast<const wgpu::ChainedStruct*>(&cache_desc.chain);
        const bool use_blob_cache = dawn_blob_cache_enabled();
        std::string cache_namespace;
        if (use_blob_cache) {
            cache_namespace = detail::dawn_cache_namespace(dawn_cache_identity(adapter_));
            auto* scope = detail::DawnBlobCache::process().scope(cache_namespace);
            cache_desc.isolationKey = {cache_namespace.data(), cache_namespace.size()};
            cache_desc.dawnLoadCacheDataCallbackInfo.callback =
                [](size_t key_size, const uint8_t* key, size_t value_size, uint8_t* value,
                   void* userdata1, void*) -> size_t {
                    return static_cast<detail::DawnBlobCache::Scope*>(userdata1)->load(
                        key, key_size, value, value_size);
                };
            cache_desc.dawnLoadCacheDataCallbackInfo.userdata1 = scope;
            cache_desc.dawnStoreCacheDataCallbackInfo.callback =
                [](size_t key_size, const uint8_t* key, size_t value_size, const uint8_t* value,
                   void* userdata1, void*) {
                    static_cast<detail::DawnBlobCache::Scope*>(userdata1)->store(
                        key, key_size, value, value_size);
                };
            cache_desc.dawnStoreCacheDataCallbackInfo.userdata1 = scope;
            device_desc.nextInChain = cache_chain;
        }
        if (!enabled_toggles.empty() || !disabled_toggles.empty()) {
            toggles_desc.enabledToggleCount = enabled_toggles.size();
            toggles_desc.enabledToggles = enabled_toggles.data();
            toggles_desc.disabledToggleCount = disabled_toggles.size();
            toggles_desc.disabledToggles = disabled_toggles.data();
            if (use_blob_cache) toggles_desc.nextInChain = cache_chain;
            device_desc.nextInChain = &toggles_desc;
        }

#if GPU_RUNTIME_SKIA_MILESTONE >= 160
        // Dawn retires the uncaptured-error callback before releasing the loss closure.
        device_desc.SetDeviceLostCallback(
            wgpu::CallbackMode::AllowSpontaneous,
            [signals = signals_](const wgpu::Device&, wgpu::DeviceLostReason reason,
                                 wgpu::StringView) {
                if (reason != wgpu::DeviceLostReason::Destroyed &&
                    reason != wgpu::DeviceLostReason::CallbackCancelled &&
                    reason != wgpu::DeviceLostReason::FailedCreation)
                    signals->lost.store(true, std::memory_order_release);
            });
#endif
        device_desc.SetUncapturedErrorCallback(
#if GPU_RUNTIME_SKIA_MILESTONE >= 160
            [](const wgpu::Device&, wgpu::ErrorType type, wgpu::StringView message,
               DeviceSignals* signals) {
                if (type == wgpu::ErrorType::OutOfMemory) {
                    signals->oom.store(true, std::memory_order_release);
                    return;
                }
#else
            [](const wgpu::Device&, wgpu::ErrorType type, wgpu::StringView message) {
#endif
                std::string msg(message.data, message.length);
                // These two are benign ONLY on the iOS Simulator, where Skia
                // Graphite's firstInstance>0 instanced draws validate as a
                // warning but the underlying Metal draw still runs. Everywhere
                // else a rejected command buffer means the frame was DROPPED,
                // and silencing it hides a permanently black editor behind a
                // clean log — so the filter is scoped to the Simulator rather
                // than applied globally.
#if defined(TARGET_OS_SIMULATOR) && TARGET_OS_SIMULATOR
                if (msg.find("First instance") != std::string::npos &&
                    msg.find("must be zero") != std::string::npos) {
                    return;
                }
                if (msg.find("Invalid CommandBuffer") != std::string::npos) {
                    return;
                }
#endif
#if GPU_RUNTIME_SKIA_MILESTONE >= 160
                signals->errors.report("GpuSurface", type, msg);
#else
                detail::log_error("GpuSurface: WebGPU error ({}): {}",
                    static_cast<int>(type), msg);
                emit_gpu_diagnostic(GpuDiagnosticSeverity::error, "dawn.uncaptured_error", msg);
#endif
            }
#if GPU_RUNTIME_SKIA_MILESTONE >= 160
            // Dawn retires the error callback before running the loss callback,
            // which keeps this callback's state alive across device teardown.
            , signals_.get()
#endif
        );

        adapter_.RequestDevice(
            &device_desc,
            wgpu::CallbackMode::AllowProcessEvents,
            [this](wgpu::RequestDeviceStatus status, wgpu::Device result, wgpu::StringView) {
                if (status == wgpu::RequestDeviceStatus::Success) {
                    device_ = std::move(result);
                }
            });
        instance_.ProcessEvents();

        if (!device_) {
            detail::log_error("GpuSurface: failed to create GPU device");
            return false;
        }

        queue_ = device_.GetQueue();
        timings_.device_ms = elapsed_ms(stage_start);

        // Configure the surface for presentation
        if (surface_) {
            stage_start = std::chrono::steady_clock::now();
            configure_surface(config);
            surface_ms += elapsed_ms(stage_start);
        }
        timings_.surface_ms = surface_ms;

        initialized_ = true;
        detail::log_info("GpuSurface: Dawn initialized (surface: {})",
            surface_ ? "presentable" : "offscreen-only");

        // Log the Dawn backend type that actually came up. Tests / CI scrape
        // this line to assert `backend_type=Metal` on Apple platforms; a
        // missing or unexpected backend means GPU init silently fell back to a
        // different adapter (Null, OpenGL emulation, etc.) and the editor is
        // rendering through CPU. The adapter info is queried after device
        // creation so the result reflects the real selection.
        if (adapter_) {
            wgpu::AdapterInfo dawn_info{};
            adapter_.GetInfo(&dawn_info);
            detail::log_info("GpuSurface: backend_type={}",
                dawn_backend_type_name(dawn_info.backendType));
        } else {
            detail::log_warn(
                "GpuSurface: backend_type=unknown (adapter unset after init)");
        }
        // The adapter identity a remote support read needs: which GPU, which
        // driver, and whether this is real hardware or the Null backend.
        detail::log_info("{}", format_gpu_adapter_line(adapter_info()));
        return true;
    }

#if GPU_RUNTIME_SKIA_MILESTONE >= 160
    bool has_oom() const {
        return signals_ && signals_->oom.load(std::memory_order_acquire);
    }

    bool consume_oom() {
        return signals_ && signals_->oom.exchange(false, std::memory_order_acq_rel);
    }

    std::uint64_t rejected() const {
        return signals_ ? signals_->errors.rejected() : 0;
    }

    bool device_lost() const {
        return recovery_pending_ ||
               (signals_ && signals_->lost.load(std::memory_order_acquire));
    }

    void discard_frame() {
        current_texture_ = nullptr;
        if (surface_ && surface_configured_) {
            // Dawn keeps its own reference to an unpresented drawable.
            surface_.Unconfigure();
            surface_configured_ = false;
            swapchain_.invalidate();
        }
    }

    bool recover_device() {
        const auto now = std::chrono::steady_clock::now();
        if (now < recovery_after_) return false;
        recovery_after_ = now + std::chrono::milliseconds(250);
        auto config = recovery_config_;
        release_device();
        if (!initialize(config) || (config.native_surface_handle && !surface_)) {
            recovery_pending_ = true;
            return false;
        }
        recovery_pending_ = false;
        return !device_lost();
    }
#endif

    StartupTimings startup_timings() const override { return timings_; }

    // Only records the size. Live resize delivers several events per frame,
    // and configuring here rebuilt the swapchain for each of them although
    // only the last size is ever presented; begin_frame() configures once.
    void resize(uint32_t width, uint32_t height) override {
        swapchain_.request(width, height);
#if GPU_RUNTIME_SKIA_MILESTONE >= 160
        recovery_config_.width = width;
        recovery_config_.height = height;
#endif
    }

    bool begin_frame() override {
#if GPU_RUNTIME_SKIA_MILESTONE >= 160
        if (instance_) instance_.ProcessEvents();
        // Let the renderer release its Graphite objects before replacing Dawn.
        if (device_lost()) return true;
#endif
        if (!initialized_) return false;

        if (surface_) {
            // A minimised or collapsed window has nothing to present, and
            // Configure rejects a zero dimension. Keep the swapchain at its
            // last size until the window has an area again.
            if (!swapchain_.presentable()) {
                return failed_acquire();
            }
            // One size check guards every acquire: it configures for a pending
            // resize, and once more when the texture comes back
            // SuccessSuboptimal. That status means the swapchain still yields
            // a usable texture but no longer optimally matches the surface: the
            // window was resized before the host reported it (e.g. a DAW
            // dragged the editor container ahead of WM_SIZE) or the DPI/format
            // changed under us. Re-acquire EXACTLY ONCE. If it is still merely
            // suboptimal we render with this texture for the frame rather than
            // dropping it — we must never loop, or a surface that stays
            // suboptimal (a format Dawn can only approximate) would spin
            // begin_frame() forever.
            bool configured = false;
            wgpu::SurfaceTexture surface_texture;
            for (int attempt = 0;; ++attempt) {
                if (swapchain_.needs_configure()) {
                    configure_swapchain();
                    configured = true;
                }
                surface_.GetCurrentTexture(&surface_texture);
                if (attempt > 0 || surface_texture.status !=
                                       wgpu::SurfaceGetCurrentTextureStatus::SuccessSuboptimal)
                    break;
                // Release the stale texture's ref before re-acquiring. Dawn's
                // C++ GetCurrentTexture reinterpret-casts to the C struct and
                // overwrites the .texture handle in place (bypassing C++
                // move-assignment), so a second acquire into the same struct
                // would otherwise leak the first texture's reference each frame.
                surface_texture.texture = nullptr;
                swapchain_.invalidate();
            }

            if ((surface_texture.status != wgpu::SurfaceGetCurrentTextureStatus::SuccessOptimal &&
                 surface_texture.status != wgpu::SurfaceGetCurrentTextureStatus::SuccessSuboptimal) ||
                !surface_texture.texture) {
                return failed_acquire();
            }

            current_texture_ = std::move(surface_texture.texture);
            swapchain_.note_frame(configured);
            return true;
        }

        // Offscreen has no swapchain to configure; the size is applied as is.
        const bool resized = swapchain_.needs_configure();
        if (resized)
            swapchain_.mark_configured();
        swapchain_.note_frame(resized);
        return true;  // offscreen always ready
    }

    bool failed_acquire() {
        current_texture_ = nullptr;
#if GPU_RUNTIME_SKIA_MILESTONE >= 160
        instance_.ProcessEvents();
        // Let Graphite handle pressure even when Dawn could not get a drawable.
        return device_lost() || has_oom();
#else
        return false;
#endif
    }

#if GPU_RUNTIME_SKIA_MILESTONE >= 160
    bool present_frame(bool ready) {
        const detail::TraceScope present_scope("gpu", "gpu_present");
        if (instance_) instance_.ProcessEvents();
        if (!ready || device_lost() || has_oom()) {
            discard_frame();
            return false;
        }
        if (!surface_) return true;
        if (!current_texture_) return false;
        const auto status = surface_.Present();
        current_texture_ = nullptr;
        instance_.ProcessEvents();
        if (status == wgpu::Status::Success && !device_lost() && !has_oom()) return true;
        discard_frame();
        return false;
    }
#endif

    void end_frame() override {
#if GPU_RUNTIME_SKIA_MILESTONE >= 160
        present_frame(true);
#else
        // Present the acquired surface texture — the GPU-present stage of the
        // frame pipeline.
        const detail::TraceScope present_scope("gpu", "gpu_present");
        if (surface_ && current_texture_) {
            surface_.Present();
            current_texture_ = nullptr;  // texture invalid after present
        }
        if (instance_) {
            instance_.ProcessEvents();
        }
#endif
    }

    bool is_initialized() const override { return initialized_; }
    bool has_surface() const override { return surface_ != nullptr; }
    uint32_t width() const override {
        return swapchain_.width();
    }
    uint32_t height() const override {
        return swapchain_.height();
    }
    SwapchainStats swapchain_stats() const override {
        SwapchainStats stats = swapchain_stats_;
        stats.settled = swapchain_.settled();
        return stats;
    }

    // Dawn handle accessors — SkiaSurface casts these back to Dawn C++ types
    void* dawn_device_handle() const override {
        return const_cast<wgpu::Device*>(&device_);
    }
    void* dawn_queue_handle() const override {
        return const_cast<wgpu::Queue*>(&queue_);
    }
    void* dawn_instance_handle() const override {
        return const_cast<wgpu::Instance*>(&instance_);
    }
    void* current_texture_handle() const override {
        return const_cast<wgpu::Texture*>(&current_texture_);
    }

    AdapterInfo adapter_info() const override {
        AdapterInfo info{};
        info.available = initialized_ && (device_ != nullptr);
        info.native_bridge = info.available;
        info.backend = "Dawn/WebGPU";
        info.preferred_canvas_format = dawn_texture_format_name(preferred_format_);

        if (!adapter_) {
            return info;
        }

        wgpu::AdapterInfo dawn_info{};
        adapter_.GetInfo(&dawn_info);
        info.adapter_type = dawn_adapter_type(dawn_info.adapterType);
        info.null_backend = dawn_info.backendType == wgpu::BackendType::Null;
        info.backend_type = dawn_backend_type_name(dawn_info.backendType);
        const auto architecture = dawn_string_view_to_string(dawn_info.architecture);
        info.architecture = architecture.empty() ? info.backend_type : architecture;
        // Report the driver's own identity. Android's Vulkan driver blocklist
        // matches on these strings, so a synthesized placeholder would make
        // every entry in it unmatchable. Each field falls back to a generic
        // label when the adapter leaves it empty.
        const auto device = dawn_string_view_to_string(dawn_info.device);
        const auto description = dawn_string_view_to_string(dawn_info.description);
        const auto vendor = dawn_string_view_to_string(dawn_info.vendor);
        info.name = device.empty() ? "Native Dawn Adapter (" + info.backend_type + ")" : device;
        info.description = description.empty() ? info.name : description;
        info.vendor = vendor.empty() ? "Dawn" : vendor;
        return info;
    }

  private:
    // Configure the surface's swapchain at the requested size using the format
    // and present mode chosen in configure_surface(). The initial configure,
    // a pending resize and the suboptimal recovery all go through this one
    // definition of the SurfaceConfiguration.
    void configure_swapchain() {
        if (!surface_ || !device_ || !swapchain_.presentable())
            return;
        const auto start = std::chrono::steady_clock::now();
        wgpu::SurfaceConfiguration surface_config{};
        surface_config.device = device_;
        surface_config.format = preferred_format_;
        surface_config.width = swapchain_.width();
        surface_config.height = swapchain_.height();
        surface_config.presentMode = preferred_mode_;
        surface_config.usage =
            wgpu::TextureUsage::RenderAttachment | wgpu::TextureUsage::TextureBinding;
        surface_.Configure(&surface_config);
        surface_configured_ = true;
        swapchain_.mark_configured();
        ++swapchain_stats_.configure_count;
        swapchain_stats_.configure_ms += elapsed_ms(start);
    }

    // ── Texture lifetime contract ──────────────────────────────────────
    //
    // The current surface texture acquired in begin_frame() is per-frame only.
    // It MUST remain alive through:
    //   1. SkiaSurface::begin_frame() — wraps it as a Graphite BackendTexture
    //   2. Skia drawing commands recorded into it
    //   3. SkiaSurface::end_frame() — context->submit() flushes work to the GPU
    //   4. GpuSurface::end_frame() — surface_.Present() presents to screen
    //
    // After present, current_texture_ is set to nullptr. It must NOT be:
    //   - cached across frames
    //   - used after end_frame()
    //   - stored in any long-lived data structure
    //
    // Skia's WrapBackendTexture retains the WGPUTexture for the duration
    // of the SkSurface, and the per-frame SkSurface (frame_surface_) is
    // released in SkiaSurface::end_frame() before present.

    void create_native_surface(void* native_handle) {
#ifdef __APPLE__
        // macOS/iOS: CAMetalLayer* → Metal surface via Dawn
        wgpu::SurfaceDescriptor surface_desc{};
        wgpu::SurfaceSourceMetalLayer metal_source{};
        metal_source.layer = native_handle;
        surface_desc.nextInChain = &metal_source;

        surface_ = instance_.CreateSurface(&surface_desc);
        if (surface_) {
            detail::log_info("GpuSurface: created Metal surface from CAMetalLayer");
        } else {
            detail::log_warn("GpuSurface: failed to create Metal surface");
        }
#elif defined(_WIN32)
        // Windows: HWND → D3D12/Vulkan surface via Dawn
        wgpu::SurfaceDescriptor surface_desc{};
        wgpu::SurfaceSourceWindowsHWND hwnd_source{};
        hwnd_source.hinstance = GetModuleHandleW(nullptr);
        hwnd_source.hwnd = native_handle;  // caller passes HWND as void*
        surface_desc.nextInChain = &hwnd_source;

        surface_ = instance_.CreateSurface(&surface_desc);
        if (surface_) {
            detail::log_info("GpuSurface: created D3D12 surface from HWND");
        } else {
            detail::log_warn("GpuSurface: failed to create Windows surface");
        }
#elif defined(__ANDROID__)
        // Android: ANativeWindow* → Vulkan surface via Dawn
        wgpu::SurfaceDescriptor surface_desc{};
        wgpu::SurfaceSourceAndroidNativeWindow android_source{};
        android_source.window = native_handle;  // caller passes ANativeWindow* as void*
        surface_desc.nextInChain = &android_source;

        surface_ = instance_.CreateSurface(&surface_desc);
        if (surface_) {
            detail::log_info("GpuSurface: created Vulkan surface from ANativeWindow");
        } else {
            detail::log_warn("GpuSurface: failed to create Android Vulkan surface");
        }
#elif defined(__linux__)
        // Linux: native_handle is a pointer to a GpuSurface::X11NativeHandle
        // (Display* + Window). A bare Window id is not enough — Dawn's Xlib
        // surface source needs both. Wayland is not wired yet.
        if (auto* x11 = static_cast<X11NativeHandle*>(native_handle);
            x11 && x11->display && x11->window) {
            wgpu::SurfaceDescriptor surface_desc{};
            wgpu::SurfaceSourceXlibWindow xlib_source{};
            xlib_source.display = x11->display;
            xlib_source.window = static_cast<uint64_t>(x11->window);
            surface_desc.nextInChain = &xlib_source;

            surface_ = instance_.CreateSurface(&surface_desc);
            if (surface_) {
                detail::log_info("GpuSurface: created Vulkan surface from X11 window");
            } else {
                detail::log_warn("GpuSurface: failed to create X11 surface");
            }
        } else {
            detail::log_warn("GpuSurface: Linux surface needs an X11NativeHandle "
                              "(Display* + Window); got null/incomplete handle");
        }
#else
        (void)native_handle;
#endif
    }

    void configure_surface(const Config& config) {
        // Query surface capabilities — do not assume format or present mode
        wgpu::SurfaceCapabilities caps;
        surface_.GetCapabilities(adapter_, &caps);

        // Select preferred format (BGRA8Unorm if available, else first supported)
        preferred_format_ = wgpu::TextureFormat::BGRA8Unorm;
        if (caps.formatCount > 0) {
            preferred_format_ = caps.formats[0]; // first is preferred
            for (size_t i = 0; i < caps.formatCount; ++i) {
                if (caps.formats[i] == wgpu::TextureFormat::BGRA8Unorm) {
                    preferred_format_ = wgpu::TextureFormat::BGRA8Unorm;
                    break;
                }
            }
        }

        // Select the present mode.
        //
        // vsync=true wants Fifo (block until the next refresh). vsync=false is
        // asking NOT to block — which matters for an embedded plug-in editor
        // that renders synchronously on the host's UI thread, where a blocking
        // acquire stalls the message pump that delivers further input.
        //
        // Order matters when the request cannot be honoured exactly. Mailbox is
        // preferred over Immediate for the non-blocking case: both return a
        // texture without waiting, but Mailbox does not tear. Falling back to
        // caps.presentModes[0] is the LAST resort, because on this adapter that
        // first entry is Fifo — i.e. the naive fallback silently reinstates the
        // very blocking the caller asked to avoid.
        const std::array<wgpu::PresentMode, 3> wanted =
            config.vsync
                ? std::array<wgpu::PresentMode, 3>{wgpu::PresentMode::Fifo,
                                                   wgpu::PresentMode::Mailbox,
                                                   wgpu::PresentMode::Immediate}
                : std::array<wgpu::PresentMode, 3>{wgpu::PresentMode::Mailbox,
                                                   wgpu::PresentMode::Immediate,
                                                   wgpu::PresentMode::Fifo};
        wgpu::PresentMode preferred_mode = wanted[0];
        bool mode_found = false;
        for (auto want : wanted) {
            for (size_t i = 0; i < caps.presentModeCount && !mode_found; ++i) {
                if (caps.presentModes[i] == want) {
                    preferred_mode = want;
                    mode_found = true;
                }
            }
            if (mode_found) break;
        }
        if (!mode_found && caps.presentModeCount > 0) {
            preferred_mode = caps.presentModes[0];
        }
        preferred_mode_ = preferred_mode;
        detail::log_info("GpuSurface: present mode {} (vsync requested: {})",
                          dawn_present_mode_name(preferred_mode), config.vsync);

        // A zero-sized initial config leaves the swapchain unconfigured; the
        // first begin_frame() at a non-zero size configures it.
        configure_swapchain();

        detail::log_info("GpuSurface: configured surface (format: {}, mode: {})",
            static_cast<int>(preferred_format_), static_cast<int>(preferred_mode));
    }

#if GPU_RUNTIME_SKIA_MILESTONE >= 160
    struct DeviceSignals {
        std::atomic<bool> oom{false};
        std::atomic<bool> lost{false};
        detail::DawnErrors errors;
    };

    std::shared_ptr<DeviceSignals> signals_;
    Config recovery_config_{};
#if defined(__linux__) && !defined(__ANDROID__)
    X11NativeHandle recovery_x11_{};
#endif
    bool recovery_pending_ = false;
    std::chrono::steady_clock::time_point recovery_after_{};
#endif

    // Native instance must outlive all adapters/devices created from it
    std::unique_ptr<dawn::native::Instance> native_instance_;
    wgpu::Instance instance_;
    wgpu::Adapter adapter_;
    wgpu::Device device_;
    wgpu::Queue queue_;
    wgpu::Surface surface_;
    wgpu::Texture current_texture_;
    bool surface_configured_ = false;

    wgpu::TextureFormat preferred_format_ = wgpu::TextureFormat::BGRA8Unorm;
    wgpu::PresentMode preferred_mode_ = wgpu::PresentMode::Fifo;
    SwapchainResizeState swapchain_;
    SwapchainStats swapchain_stats_{};
    bool initialized_ = false;
    StartupTimings timings_{};
};

DawnGpuSurface::~DawnGpuSurface() {
    if (device_ && dawn_blob_cache_enabled()) {
        const auto s = detail::DawnBlobCache::process().stats();
        detail::log_info("GpuSurface: dawn blob cache memory_hits={} disk_hits={} misses={} stores={} disk_writes={} rejected={} memory_bytes={}",
            s.memory_hits, s.disk_hits, s.misses, s.stores, s.disk_writes, s.rejected_files, s.memory_bytes);
    }
    // Order matters. On this thread, which for a plug-in editor is the
    // host's main thread:
    //   1. the current texture goes;
    //   2. the surface is unconfigured, which drops the swapchain and with
    //      it every reference to the CAMetalLayer and its drawables, so no
    //      layer or drawable is released off this thread;
    //   3. the surface goes.
    // The caller has already destroyed whatever recorded on the device (a
    // Skia Graphite context borrows it and is destroyed before this
    // surface). What remains, the queue, device, adapter and instance, is
    // then released on the device-release queue: the device's destructor
    // joins Dawn's worker threads, which took about 100 ms per editor close
    // on the main thread. Nothing else holds these objects after the
    // handoff, so the background release is the last use of the device.
    release_device();
}

#if GPU_RUNTIME_SKIA_MILESTONE >= 160
namespace detail {

bool take_dawn_surface_oom(GpuSurface& surface) {
    auto* dawn = dynamic_cast<DawnGpuSurface*>(&surface);
    return dawn && dawn->consume_oom();
}

std::uint64_t dawn_surface_rejected(const GpuSurface& surface) {
    const auto* dawn = dynamic_cast<const DawnGpuSurface*>(&surface);
    return dawn ? dawn->rejected() : 0;
}

bool dawn_surface_device_lost(const GpuSurface& surface) {
    const auto* dawn = dynamic_cast<const DawnGpuSurface*>(&surface);
    return dawn && dawn->device_lost();
}

void discard_dawn_surface_frame(GpuSurface& surface) {
    if (auto* dawn = dynamic_cast<DawnGpuSurface*>(&surface)) dawn->discard_frame();
}

bool recreate_dawn_surface_device(GpuSurface& surface) {
    auto* dawn = dynamic_cast<DawnGpuSurface*>(&surface);
    return dawn && dawn->recover_device();
}

bool present_dawn_surface_frame(GpuSurface& surface, bool ready) {
    if (auto* dawn = dynamic_cast<DawnGpuSurface*>(&surface)) return dawn->present_frame(ready);
    if (ready) surface.end_frame();
    else discard_dawn_surface_frame(surface);
    return ready;
}

} // namespace detail
#endif

std::unique_ptr<GpuSurface> GpuSurface::create_dawn() {
    return std::make_unique<DawnGpuSurface>();
}

} // namespace gpu_runtime

#elif defined(GPU_RUNTIME_HAS_WGPU_NATIVE)
// Fallback: wgpu-native C API (offscreen only, no Skia integration)

#include <webgpu/webgpu.h>
#include "detail/log.hpp"
#include <cstring>

namespace gpu_runtime {

namespace {

std::string wgpu_backend_type_name(WGPUBackendType type) {
    switch (type) {
        case WGPUBackendType_Metal: return "Metal";
        case WGPUBackendType_D3D12: return "D3D12";
        case WGPUBackendType_Vulkan: return "Vulkan";
        case WGPUBackendType_OpenGL: return "OpenGL";
        case WGPUBackendType_OpenGLES: return "OpenGLES";
        case WGPUBackendType_Null: return "Null";
        case WGPUBackendType_WebGPU: return "WebGPU";
        default: return "Unknown";
    }
}

GpuSurface::AdapterType wgpu_adapter_type(WGPUAdapterType type) {
    switch (type) {
        case WGPUAdapterType_IntegratedGPU:
            return GpuSurface::AdapterType::integrated_gpu;
        case WGPUAdapterType_DiscreteGPU:
            return GpuSurface::AdapterType::discrete_gpu;
        case WGPUAdapterType_CPU:
            return GpuSurface::AdapterType::cpu;
        default:
            return GpuSurface::AdapterType::unknown;
    }
}

std::string wgpu_string_view_to_string(WGPUStringView view) {
    if (view.data == nullptr || view.length == 0) {
        return {};
    }
    return std::string(view.data, view.length);
}

} // namespace

class WgpuGpuSurface : public GpuSurface {
public:
    ~WgpuGpuSurface() override {
        if (device_) wgpuDeviceRelease(device_);
        if (adapter_) wgpuAdapterRelease(adapter_);
        if (instance_) wgpuInstanceRelease(instance_);
    }

    bool initialize(const Config& config) override {
        width_ = config.width;
        height_ = config.height;

        WGPUInstanceDescriptor instance_desc{};
        instance_ = wgpuCreateInstance(&instance_desc);
        if (!instance_) return false;

        WGPURequestAdapterOptions adapter_opts{};
        adapter_opts.powerPreference = WGPUPowerPreference_HighPerformance;
        adapter_opts.forceFallbackAdapter = config.force_fallback_adapter;
        switch (config.backend_preference) {
        case GpuSurface::AdapterBackendPreference::null_backend:
            adapter_opts.backendType = WGPUBackendType_Null;
            break;
        case GpuSurface::AdapterBackendPreference::vulkan:
            adapter_opts.backendType = WGPUBackendType_Vulkan;
            break;
        case GpuSurface::AdapterBackendPreference::d3d12:
            adapter_opts.backendType = WGPUBackendType_D3D12;
            break;
        case GpuSurface::AdapterBackendPreference::default_backend:
            adapter_opts.backendType = WGPUBackendType_Undefined;
            break;
        }
        if (config.backend_preference == GpuSurface::AdapterBackendPreference::vulkan ||
            config.backend_preference == GpuSurface::AdapterBackendPreference::d3d12) {
            adapter_opts.forceFallbackAdapter = false;
        }

        WGPURequestAdapterCallbackInfo adapter_cb{};
        adapter_cb.mode = WGPUCallbackMode_AllowSpontaneous;
        adapter_cb.callback = [](WGPURequestAdapterStatus status, WGPUAdapter adapter,
                                 WGPUStringView, void* ud1, void*) {
            if (status == WGPURequestAdapterStatus_Success)
                static_cast<WgpuGpuSurface*>(ud1)->adapter_ = adapter;
        };
        adapter_cb.userdata1 = this;
        wgpuInstanceRequestAdapter(instance_, &adapter_opts, adapter_cb);
        wgpuInstanceProcessEvents(instance_);
        if (!adapter_) return false;

        WGPUDeviceDescriptor device_desc{};
        WGPURequestDeviceCallbackInfo device_cb{};
        device_cb.mode = WGPUCallbackMode_AllowSpontaneous;
        device_cb.callback = [](WGPURequestDeviceStatus status, WGPUDevice device,
                                WGPUStringView, void* ud1, void*) {
            if (status == WGPURequestDeviceStatus_Success)
                static_cast<WgpuGpuSurface*>(ud1)->device_ = device;
        };
        device_cb.userdata1 = this;
        wgpuAdapterRequestDevice(adapter_, &device_desc, device_cb);
        wgpuInstanceProcessEvents(instance_);
        if (!device_) return false;

        initialized_ = true;
        detail::log_info("{}", format_gpu_adapter_line(adapter_info()));
        return true;
    }

    void resize(uint32_t w, uint32_t h) override { width_ = w; height_ = h; }
    bool begin_frame() override { return initialized_; }
    void end_frame() override { if (instance_) wgpuInstanceProcessEvents(instance_); }
    bool is_initialized() const override { return initialized_; }
    bool has_surface() const override { return false; }
    uint32_t width() const override { return width_; }
    uint32_t height() const override { return height_; }
    void* dawn_device_handle() const override { return nullptr; }
    void* dawn_queue_handle() const override { return nullptr; }
    void* dawn_instance_handle() const override { return nullptr; }
    void* current_texture_handle() const override { return nullptr; }
    AdapterInfo adapter_info() const override {
        AdapterInfo info{};
        info.available = initialized_ && device_ != nullptr;
        info.native_bridge = info.available;
        info.backend = "WebGPU";
        info.backend_type = info.available ? "wgpu-native" : "Unknown";
        info.name = info.available ? "Native WebGPU Adapter" : "Mock Dawn Adapter";
        info.vendor = info.available ? "wgpu-native" : "gpu-runtime";
        info.architecture = info.backend_type;
        info.description = info.name;
        if (adapter_) {
            WGPUAdapterInfo adapter_info{};
            if (wgpuAdapterGetInfo(adapter_, &adapter_info) == WGPUStatus_Success) {
                info.adapter_type = wgpu_adapter_type(adapter_info.adapterType);
                info.null_backend = adapter_info.backendType == WGPUBackendType_Null;
                info.backend_type = wgpu_backend_type_name(adapter_info.backendType);
                info.architecture = info.backend_type;
                const auto device = wgpu_string_view_to_string(adapter_info.device);
                const auto description =
                    wgpu_string_view_to_string(adapter_info.description);
                const auto vendor = wgpu_string_view_to_string(adapter_info.vendor);
                info.name = device.empty()
                    ? "Native WebGPU Adapter (" + info.backend_type + ")"
                    : device;
                info.description = description.empty()
                    ? info.name
                    : description;
                info.vendor = vendor.empty() ? "wgpu-native" : vendor;
                wgpuAdapterInfoFreeMembers(adapter_info);
            }
        }
        return info;
    }

private:
    WGPUInstance instance_ = nullptr;
    WGPUAdapter adapter_ = nullptr;
    WGPUDevice device_ = nullptr;
    uint32_t width_ = 0, height_ = 0;
    bool initialized_ = false;
};

std::unique_ptr<GpuSurface> GpuSurface::create_dawn() {
    return std::make_unique<WgpuGpuSurface>();
}

} // namespace gpu_runtime

#else // No GPU

namespace gpu_runtime {
std::unique_ptr<GpuSurface> GpuSurface::create_dawn() { return nullptr; }
} // namespace gpu_runtime

#endif
