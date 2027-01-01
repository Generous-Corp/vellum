package com.vellum.render;

import android.view.Surface;

/** Binds the SDK's own Vulkan surface. The SDK looks these up by this name. */
public final class VellumGpuSurface {
    private VellumGpuSurface() {}
    public static native boolean nativeCreate(Surface surface, int width, int height, float scale);
    public static native void nativeResize(int width, int height);
    public static native void nativeDestroy();
}
