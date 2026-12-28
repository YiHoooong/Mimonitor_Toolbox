package com.yihoooong.monitorguardian;

import android.content.Context;
import android.os.Build;
import android.os.IBinder;
import android.os.Parcel;
import android.os.PowerManager;
import android.os.SystemClock;
import android.provider.Settings;
import android.util.Log;

import java.io.BufferedReader;
import java.io.FileReader;
import java.io.InputStreamReader;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.net.ConnectException;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.NetworkInterface;
import java.net.Socket;
import java.util.Enumeration;

/**
 * Wi-Fi stale-link watchdog for monitors (e.g. REDMI G Pro 32U / MT7961BU on HyperOS 3)
 * whose wireless stack wakes up stuck in L3ConnectedState with zero gateway/ARP response.
 *
 * Safety invariants:
 * - Only probes when screen is interactive, wifi_on != 0, no active eth* IPv4, and wlan0 has IPv4.
 * - Probes local gateway via ICMP -> TCP {80, 443, 53} (connect or RST = alive) -> /system/bin/ping.
 * - Checks wlan0 rx_packets delta across consecutive failures to avoid false positives on routers
 *   that drop ICMP and filter management ports.
 * - Resolves IWifiManager Binder transaction codes dynamically via reflection (SDK 34 fallback only).
 * - Requires 2 consecutive failures and enforces 3/5/10 min cooldown backoff.
 */
public final class WifiWatchdog {
    private static final String TAG = "AdbGuardian";
    private static final long PERIODIC_INTERVAL_MS = 30000L;
    private static final long WAKE_DEDUP_MS = 10000L;
    private static final long WAKE_SETTLE_DELAY_MS = 4000L;
    private static final long WAKE_RECHECK_DELAY_MS = 3000L;
    private static final long MIN_RX_PACKETS_DELTA = 3L;
    private static final int[] GATEWAY_PROBE_PORTS = {80, 443, 53};
    private static final long[] COOLDOWNS_MS = {180000L, 300000L, 600000L};

    private static final int API34_TX_GET_WIFI_ENABLED_STATE = 43;
    private static final int API34_TX_SET_WIFI_ENABLED = 42;
    private static final int API34_TX_RECONNECT = 39;

    private static final Object LOCK = new Object();
    private static volatile boolean checkRunning = false;
    private static long lastPeriodicCheckMs = 0L;
    private static long lastWakeScheduleMs = 0L;
    private static long lastHealMs = 0L;
    private static long lastFailRxPackets = -1L;
    private static int consecutiveFailures = 0;
    private static int healBackoffIdx = 0;
    private static String lastKnownGateway = null;
    private static boolean loggedInitialHealthy = false;
    private static boolean loggedTxResolveFailure = false;

    private WifiWatchdog() {
    }

    private static final class StartupProbeRunnable implements Runnable {
        private final Context appCtx;

        StartupProbeRunnable(Context appCtx) {
            this.appCtx = appCtx;
        }

        @Override
        public void run() {
            try {
                Thread.sleep(2000L);
            } catch (InterruptedException ignored) {
                return;
            }
            checkNow(appCtx, false, "startup");
        }
    }

    private static final class WakeProbeRunnable implements Runnable {
        private final Context appCtx;
        private final String action;

        WakeProbeRunnable(Context appCtx, String action) {
            this.appCtx = appCtx;
            this.action = action;
        }

        @Override
        public void run() {
            try {
                Thread.sleep(WAKE_SETTLE_DELAY_MS);
            } catch (InterruptedException ignored) {
                return;
            }
            checkNow(appCtx, true, "wake:" + action);
        }
    }

    private static final class WifiTxCodes {
        final int getState;
        final int setEnabled;
        final int reconnect;

        WifiTxCodes(int getState, int setEnabled, int reconnect) {
            this.getState = getState;
            this.setEnabled = setEnabled;
            this.reconnect = reconnect;
        }
    }

    public static void onServiceStarted(Context ctx) {
        Context appCtx = ctx.getApplicationContext();
        Thread t = new Thread(new StartupProbeRunnable(appCtx != null ? appCtx : ctx), "AdbGuardian-WifiStartup");
        t.setDaemon(true);
        t.start();
    }

    public static void onWakeEvent(Context ctx, String action) {
        long now = SystemClock.elapsedRealtime();
        synchronized (LOCK) {
            if (now - lastWakeScheduleMs < WAKE_DEDUP_MS) {
                return;
            }
            lastWakeScheduleMs = now;
        }
        Context appCtx = ctx.getApplicationContext();
        Thread t = new Thread(new WakeProbeRunnable(appCtx != null ? appCtx : ctx, action), "AdbGuardian-WifiWake");
        t.setDaemon(true);
        t.start();
    }

    public static void onPeriodicTick(Context ctx) {
        long now = SystemClock.elapsedRealtime();
        synchronized (LOCK) {
            if (now - lastPeriodicCheckMs < PERIODIC_INTERVAL_MS) {
                return;
            }
            lastPeriodicCheckMs = now;
        }
        checkNow(ctx, false, "periodic");
    }

    private static void checkNow(Context ctx, boolean isWake, String reason) {
        synchronized (LOCK) {
            if (checkRunning) {
                return;
            }
            checkRunning = true;
        }
        try {
            if (!isScreenInteractive(ctx)) {
                return;
            }
            if (!isWifiSettingEnabled(ctx)) {
                resetFailures();
                return;
            }
            if (hasActiveEthernetIpv4()) {
                resetFailures();
                return;
            }
            String wlanIp = getWlan0Ipv4();
            if (wlanIp == null) {
                return;
            }
            String gw = discoverGateway(wlanIp);
            if (gw == null) {
                return;
            }

            long rxBefore = readWlan0RxPackets();
            String okVia = probeGateway(gw);
            if (okVia != null) {
                markHealthy(ctx, isWake, reason, wlanIp, gw, okVia);
                return;
            }

            if (isWake) {
                Log.w(TAG, "wifi wake probe #1 failed gw=" + gw + ", rechecking in 3s");
                try {
                    Thread.sleep(WAKE_RECHECK_DELAY_MS);
                } catch (InterruptedException ignored) {
                    return;
                }
                if (!isScreenInteractive(ctx) || !isWifiSettingEnabled(ctx) || hasActiveEthernetIpv4()) {
                    return;
                }
                long rxAfterWake = readWlan0RxPackets();
                if (hasRxProgress(rxBefore, rxAfterWake)) {
                    markHealthy(ctx, true, reason, wlanIp, gw, "rx-delta");
                    return;
                }
                String retryVia = probeGateway(gw);
                if (retryVia != null) {
                    markHealthy(ctx, true, reason, wlanIp, gw, retryVia);
                    return;
                }
            }

            long rxNow = readWlan0RxPackets();
            boolean rxAlive;
            boolean shouldHeal = false;
            long remainingCooldownSec = 0L;
            int failCount;
            synchronized (LOCK) {
                rxAlive = hasRxProgress(lastFailRxPackets, rxNow);
                if (rxAlive) {
                    consecutiveFailures = 0;
                    healBackoffIdx = 0;
                    lastFailRxPackets = -1L;
                    lastKnownGateway = gw;
                    failCount = 0;
                } else {
                    lastFailRxPackets = rxNow;
                    consecutiveFailures = isWake ? Math.max(consecutiveFailures + 1, 2) : (consecutiveFailures + 1);
                    failCount = consecutiveFailures;
                    if (consecutiveFailures >= 2) {
                        long now = SystemClock.elapsedRealtime();
                        long cooldown = COOLDOWNS_MS[Math.min(healBackoffIdx, COOLDOWNS_MS.length - 1)];
                        if (lastHealMs == 0L || (now - lastHealMs) >= cooldown) {
                            shouldHeal = true;
                            lastHealMs = now;
                            if (healBackoffIdx < COOLDOWNS_MS.length - 1) {
                                healBackoffIdx++;
                            }
                            consecutiveFailures = 0;
                            lastFailRxPackets = -1L;
                        } else {
                            remainingCooldownSec = (cooldown - (now - lastHealMs)) / 1000L;
                        }
                    }
                }
            }

            if (rxAlive) {
                String msg = "wifi ok (" + reason + ") ip=" + wlanIp + " gw=" + gw + " via=rx-delta";
                Log.d(TAG, msg);
                AdbGuardianReceiver.appendTrace(ctx, msg);
                AdbGuardianReceiver.flushTrace(ctx);
                return;
            }

            if (shouldHeal) {
                String msg = "wifi stale (" + reason + ") ip=" + wlanIp + " gw=" + gw + ", cycling wifi via TvService";
                Log.w(TAG, msg);
                AdbGuardianReceiver.appendTrace(ctx, msg);
                AdbGuardianReceiver.flushTrace(ctx);
                boolean ok = triggerWifiCycleViaTvService();
                String resMsg = "wifi cycle tvservice=" + ok;
                Log.d(TAG, resMsg);
                AdbGuardianReceiver.appendTrace(ctx, resMsg);
                AdbGuardianReceiver.flushTrace(ctx);
            } else {
                String msg = "wifi probe fail #" + failCount + " (" + reason + ") gw=" + gw
                    + (remainingCooldownSec > 0L ? " cooldown=" + remainingCooldownSec + "s" : "");
                Log.w(TAG, msg);
                AdbGuardianReceiver.appendTrace(ctx, msg);
                AdbGuardianReceiver.flushTrace(ctx);
            }
        } catch (Throwable t) {
            Log.w(TAG, "WifiWatchdog error: " + t.getMessage());
        } finally {
            synchronized (LOCK) {
                checkRunning = false;
            }
        }
    }

    private static void markHealthy(Context ctx, boolean isWake, String reason, String wlanIp, String gw, String via) {
        boolean wasFailing;
        boolean needLog;
        synchronized (LOCK) {
            wasFailing = (consecutiveFailures > 0 || healBackoffIdx > 0);
            consecutiveFailures = 0;
            healBackoffIdx = 0;
            lastFailRxPackets = -1L;
            lastKnownGateway = gw;
            needLog = isWake || wasFailing || !loggedInitialHealthy;
            loggedInitialHealthy = true;
        }
        if (needLog) {
            String msg = "wifi ok (" + reason + ") ip=" + wlanIp + " gw=" + gw + " via=" + via;
            Log.d(TAG, msg);
            AdbGuardianReceiver.appendTrace(ctx, msg);
            AdbGuardianReceiver.flushTrace(ctx);
        }
    }

    private static void resetFailures() {
        synchronized (LOCK) {
            consecutiveFailures = 0;
            lastFailRxPackets = -1L;
        }
    }

    private static boolean hasRxProgress(long before, long after) {
        return before >= 0L && after >= before && (after - before) >= MIN_RX_PACKETS_DELTA;
    }

    private static long readWlan0RxPackets() {
        BufferedReader br = null;
        try {
            br = new BufferedReader(new FileReader("/sys/class/net/wlan0/statistics/rx_packets"));
            String line = br.readLine();
            if (line == null) {
                return -1L;
            }
            return Long.parseLong(line.trim());
        } catch (Throwable ignored) {
            return -1L;
        } finally {
            if (br != null) {
                try {
                    br.close();
                } catch (Throwable ignored) {
                }
            }
        }
    }

    private static boolean isScreenInteractive(Context ctx) {
        try {
            Object pm = ctx.getSystemService(Context.POWER_SERVICE);
            if (pm instanceof PowerManager) {
                return ((PowerManager) pm).isInteractive();
            }
        } catch (Throwable ignored) {
        }
        return true;
    }

    private static boolean isWifiSettingEnabled(Context ctx) {
        try {
            return Settings.Global.getInt(ctx.getContentResolver(), "wifi_on", 0) != 0;
        } catch (Throwable ignored) {
            return false;
        }
    }

    private static boolean hasActiveEthernetIpv4() {
        try {
            Enumeration<NetworkInterface> ifaces = NetworkInterface.getNetworkInterfaces();
            while (ifaces != null && ifaces.hasMoreElements()) {
                NetworkInterface nif = ifaces.nextElement();
                String name = nif.getName();
                if (name != null && name.startsWith("eth") && nif.isUp()) {
                    if (firstIpv4(nif) != null) {
                        return true;
                    }
                }
            }
        } catch (Throwable ignored) {
        }
        return false;
    }

    private static String getWlan0Ipv4() {
        try {
            NetworkInterface nif = NetworkInterface.getByName("wlan0");
            if (nif != null && nif.isUp()) {
                return firstIpv4(nif);
            }
        } catch (Throwable ignored) {
        }
        return null;
    }

    private static String firstIpv4(NetworkInterface nif) {
        Enumeration<InetAddress> addrs = nif.getInetAddresses();
        while (addrs != null && addrs.hasMoreElements()) {
            InetAddress addr = addrs.nextElement();
            if (addr instanceof Inet4Address && !addr.isLoopbackAddress() && !addr.isLinkLocalAddress()) {
                return addr.getHostAddress();
            }
        }
        return null;
    }

    private static String discoverGateway(String wlanIp) {
        String gw = parseViaFromCommand(new String[]{"/system/bin/ip", "route", "get", "1.1.1.1"});
        if (gw != null) {
            return gw;
        }
        gw = parseViaFromCommand(new String[]{"/system/bin/ip", "-4", "route", "show", "table", "all"});
        if (gw != null) {
            return gw;
        }
        synchronized (LOCK) {
            if (lastKnownGateway != null) {
                return lastKnownGateway;
            }
        }
        int lastDot = wlanIp.lastIndexOf('.');
        if (lastDot > 0) {
            return wlanIp.substring(0, lastDot) + ".1";
        }
        return null;
    }

    private static String parseViaFromCommand(String[] cmd) {
        Process p = null;
        BufferedReader br = null;
        try {
            p = Runtime.getRuntime().exec(cmd);
            br = new BufferedReader(new InputStreamReader(p.getInputStream()));
            String line;
            while ((line = br.readLine()) != null) {
                if (!line.contains("dev wlan0")) {
                    continue;
                }
                int viaIdx = line.indexOf("via ");
                if (viaIdx < 0) {
                    continue;
                }
                String rest = line.substring(viaIdx + 4).trim();
                int sp = rest.indexOf(' ');
                String cand = (sp > 0) ? rest.substring(0, sp) : rest;
                if (isIpv4Literal(cand)) {
                    return cand;
                }
            }
        } catch (Throwable ignored) {
        } finally {
            if (br != null) {
                try {
                    br.close();
                } catch (Throwable ignored) {
                }
            }
            if (p != null) {
                try {
                    p.destroy();
                } catch (Throwable ignored) {
                }
            }
        }
        return null;
    }

    private static boolean isIpv4Literal(String s) {
        if (s == null || s.length() < 7 || s.length() > 15) {
            return false;
        }
        String[] parts = s.split("\\.");
        if (parts.length != 4) {
            return false;
        }
        for (String part : parts) {
            try {
                int v = Integer.parseInt(part);
                if (v < 0 || v > 255) {
                    return false;
                }
            } catch (NumberFormatException e) {
                return false;
            }
        }
        return true;
    }

    private static String probeGateway(String gw) {
        try {
            if (InetAddress.getByName(gw).isReachable(2000)) {
                return "icmp";
            }
        } catch (Throwable ignored) {
        }
        for (int port : GATEWAY_PROBE_PORTS) {
            Socket s = new Socket();
            try {
                s.connect(new InetSocketAddress(gw, port), 1200);
                return "tcp" + port;
            } catch (ConnectException e) {
                return "tcp" + port + "-rst";
            } catch (Throwable ignored) {
            } finally {
                try {
                    s.close();
                } catch (Throwable ignored) {
                }
            }
        }
        Process p = null;
        try {
            p = Runtime.getRuntime().exec(new String[]{"/system/bin/ping", "-c", "1", "-W", "2", gw});
            if (p.waitFor() == 0) {
                return "ping";
            }
        } catch (Throwable ignored) {
        } finally {
            if (p != null) {
                try {
                    p.destroy();
                } catch (Throwable ignored) {
                }
            }
        }
        return null;
    }

    private static int readStaticIntField(Class<?> cls, String name) throws Exception {
        Field f = cls.getDeclaredField(name);
        f.setAccessible(true);
        return f.getInt(null);
    }

    private static WifiTxCodes resolveWifiTxCodes() {
        try {
            Class<?> stub = Class.forName("android.net.wifi.IWifiManager$Stub");
            int getState = readStaticIntField(stub, "TRANSACTION_getWifiEnabledState");
            int setEnabled = readStaticIntField(stub, "TRANSACTION_setWifiEnabled");
            int reconnect = readStaticIntField(stub, "TRANSACTION_reconnect");
            if (getState > 0 && setEnabled > 0 && reconnect > 0) {
                return new WifiTxCodes(getState, setEnabled, reconnect);
            }
        } catch (Throwable ignored) {
        }
        if (Build.VERSION.SDK_INT == 34) {
            return new WifiTxCodes(
                API34_TX_GET_WIFI_ENABLED_STATE,
                API34_TX_SET_WIFI_ENABLED,
                API34_TX_RECONNECT
            );
        }
        synchronized (LOCK) {
            if (!loggedTxResolveFailure) {
                loggedTxResolveFailure = true;
                Log.w(TAG, "WifiWatchdog: unable to resolve IWifiManager tx codes on SDK " + Build.VERSION.SDK_INT);
            }
        }
        return null;
    }

    private static boolean triggerWifiCycleViaTvService() {
        WifiTxCodes tx = resolveWifiTxCodes();
        if (tx == null) {
            return false;
        }
        String shellCmd =
            "sh -c "
                + "trap${IFS}''${IFS}HUP;"
                + "service${IFS}call${IFS}wifi${IFS}" + tx.getState
                + "|grep${IFS}-q${IFS}00000003"
                + "&&("
                + "service${IFS}call${IFS}wifi${IFS}" + tx.setEnabled + "${IFS}s16${IFS}mitv.service${IFS}i32${IFS}0;"
                + "sleep${IFS}3;"
                + "service${IFS}call${IFS}wifi${IFS}" + tx.setEnabled + "${IFS}s16${IFS}mitv.service${IFS}i32${IFS}1;"
                + "sleep${IFS}2;"
                + "service${IFS}call${IFS}wifi${IFS}" + tx.reconnect + "${IFS}s16${IFS}mitv.service"
                + ")";

        Parcel data = null;
        Parcel reply = null;
        try {
            Class<?> sm = Class.forName("android.os.ServiceManager");
            Method getService = sm.getMethod("getService", String.class);
            IBinder binder = (IBinder) getService.invoke(null, "TvService");
            if (binder == null) {
                Log.w(TAG, "WifiWatchdog: TvService binder is null");
                return false;
            }
            data = Parcel.obtain();
            reply = Parcel.obtain();
            data.writeInterfaceToken("mitv.internal.ITvService");
            data.writeString(shellCmd);
            if (!binder.transact(3, data, reply, 0)) {
                return false;
            }
            reply.readException();
            return reply.readInt() != 0;
        } catch (Throwable t) {
            Log.w(TAG, "WifiWatchdog: TvService transact failed: " + t.getMessage());
            return false;
        } finally {
            if (reply != null) {
                reply.recycle();
            }
            if (data != null) {
                data.recycle();
            }
        }
    }
}
