// An editor that only reports what the standalone does with it.
#include "ui.hpp"

#include <pulp/format/editor_host.hpp>
#include <pulp/format/processor.hpp>

#include <cstdio>
#include <memory>

using namespace pulp;

namespace {
void say(const char* text) {
    std::printf("package: %s\n", text);
    std::fflush(stdout);
}
class Editor final : public format::Editor {
  public:
    bool supports_parent(format::NativeParentKind) const override { return true; }
    bool attach(const format::NativeParent&) override { say("editor attached to a window"); return true; }
    void detach() override { say("editor detached"); }
    void invalidate() override {}
    format::EditorSize size() const override { return size_; }
    bool set_size(const format::EditorSize& size) override { size_ = size; return true; }
    void idle() override { if (++frames_ == 30) say("editor ran 30 frames"); }

  private:
    format::EditorSize size_{400, 300, 1.0};
    int frames_ = 0;
};
class Factory final : public format::EditorFactory {
  public:
    bool supports(format::EditorRole role) const override { return role == format::EditorRole::editor; }
    std::unique_ptr<format::Editor> create(format::Processor&, format::EditorContext&,
                                           format::EditorRole) override {
        say("editor created");
        return std::make_unique<Editor>();
    }
};
} // namespace

namespace released {
format::EditorFactory* editor_factory() {
    static Factory factory;
    say("the app asked for the package's editor factory");
    return &factory;
}
} // namespace released
