#pragma once

// This header is force-included for every Android canary translation unit. The
// architecture macros come from the compiler's effective target, so a host
// target selected through the NDK driver records "not-android" instead.
#if defined(__ANDROID__) && defined(__aarch64__)
#define VELLUM_ANDROID_OBJECT_TARGET "aarch64"
#elif defined(__ANDROID__) && defined(__x86_64__)
#define VELLUM_ANDROID_OBJECT_TARGET "x86_64"
#else
#define VELLUM_ANDROID_OBJECT_TARGET "not-android"
#endif

#if defined(__ELF__)
__attribute__((used, section(".vellum.android.target"), visibility("hidden")))
static const char vellum_android_object_target[] = VELLUM_ANDROID_OBJECT_TARGET;
#endif
