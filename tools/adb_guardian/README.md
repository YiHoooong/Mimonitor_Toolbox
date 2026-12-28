# AdbGuardian Source (`com.yihoooong.monitorguardian`)

Lightweight Android helper app bundled at `assets/adb_guardian/adbguardian-signed.apk`
to keep classic TCP `5555` wireless ADB alive on supported Redmi / Xiaomi MiniLED
monitors after reboot, standby, and wake cycles.

## Current Version

- `versionCode`: `8`
- `versionName`: `3.5`

## Changelog

### v3.5
- **Issue #48**: Removed all `adb_wifi_enabled` reads, writes, and health checks.
  Classic TCP `5555` ADB only requires `adb_enabled=1`, `service.adb.tcp.port=5555`,
  and `adbd=running`; forcing `adb_wifi_enabled=1` triggered flashing
  `WifiDebuggingActivity` popups and HDMI black-screen flicker on HyperOS 3 / Android 14
  (e.g. REDMI G Pro 32U `OS3.0.120`).
- **Issue #49**: Added hardened `WifiWatchdog` for wireless chips (e.g. MT7961BU)
  that wake stuck in `L3ConnectedState` with zero ARP/gateway traffic:
  - Only runs when screen is interactive, `wifi_on != 0`, no active `eth*` IPv4,
    and `wlan0` holds an IPv4 address.
  - Probes the local gateway via ICMP -> TCP `{80, 443, 53}` (connect or RST) ->
    `/system/bin/ping` and checks `/sys/class/net/wlan0/statistics/rx_packets`
    progress to prevent false positives on filtered routers.
  - Resolves `IWifiManager$Stub` Binder transaction codes dynamically via
    reflection (falling back to Android 14/API 34 codes only when `SDK_INT == 34`).
  - Requires 2 consecutive failures and enforces 3/5/10 minute cooldown backoff.

## Building Locally

This directory intentionally contains **only pure Java sources, manifest, and resources**
(no signing keystore, SDK binaries, or OEM framework APKs).

To build with your own Android SDK (`platforms/android-34/android.jar` + `build-tools/34.0.0`):

1. Compile Java sources against `android.jar` (plus stub for `android.os.ServiceManager` if needed):
   `javac --release 8 -cp android.jar -d build/classes src/main/java/com/yihoooong/monitorguardian/*.java`
2. Convert bytecode to DEX:
   `d8 --output build/out --lib android.jar build/classes/com/yihoooong/monitorguardian/*.class`
3. Package resources with `aapt` (or `aapt2`), add `classes.dex`, run `zipalign -f 4`, and sign with `apksigner`.

Note: Official MonitorToolbox releases are signed with the maintainer's persistent
certificate so installed copies upgrade in place without uninstalling.
