// An editor that draws nothing: it checks the window it is given and the saved
// parameter, changes the parameter, and quits the app after some frames.
#include "consumer_ui.hpp"

#include <pulp/format/audio_midi_settings.hpp>
#include <pulp/format/editor_host.hpp>
#include <pulp/format/processor.hpp>

#include <SDL3/SDL_events.h>

#include <cstdio>
#include <memory>
#include <string>

using namespace pulp;

namespace {
class Editor final : public format::Editor {
  public:
    Editor(format::Processor& processor, format::EditorContext& context)
        : store_(processor.state()), context_(context) {}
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
        if (frames_ == 15)
            context_.host_action({format::HostAction::open_settings});
        if (frames_ == 60) {
            SDL_Event quit{};
            quit.type = SDL_EVENT_QUIT;
            SDL_PushEvent(&quit);
        }
    }

  private:
    state::StateStore& store_;
    format::EditorContext& context_;
    format::EditorSize size_{400, 300, 1.0};
    int frames_ = 0;
};
class Factory final : public format::EditorFactory {
  public:
    bool supports(format::EditorRole role) const override {
        return role == format::EditorRole::editor;
    }
    std::unique_ptr<format::Editor> create(format::Processor& processor, format::EditorContext& context,
                                           format::EditorRole) override {
        return std::make_unique<Editor>(processor, context);
    }
};
// The settings form: picks a buffer of 512 frames and applies it once.
class Form final : public format::Editor {
  public:
    explicit Form(format::EditorContext& context)
        : settings_(format::audio_midi_settings_of(context)) {}
    bool supports_parent(format::NativeParentKind) const override { return true; }
    bool attach(const format::NativeParent&) override { return settings_ != nullptr; }
    void detach() override {}
    void invalidate() override {}
    format::EditorSize size() const override { return {300, 200, 1.0}; }
    bool set_size(const format::EditorSize&) override { return true; }
    void idle() override {
        if (++frames_ != 5)
            return;
        const auto before = buffer();
        for (const auto& row : settings_->rows())
            for (std::size_t i = 0; i < row.items.size(); ++i)
                if (row.setting == format::AudioMidiSetting::buffer_size &&
                    row.items[i].substr(0, 3) == "512")
                    settings_->select(row.setting, static_cast<int>(i));
        const bool applied = settings_->apply();
        std::printf("form: %s to %s applied: %s, audio running: %s\n", before.c_str(),
                    buffer().c_str(), applied ? "yes" : "no",
                    settings_->audio_running() ? "yes" : "no");
    }

  private:
    std::string buffer() const {
        for (const auto& row : settings_->rows())
            if (row.setting == format::AudioMidiSetting::buffer_size && row.selected >= 0)
                return row.items[static_cast<std::size_t>(row.selected)].substr(0, 3);
        return "?";
    }
    format::AudioMidiSettings* settings_;
    int frames_ = 0;
};
class FormFactory final : public format::EditorFactory {
  public:
    bool supports(format::EditorRole role) const override {
        return role == format::EditorRole::editor;
    }
    std::unique_ptr<format::Editor> create(format::Processor&, format::EditorContext& context,
                                           format::EditorRole) override {
        return std::make_unique<Form>(context);
    }
};
} // namespace

namespace consumer {
bool install_form() {
    static FormFactory form;
    return format::install_audio_midi_settings_form(form);
}
format::EditorFactory* editor_factory() {
    static Factory factory;
    return &factory;
}
} // namespace consumer
