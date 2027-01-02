// Sample the editor's own back buffer. A desktop screenshot could show the
// other editor instead, and a screenshot of the view bypasses the host.
#include "framework_test.hpp"

#include <vellum/platform/win32_sane.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/ui_components.hpp>
#include <vellum/view/view.hpp>
#include <vellum/view/window_host.hpp>

#include <wincodec.h>
#include <wrl/client.h>

#include <array>
#include <memory>
#include <stdexcept>

using namespace vellum::view;
using Microsoft::WRL::ComPtr;

namespace {

using Pixel = std::array<BYTE, 4>;

void require_success(HRESULT result) {
    if (FAILED(result)) throw std::runtime_error("Could not read the editor frame");
}

Pixel sample(PluginViewHost& host, int x, int y) {
    auto png = host.capture_back_buffer_png();
    if (png.empty()) throw std::runtime_error("The editor returned no frame");
    ComPtr<IWICImagingFactory> factory;
    require_success(CoCreateInstance(CLSID_WICImagingFactory, nullptr, CLSCTX_INPROC_SERVER,
                                     IID_PPV_ARGS(&factory)));
    ComPtr<IWICStream> stream;
    require_success(factory->CreateStream(&stream));
    require_success(stream->InitializeFromMemory(png.data(), static_cast<DWORD>(png.size())));
    ComPtr<IWICBitmapDecoder> decoder;
    require_success(factory->CreateDecoderFromStream(stream.Get(), nullptr,
                                                     WICDecodeMetadataCacheOnLoad, &decoder));
    ComPtr<IWICBitmapFrameDecode> frame;
    require_success(decoder->GetFrame(0, &frame));
    ComPtr<IWICBitmapSource> rgba;
    require_success(WICConvertBitmapSource(GUID_WICPixelFormat32bppRGBA, frame.Get(), &rgba));
    WICRect rect{x, y, 1, 1};
    Pixel pixel{};
    require_success(rgba->CopyPixels(&rect, 4, 4, pixel.data()));
    return pixel;
}

struct Editor {
    View root;
    ComboBox* menu;
    std::unique_ptr<PluginViewHost> host;
    HWND parent;
    int x = 0;
    int y = 0;
    bool scaled = false;

    explicit Editor(bool scaled = false) : scaled(scaled) {
        root.set_bounds({0, 0, 200, 150});
        auto box = std::make_unique<ComboBox>();
        menu = box.get();
        menu->set_bounds({12, 10, 110, 28});
        menu->set_items({"One", "Two"});
        root.add_child(std::move(box));
        PluginViewHost::Options options;
        options.use_gpu = true;
        options.background_rgb = 0x00ff00;
        options.size = scaled ? PluginViewHost::Size{600, 300} : PluginViewHost::Size{200, 150};
        host = PluginViewHost::create(root, options);
        host->set_scale_factor(1.0f);
        if (scaled) host->set_design_viewport(200, 150);
        set_sample_from_expected_layout();
        parent = CreateWindowExW(0, L"STATIC", L"Editor", WS_OVERLAPPEDWINDOW | WS_VISIBLE,
                                 0, 0, 700, 400, nullptr, nullptr, GetModuleHandleW(nullptr), nullptr);
        host->attach_to_parent(parent);
    }

    ~Editor() {
        host.reset();
        DestroyWindow(parent);
    }

    void set_sample_from_expected_layout() {
        const auto b = menu->bounds();
        const float root_x = b.x + b.width * 0.5f;
        const float root_y = b.y + std::min(b.height, 28.0f) + 2.0f + 24.0f + 12.0f;
        float sx = 1.0f, sy = 1.0f, tx = 0.0f, ty = 0.0f;
        if (scaled) {
            CHECK(WindowHost::compute_design_viewport_transform(600, 300, 200, 150, sx, sy, tx, ty));
            CHECK(sx == 2.0f && sy == 2.0f && tx == 100.0f && ty == 0.0f);
        }
        x = static_cast<int>(std::lround(tx + sx * root_x));
        y = static_cast<int>(std::lround(ty + sy * root_y));
    }

    Pixel frame() {
        const Pixel pixel = sample(*host, x, y);
        CHECK(root.interaction().overlay_queue.empty());
        return pixel;
    }

    void open() {
        menu->restore_open_state();
        CHECK(menu->is_open());
        float left = 0, top = 0, width = 0, height = 0;
        CHECK(menu->dropdown_window_rect(left, top, width, height));
        const auto b = menu->bounds();
        const auto mapped = host->window_to_root_point({static_cast<float>(x), static_cast<float>(y)});
        std::printf("overlay geometry scaled=%d bounds=(%.1f,%.1f,%.1f,%.1f) rect=(%.1f,%.1f,%.1f,%.1f) host=(%u,%u) sample=(%d,%d) mapped=(%.1f,%.1f)\n",
                    scaled, b.x, b.y, b.width, b.height, left, top, width, height,
                    host->get_size().width, host->get_size().height, x, y, mapped.x, mapped.y);
        CHECK(mapped.x > left && mapped.x < left + width);
        CHECK(mapped.y > top + 24.0f && mapped.y < top + 48.0f);
    }
};

void check_menu(bool scaled) {
    Editor editor(scaled);
    const auto background = editor.frame();
    CHECK(background[1] > 240);
    editor.open();
    const auto menu = editor.frame();
    CHECK(menu != background);
    CHECK(menu[1] < 240);
    ComboBox::close_active_popup(editor.root);
    CHECK(!editor.menu->is_open());
    CHECK(editor.frame() == background);
}

FRAMEWORK_TEST(the_menu_appears_and_disappears_below_the_field) {
    check_menu(false);
}

FRAMEWORK_TEST(the_menu_follows_the_design_scale_and_offset) {
    check_menu(true);
}

FRAMEWORK_TEST(only_the_editor_with_the_open_menu_draws_it) {
    Editor first, second;
    const auto background = second.frame();
    CHECK(first.frame() == background);
    first.open();
    CHECK(second.frame() == background);
    CHECK(first.frame() != background);
    CHECK(second.frame() == background);
}

FRAMEWORK_TEST(every_frame_drains_its_own_overlay_queue) {
    Editor editor;
    editor.open();
    for (int i = 0; i < 3; ++i) editor.frame();
}

}  // namespace

int main() {
    if (FAILED(CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED))) return 1;
    const int result = framework_test::run_all();
    CoUninitialize();
    return result;
}
