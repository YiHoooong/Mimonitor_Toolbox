package com.yihoooong.monitorguardian;

import android.app.Service;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.os.IBinder;
import android.util.Log;

/**
 * Persistent service that monitors and re-enables ADB every 30 seconds.
 * Uses a simple Thread loop. START_STICKY ensures system restarts it if killed.
 */
public class AdbGuardianService extends Service {
    private static final String TAG = "AdbGuardian";
    private static final long CHECK_INTERVAL_MS = 30_000;
    private static final long BOOT_RETRY_INTERVAL_MS = 5_000;
    private static final int BOOT_RETRY_COUNT = 36;
    private volatile boolean running = false;
    private Thread watchdogThread;
    private WakeReceiver wakeReceiver;
    private boolean wakeReceiverRegistered = false;

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        Log.d(TAG, "AdbGuardianService.onStartCommand");
        AdbGuardianReceiver.appendTrace(this, "service start");

        registerWakeReceiver();

        if (!running) {
            running = true;
            AdbGuardianReceiver.checkAndEnableAdb(this);
            watchdogThread = new WatchdogThread(this);
            watchdogThread.setDaemon(true);
            watchdogThread.start();
            WifiWatchdog.onServiceStarted(this);
        } else {
            AdbGuardianReceiver.appendTrace(this, "service already running");
        }

        return START_STICKY;
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public void onDestroy() {
        Log.d(TAG, "AdbGuardianService destroyed");
        AdbGuardianReceiver.appendTrace(this, "service destroy");
        running = false;
        if (watchdogThread != null) {
            watchdogThread.interrupt();
        }
        unregisterWakeReceiver();
        AdbGuardianReceiver.scheduleGuardian(this);
    }

    private void registerWakeReceiver() {
        if (wakeReceiverRegistered) {
            return;
        }
        try {
            wakeReceiver = new WakeReceiver(this);
            IntentFilter filter = new IntentFilter();
            filter.addAction("android.intent.action.SCREEN_ON");
            filter.addAction("android.intent.action.USER_PRESENT");
            filter.addAction("android.intent.action.DREAMING_STOPPED");
            filter.addAction("android.intent.action.DOCK_IDLE_EXIT");
            registerReceiver(wakeReceiver, filter);
            wakeReceiverRegistered = true;
            AdbGuardianReceiver.appendTrace(this, "wake receiver registered");
        } catch (Throwable t) {
            AdbGuardianReceiver.appendTrace(this, "wake receiver register failed=" + t.getMessage());
        }
    }

    private void unregisterWakeReceiver() {
        if (!wakeReceiverRegistered || wakeReceiver == null) {
            return;
        }
        try {
            unregisterReceiver(wakeReceiver);
        } catch (Throwable t) {
            AdbGuardianReceiver.appendTrace(this, "wake receiver unregister failed=" + t.getMessage());
        }
        wakeReceiverRegistered = false;
        wakeReceiver = null;
    }

    /**
     * Named inner class to avoid anonymous class d8 compilation issues with stub framework.
     */
    static class WatchdogThread extends Thread {
        private final AdbGuardianService service;

        WatchdogThread(AdbGuardianService service) {
            super("AdbGuardian-Watchdog");
            this.service = service;
        }

        @Override
        public void run() {
            Log.d("AdbGuardian", "Watchdog thread started");
            int checks = 0;
            while (service.running) {
                try {
                    long sleepMs = checks < BOOT_RETRY_COUNT ? BOOT_RETRY_INTERVAL_MS : CHECK_INTERVAL_MS;
                    Thread.sleep(sleepMs);
                } catch (InterruptedException e) {
                    break;
                }
                if (service.running) {
                    Log.d("AdbGuardian", "Periodic ADB check");
                    AdbGuardianReceiver.checkAndEnableAdb(service);
                    WifiWatchdog.onPeriodicTick(service);
                    checks++;
                }
            }
            Log.d("AdbGuardian", "Watchdog thread exited");
        }
    }

    static class WakeReceiver extends BroadcastReceiver {
        private final AdbGuardianService service;

        WakeReceiver(AdbGuardianService service) {
            this.service = service;
        }

        @Override
        public void onReceive(Context context, Intent intent) {
            String action = intent != null ? intent.getAction() : null;
            AdbGuardianReceiver.appendTrace(service, "wake action=" + action);
            AdbGuardianReceiver.checkAndEnableAdb(service);
            AdbGuardianReceiver.scheduleGuardian(service);
            AdbGuardianReceiver.flushTrace(service);
            WifiWatchdog.onWakeEvent(service, action);
        }
    }
}
