package org.example.vellumtest;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Color;
import android.os.Bundle;
import android.util.Log;
import android.view.Surface;
import android.view.SurfaceHolder;
import android.view.SurfaceView;

/** Draws a View tree through the SDK's window host. The runner sends a "step" for each check. */
public final class HostActivity extends Activity implements SurfaceHolder.Callback {
    private static final String TAG = "VellumTest";
    private SurfaceView view;
    private boolean hasTree;

    private static native void nativeStart();
    private static native void nativeSurface(Surface surface, int width, int height, float density);
    private static native void nativeSurfaceDestroyed();
    private static native void nativeTree();
    private static native void nativeResume();
    private static native void nativePause();
    private static native void nativeAnimate(boolean on);
    private static native void nativeDropNextPaint();
    private static native void nativeReattach();
    private static native int nativePaints();
    private static native byte[] nativeCapture();

    static {
        System.loadLibrary("vellum_installed_test");
    }

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        Log.i(TAG, "libraries loaded=true");
        nativeStart();
        view = new SurfaceView(this);
        view.getHolder().addCallback(this);
        setContentView(view);
    }

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        String step = intent.getStringExtra("step");
        if ("drop".equals(step)) {
            nativeDropNextPaint();
            view.postDelayed(() -> {
                nativeReattach();
                check();
            }, 500);
        } else if ("recreate".equals(step)) {
            nativeTree();
            check();
        } else if ("animate".equals(step)) {
            nativeAnimate(true);
        }
    }

    /** Once drawing has settled, reports whether the host stays idle and what it drew. */
    private void check() {
        nativeAnimate(false);
        view.postDelayed(() -> {
            int before = nativePaints();
            view.postDelayed(() -> {
                Log.i(TAG, "host-idle paints=" + (nativePaints() - before));
                byte[] png = nativeCapture();
                Bitmap image = BitmapFactory.decodeByteArray(png, 0, png.length);
                if (image == null) {
                    Log.i(TAG, "error capture bytes=" + png.length);
                    return;
                }
                int w = image.getWidth();
                int h = image.getHeight();
                Log.i(TAG, "host-pixels width=" + w + " height=" + h
                    + " colours=" + colour(image, w / 10, h / 10) + ";" + colour(image, w * 9 / 10, h / 10)
                    + ";" + colour(image, w / 10, h * 9 / 10) + ";" + colour(image, w * 9 / 10, h * 9 / 10));
            }, 1000);
        }, 1500);
    }

    private static String colour(Bitmap image, int x, int y) {
        int c = image.getPixel(x, y);
        return Color.red(c) + "," + Color.green(c) + "," + Color.blue(c);
    }

    @Override public void surfaceCreated(SurfaceHolder holder) {}

    @Override public void surfaceChanged(SurfaceHolder holder, int format, int width, int height) {
        float density = getResources().getDisplayMetrics().density;
        nativeSurface(holder.getSurface(), width, height, density);
        int[] origin = new int[2];
        view.getLocationOnScreen(origin);
        Log.i(TAG, "layout x=" + origin[0] + " y=" + origin[1] + " width=" + width
            + " height=" + height + " density=" + density);
        if (hasTree) {
            check();
            return;
        }
        // The first surface arrives before there is a tree to draw.
        hasTree = true;
        view.postDelayed(() -> {
            nativeTree();
            check();
        }, 500);
    }

    @Override public void surfaceDestroyed(SurfaceHolder holder) {
        nativeSurfaceDestroyed();
    }

    @Override protected void onResume() {
        super.onResume();
        nativeResume();
    }

    @Override protected void onPause() {
        nativePause();
        super.onPause();
    }
}
