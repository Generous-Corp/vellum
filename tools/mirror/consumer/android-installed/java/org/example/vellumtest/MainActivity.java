package org.example.vellumtest;

import android.app.Activity;
import android.graphics.PixelFormat;
import android.hardware.HardwareBuffer;
import android.media.ImageReader;
import android.os.Bundle;
import android.os.SystemClock;
import android.util.Log;
import android.view.MotionEvent;
import android.view.Surface;
import android.view.SurfaceHolder;
import android.view.SurfaceView;
import com.vellum.VellumFileProvider;
import com.vellum.VellumPermissions;
import com.vellum.render.VellumGpuSurface;

/** Shows one Vellum scene. The runner reads the log lines and the screen. */
public final class MainActivity extends Activity implements SurfaceHolder.Callback {
    private static final String TAG = "VellumTest";
    private static final long BURST_LIMIT_MS = 30000;
    private SurfaceView view;
    private int sizes;

    // Registered by the app's own JNI_OnLoad; none of these has a Java_ export.
    private static native String nativeCheckHooks(int stage);
    private static native boolean nativePrepare(String fontDirectory, boolean wrongColour);
    private static native void nativeSurfaceCreated(Surface surface, int width, int height, float density);
    private static native void nativeSurfaceResized(int width, int height, float density);
    private static native void nativeSurfaceDestroyed();
    private static native void nativePause();
    private static native void nativeResume();
    private static native int nativeFrames();
    private static native boolean nativeInBurst();
    private static native void nativeTouch(int action, float x, float y);

    static {
        System.loadLibrary("vellum_installed_test");
    }

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        Log.i(TAG, "libraries loaded=true");
        Log.i(TAG, "hooks before " + nativeCheckHooks(0));
        VellumFileProvider.nativeInitAssets(getApplicationContext());
        VellumFileProvider.nativeSetAppDataDir(getFilesDir().getAbsolutePath());
        VellumPermissions.nativeOnPermissionResult(0, true);
        Log.i(TAG, "hooks after " + nativeCheckHooks(1));

        boolean ready = nativePrepare(getFilesDir() + "/fonts",
            getIntent().getBooleanExtra("wrong_colour", false));
        Log.i(TAG, "prepare ok=" + ready);

        // The SDK draws only after nativePrepare has registered the Dawn bootstrap.
        ImageReader reader = ImageReader.newInstance(256, 256, PixelFormat.RGBA_8888, 3,
            HardwareBuffer.USAGE_GPU_COLOR_OUTPUT | HardwareBuffer.USAGE_GPU_SAMPLED_IMAGE);
        boolean created = VellumGpuSurface.nativeCreate(reader.getSurface(), 256, 256, 1.0f);
        VellumGpuSurface.nativeResize(128, 192);
        VellumGpuSurface.nativeDestroy();
        reader.close();
        Log.i(TAG, "sdk-surface created=" + created);

        view = new SurfaceView(this);
        view.getHolder().addCallback(this);
        setContentView(view);
    }

    private float density() {
        return getResources().getDisplayMetrics().density;
    }

    @Override public void surfaceCreated(SurfaceHolder holder) {
        nativeSurfaceCreated(holder.getSurface(), view.getWidth(), view.getHeight(), density());
    }

    @Override public void surfaceChanged(SurfaceHolder holder, int format, int width, int height) {
        nativeSurfaceResized(width, height, density());
        // A rotation can pass through a size that lasts a fraction of a second.
        int size = ++sizes;
        view.postDelayed(() -> {
            if (size != sizes) return;
            int[] origin = new int[2];
            view.getLocationOnScreen(origin);
            Log.i(TAG, "layout x=" + origin[0] + " y=" + origin[1] + " width=" + width
                + " height=" + height + " density=" + density());
            checkIdle(size, SystemClock.uptimeMillis() + BURST_LIMIT_MS);
        }, 1000);
    }

    /** Once the burst has ended, however slow the GPU is, the loop must stay silent. */
    private void checkIdle(int size, long deadline) {
        if (size != sizes) return;
        if (nativeInBurst()) {
            if (SystemClock.uptimeMillis() > deadline) {
                Log.i(TAG, "error the burst did not end in " + BURST_LIMIT_MS / 1000 + " seconds");
                return;
            }
            view.postDelayed(() -> checkIdle(size, deadline), 250);
            return;
        }
        view.postDelayed(() -> {
            int before = nativeFrames();
            view.postDelayed(() -> Log.i(TAG, "idle frames=" + (nativeFrames() - before)), 1000);
        }, 500);
    }

    /** Returns only once the native side has let go of the window. */
    @Override public void surfaceDestroyed(SurfaceHolder holder) {
        ++sizes;
        nativeSurfaceDestroyed();
    }

    @Override protected void onPause() {
        nativePause();
        super.onPause();
    }

    @Override protected void onResume() {
        super.onResume();
        nativeResume();
    }

    @Override public boolean onTouchEvent(MotionEvent event) {
        int[] origin = new int[2];
        view.getLocationOnScreen(origin);
        nativeTouch(event.getActionMasked(), event.getRawX() - origin[0], event.getRawY() - origin[1]);
        return true;
    }
}
