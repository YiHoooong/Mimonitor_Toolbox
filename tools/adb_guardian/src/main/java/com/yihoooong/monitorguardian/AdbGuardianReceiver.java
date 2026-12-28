package com.yihoooong.monitorguardian;

import android.app.AlarmManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.IBinder;
import android.os.Parcel;
import android.os.ServiceManager;
import android.provider.Settings;
import android.util.Log;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.util.ArrayDeque;
import java.util.Iterator;
import java.util.concurrent.atomic.AtomicLong;
import java.util.function.Supplier;

public class AdbGuardianReceiver extends BroadcastReceiver {
    private static final String TAG = "AdbGuardian";
    private static final String TVSERVICE_NAME = "TvService";
    private static final String TVSERVICE_DESCRIPTOR = "mitv.internal.ITvService";
    private static final int TRANSACTION_RUN_SYSTEM_COMMAND = 3;
    private static final long MIN_ADBD_RESTART_INTERVAL_MS = 60 * 1000;
    private static final long CHECK_DEBOUNCE_MS = 2 * 1000;
    private static final String ADB_PORT = "5555";
    private static final String APPCONTROL_MASK = "-134250497";
    private static final Object CHECK_LOCK = new Object();
    private static long lastAdbdRestartMs = 0;
    private static long lastCheckStartMs = 0;
    private static long checkStartMs = 0;
    private static boolean checkInProgress = false;
    private static boolean initialTvServiceRepairDone = false;
    private static final String ACCESSIBILITY_COMPONENT =
        "com.yihoooong.monitorguardian/com.yihoooong.monitorguardian.AdbGuardianAccessibilityService";
    public static final String ACTION_KEEP_ALIVE = "com.yihoooong.monitorguardian.ACTION_KEEP_ALIVE";

    private static final String TRACE_FILE_NAME = "guardian.log";
    private static final long TRACE_MAX_BYTES = 2 * 1024 * 1024;
    private static final int TRACE_KEEP_TAIL_LINES = 1000;
    private static final String TRACE_TRUNCATED_MARKER = "... [truncated: kept newest lines]";
    /** Cached log size; -1 = unknown (re-read from disk). */
    private static final AtomicLong sLogSize = new AtomicLong(-1);
    /** Per-thread buffer so one check writes the log with a single open/close. */
    private static final ThreadLocal<StringBuilder> sPendingTrace =
        ThreadLocal.withInitial(new Supplier<StringBuilder>() {
            @Override
            public StringBuilder get() {
                return new StringBuilder();
            }
        });

    @Override
    public void onReceive(Context context, Intent intent) {
        String action = intent != null ? intent.getAction() : null;
        Log.d(TAG, "onReceive action: " + action);
        appendTrace(context, "receiver action=" + action);

        // Always force-enable ADB immediately on any trigger
        checkAndEnableAdb(context);

        // On boot or keep-alive, start the persistent service + schedule alarm backup
        startGuardianService(context);
        scheduleGuardian(context);
    }

    /**
     * Start the persistent ADB monitoring service.
     */
    public static void startGuardianService(Context context) {
        try {
            Intent serviceIntent = new Intent(context, AdbGuardianService.class);
            context.startService(serviceIntent);
            Log.d(TAG, "Started AdbGuardianService");
        } catch (Exception e) {
            Log.e(TAG, "Failed to start service: " + e.getMessage(), e);
        }
    }

    /**
     * Force-enable ADB debugging (USB + WiFi) and repair the TCP port settings.
     * Only restart adbd when settings/properties are actually broken. Local
     * loopback probing is useful for traces, but it is not reliable enough on
     * MiTV to decide that adbd should be restarted.
     */
    public static void checkAndEnableAdb(Context context) {
        long now = System.currentTimeMillis();
        synchronized (CHECK_LOCK) {
            if (checkInProgress) {
                appendTrace(context, "check skipped=busy");
                flushTrace(context);
                return;
            }
            if (now - lastCheckStartMs < CHECK_DEBOUNCE_MS) {
                appendTrace(context, "check skipped=debounce");
                return;
            }
            checkInProgress = true;
            lastCheckStartMs = now;
        }

        checkStartMs = now;
        try {
            appendTrace(context, "check start");
            ensureAccessibilityEnabled(context);
            boolean adbStateChanged = false;

            // 1. Force enable developer settings
            int devEnabled = Settings.Global.getInt(context.getContentResolver(), "development_settings_enabled", 0);
            if (devEnabled != 1) {
                Settings.Global.putInt(context.getContentResolver(), "development_settings_enabled", 1);
                adbStateChanged = true;
                Log.d(TAG, "Forced development_settings_enabled = 1");
            }

            // 2. Force enable USB ADB
            int adbEnabled = Settings.Global.getInt(context.getContentResolver(), Settings.Global.ADB_ENABLED, 0);
            if (adbEnabled != 1) {
                Settings.Global.putInt(context.getContentResolver(), Settings.Global.ADB_ENABLED, 1);
                adbStateChanged = true;
                Log.d(TAG, "Forced adb_enabled = 1");
            }

            String servicePort = getSystemProperty("service.adb.tcp.port");
            String persistPort = getSystemProperty("persist.adb.tcp.port");
            String appControlMask = getSystemProperty("persist.appcontrol_w_mask");
            String adbdState = getSystemProperty("init.svc.adbd");
            boolean tcpListening = isLocalTcpPortOpen(Integer.parseInt(ADB_PORT), 350);
            boolean servicePortWrong = servicePort.length() > 0 && !ADB_PORT.equals(servicePort);
            boolean persistPortWrong = persistPort.length() > 0 && !ADB_PORT.equals(persistPort);
            boolean maskWrong = appControlMask.length() > 0 && !APPCONTROL_MASK.equals(appControlMask);
            boolean adbdNotRunning = adbdState.length() > 0 && !"running".equals(adbdState);
            boolean needsTvService = !initialTvServiceRepairDone || adbStateChanged ||
                servicePortWrong || persistPortWrong || maskWrong || adbdNotRunning;
            boolean needsAdbdRestart = adbStateChanged || servicePortWrong || adbdNotRunning;

            appendTrace(context,
                "state dev=" + devEnabled +
                " adb=" + adbEnabled +
                " tcp=" + tcpListening +
                " service_port=" + servicePort +
                " persist_port=" + persistPort +
                " adbd=" + adbdState +
                " mask=" + appControlMask);

            if (needsTvService) {
                // Settings.Global alone doesn't start the TCP listener.
                if (needsAdbdRestart) {
                    appendTrace(context,
                        "restart reason adbd_not_running=" + adbdNotRunning +
                        " service_port_wrong=" + servicePortWrong);
                    forceAdbTcpDaemon();
                }
                forceAdbThroughTvService(context, needsAdbdRestart);
            } else {
                appendTrace(context, "already ok");
            }
            appendTrace(context, "check ok duration_ms=" + (System.currentTimeMillis() - checkStartMs));

        } catch (SecurityException e) {
            appendTrace(context, "check security error=" + e.getMessage());
            Log.e(TAG, "SecurityException: grant WRITE_SECURE_SETTINGS with:\n" +
                    "adb shell pm grant com.yihoooong.monitorguardian android.permission.WRITE_SECURE_SETTINGS", e);
        } catch (Exception e) {
            appendTrace(context, "check error=" + e.getMessage());
            Log.e(TAG, "Failed to check/enable ADB: " + e.getMessage(), e);
        } finally {
            flushTrace(context);
            synchronized (CHECK_LOCK) {
                checkInProgress = false;
            }
        }
    }

    public static void ensureAccessibilityEnabled(Context context) {
        try {
            String enabledServices = Settings.Secure.getString(
                context.getContentResolver(),
                "enabled_accessibility_services"
            );
            if (enabledServices == null || enabledServices.length() == 0) {
                enabledServices = ACCESSIBILITY_COMPONENT;
            } else if (!containsColonSeparated(enabledServices, ACCESSIBILITY_COMPONENT)) {
                enabledServices = enabledServices + ":" + ACCESSIBILITY_COMPONENT;
            }

            Settings.Secure.putString(
                context.getContentResolver(),
                "enabled_accessibility_services",
                enabledServices
            );
            Settings.Secure.putInt(context.getContentResolver(), "accessibility_enabled", 1);
            appendTrace(context, "accessibility enabled");
        } catch (Throwable t) {
            appendTrace(context, "accessibility enable failed=" + t.getMessage());
            Log.w(TAG, "Failed to enable accessibility service: " + t.getMessage(), t);
        }
    }

    private static boolean containsColonSeparated(String list, String item) {
        int start = 0;
        while (start <= list.length()) {
            int end = list.indexOf(':', start);
            if (end < 0) end = list.length();
            if (item.equals(list.substring(start, end))) {
                return true;
            }
            start = end + 1;
        }
        return false;
    }

    /**
     * Ensure the ADB TCP daemon is actually listening on port 5555.
     * Writing Settings.Global alone does NOT restart the daemon.
     */
    private static void forceAdbTcpDaemon() {
        try {
            String currentPort = getSystemProperty("service.adb.tcp.port");
            if (!ADB_PORT.equals(currentPort)) {
                Runtime.getRuntime().exec(new String[]{
                    "setprop", "service.adb.tcp.port", ADB_PORT
                }).waitFor();
                Log.d(TAG, "Set service.adb.tcp.port = " + ADB_PORT);

                Runtime.getRuntime().exec(new String[]{
                    "setprop", "ctl.restart", "adbd"
                }).waitFor();
                Log.d(TAG, "Restarted adbd daemon");
            }
        } catch (Exception e) {
            // Expected for non-system apps — setprop ctl.restart needs root/system
            Log.w(TAG, "Cannot force ADB TCP (expected): " + e.getMessage());
        }
    }

    /**
     * Use Xiaomi/MTK TvService's runSystemCommand transaction. This is the same
     * path used by "service call TvService 3 s16 ..." in the desktop scripts.
     */
    private static void forceAdbThroughTvService(Context context, boolean requestRestart) {
        long now = System.currentTimeMillis();
        boolean allowRestart = requestRestart && now - lastAdbdRestartMs > MIN_ADBD_RESTART_INTERVAL_MS;
        String script =
            "settings${IFS}put${IFS}global${IFS}development_settings_enabled${IFS}1;" +
            "settings${IFS}put${IFS}global${IFS}adb_enabled${IFS}1;" +
            "setprop${IFS}service.adb.tcp.port${IFS}" + ADB_PORT + ";" +
            "setprop${IFS}persist.adb.tcp.port${IFS}" + ADB_PORT + ";" +
            "setprop${IFS}persist.appcontrol_w_mask${IFS}" + APPCONTROL_MASK +
            (allowRestart ? ";setprop${IFS}ctl.restart${IFS}adbd" : "");
        String command = "sh -c " + script;

        if (runTvServiceCommand(context, command)) {
            initialTvServiceRepairDone = true;
            if (allowRestart) {
                lastAdbdRestartMs = now;
            }
            appendTrace(context, "adbd restart=" + allowRestart + " requested=" + requestRestart);
            Log.d(TAG, "TvService command submitted to force ADB TCP");
        } else {
            Log.w(TAG, "TvService command failed or TvService unavailable");
        }
    }

    private static boolean runTvServiceCommand(Context context, String command) {
        Parcel data = null;
        Parcel reply = null;
        try {
            IBinder tvService = ServiceManager.getService(TVSERVICE_NAME);
            if (tvService == null) {
                Log.w(TAG, "TvService binder is null");
                return false;
            }

            data = Parcel.obtain();
            reply = Parcel.obtain();
            data.writeInterfaceToken(TVSERVICE_DESCRIPTOR);
            data.writeString(command);
            boolean transacted = tvService.transact(TRANSACTION_RUN_SYSTEM_COMMAND, data, reply, 0);
            if (!transacted) {
                appendTrace(context, "tvservice transact false");
                return false;
            }

            reply.readException();
            boolean ok = reply.readInt() != 0;
            appendTrace(context, "tvservice result=" + ok);
            return ok;
        } catch (Throwable t) {
            appendTrace(context, "tvservice error=" + t.getMessage());
            Log.w(TAG, "runTvServiceCommand failed: " + t.getMessage(), t);
            return false;
        } finally {
            if (reply != null) reply.recycle();
            if (data != null) data.recycle();
        }
    }

    public static boolean pingTvService(Context context) {
        return runTvServiceCommand(context, "sh -c true");
    }

    public static void appendTrace(Context context, String message) {
        if (context == null) {
            Log.d(TAG, "trace: " + message);
            return;
        }
        String line = System.currentTimeMillis() + " " + message + "\n";
        sPendingTrace.get().append(line);
        // Outside a check cycle, write immediately. Inside one, flushTrace() in
        // checkAndEnableAdb's finally block writes everything in one go.
        boolean inCheck;
        synchronized (CHECK_LOCK) {
            inCheck = checkInProgress;
        }
        if (!inCheck) {
            flushTrace(context);
        }
    }

    public static void flushTrace(Context context) {
        StringBuilder pending = sPendingTrace.get();
        if (pending.length() == 0) return;
        if (context == null) {
            Log.d(TAG, "trace: " + pending);
            pending.setLength(0);
            return;
        }
        try {
            byte[] bytes = pending.toString().getBytes("UTF-8");
            pending.setLength(0);
            synchronized (sLogSize) {
                File file = context.getFileStreamPath(TRACE_FILE_NAME);
                long size = sLogSize.get();
                if (size < 0) size = file.length();
                if (size + bytes.length > TRACE_MAX_BYTES) {
                    size = rotateTrace(file);
                }
                FileOutputStream out = context.openFileOutput(TRACE_FILE_NAME, Context.MODE_APPEND);
                try {
                    out.write(bytes);
                } finally {
                    out.close();
                }
                sLogSize.set(size + bytes.length);
            }
        } catch (Throwable t) {
            sLogSize.set(-1);
            Log.w(TAG, "trace failed: " + t.getMessage());
        }
    }

    /** Keep only the newest TRACE_KEEP_TAIL_LINES lines. Returns new file size. */
    private static long rotateTrace(File file) {
        try {
            ArrayDeque<String> tail = new ArrayDeque<String>();
            java.io.BufferedReader reader = new java.io.BufferedReader(
                new java.io.InputStreamReader(new FileInputStream(file), "UTF-8"));
            try {
                String l;
                while ((l = reader.readLine()) != null) {
                    tail.addLast(l);
                    if (tail.size() > TRACE_KEEP_TAIL_LINES) tail.removeFirst();
                }
            } finally {
                reader.close();
            }

            File tmp = new File(file.getParentFile(), TRACE_FILE_NAME + ".tmp");
            StringBuilder sb = new StringBuilder();
            sb.append(TRACE_TRUNCATED_MARKER).append('\n');
            Iterator<String> it = tail.iterator();
            while (it.hasNext()) sb.append(it.next()).append('\n');
            sb.append(System.currentTimeMillis()).append(' ').append("trace rotated, kept ")
                .append(tail.size()).append(" lines").append('\n');
            byte[] data = sb.toString().getBytes("UTF-8");
            FileOutputStream out = new FileOutputStream(tmp);
            try {
                out.write(data);
            } finally {
                out.close();
            }
            if (!tmp.renameTo(file)) {
                file.delete();
                if (!tmp.renameTo(file)) {
                    throw new IOException("rename failed");
                }
            }
            return data.length;
        } catch (Throwable t) {
            Log.w(TAG, "trace rotate failed: " + t.getMessage());
            file.delete();
            return 0;
        }
    }

    private static String getSystemProperty(String key) {
        try {
            Process p = Runtime.getRuntime().exec(new String[]{"getprop", key});
            java.io.BufferedReader reader = new java.io.BufferedReader(
                new java.io.InputStreamReader(p.getInputStream()));
            String value = reader.readLine();
            reader.close();
            p.waitFor();
            return value != null ? value.trim() : "";
        } catch (Exception e) {
            return "";
        }
    }

    private static boolean isLocalTcpPortOpen(int port, int timeoutMs) {
        java.net.Socket socket = null;
        try {
            socket = new java.net.Socket();
            socket.connect(new java.net.InetSocketAddress("127.0.0.1", port), timeoutMs);
            return true;
        } catch (Throwable t) {
            return false;
        } finally {
            if (socket != null) {
                try {
                    socket.close();
                } catch (Throwable ignored) {
                }
            }
        }
    }

    /**
     * Backup mechanism: AlarmManager periodic check.
     * Fallback in case the foreground service gets killed.
     */
    public static void scheduleGuardian(Context context) {
        try {
            AlarmManager alarmManager = (AlarmManager) context.getSystemService(Context.ALARM_SERVICE);
            if (alarmManager == null) return;

            Intent alarmIntent = new Intent(context, AdbGuardianReceiver.class);
            alarmIntent.setAction(ACTION_KEEP_ALIVE);

            PendingIntent pendingIntent = PendingIntent.getBroadcast(
                context,
                1001,
                alarmIntent,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE
            );

            // Repeat every 60 seconds
            long intervalMillis = 60 * 1000;
            long triggerAtMillis = System.currentTimeMillis() + 15 * 1000;

            alarmManager.setRepeating(
                AlarmManager.RTC_WAKEUP,
                triggerAtMillis,
                intervalMillis,
                pendingIntent
            );

            Log.d(TAG, "Backup alarm scheduled every 60s");
        } catch (Exception e) {
            Log.e(TAG, "Failed to schedule alarm: " + e.getMessage(), e);
        }
    }
}
