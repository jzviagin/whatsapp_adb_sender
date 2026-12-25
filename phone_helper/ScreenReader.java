import android.app.UiAutomation;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.accessibility.AccessibilityWindowInfo;
import java.io.BufferedReader;
import java.io.File;
import java.io.InputStreamReader;
import java.io.PrintStream;
import java.lang.reflect.Method;
import java.nio.file.Files;

/**
 * Keeps Android's own `uiautomator dump` code running, so a screen read does not pay for
 * its start-up and its fixed 1 s idle wait every time. Runs as the adb shell user and talks
 * only over stdin/stdout of the adb connection: no network port, nothing installed.
 *
 * Input, one per line:  dump IDLE_MS TIMEOUT_MS   (wait until the screen is still, then read)
 *                       keys IDLE_MS TIMEOUT_MS   (the same for the on-screen keyboard; one XML
 *                                                  document per keyboard window, joined)
 *                       tap X Y HOLD_MS           (touch the screen there; answers "OK 0")
 * Output:               "READY" once, then "OK BYTES\n" + XML, or "ERR message"
 * Ends when stdin closes (adb disconnected or the program on the computer ended).
 *
 * Build: phone_helper/build.sh
 */
public class ScreenReader {
    public static void main(String[] args) throws Exception {
        PrintStream out = System.out;
        System.setOut(System.err);      // nothing else may write into the protocol
        try {
            Class<?> wrapperClass = Class.forName("com.android.uiautomator.core.UiAutomationShellWrapper");
            Object wrapper = wrapperClass.getConstructor().newInstance();
            wrapperClass.getMethod("connect").invoke(wrapper);
            wrapperClass.getMethod("setCompressedLayoutHierarchy", boolean.class).invoke(wrapper, false);
            UiAutomation ui = (UiAutomation) wrapperClass.getMethod("getUiAutomation").invoke(wrapper);
            Method dump = Class.forName("com.android.uiautomator.core.AccessibilityNodeInfoDumper")
                    .getMethod("dumpWindowToFile", AccessibilityNodeInfo.class, File.class,
                               int.class, int.class, int.class);
            android.accessibilityservice.AccessibilityServiceInfo info = ui.getServiceInfo();
            info.flags |= android.accessibilityservice.AccessibilityServiceInfo.FLAG_RETRIEVE_INTERACTIVE_WINDOWS;
            ui.setServiceInfo(info);
            File file = new File(args[0]);
            out.print("READY\n");
            out.flush();
            BufferedReader in = new BufferedReader(new InputStreamReader(System.in));
            for (String line; (line = in.readLine()) != null; ) {
                try {
                    String[] p = line.trim().split(" ");
                    if (p[0].equals("tap")) {
                        tap(ui, Float.parseFloat(p[1]), Float.parseFloat(p[2]), Long.parseLong(p[3]));
                        out.print("OK 0\n");
                        out.flush();
                        continue;
                    }
                    try {
                        ui.waitForIdle(Long.parseLong(p[1]), Long.parseLong(p[2]));
                    } catch (java.util.concurrent.TimeoutException e) {
                        // never still (e.g. an animation): read it as it is
                    }
                    clearCache(ui);
                    java.io.ByteArrayOutputStream all = new java.io.ByteArrayOutputStream();
                    if (p[0].equals("keys")) {
                        for (AccessibilityWindowInfo w : ui.getWindows()) {
                            if (w.getType() == AccessibilityWindowInfo.TYPE_INPUT_METHOD && w.getRoot() != null)
                                all.write(read(dump, w.getRoot(), file));
                        }
                        if (all.size() == 0) throw new IllegalStateException("no keyboard on the screen");
                    } else {
                        AccessibilityNodeInfo root = ui.getRootInActiveWindow();
                        if (root == null) throw new IllegalStateException("no active window");
                        all.write(read(dump, root, file));
                    }
                    byte[] xml = all.toByteArray();
                    out.print("OK " + xml.length + "\n");
                    out.write(xml, 0, xml.length);
                } catch (Throwable e) {
                    out.print("ERR " + describe(e) + "\n");
                }
                out.flush();
            }
            file.delete();
        } catch (Throwable e) {
            out.print("ERR " + describe(e) + "\n");
            out.flush();
        }
        System.exit(0);
    }

    /** The same touch as `input tap`, without starting a program on the phone for each one. */
    private static void tap(UiAutomation ui, float x, float y, long holdMs) throws Exception {
        long down = android.os.SystemClock.uptimeMillis();
        touch(ui, down, android.view.MotionEvent.ACTION_DOWN, x, y);
        Thread.sleep(holdMs);
        touch(ui, down, android.view.MotionEvent.ACTION_UP, x, y);
    }

    private static void touch(UiAutomation ui, long down, int action, float x, float y) {
        android.view.MotionEvent e = android.view.MotionEvent.obtain(
                down, android.os.SystemClock.uptimeMillis(), action, x, y, 0);
        e.setSource(android.view.InputDevice.SOURCE_TOUCHSCREEN);
        boolean done = ui.injectInputEvent(e, false);
        e.recycle();
        if (!done) throw new IllegalStateException("the touch was not accepted");
    }

    private static byte[] read(Method dump, AccessibilityNodeInfo root, File file) throws Exception {
        file.delete();
        // rotation and size only affect labels / clipping of off-screen elements
        android.graphics.Rect r = new android.graphics.Rect();
        root.getBoundsInScreen(r);
        dump.invoke(null, root, file, 0, Math.max(r.right, 1), Math.max(r.bottom, 1));
        return Files.readAllBytes(file.toPath());
    }

    /** Never answer from remembered elements (method differs between Android versions). */
    private static void clearCache(UiAutomation ui) {
        try {
            UiAutomation.class.getMethod("clearCache").invoke(ui);             // Android 14+
            return;
        } catch (Throwable ignored) { }
        try {
            Class<?> c = Class.forName("android.view.accessibility.AccessibilityInteractionClient");
            for (Method m : c.getMethods()) {
                if (!m.getName().equals("clearCache")) continue;
                if (m.getParameterTypes().length == 0) {
                    m.invoke(c.getMethod("getInstance").invoke(null));         // up to Android 12
                } else {
                    Object id = UiAutomation.class.getMethod("getConnectionId").invoke(ui);
                    m.invoke(c.getMethod("getInstance").invoke(null), id);     // Android 13
                }
            }
        } catch (Throwable ignored) { }
    }

    private static String describe(Throwable e) {
        while (e.getCause() != null) e = e.getCause();
        return e.toString().replace('\n', ' ');
    }
}
