package com.vellum;

/** The SDK's native name for the result of a permission request. */
public final class VellumPermissions {
    public static native void nativeOnPermissionResult(int permission, boolean granted);
}
