package com.yihoooong.monitorguardian;

import android.app.Activity;
import android.os.Bundle;
import android.provider.Settings;
import android.util.Log;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.io.BufferedReader;
import java.io.InputStreamReader;

public class MainActivity extends Activity {
    private static final String TAG = "AdbGuardian";
    private static final String ACCESSIBILITY_COMPONENT =
        "com.yihoooong.monitorguardian/com.yihoooong.monitorguardian.AdbGuardianAccessibilityService";
    private TextView statusView;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        Log.d(TAG, "MainActivity.onCreate");
        buildUi();
        initializeGuardian();
        refreshStatus();
    }

    @Override
    protected void onResume() {
        super.onResume();
        refreshStatus();
    }

    private void buildUi() {
        ScrollView scrollView = new ScrollView(this);
        LinearLayout layout = new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        layout.setPadding(32, 28, 32, 28);

        TextView title = new TextView(this);
        title.setText("AdbGuardian");
        title.setTextSize(30);
        title.setGravity(Gravity.CENTER_HORIZONTAL);
        layout.addView(title);

        TextView subtitle = new TextView(this);
        subtitle.setText("ADB 自检和守护状态");
        subtitle.setTextSize(18);
        subtitle.setGravity(Gravity.CENTER_HORIZONTAL);
        layout.addView(subtitle);

        Button refreshButton = new Button(this);
        refreshButton.setText("重新自检");
        refreshButton.setOnClickListener(new RefreshClickListener(this));
        layout.addView(refreshButton);

        statusView = new TextView(this);
        statusView.setTextSize(16);
        statusView.setLineSpacing(2, 1.15f);
        layout.addView(statusView);

        scrollView.addView(layout);
        setContentView(scrollView);
    }

    private void initializeGuardian() {
        try {
            AdbGuardianReceiver.checkAndEnableAdb(this);
            Log.d(TAG, "Step 1 OK: checkAndEnableAdb");
        } catch (Exception e) {
            Log.e(TAG, "Step 1 FAIL: " + e.getMessage(), e);
        }

        try {
            AdbGuardianReceiver.startGuardianService(this);
            Log.d(TAG, "Step 2 OK: startGuardianService");
        } catch (Exception e) {
            Log.e(TAG, "Step 2 FAIL: " + e.getMessage(), e);
        }

        try {
            AdbGuardianReceiver.scheduleGuardian(this);
            Log.d(TAG, "Step 3 OK: scheduleGuardian");
        } catch (Exception e) {
            Log.e(TAG, "Step 3 FAIL: " + e.getMessage(), e);
        }
    }

    private void refreshStatus() {
        if (statusView == null) {
            return;
        }

        StringBuilder out = new StringBuilder();
        out.append("\n整体状态: ").append(isHealthy() ? "正常" : "需要关注").append("\n\n");
        out.append("ADB 设置\n");
        appendSetting(out, "development_settings_enabled", getGlobal("development_settings_enabled"));
        appendSetting(out, "adb_enabled", getGlobal(Settings.Global.ADB_ENABLED));
        out.append("\n权限/入口\n");
        appendValue(out, "WRITE_SECURE_SETTINGS", canWriteSecureSettings() ? "ok" : "missing", "ok");
        appendValue(out, "TvService 命令通道", AdbGuardianReceiver.pingTvService(this) ? "ok" : "failed", "ok");
        appendValue(out, "辅助功能服务", accessibilityEnabled() ? "enabled" : "missing", "enabled");
        out.append("\n应用内可读状态\n");
        appendValue(out, "进程 PID", shell("pidof com.yihoooong.monitorguardian"), "");
        appendBestEffortValue(out, "包 stopped", packageStoppedState(), "false");
        out.append("\n外部 ADB 可验证项\n");
        appendBestEffortProp(out, "service.adb.tcp.port", getProp("service.adb.tcp.port"), "5555");
        appendBestEffortProp(out, "persist.adb.tcp.port", getProp("persist.adb.tcp.port"), "5555");
        appendBestEffortProp(out, "init.svc.adbd", getProp("init.svc.adbd"), "running");
        appendBestEffortProp(out, "persist.appcontrol_w_mask", getProp("persist.appcontrol_w_mask"), "-134250497");
        out.append("\n最近 Guardian 日志\n");
        out.append(readRecentGuardianLog());

        statusView.setText(out.toString());
    }

    private boolean isHealthy() {
        return "1".equals(getGlobal("development_settings_enabled"))
            && "1".equals(getGlobal(Settings.Global.ADB_ENABLED))
            && AdbGuardianReceiver.pingTvService(this)
            && accessibilityEnabled()
            && canWriteSecureSettings();
    }

    private void appendSetting(StringBuilder out, String key, String value) {
        appendValue(out, key, value, "1");
    }

    private void appendValue(StringBuilder out, String label, String value, String expected) {
        boolean ok = expected.length() == 0 ? value.length() > 0 : expected.equals(value);
        out.append(ok ? "[OK] " : "[!!] ");
        out.append(label).append(" = ");
        out.append(value.length() == 0 ? "<empty>" : value);
        if (!ok && expected.length() > 0) {
            out.append("  expected ").append(expected);
        }
        out.append("\n");
    }

    private void appendBestEffortProp(StringBuilder out, String label, String value, String expected) {
        if (value.length() == 0) {
            out.append("[??] ").append(label)
                .append(" = 应用内不可读，请用外部 adb 验证，目标值 ")
                .append(expected)
                .append("\n");
            return;
        }
        appendValue(out, label, value, expected);
    }

    private void appendBestEffortValue(StringBuilder out, String label, String value, String expected) {
        if ("unknown".equals(value) || value.length() == 0 || value.startsWith("error:")) {
            out.append("[??] ").append(label)
                .append(" = 应用内不可读，请用外部 adb 验证，目标值 ")
                .append(expected)
                .append("\n");
            return;
        }
        appendValue(out, label, value, expected);
    }

    private String getGlobal(String key) {
        try {
            return String.valueOf(Settings.Global.getInt(getContentResolver(), key, 0));
        } catch (Throwable t) {
            return "error:" + t.getClass().getSimpleName();
        }
    }

    private String getProp(String key) {
        return shell("getprop " + key);
    }

    private boolean canWriteSecureSettings() {
        try {
            Settings.Secure.putInt(getContentResolver(), "accessibility_enabled", 1);
            return true;
        } catch (Throwable t) {
            return false;
        }
    }

    private boolean accessibilityEnabled() {
        try {
            String enabled = Settings.Secure.getString(getContentResolver(), "enabled_accessibility_services");
            return enabled != null && containsColonSeparated(enabled, ACCESSIBILITY_COMPONENT);
        } catch (Throwable t) {
            return false;
        }
    }

    private String packageStoppedState() {
        String line = shell("dumpsys package com.yihoooong.monitorguardian | grep 'User 0:' | head -n 1");
        int index = line.indexOf("stopped=");
        if (index < 0) {
            return "unknown";
        }
        int start = index + "stopped=".length();
        int end = line.indexOf(' ', start);
        return end > start ? line.substring(start, end) : line.substring(start);
    }

    private String readRecentGuardianLog() {
        String text = shell("run-as com.yihoooong.monitorguardian tail -n 20 files/guardian.log");
        return text.length() == 0 ? "<empty>\n" : text + "\n";
    }

    private boolean containsColonSeparated(String list, String item) {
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

    private String shell(String command) {
        BufferedReader reader = null;
        try {
            Process process = Runtime.getRuntime().exec(new String[]{"sh", "-c", command});
            reader = new BufferedReader(new InputStreamReader(process.getInputStream()));
            StringBuilder out = new StringBuilder();
            String line;
            while ((line = reader.readLine()) != null) {
                if (out.length() > 0) out.append('\n');
                out.append(line);
            }
            process.waitFor();
            return out.toString().trim();
        } catch (Throwable t) {
            return "error:" + t.getClass().getSimpleName();
        } finally {
            try {
                if (reader != null) reader.close();
            } catch (Throwable ignored) {
            }
        }
    }

    static class RefreshClickListener implements View.OnClickListener {
        private final MainActivity activity;

        RefreshClickListener(MainActivity activity) {
            this.activity = activity;
        }

        @Override
        public void onClick(View view) {
            activity.initializeGuardian();
            activity.refreshStatus();
        }
    }
}
