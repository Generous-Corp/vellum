// Throwaway host: opens a finished .clap or .vst3 file, shows its editor in an X11 window, counts its colours, closes it.
#include <clap/clap.h>
#include <pluginterfaces/base/funknown.h>
#include <pluginterfaces/base/ipluginbase.h>
#include <pluginterfaces/gui/iplugview.h>
#include <pluginterfaces/vst/ivstcomponent.h>
#include <pluginterfaces/vst/ivsteditcontroller.h>
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <dlfcn.h>
#include <poll.h>
#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <functional>
#include <set>
#include <string>
#include <vector>
#undef None
#undef Bool
using namespace Steinberg;
using Clock = std::chrono::steady_clock;
struct T { const void* key; unsigned id; std::chrono::milliseconds ms; Clock::time_point due; std::function<void()> f; };
struct F { const void* key; int fd; std::function<void()> f; };
static std::vector<T> timers; static std::vector<F> fds; static unsigned next_id = 1;
static bool main_request; static const clap_plugin_t* clap;
static void turn() {
    if (main_request && clap) { main_request = false; clap->on_main_thread(clap); }
    std::vector<pollfd> p; for (auto& w : fds) p.push_back({w.fd, POLLIN, 0});
    poll(p.data(), p.size(), 4);
    auto copy = fds; for (size_t i = 0; i < p.size(); ++i) if (p[i].revents) copy[i].f();
    const auto now = Clock::now(); std::vector<unsigned> due;
    for (auto& t : timers) if (t.due <= now) due.push_back(t.id);
    for (unsigned id : due) { auto it = std::find_if(timers.begin(), timers.end(), [&](T& t) { return t.id == id; });
        if (it == timers.end()) continue; it->due = now + it->ms; auto f = it->f; f(); }
}
static void run(int ms) { auto end = Clock::now() + std::chrono::milliseconds(ms); while (Clock::now() < end) turn(); }
static unsigned add_timer(const void* k, unsigned ms, std::function<void()> f) {
    auto d = std::chrono::milliseconds(ms ? ms : 1); timers.push_back({k, next_id, d, Clock::now() + d, std::move(f)}); return next_id++; }

static const clap_host_timer_support_t timer_ext = {
    [](const clap_host_t*, uint32_t ms, clap_id* id) { static clap_id mine; *id = ++mine; clap_id v = *id;
        auto* x = static_cast<const clap_plugin_timer_support_t*>(clap->get_extension(clap, CLAP_EXT_TIMER_SUPPORT));
        add_timer(reinterpret_cast<void*>(size_t(v)), ms, [x, v] { x->on_timer(clap, v); }); return true; },
    [](const clap_host_t*, clap_id id) { return std::erase_if(timers, [&](T& t) { return t.key == reinterpret_cast<void*>(size_t(id)); }) > 0; }};
static const clap_host_posix_fd_support_t fd_ext = {
    [](const clap_host_t*, int fd, clap_posix_fd_flags_t) {
        auto* x = static_cast<const clap_plugin_posix_fd_support_t*>(clap->get_extension(clap, CLAP_EXT_POSIX_FD_SUPPORT));
        fds.push_back({nullptr, fd, [x, fd] { x->on_fd(clap, fd, CLAP_POSIX_FD_READ); }}); return true; },
    [](const clap_host_t*, int, clap_posix_fd_flags_t) { return true; },
    [](const clap_host_t*, int fd) { return std::erase_if(fds, [&](F& f) { return f.fd == fd; }) > 0; }};
static const clap_host_gui_t gui_ext = {[](const clap_host_t*) {}, [](const clap_host_t*, uint32_t, uint32_t) { return true; },
    [](const clap_host_t*) { return true; }, [](const clap_host_t*) { return true; }, [](const clap_host_t*, bool) {}};
static const void* host_ext(const clap_host_t*, const char* id) {
    if (!strcmp(id, CLAP_EXT_TIMER_SUPPORT)) return &timer_ext;
    if (!strcmp(id, CLAP_EXT_POSIX_FD_SUPPORT)) return &fd_ext;
    if (!strcmp(id, CLAP_EXT_GUI)) return &gui_ext;
    return nullptr; }

struct Frame final : IPlugFrame, Linux::IRunLoop {
    tresult PLUGIN_API resizeView(IPlugView* v, ViewRect* r) override { return v->onSize(r); }
    tresult PLUGIN_API registerEventHandler(Linux::IEventHandler* h, Linux::FileDescriptor fd) override {
        fds.push_back({h, fd, [h, fd] { h->onFDIsSet(fd); }}); return kResultTrue; }
    tresult PLUGIN_API unregisterEventHandler(Linux::IEventHandler* h) override { std::erase_if(fds, [&](F& f) { return f.key == h; }); return kResultTrue; }
    tresult PLUGIN_API registerTimer(Linux::ITimerHandler* h, Linux::TimerInterval ms) override { add_timer(h, unsigned(ms), [h] { h->onTimer(); }); return kResultTrue; }
    tresult PLUGIN_API unregisterTimer(Linux::ITimerHandler* h) override { std::erase_if(timers, [&](T& t) { return t.key == h; }); return kResultTrue; }
    tresult PLUGIN_API queryInterface(const TUID iid, void** o) override {
        if (FUnknownPrivate::iidEqual(iid, Linux::IRunLoop::iid)) { *o = static_cast<Linux::IRunLoop*>(this); return kResultTrue; }
        if (FUnknownPrivate::iidEqual(iid, IPlugFrame::iid) || FUnknownPrivate::iidEqual(iid, FUnknown::iid)) { *o = static_cast<IPlugFrame*>(this); return kResultTrue; }
        *o = nullptr; return kNoInterface; }
    uint32 PLUGIN_API addRef() override { return 1; }
    uint32 PLUGIN_API release() override { return 1; }
};
static Display* x; static Window win;
static void window(unsigned w, unsigned h) {
    x = XOpenDisplay(nullptr); if (!x) { puts("no X server"); exit(9); }
    win = XCreateSimpleWindow(x, DefaultRootWindow(x), 0, 0, w, h, 0, 0, 0xff00ff); XMapRaised(x, win); XSync(x, 0); }
static size_t colours(unsigned w, unsigned h) {
    XSync(x, 0); XImage* i = XGetImage(x, win, 0, 0, w, h, AllPlanes, ZPixmap); if (!i) return 0;
    std::set<unsigned long> s; for (unsigned r = 0; r < h; r += 2) for (unsigned c = 0; c < w; c += 2) s.insert(XGetPixel(i, c, r) & 0xffffff);
    XDestroyImage(i); s.erase(0xff00ff); return s.size(); }
static int verdict(const char* kind, size_t n) { printf("OPENED %s editor, %zu colours, timers left %zu\n", kind, n, timers.size()); return n > 3 ? 0 : 7; }

static int open_clap(void* lib, const char* path) {
    auto* e = static_cast<const clap_plugin_entry_t*>(dlsym(lib, "clap_entry")); if (!e || !e->init(path)) return 2;
    auto* f = static_cast<const clap_plugin_factory_t*>(e->get_factory(CLAP_PLUGIN_FACTORY_ID));
    static clap_host_t host = {CLAP_VERSION_INIT, nullptr, "trial", "trial", "", "1", host_ext, [](const clap_host_t*) {}, [](const clap_host_t*) {},
                               [](const clap_host_t*) { main_request = true; }};
    clap = f->create_plugin(f, &host, f->get_plugin_descriptor(f, 0)->id); if (!clap || !clap->init(clap)) return 3;
    auto* g = static_cast<const clap_plugin_gui_t*>(clap->get_extension(clap, CLAP_EXT_GUI));
    if (!g || !g->create(clap, CLAP_WINDOW_API_X11, false)) return 4;
    uint32_t w = 400, h = 300; g->get_size(clap, &w, &h); window(w, h);
    clap_window_t cw{}; cw.api = CLAP_WINDOW_API_X11; cw.x11 = win; if (!g->set_parent(clap, &cw)) return 5;
    g->show(clap); run(6000); size_t n = colours(w, h);
    g->hide(clap); g->destroy(clap); run(300); clap->destroy(clap); clap = nullptr; e->deinit(); return verdict("CLAP", n); }

static int open_vst3(void* lib) {
    auto entry = reinterpret_cast<bool (*)(void*)>(dlsym(lib, "ModuleEntry")); if (!entry || !entry(lib)) return 2;
    auto* f = reinterpret_cast<IPluginFactory* (*)()>(dlsym(lib, "GetPluginFactory"))(); Vst::IComponent* c = nullptr;
    for (int32 i = 0; i < f->countClasses() && !c; ++i) { PClassInfo info; f->getClassInfo(i, &info);
        if (!strcmp(info.category, "Audio Module Class")) f->createInstance(info.cid, Vst::IComponent::iid, reinterpret_cast<void**>(&c)); }
    if (!c || c->initialize(nullptr) != kResultOk) return 3;
    Vst::IEditController* e = nullptr; c->queryInterface(Vst::IEditController::iid, reinterpret_cast<void**>(&e));
    if (!e) { TUID id; c->getControllerClassId(id); f->createInstance(id, Vst::IEditController::iid, reinterpret_cast<void**>(&e)); if (e) e->initialize(nullptr); }
    IPlugView* v = e ? e->createView("editor") : nullptr; if (!v) return 4;
    static Frame frame; ViewRect r; v->getSize(&r); window(r.getWidth(), r.getHeight()); v->setFrame(&frame);
    if (v->attached(reinterpret_cast<void*>(win), kPlatformTypeX11EmbedWindowID) != kResultTrue) return 5;
    run(6000); size_t n = colours(r.getWidth(), r.getHeight());
    v->removed(); v->setFrame(nullptr); v->release(); run(300); e->release(); c->terminate(); c->release(); f->release();
    if (auto leave = reinterpret_cast<bool (*)()>(dlsym(lib, "ModuleExit"))) leave();
    return verdict("VST3", n); }

int main(int argc, char** argv) {
    setvbuf(stdout, nullptr, _IONBF, 0); if (argc < 2) return 64;
    void* lib = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL); if (!lib) { printf("NOT LOADED %s\n", dlerror()); return 1; }
    int r = strstr(argv[1], "vst3") ? open_vst3(lib) : open_clap(lib, argv[1]); printf("rc %d\n", r); dlclose(lib); return r; }
namespace Steinberg { DEF_CLASS_IID(IPlugFrame) namespace Linux { DEF_CLASS_IID(IRunLoop) }
namespace Vst { DEF_CLASS_IID(IComponent) DEF_CLASS_IID(IEditController) } }
