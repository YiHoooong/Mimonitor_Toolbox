package com.yihoooong.monitorguardian;

import android.accessibilityservice.AccessibilityService;
import android.content.Intent;
import android.util.Log;
import android.view.accessibility.AccessibilityEvent;

public class AdbGuardianAccessibilityService extends AccessibilityService {
    private static final String TAG = "AdbGuardian";

    @Override
    public void onCreate() {
        super.onCreate();
        Log.d(TAG, "AccessibilityService.onCreate");
        AdbGuardianReceiver.appendTrace(this, "accessibility create");
        startGuardian();
    }

    @Override
    protected void onServiceConnected() {
        super.onServiceConnected();
        Log.d(TAG, "AccessibilityService.onServiceConnected");
        AdbGuardianReceiver.appendTrace(this, "accessibility connected");
        startGuardian();
    }

    @Override
    public void onAccessibilityEvent(AccessibilityEvent event) {
        // Do not run ADB recovery from generic UI events. The ADB authorization
        // dialog also emits accessibility events; restarting adbd here can make
        // that dialog flash and disappear before the user can approve it.
    }

    @Override
    public void onInterrupt() {
        AdbGuardianReceiver.appendTrace(this, "accessibility interrupt");
    }

    private void startGuardian() {
        AdbGuardianReceiver.checkAndEnableAdb(this);
        try {
            startService(new Intent(this, AdbGuardianService.class));
        } catch (Throwable t) {
            AdbGuardianReceiver.appendTrace(this, "accessibility start service failed=" + t.getMessage());
        }
    }
}
