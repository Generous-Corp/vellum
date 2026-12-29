#pragma once
#include <vellum/rmlui/dawn_render_interface.hpp>

namespace vellum::rmlui {
// Offscreen adapter. No window system or application host is initialized.
class DawnHeadless {
  public:
    explicit DawnHeadless(gpu_runtime::GpuSurface::Config config = {},
                          DawnRenderInterface::ImageDecoder decoder = {});
    ~DawnHeadless();
    DawnRenderInterface& renderer();
    void begin_frame(float scale = 1);
    void end_frame();
    // Rejects Null and returns tightly packed premultiplied RGBA8 pixels.
    std::vector<Rml::byte> readback();
    bool null_backend() const;
  private:
    struct State;
    std::unique_ptr<State> state_;
};
}
