package com.vellum;

import android.content.Context;

/** The SDK's native names for assets and the app's private directory. */
public final class VellumFileProvider {
    public static native void nativeInitAssets(Context context);
    public static native void nativeSetAppDataDir(String directory);
}
