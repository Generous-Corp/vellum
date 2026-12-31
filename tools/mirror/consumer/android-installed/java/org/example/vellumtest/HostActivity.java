package org.example.vellumtest;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Color;
import android.graphics.PixelFormat;
import android.media.ImageReader;
import android.os.Bundle;
import android.os.SystemClock;
import android.util.Log;
import android.view.MotionEvent;
import android.view.Surface;
import android.view.SurfaceHolder;
import android.view.SurfaceView;
import android.view.View;

/** Draws a View tree through the SDK's window host. The runner sends a "step" for each check. */
public final class HostActivity extends Activity implements SurfaceHolder.Callback {
    private static final String TAG = "VellumTest";
    private SurfaceView view;
    private boolean hasTree;
    private int sizes;

    private static native void nativeStart();
    private static native void nativeSurface(Surface surface, int width, int height, float density);
    private static native void nativeSurfaceDestroyed();
    private static native void nativeTree();
    private static native void nativeResume();
    private static native void nativePause();
    private static native void nativeAnimate(boolean on);
    private static native void nativeDropNextPaint();
    private static native void nativeReattach();
    private static native void nativeThrowNextPaint();
    private static native void nativeCloseInLayout();
    private static native void nativeSwapSurface(Surface surface);
    private static native void nativeLoseGpu();
    private static native int nativeKeepLosingGpu(boolean inFrame, boolean afterFrame);
    private static native boolean nativeTouch(MotionEvent event);
    private static native void nativeDesign();
    private static native void nativeMainThread();
    private static native int nativePaints();
    private static native int nativePaintsOnSurface();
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
        view.setOnTouchListener((target, event) -> nativeTouch(event));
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
        } else if ("throw".equals(step)) {
            view.postDelayed(() -> {
                nativeThrowNextPaint();
                check();
            }, 500);
        } else if ("close-in-layout".equals(step)) {
            nativeCloseInLayout();
            nativeTree();
            check();
        } else if ("lose-gpu".equals(step)) {
            // Android resumes the Activity right after this call, and that repaints too.
            view.postDelayed(() -> {
                nativeLoseGpu();
                check();
            }, 500);
        } else if ("keep-losing-gpu".equals(step)) {
            view.postDelayed(() -> keepLosingGpu(false), 500);
        } else if ("keep-losing-shown-gpu".equals(step)) {
            view.postDelayed(() -> keepLosingGpu(true), 500);
        } else if ("animate".equals(step)) {
            nativeAnimate(true);
        } else if ("touch".equals(step)) {
            nativeMainThread();
            nativeDesign();
        } else if ("two-fingers".equals(step)) {
            int second = 1 << MotionEvent.ACTION_POINTER_INDEX_SHIFT;
            send(MotionEvent.ACTION_DOWN, 0.4f);
            send(MotionEvent.ACTION_POINTER_DOWN | second, 0.4f, 0.6f);
            send(MotionEvent.ACTION_MOVE, 0.4f, 0.7f);
            send(MotionEvent.ACTION_POINTER_UP, 0.4f, 0.7f);
            send(MotionEvent.ACTION_CANCEL, 0.7f);
        } else if ("hide".equals(step)) {
            // Hidden while its surface stays, as behind a dialog. Android resumes the
            // Activity right after this call, so hide it once that is over.
            view.postDelayed(this::hideForAMoment, 200);
        } else if ("lose-surface".equals(step)) {
            // The surface goes away and comes back while the Activity stays in front.
            send(MotionEvent.ACTION_DOWN, 0.5f);
            view.setVisibility(View.GONE);
            view.postDelayed(() -> view.setVisibility(View.VISIBLE), 500);
        } else if ("swap-surface".equals(step)) {
            send(MotionEvent.ACTION_DOWN, 0.5f);
            try (ImageReader other = ImageReader.newInstance(view.getWidth(), view.getHeight(),
                    PixelFormat.RGBA_8888, 2)) {
                nativeSwapSurface(other.getSurface());
            }
            send(MotionEvent.ACTION_UP, 0.5f);
        } else if ("hold".equals(step)) {
            send(MotionEvent.ACTION_DOWN, 0.5f);
        }
    }

    /** Sends one event with a finger at each given fraction of the view, both across and down. */
    private void send(int action, float... at) {
        // The finger left when two become one is the second.
        int first = action == MotionEvent.ACTION_CANCEL ? 1 : 0;
        MotionEvent.PointerProperties[] fingers = new MotionEvent.PointerProperties[at.length];
        MotionEvent.PointerCoords[] places = new MotionEvent.PointerCoords[at.length];
        for (int i = 0; i < at.length; i++) {
            fingers[i] = new MotionEvent.PointerProperties();
            fingers[i].id = first + i;
            fingers[i].toolType = MotionEvent.TOOL_TYPE_FINGER;
            places[i] = new MotionEvent.PointerCoords();
            places[i].x = view.getWidth() * at[i];
            places[i].y = view.getHeight() * at[i];
            places[i].pressure = 1;
        }
        long now = SystemClock.uptimeMillis();
        MotionEvent event = MotionEvent.obtain(now, now, action, at.length, fingers, places,
            0, 0, 1, 1, 0, 0, 0, 0);
        if (!view.dispatchTouchEvent(event)) Log.i(TAG, "error touch refused action=" + action);
        event.recycle();
    }

    /** The host must stop starting a GPU that never lasts, and start it again once shown. */
    private void keepLosingGpu(boolean afterFrame) {
        nativeKeepLosingGpu(!afterFrame, afterFrame);
        nativeAnimate(true);
        view.postDelayed(() -> {
            int before = nativePaints();
            view.postDelayed(() -> {
                Log.i(TAG, "host-gpu-lost gpus=" + nativeKeepLosingGpu(false, false)
                    + " paints=" + (nativePaints() - before));
                nativeAnimate(false);
                nativePause();
                nativeResume();
                check();
            }, 1000);
        }, 4000);
    }

    private void hideForAMoment() {
        send(MotionEvent.ACTION_DOWN, 0.5f);
        nativeAnimate(true);
        nativePause();
        int before = nativePaints();
        view.postDelayed(() -> {
            Log.i(TAG, "host-hidden paints=" + (nativePaints() - before));
            nativeAnimate(false);
            nativeResume();
        }, 500);
    }

    /** Once drawing has settled, reports whether the host stays idle and what it drew. */
    private void check() {
        nativeAnimate(false);
        view.postDelayed(() -> {
            int before = nativePaints();
            view.postDelayed(() -> {
                Log.i(TAG, "host-idle paints=" + (nativePaints() - before)
                    + " drawn=" + (nativePaintsOnSurface() > 0));  // before the capture draws one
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
        // A rotation can pass through a size that lasts a fraction of a second.
        int size = ++sizes;
        view.postDelayed(() -> {
            if (size == sizes) settle(width, height, density);
        }, 1000);
    }

    private void settle(int width, int height, float density) {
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
        ++sizes;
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
