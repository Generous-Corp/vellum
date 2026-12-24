// The native half of the installed-SDK Android test app. It includes only headers
// from the packed SDK, draws one scene to an ANativeWindow, and logs what it saw.
#include <vellum/canvas/canvas.hpp>
#include <vellum/canvas/font_resolver.hpp>
#include <vellum/graphics/dawn_native_bootstrap.hpp>
#include <vellum/graphics/hit_test.hpp>
#include <vellum/graphics/image_asset.hpp>
#include <vellum/graphics/skia_dawn_surface.hpp>
#include <vellum/platform/android/jni.hpp>
#include <vellum/platform/permissions.hpp>
#include <vellum/platform/special_dir.hpp>
#include <vellum/render/render_loop.hpp>
#include <vellum/view/screenshot.hpp>
#include <vellum/view/view.hpp>
#include <vellum/view/widgets.hpp>

#include <android/log.h>
#include <android/native_window_jni.h>
#include <jni.h>

#include <array>
#include <cstdint>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <memory>
#include <string>
#include <thread>
#include <vector>

#include <unistd.h>

#define LOG(...) __android_log_print(ANDROID_LOG_INFO, "VellumTest", __VA_ARGS__)

namespace {

namespace vg = vellum::graphics;
namespace vv = vellum::view;

constexpr float kCardWidth = 240.0F;
constexpr float kCardHeight = 300.0F;
constexpr int kBurst = 30;
constexpr int kActionDown = 0;
constexpr int kActionUp = 1;
constexpr int kActionMove = 2;
constexpr std::array kFonts{
    "Inter-Regular.ttf", "JetBrainsMono-Regular.ttf", "Jost-Regular.ttf", "Jost-Medium.ttf",
    "Jost-SemiBold.ttf", "Jost-Bold.ttf", "NotoSansJP[wght].ttf",
    "NotoSansArabic[wdth,wght].ttf"};

// The card is a real View tree. It holds the emoji, a code point no font has, two
// Thai letters that no packaged font has, and the button that a tap recolours.
struct Card {
    vv::View root;
    vv::View* button = nullptr;
    bool pressed = false;
    bool dirty = true;

    Card() {
        root.set_bounds({0, 0, kCardWidth, kCardHeight});
        root.flex().preferred_width = kCardWidth;
        root.flex().preferred_height = kCardHeight;
        root.set_background_color(vellum::canvas::Color::rgba8(255, 255, 255));
        add_label("\xF0\x9F\x8C\x88", 20, 15);  // U+1F308 rainbow
        add_label("\xCD\xB8", 130, 15);         // U+0378, unassigned
        add_label("\xE0\xB8\x81", 20, 115);     // U+0E01 Thai ko kai
        add_label("\xE0\xB8\xAA", 130, 115);    // U+0E2A Thai so suea
        auto child = std::make_unique<vv::View>();
        child->set_background_color(vellum::canvas::Color::rgba8(128, 128, 128));
        child->on_click = [this] {
            pressed = !pressed;
            dirty = true;
            button->set_background_color(pressed ? vellum::canvas::Color::rgba8(255, 0, 255)
                                                 : vellum::canvas::Color::rgba8(128, 128, 128));
        };
        button = child.get();
        add(std::move(child), {20, 220, 200, 60});
    }

    void add(std::unique_ptr<vv::View> child, vv::Rect box) {
        child->set_position(vv::View::Position::absolute);
        child->set_left(box.x);
        child->set_top(box.y);
        child->flex().preferred_width = box.width;
        child->flex().preferred_height = box.height;
        root.add_child(std::move(child));
    }

    void add_label(const char* text, float x, float y) {
        auto label = std::make_unique<vv::Label>(text);
        label->set_font_size(64);
        label->set_text_color(vellum::canvas::Color::rgba8(0, 0, 0));
        add(std::move(label), {x, y, 90, 90});
    }
};

struct App {
    std::unique_ptr<vellum::render::RenderLoop> loop;
    std::unique_ptr<vg::SkiaDawnSurface> surface;
    ANativeWindow* window = nullptr;
    std::unique_ptr<Card> card;
    std::string fonts;
    vg::Scene scene;
    float density = 1.0F;
    bool wrong_colour = false;
    bool resumed = false;
    bool down_on_card = false;
    int moves = 0;
    int frames = 0;
    int burst_left = 0;
    int burst_frames = 0;
};

App& app() {
    static App instance;
    return instance;
}

// The SDK reports GPU errors on stderr, which Android discards.
void send_stderr_to_the_log() {
    int ends[2];
    if (pipe(ends) != 0) return;
    dup2(ends[1], STDERR_FILENO);
    close(ends[1]);
    std::thread([input = fdopen(ends[0], "r")] {
        char line[1024];
        while (input && std::fgets(line, sizeof(line), input))
            __android_log_print(ANDROID_LOG_WARN, "VellumStderr", "%s", line);
    }).detach();
}

// What the SDK itself reads back, to tell a drawing fault from a presenting one.
void log_readback() {
    std::vector<std::uint8_t> rgba;
    std::uint32_t width = 0;
    std::uint32_t height = 0;
    std::string error;
    if (!app().surface->capture_rgba(rgba, width, height, &error)) {
        LOG("error readback %s", error.c_str());
        return;
    }
    const auto* pixel = &rgba[(std::size_t{height / 10} * width + width / 10) * 4];
    LOG("readback width=%u height=%u top-left=%d,%d,%d", width, height, pixel[0], pixel[1],
        pixel[2]);
}

vg::SceneNode rectangle(std::string id, vg::Rect bounds, std::uint32_t rgb) {
    vg::SceneNode node;
    node.id = std::move(id);
    node.kind = vg::SceneNode::Kind::rectangle;
    node.bounds = bounds;
    node.fill = vg::Color::hex(rgb);
    return node;
}

vg::Rect card_bounds(const vg::Scene& scene) {
    return {(scene.width - kCardWidth) / 2, (scene.height - kCardHeight) / 2,
            kCardWidth, kCardHeight};
}

// Four different corners, so a flip, a rotation or swapped channels all show.
bool build_scene(std::uint32_t width, std::uint32_t height) {
    auto& a = app();
    const float w = static_cast<float>(width) / a.density;
    const float h = static_cast<float>(height) / a.density;
    vg::Scene scene;
    scene.width = w;
    scene.height = h;
    scene.root.id = "root";
    scene.root.bounds = {0, 0, w, h};
    scene.root.children.push_back(
        rectangle("top-left", {0, 0, w / 2, h / 2}, a.wrong_colour ? 0x00FFFFU : 0xFF0000U));
    scene.root.children.push_back(rectangle("top-right", {w / 2, 0, w / 2, h / 2}, 0x00FF00));
    scene.root.children.push_back(rectangle("bottom-left", {0, h / 2, w / 2, h / 2}, 0x0000FF));
    scene.root.children.push_back(
        rectangle("bottom-right", {w / 2, h / 2, w / 2, h / 2}, 0xFFFF00));

    const auto png = vv::render_to_png(a.card->root, static_cast<std::uint32_t>(kCardWidth),
                                       static_cast<std::uint32_t>(kCardHeight), a.density,
                                       vv::ScreenshotBackend::skia);
    std::string error;
    auto image = vg::SkiaDawnSurface::decode_image_asset(png, {}, &error);
    if (!image) {
        LOG("error card-image png=%zu %s", png.size(), error.c_str());
        return false;
    }
    a.card->dirty = false;
    vg::SceneNode node;
    node.id = "card";
    node.kind = vg::SceneNode::Kind::image;
    node.bounds = card_bounds(scene);
    node.image = vg::ImageReference{.content_hash = image->content_hash};
    scene.images.push_back(std::move(image));
    scene.root.children.push_back(std::move(node));
    a.scene = std::move(scene);
    return true;
}

void on_frame() {
    auto& a = app();
    ++a.frames;
    if (!a.surface) return;
    std::string error;
    const bool ok = a.surface->render(a.scene, &error);
    if (!ok) LOG("error render %s", error.c_str());
    if (a.burst_left > 0) {
        ++a.burst_frames;
        if (--a.burst_left > 0) {
            a.loop->request_frame();
        } else {
            const auto stats = a.surface->frame_stats();
            LOG("burst requested=%d frames=%d presented=%d gpu-time=%d", kBurst, a.burst_frames,
                ok && stats.presented, stats.gpu_time_available);
            log_readback();
        }
    }
}

void start_burst() {
    auto& a = app();
    a.burst_left = kBurst;
    a.burst_frames = 0;
    if (a.resumed && a.surface) a.loop->request_frame();
}

jstring check_hooks(JNIEnv* env, jclass, jint stage) {
    static std::string permission = "pending";
    if (stage == 0) {
        vellum::platform::request(vellum::platform::Permission::Microphone,
                                  [](vellum::platform::PermissionState state) {
            permission = state == vellum::platform::PermissionState::Granted ? "granted" : "other";
        });
    }
    const auto data = vellum::platform::special_dir(vellum::platform::SpecialDir::app_data);
    const std::string text = "assets=" + std::to_string(vellum::android::has_asset_manager()) +
        " data-dir=" + (data.empty() ? "empty" : "set") + " permission=" + permission;
    return env->NewStringUTF(text.c_str());
}

// Which font the SDK picks for a character that its packaged fonts lack.
void log_fallback(const char* name, std::uint32_t code_point) {
    auto& resolver = vellum::canvas::FontResolver::instance();
    vellum::canvas::FontOptions options;
    options.family_stack.push_back("Inter");
    const auto primary = resolver.resolve_family_list(options);
    const auto found = resolver.resolve_character_fallback(options, primary, code_point);
    LOG("font %s=%s", name, found.typeface ? found.actual_family.c_str() : "none");
}

jboolean prepare(JNIEnv* env, jclass, jstring directory, jboolean wrong_colour) {
    auto& a = app();
    const char* path = env->GetStringUTFChars(directory, nullptr);
    a.fonts = path;
    env->ReleaseStringUTFChars(directory, path);
    a.wrong_colour = wrong_colour;
    std::filesystem::create_directories(a.fonts);
    for (const char* name : kFonts) {
        const auto bytes = vellum::android::read_asset(std::string("fonts/") + name);
        std::ofstream out(std::filesystem::path(a.fonts) / name, std::ios::binary);
        out.write(reinterpret_cast<const char*>(bytes.data()),
                  static_cast<std::streamsize>(bytes.size()));
        if (bytes.empty() || !out) {
            LOG("error font %s", name);
            return JNI_FALSE;
        }
    }
    std::string error;
    if (!vellum::app_host::register_native_dawn_bootstrap(&error)) {
        LOG("error bootstrap %s", error.c_str());
        return JNI_FALSE;
    }
    log_fallback("emoji", 0x1F308);
    log_fallback("thai", 0x0E01);
    log_fallback("unassigned", 0x378);
    a.card = std::make_unique<Card>();
    a.loop = vellum::render::RenderLoop::create();
    a.loop->start(on_frame);
    LOG("loop backend=%s running=%d", vellum::render::render_loop_backend_name(a.loop->backend()),
        a.loop->is_running());
    return JNI_TRUE;
}

void surface_created(JNIEnv* env, jclass, jobject surface, jint width, jint height,
                     jfloat density) {
    auto& a = app();
    a.window = ANativeWindow_fromSurface(env, surface);
    a.density = density;
    vg::SkiaDawnSurface::Config config;
    config.width = static_cast<std::uint32_t>(width / density);
    config.height = static_cast<std::uint32_t>(height / density);
    config.scale = density;
    config.native_surface_handle = a.window;
    config.font_directory = a.fonts;
    std::string error;
    a.surface = vg::SkiaDawnSurface::create(config, &error);
    if (!a.surface) {
        LOG("error surface %s", error.c_str());
        return;
    }
    const auto& evidence = a.surface->evidence();
    LOG("gpu available=%d native=%d fallback=%d backend=%s format=%s adapter=%s",
        evidence.available, evidence.native_surface, evidence.fallback, evidence.backend.c_str(),
        evidence.texture_format.c_str(), evidence.adapter.c_str());
}

void surface_resized(JNIEnv*, jclass, jint width, jint height, jfloat density) {
    auto& a = app();
    if (!a.surface) return;
    a.density = density;
    std::string error;
    if (!a.surface->resize(static_cast<std::uint32_t>(width / density),
                           static_cast<std::uint32_t>(height / density), density, &error)) {
        LOG("error resize %s", error.c_str());
        return;
    }
    if (build_scene(static_cast<std::uint32_t>(width), static_cast<std::uint32_t>(height)))
        start_burst();
}

void surface_destroyed(JNIEnv*, jclass) {
    auto& a = app();
    a.surface.reset();
    if (a.window) ANativeWindow_release(a.window);
    a.window = nullptr;
    LOG("surface destroyed frames=%d", a.frames);
}

void on_pause(JNIEnv*, jclass) {
    auto& a = app();
    a.resumed = false;
    if (a.loop) a.loop->stop();
    LOG("paused frames=%d", a.frames);
}

void on_resume(JNIEnv*, jclass) {
    auto& a = app();
    a.resumed = true;
    if (!a.loop) return;
    LOG("resumed frames=%d", a.frames);
    if (!a.loop->is_running()) a.loop->start(on_frame);
    if (a.surface) a.loop->request_frame();
}

jint frames(JNIEnv*, jclass) { return app().frames; }

void touch(JNIEnv*, jclass, jint action, jfloat x, jfloat y) {
    auto& a = app();
    if (!a.surface) return;
    if (action == kActionMove) {
        ++a.moves;
        return;
    }
    const vg::Point point{x / a.density, y / a.density};
    const auto hit = vg::pick(a.scene, point);
    const std::string id = hit.value_or("none");
    if (action == kActionDown) {
        a.moves = 0;
        a.down_on_card = id == "card";
        return;
    }
    if (action != kActionUp) return;
    if (a.down_on_card && id == "card") {
        const auto card = card_bounds(a.scene);
        a.card->root.simulate_click({point.x - card.x, point.y - card.y});
        if (a.card->dirty &&
            build_scene(static_cast<std::uint32_t>(a.scene.width * a.density + 0.5F),
                        static_cast<std::uint32_t>(a.scene.height * a.density + 0.5F)))
            a.loop->request_frame();
    }
    LOG("touch hit=%s pressed=%d moves=%d", id.c_str(), a.card->pressed, a.moves);
}

}  // namespace

extern "C" JNIEXPORT jint JNICALL JNI_OnLoad(JavaVM* vm, void*) {
    JNIEnv* env = nullptr;
    if (vm->GetEnv(reinterpret_cast<void**>(&env), JNI_VERSION_1_6) != JNI_OK) return JNI_ERR;
    jclass activity = env->FindClass("org/example/vellumtest/MainActivity");
    if (!activity) return JNI_ERR;
    const JNINativeMethod methods[] = {
        {"nativeCheckHooks", "(I)Ljava/lang/String;", reinterpret_cast<void*>(check_hooks)},
        {"nativePrepare", "(Ljava/lang/String;Z)Z", reinterpret_cast<void*>(prepare)},
        {"nativeSurfaceCreated", "(Landroid/view/Surface;IIF)V",
         reinterpret_cast<void*>(surface_created)},
        {"nativeSurfaceResized", "(IIF)V", reinterpret_cast<void*>(surface_resized)},
        {"nativeSurfaceDestroyed", "()V", reinterpret_cast<void*>(surface_destroyed)},
        {"nativePause", "()V", reinterpret_cast<void*>(on_pause)},
        {"nativeResume", "()V", reinterpret_cast<void*>(on_resume)},
        {"nativeFrames", "()I", reinterpret_cast<void*>(frames)},
        {"nativeTouch", "(IFF)V", reinterpret_cast<void*>(touch)},
    };
    const auto count = static_cast<jint>(sizeof(methods) / sizeof(methods[0]));
    if (env->RegisterNatives(activity, methods, count) != JNI_OK) return JNI_ERR;
    send_stderr_to_the_log();
    LOG("jni-onload registered=%d", count);
    return JNI_VERSION_1_6;
}
