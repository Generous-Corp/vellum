#include "framework_test.hpp"

#include <vellum/render/gpu_diagnostics.hpp>
#include <vellum/runtime/trace.hpp>

#include <array>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#ifdef VELLUM_HAS_SKIA
#include <vellum/runtime/log.hpp>

#include "include/private/SkLog.h"
#include "include/utils/SkLogHandler.h"
#endif

using namespace vellum::render;

FRAMEWORK_TEST(emission) {
    const auto before = gpu_diagnostics_stats();
    std::array<char, kGpuDiagnosticMessageLimit + 1> message;
    message.fill('x');

    emit_gpu_diagnostic(GpuDiagnosticSeverity::info, "test", {});
    emit_gpu_diagnostic(GpuDiagnosticSeverity::warning, "test",
                        std::string_view(message.data(), kGpuDiagnosticMessageLimit));
    auto stats = gpu_diagnostics_stats();
    CHECK(stats.emitted == before.emitted + 2);
    CHECK(stats.truncated == before.truncated);

    emit_gpu_diagnostic(GpuDiagnosticSeverity::error, nullptr,
                        std::string_view(message.data(), message.size()));
    stats = gpu_diagnostics_stats();
    CHECK(stats.emitted == before.emitted + 3);
    CHECK(stats.truncated == before.truncated + 1);
    CHECK(stats.traced == before.traced + (vellum::runtime::kTracingEnabled ? 3 : 0));
}

#ifndef VELLUM_HAS_SKIA
FRAMEWORK_TEST(unavailable) {
    CHECK(!skia_log_bridge_available());
    CHECK(skia_log_bridge_enabled());
    CHECK(skia_log_bridge_state().status == SkiaLogBridgeStatus::not_attempted);
    CHECK(install_skia_log_bridge_if_enabled() == SkiaLogBridgeStatus::unavailable_no_skia);
    CHECK(skia_log_bridge_state().status == SkiaLogBridgeStatus::unavailable_no_skia);
    CHECK(skia_log_bridge_state().records_forwarded == 0);
}
#else
FRAMEWORK_TEST(disabled) {
    CHECK(skia_log_bridge_available());
    CHECK(!skia_log_bridge_enabled());
    CHECK(install_skia_log_bridge_if_enabled() == SkiaLogBridgeStatus::declined_not_enabled);
    CHECK(skia_log_bridge_state().status == SkiaLogBridgeStatus::declined_not_enabled);
    CHECK(SkLogHandler::GetInstance() == nullptr);
    CHECK(skia_log_bridge_state().records_forwarded == 0);
}

FRAMEWORK_TEST(enabled) {
    using vellum::runtime::LogLevel;

    CHECK(skia_log_bridge_available());
    CHECK(skia_log_bridge_enabled());
    CHECK(skia_log_bridge_state().status == SkiaLogBridgeStatus::not_attempted);
    CHECK(install_skia_log_bridge_if_enabled() == SkiaLogBridgeStatus::installed);
    const auto handler = SkLogHandler::GetInstance();
    CHECK(handler != nullptr);
    CHECK(install_skia_log_bridge_if_enabled() == SkiaLogBridgeStatus::installed);
    CHECK(SkLogHandler::GetInstance().get() == handler.get());

    const std::string long_message(kGpuDiagnosticMessageLimit + 1, 'x');
    std::vector<std::pair<LogLevel, std::string>> logs;
    const auto collect_log = [&](LogLevel level, std::string_view, std::string_view message) {
        logs.emplace_back(level, message);
    };
    vellum::runtime::set_log_sink(collect_log);
    const auto before = gpu_diagnostics_stats();
    SkLog(SkLogPriority::kWarning, "warning %d\r\n", 7);
    SkLog(SkLogPriority::kInfo, "%s", long_message.c_str());
    for (std::uint64_t i = 2; i <= kSkiaLogTextLimit; ++i)
        SkLog(SkLogPriority::kInfo, "record");
    vellum::runtime::set_log_sink({});

    const auto bridge = skia_log_bridge_state();
    CHECK(bridge.status == SkiaLogBridgeStatus::installed);
    CHECK(bridge.records_forwarded == kSkiaLogTextLimit + 1);
    CHECK(bridge.text_logged == kSkiaLogTextLimit);
    CHECK(bridge.text_suppressed == 1);
    CHECK(gpu_diagnostics_stats().emitted == before.emitted + kSkiaLogTextLimit + 1);
    CHECK(logs.size() == kSkiaLogTextLimit);
    if (logs.size() >= 2) {
        CHECK(logs[0].first == LogLevel::Warning);
        CHECK(logs[0].second == "skia: [warning] warning 7");
        CHECK(logs[1].first == LogLevel::Info);
        CHECK(logs[1].second == "skia: [info] " + long_message.substr(0, kGpuDiagnosticMessageLimit));
    }
}

namespace {

class HostLogHandler final : public SkLogHandler {
public:
    void onLog(SkLogPriority, const char[], va_list) override { ++records; }

    int records = 0;
};

} // namespace

FRAMEWORK_TEST(occupied) {
    const auto host = sk_make_sp<HostLogHandler>();
    SkLogHandler::SetInstance(host);
    CHECK(SkLogHandler::GetInstance().get() == host.get());
    CHECK(skia_log_bridge_enabled());
    CHECK(install_skia_log_bridge_if_enabled() == SkiaLogBridgeStatus::declined_handler_present);
    CHECK(skia_log_bridge_state().status == SkiaLogBridgeStatus::declined_handler_present);
    CHECK(install_skia_log_bridge_if_enabled() == SkiaLogBridgeStatus::declined_handler_present);
    CHECK(SkLogHandler::GetInstance().get() == host.get());
    SkLog(SkLogPriority::kInfo, "host record");
    CHECK(host->records == 1);
    CHECK(skia_log_bridge_state().records_forwarded == 0);
}
#endif

int main(int argc, char** argv) {
    return framework_test::run_all(argc, argv);
}
