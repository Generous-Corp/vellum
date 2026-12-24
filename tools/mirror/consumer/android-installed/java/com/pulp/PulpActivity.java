package com.pulp;

/** Binds the SDK's permission-result hook. The SDK looks it up by this name. */
public final class PulpActivity {
    public native void nativeOnPermissionResult(int permission, boolean granted);
}
