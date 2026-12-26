// The frame loop and clipboard against a scripted page: requestAnimationFrame
// queues callbacks this test runs, and document and navigator record calls.

#include <vellum/platform/clipboard.hpp>
#include <vellum/render/render_loop.hpp>

#include <emscripten/em_js.h>

#include <cstdio>
#include <memory>
#include <string_view>

// clang-format off
EM_JS(void, install_page, (), {
    globalThis.frames = [];
    globalThis.requested = 0;
    globalThis.requestAnimationFrame = (callback) => {
        frames.push(callback);
        return ++requested;
    };
    globalThis.listeners = [];
    globalThis.document = { addEventListener: (type, handler) => listeners.push([type, handler]) };
    globalThis.written = [];
    globalThis.unhandled = 0;
    process.on('unhandledRejection', () => { ++unhandled; });
    Object.defineProperty(globalThis, 'navigator', { configurable: true, value: { clipboard: {
        writeText: (text) => { written.push(text); return Promise.reject(new Error('refused')); }
    } } });
    process.on('exit', (code) => {
        if (unhandled && !code) { console.error('FAIL a refused clipboard write went unhandled'); process.exitCode = 1; }
    });
});
EM_JS(int, frames_requested, (), { return requested; });
// Runs what is queued now, not what those callbacks queue.
EM_JS(int, run_frame, (), {
    const due = frames;
    frames = [];
    due.forEach((callback) => callback(0));
    return due.length;
});
EM_JS(void, paste, (const char* text), {
    const value = UTF8ToString(text);
    listeners.forEach(([type, handler]) => {
        if (type === 'paste') handler({ clipboardData: { getData: () => value } });
    });
});
EM_JS(int, paste_listeners, (), { return listeners.filter(([type]) => type === 'paste').length; });
EM_JS(int, was_written, (const char* text), { return written.includes(UTF8ToString(text)); });
// clang-format on

namespace {

// Before the library's own start-up code, which expects a page.
[[gnu::constructor(101)]] void before_library_start() { install_page(); }

int failures = 0;

void check(bool ok, const char* what) {
    if (!ok) {
        std::printf("FAIL %s\n", what);
        ++failures;
    }
}

void test_frame_loop() {
    using vellum::render::RenderLoop;
    using vellum::render::RenderLoopBackend;
    using vellum::render::render_loop_backend_name;

    auto loop = RenderLoop::create();
    check(loop && loop->backend() == RenderLoopBackend::raf, "the browser loop is rAF-paced");
    check(std::string_view(render_loop_backend_name(loop->backend())) == "requestAnimationFrame",
          "the browser loop has a name");

    int drawn = 0;
    loop->request_frame();
    check(frames_requested() == 0, "a loop that has not started requests nothing");

    loop->start([&] { ++drawn; });
    check(run_frame() == 1 && drawn == 1, "starting draws one frame");

    const int idle = frames_requested();
    check(run_frame() == 0 && run_frame() == 0 && frames_requested() == idle && drawn == 1,
          "an idle loop leaves no animation frame pending");

    loop->request_frame();
    loop->request_frame();
    loop->request_frame();
    check(run_frame() == 1 && drawn == 2, "requests before a frame share it");

    loop->request_frame();
    loop->stop();
    run_frame();
    check(drawn == 2, "a stopped loop draws nothing");

    // stop() and start() while an animation frame is pending.
    loop->start([&] { drawn += 10; });
    loop->stop();
    loop->start([&] { drawn += 100; });
    check(run_frame() == 1 && drawn == 102, "a restart draws once, with the new callback");
    loop->stop();

    int animated = 0;
    auto captured = std::make_shared<int>(0);
    auto animation = RenderLoop::create();
    animation->start([&, captured] {
        if (++animated < 3)
            animation->request_frame();
    });
    // Bounded, so a loop that never goes idle fails instead of hanging.
    int pending = 1;
    for (int i = 0; i < 5; ++i)
        pending = run_frame();
    check(animated == 3 && pending == 0,
          "a frame that requests another gets it, and then the loop goes idle");

    animation->request_frame();
    animation.reset();
    check(captured.use_count() == 1, "a destroyed loop frees its callback before the pending frame");
    run_frame();
    check(animated == 3, "a pending frame outlives its loop without drawing");

    auto closing = RenderLoop::create();
    int closed = 0;
    closing->start([&, marker = std::make_shared<int>(7)] {
        closing.reset();
        closed += *marker;
    });
    run_frame();
    check(closed == 7, "a callback may destroy its own loop");
}

void test_clipboard() {
    using vellum::platform::Clipboard;

    // Nothing has called Clipboard yet, as on a page the user pastes into first.
    paste("first paste");
    check(Clipboard::get_text() == "first paste", "the first paste on a page is not lost");
    check(Clipboard::set_text("") && !Clipboard::has_text(), "empty text is no text");
    check(Clipboard::set_text("caf\u00e9 \U0001F3B9"), "text is accepted");
    check(was_written("caf\u00e9 \U0001F3B9"), "text reaches the browser clipboard");
    check(Clipboard::get_text() == "caf\u00e9 \U0001F3B9", "text reads back");
    paste("from another app");
    check(Clipboard::get_text() == "from another app", "a paste event replaces it");
    check(paste_listeners() == 1, "one paste listener is installed");
    check(!Clipboard::set_data("type", {1}) && !Clipboard::get_data("type"),
          "binary data is reported as unsupported");
}

} // namespace

int main() {
    test_frame_loop();
    test_clipboard();
    if (failures == 0)
        std::printf("browser page services: all checks passed\n");
    return failures == 0 ? 0 : 1;
}
