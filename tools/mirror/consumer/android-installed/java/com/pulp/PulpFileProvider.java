package com.pulp;

import android.content.Context;

/** Binds the SDK's asset and data-directory hooks. The SDK looks them up by this name. */
public final class PulpFileProvider {
    public native void nativeInitAssets(Context context);
    public native void nativeSetAppDataDir(String directory);
}
