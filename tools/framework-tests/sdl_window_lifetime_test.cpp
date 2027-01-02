// Exercise SdlWindowHost directly, including callbacks that delete the window
// whose loop is on the stack.
#include "framework_test.hpp"

#include <vellum/events/main_thread_dispatcher.hpp>
#include <vellum/view/sdl_window_host.hpp>

#include <cstring>

#ifdef _WIN32
#include <vellum/platform/win32_sane.hpp>
#include <shlobj.h>
#endif

namespace {

using vellum::events::MainThreadDispatcher;
using vellum::view::SdlWindowHost;
using vellum::view::View;

FRAMEWORK_TEST(window_units_follow_scale_and_pixel_density) {
    using vellum::view::sdl_units_per_point;
    CHECK(sdl_units_per_point(1.5f, 1.0f) == 1.5f);
    CHECK(sdl_units_per_point(2.0f, 2.0f) == 1.0f);
    CHECK(sdl_units_per_point(0.0f, 1.0f) == 1.0f);
    CHECK(sdl_units_per_point(1.0f, 0.0f) == 1.0f);
}

FRAMEWORK_TEST(close_reports_once_until_show_even_when_the_callback_reopens) {
    View root;
    SdlWindowHost::Options options;
    options.initially_hidden = true;
    auto host = SdlWindowHost::create(root, options);
    CHECK(host != nullptr);
    if (!host) return;
    CHECK(!host->is_visible());
    host->show();
    CHECK(host->is_visible());
    int calls = 0;
    host->set_close_callback([&] {
        ++calls;
        CHECK(!host->is_visible());
        if (calls == 1) host->show();
    });
    host->request_close();
    CHECK(calls == 1 && host->is_visible());
    host->request_close();
    CHECK(calls == 2 && !host->is_visible());
    host->request_close();
    CHECK(calls == 2);
    host->show();
    host->request_close();
    CHECK(calls == 3);
}

FRAMEWORK_TEST(a_loop_can_run_again_after_an_idle_callback_throws) {
    View root;
    auto host = SdlWindowHost::create(root, {});
    CHECK(host != nullptr);
    if (!host) return;
    struct Stop {};
    host->set_idle_callback([] { throw Stop{}; });
    bool caught = false;
    try {
        host->run_event_loop();
    } catch (const Stop&) {
        caught = true;
    }
    CHECK(caught);
    CHECK(!MainThreadDispatcher::has_backend());
    int calls = 0;
    host->set_idle_callback([&] {
        ++calls;
        host->request_close();
    });
    host->run_event_loop();
    CHECK(calls == 1);
    CHECK(!MainThreadDispatcher::has_backend());
}

FRAMEWORK_TEST(unwinding_drains_an_owner_release_before_the_next_loop) {
    View root;
    auto host = SdlWindowHost::create(root, {});
    CHECK(host != nullptr);
    if (!host) return;
    struct Stop {};
    bool caught = false;
    int calls = 0;
    host->set_idle_callback([&] {
        CHECK(MainThreadDispatcher::call_async([&] {
            CHECK(!MainThreadDispatcher::has_backend());
            ++calls;
            host.reset();
        }));
        throw Stop{};
    });
    try {
        host->run_event_loop();
    } catch (const Stop&) {
        caught = true;
    }
    CHECK(caught);
    CHECK(calls == 1);
    CHECK(!host);
    CHECK(!MainThreadDispatcher::has_backend());
    if (host) return;

    host = SdlWindowHost::create(root, {});
    CHECK(host != nullptr);
    if (!host) return;
    host->set_idle_callback([&] {
        ++calls;
        host->request_close();
    });
    host->run_event_loop();
    CHECK(calls == 2);
    CHECK(!MainThreadDispatcher::has_backend());
}

FRAMEWORK_TEST(a_paint_callback_can_destroy_its_own_window) {
    struct Root final : View {
        std::unique_ptr<SdlWindowHost> host;
        void paint(vellum::canvas::Canvas&) override { host.reset(); }
    } root;
    root.host = SdlWindowHost::create(root, {});
    CHECK(root.host != nullptr);
    if (!root.host) return;
    int frames = 0, closes = 0;
    root.host->set_idle_callback([&] {
        if (++frames > 8) root.host->request_close();
    });
    root.host->set_close_callback([&] { ++closes; });
    root.host->run_event_loop();
    CHECK(!root.host);
    CHECK(closes == 0);
    CHECK(!MainThreadDispatcher::has_backend());
}

FRAMEWORK_TEST(the_last_tasks_run_even_if_one_destroys_the_window) {
    View root;
    auto host = SdlWindowHost::create(root, {});
    CHECK(host != nullptr);
    if (!host) return;
    int calls = 0, closes = 0;
    host->set_close_callback([&] { ++closes; });
    host->set_idle_callback([&] {
        CHECK(MainThreadDispatcher::call_async([&] {
            CHECK(!MainThreadDispatcher::has_backend());
            ++calls;
            host.reset();
        }));
        CHECK(MainThreadDispatcher::call_async([&] { ++calls; }));
        host->request_close();
    });
    host->run_event_loop();
    CHECK(calls == 2);
    CHECK(!host);
    CHECK(closes == 0);
}

#ifdef _WIN32
FRAMEWORK_TEST(a_drop_callback_can_destroy_its_own_window) {
    View root;
    auto host = SdlWindowHost::create(root, {});
    CHECK(host != nullptr);
    if (!host) return;
    int calls = 0, passes = 0;
    root.on_drop = [&](const std::string&, const std::string&, float, float) {
        ++calls;
        host.reset();
    };
    host->set_idle_callback([&] {
        if (++passes > 40) host->request_close();
        if (passes != 4) return;
        constexpr wchar_t paths[] = L"C:\\first.wav\0C:\\second.wav\0";
        HGLOBAL data = GlobalAlloc(GHND, sizeof(DROPFILES) + sizeof(paths));
        CHECK(data != nullptr);
        if (!data) return;
        auto* drop = static_cast<DROPFILES*>(GlobalLock(data));
        CHECK(drop != nullptr);
        if (drop) {
            drop->pFiles = sizeof(DROPFILES);
            drop->pt = {40, 40};
            drop->fWide = TRUE;
            std::memcpy(drop + 1, paths, sizeof(paths));
            GlobalUnlock(data);
            const auto hwnd = static_cast<HWND>(host->native_content_view_handle());
            if (PostMessageW(hwnd, WM_DROPFILES, reinterpret_cast<WPARAM>(data), 0)) return;
        }
        GlobalFree(data);
    });
    host->run_event_loop();
    CHECK(calls == 1);
    CHECK(!host);
    CHECK(!MainThreadDispatcher::has_backend());
}
#endif

FRAMEWORK_TEST(unavailable_video_driver_returns_no_host) {
    View root;
    CHECK(SdlWindowHost::create(root, {}) == nullptr);
}

} // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::strcmp(argv[1], "--no-renderer") == 0) {
        View root;
        return SdlWindowHost::create(root, {}) ? 1 : 0;
    }
    return framework_test::run_all(argc, argv);
}
