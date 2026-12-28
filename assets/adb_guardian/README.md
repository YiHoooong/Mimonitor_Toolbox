# AdbGuardian Runtime Asset

This directory contains the signed AdbGuardian APK bundled with MonitorToolbox.

AdbGuardian is installed to supported MiTV devices from the Tools page. It keeps
wireless ADB enabled on TCP port 5555 after reboot, standby, and wake cycles.

Source project:

```text
tools/adb_guardian/
```

Bundled APK:

```text
adbguardian-signed.apk
```

Bundled version:

```text
versionCode 8 / versionName 3.5
```

Notes:

- `adb_wifi_enabled` is no longer written or checked by the guardian (fixes
  HyperOS 3 / Android 14 `WifiDebuggingActivity` popup loops and HDMI flicker
  when using classic TCP 5555 ADB, see Issue #48).
- Includes `WifiWatchdog` (Issue #49) to recover from stale Wi-Fi data paths
  after long standby wake cycles (e.g. MT7961BU on REDMI G Pro 32U): probes the
  local gateway via ICMP, TCP `{80, 443, 53}`, and `ping`, verifies
  `wlan0` `rx_packets` progress to avoid false positives, and cycles Wi-Fi via
  `TvService` + dynamically reflected `IWifiManager` Binder transaction codes
  with 3/5/10 minute cooldown backoff.
- ADB repair checks no longer restart `adbd` on a timer. The guardian only restarts
  `adbd` when it is not running or the service TCP port is wrong.
- Generic accessibility events do not trigger ADB repair checks, so Android's ADB
  authorization dialog is not interrupted by the guardian.
