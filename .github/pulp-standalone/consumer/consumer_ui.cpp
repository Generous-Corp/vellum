// An editor that draws nothing: it checks the window it is given and the saved
// parameter, changes the parameter, and quits the app after some frames.
#include "consumer_ui.hpp"

#include <pulp/format/editor_host.hpp>
#include <pulp/format/processor.hpp>

#include <SDL3/SDL_events.h>

#include <cstdio>
#include <memory>

using namespace pulp;

namespace {
class Editor final : public format::Editor {
  public:
    explicit Editor(format::Processor& processor) : store_(processor.state()) {}
    bool supports_parent(format::NativeParentKind) const override { return true; }
    bool attach(const format::NativeParent& parent) override {
#if defined(_WIN32)
        const bool good = parent.kind == format::NativeParentKind::win32_window && parent.handle;
#else
        const bool good = parent.kind == format::NativeParentKind::x11_window && parent.window_id;
#endif
        std::printf("consumer: attached to a native window: %s, saved value %.2f\n",
                    good ? "yes" : "no", static_cast<double>(store_.get_value(1)));
        return good;
    }
    void detach() override { std::printf("consumer: detached after %d frames\n", frames_); }
    void invalidate() override {}
    format::EditorSize size() const override { return size_; }
    bool set_size(const format::EditorSize& size) override { size_ = size; return true; }
    void idle() override {
        if (++frames_ == 10)
            store_.set_value(1, 0.75f);
        if (frames_ == 60) {
            SDL_Event quit{};
            quit.type = SDL_EVENT_QUIT;
            SDL_PushEvent(&quit);
        }
    }

  private:
    state::StateStore& store_;
    format::EditorSize size_{400, 300, 1.0};
    int frames_ = 0;
};
class Factory final : public format::EditorFactory {
  public:
    bool supports(format::EditorRole role) const override {
        return role == format::EditorRole::editor;
    }
    std::unique_ptr<format::Editor> create(format::Processor& processor, format::EditorContext&,
                                           format::EditorRole) override {
        return std::make_unique<Editor>(processor);
    }
};
} // namespace

namespace consumer {
format::EditorFactory* editor_factory() {
    static Factory factory;
    return &factory;
}
} // namespace consumer
