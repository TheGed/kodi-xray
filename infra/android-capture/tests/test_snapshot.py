"""Run the production Snapshot.java on a host JVM with small Android stubs."""

import argparse
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
SOURCES = {
    "android.os.Looper": """{
        private static final Looper MAIN = new Looper();
        public static boolean onMainThread;
        public static Looper getMainLooper() { return MAIN; }
        public static Looper myLooper() { return onMainThread ? MAIN : null; }
        public Thread getThread() { return Thread.currentThread(); }
    }""",
    "android.os.Handler": """{
        public static boolean interruptAfterPost;
        public Handler(Looper looper) {}
        public boolean post(Runnable callback) {
            callback.run();
            // Force abandonment after successful publication, without a wall-clock race.
            if (interruptAfterPost) Thread.currentThread().interrupt();
            return true;
        }
        public void removeCallbacks(Runnable callback) {}
    }""",
    "android.graphics.Bitmap": """{
        public enum Config { ARGB_8888 }
        public static int allocations, recycled, copies;
        private boolean released;
        public static Bitmap createBitmap(int width, int height, Config config) {
            allocations++;
            return new Bitmap();
        }
        public int getRowBytes() { return 1920 * 4; }
        public void copyPixelsToBuffer(java.nio.Buffer out) {
            if (released) throw new AssertionError("copied pixels after recycle");
            copies++;
        }
        public void recycle() {
            if (released) throw new AssertionError("recycled twice");
            released = true;
            recycled++;
        }
    }""",
    "android.view.PixelCopy": """{
        public static final int SUCCESS = 0, ERROR_SOURCE_NO_DATA = 3;
        public static boolean defer, failValidation;
        public static int status = SUCCESS;
        public static OnPixelCopyFinishedListener pending;
        public interface OnPixelCopyFinishedListener { void onPixelCopyFinished(int status); }
        public static void request(SurfaceView source, android.graphics.Bitmap bitmap,
                                   OnPixelCopyFinishedListener callback, android.os.Handler handler) {
            if (failValidation) source.failFocus = true;
            if (defer) pending = callback;
            else callback.onPixelCopyFinished(status);
        }
    }""",
    "android.view.View": """{
        public boolean failFocus;
        public boolean isShown() { return true; }
        public boolean hasWindowFocus() {
            if (failFocus) throw new IllegalStateException("surface lost");
            return true;
        }
    }""",
    "android.view.ViewGroup": """extends View {
        public int getChildCount() { return 1; }
        public View getChildAt(int index) { return new fixture.XBMCVideoView(); }
    }""",
    "android.view.SurfaceView": """extends View {
        public SurfaceHolder getHolder() { return new SurfaceHolder(); }
    }""",
    "android.view.SurfaceHolder": "{ public Surface getSurface() { return new Surface(); } }",
    "android.view.Surface": "{ public boolean isValid() { return true; } }",
    "android.content.res.Resources": """{
        public int getIdentifier(String name, String type, String pkg) { return 1; }
    }""",
    "android.app.Activity": """extends android.view.View {
        public boolean isFinishing() { return false; }
        public boolean isDestroyed() { return false; }
        public android.content.res.Resources getResources() { return new android.content.res.Resources(); }
        public String getPackageName() { return "fixture"; }
        public android.view.View findViewById(int id) { return new android.view.ViewGroup(); }
    }""",
    "fixture.XBMCVideoView": "extends android.view.SurfaceView {}",
    "fixture.Main": "extends android.app.Activity { public static Main MainActivity = new Main(); }",
    "RunSnapshot": """{
        private static void expect(String name, int got, int expected) {
            if (got != expected) throw new AssertionError(name + ": expected " + expected + ", got " + got);
        }

        public static void main(String[] args) throws Exception {
            String test = args[0];
            android.view.PixelCopy.defer = test.equals("late-success");
            android.os.Handler.interruptAfterPost = test.equals("success-before-abandonment");
            android.os.Looper.onMainThread = test.equals("ui-thread");
            android.view.PixelCopy.failValidation = test.equals("callback-exception");
            if (test.equals("no-data")) android.view.PixelCopy.status = android.view.PixelCopy.ERROR_SOURCE_NO_DATA;
            int actual = kodi.xray.Snapshot.check("fixture", java.nio.ByteBuffer.allocateDirect(4));
            expect("result", actual, Integer.parseInt(args[1]));
            if (android.view.PixelCopy.defer) {
                expect("PixelCopy still owns its target", android.graphics.Bitmap.recycled, 0);
                java.util.concurrent.CompletableFuture.runAsync(() ->
                    android.view.PixelCopy.pending.onPixelCopyFinished(android.view.PixelCopy.SUCCESS)).get();
            }
            if (android.os.Handler.interruptAfterPost && !Thread.interrupted()) {
                throw new AssertionError("waiter lost its interrupt flag");
            }
            expect("copies", android.graphics.Bitmap.copies, test.equals("success") ? 1 : 0);
            expect("allocations", android.graphics.Bitmap.allocations, test.equals("ui-thread") ? 0 : 1);
            expect("recycled", android.graphics.Bitmap.recycled, android.graphics.Bitmap.allocations);
        }
    }""",
}
CASES = {
    "success": 0,
    "no-data": -23,
    "callback-exception": -14,
    "late-success": -3,
    "success-before-abandonment": -3,
    "ui-thread": -2,
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ecj", type=Path, default=ROOT / "build" / "tools" / "ecj.jar")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="xray-snapshot-test-") as directory:
        output = Path(directory)
        paths = []
        for qualified_name, body in SOURCES.items():
            package, _, name = qualified_name.rpartition(".")
            source = output / (name + ".java")
            prefix = f"package {package};\n" if package else ""
            source.write_text(f"{prefix}public class {name} {body}", encoding="utf-8")
            paths.append(source)
        subprocess.run(["java", "-jar", args.ecj, "-1.8", "-proc:none", "-d", output,
                        ROOT / "Snapshot.java", *paths], check=True, timeout=15)
        failed = []
        for name, code in CASES.items():
            result = subprocess.run(["java", "-cp", output, "RunSnapshot", name, str(code)], timeout=10)
            if result.returncode:
                failed.append(name)
        if failed:
            raise SystemExit("Failed: " + ", ".join(failed))
    print(f"Snapshot host checks: {len(CASES)} passed")


if __name__ == "__main__":
    main()
