/*
 * A window that a host made itself, drawn into through the C interface: the
 * screen must show the pixels the surface captures. It also measures a frame
 * drawn into the window against one the host copies out, which is what a host
 * without a native target would do.
 *
 * Windows, and Linux under an X server; exits 77 without a display.
 */
#include <vellum/c/vellum_host.h>

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum { WIDTH = 360, HEIGHT = 240, FRAMES = 60, SCREEN_BYTES = WIDTH * HEIGHT * 4 };

/* Colours of the screen as RGBA, like a capture. */
static unsigned char screen[SCREEN_BYTES];

#if defined(_WIN32)
#include <windows.h>

static HWND window;

static int open_window(void** target) {
    SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    window = CreateWindowExW(WS_EX_TOPMOST | WS_EX_NOACTIVATE, L"STATIC", L"", WS_POPUP | WS_VISIBLE,
                             40, 40, WIDTH, HEIGHT, NULL, NULL, GetModuleHandleW(NULL), NULL);
    *target = window;
    return window != NULL;
}

static void wait_a_moment(void) {
    MSG message;
    while (PeekMessageW(&message, NULL, 0, 0, PM_REMOVE)) DispatchMessageW(&message);
    /* A dialog of the system can come up over the window at any time. */
    SetWindowPos(window, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
    Sleep(20);
}

static int read_screen(void) {
    POINT origin = {0, 0};
    ClientToScreen(window, &origin);
    BITMAPINFO info;
    memset(&info, 0, sizeof info);
    info.bmiHeader.biSize = sizeof info.bmiHeader;
    info.bmiHeader.biWidth = WIDTH;
    info.bmiHeader.biHeight = -HEIGHT;
    info.bmiHeader.biPlanes = 1;
    info.bmiHeader.biBitCount = 32;
    HDC desktop = GetDC(NULL);
    HDC memory = CreateCompatibleDC(desktop);
    void* pixels = NULL;
    HBITMAP bitmap = CreateDIBSection(memory, &info, DIB_RGB_COLORS, &pixels, NULL, 0);
    HGDIOBJ before = SelectObject(memory, bitmap);
    const int copied = BitBlt(memory, 0, 0, WIDTH, HEIGHT, desktop, origin.x, origin.y, SRCCOPY);
    GdiFlush();
    for (size_t at = 0; copied && at < SCREEN_BYTES; at += 4) {
        const unsigned char* bgr = (const unsigned char*)pixels + at;
        screen[at] = bgr[2];
        screen[at + 1] = bgr[1];
        screen[at + 2] = bgr[0];
    }
    SelectObject(memory, before);
    DeleteObject(bitmap);
    DeleteDC(memory);
    ReleaseDC(NULL, desktop);
    return copied;
}

static double now_milliseconds(void) {
    LARGE_INTEGER count, frequency;
    QueryPerformanceCounter(&count);
    QueryPerformanceFrequency(&frequency);
    return (double)count.QuadPart * 1000.0 / (double)frequency.QuadPart;
}

static void close_window(void) { DestroyWindow(window); }
#else
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <time.h>

static Display* display;
static vellum_host_x11_window window;

static void wait_a_moment(void) {
    const struct timespec pause = {0, 20000000};
    nanosleep(&pause, NULL);
}

static int open_window(void** target) {
    /* The server refuses clients for a moment after its last one left. */
    for (int attempt = 0; attempt < 100 && display == NULL; ++attempt) {
        display = XOpenDisplay(NULL);
        if (display == NULL) wait_a_moment();
    }
    if (display == NULL) return 0;
    window.display = display;
    window.window = XCreateSimpleWindow(display, DefaultRootWindow(display), 40, 40, WIDTH, HEIGHT,
                                        0, 0, 0);
    XMapRaised(display, window.window);
    XSync(display, False);
    *target = &window;
    return 1;
}

static int read_screen(void) {
    XImage* image = XGetImage(display, window.window, 0, 0, WIDTH, HEIGHT, AllPlanes, ZPixmap);
    if (image == NULL) return 0;
    for (int y = 0; y < HEIGHT; ++y) {
        for (int x = 0; x < WIDTH; ++x) {
            const unsigned long pixel = XGetPixel(image, x, y);
            unsigned char* rgba = screen + (size_t)(y * WIDTH + x) * 4U;
            rgba[0] = (unsigned char)(pixel >> 16);
            rgba[1] = (unsigned char)(pixel >> 8);
            rgba[2] = (unsigned char)pixel;
        }
    }
    XDestroyImage(image);
    return 1;
}

static double now_milliseconds(void) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (double)now.tv_sec * 1000.0 + (double)now.tv_nsec / 1e6;
}

static void close_window(void) {
    XDestroyWindow(display, window.window);
    XCloseDisplay(display);
}
#endif

static int failed(const char* what) {
    fprintf(stderr, "FAILED: %s (last error: %s)\n", what, vellum_host_last_error());
    return 1;
}

/* Pixels that differ by more than rounding, or -1 without a picture. */
static long different_pixels(const vellum_host_image* image) {
    if (!read_screen()) return -1;
    long count = 0;
    for (size_t at = 0; at < SCREEN_BYTES; at += 4) {
        int differs = 0;
        for (size_t channel = 0; channel < 3; ++channel) {
            differs |= abs(screen[at + channel] - image->pixels[at + channel]) > 2;
        }
        count += differs;
    }
    return count;
}

/* Milliseconds a changed frame takes, or a negative number on failure. */
static double time_frames(vellum_host_app* app, vellum_host_surface* surface, int copy) {
    const double start = now_milliseconds();
    for (int frame = 0; frame < FRAMES; ++frame) {
        vellum_host_image image;
        memset(&image, 0, sizeof image);
        image.struct_size = sizeof image;
        if (vellum_host_app_dispatch(app, "proof:increment", NULL) != VELLUM_HOST_OK ||
            vellum_host_surface_render(surface, app) != VELLUM_HOST_OK ||
            (copy && vellum_host_surface_capture_rgba(surface, &image) != VELLUM_HOST_OK)) return -1.0;
    }
    return (now_milliseconds() - start) / FRAMES;
}

int main(int argc, char** argv) {
    static char bundle[65536];
    FILE* file = argc == 2 ? fopen(argv[1], "rb") : NULL;
    if (file == NULL) return failed("the application is read");
    const size_t length = fread(bundle, 1, sizeof bundle, file);
    fclose(file);

#if !defined(_WIN32)
    const char* name = getenv("DISPLAY");
    if (name == NULL || *name == '\0') {
        printf("SKIP no display (run under xvfb-run)\n");
        return 77;
    }
#endif
    vellum_host_surface_config config;
    memset(&config, 0, sizeof config);
    config.struct_size = sizeof config;
    config.width = WIDTH;
    config.height = HEIGHT;
    config.scale = 1.0F;
    vellum_host_surface* copied = NULL;
    if (vellum_host_surface_create(&config, &copied) != VELLUM_HOST_OK) return failed("a surface");
    if (!open_window(&config.metal_layer)) return failed("a window opens");
#if !defined(_WIN32)
    vellum_host_surface* refused = NULL;
    vellum_host_x11_window nowhere = {NULL, 1};
    vellum_host_surface_config broken = config;
    broken.metal_layer = &nowhere;
    if (vellum_host_surface_create(&broken, &refused) != VELLUM_HOST_ERROR_INVALID_ARGUMENT)
        return failed("a window without a display is refused");
#endif
    vellum_host_surface* direct = NULL;
    if (vellum_host_surface_create(&config, &direct) != VELLUM_HOST_OK)
        return failed("a surface on the window");
    vellum_host_surface_info info;
    memset(&info, 0, sizeof info);
    info.struct_size = sizeof info;
    if (vellum_host_surface_info_get(direct, &info) != VELLUM_HOST_OK || info.native_surface != 1U)
        return failed("the surface is the window's");

    vellum_host_app_config app_config;
    memset(&app_config, 0, sizeof app_config);
    app_config.struct_size = sizeof app_config;
    app_config.bundle = bundle;
    app_config.bundle_length = length;
    vellum_host_app* app = NULL;
    if (vellum_host_app_create(&app_config, &app) != VELLUM_HOST_OK) return failed("the application");

    vellum_host_image image;
    memset(&image, 0, sizeof image);
    image.struct_size = sizeof image;
    if (vellum_host_surface_render(copied, app) != VELLUM_HOST_OK ||
        vellum_host_surface_capture_rgba(copied, &image) != VELLUM_HOST_OK ||
        image.byte_count != SCREEN_BYTES) return failed("the expected picture");
    /* The control: before anything is drawn, the window must not show it. */
    const long before = different_pixels(&image);
    if (before < WIDTH * HEIGHT / 2) return failed("the empty window differs from the picture");
    if (vellum_host_surface_render(direct, app) != VELLUM_HOST_OK) return failed("drawing");
    long after = -1;
    for (int attempt = 0; attempt < 250; ++attempt) {
        after = different_pixels(&image);
        if (after == 0) break;
        wait_a_moment();
    }
    if (after != 0) {
        fprintf(stderr, "%ld of %d pixels differ\n", after, WIDTH * HEIGHT);
        return failed("the screen shows the picture");
    }

    const double drawn = time_frames(app, direct, 0);
    const double copies = time_frames(app, copied, 1);
    if (drawn < 0.0 || copies < 0.0) return failed("frames are drawn");
    printf("vellum-host-window-test: passed on %s, adapter \"%s\"; a %dx%d frame takes %.2f ms into the "
           "window and %.2f ms copied out\n", info.backend, info.adapter, WIDTH, HEIGHT, drawn, copies);

    if (vellum_host_surface_destroy(direct) != VELLUM_HOST_OK ||
        vellum_host_surface_destroy(copied) != VELLUM_HOST_OK ||
        vellum_host_app_destroy(app) != VELLUM_HOST_OK) return failed("everything is released");
    close_window();
    return 0;
}
