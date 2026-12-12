# MtkDirectTool

`MtkDirectTool.jar` is bundled at `assets/runtime/MtkDirectTool.jar`.
MonitorToolbox deploys it to the display and runs it through `TvService`.

It provides:

- generic MTK config `get`, `set`, `getMinMax`, and `dump`
- `ramp <key> <from> <to> [isUpdate] [stepMs] [doneFile] [step]` 在显示器端做渐变。
  亮度键用它来避免单次大步长导致的面板过冲/闪烁：`from` 由 App 侧的粘性预览链给出，
  工具刻意不回读设备（JNI 回读值偶发跳变会把起点带偏）。`step` 是每步跨度，
  App 按 delta 算好把总步数压在十几步内；约一个原生 OSD 格（6–7%）直接一次 JNI
  写入，不拆成多个 1% 的小步；更大的变化才分步渐变。`stepMs` 默认 0（不等，最快）。
  传入 `doneFile` 时，渐变结束会写入该文件作为完成信号 —— App 侧等它出现后再写 settings，
  避免 `picture_backlight` 的 ContentObserver 提前把画面拉到目标值、把渐变打断。
- `batchGet <key...>` to read multiple MTK config keys in one TvService call
- `setColorGains <red> <green> <blue>` for custom color temperature gain
- `setHdrToneMapping <mtkValue> [isUpdate]` for HDR tone mapping; this mirrors
  Xiaomi's native path by also calling `IMiTVProvider.setHdrAttr(4, value)`
- `setSoundOutput <deviceId>` switches audio output device (`0`=本机扬声器, `3`=ARC,
  `5`=耳机孔, `8`=HDMI(eARC)) via `IAudioService` (`xmSetForceUse`,
  `setHdmiSystemAudioSupported`, `setWiredDeviceConnectionState`), `AudioSystem`
  parameters (`xiaomi_switch_device`, `switch_output_device`), and `ITvService`
  state/sticky broadcast (`saveSoundOutputDevice` tx 32 + `broadcastSoundOutputDeviceChanged` tx 33).
  Does not modify `Settings.Global` (which must be updated via `adb shell settings put global`).
- `getSoundOutput` reads current `IAudioService` `xmGetForceUse(1)`,
  `isHdmiSystemAudioSupported()`, `xmfeaspdifdet`, and `ITvService.getSoundOutputDevice()` (tx 34).

- `daemon [port]` runs the resident loopback TCP service (`PING` / `QUERY` / `BATCH` / `SUBSCRIBE` / `QUIT`).
  `SUBSCRIBE` attaches zero-polling native `MtkTvTVCallbackHandler` (`MtkTvWatchBridge`) and `FileObserver`
  watchers while clients are connected and unregisters them automatically when the last subscriber disconnects
  — unless device-side local-dimming memory is enabled (below), in which case the watchers stay registered.
- `ldinfo` dumps device-side HDR/SDR local-dimming memory state: the properties file, the signal's
  HDR type (`MtkTvAVModeBase.getVideoInfoValue(2)`) and HDMI/DVI mode (`(19)`), the derived bucket,
  and the live local-dimming/picture-mode registers.

### Device-side HDR/SDR local-dimming memory (v2.3)

When enabled, the daemon itself remembers separate 精密控光 values for SDR and HDR inputs and applies
the right one on signal changes — with no desktop app connected, and for non-PC sources (consoles etc.).

- State lives in `/sdcard/Download/Mimonitor_Toolbox/ld_memory.properties`
  (`enabled` / `sdr` / `hdr` / `suspended`, values 0-3). The daemon process cannot write
  `Settings.Global` on this firmware (resolver puts are denied and the `settings` CLI NPEs in
  AppOps for lack of a package identity), so the file is authoritative; the desktop app mirrors
  `enabled`/`suspended` into `mimonitor_ld_memory_enabled` / `mimonitor_ld_memory_suspended`
  settings keys, which the daemon also accepts as a fallback.
- Bucket detection reads `getVideoInfoValue(2)` on watch events (0 = SDR, anything else = HDR)
  and ignores no-signal (`getVideoInfoValue(19) == 2`). Applies are debounced 800 ms and re-checked
  against the live signal; self-writes suppress learning for 3 s, and learning only happens once
  the bucket has been stable past the apply window, so firmware scene templates are not learned
  as user preference. Decisions are appended to `ld_memory.log` next to the properties file.
- The daemon only keeps watchers registered with zero subscribers while the feature is enabled.
  It does not survive reboot/deep standby (STR): the desktop app re-launches it via
  `ensure_daemon` the next time it connects.

The color gain command uses the factory white-balance API
`MtkTvFApiDisplay.setWbGainOffsetEx(...)` so red, green, and blue are committed
as one group. Writing the three `g_video__clr_gain_*` keys independently can
make the firmware restore untouched channels to `1024`.

Rebuild the bundled jar from `MtkDirectTool.java` + `MtkTvWatchBridge.java` (compiling against `stubs/`
and excluding `com/mediatek/...` stubs from `d8`) after changing this source.
