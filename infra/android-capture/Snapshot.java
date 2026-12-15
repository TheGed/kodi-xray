// SPDX-License-Identifier: GPL-2.0-or-later
package kodi.xray;

import android.app.Activity;
import android.graphics.Bitmap;
import android.os.Handler;
import android.os.Looper;
import android.view.PixelCopy;
import android.view.SurfaceView;
import android.view.View;
import android.view.ViewGroup;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

public final class Snapshot implements Runnable, PixelCopy.OnPixelCopyFinishedListener {
    private final CountDownLatch done = new CountDownLatch(1);
    private final Handler ui = new Handler(Looper.getMainLooper());
    private final String pkg;
    private volatile boolean expired;
    private int result = -1;
    private Bitmap image;
    private SurfaceView target;

    private Snapshot(String name) { pkg = name.replace('/', '.'); }

    public static int check(String name, java.nio.ByteBuffer out) {
        // Never wait on the thread that must deliver the result.
        if (Looper.myLooper() == Looper.getMainLooper()) return -2;
        Snapshot p = new Snapshot(name);
        try {
            if (p.ui.post(p) && p.done.await(1200, TimeUnit.MILLISECONDS)) {
                if (p.result == 0) {
                    try {
                        if (p.image.getRowBytes() != 1920 * 4) return -18;
                        p.image.copyPixelsToBuffer(out);
                    } finally {
                        p.image.recycle();
                        p.image = null;
                    }
                }
                return p.result;
            }
        } catch (InterruptedException ex) {
            Thread.currentThread().interrupt();
        }
        p.abandon();
        return -3;
    }

    private void abandon() {
        Bitmap discard = null;
        synchronized (this) {
            expired = true;
            // A pending PixelCopy still owns its target. Reclaim only a result
            // the callback already handed off, even if the wait lost the race.
            if (result == 0) {
                discard = image;
                image = null;
            }
        }
        ui.removeCallbacks(this);
        if (discard != null) discard.recycle();
    }

    private void finish(int code) {
        Bitmap discard = null;
        synchronized (this) {
            result = code;
            if (code != 0 || expired) {
                discard = image;
                image = null;
            }
        }
        target = null;
        if (discard != null) discard.recycle();
        done.countDown();
    }

    @Override public void run() {
        if (expired) return;
        try {
            ClassLoader host = Looper.getMainLooper().getThread().getContextClassLoader();
            Class<?> main = host.loadClass(pkg + ".Main");
            Activity a = (Activity)main.getField("MainActivity").get(null);
            if (a == null || !a.hasWindowFocus() || a.isFinishing() || a.isDestroyed()) {
                finish(-5); return;
            }
            int id = a.getResources().getIdentifier("VideoLayout", "id", a.getPackageName());
            View layout = id == 0 ? null : a.findViewById(id);
            if (!(layout instanceof ViewGroup)) { finish(-6); return; }
            ViewGroup group = (ViewGroup)layout;
            for (int i = 0; i < group.getChildCount(); i++) {
                View child = group.getChildAt(i);
                if (child instanceof SurfaceView && child.getClass().getName().equals(pkg + ".XBMCVideoView")
                        && child.isShown() && ((SurfaceView)child).getHolder().getSurface().isValid()) {
                    if (target != null) { finish(-7); return; }
                    target = (SurfaceView)child;
                }
            }
            if (target == null || expired) { finish(-8); return; }
            image = Bitmap.createBitmap(1920, 1080, Bitmap.Config.ARGB_8888);
            PixelCopy.request(target, image, this, ui);
        } catch (ReflectiveOperationException | LinkageError e) {
            finish(-4);
        } catch (RuntimeException | OutOfMemoryError e) {
            finish(-9);
        }
    }

    @Override public void onPixelCopyFinished(int status) {
        int code = -13;
        try {
            if (status != PixelCopy.SUCCESS) code = -20 - status;
            else if (!expired && target.isShown() && target.hasWindowFocus() &&
                     target.getHolder().getSurface().isValid()) {
                // The waiting thread copies to native memory. A late UI callback
                // never owns a pointer into a closed or reused VFS stream.
                code = 0;
            }
        } catch (RuntimeException e) {
            code = -14;
        } finally {
            finish(code);
        }
    }
}
