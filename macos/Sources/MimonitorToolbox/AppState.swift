import Foundation
import SwiftUI
import AppKit
import MimonitorPresetCore

enum ConnectionStatus: Equatable {
    case disconnected
    case connecting
    case connected(String)
    case scanning
}

struct MediaCommitGeneration {
    private(set) var value: UInt64 = 0

    mutating func begin() -> UInt64 {
        value &+= 1
        return value
    }

    mutating func invalidate() {
        value &+= 1
    }

    func isCurrent(_ token: UInt64) -> Bool {
        value == token
    }
}

// MARK: - ADB 保活守护（AdbGuardian）

fileprivate enum Guardian {
    static let package = "com.yihoooong.monitorguardian"
    static let mainActivity = "\(package)/.MainActivity"
    static let accessibility = "\(package)/\(package).AdbGuardianAccessibilityService"
    /// 旧包名：改包名后两者是不同的应用，旧包不会自动消失，并存会互相干扰。
    static let legacyPackage = "com.example.adbguardian"
    static let legacyAccessibility =
        "\(legacyPackage)/\(legacyPackage).AdbGuardianAccessibilityService"
}

struct GuardianStatus {
    let installed: Bool
    let pid: String
    let accessibility: Bool
    let adbEnabled: Bool
    let adbWifiEnabled: Bool
    let servicePort: String
    let persistPort: String
    let adbd: String
    let mask: String
    let stopped: Bool
    /// 设备上是否还装着旧包名的版本
    var legacyInstalled: Bool = false
    /// 这次 shell 根本没读到（空响应 / offline 类报错 / 字段不齐）：状态是"未知"，不是"六项全坏"。
    var readFailed: Bool = false
    var readFailureDetail: String = ""

    var ok: Bool {
        // adb_wifi_enabled 由固件按 BSSID 管理、5G 下会反复置 0，不影响 5555 TCP ADB，故不参与健康判定。
        !readFailed && installed && !pid.isEmpty && adbEnabled
            && servicePort == "5555" && persistPort == "5555"
            && adbd == "running" && accessibility && mask == "-134250497" && !stopped
            && !legacyInstalled
    }

    var summary: String {
        if readFailed {
            let detail = readFailureDetail.isEmpty ? "设备未响应" : readFailureDetail
            return "状态：⚠️ 检测失败（\(detail)），请稍后重试"
        }
        if legacyInstalled {
            return "状态：⚠️ 检测到旧版本 AdbGuardian，需要升级"
        }
        if ok { return "状态：✅ 正常（已安装 · 保活运行中 · 端口 5555 · 无障碍已授权）" }
        var parts: [String] = []
        if !installed { parts.append("未安装") }
        else if pid.isEmpty { parts.append("未运行") }
        if !adbEnabled { parts.append("adb_enabled≠1") }
        if servicePort != "5555" || persistPort != "5555" { parts.append("端口≠5555") }
        if adbd != "running" { parts.append("adbd 未运行") }
        if !accessibility { parts.append("无障碍未授权") }
        if stopped { parts.append("被停止") }
        if mask != "-134250497" { parts.append("保活白名单 mask 异常") }
        if parts.isEmpty { return "状态：已安装（部分检查未通过）" }
        return "状态：⚠️ \(parts.joined(separator: " / "))"
    }

    /// 解析合并 shell 的输出。
    /// script 无条件 echo 11 个 key，shell 跑通时 key 一定齐；整段为空、只有 adb 的
    /// offline/not found 类报错、或 key 不齐 = 这次根本没读到，属于"未知"而非"全坏"。
    /// （Python 原版 _read_guardian_status 有此守卫，空响应时抛"设备未响应"。）
    static func parse(raw: String) -> GuardianStatus {
        var fields: [String: String] = [:]
        for line in raw.split(separator: "\n") {
            guard line.hasPrefix("__"), let eq = line.firstIndex(of: "=") else { continue }
            let key = String(line[..<eq])
            let val = String(line[line.index(after: eq)...]).trimmingCharacters(in: .whitespacesAndNewlines)
            fields[key] = val
        }
        let expectedKeys = ["__ACC__", "__PATH__", "__PID__", "__MASK__", "__ADB_EN__", "__WIFI_EN__",
                            "__SRV_PORT__", "__PERSIST_PORT__", "__ADBD__", "__STOPPED__", "__LEGACY__"]
        let lower = raw.lowercased()
        let disconnectedMarkers = ["offline", "unauthorized", "no devices", "not found", "cannot", "failed", "error:"]
        let missingKeys = expectedKeys.filter { fields[$0] == nil }
        if !missingKeys.isEmpty || disconnectedMarkers.contains(where: { lower.contains($0) }) {
            let firstLine = raw.split(separator: "\n", omittingEmptySubsequences: true)
                .first.map { $0.trimmingCharacters(in: .whitespaces) } ?? ""
            let detail = firstLine.isEmpty ? "设备未响应" : String(firstLine.prefix(120))
            return GuardianStatus(
                installed: false, pid: "", accessibility: false, adbEnabled: false,
                adbWifiEnabled: false, servicePort: "", persistPort: "", adbd: "", mask: "",
                stopped: false, readFailed: true, readFailureDetail: detail
            )
        }
        let acc = fields["__ACC__"] ?? ""
        let path = fields["__PATH__"] ?? ""
        let pid = fields["__PID__"] ?? ""
        let mask = fields["__MASK__"] ?? ""
        let adbEnabled = fields["__ADB_EN__"] ?? ""
        let wifiEnabled = fields["__WIFI_EN__"] ?? ""
        let servicePort = fields["__SRV_PORT__"] ?? ""
        let persistPort = fields["__PERSIST_PORT__"] ?? ""
        let adbd = fields["__ADBD__"] ?? ""
        let stopped = !(fields["__STOPPED__"] ?? "").isEmpty
        let legacyPath = fields["__LEGACY__"] ?? ""

        return GuardianStatus(
            installed: !path.isEmpty && path.hasPrefix("package:"),
            pid: pid,
            accessibility: acc.contains(Guardian.accessibility),
            adbEnabled: adbEnabled == "1",
            adbWifiEnabled: wifiEnabled == "1",
            servicePort: servicePort,
            persistPort: persistPort,
            adbd: adbd,
            mask: mask,
            stopped: stopped,
            legacyInstalled: legacyPath.hasPrefix("package:")
        )
    }
}

/// 应用状态：连接状态、当前读取值、日志，以及所有显示器控制动作。
/// 对应原版 App 类的职责（不含 UI 控件，UI 由各 View 负责）。
final class AppState: ObservableObject {
    var adb = AdbClient()
    /// 多显示器同时连接模式（实验性，默认关闭；关闭时与单屏原版行为 100% 一致）
    @Published var multiDeviceModeEnabled: Bool = UserDefaults.standard.bool(forKey: "multi_device_mode_enabled")
    /// 多显示器模式下是否将高频画面调节同步到其他已连显示器
    @Published var multiDeviceSyncEnabled: Bool = UserDefaults.standard.bool(forKey: "multi_device_sync_enabled") {
        didSet {
            UserDefaults.standard.set(multiDeviceSyncEnabled, forKey: "multi_device_sync_enabled")
            if multiDeviceSyncEnabled { seedSyncTargetsIfNeeded() }
        }
    }
    /// 同步目标屏多选：只有这些屏会接收主屏的同步写入（活跃屏自身除外）。
    @Published var syncTargetIPs: Set<String> = AppState.loadStringSet("sync_targets_v1")
    /// 开机自动连接的设备（仅多屏模式；不影响单屏 saved_ip 行为）。
    @Published var autoConnectIPs: Set<String> = AppState.loadStringSet("auto_connect_ips_v1")
    @Published var multiDevicePool = MultiDeviceSessionPool()
    var sessionClients: [String: AdbClient] = [:]
    let hotkeyManager = HotkeyManager()
    private var menuBarWheelMonitor: MenuBarWheelMonitor?
    var connectionIntent = ConnectionIntent()
    private var pageRefreshIntent = PageRefreshIntent()
    private let connectionQueue = DispatchQueue(label: "com.mimonitor.toolbox.connection")
    let deviceQueue = DispatchQueue(label: "com.mimonitor.toolbox.device", qos: .userInitiated)
    let presetEngine = PresetEngine(store: PresetStore())
    @Published var presetConfiguration = PresetConfiguration()
    @Published var isPresetBusy = false
    @Published var isPresetOperationInFlight = false
    @Published var presetOperationText = ""
    @Published var presetError: String?
    @Published var memcPrompt: MemcPromptState?
    @Published var automaticTaskStatus = ""
    @Published var requestedPage: Page?
    var presetTimer: Timer?
    var presetWakeObserver: NSObjectProtocol?
    var pendingPresetSave: DispatchWorkItem?
    var pendingPresetSaveID: String?
    var pendingPresetSaveDevice: String?
    var pictureEditRevision = 0
    /// Only accessed on deviceQueue; native mode/reset commands may settle after ADB returns.
    var pictureSettleUntil = Date.distantPast
    var lastAutomaticTaskError = ""
    /// 多屏指定屏幕任务的幂等记录：taskID → 已应用的时段起点（主线程访问）。
    var multiTaskAppliedOccurrence: [String: Date] = [:]
    /// 多屏按设备记录的「当前预设」：IP → 预设ID（缺失=无预设/基线）。
    /// 用于预设页每屏「当前使用」以及主同步时让目标屏"退出预设"。
    @Published var devicePresets: [String: String] = AppState.loadDevicePresets()
    static func loadDevicePresets() -> [String: String] {
        guard let data = UserDefaults.standard.data(forKey: "device_presets_v1"),
              let map = try? JSONDecoder().decode([String: String].self, from: data) else { return [:] }
        return map
    }

    /// 多屏按设备记录的双槽「无预设」基线快照：IP → DeviceDualSlotBaseline。
    /// `DeviceDualSlotBaseline.init(from:)` 自动兼容旧版扁平 `[String: String]` JSON 迁移。
    @Published var deviceBaselines: [String: DeviceDualSlotBaseline] = AppState.loadDeviceBaselines()
    static func loadDeviceBaselines() -> [String: DeviceDualSlotBaseline] {
        guard let data = UserDefaults.standard.data(forKey: "device_baselines_v1"),
              let map = try? JSONDecoder().decode([String: DeviceDualSlotBaseline].self, from: data) else { return [:] }
        return map
    }

    // MARK: - Multi-Device Runtime State
    var masterSyncedSlotStore = MasterSyncedSlotStore()
    var pendingMultiHdrWorkByIP: [String: DispatchWorkItem] = [:]
    var ldDeviceSuspendedPushedByIP: [String: Bool] = [:]
    var multiDevicePresetStateTouched = false

    // MARK: - 多屏「同步调节」子项配置
    /// 可纳入多屏同步调节的画面子项。
    struct SyncItem: Identifiable { let id: String; let label: String }
    static let syncableItems: [SyncItem] = [
        SyncItem(id: "picture_mode", label: "画面模式"), SyncItem(id: "backlight", label: "背光"),
        SyncItem(id: "black_level", label: "黑色级别"), SyncItem(id: "contrast", label: "对比度"),
        SyncItem(id: "saturation", label: "饱和度"), SyncItem(id: "hue", label: "色调"),
        SyncItem(id: "sharpness", label: "锐度"), SyncItem(id: "color_temperature", label: "色温"),
        SyncItem(id: "color_gain", label: "色增益"), SyncItem(id: "local_dimming", label: "精密控光"),
    ]
    /// 已勾选纳入同步的子项（持久化）。默认全部纳入。
    @Published var syncItemsEnabled: Set<String> = AppState.loadSyncItems()
    static func loadSyncItems() -> Set<String> {
        if UserDefaults.standard.object(forKey: "sync_items_v1") != nil {
            return Set(UserDefaults.standard.stringArray(forKey: "sync_items_v1") ?? [])
        }
        return Set(syncableItems.map(\.id))
    }
    func persistSyncItems() { UserDefaults.standard.set(Array(syncItemsEnabled), forKey: "sync_items_v1") }
    func setSyncItem(_ id: String, enabled: Bool) {
        if enabled { syncItemsEnabled.insert(id) } else { syncItemsEnabled.remove(id) }
        persistSyncItems()
    }
    /// 该子项当前是否会随主屏同步下发。
    func syncItemEnabled(_ id: String) -> Bool { syncItemsEnabled.contains(id) }
    /// 多屏同步已开启，但该子项未纳入同步 → 仅本机生效，需在调整页提示。
    func isSyncItemExcluded(_ id: String) -> Bool {
        multiDeviceModeEnabled && multiDeviceSyncEnabled && !syncItemsEnabled.contains(id)
    }

    static func loadStringSet(_ key: String) -> Set<String> {
        Set(UserDefaults.standard.stringArray(forKey: key) ?? [])
    }
    func persistSyncTargets() { UserDefaults.standard.set(Array(syncTargetIPs), forKey: "sync_targets_v1") }
    /// 开启同步/首次配置时，把当前所有其它已连屏纳入同步目标。
    func seedSyncTargetsIfNeeded() {
        if syncTargetIPs.isEmpty {
            syncTargetIPs = Set(multiDevicePool.connectedIPs.filter { $0 != adb.ip })
            persistSyncTargets()
        }
    }
    func setSyncTarget(_ ip: String, enabled: Bool) {
        if enabled { syncTargetIPs.insert(ip) } else { syncTargetIPs.remove(ip) }
        persistSyncTargets()
    }
    func isSyncTarget(_ ip: String) -> Bool { syncTargetIPs.contains(ip) }
    /// 菜单栏「设备」多选的可选项：全部已知/扫描到的设备（排除当前主控屏）。
    var syncDeviceOptions: [String] { devicePickerIPs.filter { $0 != adb.ip } }
    /// 「设备」菜单项文案：已连显示名称，离线显示「IP（未连接）」。
    func syncDeviceLabel(_ ip: String) -> String {
        connectedSessionIPs.contains(ip) ? deviceDisplayLabel(forIP: ip) : "\(ip)（未连接）"
    }
    func persistAutoConnect() { UserDefaults.standard.set(Array(autoConnectIPs), forKey: "auto_connect_ips_v1") }
    func setAutoConnect(_ ip: String, enabled: Bool) {
        if enabled { autoConnectIPs.insert(ip) } else { autoConnectIPs.remove(ip) }
        persistAutoConnect()
    }

    @Published var connectionStatus: ConnectionStatus = .disconnected
    @Published var connectionMode: ConnectionMode = ConnectionMode.load()
    @Published var currentValues: [String: String] = [:]
    @Published var logLines: [String] = []
    /// 每写一行日志就自增。界面靠它触发自动滚动 ——
    /// 不能用 logLines.count：日志满 500 行后会 removeFirst，count 恒定不变，
    /// 于是滚动就再也不触发了。
    @Published var logSeq: Int = 0
    @Published var scannedDevices: [String] = []
    @Published var scannedDeviceModels: [String: String] = [:]
    @Published var knownDevices: [KnownDevice] = KnownDeviceStore.load()
    @Published var selectedDevice: String = ""
    @Published var activeSource: String = "未知"
    @Published var activeSoundOutput: String = "未知"
    @Published var loadedPages: Set<String> = []
    @Published var isBusy: Bool = false
    /// 正在刷新的页面，用于显示 loading 遮罩
    @Published var loadingPages: Set<String> = []

    @Published var ipInput: String = UserDefaults.standard.string(forKey: "saved_ip") ?? ""

    // 工具页状态
    @Published var logToFileEnabled = false
    @Published var guardianStatus = "状态：未检测"
    /// 检测到旧包名时置 true，由 UI 弹确认框；用户确认后调用 migrateGuardian()
    @Published var guardianMigrationPrompt = false
    @Published var hdrMemoryEnabled = UserDefaults.standard.bool(forKey: "hdr_sdr_local_dimming_enabled")
    /// 托管到显示器端（jar 按输入信号执行），与 Windows 版同名设置对应。
    @Published var hdrMemoryOnDevice = UserDefaults.standard.bool(forKey: "hdr_local_dimming_memory_on_device")
    /// HDR 切换时保持当前画面模式（标准/游戏/电影），避免显示器跳回上次使用的 HDR 模式。
    @Published var hdrPictureModeFollowEnabled: Bool = UserDefaults.standard.bool(forKey: "hdr_picture_mode_follow_enabled") {
        didSet {
            UserDefaults.standard.set(hdrPictureModeFollowEnabled, forKey: "hdr_picture_mode_follow_enabled")
        }
    }
    @Published var ldJarStatusText = ""
    /// 显示器当前是否处于 4K UI 模式（由 check4KState 检测得到）
    @Published var is4KUI = false
    @Published var freesyncMemoryEnabled = UserDefaults.standard.bool(forKey: "freesync_mode_memory_enabled")
    @Published var hdrMemoryStatusText = ""
    // 软件更新检查状态
    @Published var autoCheckUpdates: Bool = (
        UserDefaults.standard.object(forKey: "auto_check_updates") == nil
            ? true : UserDefaults.standard.bool(forKey: "auto_check_updates")
    ) {
        didSet {
            UserDefaults.standard.set(autoCheckUpdates, forKey: "auto_check_updates")
        }
    }
    @Published var availableUpdate: AppUpdateInfo? = nil
    @Published var updateBannerDismissed: Bool = false
    @Published var isCheckingUpdates: Bool = false
    @Published var updateStatusText: String = ""
    @Published var showUpdateSheet: Bool = false
    var ldDeviceSuspendedPushed: Bool?
    private var ldDeviceLastRead: Date?
    private var ldDeviceReading = false
    @Published var freesyncMemoryStatusText = ""
    /// 准星是否只在游戏模式下生效。默认值 true 在 App.init() 里用
    /// register(defaults:) 注册，所以这里可以直接用 bool(forKey:)。
    @Published var crosshairGameModeOnly = UserDefaults.standard.bool(forKey: "crosshair_game_mode_only")
    @Published var crosshairModeStatusText = ""
    /// 准星联动写入进行中，挡住重入的 reconcile
    private var crosshairReconcileBusy = false
    /// 上一次对账时的画面模式，用于区分「进入游戏模式」与「一直在游戏模式」
    var crosshairLastMode: String?
    /// 本 app 是否已获辅助功能权限（和终端是两回事，各算各的）
    @Published var accessibilityTrusted = HotkeyManager.isTrusted

    /// 快捷键诊断日志。默认关闭：正常打字时每按一个不匹配的键都会记一行，很快把日志刷满。
    @Published var hotkeyDebugEnabled = UserDefaults.standard.bool(forKey: "hotkey_debug") {
        didSet { UserDefaults.standard.set(hotkeyDebugEnabled, forKey: "hotkey_debug") }
    }
    @Published var hotkeys: [String: HotkeyConfig] = AppState.loadHotkeys()
    @Published var adjustHotkeys: [AdjustHotkeyConfig] = AppState.loadAdjustHotkeys()

    /// 是否把系统亮度调节键接管为显示器背光调节。
    /// 开启后 HotkeyManager 会吞掉系统亮度调节键事件，内置屏幕不再跟着变。
    @Published var mediaBrightnessKeysEnabled = UserDefaults.standard.bool(forKey: "media_brightness_keys_enabled") {
        didSet {
            UserDefaults.standard.set(mediaBrightnessKeysEnabled, forKey: "media_brightness_keys_enabled")
            applyHotkeys()
            if mediaBrightnessKeysEnabled, !HotkeyManager.isTrusted {
                HotkeyManager.requestAccessibility()
            }
        }
    }

    /// 亮度调节键每按一次的背光步长
    @Published var mediaBrightnessStep = UserDefaults.standard.object(forKey: "media_brightness_step") as? Int ?? 5 {
        didSet { UserDefaults.standard.set(mediaBrightnessStep, forKey: "media_brightness_step") }
    }

    /// 亮度调节键是否显示 macOS 原生亮度 OSD（而不是本应用 HUD）。
    /// 走私有 OSDUIHelper，失败会自动回退到 HUD。
    @Published var mediaBrightnessNativeOSD = UserDefaults.standard.object(forKey: "media_brightness_native_osd") as? Bool ?? true {
        didSet { UserDefaults.standard.set(mediaBrightnessNativeOSD, forKey: "media_brightness_native_osd") }
    }

    /// 多屏时是否只在焦点位于目标显示器上才拦截亮度键；焦点不在时就交回系统。
    @Published var mediaBrightnessFocusOnly = UserDefaults.standard.object(forKey: "media_brightness_focus_only") as? Bool ?? true {
        didSet { UserDefaults.standard.set(mediaBrightnessFocusOnly, forKey: "media_brightness_focus_only") }
    }

    /// 目标显示器的系统名称（用于多屏焦点判断），默认按 EDID 名 "Mi Monitor"。
    @Published var mediaBrightnessDisplayName = UserDefaults.standard.string(forKey: "media_brightness_display_name") ?? "Mi Monitor" {
        didSet { UserDefaults.standard.set(mediaBrightnessDisplayName, forKey: "media_brightness_display_name") }
    }

    /// 是否把系统音量调节键接管为显示器音量。
    /// 只在「当前默认音频输出匹配目标设备」时生效，否则交回系统去调内置扬声器/AirPods。
    @Published var mediaVolumeKeysEnabled = UserDefaults.standard.bool(forKey: "media_volume_keys_enabled") {
        didSet {
            UserDefaults.standard.set(mediaVolumeKeysEnabled, forKey: "media_volume_keys_enabled")
            applyHotkeys()
            if mediaVolumeKeysEnabled {
                if !HotkeyManager.isTrusted { HotkeyManager.requestAccessibility() }
                refreshMediaVolumeState()
            }
        }
    }

    /// 关掉原生音量 OSD 时，每按一次的音量步长
    @Published var mediaVolumeStep = UserDefaults.standard.object(forKey: "media_volume_step") as? Int ?? 5 {
        didSet { UserDefaults.standard.set(mediaVolumeStep, forKey: "media_volume_step") }
    }

    /// 音量键是否显示 macOS 原生音量 OSD（走私有 OSDUIHelper，失败回退本应用 HUD）。
    @Published var mediaVolumeNativeOSD = UserDefaults.standard.object(forKey: "media_volume_native_osd") as? Bool ?? true {
        didSet { UserDefaults.standard.set(mediaVolumeNativeOSD, forKey: "media_volume_native_osd") }
    }

    /// 是否只在默认音频输出匹配指定名称时才接管音量键
    @Published var mediaVolumeOutputGateEnabled = UserDefaults.standard.object(forKey: "media_volume_output_gate") as? Bool ?? true {
        didSet { UserDefaults.standard.set(mediaVolumeOutputGateEnabled, forKey: "media_volume_output_gate") }
    }

    /// 目标音频输出设备名（CoreAudio 设备名，匹配用「包含」）
    @Published var mediaVolumeOutputName = UserDefaults.standard.string(forKey: "media_volume_output_name") ?? "Mi Monitor" {
        didSet { UserDefaults.standard.set(mediaVolumeOutputName, forKey: "media_volume_output_name") }
    }

    /// 调节显示器音量/静音时是否在显示器端弹出系统音量条（Android AudioManager FLAG_SHOW_UI）
    @Published var showVolumeOSD = UserDefaults.standard.object(forKey: "show_volume_osd") as? Bool ?? false {
        didSet { UserDefaults.standard.set(showVolumeOSD, forKey: "show_volume_osd") }
    }

    @Published var hdrLastState: Bool?
    var hdrLastHostState: Bool?
    var hdrLastKnownPrimaryMode: Int?
    private var pendingHdrModeFollowWork: DispatchWorkItem?
    private var pendingHdrModeFollowTarget: (target: Int, isHDR: Bool, reason: String)?
    var pendingHdrPresetSlotWork: DispatchWorkItem?
    private var pendingHdrMemoryReapplyWork: DispatchWorkItem?
    private var logFileHandle: FileHandle?
    private var logFileURL: URL?
    private var sourcePollTimer: Timer?
    private var hdrPollTimer: Timer?
    private var volumePollTimer: Timer?
    private var monitorTimer: Timer?
    private var startupConnectWork: DispatchWorkItem?
    private var terminateObserver: NSObjectProtocol?
    private var displayLifecycleObservers: [NSObjectProtocol] = []
    private var displayRecoveryWork: DispatchWorkItem?
    private var lastDisplayIDs: Set<CGDirectDisplayID> = []
    private var sourcePollArmed = false
    private var monitorChecking = false
    private var monitorTick = 0
    var shuttingDown = false
    private var lastMonitorFailState = ""
    /// 切页时刻，用于统计刷新耗时
    private var pageAppearTimes: [String: Date] = [:]
    private var pendingWatchPages: Set<String> = []
    private var daemonWatchDebounceWork: DispatchWorkItem?

    private static let timeFormatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "HH:mm:ss"
        return f
    }()

    private static let fileTimeFormatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "yyyyMMdd_HHmmss"
        return f
    }()

    init() {
        AudioOutputMonitor.startObservingDefaultOutput()
        adb.connectionMode = connectionMode
        attachDaemonEventCallback(to: adb)
        if !ipInput.isEmpty, KnownDeviceStore.device(in: knownDevices, matchingIP: ipInput) != nil {
            selectedDevice = ipInput
        }
        startPresetFeatures()
        log("系统就绪，等待连接...（连接模式：\(connectionMode.shortLabel)）")
        if FileManager.default.isExecutableFile(atPath: adb.adbPath) {
            log("ADB: \(adb.adbPath)")
        } else {
            log("ADB 不可用：找不到 \(adb.adbPath)。开发构建请先运行 macos/build_app.sh 下载 adb。")
        }
        hotkeyManager.onTrigger = { [weak self] id in self?.handleHotkeyTrigger(id) }
        // 诊断默认关闭：每按一个不匹配的键就写一行日志，正常打字会把日志刷满。
        // 在「自定义全局快捷键」面板里按需打开。
        hotkeyManager.onKeyCodeMatch = { [weak self] code, flags, expected in
            guard let self, self.hotkeyDebugEnabled else { return }
            self.log("快捷键诊断: 按键码 \(code) 命中，但修饰键不符（实收 \(flags.rawValue) / 期望 \(expected.rawValue)）")
        }
        // 亮度/音量这类系统媒体键的诊断。用来区分「系统没发事件」和「解析没命中」。
        hotkeyManager.onMediaKeyEvent = { [weak self] keyType, isDown in
            guard let self, self.hotkeyDebugEnabled else { return }
            self.log("媒体键诊断: 类型 \(keyType) \(isDown ? "按下" : "抬起")")
        }
        hotkeyManager.onKeyEvent = { [weak self] event in
            guard let self, self.hotkeyDebugEnabled else { return }
            let keyCode = event.getIntegerValueField(.keyboardEventKeycode)
            let now = Date()
            let isMediaKey = [72, 73, 74, 144, 145].contains(keyCode)
            guard isMediaKey || now.timeIntervalSince(self.lastKeyEventLogAt) >= 1.0 else { return }
            self.lastKeyEventLogAt = now
            self.log("按键诊断: keyDown code=\(keyCode) · \(self.hotkeyManager.diagnosticStatus)")
        }
        // 媒体键拦截门：亮度键看多屏焦点，音量键看当前默认音频输出，其余一律放行。
        hotkeyManager.shouldHandleMediaKey = { [weak self] keyType in
            guard let self else { return false }
            // 不能处理时交给系统：断开/预设期间如果还吞掉事件，用户会得到“按键没反应”。
            let decision = self.mediaKeyDecision(for: keyType)
            self.logMediaKeyDecision(keyType: keyType, decision: decision)
            return decision.allowed
        }
        hotkeyManager.onTapDisabled = { [weak self] in
            self?.log("快捷键诊断: 事件监听被系统禁用，已尝试恢复 · \(self?.hotkeyManager.diagnosticStatus ?? "")")
        }
        startObservingDisplayLifecycle()
        applyHotkeys()
        hotkeyManager.start()
        menuBarWheelMonitor = MenuBarWheelMonitor { [weak self] steps in
            self?.adjustBacklightByWheel(steps: steps)
        }
        menuBarWheelMonitor?.start()
        logMediaKeyEnvironment("startup")
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.0) { [weak self] in
            self?.logMediaKeyEnvironment("startup-delayed")
        }
        updateHdrMemoryStatus()
        updateFreesyncMemoryStatus()
        updateCrosshairModeStatus()
        hdrPollTimer = Timer.scheduledTimer(withTimeInterval: 3.0, repeats: true) { [weak self] _ in
            self?.pollHdrState()
        }
        // 音量缓存：显示器自带的遥控器/按键也能改音量，定期回读一次，
        // 避免下次按 Mac 音量键时从过期值起步。
        volumePollTimer = Timer.scheduledTimer(withTimeInterval: 5.0, repeats: true) { [weak self] _ in
            self?.refreshMediaVolumeState()
        }
        // 用主可执行文件的大小 + 修改时间（附加版本号）作为指纹，无需手动改版本号也能识别覆盖更新；
        // 若启用了快捷键/媒体键却未获辅助功能权限，弹出置顶引导悬浮窗。
        let currentAppFingerprint = Self.currentAppBuildFingerprint()
        let previousAppFingerprint = UserDefaults.standard.string(forKey: "last_launched_app_fingerprint")
        let isVersionUpdated = (previousAppFingerprint != nil && previousAppFingerprint != currentAppFingerprint)
        UserDefaults.standard.set(currentAppFingerprint, forKey: "last_launched_app_fingerprint")

        if !accessibilityTrusted && hasAnyShortcutFeatureEnabled {
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.2) { [weak self] in
                guard let self, !HotkeyManager.isTrusted else { return }
                self.showAccessibilityGuide(isVersionUpdated: isVersionUpdated)
            }
        }

        // 先把 adb server 预热起来，省得自动连接那一步还要等它冷启动
        runConnectionTask { self.adb.warmUpServer() }

        // 启动后自动连接上次设备（原版延迟 900ms，等窗口先出来）
        let startupWork = DispatchWorkItem { [weak self] in
            self?.autoConnectOnStartup()
        }
        startupConnectWork = startupWork
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.9, execute: startupWork)
        // adb 链路监控（对应原版 _monitor_adb_server）。
        // 每 6 秒一跳：未连接时每跳都重试（故障恢复要快），已连接时每 5 跳体检一次。
        monitorTimer = Timer.scheduledTimer(withTimeInterval: 6.0, repeats: true) { [weak self] _ in
            guard let self else { return }
            self.monitorTick &+= 1
            if self.isConnected && self.monitorTick % 5 != 0 { return }
            self.monitorAdbServer()
        }
        // 退出时清理独占 adb server（issue #25）：否则 fork-server 残留并持续重连离线设备。
        terminateObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.willTerminateNotification, object: nil, queue: .main
        ) { [weak self] _ in
            self?.cleanupOnExit()
        }
        scheduleStartupUpdateCheck()
    }

    func cancelAllPendingWorkAndTimers() {
        startupConnectWork?.cancel()
        startupConnectWork = nil
        cancelPendingHdrModeFollow()
        cancelPendingHdrPresetSlotApply()
        pendingRefreshWork?.cancel()
        pendingRefreshWork = nil
        daemonWatchDebounceWork?.cancel()
        daemonWatchDebounceWork = nil
        pendingWatchPages.removeAll()
        for item in cyclePending.values { item.work.cancel() }
        cyclePending.removeAll()
        for item in adjustPendingWork.values { item.cancel() }
        adjustPendingWork.removeAll()
        adjustPendingValues.removeAll()
        mediaBrightnessCommit?.cancel()
        mediaBrightnessCommit = nil
        mediaBrightnessIdleWork?.cancel()
        mediaBrightnessIdleWork = nil
        mediaVolumeCommit?.cancel()
        mediaVolumeCommit = nil
        mediaBrightnessFastGeneration &+= 1
        mediaBrightnessExternalWriteEpoch &+= 1
        mediaVolumeExternalWriteEpoch &+= 1
        mediaVolumeReadGeneration &+= 1
        mediaBrightnessFastInFlight = false
        mediaBrightnessCommitInFlight = false
        mediaBrightnessCommitGeneration.invalidate()
        mediaVolumeCommitInFlight = false
        mediaMuteQueryGeneration &+= 1
        mediaBrightnessPreview = nil
        mediaBrightnessHardware = nil
        HUDWindow.shared.endCountdown()
    }

    func resetMediaControlState(invalidatePages: Bool = true) {
        pendingRefreshWork?.cancel()
        pendingRefreshWork = nil
        mediaBrightnessCommit?.cancel()
        mediaBrightnessCommit = nil
        mediaBrightnessIdleWork?.cancel()
        mediaBrightnessIdleWork = nil
        mediaVolumeCommit?.cancel()
        mediaVolumeCommit = nil
        mediaBrightnessFastGeneration &+= 1
        mediaBrightnessExternalWriteEpoch &+= 1
        mediaVolumeExternalWriteEpoch &+= 1
        mediaVolumeReadGeneration &+= 1
        mediaBrightnessFastInFlight = false
        mediaBrightnessCommitInFlight = false
        mediaBrightnessCommitGeneration.invalidate()
        mediaVolumeCommitInFlight = false
        mediaBrightnessPreview = nil
        mediaBrightnessHardware = nil
        mediaVolumePreview = nil
        mediaVolumeHardware = nil
        mediaVolumeMuted = nil
        mediaVolumeNeedsUnmute = false
        mediaMuteToggleInFlight = false
        mediaMuteQueryGeneration &+= 1
        mediaVolumeFallbackLogged = false
        if invalidatePages {
            for page in Self.refreshablePages {
                _ = pageRefreshIntent.begin(page)
            }
        }
    }

    func invalidateMediaBrightnessForExternalWrite() {
        mediaBrightnessCommit?.cancel()
        mediaBrightnessCommit = nil
        mediaBrightnessIdleWork?.cancel()
        mediaBrightnessIdleWork = nil
        mediaBrightnessFastGeneration &+= 1
        mediaBrightnessCommitGeneration.invalidate()
        mediaBrightnessExternalWriteEpoch &+= 1
        mediaBrightnessFastInFlight = false
        mediaBrightnessCommitInFlight = false
        mediaBrightnessPreview = nil
        mediaBrightnessHardware = nil
    }

    private func startObservingDisplayLifecycle() {
        lastDisplayIDs = currentDisplayIDs()
        let workspaceCenter = NSWorkspace.shared.notificationCenter
        let notifications: [(NotificationCenter, Notification.Name)] = [
            (NotificationCenter.default, NSApplication.didChangeScreenParametersNotification),
            (workspaceCenter, NSWorkspace.screensDidWakeNotification),
            (workspaceCenter, NSWorkspace.didWakeNotification),
            (workspaceCenter, NSWorkspace.sessionDidBecomeActiveNotification),
        ]
        displayLifecycleObservers = notifications.map { center, name in
            center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                self?.handleDisplayLifecycleNotification(name)
            }
        }
    }

    private func currentDisplayIDs() -> Set<CGDirectDisplayID> {
        Set(NSScreen.screens.compactMap { screen in
            (screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber)
                .map { CGDirectDisplayID($0.uint32Value) }
        })
    }

    private func handleDisplayLifecycleNotification(_ name: Notification.Name) {
        guard !shuttingDown else { return }
        let displayIDs = currentDisplayIDs()
        if name == NSApplication.didChangeScreenParametersNotification,
           displayIDs == lastDisplayIDs {
            return
        }
        lastDisplayIDs = displayIDs
        scheduleDisplayRecovery(reason: name.rawValue)
    }

    private func scheduleDisplayRecovery(reason: String) {
        guard !shuttingDown else { return }
        displayRecoveryWork?.cancel()
        let work = DispatchWorkItem { [weak self] in
            guard let self, !self.shuttingDown else { return }
            self.displayRecoveryWork = nil
            self.resetMediaControlState(invalidatePages: false)
            let started = self.hotkeyManager.restart()
            AudioOutputMonitor.invalidateCache(reason: "display-recovery")
            self.logMediaKeyEnvironment("display-recovery:\(reason)")
            if self.isConnected {
                self.loadedPages.remove("picture")
                self.loadedPages.remove("source")
                self.loadingPages.remove("picture")
                self.loadingPages.remove("source")
                self.refreshPage("picture")
                self.refreshPage("source")
                self.refreshMediaVolumeState()
                self.runMediaControlHealthCheck(reason: "display-recovery")
            }
            self.log("显示环境恢复: \(reason) · tap=\(started ? "ok" : "failed")")
        }
        displayRecoveryWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.75, execute: work)
    }

    /// 退出清理：停自愈/定时器并 kill 本应用独占的 adb server。
    private func cleanupOnExit() {
        shuttingDown = true
        displayRecoveryWork?.cancel()
        displayRecoveryWork = nil
        for observer in displayLifecycleObservers {
            NotificationCenter.default.removeObserver(observer)
            NSWorkspace.shared.notificationCenter.removeObserver(observer)
        }
        displayLifecycleObservers.removeAll()
        connectionIntent.disconnect()
        cancelAllPendingWorkAndTimers()
        resetMediaControlState()
        sourcePollTimer?.invalidate()
        sourcePollTimer = nil
        hdrPollTimer?.invalidate()
        hdrPollTimer = nil
        volumePollTimer?.invalidate()
        volumePollTimer = nil
        monitorTimer?.invalidate()
        monitorTimer = nil
        presetTimer?.invalidate()
        presetTimer = nil
        try? logFileHandle?.close()
        logFileHandle = nil
        for work in pendingMultiHdrWorkByIP.values { work.cancel() }
        pendingMultiHdrWorkByIP.removeAll()
        var stoppedClients: [ObjectIdentifier] = []
        for client in sessionClients.values {
            let oid = ObjectIdentifier(client)
            if !stoppedClients.contains(oid) {
                stoppedClients.append(oid)
                client.stopDaemonWatch()
            }
        }
        if !stoppedClients.contains(ObjectIdentifier(adb)) {
            adb.stopDaemonWatch()
        }
        adb.killServer()
        hotkeyManager.stop()
        menuBarWheelMonitor?.stop()
    }

    deinit {
        displayRecoveryWork?.cancel()
        startupConnectWork?.cancel()
        sourcePollTimer?.invalidate()
        hdrPollTimer?.invalidate()
        volumePollTimer?.invalidate()
        monitorTimer?.invalidate()
        presetTimer?.invalidate()
        pendingPresetSave?.cancel()
        if let observer = presetWakeObserver { NSWorkspace.shared.notificationCenter.removeObserver(observer) }
        if let observer = terminateObserver { NotificationCenter.default.removeObserver(observer) }
        for observer in displayLifecycleObservers {
            NotificationCenter.default.removeObserver(observer)
            NSWorkspace.shared.notificationCenter.removeObserver(observer)
        }
        menuBarWheelMonitor?.stop()
        hotkeyManager.stop()
    }

    func setConnectionMode(_ mode: ConnectionMode) {
        guard mode != connectionMode else { return }
        connectionMode = mode
        mode.save()
        log("连接模式已切换为：\(mode.label)")
        resetMediaControlState(invalidatePages: false)

        let connectedNow = isConnected
        let request = connectionIntent.generation
        let activeIp = adb.ip
        runBackground {
            _ = self.adb.setConnectionMode(mode)
            if mode == .daemon && connectedNow && !activeIp.isEmpty {
                self.warmDaemonInBackground(request: request, targetIp: activeIp, reason: "模式切换预热")
            }
        }
    }

    private func warmDaemonInBackground(request: Int, targetIp: String, reason: String) {
        let ready = (try? adb.ensureDaemon(check: false)) ?? false
        DispatchQueue.main.async { [weak self] in
            guard let self,
                  self.isConnected,
                  self.connectionIntent.isCurrent(request),
                  self.adb.ip == targetIp,
                  self.connectionMode == .daemon else { return }
            self.log(ready ? "混合加速 Daemon 就绪（\(reason)）" : "混合加速 Daemon 暂未就绪，已保留标准 ADB 回退")
        }
    }

    /// 每个会话 client 都要注册：多屏模式下新建的 AdbClient 否则收不到实时推送。
    /// 事件按 ip 过滤（见 handleDaemonWatchEvent），非活跃设备的事件会被忽略。
    func attachDaemonEventCallback(to client: AdbClient) {
        client.setDaemonEventCallback { [weak self] ip, key, value in
            DispatchQueue.main.async {
                self?.handleDaemonWatchEvent(ip: ip, key: key, value: value)
            }
        }
    }

    private func handleDaemonWatchEvent(ip: String, key: String, value: String) {
        guard !shuttingDown, !isPresetBusy else { return }
        if multiDeviceModeEnabled, !ip.isEmpty, ip != adb.ip {
            handleMultiDeviceDaemonEvent(ip: ip, key: key, value: value)
            return
        }
        guard isConnected, !adb.ip.isEmpty, adb.ip == ip else { return }
        let sinceWrite = ProcessInfo.processInfo.systemUptime - adb.lastLocalWriteUptime
        if sinceWrite < 1.6 { return }
        if !key.hasPrefix("jni:")
            && key != "picture_mode"
            && key != "picture_preset_scenario"
            && key != "power_picture_off"
            && key != "picture_color_temperature"
            && currentValues[key] == value {
            return
        }
        let pages = RegisterMap.classifyWatchedKeyPages(key)
        guard !pages.isEmpty else { return }
        pendingWatchPages.formUnion(pages)
        daemonWatchDebounceWork?.cancel()
        let work = DispatchWorkItem { [weak self] in
            self?.flushWatchedPageRefreshes()
        }
        daemonWatchDebounceWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.3, execute: work)
    }

    private func flushWatchedPageRefreshes() {
        let pages = pendingWatchPages
        pendingWatchPages.removeAll()
        daemonWatchDebounceWork = nil
        guard !pages.isEmpty, !shuttingDown, isConnected, !isPresetBusy else { return }
        let sinceWrite = ProcessInfo.processInfo.systemUptime - adb.lastLocalWriteUptime
        if sinceWrite < 1.6 { return }
        for page in ["picture", "game", "source", "light"] where pages.contains(page) {
            loadedPages.remove(page)
            refreshPage(page)
        }
    }

    /// 探活并自愈。
    ///
    /// 两种失效都会表现为连不上：server 长时间运行后失效（报 "No route to host"），
    /// 以及 adb connect 后卡在 offline 不翻转。两者都靠 kill-server + start-server 治，
    /// 但设备侧清掉旧 transport 需要时间，所以要反复重试而不是只试一次。
    private func monitorAdbServer() {
        guard !shuttingDown, !monitorChecking else { return }
        guard connectionIntent.allowsAutomaticRecovery else { return }
        // 正在连接/扫描时不要插手：监控会重启 adb server，而重启会把
        // 进行中的连接打断，于是「越监控越连不上」。这是之前冷启动很慢的元凶。
        switch connectionStatus {
        case .connecting, .scanning: return
        case .disconnected, .connected: break
        }

        // 未连接时也要能重试，所以目标从 adb.ip 兜底到上次保存的 IP
        let target = adb.ip.isEmpty
            ? (UserDefaults.standard.string(forKey: "saved_ip") ?? "").trimmingCharacters(in: .whitespaces)
            : adb.ip
        guard !target.isEmpty else { return }

        let wasConnected = isConnected    // 在主线程序上读，避免后台 sync 主线程
        let request = connectionIntent.generation
        let modeSnapshot = connectionMode
        monitorChecking = true
        runConnectionTask {
            defer { DispatchQueue.main.async { self.monitorChecking = false } }

            let probe = self.adb.transaction { () -> (ok: Bool, state: String, model: String, serial: String, daemonOk: Bool?) in
                guard DispatchQueue.main.sync(execute: {
                    self.connectionIntent.isCurrent(request) && self.connectionIntent.allowsAutomaticRecovery
                }) else {
                    return (false, "cancelled", "", "", nil)
                }

                if self.adb.ip.isEmpty { self.adb.ip = target }

                if wasConnected && self.adb.deviceState() == "device" && self.adb.transportWorks() {
                    var daemonOk: Bool?
                    if modeSnapshot == .daemon {
                        daemonOk = (try? self.adb.ensureDaemon(check: false)) ?? false
                    }
                    return (true, "device", "", "", daemonOk)
                }

                if !self.adb.isServerAlive() { self.adb.restartServer() }
                let (ok, state) = self.adb.ensureConnected()
                guard ok else {
                    if !wasConnected && self.adb.ip == target {
                        self.adb.ip = ""
                    }
                    return (false, state, "", "", nil)
                }
                self.adb.unignoreScanIP(target)
                self.adb.ensureJars()
                var daemonOk: Bool?
                if modeSnapshot == .daemon {
                    daemonOk = (try? self.adb.ensureDaemon(check: false)) ?? false
                }
                let identity = self.adb.getDeviceIdentity()
                return (true, state, identity.model, identity.serial, daemonOk)
            }

            if probe.state == "cancelled" { return }

            DispatchQueue.main.async {
                guard self.connectionIntent.isCurrent(request),
                      self.connectionIntent.allowsAutomaticRecovery else {
                    if !self.isConnected && self.adb.ip == target {
                        self.adb.ip = ""
                    }
                    return
                }
                if probe.ok {
                    let ip = target
                    if !probe.model.isEmpty || !probe.serial.isEmpty {
                        self.recordKnownDevice(ip: ip, model: probe.model, serial: probe.serial)
                    }
                    let detail = self.connectedDetail(ip: ip, model: probe.model)
                    self.connectionStatus = .connected(detail)
                    if !wasConnected {
                        // 关键：恢复后必须把连接状态也置回已连接，
                        // 否则界面一直以为"未连接"，点任何页面都会被弹回主页。
                        self.log("已连接: \(detail)")
                        self.loadedPages = []
                        self.loadingPages = []
                        self.refreshPage("picture")
                        self.refreshPage("game")
                        self.refreshPage("source")
                        self.pollHdrState(force: true)
                        self.checkAutomaticTasks()
                        self.check4KState()
                        self.checkGuardian()
                        self.refreshMediaVolumeState()
                    }
                    if probe.daemonOk == true && !wasConnected {
                        self.log("混合加速 Daemon 已就绪")
                    }
                    self.lastMonitorFailState = ""
                } else if self.isConnected {
                    self.adb.ip = ""
                    self.adb.resetDaemonState(removeForward: false)
                    self.connectionStatus = .disconnected
                    self.resetMediaControlState()
                    self.currentValues = [:]
                    self.loadedPages = []
                    self.loadingPages = []
                    self.activeSource = "未知"
                    self.activeSoundOutput = "未知"
                    self.hdrLastState = nil
                    self.hdrLastHostState = nil
                    self.hdrLastKnownPrimaryMode = nil
                    self.stopSourcePolling()
                    self.log("ADB 链路恢复失败: \(probe.state)")
                } else if self.lastMonitorFailState != probe.state {
                    // 未连接状态下只在失败原因变化时记一次，避免每 6 秒刷屏
                    self.lastMonitorFailState = probe.state
                    self.log("自动重连失败: \(probe.state)")
                }
            }
        }
    }

    // MARK: - 通用工具

    var isConnected: Bool {
        if case .connected = connectionStatus { return true }
        return false
    }

    var statusText: String {
        switch connectionStatus {
        case .disconnected: return "未连接"
        case .connecting: return "连接中"
        case .connected(let detail): return "已连接 (\(detail))"
        case .scanning: return "正在扫描内网..."
        }
    }

    var statusColor: Color {
        switch connectionStatus {
        case .disconnected: return Color(red: 0.85, green: 0.23, blue: 0.0)
        case .connecting, .scanning: return Color(red: 0.72, green: 0.36, blue: 0.0)
        case .connected: return Color(red: 0.06, green: 0.49, blue: 0.25)
        }
    }

    /// 当前生效的 MTK 画面场景（非 0 的 picture_preset_scenario 优先，否则退回 picture_mode）
    var activePictureSceneMode: Int? {
        if let rawScenario = currentValues["picture_preset_scenario"]?.trimmingCharacters(in: .whitespacesAndNewlines),
           let scenario = Int(rawScenario), scenario != 0 {
            return scenario
        }
        guard let rawMode = currentValues["picture_mode"]?.trimmingCharacters(in: .whitespacesAndNewlines) else {
            return nil
        }
        return Int(rawMode)
    }

    /// 供「标准 / 游戏 / 电影」三键选择器使用的高亮键值（子模式与 HDR 同组归并到 14/10/9）
    var selectedModeButtonValue: Int {
        guard let mode = activePictureSceneMode else { return -1 }
        return RegisterMap.primaryPictureMode(for: mode) ?? mode
    }

    /// 当前 HDR 信号状态：单屏单外接屏时优先采用主机侧外接屏 EDR 状态；
    /// 多屏/多外接屏激活显示器侧判定时严格使用活跃显示器自身 `picture_mode`。
    func currentHdrSignalState() -> Bool {
        if isMonitorSideHDRDetectionActive {
            return monitorSideActiveHdrSignalState()
        }
        if let host = HDRDetector.hostSideHDRState() {
            return host
        }
        let modeText = activePictureSceneMode.map(String.init) ?? currentValues["picture_mode"]
        if let modeText, !modeText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return HDRDetector.monitorSideHDR(pictureMode: modeText)
        }
        return hdrLastState ?? false
    }

    /// 当前是否处于 HDR / Dolby Vision 场景
    var currentSceneIsHDR: Bool {
        currentHdrSignalState()
    }

    var pictureModeHint: String {
        if RegisterMap.isScreenOffOnline(currentValues) {
            return "当前场景：息屏中（已暂停同步）"
        }
        guard let mode = activePictureSceneMode else {
            let raw = currentValues["picture_mode"]?.trimmingCharacters(in: .whitespacesAndNewlines)
            return "当前场景：未知（\(raw ?? "无")）"
        }
        if let group = RegisterMap.pictureModeGroupName(mode) {
            let detail = RegisterMap.sceneNames[mode] ?? group
            return "当前场景：\(detail)（\(mode)）"
        }
        if let scene = RegisterMap.sceneNames[mode] {
            return "当前场景：\(scene)（\(mode)）"
        }
        return "当前场景：未知场景（\(mode)），不匹配上方模式按钮"
    }

    /// 游戏模式提示的三态（移植自 _update_game_mode_hint）
    enum GameModeState { case unknown, active, inactive }

    var gameModeState: GameModeState {
        // 两个键任一有有效值就算"已知"；原版还会容忍 "null"/"N/A"
        let keys = ["picture_mode", "picture_preset_scenario"]
        let known = keys.contains { key in
            guard let v = currentValues[key]?.trimmingCharacters(in: .whitespacesAndNewlines) else { return false }
            return !v.isEmpty && v != "null" && v != "N/A"
        }
        guard known else { return .unknown }
        let isGame = keys.contains { RegisterMap.isGamePictureMode(currentValues[$0]) }
        return isGame ? .active : .inactive
    }

    var gameModeHintText: String {
        switch gameModeState {
        case .unknown: return "当前画面模式未知；高亮值尚未确认是否生效。"
        case .active: return "当前为游戏模式；下方高亮为当前生效值。"
        case .inactive: return "当前不是游戏模式；下方高亮为记忆值，功能当前未生效。"
        }
    }

    /// 未知 / 非游戏模式用琥珀色警示，游戏模式用常规色
    var gameModeHintIsWarning: Bool { gameModeState != .active }

    var isCustomColorTemp: Bool { intValue("picture_color_temperature", default: 1) == 3 }

    func intValue(_ key: String, default fallback: Int) -> Int {
        guard let s = currentValues[key],
              let v = Int(s.trimmingCharacters(in: .whitespacesAndNewlines)) else { return fallback }
        return v
    }

    private func clamp(_ v: Int, _ lo: Int, _ hi: Int) -> Int { max(lo, min(hi, v)) }

    func log(_ message: String) {
        let line = "[\(Self.timeFormatter.string(from: Date()))] \(message)"
        DispatchQueue.main.async {
            self.logLines.append(line)
            if self.logLines.count > 500 {
                self.logLines.removeFirst(self.logLines.count - 500)
            }
            self.logSeq &+= 1
            if self.logToFileEnabled, let handle = self.logFileHandle {
                try? handle.write(contentsOf: (line + "\n").data(using: .utf8)!)
            }
        }
    }

    func runBackground(_ work: @escaping () -> Void) {
        deviceQueue.async(execute: work)
    }

    private func runConnectionTask(_ work: @escaping () -> Void) {
        guard !shuttingDown else { return }
        connectionQueue.async(execute: work)
    }

    // MARK: - 连接 / 扫描

    /// 启动时自动连接上次设备；没记录就扫描内网（对应原版 _auto_connect_on_startup）。
    func autoConnectOnStartup() {
        guard connectionIntent.allowsStartupAttempt else { return }
        guard !isConnected else { return }
        // 多屏模式：按「自动连接」勾选的设备启动。未勾选任何设备时退回单屏 saved_ip 逻辑。
        if multiDeviceModeEnabled, !autoConnectIPs.isEmpty {
            log("启动多屏自动连接: \(autoConnectIPs.sorted().joined(separator: ", "))")
            for ip in autoConnectIPs.sorted() { connectMultiDevice(ip: ip) }
            return
        }
        let saved = (UserDefaults.standard.string(forKey: "saved_ip") ?? "")
            .trimmingCharacters(in: .whitespaces)
        if saved.isEmpty {
            log("启动自动连接: 未找到上次设备，开始扫描内网")
            scanNet(isAuto: true)
            return
        }
        ipInput = saved
        log("启动自动连接: 尝试连接上次设备 \(saved)")
        connect(isAuto: true)
    }

    func connect(isAuto: Bool = false) {
        let ip = ipInput.trimmingCharacters(in: .whitespaces)
        guard !ip.isEmpty else { log("请输入显示器 IP 地址"); return }
        if multiDeviceModeEnabled && !isAuto {
            connectMultiDevice(ip: ip)
            return
        }
        let previousIP = adb.ip
        let isSwitchingDevice = !previousIP.isEmpty && previousIP != ip
        if isSwitchingDevice {
            pendingPresetSave?.cancel()
            pendingPresetSave = nil
            cancelAllPendingWorkAndTimers()
            resetMediaControlState()
            for page in Self.refreshablePages {
                _ = pageRefreshIntent.begin(page)
            }
            currentValues = [:]
            loadedPages = []
            loadingPages = []
            activeSource = "未知"
            activeSoundOutput = "未知"
            mediaVolumePreview = nil
            mediaVolumeHardware = nil
            mediaVolumeMuted = nil
            mediaVolumeNeedsUnmute = false
            mediaMuteToggleInFlight = false
            memcPrompt = nil
            guardianMigrationPrompt = false
            crosshairLastMode = nil
            hdrLastState = nil
            hdrLastHostState = nil
            hdrLastKnownPrimaryMode = nil
            stopSourcePolling()
        }
        let request = connectionIntent.beginConnection()
        UserDefaults.standard.set(ip, forKey: "saved_ip")
        adb.ip = ip
        connectionStatus = .connecting
        if !isAuto {
            let label = deviceDisplayLabel(forIP: ip)
            log(isSwitchingDevice ? "正在切换显示器至 \(label)..." : "正在连接 \(label)...")
        }

        runConnectionTask {
            if isSwitchingDevice {
                _ = self.adb.disconnect(ip: previousIP)
            }
            let (ok, state) = self.adb.ensureConnected()

            if ok {
                guard DispatchQueue.main.sync(execute: { self.connectionIntent.isCurrent(request) }) else { return }
                self.adb.unignoreScanIP(ip)
                // 连接后先确保 JNI 依赖的 jar 已部署到设备（原版 check_and_heal_jar）
                self.adb.ensureJars()
                var daemonReady = false
                if self.adb.isDaemonMode {
                    daemonReady = (try? self.adb.ensureDaemon(check: false)) ?? false
                }
                guard DispatchQueue.main.sync(execute: { self.connectionIntent.isCurrent(request) }) else { return }
                let identity = self.adb.getDeviceIdentity()
                let model = identity.model
                let serial = identity.serial
                DispatchQueue.main.async {
                    guard self.connectionIntent.isCurrent(request) else { return }
                    self.recordKnownDevice(ip: ip, model: model, serial: serial)
                    let detail = self.connectedDetail(ip: ip, model: model)
                    self.connectionStatus = .connected(detail)
                    self.log(isAuto ? "启动自动连接成功: \(detail)" : "已连接: \(detail)")
                    if self.connectionMode == .daemon {
                        self.log(daemonReady ? "混合加速 Daemon 已就绪" : "混合加速 Daemon 预热未就绪，已保留标准 ADB 回退")
                    }
                    self.loadedPages = []
                    self.loadingPages = []
                    self.activeSource = "未知"
                    self.activeSoundOutput = "未知"
                    self.hdrLastState = nil
                    self.hdrLastHostState = nil
                    self.hdrLastKnownPrimaryMode = nil
                    // scannedDevices 只存在内存里、不持久化：重启后列表是空的，
                    // 虽然自动连上了保存的 IP，下拉框却还显示占位符。
                    // 这里把当前 IP 补进列表，保证下拉框显示的就是实际连的设备。
                    if !ip.isEmpty {
                        if !model.isEmpty { self.scannedDeviceModels[ip] = model }
                        if let idx = self.scannedDevices.firstIndex(of: ip) {
                            self.scannedDevices.remove(at: idx)
                        }
                        self.scannedDevices.insert(ip, at: 0)
                        self.selectedDevice = ip
                    }
                    // 连接后预刷画面、游戏与信号源（Daemon 模式下仅毫秒级；确保菜单栏和快捷键同步）
                    self.refreshPage("picture")
                    self.refreshPage("game")
                    self.refreshPage("source")
                    self.pollHdrState(force: true)
                    self.checkAutomaticTasks()
                    self.check4KState()
                    // 原版连接后还会检测保活守护状态（QTimer 1800ms）
                    self.checkGuardian()
                    self.refreshMediaVolumeState()
                }
            } else {
                DispatchQueue.main.async {
                    guard self.connectionIntent.isCurrent(request) else { return }
                    if self.adb.ip == ip {
                        self.adb.ip = ""
                    }
                    self.connectionStatus = .disconnected
                    if isAuto {
                        self.log("启动自动连接失败: \(state)，开始扫描内网")
                        self.scanNet(isAuto: true)
                    } else {
                        self.log("连接失败: \(state)")
                    }
                }
            }
        }
    }

    /// 进入页面时触发：懒加载该页数据 + 控制信号源轮询。
    func onPageAppear(_ page: Page) {
        if page == .source {
            startSourcePolling()
        } else {
            stopSourcePolling()
        }
        // 记下切页时刻，用于衡量「切换 → 数据上屏」的耗时
        pageAppearTimes[page.rawValue] = Date()
        refreshPage(page.rawValue)
    }

    /// 该页是否必须先连接显示器（对应原版 _PAGES_NEED_CONNECTION）。
    func needsConnection(_ page: Page) -> Bool {
        switch page {
        case .picture, .game, .source, .light, .remote: return true
        // 菜单栏配置页只改本地配置，没连显示器也能用
        case .home, .tools, .menuBar, .presets, .autoTasks: return false
        }
    }

    func disconnectAdb() {
        if multiDeviceModeEnabled && !adb.ip.isEmpty {
            disconnectMultiDevice(ip: adb.ip)
            return
        }
        pendingPresetSave?.cancel()
        pendingPresetSave = nil
        cancelAllPendingWorkAndTimers()
        resetMediaControlState()
        for page in Self.refreshablePages {
            _ = pageRefreshIntent.begin(page)
        }
        // Keep dirty identity; reconnecting this same display can still save the edit safely.
        let ip = adb.ip
        connectionIntent.disconnect()
        adb.ip = ""
        adb.resetDaemonState(removeForward: false)
        connectionStatus = .disconnected
        currentValues = [:]
        loadedPages = []
        loadingPages = []
        activeSource = "未知"
        activeSoundOutput = "未知"
        mediaVolumePreview = nil
        mediaVolumeHardware = nil
        mediaVolumeMuted = nil
        mediaVolumeNeedsUnmute = false
        mediaMuteToggleInFlight = false
        memcPrompt = nil
        guardianMigrationPrompt = false
        crosshairLastMode = nil
        hdrLastState = nil
        hdrLastHostState = nil
        hdrLastKnownPrimaryMode = nil
        stopSourcePolling()
        if !ip.isEmpty {
            runConnectionTask { _ = self.adb.disconnect(ip: ip) }
        }
        log("已断开连接")
        updateAutomaticTaskStatus()
    }

    func scanNet(isAuto: Bool = false) {
        // 多屏模式：允许在保持当前连接的同时扫描内网（找更多屏加入）；单屏仍需先断开。
        let resumeConnectedDetail: String? = {
            if case .connected(let d) = connectionStatus { return d }
            return nil
        }()
        let keepConnected = multiDeviceModeEnabled && resumeConnectedDetail != nil
        switch connectionStatus {
        case .disconnected: break
        case .connecting: log("正在连接显示器，请等待连接完成或先断开"); return
        case .connected:
            if !keepConnected { log("已连接显示器，请先断开后扫描"); return }
        case .scanning: log("正在扫描内网，请等待扫描完成"); return
        }
        if !isAuto {
            adb.clearIgnoredScanIPs()
        }
        let request = connectionIntent.beginScan()
        connectionStatus = .scanning
        scannedDevices = []
        scannedDeviceModels = [:]
        selectedDevice = ""
        log("开始扫描内网...")
        runConnectionTask {
            guard DispatchQueue.main.sync(execute: { self.connectionIntent.isCurrent(request) }) else { return }
            let subnets = NetworkScan.localIPv4Subnets()
            DispatchQueue.main.async {
                self.log("本机网段: \(subnets.isEmpty ? "未识别" : subnets.joined(separator: ", "))")
            }
            let candidates = NetworkScan.scan()
            let activeIP = DispatchQueue.main.sync { self.adb.ip }
            var found: [ScannedDevice] = []
            for ip in candidates {
                guard DispatchQueue.main.sync(execute: { self.connectionIntent.isCurrent(request) }) else { return }
                // 保持连接扫描时跳过当前活跃屏，避免把它断开
                if keepConnected, ip == activeIP { continue }
                self.log("[扫描] \(ip):5555 开放，正在验证设备型号...")
                if let device = self.adb.probeScannedDevice(ip: ip) {
                    found.append(device)
                    self.log("[扫描] 已识别 \(device.label)")
                } else { self.log("[扫描] \(ip) 未通过 ADB 验证，已跳过") }
            }
            DispatchQueue.main.async {
                guard self.connectionIntent.isCurrent(request) else { return }
                self.scannedDevices = found.map(\.ip)
                self.scannedDeviceModels = Dictionary(uniqueKeysWithValues: found.map { ($0.ip, $0.model) })
                // 保持连接的多屏扫描：恢复原连接状态，且不自动切换/重连。
                if keepConnected, let detail = resumeConnectedDetail {
                    self.connectionStatus = .connected(detail)
                } else {
                    self.connectionStatus = .disconnected
                }
                let monitors = found.filter(\.isMonitor)
                for monitor in monitors {
                    self.recordKnownDevice(ip: monitor.ip, model: monitor.model, serial: monitor.serial)
                }
                self.log("扫描完成，发现 \(found.count) 台 ADB 设备，其中 \(monitors.count) 台 MiTV 显示器")
                if !keepConnected, let target = self.connectionIntent.scanConnectionTarget(request: request, devices: found) {
                    self.selectedDevice = target.ip
                    self.ipInput = target.ip
                    self.log("扫描识别到唯一显示器，自动连接 \(self.deviceDisplayLabel(forIP: target.ip))")
                    self.connect()
                } else if monitors.count > 1 {
                    self.selectedDevice = ""
                    self.ipInput = ""
                    self.log("扫描发现多台显示器，请在下拉列表中选择，选择后自动连接")
                } else {
                    self.log("未找到可自动连接的 MiTV 显示器，可手动选择或输入 IP 连接")
                }
            }
        }
    }

    func selectScannedDevice(_ ip: String) {
        guard !ip.isEmpty else { selectedDevice = ""; return }
        if multiDeviceModeEnabled {
            selectedDevice = ip
            ipInput = ip
            activateMultiDeviceSession(ip: ip)
            return
        }
        if case .connecting = connectionStatus { log("正在连接显示器，请等待连接完成"); return }
        if case .scanning = connectionStatus { log("正在扫描内网，请等待扫描完成"); return }
        selectedDevice = ip
        ipInput = ip
        guard !isConnected || adb.ip != ip else { return }
        connect()
    }

    // MARK: - 已知显示器列表与备注管理

    /// 可供切换的已知显示器（排除因 DHCP 冲突被清空 IP、等待重扫的离线占位项）。
    var selectableKnownDevices: [KnownDevice] {
        knownDevices.filter { !$0.ip.isEmpty }
    }

    /// 首页下拉列表展示的 IP 集合：合并已保存的已知显示器 + 本次扫描到的设备（去重保序）。
    var devicePickerIPs: [String] {
        var result: [String] = []
        var seen: Set<String> = []
        for device in selectableKnownDevices {
            if seen.insert(device.ip).inserted {
                result.append(device.ip)
            }
        }
        for ip in scannedDevices {
            if !ip.isEmpty, seen.insert(ip).inserted {
                result.append(ip)
            }
        }
        return result
    }

    func knownDevice(forIP ip: String) -> KnownDevice? {
        KnownDeviceStore.device(in: knownDevices, matchingIP: ip)
    }

    func deviceDisplayLabel(forIP ip: String) -> String {
        if let device = knownDevice(forIP: ip) {
            return device.label
        }
        if let model = scannedDeviceModels[ip], !model.isEmpty {
            return "\(model) (\(ip))"
        }
        return ip
    }

    func connectedDetail(ip: String, model: String = "") -> String {
        if let device = knownDevice(forIP: ip) {
            if device.hasAlias {
                return "\(device.trimmedAlias) · \(ip)"
            }
            let resolvedModel = !model.isEmpty ? model : device.model
            return resolvedModel.isEmpty ? ip : "\(resolvedModel) · \(ip)"
        }
        return model.isEmpty ? ip : "\(model) · \(ip)"
    }

    func recordKnownDevice(ip: String, model: String, serial: String) {
        let updated = KnownDeviceStore.upsert(knownDevices, ip: ip, model: model, serial: serial)
        guard updated != knownDevices else { return }
        knownDevices = updated
        KnownDeviceStore.save(updated)
    }

    func updateDeviceAlias(id: String, alias: String) {
        let updated = KnownDeviceStore.setAlias(knownDevices, id: id, alias: alias)
        knownDevices = updated
        KnownDeviceStore.save(updated)
        if isConnected, let active = updated.first(where: { $0.id == id && $0.ip == adb.ip }) {
            connectionStatus = .connected(active.statusDetail)
        }
        if let device = updated.first(where: { $0.id == id }) {
            if device.hasAlias {
                log("已更新显示器备注：\(device.trimmedAlias) (\(device.ip))")
            } else {
                log("已清空显示器备注：\(device.label)")
            }
        }
    }

    func removeKnownDevice(id: String) {
        let removed = knownDevices.first(where: { $0.id == id })
        let updated = KnownDeviceStore.remove(knownDevices, id: id)
        knownDevices = updated
        KnownDeviceStore.save(updated)
        if let removed {
            if !isConnected, selectedDevice == removed.ip {
                selectedDevice = ""
            }
            log("已从设备列表移除：\(removed.label)")
        }
    }

    func switchToKnownDevice(_ device: KnownDevice) {
        guard !device.ip.isEmpty else { return }
        selectScannedDevice(device.ip)
    }

    /// 删除已保存/已扫描设备：先断开（若在线），再清掉已知列表、扫描列表、同步目标与自动连接集合里的残留。
    func deleteSavedDevice(ip rawIP: String) {
        let ip = rawIP.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !ip.isEmpty else { return }
        if multiDeviceModeEnabled {
            if multiDevicePool.sessions[ip] != nil { disconnectMultiDevice(ip: ip) }
        } else if adb.ip == ip {
            disconnectAdb()
        }
        if let device = knownDevices.first(where: { $0.ip == ip }) {
            removeKnownDevice(id: device.id)
        }
        if scannedDevices.contains(ip) { scannedDevices.removeAll { $0 == ip } }
        if syncTargetIPs.remove(ip) != nil { persistSyncTargets() }
        if autoConnectIPs.remove(ip) != nil { persistAutoConnect() }
        if selectedDevice == ip { selectedDevice = "" }
        if ipInput == ip { ipInput = "" }
        log("已删除设备 \(deviceDisplayLabel(forIP: ip))")
    }

    // MARK: - 改动后的合并刷新

    private var pendingRefreshWork: DispatchWorkItem?

    /// 合并「设置改动后回读真实值」的刷新。
    ///
    /// 不合并的话，连按快捷键每按一次就排一次全文刷新（21 个 settings + 6 个 JNI 键，
    /// 还要重绘整页），十几次堆起来会把 ADB 通道占满 —— 表现就是"按多了就卡"。
    /// 原版用 `_picture_mode_switch_seq` 做同样的事。
    func scheduleCoalescedRefresh(delay: TimeInterval, pages: [String]) {
        pendingRefreshWork?.cancel()
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            self.pendingRefreshWork = nil
            for page in pages { self.loadedPages.remove(page) }
            for page in pages { self.refreshPage(page) }
        }
        pendingRefreshWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    // MARK: - 页面数据加载

    /// JNI 才是硬件真实状态，settings 会漂移（比如用户用显示器自带的 OSD 改过设置，
    /// 或上一次写入只成功了一半）。下面几项一律以 JNI 回读值为准，
    /// 否则界面会显示与硬件实际不符的值。移植自 device_features.py:1381-1418。
    private func applyJniOverrides(_ values: inout [String: String]) {
        // 色域：MTK 值与 settings 值同域，直接覆盖主键和旧 OSD 键
        if let raw = values["g_video__vid_gamut_mapping_mode"], let v = Int(raw) {
            values["tv_picture_advanced_video_color_space"] = String(v)
            values["tv_picture_video_color_space"] = String(v)
        }
        // 色温：Settings.Global 与 JNI 均存 MTK 枚举，按固件 convertColorTempToXiaoMi（含 default->0）反查为 UI 枚举
        if let raw = values["g_video__clr_temp"], let v = Int(raw) {
            values["picture_color_temperature"] = String(RegisterMap.mtkToColorTemp[v] ?? 0)
        } else if let raw = values["picture_color_temperature"], let v = Int(raw) {
            values["picture_color_temperature"] = String(RegisterMap.mtkToColorTemp[v] ?? 0)
        }
        // 精密控光：覆盖官方主键和旧 OSD 键
        if let raw = values["g_video__vid_local_dimming"], let v = Int(raw) {
            values["picture_local_dimming"] = String(v)
            values["tv_picture_video_local_dimming"] = String(v)
        }
        // HDR 色调映射：OSD 索引与 MTK 底层枚举不同，需要反查
        if let raw = values["g_video__vid_hdr_tone_mapping_mode"], let v = Int(raw) {
            values["picture_hdr_tone_mapping"] = String(v)
            if let ui = RegisterMap.hdrToneMappingMtkToUI[v] {
                values["settings_display_hdr_color_tone"] = String(ui)
            }
        }
        // 响应时间同样以 JNI 为准（原版 query_setting_or_jni）
        if let raw = values["g_video__vid_od_response_time"], let v = Int(raw) {
            values["picture_response_time"] = String(v)
        }
        // 自动调整亮度（光感）：菜单读的是 MTK 侧，覆盖 settings 值
        if let raw = values["g_video__light_sensor_switch"], let v = Int(raw) {
            values["tv_picture_light_sensor"] = String(v)
        }
        // 背光滑条同样以 JNI 为准
        if let raw = values["g_disp__disp_back_light"], let v = Int(raw) {
            values["picture_backlight"] = String(v)
            values["xiaomi_picture_backlight"] = String(v)
        }
        // 运动补偿（MEMC）：按当前画面模式选普通/游戏 JNI 键覆盖逻辑主键
        let memcMode = MemcSupport.parseInt(values["g_video__picture_mode"])
            ?? MemcSupport.parseInt(values["picture_mode"])
        let memcJniKey = MemcSupport.jniKey(forPictureMode: memcMode)
        if let raw = values[memcJniKey], let v = MemcSupport.parseInt(raw) {
            values[MemcSupport.primarySettingKey] = String(v)
        }
    }

    /// 游戏页的 320Hz / FreeSync 开关没有直接的 settings 键，要由 EDID / 自适应同步
    /// 的 JNI 值推导（移植自 device_features.py:1420-1452）。DP 和 HDMI 走不同的键。
    private func applyGameJniMode(_ values: inout [String: String]) {
        let src = Int(values["mitv.tvplayer.hdmi.last.source"] ?? "") ?? -1
        if src == 29 || src == 30 {
            let m = adb.jniBatchGet(keys: ["g_fusion_picture__dp_edid_version",
                                           "g_video__dp_adaptive_sync"])
            values["mode_320"] = (Int(m["g_fusion_picture__dp_edid_version"] ?? "") == 3) ? "1" : "0"
            values["freesync"] = (Int(m["g_video__dp_adaptive_sync"] ?? "") == 1) ? "1" : "0"
        } else {
            let m = adb.jniBatchGet(keys: ["g_fusion_picture__hdmi_edid_version",
                                           "g_video__freesync_switch"])
            let flags = PicturePresetPlan.parseHdmiEdidFlags(
                edidRaw: m["g_fusion_picture__hdmi_edid_version"],
                freesyncRaw: m["g_video__freesync_switch"]
            )
            values["mode_320"] = flags.mode320 ? "1" : "0"
            values["freesync"] = flags.freesync ? "1" : "0"
        }
    }

    /// HDR 色调映射只在部分画面模式下存在（原版会据此隐藏控件）
    var showHdrToneMapping: Bool {
        guard let mode = activePictureSceneMode else { return false }
        return RegisterMap.hdrToneMappingPictureModes.contains(mode)
    }

    /// 有数据可刷的页面（对应原版 _page_data_keys）。主页/工具页没有可读寄存器。
    static let refreshablePages: Set<String> = ["picture", "game", "source", "light"]

    func refreshPage(_ page: String) {
        guard isConnected else { return }
        guard !isPresetBusy else { return }
        guard Self.refreshablePages.contains(page) else { return }
        guard !loadedPages.contains(page), !loadingPages.contains(page) else { return }
        let connectionRequest = connectionIntent.generation
        let pageRequest = pageRefreshIntent.begin(page)
        loadingPages.insert(page)

        let settingsKeys: [String]
        let jniKeys: [String]
        switch page {
        case "picture": settingsKeys = PageDataKeys.pictureSettings; jniKeys = PageDataKeys.pictureJni
        case "game": settingsKeys = PageDataKeys.gameSettings; jniKeys = []
        case "source": settingsKeys = PageDataKeys.sourceSettings; jniKeys = []
        case "light": settingsKeys = PageDataKeys.lightSettings; jniKeys = []
        default: settingsKeys = []; jniKeys = []
        }

        runBackground {
            // ── Hybrid Daemon 快速通道：1 次 QUERY 合并 settings + jni + flags ──
            var daemonQueryUsed = false
            var settingsVals: [String: String] = [:]
            var jniVals: [String: String] = [:]
            var refreshedVolume: Int?
            var refreshedMuted: Bool?

            if self.adb.isDaemonMode {
                var queryJni = jniKeys
                if page == "game" {
                    queryJni += [
                        "g_fusion_picture__dp_edid_version",
                        "g_video__dp_adaptive_sync",
                        "g_fusion_picture__hdmi_edid_version",
                        "g_video__freesync_switch",
                    ]
                }
                let queryFlags = page == "source" ? ["volume", "muted"] : []
                if let q = try? self.adb.daemonQuery(
                    settingsKeys: settingsKeys,
                    jniKeys: queryJni,
                    flags: queryFlags
                ) {
                    daemonQueryUsed = true
                    for k in settingsKeys {
                        if let v = q.settings[k], !v.isEmpty, v != "null", v != "N/A" {
                            settingsVals[k] = v
                        }
                    }
                    for k in queryJni {
                        if let v = q.jni[k] {
                            jniVals[k] = String(v)
                        }
                    }
                    if page == "source" {
                        if let rawVol = q.flags["volume"], let v = Int(rawVol), (0...100).contains(v) {
                            refreshedVolume = v
                            settingsVals["volume_music_speaker"] = String(v)
                        }
                        if let rawMuted = q.flags["muted"] {
                            refreshedMuted = (rawMuted == "1" || rawMuted.lowercased() == "true")
                        }
                    }
                }
            }

            if !daemonQueryUsed {
                // ── 标准 ADB 第一阶段：settings（约 0.1s）──────────────────
                if !settingsKeys.isEmpty {
                    settingsVals = self.adb.settingsGetBatch(settingsKeys)
                }
                if page == "source" {
                    refreshedVolume = self.adb.mediaVolume()
                    refreshedMuted = self.adb.mediaMuted()
                    if let vol = refreshedVolume {
                        settingsVals["volume_music_speaker"] = String(vol)
                    }
                }
            }

            if let rawSound = settingsVals[RegisterMap.soundOutputKey],
               let normalizedSound = RegisterMap.normalizeSoundOutput(rawSound) {
                settingsVals[RegisterMap.soundOutputKey] = String(normalizedSound)
            }
            if page == "picture" {
                let phase1Mode = MemcSupport.parseInt(settingsVals["picture_mode"])
                if MemcSupport.isGameMode(phase1Mode),
                   let gameMemc = MemcSupport.parseInt(settingsVals[MemcSupport.gameSettingKey]) {
                    settingsVals[MemcSupport.primarySettingKey] = String(gameMemc)
                }
            }

            let screenOffOnline = (page == "picture" || page == "game")
                && RegisterMap.isScreenOffOnline(settingsVals)

            if !daemonQueryUsed && !settingsVals.isEmpty {
                DispatchQueue.main.async {
                    guard self.isConnected,
                          self.connectionIntent.isCurrent(connectionRequest),
                          self.pageRefreshIntent.isCurrent(page, pageRequest) else { return }
                    if screenOffOnline {
                        self.mergeValues(["power_picture_off": "0"])
                    } else {
                        self.mergeValues(settingsVals)
                    }
                    self.loadingPages.remove(page)
                    if let t0 = self.pageAppearTimes[page] {
                        let ms = Int(Date().timeIntervalSince(t0) * 1000)
                        if ms > 50 { self.log("⏱ \(page) 首屏数据 \(ms)ms") }
                    }
                }
            }

            // ── 第二阶段：JNI 回读（标准模式单独走 app_process；Daemon 模式已在上面拿到）──
            if !daemonQueryUsed && !jniKeys.isEmpty && !screenOffOnline {
                jniVals = self.adb.jniBatchGet(keys: jniKeys)
            }

            var merged = settingsVals
            if !screenOffOnline {
                for (k, v) in jniVals { merged[k] = v }
                self.applyJniOverrides(&merged)
                if page == "game" {
                    if daemonQueryUsed {
                        Self.deriveGameJniMode(&merged, from: jniVals)
                    } else {
                        self.applyGameJniMode(&merged)
                    }
                }
            }

            var corrections: [String: String] = [:]
            if screenOffOnline {
                corrections = ["power_picture_off": "0"]
            } else if daemonQueryUsed {
                corrections = merged
            } else {
                for (k, v) in merged where settingsVals[k] != v {
                    corrections[k] = v
                }
            }

            let readSucceeded = !merged.isEmpty || refreshedVolume != nil || refreshedMuted != nil

            DispatchQueue.main.async {
                defer {
                    if self.pageRefreshIntent.isCurrent(page, pageRequest) {
                        self.loadingPages.remove(page)
                    }
                }
                guard self.isConnected,
                      self.connectionIntent.isCurrent(connectionRequest),
                      self.pageRefreshIntent.isCurrent(page, pageRequest) else { return }
                if readSucceeded {
                    self.loadedPages.insert(page)
                }
                if !corrections.isEmpty { self.mergeValues(corrections) }

                if (page == "picture" || page == "game") && !screenOffOnline {
                    self.reconcileCrosshairModeState()
                }
                if page == "picture" && !screenOffOnline && self.isMonitorSideHDRDetectionActive {
                    self.pollHdrState(force: false)
                }

                if page == "source" {
                    if let s = settingsVals["mitv.tvplayer.hdmi.last.source"],
                       let n = Int(s.trimmingCharacters(in: .whitespacesAndNewlines)) {
                        self.activeSource = RegisterMap.sourceNames[n] ?? s
                    }
                    if let rawSound = settingsVals[RegisterMap.soundOutputKey],
                       let soundId = RegisterMap.normalizeSoundOutput(rawSound) {
                        self.activeSoundOutput = RegisterMap.soundOutputNames[soundId] ?? "\(soundId)"
                    } else {
                        self.activeSoundOutput = "未知"
                    }
                    if let vol = refreshedVolume {
                        self.mediaVolumePreview = vol
                        self.mediaVolumeHardware = vol
                        self.currentValues["volume_music_speaker"] = String(vol)
                    }
                    if let muted = refreshedMuted {
                        self.mediaVolumeMuted = muted
                    }
                }
                if let t0 = self.pageAppearTimes[page] {
                    let ms = Int(Date().timeIntervalSince(t0) * 1000)
                    self.pageAppearTimes[page] = nil
                    self.log("已刷新 \(page) 页面数据（合计 \(ms)ms\(daemonQueryUsed ? " · Daemon" : "")）")
                } else {
                    self.log("已刷新 \(page) 页面数据\(daemonQueryUsed ? "（Daemon）" : "")")
                }
            }
        }
    }

    private static func deriveGameJniMode(_ values: inout [String: String], from jni: [String: String]) {
        let src = Int(values["mitv.tvplayer.hdmi.last.source"] ?? "") ?? -1
        if src == 29 || src == 30 {
            values["mode_320"] = (Int(jni["g_fusion_picture__dp_edid_version"] ?? "") == 3) ? "1" : "0"
            values["freesync"] = (Int(jni["g_video__dp_adaptive_sync"] ?? "") == 1) ? "1" : "0"
        } else {
            let flags = PicturePresetPlan.parseHdmiEdidFlags(
                edidRaw: jni["g_fusion_picture__hdmi_edid_version"],
                freesyncRaw: jni["g_video__freesync_switch"]
            )
            values["mode_320"] = flags.mode320 ? "1" : "0"
            values["freesync"] = flags.freesync ? "1" : "0"
        }
    }

    /// 合并写入 currentValues。必须整体赋值：逐个键赋值会让 @Published 触发 N 次重绘。
    private func mergeValues(_ values: [String: String]) {
        guard !values.isEmpty else { return }
        var merged = currentValues
        for (k, v) in values { merged[k] = v }
        currentValues = merged
        // 背光回读后丢掉旧的硬件基准，下一次按键以最新回读值为起点。
        // 正在快速跟随时不能清，否则起点会被回读值带偏。
        if values["picture_backlight"] != nil,
           !mediaBrightnessFastInFlight,
           !mediaBrightnessCommitInFlight {
            mediaBrightnessHardware = nil
        }
    }

    func forceRefreshPage(_ page: String) {
        loadedPages.remove(page)
        refreshPage(page)
    }

    var hasPendingDeviceControls: Bool {
        !cyclePending.isEmpty || !adjustPendingWork.isEmpty
            || mediaBrightnessCommitInFlight || mediaBrightnessFastInFlight
    }

    func invalidatePictureRefreshesForPreset() {
        for page in ["picture", "game"] {
            _ = pageRefreshIntent.begin(page)
            loadedPages.remove(page)
            loadingPages.remove(page)
        }
        pendingRefreshWork?.cancel()
        pendingRefreshWork = nil
        // A countdown armed for the previous preset must never land in the new one.
        for item in cyclePending.values { item.work.cancel() }
        cyclePending.removeAll()
        for item in adjustPendingWork.values { item.cancel() }
        adjustPendingWork.removeAll()
        adjustPendingValues.removeAll()
        HUDWindow.shared.endCountdown()
    }

    // MARK: - 画面

    func setMode(_ value: Int) {
        guard !isPresetBusy, !presetConfiguration.applicationIncomplete else { return }
        guard isConnected else { return log("未连接") }
        cancelPendingHdrModeFollow()
        let request = connectionIntent.generation
        let target = RegisterMap.resolveTargetPictureMode(value, isHDR: currentSceneIsHDR)
        let name = RegisterMap.sceneNames[target] ?? RegisterMap.modeNames[value] ?? "\(target)"
        currentValues["picture_mode"] = String(target)
        currentValues.removeValue(forKey: "picture_preset_scenario")
        recordStablePrimaryPictureMode(target)
        log("模式: \(name)")
        reconcileCrosshairModeState()
        runPictureChange(delay: 1.5) {
            self.adb.settingsPut("picture_mode", String(target))
            DispatchQueue.main.async {
                guard self.isConnected, self.connectionIntent.isCurrent(request) else { return }
                self.scheduleCoalescedRefresh(delay: 1.2, pages: ["picture"])
            }
        }
        if syncItemEnabled("picture_mode") {
            broadcastToOtherConnectedSessions(
                description: "模式: \(name)",
                invalidatingPages: ["picture", "game"],
                recordedPictureSlotValues: ["picture_mode": String(target)],
                slotBucketOnly: false
            ) { client, session in
                // 按目标屏自身显示器侧 SDR/HDR 落槽，绝不使用全局主机 EDR
                let targetIsHDR = self.resolveTargetMonitorSideHDR(session: session, client: client)
                let resolved = RegisterMap.resolveTargetPictureMode(value, isHDR: targetIsHDR)
                client.settingsPut("picture_mode", String(resolved))
            }
        }
    }

    func resetCurrentMode() {
        guard !isPresetBusy, !presetConfiguration.applicationIncomplete else { return }
        guard isConnected else { return log("未连接") }
        let mode = activePictureSceneMode ?? intValue("picture_mode", default: -1)
        let resolvedName = RegisterMap.sceneNames[mode] ?? RegisterMap.modeNames[mode] ?? RegisterMap.pictureModeGroupName(mode)
        guard mode >= 0, let name = resolvedName else { log("无法获取当前模式"); return }
        let request = connectionIntent.generation
        let restoreSubScenario = RegisterMap.presetSubScenarioModes.contains(mode)
        log("恢复 \(name) 模式默认设置...")
        runPictureChange(delay: 3.2) {
            self.adb.jniSet(key: "g_fusion_picture__pic_reset_def_bypicmode", value: "0")
            if restoreSubScenario {
                Thread.sleep(forTimeInterval: 0.35)
                self.adb.settingsPut("picture_mode", String(mode))
                self.adb.settingsPut("picture_preset_scenario", String(mode))
            }
            self.adb.refreshPq()
            DispatchQueue.main.async {
                guard self.isConnected, self.connectionIntent.isCurrent(request) else { return }
                self.scheduleCoalescedRefresh(delay: 3, pages: ["picture"])
            }
        }
    }

    /// 通用滑条：写 JNI + settings，然后 refresh_pq。
    /// `jniRampFrom` 非空时改用显示器端渐变（见 `jniRamp`）——亮度键走这条，避免大步长过冲。
    func setPictureSlider(title: String, value: Int, jniKey: String?, settingsKeys: [String],
                          syncItem: String? = nil, jniRampFrom: Int? = nil, completion: (() -> Void)? = nil) {
        guard !isPresetBusy, !presetConfiguration.applicationIncomplete else { completion?(); return }
        guard isConnected else { log("未连接"); completion?(); return }
        // 背光：同步本地预览。媒体键下次拿它当基准，不会被刷新回读到的 JNI 值带偏
        // （那个值偶发会跳，表现就是亮度先冲高再回落）。同时记住已下发到硬件的值，供下次渐变当起点。
        if jniKey == "g_disp__disp_back_light" {
            mediaBrightnessCommit?.cancel()
            mediaBrightnessCommit = nil
            mediaBrightnessIdleWork?.cancel()
            mediaBrightnessIdleWork = nil
            mediaBrightnessFastGeneration &+= 1
            mediaBrightnessFastInFlight = false
            // 滑块/菜单/自定义热键是权威写入；正在跑的按键快速路径不能再用旧 target 回写。
            if jniRampFrom == nil {
                mediaBrightnessCommitInFlight = false
                mediaBrightnessCommitGeneration.invalidate()
                mediaBrightnessExternalWriteEpoch &+= 1
            }
            mediaBrightnessPreview = value
            mediaBrightnessHardware = value
        }
        // 与 setMode/setLocalDimming 一致：写入即更新本地缓存，否则滑条绑定的
        // externalValue 仍是旧值，切走再切回会恢复旧快照，表现为"数值锁住不动"。
        for key in settingsKeys { currentValues[key] = String(value) }
        log("\(title): \(value)")
        runPictureChange(completion: completion) {
            if let jniKey, let jniRampFrom {
                // 渐变：显示器端按 step 推进；等它跑完再由设备侧写 settings。
                // settings 观察者会直接改硬件，所以必须等渐变结束再写（此时硬件已在目标值，
                // 再套用一次等于空操作），否则会先把画面拉到目标值、把渐变打断。
                // 单格亮度变化约为 6–7%，不必按 1% 拆成多次 JNI 写入；
                // 更大的变化仍保留渐变，并把总步数压到 ~16 步内。
                let delta = abs(value - jniRampFrom)
                let oneChiclet = Int(ceil(100.0 / Double(NativeOSD.chicletCount)))
                let isOneChiclet = delta <= oneChiclet
                let step = isOneChiclet ? max(1, delta) : max(1, Int(ceil(Double(delta) / 16.0)))
                let rampFrom = isOneChiclet ? value : jniRampFrom
                self.adb.jniRamp(key: jniKey, from: rampFrom, to: value,
                                 settingsKeys: settingsKeys, step: step)
            } else {
                try? self.adb.batchWrites {
                    if let jniKey {
                        self.adb.jniSet(key: jniKey, value: String(value))
                        self.adb.refreshPq()
                    }
                    self.adb.settingsPutBatch(settingsKeys.map { ($0, String(value)) })
                }
            }
        }
        if syncItem.map({ syncItemEnabled($0) }) ?? true {
            let slotValues = Dictionary(uniqueKeysWithValues: settingsKeys.map { ($0, String(value)) })
            broadcastToOtherConnectedSessions(
                description: "\(title): \(value)",
                invalidatingPages: ["picture"],
                recordedPictureSlotValues: slotValues,
                slotBucketOnly: true
            ) { client, _ in
                try? client.batchWrites {
                    if let jniKey {
                        client.jniSet(key: jniKey, value: String(value))
                        client.refreshPq()
                    }
                    client.settingsPutBatch(settingsKeys.map { ($0, String(value)) })
                }
            }
        }
    }

    func setColorTemp(_ sv: Int) {
        guard !isPresetBusy, !presetConfiguration.applicationIncomplete else { return }
        guard isConnected else { return log("未连接") }
        let jv = RegisterMap.colorTempToMtk[sv] ?? 0
        let names: [Int: String] = [0: "冷色", 1: "标准", 2: "暖色", 8: "原色", 3: "自定义"]
        currentValues["picture_color_temperature"] = String(sv)
        log("色温: \(names[sv] ?? "\(sv)")")
        runPictureChange {
            try? self.adb.batchWrites {
                self.adb.jniSet(key: "g_video__clr_temp", value: String(jv))
                self.adb.settingsPut("picture_color_temperature", String(jv))
                self.adb.refreshPq()
            }
        }
        if syncItemEnabled("color_temperature") {
            broadcastToOtherConnectedSessions(
                description: "色温: \(names[sv] ?? "\(sv)")",
                invalidatingPages: ["picture"],
                recordedPictureSlotValues: ["picture_color_temperature": String(sv)],
                slotBucketOnly: true
            ) { client, _ in
                try? client.batchWrites {
                    client.jniSet(key: "g_video__clr_temp", value: String(jv))
                    client.settingsPut("picture_color_temperature", String(jv))
                    client.refreshPq()
                }
            }
        }
    }

    func setColorGain(title: String, settingsKey: String, jniKey: String, value: Int) {
        guard !isPresetBusy, !presetConfiguration.applicationIncomplete else { return }
        guard isConnected else { return log("未连接") }
        func gain(_ key: String) -> Int {
            let v = (settingsKey == key) ? value : intValue(key, default: 1024)
            return max(524, min(1524, v))
        }
        let red = gain("picture_red_gain")
        let green = gain("picture_green_gain")
        let blue = gain("picture_blue_gain")

        currentValues["picture_color_temperature"] = "3"
        currentValues["picture_red_gain"] = String(red)
        currentValues["picture_green_gain"] = String(green)
        currentValues["picture_blue_gain"] = String(blue)
        log("\(title): \(value)")

        runPictureChange {
            let customMtk = String(RegisterMap.colorTempToMtk[3] ?? 0)
            try? self.adb.batchWrites {
                self.adb.jniSet(key: "g_video__clr_temp", value: customMtk)
                self.adb.settingsPut("picture_color_temperature", customMtk)
                self.adb.setColorGains(red: String(red), green: String(green), blue: String(blue))
                self.adb.settingsPut("picture_red_gain", String(red))
                self.adb.settingsPut("picture_green_gain", String(green))
                self.adb.settingsPut("picture_blue_gain", String(blue))
                self.adb.refreshPq()
            }
        }
        if syncItemEnabled("color_gain") {
            let customMtk = String(RegisterMap.colorTempToMtk[3] ?? 0)
            broadcastToOtherConnectedSessions(
                description: "\(title): \(value)",
                invalidatingPages: ["picture"],
                recordedPictureSlotValues: [
                    "picture_color_temperature": "3",
                    "picture_red_gain": String(red),
                    "picture_green_gain": String(green),
                    "picture_blue_gain": String(blue),
                ],
                slotBucketOnly: true
            ) { client, _ in
                try? client.batchWrites {
                    client.jniSet(key: "g_video__clr_temp", value: customMtk)
                    client.settingsPut("picture_color_temperature", customMtk)
                    client.setColorGains(red: String(red), green: String(green), blue: String(blue))
                    client.settingsPut("picture_red_gain", String(red))
                    client.settingsPut("picture_green_gain", String(green))
                    client.settingsPut("picture_blue_gain", String(blue))
                    client.refreshPq()
                }
            }
        }
    }

    func setLocalDimming(_ value: Int) {
        guard !isPresetBusy, !presetConfiguration.applicationIncomplete else { return }
        guard isConnected else { return log("未连接") }
        currentValues["picture_local_dimming"] = String(value)
        log("精密控光: \(["关", "低", "中", "高"][value])")
        if hdrMemoryEnabled, !memoriesSuspendedByPreset {
            var bucket: String?
            if hdrMemoryOnDevice {
                // 托管时以 jar 当前信号桶为准（先刷新 PING，缓存可能是上一个桶）。
                let refreshed = adb.refreshDaemonPong()
                let snap = adb.daemonLdState()
                if (snap.ready || refreshed), let deviceBucket = snap.bucket,
                   ["sdr", "hdr"].contains(deviceBucket) {
                    bucket = deviceBucket
                }
            }
            if bucket == nil, let state = hdrLastState {
                bucket = state ? "hdr" : "sdr"
            }
            if let bucket {
                var m = localDimmingMemory()
                m[bucket] = value
                saveLocalDimmingMemory(m)
                if hdrMemoryOnDevice {
                    // 双向同步：电脑端这次手动改的档位立刻推给 jar（多屏同步开启时一并同步到同步目标屏）。
                    pushLdStateToDevice(bucketValues: [bucket: value])
                    broadcastLdMemorySettingIfSynced(bucketValues: [bucket: value])
                }
            }
        }
        runPictureChange {
            try? self.adb.batchWrites {
                self.adb.jniSet(key: "g_video__vid_local_dimming", value: String(value))
                self.adb.settingsPut("picture_local_dimming", String(value))
                self.adb.settingsPut("tv_picture_video_local_dimming", String(value))
                self.adb.refreshPq()
            }
        }
        if syncItemEnabled("local_dimming") {
            broadcastToOtherConnectedSessions(
                description: "精密控光: \(value)",
                invalidatingPages: ["picture"],
                recordedPictureSlotValues: ["picture_local_dimming": String(value)],
                slotBucketOnly: true
            ) { client, _ in
                try? client.batchWrites {
                    client.jniSet(key: "g_video__vid_local_dimming", value: String(value))
                    client.settingsPut("picture_local_dimming", String(value))
                    client.settingsPut("tv_picture_video_local_dimming", String(value))
                    client.refreshPq()
                }
            }
        }
    }

    /// 自动调整亮度（光感）开关。
    ///
    /// 这个开关有**两份状态**，必须都写：`tv_picture_light_sensor` 是
    /// MiBackLightManager 真正监听的（功能立即生效），MTK 的
    /// `g_video__light_sensor_switch` 才是设置菜单显示的值。只写前者功能会生效，
    /// 但菜单显示不同步。
    ///
    /// 注意这只是**结果状态等价**，不是过程等价：照抄的是某一次拨动的写入快照，
    /// 没有走 App 层的 setLightSensor() 判断，也不触发菜单的埋点上报。
    ///
    /// 菜单手拨「开」还会顺带写三个 DBC（动态背光）的值；本机未启用那套功能
    /// （没有 mitv.settings.backlight.dbc 功能位），写入效果**未经验证**，故不写。
    ///
    /// 两处偏离本模块其他 JNI 写入的惯例，都是有意的：`upd` 传 1（其余处用默认的
    /// 3），这是实测手拨菜单抓到的值；不跟 `refreshPq()`，光感由 ContentObserver
    /// 立即生效，菜单路径里没有这一步。
    func setLightSensor(_ on: Bool) {
        guard !isPresetBusy, !presetConfiguration.applicationIncomplete else { return }
        guard isConnected else { return log("未连接") }
        let value = on ? 1 : 0
        currentValues["tv_picture_light_sensor"] = String(value)
        log("自动调整亮度: \(on ? "开" : "关")")
        runPictureChange {
            try? self.adb.batchWrites {
                // settings put 必须由 adb shell 执行（shell 持有 WRITE_SECURE_SETTINGS）；
                // 塞进 service call TvService 会被 tvservice 的 uid 静默拒绝 ——
                // Daemon 模式下也会由 putSupported 检查自动走批量 ADB 回退。
                self.adb.jniSet(key: "g_video__light_sensor_switch", value: String(value), upd: 1)
                self.adb.settingsPut("tv_picture_light_sensor", String(value))
            }
        }
    }

    func setHdrToneMapping(_ uiValue: Int) {
        guard !isPresetBusy, !presetConfiguration.applicationIncomplete else { return }
        guard isConnected else { return log("未连接") }
        guard let mtk = RegisterMap.hdrToneMappingUIToMtk[uiValue] else { return }
        let names: [Int: String] = [0: "HGiG", 1: "层次", 2: "动态", 3: "明亮"]
        currentValues["settings_display_hdr_color_tone"] = String(uiValue)
        log("HDR 色调映射: \(names[uiValue] ?? "\(uiValue)")")
        runPictureChange {
            try? self.adb.batchWrites {
                self.adb.hdrToneMapping(String(mtk))
                self.adb.settingsPut("picture_hdr_tone_mapping", String(mtk))
                self.adb.settingsPut("settings_display_hdr_color_tone", String(uiValue))
                self.adb.refreshPq()
            }
        }
    }

    func setDynamicDefinition(_ value: Int) {
        guard !isPresetBusy, !presetConfiguration.applicationIncomplete else { return }
        guard isConnected else { return log("未连接") }
        currentValues["picture_dynamic_definition"] = String(value)
        log("动态清晰度: \(["关", "低", "中", "高"][value])")
        runPictureChange {
            try? self.adb.batchWrites {
                self.adb.jniSet(key: "g_video__vid_insert_black", value: String(value))
                self.adb.settingsPut("picture_dynamic_definition", String(value))
                self.adb.refreshPq()
            }
        }
    }

    func setMemc(_ value: Int) {
        guard !isPresetBusy, !presetConfiguration.applicationIncomplete else { return }
        guard isConnected else { return log("未连接") }
        guard (0...3).contains(value) else { return }

        if value == 0 {
            let mode = MemcSupport.parseInt(currentValues["g_video__picture_mode"])
                ?? MemcSupport.parseInt(currentValues["picture_mode"])
            currentValues[MemcSupport.primarySettingKey] = "0"
            log("运动补偿: \(MemcSupport.levelLabel(0))")
            runPictureChange {
                self.executeMemcCommands(MemcSupport.writeCommands(value: 0, pictureMode: mode))
            }
            return
        }

        let request = connectionIntent.generation
        let identity = adb.ip
        let fallbackValue = currentValues[MemcSupport.primarySettingKey] ?? "0"
        let hostRefreshHz = HDRDetector.externalDisplayRefreshRateHz()

        runBackground {
            let memcSettingsKeys = [
                "picture_mode",
                "picture_preset_scenario",
                "mitv.tvplayer.hdmi.last.source",
                "picture_content_adaptive",
                "freesync",
                "mode_320",
            ]
            let memcJniKeys = [
                "g_video__picture_mode",
                "g_video__freesync_switch",
                "g_video__dp_adaptive_sync",
                "g_fusion_picture__hdmi_edid_version",
                "g_fusion_picture__dp_edid_version",
                "g_video__dlg_vrr_switch",
                "g_video__vid_content_adaptive",
                MemcSupport.normalJniKey,
                MemcSupport.gameJniKey,
            ]
            let (freshSettings, freshJni): ([String: String], [String: String]) = self.adb.transaction {
                if self.adb.isDaemonMode,
                   let q = try? self.adb.daemonQuery(settingsKeys: memcSettingsKeys, jniKeys: memcJniKeys) {
                    var s: [String: String] = [:]
                    for (k, v) in q.settings where !v.isEmpty && v != "null" && v != "N/A" { s[k] = v }
                    let j = q.jni.mapValues(String.init)
                    return (s, j)
                }
                let s = self.adb.settingsGetBatch(memcSettingsKeys)
                let j = self.adb.jniBatchGet(keys: memcJniKeys)
                return (s, j)
            }
            let evaluation = MemcSupport.evaluate(
                settings: freshSettings,
                jni: freshJni,
                hostRefreshHz: hostRefreshHz
            )
            let jniKey = MemcSupport.jniKey(forPictureMode: evaluation.pictureMode)
            let hardwareValue = MemcSupport.parseInt(freshJni[jniKey]).map(String.init) ?? fallbackValue

            DispatchQueue.main.async {
                guard self.isConnected,
                      self.connectionIntent.isCurrent(request),
                      self.adb.ip == identity,
                      !self.isPresetBusy,
                      !self.presetConfiguration.applicationIncomplete else { return }

                // 只写小米侧 settings picture_mode，切勿把 MTK 内部枚举写入 currentValues["picture_mode"]
                if let xiaomiMode = MemcSupport.parseInt(freshSettings["picture_mode"]) {
                    self.currentValues["picture_mode"] = String(xiaomiMode)
                }

                if evaluation.outcome == .disallowedMode {
                    self.currentValues[MemcSupport.primarySettingKey] = hardwareValue
                    self.log("运动补偿: 当前模式（\(evaluation.modeName)）不支持开启，已拦截写入")
                    HUDWindow.shared.show(title: "运动补偿", value: "当前模式不支持")
                    self.memcPrompt = MemcPromptState(report: evaluation, level: value)
                    return
                }

                let label = MemcSupport.levelLabel(value)
                self.currentValues[MemcSupport.primarySettingKey] = String(value)
                if evaluation.outcome == .unmetRuntimeConditions {
                    self.log("运动补偿: \(label)（部分条件未满足，已保存档位）")
                    HUDWindow.shared.show(title: "运动补偿", value: "\(label)（部分条件未满足）")
                    self.memcPrompt = MemcPromptState(report: evaluation, level: value)
                } else {
                    self.log("运动补偿: \(label)")
                }
                self.runPictureChange {
                    self.executeMemcCommands(MemcSupport.writeCommands(value: value, pictureMode: evaluation.pictureMode))
                }
            }
        }
    }

    func switchToMovieAndEnableMemc(_ value: Int) {
        guard !isPresetBusy, !presetConfiguration.applicationIncomplete else { return }
        guard isConnected else { return log("未连接") }
        guard (1...3).contains(value) else { return }
        let request = connectionIntent.generation
        let cinemaMode = RegisterMap.resolveTargetPictureMode(9, isHDR: currentSceneIsHDR)
        let cinemaName = RegisterMap.sceneNames[cinemaMode] ?? "电影"
        currentValues["picture_mode"] = String(cinemaMode)
        currentValues.removeValue(forKey: "picture_preset_scenario")
        currentValues[MemcSupport.primarySettingKey] = String(value)
        log("运动补偿: 已切至\(cinemaName)模式并设为 \(MemcSupport.levelLabel(value))")
        runPictureChange(delay: 1.5) {
            try? self.adb.batchWrites {
                self.adb.settingsPut("picture_mode", String(cinemaMode))
                self.adb.batchSleep(300)
                self.executeMemcCommands(MemcSupport.writeCommands(value: value, pictureMode: cinemaMode))
            }
            DispatchQueue.main.async {
                guard self.isConnected, self.connectionIntent.isCurrent(request) else { return }
                self.scheduleCoalescedRefresh(delay: 1.2, pages: ["picture"])
            }
        }
    }

    private func executeMemcCommands(_ commands: [PresetCommand]) {
        try? adb.batchWrites {
            for command in commands {
                switch command {
                case .jni(let key, let value, let upd):
                    adb.jniSet(key: key, value: value, upd: upd)
                case .setting(let key, let value):
                    adb.settingsPut(key, value)
                case .refresh:
                    adb.refreshPq()
                case .colorGains, .hdrToneMapping, .soundOutput:
                    break
                }
            }
        }
    }

    func setResponseTime(_ value: Int) {
        guard !isPresetBusy, !presetConfiguration.applicationIncomplete else { return }
        guard isConnected else { return log("未连接") }
        currentValues["picture_response_time"] = String(value)
        log("响应时间: \(["", "普通", "快速", "高速"][value])")
        runPictureChange {
            self.adb.jniSet(key: "g_video__vid_od_response_time", value: String(value))
            self.adb.settingsPut("picture_response_time", String(value))
            self.adb.refreshPq()
        }
    }

    func setGamut(_ value: Int) {
        guard !isPresetBusy, !presetConfiguration.applicationIncomplete else { return }
        guard isConnected else { return log("未连接") }
        let names: [Int: String] = [0: "自动", 3: "sRGB", 6: "DCI-P3", 4: "Adobe RGB", 5: "BT2020", 7: "BT709"]
        currentValues["tv_picture_advanced_video_color_space"] = String(value)
        log("色域: \(names[value] ?? "\(value)")")
        runPictureChange {
            self.adb.jniSet(key: "g_video__vid_gamut_mapping_mode", value: String(value))
            self.adb.settingsPut("tv_picture_advanced_video_color_space", String(value))
            self.adb.settingsPut("tv_picture_video_color_space", String(value))
            self.adb.refreshPq()
        }
    }

    // MARK: - 游戏

    func setGameFeature(key: String, value: Int, message: String) {
        guard isConnected else { return log("未连接") }
        currentValues[key] = String(value)
        log(message)
        runBackground {
            try? self.adb.batchWrites {
                self.adb.settingsPut(key, String(value))
                self.adb.refreshPq()
            }
        }
    }

    func setCrosshair(_ value: Int) {
        guard isConnected else { return log("未连接") }
        let request = connectionIntent.generation
        let identity = adb.ip
        currentValues["front_sight_index"] = String(value)
        log("准星: \(value == 0 ? "关" : "\(value)")")
        runBackground {
            var updated = false
            try? self.adb.batchWrites {
                self.adb.settingsPut("front_sight_index", String(value))
                self.adb.refreshGameUi()
                updated = true
            }
            DispatchQueue.main.async {
                guard updated,
                      self.isConnected,
                      self.connectionIntent.isCurrent(request),
                      self.adb.ip == identity else { return }
                if value == 0 {
                    self.clearCrosshairMemory()
                } else {
                    self.saveCrosshairMemory(value)
                }
                self.updateCrosshairModeStatus()
            }
        }
    }

    func setMode320(_ on: Bool) {
        guard isConnected else { return log("未连接") }
        let request = connectionIntent.generation
        currentValues["mode_320"] = on ? "1" : "0"
        log("320Hz: \(on ? "开" : "关")")
        runBackground {
            try? self.adb.batchWrites {
                let src = self.adb.settingsGet("mitv.tvplayer.hdmi.last.source")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                if src == "29" || src == "30" {
                    self.adb.jniSet(key: "g_fusion_picture__dp_edid_version", value: on ? "3" : "2")
                } else {
                    let m = self.adb.jniBatchGet(keys: ["g_fusion_picture__hdmi_edid_version",
                                                        "g_video__freesync_switch"])
                    let flags = PicturePresetPlan.parseHdmiEdidFlags(
                        edidRaw: m["g_fusion_picture__hdmi_edid_version"],
                        freesyncRaw: m["g_video__freesync_switch"]
                    )
                    let desiredFsSwitch = flags.freesync ? "3" : "0"
                    let currentFsSwitch = (m["g_video__freesync_switch"] ?? "")
                        .trimmingCharacters(in: .whitespacesAndNewlines)
                    if currentFsSwitch != desiredFsSwitch {
                        self.adb.jniSet(key: "g_video__freesync_switch", value: desiredFsSwitch)
                    }
                    self.adb.jniSet(
                        key: "g_fusion_picture__hdmi_edid_version",
                        value: String(PicturePresetPlan.hdmiEdidVersion(mode320: on, freesync: flags.freesync))
                    )
                }
                self.adb.refreshPq()
            }
            self.refreshAfterEdidChange(request: request)
        }
    }

    /// 切换 FreeSync。当前状态从设备现读 —— 不能用缓存的 currentValues["freesync"]，
    /// 那个值来自 JNI 回读，读取偶发失败会把它留在 0，于是每次都算出"要开启"，
    /// 表现就是按了没反应。
    func toggleFreesync() {
        guard !isPresetBusy, !presetConfiguration.applicationIncomplete else { return }
        guard isConnected else { return log("未连接") }
        let request = connectionIntent.generation
        runBackground {
            let src = self.adb.settingsGet("mitv.tvplayer.hdmi.last.source")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            let isDP = (src == "29" || src == "30")
            let isOn: Bool
            if isDP {
                let raw = Int(self.adb.jniBatchGet(keys: ["g_video__dp_adaptive_sync"])["g_video__dp_adaptive_sync"] ?? "") ?? -1
                isOn = (raw == 1)
            } else {
                let m = self.adb.jniBatchGet(keys: ["g_fusion_picture__hdmi_edid_version",
                                                    "g_video__freesync_switch"])
                isOn = PicturePresetPlan.parseHdmiEdidFlags(
                    edidRaw: m["g_fusion_picture__hdmi_edid_version"],
                    freesyncRaw: m["g_video__freesync_switch"]
                ).freesync
            }
            DispatchQueue.main.async {
                guard self.isConnected, self.connectionIntent.isCurrent(request) else { return }
                self.setFreesync(!isOn)
            }
        }
    }

    func setFreesync(_ on: Bool) {
        guard !isPresetBusy, !presetConfiguration.applicationIncomplete else { return }
        guard isConnected else { return log("未连接") }
        let request = connectionIntent.generation
        let identity = adb.ip
        currentValues["freesync"] = on ? "1" : "0"
        log("FreeSync: \(on ? "开" : "关")")

        let useMemory = freesyncMemoryEnabled && !memoriesSuspendedByPreset
        runPictureChange(delay: 1.8) {
            let src = self.adb.settingsGet("mitv.tvplayer.hdmi.last.source")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            let isDP = (src == "29" || src == "30")
            let key = isDP ? "g_video__dp_adaptive_sync" : "g_video__freesync_switch"
            let onRaw = isDP ? "1" : "3"
            let wasOn: Bool
            var hdmiMode320 = false
            if isDP {
                let before = Int(self.adb.jniBatchGet(keys: [key])[key] ?? "") ?? -1
                wasOn = (before == 1)
            } else {
                let m = self.adb.jniBatchGet(keys: ["g_fusion_picture__hdmi_edid_version", key])
                let flags = PicturePresetPlan.parseHdmiEdidFlags(
                    edidRaw: m["g_fusion_picture__hdmi_edid_version"],
                    freesyncRaw: m[key]
                )
                wasOn = flags.freesync
                hdmiMode320 = flags.mode320
            }

            var restoreMode: Int? = nil
            if useMemory {
                if on && !wasOn {
                    let mode = Int(self.adb.settingsGet("picture_mode")
                        .trimmingCharacters(in: .whitespacesAndNewlines)) ?? -1
                    if mode > 0 && !RegisterMap.gamePictureModes.contains(mode) && RegisterMap.sceneNames[mode] != nil {
                        UserDefaults.standard.set(mode, forKey: "freesync_previous_mode")
                        DispatchQueue.main.async {
                            guard self.isConnected, self.connectionIntent.isCurrent(request) else { return }
                            self.log("FreeSync 模式记忆: 记录开启前模式 \(RegisterMap.sceneNames[mode] ?? "\(mode)")")
                        }
                    } else {
                        UserDefaults.standard.removeObject(forKey: "freesync_previous_mode")
                        DispatchQueue.main.async {
                            guard self.isConnected, self.connectionIntent.isCurrent(request) else { return }
                            self.log("FreeSync 模式记忆: 当前是 \(RegisterMap.sceneNames[mode] ?? "未知模式")，游戏/未知模式不记录")
                        }
                    }
                } else if !on && wasOn {
                    let saved = UserDefaults.standard.integer(forKey: "freesync_previous_mode")
                    restoreMode = (saved > 0 && RegisterMap.sceneNames[saved] != nil) ? saved : nil
                }
            }

            try? self.adb.batchWrites {
                self.adb.jniSet(key: key, value: on ? onRaw : "0")
                if !isDP {
                    self.adb.jniSet(
                        key: "g_fusion_picture__hdmi_edid_version",
                        value: String(PicturePresetPlan.hdmiEdidVersion(mode320: hdmiMode320, freesync: on))
                    )
                }
                if !on, let restoreMode {
                    self.adb.settingsPut("picture_mode", String(restoreMode))
                }
                self.adb.refreshPq()
            }

            DispatchQueue.main.async {
                guard self.isConnected,
                      self.connectionIntent.isCurrent(request),
                      self.adb.ip == identity else { return }
                if !on, let restoreMode {
                    self.currentValues["picture_mode"] = String(restoreMode)
                    self.log("FreeSync 模式记忆: 已切回 \(RegisterMap.sceneNames[restoreMode] ?? "\(restoreMode)")")
                }
            }
            self.refreshAfterEdidChange(request: request)
        }
    }

    private func refreshAfterEdidChange(request: Int? = nil) {
        DispatchQueue.main.async {
            if let request, (!self.isConnected || !self.connectionIntent.isCurrent(request)) {
                return
            }
            self.scheduleCoalescedRefresh(delay: 1.5, pages: ["picture", "game"])
        }
    }

    // MARK: - 信号源

    func setSource(_ value: Int, skipIfAlreadyDisplayed: Bool = false) {
        guard isConnected else { return log("未连接") }
        let name = RegisterMap.sourceNames[value] ?? "未知"
        let isSameSource = skipIfAlreadyDisplayed
            && intValue("mitv.tvplayer.hdmi.last.source", default: -1) == value
        if isSameSource {
            runBackground {
                guard self.adb.isDisplayingExternalSource() == false else { return }
                do {
                    try self.adb.batchWrites(check: true) {
                        try self.adb.setInputSource(value)
                        self.adb.refreshPq()
                    }
                    DispatchQueue.main.async {
                        self.currentValues["mitv.tvplayer.hdmi.last.source"] = String(value)
                        self.activeSource = name
                        self.log("信号源: \(name)")
                    }
                } catch {
                    DispatchQueue.main.async {
                        self.log("切换信号源失败: \(error.localizedDescription)")
                    }
                }
            }
            return
        }
        currentValues["mitv.tvplayer.hdmi.last.source"] = String(value)
        activeSource = name
        log("信号源: \(name)")
        runBackground {
            do {
                try self.adb.batchWrites(check: true) {
                    try self.adb.setInputSource(value)
                    self.adb.refreshPq()
                }
            } catch {
                DispatchQueue.main.async {
                    self.log("切换信号源失败: \(error.localizedDescription)")
                }
            }
        }
    }

    func setSoundOutput(_ value: Int) {
        guard !isPresetBusy, !presetConfiguration.applicationIncomplete else { return }
        guard isConnected else { return log("未连接") }
        guard let normalized = RegisterMap.normalizeSoundOutput(value) else {
            return log("未知声音输出选项: \(value)")
        }
        let name = RegisterMap.soundOutputNames[normalized] ?? "\(normalized)"
        let prevRaw = currentValues[RegisterMap.soundOutputKey]
        let prevActive = activeSoundOutput
        let request = connectionIntent.generation
        let targetSerial = adb.serial

        currentValues[RegisterMap.soundOutputKey] = String(normalized)
        activeSoundOutput = name
        log("声音输出: \(name)")

        runPictureChange {
            do {
                if self.adb.isDaemonMode && targetSerial == self.adb.serial {
                    try self.adb.batchWrites(check: true) {
                        try self.adb.setSoundOutput(normalized, target: targetSerial)
                        self.adb.settingsPut(RegisterMap.soundOutputKey, String(normalized))
                    }
                } else {
                    try self.adb.setSoundOutput(normalized, target: targetSerial)
                    try self.adb.checkedShell("settings put global \(RegisterMap.soundOutputKey) \(normalized)", target: targetSerial)
                }
            } catch {
                DispatchQueue.main.async {
                    guard self.connectionIntent.isCurrent(request) else { return }
                    self.currentValues[RegisterMap.soundOutputKey] = prevRaw
                    self.activeSoundOutput = prevActive
                    self.log("声音输出切换失败: \(error.localizedDescription)")
                }
            }
        }
    }

    // MARK: - 屏幕灯

    func setLightMode(_ value: Int) {
        currentValues["atmosphere_light_switcher_pm2"] = String(value)
        commitScreenLight("屏幕灯模式: \(RegisterMap.lightModeNames[value] ?? "\(value)")")
    }

    func setLightIllumination(_ uiValue: Int) {
        let raw = max(0, min(14, uiValue - 1))
        currentValues["atmosphere_light_illumination"] = String(raw)
        commitScreenLight("屏幕灯亮度挡位: \(uiValue)")
    }

    func setLightColorTemp(_ value: Int) {
        currentValues["atmosphere_light_switcher_pm2"] = "0"
        currentValues["atmosphere_light_color_temp"] = String(value)
        commitScreenLight("屏幕灯色温: \(RegisterMap.lightColorTempNames[value] ?? "\(value)")")
    }

    func setLightColor(_ value: Int) {
        currentValues["atmosphere_light_switcher_pm2"] = "2"
        currentValues["atmosphere_light_color_value"] = String(value)
        commitScreenLight("屏幕灯颜色: \(RegisterMap.lightColorNames[value] ?? "\(value)")")
    }

    private func commitScreenLight(_ message: String) {
        guard isConnected else { return log("未连接") }
        let mode = intValue("atmosphere_light_switcher_pm2", default: 4)
        let illumination = intValue("atmosphere_light_illumination", default: 9)
        let colorTemp = intValue("atmosphere_light_color_temp", default: 1)
        let colorValue = intValue("atmosphere_light_color_value", default: 0)
        log(message)
        runBackground {
            try? self.adb.batchWrites {
                self.adb.settingsPut("atmosphere_light_switcher_pm2", String(mode))
                self.adb.settingsPut("atmosphere_light_illumination", String(illumination))
                self.adb.settingsPut("atmosphere_light_color_temp", String(colorTemp))
                self.adb.settingsPut("atmosphere_light_color_value", String(colorValue))
                switch mode {
                case 0: self.adb.colorfulLed(action: "lighting", args: [String(illumination), String(colorTemp)])
                case 1: self.adb.colorfulLed(action: "ambient")
                case 2: self.adb.colorfulLed(action: "solid", args: [String(illumination), String(colorValue)])
                case 3: self.adb.colorfulLed(action: "cycle")
                default: self.adb.colorfulLed(action: "off")
                }
            }
        }
    }

    // MARK: - 遥控器

    func key(_ code: String) {
        guard isConnected else { return log("未连接") }
        log("按键: \(code)")
        runBackground { self.adb.keyevent(code) }
    }

    // MARK: - 日志落盘 / 导出

    func toggleLogFile(_ enabled: Bool) {
        logToFileEnabled = enabled
        if enabled {
            let dir = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
                .appendingPathComponent("MimonitorToolbox/logs")
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            let url = dir.appendingPathComponent("log_\(Self.fileTimeFormatter.string(from: Date())).txt")
            logFileURL = url
            if !FileManager.default.fileExists(atPath: url.path) {
                FileManager.default.createFile(atPath: url.path, contents: nil)
            }
            let handle = try? FileHandle(forWritingTo: url)
            _ = try? handle?.seekToEnd()
            logFileHandle = handle
            log("本地日志记录: 开启")
        } else {
            try? logFileHandle?.close()
            logFileHandle = nil
            log("本地日志记录: 关闭")
        }
    }

    func exportLog(to url: URL) {
        if let logFileURL, FileManager.default.fileExists(atPath: logFileURL.path) {
            try? FileManager.default.copyItem(at: logFileURL, to: url)
        } else {
            try? logLines.joined(separator: "\n").write(to: url, atomically: true, encoding: .utf8)
        }
        log("日志已导出: \(url.path)")
    }

    func openLogDir() {
        if let logFileURL {
            NSWorkspace.shared.activateFileViewerSelecting([logFileURL])
        } else {
            let dir = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
                .appendingPathComponent("MimonitorToolbox/logs")
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            NSWorkspace.shared.open(dir)
        }
    }

    // MARK: - 信号源轮询

    /// 信号源页停留期间每 2 秒轮询一次：显示器可能被遥控器/按键切走，
    /// 这个页面要反映实时状态（对应原版 _start_source_polling）。
    func startSourcePolling() {
        guard isConnected else { return }
        sourcePollArmed = true
        DispatchQueue.main.async {
            self.sourcePollTimer?.invalidate()
            self.sourcePollTimer = Timer.scheduledTimer(withTimeInterval: 2.0, repeats: true) { [weak self] _ in
                self?.pollSourceState()
            }
        }
    }

    func stopSourcePolling() {
        sourcePollArmed = false
        _ = pageRefreshIntent.begin("sourcePoll")
        DispatchQueue.main.async {
            self.sourcePollTimer?.invalidate()
            self.sourcePollTimer = nil
        }
    }

    private func pollSourceState() {
        guard sourcePollArmed, isConnected else { stopSourcePolling(); return }
        let connectionRequest = connectionIntent.generation
        let pollRequest = pageRefreshIntent.begin("sourcePoll")
        runBackground {
            var vals: [String: String] = [:]
            var polledVol: Int?
            var polledMuted: Bool?

            if self.adb.isDaemonMode,
               let q = try? self.adb.daemonQuery(
                   settingsKeys: PageDataKeys.sourceSettings,
                   flags: ["volume", "muted"]
               ) {
                for k in PageDataKeys.sourceSettings {
                    if let v = q.settings[k], !v.isEmpty, v != "null", v != "N/A" {
                        vals[k] = v
                    }
                }
                if let rawVol = q.flags["volume"], let v = Int(rawVol), (0...100).contains(v) {
                    polledVol = v
                }
                if let rawMuted = q.flags["muted"] {
                    polledMuted = (rawMuted == "1" || rawMuted.lowercased() == "true")
                }
            } else {
                vals = self.adb.settingsGetBatch(PageDataKeys.sourceSettings)
                polledVol = self.adb.mediaVolume()
                polledMuted = self.adb.mediaMuted()
            }

            guard !vals.isEmpty || polledVol != nil || polledMuted != nil else { return }
            DispatchQueue.main.async {
                guard self.sourcePollArmed, self.isConnected,
                      self.connectionIntent.isCurrent(connectionRequest),
                      self.pageRefreshIntent.isCurrent("sourcePoll", pollRequest) else { return }
                if let rawSource = vals["mitv.tvplayer.hdmi.last.source"],
                   let n = Int(rawSource.trimmingCharacters(in: .whitespacesAndNewlines)),
                   let name = RegisterMap.sourceNames[n] {
                    self.currentValues["mitv.tvplayer.hdmi.last.source"] = String(n)
                    if self.activeSource != name {
                        self.activeSource = name
                        self.log("信号源变化: \(name)")
                    }
                }
                if let rawSound = vals[RegisterMap.soundOutputKey],
                   let soundId = RegisterMap.normalizeSoundOutput(rawSound),
                   let soundName = RegisterMap.soundOutputNames[soundId] {
                    self.currentValues[RegisterMap.soundOutputKey] = String(soundId)
                    if self.activeSoundOutput != soundName {
                        self.activeSoundOutput = soundName
                        self.log("声音输出变化: \(soundName)")
                    }
                }
                if !self.mediaVolumeCommitInFlight,
                   self.mediaVolumeCommit == nil,
                   (self.mediaVolumePreview == nil || self.mediaVolumePreview == self.mediaVolumeHardware) {
                    if let polledVol {
                        self.mediaVolumePreview = polledVol
                        self.mediaVolumeHardware = polledVol
                        self.currentValues["volume_music_speaker"] = String(polledVol)
                    }
                    if let polledMuted {
                        self.mediaVolumeMuted = polledMuted
                    }
                }
            }
        }
    }

    // MARK: - 网络诊断

    /// 逐项检查连接链路的每一环，结果打到日志区。
    /// 用于区分「网段不对」「显示器无线调试没开」「权限被拦」这几类问题。
    func runDiagnostics() {
        log("===== 网络诊断 =====")
        runBackground {
            var lines: [String] = []
            let fm = FileManager.default

            lines.append("adb 路径: \(self.adb.adbPath)")
            lines.append("adb 可执行: \(fm.isExecutableFile(atPath: self.adb.adbPath) ? "✅" : "❌ 找不到 adb")")
            lines.append("adb server 端口: \(self.adb.serverPort)")

            let subnets = NetworkScan.localIPv4Subnets()
            lines.append("本机网段: \(subnets.isEmpty ? "❌ 未识别" : "✅ " + subnets.joined(separator: ", "))")

            let ip = self.ipInput.trimmingCharacters(in: .whitespaces)
            if ip.isEmpty {
                lines.append("⚠️ 未填写显示器 IP，跳过连通性测试")
            } else {
                let sameSubnet = subnets.contains { ip.hasPrefix($0 + ".") }
                lines.append("与目标同网段: \(sameSubnet ? "✅" : "❌ 不在同一网段")")
                lines.append("ping \(ip): \(Self.ping(ip) ? "✅ 通" : "❌ 不通")")
                let tcp = NetworkScan.isTcpOpen(host: ip, port: 5555, timeout: 2.0)
                lines.append("TCP \(ip):5555: \(tcp ? "✅ 开放" : "❌ 连不上")")
                if !tcp {
                    lines.append("  → 设备在线但端口不通，通常是显示器的「无线调试」没开")
                }
                if self.isConnected {
                    lines.append("adb 设备状态: \(self.adb.deviceState())")
                }
            }

            lines.append("提示: 三者全 ❌ 且同网段 → 多半是本 app 缺「本地网络」权限")
            lines.append("      到 系统设置 → 隐私与安全性 → 本地网络，打开本应用开关")
            lines.append("提示: 不同网段 → 显示器与 Mac 不在同一 Wi-Fi/VLAN")
            lines.append("===== 诊断结束 =====")

            DispatchQueue.main.async { lines.forEach { self.log($0) } }
        }
    }

    private static func ping(_ host: String) -> Bool {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/sbin/ping")
        process.arguments = ["-c", "1", "-W", "1000", host]
        process.standardOutput = Pipe()
        process.standardError = Pipe()
        do { try process.run() } catch { return false }
        process.waitUntilExit()
        return process.terminationStatus == 0
    }

    // MARK: - APK 安装 / ADB 命令行

    func installApk(_ url: URL) {
        guard isConnected else { log("请先连接显示器"); return }
        let request = connectionIntent.generation
        log("正在安装: \(url.lastPathComponent) ...")
        runBackground {
            let r = self.adb.installApk(url.path)
            DispatchQueue.main.async {
                guard self.connectionIntent.isCurrent(request) else { return }
                if r.contains("Success") {
                    self.log("APK 安装成功")
                } else {
                    self.log("APK 安装失败: \(r.trimmingCharacters(in: .whitespacesAndNewlines))")
                }
            }
        }
    }

    /// 进入显示器上的 adb shell。
    func openAdbShell() {
        guard isConnected else { log("请先连接显示器"); return }
        openTerminal(title: "Mimonitor · Shell",
                     command: "adb -s \(adb.serial) shell")
    }

    /// 打开一个配好环境的终端：PATH 里有 adb，端口也设好了，直接敲 `adb devices` 就能用。
    ///
    /// **故意不要求已连接** —— 连不上的时候正是最需要这个终端的时候。
    /// 以前这里跑的是 `adb shell`（没带 -s），设备多于一个时报
    /// "more than one device/emulator"，而且那个终端里也没有 adb 可用。
    func openAdbCmd() {
        openTerminal(title: "Mimonitor · ADB", command: "")
    }

    private func openTerminal(title: String, command: String) {
        let adbDir = (adb.adbPath as NSString).deletingLastPathComponent
        // 把 adb 所在目录塞进 PATH，用户才能直接敲 adb
        let setup = "export PATH=\"\(adbDir):$PATH\"; export ANDROID_ADB_SERVER_PORT=\(adb.serverPort)"
        let body = command.isEmpty ? "\(setup); clear" : "\(setup); clear; \(command)"

        let script = """
        tell application "Terminal"
            -- 已经开过就切过去，不再新开一个 —— 之前点一次开一个，很快就堆一堆窗口
            repeat with w in windows
                repeat with t in tabs of w
                    if (custom title of t) is "\(title)" then
                        set selected tab of w to t
                        set index of w to 1
                        activate
                        return
                    end if
                end repeat
            end repeat
            set newTab to do script "\(Self.appleScriptEscape(body))"
            set custom title of newTab to "\(title)"
            activate
        end tell
        """

        let task = Process()
        task.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
        task.arguments = ["-e", script]
        do {
            try task.run()
            log("已在终端打开 ADB 会话（\(title)）")
        } catch {
            log("打开终端失败: \(error.localizedDescription)")
        }
    }

    /// 套进 AppleScript 字符串字面量前的转义
    private static func appleScriptEscape(_ s: String) -> String {
        s.replacingOccurrences(of: "\\", with: "\\\\")
         .replacingOccurrences(of: "\"", with: "\\\"")
    }

    // MARK: - 4K UI

    /// 检测显示器当前是否处于 4K UI 模式（移植自原版 _check_4k_state）。
    /// Override size 存在且任一边大于 1920x1080 即视为已开启。
    func check4KState() {
        guard isConnected else { return }
        let request = connectionIntent.generation
        let identity = adb.ip
        runBackground {
            let override = self.adb.getOverrideSize()
            let density = self.adb.getOverrideDensity()
            DispatchQueue.main.async {
                guard self.isConnected,
                      self.connectionIntent.isCurrent(request),
                      self.adb.ip == identity else { return }
                let is4k = override.map { $0.width > 1920 || $0.height > 1080 } ?? false
                let changed = (self.is4KUI != is4k)
                if changed { self.is4KUI = is4k }
                if changed || override == nil {
                    let sizeText = override.map { "\($0.width)×\($0.height)" } ?? "无 Override（面板原生）"
                    let densityText = density.map { "，DPI \($0)" } ?? ""
                    self.log("4K UI 检测: \(is4k ? "已开启" : "未开启")（\(sizeText)\(densityText)）")
                }
            }
        }
    }

    func toggle4K(_ enabled: Bool) {
        guard isConnected else { return log("请先连接显示器") }
        log(enabled ? "已设置 4K UI (3840×2160 / DPI 640)，显示器即将重启..." : "已恢复 1080p UI，显示器即将重启...")
        runBackground {
            if enabled {
                self.adb.shell("wm size 3840x2160")
                self.adb.shell("wm density 640")
            } else {
                self.adb.shell("wm size 1920x1080")
                self.adb.shell("wm density 320")
            }
            self.adb.shell("reboot")
        }
    }

    // MARK: - ADB 保活守护

    func checkGuardian() {
        guard isConnected else { return log("请先连接显示器") }
        let request = connectionIntent.generation
        let identity = adb.ip
        guardianStatus = "状态：正在检测..."
        runBackground {
            let s = self.readGuardianStatus()
            DispatchQueue.main.async {
                guard self.isConnected,
                      self.connectionIntent.isCurrent(request),
                      self.adb.ip == identity else { return }
                self.guardianStatus = s.summary
                // 把结论一起写进日志：只写"检测完成"的话，导出日志看不到守护到底正不正常
                self.log(s.readFailed ? "ADB 保活守护检测失败 —— \(s.summary)" : "ADB 保活守护检测完成 —— \(s.summary)")
                if s.legacyInstalled {
                    self.log("检测到旧版本 AdbGuardian（\(Guardian.legacyPackage)），等待用户确认升级")
                    self.guardianMigrationPrompt = true
                }
            }
        }
    }

    /// 检测到旧包名时询问用户是否立即升级（旧包与新包是不同的应用，不会自动替换）。
    func migrateGuardian() {
        guard isConnected else { return log("请先连接显示器") }
        guard let apk = AdbClient.guardianApkPath() else { log("找不到保活 APK（assets/adb_guardian/adbguardian-signed.apk）"); return }
        let request = connectionIntent.generation
        let identity = adb.ip
        guardianStatus = "状态：正在升级..."
        log("正在把 ADB 保活守护从旧版本（\(Guardian.legacyPackage)）升级到 \(Guardian.package) ...")
        runBackground {
            if self.adb.shell("pm path \(Guardian.legacyPackage) 2>/dev/null").contains("package:") {
                self.cleanLegacyGuardianAccessibility()
                self.adb.shell("cmd deviceidle whitelist -\(Guardian.legacyPackage) 2>/dev/null || true")
                let removed = self.adb.uninstallPackage(Guardian.legacyPackage)
                if !removed.contains("Success") {
                    DispatchQueue.main.async {
                        guard self.connectionIntent.isCurrent(request), self.adb.ip == identity else { return }
                        self.guardianStatus = "状态：升级失败"
                        self.log("卸载旧版本失败: \(removed.trimmingCharacters(in: .whitespacesAndNewlines))")
                    }
                    return
                }
                DispatchQueue.main.async {
                    guard self.connectionIntent.isCurrent(request) else { return }
                    self.log("已卸载旧版本 \(Guardian.legacyPackage)")
                }
            }
            let r = self.adb.installApk(apk)
            if r.contains("Success") {
                self.adb.shell("pm grant \(Guardian.package) android.permission.WRITE_SECURE_SETTINGS 2>/dev/null || true")
                self.adb.shell("cmd deviceidle whitelist +\(Guardian.package) 2>/dev/null || true")
                self.adb.shell("cmd wifi set-ipreach-disconnect enabled 2>/dev/null || true")
                self.enableGuardianAccessibility()
                self.startGuardianCommands()
                Thread.sleep(forTimeInterval: 3)
                let rec = self.adb.reconnect()
                guard rec == "connected" else {
                    DispatchQueue.main.async {
                        guard self.connectionIntent.isCurrent(request), self.adb.ip == identity else { return }
                        self.guardianStatus = "状态：升级后重连失败（\(rec)）"
                        self.log("ADB 保活守护已安装，但重连设备失败（\(rec)）")
                    }
                    return
                }
                let s = self.readGuardianStatus()
                DispatchQueue.main.async {
                    guard self.connectionIntent.isCurrent(request), self.adb.ip == identity else { return }
                    self.guardianStatus = s.summary
                    self.log("ADB 保活守护升级完成 —— \(s.summary)")
                }
            } else {
                DispatchQueue.main.async {
                    guard self.connectionIntent.isCurrent(request), self.adb.ip == identity else { return }
                    self.guardianStatus = "状态：升级失败"
                    self.log("ADB 保活守护升级失败: \(r.trimmingCharacters(in: .whitespacesAndNewlines))")
                }
            }
        }
    }

    /// 摘掉旧包在无障碍列表里的条目。实测旧包会同时留短形式与全形式，按包名前缀整体过滤。
    private func cleanLegacyGuardianAccessibility() {
        let current = adb.shell("settings get secure enabled_accessibility_services 2>/dev/null")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard !current.isEmpty, current != "null" else { return }
        let kept = current.split(separator: ":").map(String.init)
            .filter { !$0.hasPrefix("\(Guardian.legacyPackage)/") }
        guard kept.count != current.split(separator: ":").count else { return }
        adb.shell("settings put secure enabled_accessibility_services \(AdbClient.shellQuoteIfNeeded(kept.joined(separator: ":")))")
        log("已清理旧包的辅助功能条目（\(Guardian.legacyPackage)）")
    }

    func deployGuardian() {
        guard isConnected else { return log("请先连接显示器") }
        guard let apk = AdbClient.guardianApkPath() else { log("找不到保活 APK（assets/adb_guardian/adbguardian-signed.apk）"); return }
        let request = connectionIntent.generation
        let identity = adb.ip
        guardianStatus = "状态：正在部署/修复..."
        log("正在部署 ADB 保活守护...")
        runBackground {
            if self.adb.shell("pm path \(Guardian.legacyPackage) 2>/dev/null").contains("package:") {
                DispatchQueue.main.async {
                    guard self.connectionIntent.isCurrent(request) else { return }
                    self.log("检测到旧版本 \(Guardian.legacyPackage)，先清理再部署")
                }
                self.cleanLegacyGuardianAccessibility()
                self.adb.shell("cmd deviceidle whitelist -\(Guardian.legacyPackage) 2>/dev/null || true")
                let removed = self.adb.uninstallPackage(Guardian.legacyPackage)
                if !removed.contains("Success") {
                    DispatchQueue.main.async {
                        guard self.connectionIntent.isCurrent(request), self.adb.ip == identity else { return }
                        self.guardianStatus = "状态：部署失败（旧版本卸载失败）"
                        self.log("卸载旧版本 \(Guardian.legacyPackage) 失败: \(removed.trimmingCharacters(in: .whitespacesAndNewlines))")
                    }
                    return
                }
            }
            let r = self.adb.installApk(apk)
            if r.contains("Success") {
                self.adb.shell("pm grant \(Guardian.package) android.permission.WRITE_SECURE_SETTINGS 2>/dev/null || true")
                self.adb.shell("cmd deviceidle whitelist +\(Guardian.package) 2>/dev/null || true")
                self.adb.shell("cmd wifi set-ipreach-disconnect enabled 2>/dev/null || true")
                self.enableGuardianAccessibility()
                self.startGuardianCommands()
                Thread.sleep(forTimeInterval: 3)
                let rec = self.adb.reconnect()
                guard rec == "connected" else {
                    DispatchQueue.main.async {
                        guard self.connectionIntent.isCurrent(request), self.adb.ip == identity else { return }
                        self.guardianStatus = "状态：部署后重连失败（\(rec)）"
                        self.log("ADB 保活守护已安装，但重连设备失败（\(rec)）")
                    }
                    return
                }
                let s = self.readGuardianStatus()
                DispatchQueue.main.async {
                    guard self.connectionIntent.isCurrent(request), self.adb.ip == identity else { return }
                    self.guardianStatus = s.summary
                    self.log("ADB 保活守护部署完成 —— \(s.summary)")
                }
            } else {
                DispatchQueue.main.async {
                    guard self.connectionIntent.isCurrent(request), self.adb.ip == identity else { return }
                    self.guardianStatus = "状态：部署失败"
                    self.log("ADB 保活守护部署失败: \(r.trimmingCharacters(in: .whitespacesAndNewlines))")
                }
            }
        }
    }

    func startGuardian() {
        guard isConnected else { return log("请先连接显示器") }
        let request = connectionIntent.generation
        let identity = adb.ip
        guardianStatus = "状态：正在启动保活..."
        runBackground {
            self.enableGuardianAccessibility()
            self.startGuardianCommands()
            Thread.sleep(forTimeInterval: 2)
            let s = self.readGuardianStatus()
            DispatchQueue.main.async {
                guard self.isConnected,
                      self.connectionIntent.isCurrent(request),
                      self.adb.ip == identity else { return }
                self.guardianStatus = s.summary
                self.log("ADB 保活守护已启动 —— \(s.summary)")
            }
        }
    }

    private func enableGuardianAccessibility() {
        let current = adb.shell("settings get secure enabled_accessibility_services 2>/dev/null")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let currentLower = current.lowercased()
        if currentLower.contains("error") || currentLower.contains("exception") || currentLower.contains("offline") {
            log("读取无障碍服务列表失败: \(current)")
            return
        }
        let services: String
        if current.isEmpty || current == "null" {
            services = Guardian.accessibility
        } else if current.split(separator: ":").map(String.init).contains(Guardian.accessibility) {
            services = current
        } else {
            services = "\(current):\(Guardian.accessibility)"
        }
        let put1 = adb.shell("settings put secure enabled_accessibility_services \(AdbClient.shellQuoteIfNeeded(services))")
        let put2 = adb.shell("settings put secure accessibility_enabled 1")
        for out in [put1, put2] where !out.isEmpty {
            let lower = out.lowercased()
            if lower.contains("error") || lower.contains("exception") || lower.contains("permission") {
                log("写入无障碍配置异常: \(out)")
            }
        }
    }

    private func startGuardianCommands() {
        adb.shell("am start -n \(Guardian.mainActivity) >/dev/null")
        adb.shell("am broadcast -a \(Guardian.package).ACTION_KEEP_ALIVE -p \(Guardian.package) >/dev/null")
    }

    private func readGuardianStatus() -> GuardianStatus {
        // 单次 shell 合并读取全部 11 项状态，从 ~1.5s 降至 ~60ms
        let pkg = Guardian.package
        let legacy = Guardian.legacyPackage
        let script = """
        echo "__ACC__=$(settings get secure enabled_accessibility_services 2>/dev/null)"; \
        echo "__PATH__=$(pm path \(pkg) 2>/dev/null)"; \
        echo "__PID__=$(pidof \(pkg) 2>/dev/null)"; \
        echo "__MASK__=$(getprop persist.appcontrol_w_mask 2>/dev/null)"; \
        echo "__ADB_EN__=$(settings get global adb_enabled 2>/dev/null)"; \
        echo "__WIFI_EN__=$(settings get global adb_wifi_enabled 2>/dev/null)"; \
        echo "__SRV_PORT__=$(getprop service.adb.tcp.port 2>/dev/null)"; \
        echo "__PERSIST_PORT__=$(getprop persist.adb.tcp.port 2>/dev/null)"; \
        echo "__ADBD__=$(getprop init.svc.adbd 2>/dev/null)"; \
        echo "__STOPPED__=$(dumpsys package \(pkg) 2>/dev/null | grep -m1 'stopped=true')"; \
        echo "__LEGACY__=$(pm path \(legacy) 2>/dev/null)"
        """
        // 不做内联重试：这次没读到就报"检测失败"，下一次连接成功/断线恢复（6 秒探活）
        // 或手动点"检测状态"时会重新检测。重连刚完成时的偶发空响应至多留一条检测失败日志，
        // 不再误报成六项全坏。
        return GuardianStatus.parse(raw: adb.shell(script))
    }

    // MARK: - HDR / SDR 分区控光记忆

    /// 设备端状态文件（与 Windows 版共用同一份约定，jar daemon 读写）。
    let ldStateFilePath = "/sdcard/Download/Mimonitor_Toolbox/ld_memory.properties"

    func toggleHdrMemory(_ enabled: Bool) {
        guard !memoriesSuspendedByPreset else { return }
        hdrMemoryEnabled = enabled
        UserDefaults.standard.set(enabled, forKey: "hdr_sdr_local_dimming_enabled")
        hdrLastState = nil
        log("HDR/SDR 分区控光记忆: \(enabled ? "开启" : "关闭")")
        if enabled && hdrMemoryOnDevice {
            // 托管中开启总开关：把当前两套值同步给设备并拉起 daemon。
            let buckets = localDimmingMemory()
            pushLdStateToDevice(bucketValues: buckets, ensureDaemon: true)
            broadcastLdMemorySettingIfSynced(enabled: true, bucketValues: buckets, ensureDaemon: true)
        }
        if !enabled && hdrMemoryOnDevice {
            pushLdStateToDevice(enabled: false)
            broadcastLdMemorySettingIfSynced(enabled: false)
        }
        updateHdrMemoryStatus()
        if enabled { pollHdrState(force: true) }
    }

    func toggleHdrMemoryOnDevice(_ onDevice: Bool) {
        hdrMemoryOnDevice = onDevice
        UserDefaults.standard.set(onDevice, forKey: "hdr_local_dimming_memory_on_device")
        ldDeviceSuspendedPushed = nil
        ldDeviceSuspendedPushedByIP.removeAll()
        if !hdrMemoryEnabled {
            log(onDevice ? "设备端精密控光记忆: 已记住选择，开启分区控光记忆后生效" : "设备端精密控光记忆: 已切回电脑端")
            updateHdrMemoryStatus()
            return
        }
        if onDevice {
            log("HDR/SDR 分区控光记忆: 改由显示器端运行（软件关闭后仍生效）")
            let buckets = localDimmingMemory()
            pushLdStateToDevice(bucketValues: buckets, ensureDaemon: true)
            broadcastLdMemorySettingIfSynced(enabled: true, bucketValues: buckets, ensureDaemon: true)
        } else {
            log("HDR/SDR 分区控光记忆: 改由电脑端运行")
            // 先关掉设备端执行权，避免 jar 与本机轮询双写。
            pushLdStateToDevice(enabled: false)
            broadcastLdMemorySettingIfSynced(enabled: false)
        }
        updateHdrMemoryStatus()
    }

    func parseLdStateFile(_ text: String) -> [String: String] {
        var result: [String: String] = [:]
        for line in text.split(whereSeparator: \.isNewline) {
            guard let eq = line.firstIndex(of: "=") else { continue }
            let key = String(line[..<eq]).trimmingCharacters(in: .whitespaces)
            let value = String(line[line.index(after: eq)...]).trimmingCharacters(in: .whitespaces)
            if !key.isEmpty { result[key] = value }
        }
        return result
    }

    /// 把开关/暂停标志（与可选的两桶值）写到设备状态文件。
    /// 不传 bucketValues 时原样保留设备文件里已有的两桶值。
    func pushLdStateToDevice(enabled: Bool? = nil, suspended: Bool? = nil,
                             bucketValues: [String: Int]? = nil, ensureDaemon: Bool = false) {
        let enabledValue = enabled ?? hdrMemoryEnabled
        let suspendedValue = suspended ?? memoriesSuspendedByPreset
        let targetIP = adb.ip
        let client = adb
        runBackground {
            if ensureDaemon { _ = try? client.ensureDaemon() }
            let existing = self.parseLdStateFile(client.shell("cat \(self.ldStateFilePath)"))
            var merged: [String: String] = [
                "enabled": enabledValue ? "1" : "0",
                "suspended": suspendedValue ? "1" : "0",
            ]
            for key in ["sdr", "hdr"] {
                if let raw = existing[key] { merged[key] = raw }
                if let value = bucketValues?[key] { merged[key] = String(max(0, min(3, value))) }
            }
            let content = merged.keys.sorted().map { "\($0)=\(merged[$0] ?? "")" }.joined(separator: "\n") + "\n"
            let tmp = self.ldStateFilePath + ".tmp"
            _ = client.shell("mkdir -p /sdcard/Download/Mimonitor_Toolbox && printf '%s' '\(content)' > \(tmp) && mv \(tmp) \(self.ldStateFilePath)")
            client.settingsPut("mimonitor_ld_memory_enabled", enabledValue ? "1" : "0")
            client.settingsPut("mimonitor_ld_memory_suspended", suspendedValue ? "1" : "0")
            DispatchQueue.main.async {
                if !targetIP.isEmpty {
                    self.ldDeviceSuspendedPushedByIP[targetIP] = suspendedValue
                }
                if targetIP == self.adb.ip {
                    self.ldDeviceSuspendedPushed = suspendedValue
                }
                self.log("设备端精密控光记忆: \(enabledValue ? "开启" : "关闭")")
                self.updateHdrMemoryStatus()
            }
        }
    }

    /// 限流回读设备状态文件；托管中把 jar 学到的档位写回本机记忆（双向同步回程）。
    private func refreshLdDeviceMemory(force: Bool = false) {
        guard hdrMemoryOnDevice, isConnected, !ldDeviceReading else { return }
        if !force, let last = ldDeviceLastRead, Date().timeIntervalSince(last) < 10 { return }
        ldDeviceReading = true
        ldDeviceLastRead = Date()
        runBackground {
            let parsed = self.parseLdStateFile(self.adb.shell("cat \(self.ldStateFilePath)"))
            DispatchQueue.main.async {
                self.ldDeviceReading = false
                if self.hdrMemoryOnDevice {
                    var m = self.localDimmingMemory()
                    var changed = false
                    for key in ["sdr", "hdr"] {
                        if let raw = parsed[key], let value = Int(raw), m[key] != value {
                            m[key] = max(0, min(3, value))
                            changed = true
                        }
                    }
                    if changed { self.saveLocalDimmingMemory(m) }
                }
                self.updateHdrMemoryStatus()
            }
        }
    }

    func syncLdDeviceSuspended() {
        guard hdrMemoryOnDevice, hdrMemoryEnabled, isConnected else { return }
        if multiDeviceModeEnabled, !adb.ip.isEmpty {
            syncMultiDeviceLdState(forIP: adb.ip)
            return
        }
        let desired = memoriesSuspendedByPreset
        guard ldDeviceSuspendedPushed != desired else { return }
        ldDeviceSuspendedPushed = desired
        pushLdStateToDevice(suspended: desired)
    }

    /// 最近一次判定 HDR 用的是哪条信号，用于界面说明
    var hdrStateSource = ""

    func toggleHdrPictureModeFollow(_ enabled: Bool) {
        guard !memoriesSuspendedByPreset else { return }
        hdrPictureModeFollowEnabled = enabled
        if !enabled {
            cancelPendingHdrModeFollow()
        }
        log("HDR 切换时保持当前画面模式: \(enabled ? "开启" : "关闭")")
    }

    func recordStablePrimaryPictureMode(_ explicitMode: Int? = nil, hdrState: Bool? = nil) {
        guard let mode = explicitMode ?? activePictureSceneMode, mode != 0 else { return }
        if let hdrState, RegisterMap.isHDRPictureMode(String(mode)) != hdrState {
            return
        }
        if let primary = RegisterMap.primaryPictureMode(for: mode) {
            hdrLastKnownPrimaryMode = primary
        }
    }

    private func resolvePreSwitchPrimaryMode(previousHdrState: Bool?) -> Int? {
        if let mode = activePictureSceneMode, mode != 0 {
            if previousHdrState == nil || RegisterMap.isHDRPictureMode(String(mode)) == previousHdrState,
               let primary = RegisterMap.primaryPictureMode(for: mode) {
                return primary
            }
        }
        return hdrLastKnownPrimaryMode
    }

    func cancelPendingHdrModeFollow() {
        pendingHdrModeFollowWork?.cancel()
        pendingHdrModeFollowWork = nil
        pendingHdrModeFollowTarget = nil
        pendingHdrMemoryReapplyWork?.cancel()
        pendingHdrMemoryReapplyWork = nil
    }

    func cancelPendingHdrPresetSlotApply() {
        pendingHdrPresetSlotWork?.cancel()
        pendingHdrPresetSlotWork = nil
    }

    func scheduleHdrPictureModeFollow(target: Int, isHDR: Bool, reason: String, delay: TimeInterval = 0.65) {
        cancelPendingHdrModeFollow()
        pendingHdrModeFollowTarget = (target: target, isHDR: isHDR, reason: reason)
        let request = connectionIntent.generation
        let work = DispatchWorkItem { [weak self] in
            self?.applyHdrPictureModeFollow(request: request)
        }
        pendingHdrModeFollowWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    private func applyHdrPictureModeFollow(request: Int) {
        pendingHdrModeFollowWork = nil
        guard let pending = pendingHdrModeFollowTarget else { return }
        guard !shuttingDown, isConnected, connectionIntent.isCurrent(request),
              hdrPictureModeFollowEnabled, !memoriesSuspendedByPreset,
              !RegisterMap.isScreenOffOnline(currentValues) else {
            pendingHdrModeFollowTarget = nil
            return
        }
        if let currentHdr = hdrLastState, currentHdr != pending.isHDR {
            pendingHdrModeFollowTarget = nil
            return
        }
        if isPresetOperationInFlight || hasPendingDeviceControls {
            scheduleHdrPictureModeFollow(target: pending.target, isHDR: pending.isHDR,
                                         reason: pending.reason, delay: 0.4)
            return
        }

        pendingHdrModeFollowTarget = nil
        let target = pending.target
        let isHDR = pending.isHDR
        let reason = pending.reason
        let stateName = isHDR ? "HDR" : "SDR"
        let targetLabel = RegisterMap.sceneNames[target] ?? "\(target)"

        runBackground {
            var written = false
            self.adb.transaction {
                let raw = self.adb.settingsGet("picture_mode")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                if Int(raw) == target {
                    written = false
                    return
                }
                self.adb.settingsPut("picture_mode", String(target))
                self.adb.refreshPq()
                written = true
            }
            DispatchQueue.main.async {
                guard !self.shuttingDown, self.isConnected, self.connectionIntent.isCurrent(request) else { return }
                self.currentValues["picture_mode"] = String(target)
                self.currentValues.removeValue(forKey: "picture_preset_scenario")
                self.recordStablePrimaryPictureMode(target, hdrState: isHDR)
                self.reconcileCrosshairModeState()

                let shouldReapplyLd = self.hdrMemoryEnabled && !self.hdrMemoryOnDevice && !self.memoriesSuspendedByPreset
                if written {
                    self.log("\(reason)（\(stateName)）: 自动切换至 \(targetLabel)")
                    HUDWindow.shared.show(title: "\(stateName) 画面模式", value: targetLabel)
                    if shouldReapplyLd {
                        self.pendingHdrMemoryReapplyWork?.cancel()
                        let ldWork = DispatchWorkItem { [weak self] in
                            self?.pendingHdrMemoryReapplyWork = nil
                            self?.applyHdrMemory(state: isHDR)
                        }
                        self.pendingHdrMemoryReapplyWork = ldWork
                        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5, execute: ldWork)
                    }
                    self.loadedPages.remove("picture")
                    self.loadedPages.remove("game")
                    self.scheduleCoalescedRefresh(delay: 1.5, pages: ["picture", "game"])
                } else if shouldReapplyLd {
                    self.pendingHdrMemoryReapplyWork?.cancel()
                    let ldWork = DispatchWorkItem { [weak self] in
                        self?.pendingHdrMemoryReapplyWork = nil
                        self?.applyHdrMemory(state: isHDR)
                    }
                    self.pendingHdrMemoryReapplyWork = ldWork
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.15, execute: ldWork)
                }
            }
        }
    }

    func pollHdrState(force: Bool = false) {
        if RegisterMap.isScreenOffOnline(currentValues) {
            return
        }
        let modeText = activePictureSceneMode.map(String.init) ?? currentValues["picture_mode"]
        let trimmedMode = modeText?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let state: Bool
        if isMonitorSideHDRDetectionActive {
            // 多屏 / 多外接屏：严格按活跃显示器自身 picture_mode 判定 HDR，绝不使用全局主机 EDR
            hdrLastHostState = nil
            if !trimmedMode.isEmpty {
                state = HDRDetector.monitorSideHDR(pictureMode: trimmedMode)
                hdrStateSource = "显示器模式"
            } else if let cached = hdrLastState {
                state = cached
                hdrStateSource = "显示器模式"
            } else {
                hdrStateSource = ""
                updateHdrMemoryStatus()
                if isConnected && force {
                    probeActiveMonitorPictureModeForHDR()
                }
                return
            }
        } else {
            let host = HDRDetector.hostSideHDRState()
            let monitor = HDRDetector.monitorSideHDR(pictureMode: modeText)
            if let host {
                state = host
                hdrStateSource = host ? (monitor ? "主机+显示器" : "主机 EDR") : "主机 EDR"
            } else {
                state = monitor
                hdrStateSource = monitor ? "显示器模式" : ""
            }
            hdrLastHostState = host
        }
        let prev = hdrLastState
        let isBaseline = (prev == nil)
        let changed = (!isBaseline && prev != state)
        let preSwitchPrimary = changed ? resolvePreSwitchPrimaryMode(previousHdrState: prev) : nil
        if hdrLastState != state {
            hdrLastState = state
        }
        if !changed {
            recordStablePrimaryPictureMode(hdrState: state)
        }
        updateHdrMemoryStatus()

        var modeFollowScheduled = false
        var presetSlotScheduled = false

        if changed {
            if activePresetID != nil && !presetConfiguration.applicationIncomplete {
                cancelPendingHdrModeFollow()
                scheduleActivePresetSlotForHdrChange(isHDR: state, delay: 0.65)
                presetSlotScheduled = true
            } else {
                cancelPendingHdrPresetSlotApply()
                if hdrPictureModeFollowEnabled && !memoriesSuspendedByPreset,
                   let primary = preSwitchPrimary ?? hdrLastKnownPrimaryMode {
                    let target = RegisterMap.resolveTargetPictureMode(primary, isHDR: state)
                    scheduleHdrPictureModeFollow(target: target, isHDR: state, reason: "HDR/SDR 模式组跟随")
                    modeFollowScheduled = true
                } else {
                    cancelPendingHdrModeFollow()
                }
            }
        }

        // HDR 切换后必须重读画面页：HDR 切换会连带换掉一整套画面参数，需要重新回读。
        if (changed || force) && !presetSlotScheduled && !modeFollowScheduled {
            schedulePictureRefreshAfterHdrChange()
        }

        if hdrMemoryOnDevice {
            // 托管到显示器端：本机轮询只负责回读同步与暂停标志，
            // 套用由 jar 按信号执行（与 Windows 版一致，避免双写）。
            refreshLdDeviceMemory()
            syncLdDeviceSuspended()
            return
        }

        guard hdrMemoryEnabled, !memoriesSuspendedByPreset else { return }
        if (force || changed) && !modeFollowScheduled {
            applyHdrMemory(state: state)
        }
    }

    /// 移植自原版 _schedule_picture_refresh_after_hdr_change。
    /// 开了记忆时要多等一会儿 —— 精密控光的下发要 2~3 秒才落到设备上，
    /// 太早回读会读到旧值。
    private func schedulePictureRefreshAfterHdrChange() {
        let delay = hdrMemoryEnabled ? 2.5 : 0.4
        scheduleCoalescedRefresh(delay: delay, pages: ["picture"])
    }

    func applyHdrMemory(state: Bool) {
        guard isConnected, !memoriesSuspendedByPreset, !hdrMemoryOnDevice else { return }
        let bucket = state ? "hdr" : "sdr"
        guard let value = localDimmingMemory()[bucket] else { return }

        runBackground {
            // 现读设备真实值。用缓存的 currentValues 会因 JNI 读取偶发失败而过期，
            // 导致该下发时不下发、或重复下发。
            let raw = self.adb.settingsGet("picture_local_dimming")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            guard Int(raw) != value else { return }
            DispatchQueue.main.async {
                guard self.isConnected, !self.memoriesSuspendedByPreset else { return }
                let valueName = ["关", "低", "中", "高"][value]
                self.log("\(state ? "HDR" : "SDR") 精密控光记忆: \(valueName)")
                // 原版这里也会弹悬浮提示（_apply_hdr_memory_for_current_state）
                HUDWindow.shared.show(title: "\(state ? "HDR" : "SDR") 精密控光", value: valueName)
                self.setLocalDimming(value)
            }
        }
    }

    func localDimmingMemory() -> [String: Int] {
        guard let data = UserDefaults.standard.data(forKey: "local_dimming_memory"),
              let m = try? JSONDecoder().decode([String: Int].self, from: data) else { return [:] }
        return m
    }

    func saveLocalDimmingMemory(_ m: [String: Int]) {
        if let data = try? JSONEncoder().encode(m) {
            UserDefaults.standard.set(data, forKey: "local_dimming_memory")
        }
        updateHdrMemoryStatus()
    }

    func updateHdrMemoryStatus() {
        let stateText = hdrLastState == nil ? "未知" : (hdrLastState! ? "HDR" : "SDR")
        let m = localDimmingMemory()
        let sdrText = m["sdr"].map { ["关", "低", "中", "高"][$0] } ?? "--"
        let hdrText = m["hdr"].map { ["关", "低", "中", "高"][$0] } ?? "--"
        let sourceText = hdrStateSource.isEmpty ? "" : "（\(hdrStateSource)）"
        let status = memoriesSuspendedByPreset ? "已锁定（预设生效或切换中）"
            : (hdrMemoryEnabled ? (hdrMemoryOnDevice ? "已开启（托管到显示器端）" : "已开启") : "已关闭")
        let text = "分区控光记忆：\(status)，当前信号：\(stateText)\(sourceText)，记忆模式：SDR=\(sdrText) / HDR=\(hdrText)"
        // 只在内容真的变了才赋值：@Published 每次赋值都会让整个界面重绘，
        // 而 HDR 状态是 3 秒轮询一次，无脑赋值等于每 3 秒全量重绘一次。
        if hdrMemoryStatusText != text { hdrMemoryStatusText = text }

        let snap = adb.daemonLdState()
        let jarText: String
        if !isConnected {
            jarText = "jar 状态：未连接显示器"
        } else if snap.ready {
            if snap.enabled == true {
                let bucketText = snap.bucket == "hdr" ? "HDR" : (snap.bucket == "sdr" ? "SDR" : nil)
                let bucketSuffix = bucketText.map { "，当前信号 \($0)" } ?? ""
                jarText = "jar 状态：运行中（托管中\(bucketSuffix)）"
            } else if snap.enabled == false {
                jarText = "jar 状态：运行中（未托管）"
            } else {
                jarText = "jar 状态：运行中"
            }
        } else if !adb.isDaemonMode {
            jarText = "jar 状态：标准 ADB 模式下不可用"
        } else {
            jarText = "jar 状态：未运行（连接后自动拉起）"
        }
        if ldJarStatusText != jarText { ldJarStatusText = jarText }
    }

    // MARK: - FreeSync Pro 模式记忆

    func toggleFreesyncMemory(_ enabled: Bool) {
        guard !memoriesSuspendedByPreset else { return }
        freesyncMemoryEnabled = enabled
        UserDefaults.standard.set(enabled, forKey: "freesync_mode_memory_enabled")
        log("FreeSync Pro 模式记忆: \(enabled ? "开启" : "关闭")")
        updateFreesyncMemoryStatus()
    }

    func updateFreesyncMemoryStatus() {
        let saved = UserDefaults.standard.integer(forKey: "freesync_previous_mode")
        let savedText = saved == 0 ? "--" : (RegisterMap.sceneNames[saved] ?? "\(saved)")
        let status = memoriesSuspendedByPreset ? "已锁定（预设生效或切换中）" : (freesyncMemoryEnabled ? "已开启" : "已关闭")
        let text = "模式记忆：\(status)，记录模式：\(savedText)"
        if freesyncMemoryStatusText != text { freesyncMemoryStatusText = text }
    }

    // MARK: - 准星模式联动
    //
    // front_sight_index 是设备级 settings，与 picture_mode 解耦：不主动清理的话，
    // 切到标准/电影等模式后准星依然显示。这里在离开游戏模式时记住并隐藏，
    // 回到游戏模式时还原。

    private var crosshairMemory: Int? {
        guard UserDefaults.standard.object(forKey: "crosshair_memory") != nil else { return nil }
        return UserDefaults.standard.integer(forKey: "crosshair_memory")
    }

    private func saveCrosshairMemory(_ value: Int) {
        UserDefaults.standard.set(value, forKey: "crosshair_memory")
        updateCrosshairModeStatus()
    }

    private func clearCrosshairMemory() {
        UserDefaults.standard.removeObject(forKey: "crosshair_memory")
        updateCrosshairModeStatus()
    }

    func toggleCrosshairGameModeOnly(_ enabled: Bool) {
        crosshairGameModeOnly = enabled
        UserDefaults.standard.set(enabled, forKey: "crosshair_game_mode_only")
        log("准星仅在游戏模式下生效: \(enabled ? "开启" : "关闭")")
        updateCrosshairModeStatus()
        if enabled { reconcileCrosshairModeState() }
    }

    private func updateCrosshairModeStatus() {
        let text: String
        if !crosshairGameModeOnly {
            text = "已关闭，准星在所有模式下都生效"
        } else if let memory = crosshairMemory {
            text = "已开启，离开游戏模式时自动隐藏（已记忆准星 \(memory)）"
        } else {
            text = "已开启，离开游戏模式时自动隐藏（暂无记忆）"
        }
        if crosshairModeStatusText != text { crosshairModeStatusText = text }
    }

    /// 按当前画面模式纠正准星。由页面数据刷新驱动（含模式切换后的自动刷新），
    /// 没有周期轮询——用显示器遥控器改模式时，会在下次刷新数据时纠正。
    ///
    /// 隐藏是「只要在非游戏模式看到准星就清掉」；还原只在「模式跃迁进入游戏
    /// 模式」时做一次，避免用户用显示器 OSD 主动关掉准星后又被打开。
    func reconcileCrosshairModeState() {
        guard crosshairGameModeOnly, isConnected else { return }
        guard !crosshairReconcileBusy else { return }
        guard let mode = currentValues["picture_mode"] else { return }
        guard let raw = currentValues["front_sight_index"],
              let crosshair = Int(raw.trimmingCharacters(in: .whitespacesAndNewlines)) else {
            return
        }

        let previousMode = crosshairLastMode
        crosshairLastMode = mode

        if RegisterMap.isGamePictureMode(mode) {
            let enteringGameMode = previousMode != nil && !RegisterMap.isGamePictureMode(previousMode)
            if enteringGameMode, crosshair == 0, let memory = crosshairMemory {
                applyCrosshairModeValue(memory, message: "进入游戏模式，已恢复记忆的准星 \(memory)")
            }
            return
        }

        if crosshair != 0 {
            saveCrosshairMemory(crosshair)
            applyCrosshairModeValue(0, message: "离开游戏模式，已隐藏准星（记忆 \(crosshair)）")
        }
    }

    private func applyCrosshairModeValue(_ value: Int, message: String) {
        crosshairReconcileBusy = true
        let request = connectionIntent.generation
        let identity = adb.ip
        runBackground {
            try? self.adb.batchWrites {
                self.adb.settingsPut("front_sight_index", String(value))
                self.adb.refreshGameUi()
            }
            DispatchQueue.main.async {
                self.crosshairReconcileBusy = false
                guard self.isConnected,
                      self.connectionIntent.isCurrent(request),
                      self.adb.ip == identity else { return }
                self.log(message)
                self.mergeValues(["front_sight_index": String(value)])
                self.updateCrosshairModeStatus()
            }
        }
    }

    // MARK: - 开机自启动

    func setAutostart(_ enabled: Bool) {
        let exe = Bundle.main.executablePath ?? CommandLine.arguments.first ?? ""
        do {
            try Autostart.setEnabled(enabled, executablePath: exe)
            log(enabled ? "已设置开机自启动（下次登录生效）" : "已取消开机自启动")
        } catch {
            log("设置开机自启动失败: \(error.localizedDescription)")
        }
    }

    // MARK: - 菜单栏快捷项

    /// 已加入菜单栏的条目 id，顺序即菜单显示顺序。持久化到 UserDefaults。
    @Published var menuBarItems: [String] = AppState.loadMenuBarItems() {
        didSet { UserDefaults.standard.set(menuBarItems, forKey: Self.menuBarKey) }
    }

    private static let menuBarKey = "menubar_items"

    private static func loadMenuBarItems() -> [String] {
        guard let saved = UserDefaults.standard.array(forKey: menuBarKey) as? [String] else {
            return MenuBarCatalog.defaultEnabled
        }
        // 过滤掉清单里已经不存在的 id（版本升级后清理）
        return saved.filter { MenuBarCatalog.entry($0) != nil }
    }

    func toggleMenuBarItem(_ id: String) {
        if let idx = menuBarItems.firstIndex(of: id) {
            menuBarItems.remove(at: idx)
        } else {
            menuBarItems.append(id)
        }
    }

    func isMenuBarItemEnabled(_ id: String) -> Bool {
        menuBarItems.contains(id)
    }

    /// 列表拖动排序（SwiftUI List 的 onMove 直接转过来）
    func moveMenuBarItems(from: IndexSet, to: Int) {
        menuBarItems.move(fromOffsets: from, toOffset: to)
    }

    /// 该条目对应的当前值，用于在菜单里给选项打勾
    func menuBarValue(for id: String) -> Int? {
        switch id {
        case "picture_mode":        return selectedModeButtonValue
        case "local_dimming":       return intValue("picture_local_dimming", default: -1)
        case "gamut":               return intValue("tv_picture_advanced_video_color_space", default: -1)
        case "color_temp":          return intValue("picture_color_temperature", default: -1)
        case "response_time":       return intValue("picture_response_time", default: -1)
        case "dynamic_definition":  return intValue("picture_dynamic_definition", default: -1)
        case "memc":                return intValue(MemcSupport.primarySettingKey, default: -1)
        case "hdr_tone_mapping":    return intValue("settings_display_hdr_color_tone", default: -1)
        case "source":              return intValue("mitv.tvplayer.hdmi.last.source", default: -1)
        case "sound_output":        return intValue(RegisterMap.soundOutputKey, default: -1)
        case "volume":              return intValue("volume_music_speaker", default: -1)
        case "crosshair":           return intValue("front_sight_index", default: -1)
        case "dynamic_crosshair":   return intValue("mt_game_dynamic_ft", default: -1)
        case "sniper_scope":        return intValue("mt_game_scope", default: -1)
        case "sniper_scope_night":  return intValue("mt_game_scope_night", default: -1)
        case "mode_320":            return intValue("mode_320", default: -1)
        case "freesync":            return intValue("freesync", default: -1)
        case "fps_counter":         return intValue("monitor_menu_fps_counter", default: -1)
        case "stopwatch":           return intValue("monitor_menu_stopwatch", default: -1)
        case "game_timer":          return intValue("monitor_menu_timer", default: -1)
        case "light_sensor":        return intValue("tv_picture_light_sensor", default: -1)
        case "backlight":           return intValue("picture_backlight", default: -1)
        case "black_level":         return intValue("picture_brightness", default: -1)
        case "contrast":            return intValue("picture_contrast", default: -1)
        case "saturation":          return intValue("picture_saturation", default: -1)
        case "hue":                 return intValue("picture_hue", default: -1)
        case "sharpness":           return intValue("picture_sharpness", default: -1)
        case "light_mode":          return intValue("atmosphere_light_switcher_pm2", default: -1)
        default:                    return nil
        }
    }

    /// 从菜单栏选中一个取值
    func applyMenuBarOption(_ id: String, value: Int) {
        guard !isPresetBusy, !presetConfiguration.applicationIncomplete else { return }
        switch id {
        case "picture_mode":        setMode(value)
        case "local_dimming":       setLocalDimming(value)
        case "gamut":               setGamut(value)
        case "color_temp":          setColorTemp(value)
        case "response_time":       setResponseTime(value)
        case "dynamic_definition":  setDynamicDefinition(value)
        case "memc":                setMemc(value)
        case "hdr_tone_mapping":    setHdrToneMapping(value)
        case "source":              setSource(value, skipIfAlreadyDisplayed: true)
        case "sound_output":        setSoundOutput(value)
        case "crosshair":           setCrosshair(value)
        case "dynamic_crosshair":
            setGameFeature(key: "mt_game_dynamic_ft", value: value, message: "动态准星: \(value == 0 ? "关" : "开")")
        case "sniper_scope":
            let label = OptionLists.scope.first(where: { $0.value == value })?.label ?? "\(value)"
            setGameFeature(key: "mt_game_scope", value: value, message: "狙击镜: \(label)")
        case "sniper_scope_night":
            setGameFeature(key: "mt_game_scope_night", value: value, message: "狙击镜夜视: \(value == 0 ? "关" : "开")")
        case "mode_320":            setMode320(value == 1)
        case "freesync":            setFreesync(value == 1)
        case "fps_counter":
            let label = OptionLists.fpsCounter.first(where: { $0.value == value })?.label ?? "\(value)"
            setGameFeature(key: "monitor_menu_fps_counter", value: value, message: "FPS: \(label)")
        case "stopwatch":
            setGameFeature(key: "monitor_menu_stopwatch", value: value, message: "秒表: \(value == 0 ? "关" : "开")")
        case "game_timer":
            let label = OptionLists.timer.first(where: { $0.value == value })?.label ?? "\(value)"
            setGameFeature(key: "monitor_menu_timer", value: value, message: "定时器: \(label)")
        case "light_sensor":        setLightSensor(value == 1)
        case "light_mode":          setLightMode(value)
        default: break
        }
    }

    // MARK: - 辅助功能权限

    /// 主可执行文件指纹（版本号 + 二进制大小 + 修改时间），无需手动改版本号即可识别覆盖安装
    private static func currentAppBuildFingerprint() -> String {
        let short = Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? ""
        let build = Bundle.main.infoDictionary?["CFBundleVersion"] as? String ?? ""
        var exeSig = ""
        if let exePath = Bundle.main.executablePath,
           let attrs = try? FileManager.default.attributesOfItem(atPath: exePath) {
            let size = (attrs[.size] as? NSNumber)?.int64Value ?? 0
            let mtime = Int64((attrs[.modificationDate] as? Date)?.timeIntervalSince1970 ?? 0)
            exeSig = "\(size):\(mtime)"
        }
        return "\(short)|\(build)|\(exeSig)"
    }

    /// 是否启用了任意依赖辅助功能权限的快捷键/媒体键功能
    var hasAnyShortcutFeatureEnabled: Bool {
        hotkeys.values.contains(where: \.isEnabled)
            || adjustHotkeys.contains(where: \.isEnabled)
            || mediaBrightnessKeysEnabled
            || mediaVolumeKeysEnabled
    }

    /// 弹出置顶辅助功能引导悬浮窗（支持拖拽 App 图标添加、一键重置旧记录、授权后自动关闭）
    func showAccessibilityGuide(isVersionUpdated: Bool = false) {
        AccessibilityGuidePanelController.shared.show(isVersionUpdated: isVersionUpdated) { [weak self] in
            self?.refreshAccessibilityStatus()
        }
    }

    /// app 回到前台时重新查一次：用户去系统设置勾选后切回来，警告应该自动消失
    func refreshAccessibilityStatus() {
        let trusted = HotkeyManager.isTrusted
        if trusted {
            AccessibilityGuidePanelController.shared.close()
        }
        guard accessibilityTrusted != trusted else { return }
        accessibilityTrusted = trusted
        if trusted {
            log("辅助功能权限已授权，正在重新注册全局快捷键")
            applyHotkeys()
        } else {
            log("辅助功能权限已撤销，全局快捷键将失效")
        }
    }

    /// 引导授权：弹出置顶拖拽引导悬浮窗并打开系统设置
    func requestAccessibilityPermission() {
        showAccessibilityGuide(isVersionUpdated: false)
        HotkeyManager.openAccessibilitySettings()
        log("请在「系统设置 → 隐私与安全性 → 辅助功能」中拖入或勾选本应用")
    }

    // MARK: - 全局快捷键

    private static func loadHotkeys() -> [String: HotkeyConfig] {
        guard let data = UserDefaults.standard.data(forKey: "hotkeys"),
              let v = try? JSONDecoder().decode([String: HotkeyConfig].self, from: data) else { return [:] }
        return v
    }

    private static func loadAdjustHotkeys() -> [AdjustHotkeyConfig] {
        guard let data = UserDefaults.standard.data(forKey: "adjust_hotkeys"),
              let v = try? JSONDecoder().decode([AdjustHotkeyConfig].self, from: data) else { return [] }
        return v
    }

    func saveHotkeys() {
        if let data = try? JSONEncoder().encode(hotkeys) {
            UserDefaults.standard.set(data, forKey: "hotkeys")
        }
        if let data = try? JSONEncoder().encode(adjustHotkeys) {
            UserDefaults.standard.set(data, forKey: "adjust_hotkeys")
        }
        applyHotkeys()
        HotkeyManager.requestAccessibility()
        log("全局快捷键已保存并重新注册（如未生效请在系统设置→隐私与安全性→辅助功能中勾选本应用）")
    }

    private func applyHotkeys() {
        hotkeyManager.clear()
        for (action, cfg) in hotkeys where cfg.isEnabled {
            hotkeyManager.register(id: action, modifierName: cfg.modifier, keyName: cfg.key)
        }
        for (idx, rule) in adjustHotkeys.enumerated() where rule.isEnabled {
            hotkeyManager.register(id: "adjust:\(idx)", modifierName: rule.modifier, keyName: rule.key)
        }
        if mediaBrightnessKeysEnabled {
            hotkeyManager.registerMedia(id: HotkeyManager.mediaBrightnessUpID,
                                        keyType: HotkeyManager.keyTypeBrightnessUp)
            hotkeyManager.registerMedia(id: HotkeyManager.mediaBrightnessDownID,
                                        keyType: HotkeyManager.keyTypeBrightnessDown)
            // 兼容「功能键当标准功能键」的系统设置（此时亮度键发的是普通 keyDown）
            hotkeyManager.registerRaw(id: HotkeyManager.mediaBrightnessUpID,
                                      keyCode: HotkeyManager.keyCodeBrightnessUp)
            hotkeyManager.registerRaw(id: HotkeyManager.mediaBrightnessDownID,
                                      keyCode: HotkeyManager.keyCodeBrightnessDown)
        }
        if mediaVolumeKeysEnabled {
            hotkeyManager.registerMedia(id: HotkeyManager.mediaVolumeUpID,
                                        keyType: HotkeyManager.keyTypeVolumeUp)
            hotkeyManager.registerMedia(id: HotkeyManager.mediaVolumeDownID,
                                        keyType: HotkeyManager.keyTypeVolumeDown)
            hotkeyManager.registerMedia(id: HotkeyManager.mediaMuteID,
                                        keyType: HotkeyManager.keyTypeMute)
            // 兼容「功能键当标准功能键」的系统设置（此时音量键发的是普通 keyDown）
            hotkeyManager.registerRaw(id: HotkeyManager.mediaVolumeUpID,
                                      keyCode: HotkeyManager.keyCodeVolumeUp)
            hotkeyManager.registerRaw(id: HotkeyManager.mediaVolumeDownID,
                                      keyCode: HotkeyManager.keyCodeVolumeDown)
            hotkeyManager.registerRaw(id: HotkeyManager.mediaMuteID,
                                      keyCode: HotkeyManager.keyCodeMute)
        }
        let started = hotkeyManager.start()
        log("全局快捷键: 注册 \(hotkeyManager.bindingCount) 个"
            + (hotkeyManager.mediaBindingCount > 0 ? " + 媒体键 \(hotkeyManager.mediaBindingCount) 个" : "")
            + "，监听\(started ? "已启动" : "启动失败")"
            + "（辅助功能权限：\(HotkeyManager.isTrusted ? "已授予" : "未授予")）")
    }

    private func handleHotkeyTrigger(_ id: String) {
        guard !isPresetBusy, !presetConfiguration.applicationIncomplete else { return }
        // 系统亮度调节键：固定调背光，立即反馈 + 串行化下发
        if id == HotkeyManager.mediaBrightnessUpID {
            adjustMediaBrightness(increase: true)
            return
        }
        if id == HotkeyManager.mediaBrightnessDownID {
            adjustMediaBrightness(increase: false)
            return
        }
        // 系统音量调节键：接管为显示器音量（仅当前音频输出匹配时）
        if id == HotkeyManager.mediaVolumeUpID {
            adjustMediaVolume(increase: true)
            return
        }
        if id == HotkeyManager.mediaVolumeDownID {
            adjustMediaVolume(increase: false)
            return
        }
        if id == HotkeyManager.mediaMuteID {
            toggleMediaMute()
            return
        }
        if id.hasPrefix("adjust:"), let idx = Int(id.dropFirst("adjust:".count)),
           idx >= 0, idx < adjustHotkeys.count {
            let rule = adjustHotkeys[idx]
            adjustHotkey(param: rule.param, direction: rule.direction, step: rule.step)
            return
        }
        switch id {
        case "picture_mode_cycle": cyclePictureMode()
        case "local_dimming_cycle": cycleLocalDimming()
        case "local_dimming_toggle_off": toggleLocalDimming()
        case "color_space_cycle": cycleColorSpace()
        case "color_temp_cycle": cycleColorTemp()
        case "response_time_cycle": cycleResponseTime()
        case "memc_cycle": cycleMemc()
        case "freesync_toggle": toggleFreesync()
        case "input_source_hdmi1": switchSourceHotkey(23)
        case "input_source_hdmi2": switchSourceHotkey(24)
        case "input_source_dp": switchSourceHotkey(29)
        case "input_source_usbc": switchSourceHotkey(30)
        case "sound_output_cycle": cycleSoundOutput()
        case "volume_mute_toggle": toggleMediaMuteExplicit(showHUD: true)
        default: break
        }
    }

    // MARK: - 循环切换（防抖 + 悬浮提示）
    //
    // 对应原版 _cycle_hotkey：连按时先算出下一个值、立刻更新 HUD 预览和界面，
    // 停手 450ms 后才真正下发。否则长按会把命令堆起来 ——
    // JNI 通道单次要 0.5~1 秒，堆几条之后要好几秒才追得上。

    private var cyclePending: [String: (value: Int, work: DispatchWorkItem)] = [:]

    /// 是否启用「松手后生效」的倒计时。
    /// 关掉之后每次按键立即下发 —— 更跟手，但连按会把 ADB 命令堆起来。
    @Published var hotkeyCountdownEnabled = UserDefaults.standard.object(forKey: "hotkey_countdown_enabled") as? Bool ?? true {
        didSet { UserDefaults.standard.set(hotkeyCountdownEnabled, forKey: "hotkey_countdown_enabled") }
    }

    /// 倒计时时长（秒）。HUD 的进度条就是这个时长，两边一起变。
    @Published var hotkeyCountdownSeconds = UserDefaults.standard.object(forKey: "hotkey_countdown_seconds") as? Double ?? 0.8 {
        didSet { UserDefaults.standard.set(hotkeyCountdownSeconds, forKey: "hotkey_countdown_seconds") }
    }

    /// 实际生效前等待多久。0 表示不等待。下限 0.1s 是为了避免设成 0 之后
    /// 退化成"每次按键都立即下发"，那和关掉倒计时没区别了。
    var effectiveHotkeyDelay: TimeInterval {
        hotkeyCountdownEnabled ? max(0.1, hotkeyCountdownSeconds) : 0
    }

    /// 循环切换的通用实现。
    ///
    /// **纯尾部防抖**：每次按键都重新开始一个完整的倒计时，走完才真正下发。
    /// 也就是说"松手后才生效"—— 连按时只有最后一次的值会落到显示器上。
    ///
    /// 曾经用过"前沿 + 尾部"（第一下立刻生效）：单按确实更跟手，但表现为
    /// "慢速按时倒计时根本不出现、连按时倒计时只剩几十毫秒一闪而过"，
    /// 反而让人以为功能坏了。现在统一成纯尾部，倒计时每次都完整走一遍。
    private func cycleStep(actionId: String,
                           label: String,
                           order: [Int],
                           valueKey: String,
                           nameFor: (Int) -> String,
                           apply: @escaping (Int) -> Void) {
        guard isConnected else { return log("未连接") }

        // 基准优先取「上一次连按的预览值」，这样快速连按能连续往前推进
        let base = cyclePending[actionId]?.value ?? intValue(valueKey, default: order[0])
        let index = order.firstIndex(of: base).map { ($0 + 1) % order.count } ?? 0
        let next = order[index]

        currentValues[valueKey] = String(next)
        scheduleStagedHotkey(
            groupKey: actionId,
            label: label,
            value: next,
            displayValue: nameFor(next),
            apply: apply
        )
    }

    private func scheduleStagedHotkey(groupKey: String,
                                      label: String,
                                      value: Int,
                                      displayValue: String,
                                      apply: @escaping (Int) -> Void) {
        let delay = effectiveHotkeyDelay
        cyclePending[groupKey]?.work.cancel()
        cyclePending[groupKey] = nil

        // 关掉倒计时：立即下发，HUD 也不显示进度条
        guard delay > 0 else {
            HUDWindow.shared.show(title: label, value: displayValue)
            apply(value)
            return
        }

        HUDWindow.shared.show(title: label, value: displayValue, countdown: delay)
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            self.cyclePending[groupKey] = nil
            apply(value)
            HUDWindow.shared.endCountdown()
        }
        cyclePending[groupKey] = (value, work)
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    private func cyclePictureMode() {
        guard isConnected else { return log("未连接") }
        let order = [14, 10, 9]
        let baseRaw = cyclePending["picture_mode_cycle"]?.value ?? selectedModeButtonValue
        let base = RegisterMap.primaryPictureMode(for: baseRaw) ?? baseRaw
        let index = order.firstIndex(of: base).map { ($0 + 1) % order.count } ?? 0
        let nextPrimary = order[index]
        let nextResolved = RegisterMap.resolveTargetPictureMode(nextPrimary, isHDR: currentSceneIsHDR)
        let label = RegisterMap.sceneNames[nextResolved] ?? RegisterMap.modeNames[nextPrimary] ?? "\(nextPrimary)"
        currentValues["picture_mode"] = String(nextResolved)
        currentValues.removeValue(forKey: "picture_preset_scenario")
        scheduleStagedHotkey(
            groupKey: "picture_mode_cycle",
            label: "画面模式",
            value: nextPrimary,
            displayValue: label
        ) { [weak self] v in
            self?.setMode(v)
        }
    }

    private func cycleLocalDimming() {
        let names = ["关", "低", "中", "高"]
        cycleStep(actionId: "local_dimming_cycle", label: "精密控光", order: [0, 1, 2, 3],
                  valueKey: "picture_local_dimming",
                  nameFor: { names[max(0, min(3, $0))] }) { [weak self] v in
            self?.setLocalDimming(v)
        }
    }

    private func toggleLocalDimming() {
        guard isConnected else { return log("未连接") }
        let names = ["关", "低", "中", "高"]
        let next = intValue("picture_local_dimming", default: 3) == 0 ? 3 : 0
        HUDWindow.shared.show(title: "精密控光", value: names[next])
        setLocalDimming(next)
    }

    private func cycleColorSpace() {
        let names: [Int: String] = [0: "自动", 3: "sRGB", 4: "Adobe RGB",
                                    5: "BT2020", 6: "DCI-P3", 7: "BT709"]
        cycleStep(actionId: "color_space_cycle", label: "色域", order: [0, 3, 6, 4, 5, 7],
                  valueKey: "tv_picture_advanced_video_color_space",
                  nameFor: { names[$0] ?? "\($0)" }) { [weak self] v in
            self?.setGamut(v)
        }
    }

    private func cycleColorTemp() {
        let names: [Int: String] = [0: "冷色", 1: "标准", 2: "暖色", 8: "原色", 3: "自定义"]
        cycleStep(actionId: "color_temp_cycle", label: "色温", order: [0, 1, 2, 8, 3],
                  valueKey: "picture_color_temperature",
                  nameFor: { names[$0] ?? "\($0)" }) { [weak self] v in
            self?.setColorTemp(v)
        }
    }

    private func cycleResponseTime() {
        let names: [Int: String] = [1: "普通", 2: "快速", 3: "高速"]
        cycleStep(actionId: "response_time_cycle", label: "响应时间", order: [1, 2, 3],
                  valueKey: "picture_response_time",
                  nameFor: { names[$0] ?? "\($0)" }) { [weak self] v in
            self?.setResponseTime(v)
        }
    }

    private func cycleMemc() {
        cycleStep(actionId: "memc_cycle", label: "运动补偿", order: [0, 1, 2, 3],
                  valueKey: MemcSupport.primarySettingKey,
                  nameFor: { MemcSupport.levelLabel($0) }) { [weak self] v in
            self?.setMemc(v)
        }
    }

    private func switchSourceHotkey(_ value: Int) {
        guard isConnected else { return log("未连接") }
        let name = RegisterMap.sourceNames[value] ?? "\(value)"
        currentValues["mitv.tvplayer.hdmi.last.source"] = String(value)
        activeSource = name
        scheduleStagedHotkey(
            groupKey: "input_source_direct",
            label: "信号源",
            value: value,
            displayValue: name
        ) { [weak self] v in
            self?.setSource(v)
        }
    }

    private func cycleSoundOutput() {
        cycleStep(actionId: "sound_output_cycle", label: "声音输出", order: [0, 8, 5],
                  valueKey: RegisterMap.soundOutputKey,
                  nameFor: { RegisterMap.soundOutputNames[$0] ?? "\($0)" }) { [weak self] v in
            self?.setSoundOutput(v)
        }
    }

    /// 各参数待下发的预览值 / 待执行任务（键都是 param）
    private var adjustPendingValues: [String: Int] = [:]
    private var adjustPendingWork: [String: DispatchWorkItem] = [:]

    /// 把值对齐到 `step` 的倍数：不在格点上时朝调整方向跳到最近的格点，
    /// 已经在格点上就正常加减一个 step。例：值 6、步长 10、调亮 → 10；再按 → 20。
    static func alignToStep(_ value: Int, step: Int, increasing: Bool) -> Int {
        guard step > 1 else { return value + (increasing ? step : -step) }
        if value % step == 0 { return value + (increasing ? step : -step) }
        return increasing ? ((value / step) + 1) * step : (value / step) * step
    }

    private func adjustHotkey(param: String, direction: String, step: Int) {
        let delta = direction == "decrease" ? -step : step
        applyAdjustment(param: param, delta: delta, absolute: nil)
    }

    /// 菜单栏图标滚轮：每格按 5% 调整背光，复用快捷键的延迟提交、预览对齐和 HUD 倒计时。
    func adjustBacklightByWheel(steps: Int) {
        guard steps != 0 else { return }
        let direction = steps > 0 ? "increase" : "decrease"
        for _ in 0..<abs(steps) {
            adjustHotkey(param: "backlight", direction: direction, step: Self.backlightWheelStep)
        }
    }

    private static let backlightWheelStep = 5

    // MARK: - 亮度调节键（立即反馈 + 停手后一次下发）

    /// 亮度预览值：连按/长按时拿它当基准，必须「粘住」——中途去读设备回读值
    /// 会拿到 refreshPq 后偶发跳变的 JNI 值，导致亮度来回跳。
    /// 内部可见：预设应用在 AppState+Presets 里要清它。
    var mediaBrightnessPreview: Int?
    /// 最近一次真正下发到硬件的背光值；渐变以它为起点，连按时从设备真实位置平滑推进，
    /// 不会因为「预览已加到 60、硬件还停在 50」而在起点先跳一大步。
    var mediaBrightnessHardware: Int?
    /// 待下发的收尾任务（尾部去抖）
    private var mediaBrightnessCommit: DispatchWorkItem?
    /// 是否有一次下发正在跑（设备队列里跑渐变 + 等完成信号，约 0.4s）
    private var mediaBrightnessCommitInFlight = false
    private var mediaBrightnessCommitGeneration = MediaCommitGeneration()
    private var didLogMissingBrightnessTarget = false
    /// Daemon 快速跟随：同一时间最多一个 JNI 写在途，新按键只覆盖最新目标。
    private var mediaBrightnessFastInFlight = false
    /// 每次按键自增，用来让已经排队的旧 settings 落盘失效。
    private var mediaBrightnessFastGeneration = 0
    /// 外部写入（滑块/菜单/预设）的代际；快速路径完成时用它判断自己是否已被接管。
    /// 内部可见：预设应用在 AppState+Presets 里也要推进它。
    var mediaBrightnessExternalWriteEpoch = 0
    /// 停手后把最终值写回 settings 的收尾任务。
    private var mediaBrightnessIdleWork: DispatchWorkItem?

    /// 收尾提交延迟：一段连按结束后多久补上最终值。首次按下是立即下发的，
    /// 这个延迟只决定「连按过程中的中间值什么时候被合并掉」。
    private let mediaBrightnessCommitDelay: TimeInterval = 0.12
    /// Daemon 模式下停手后多久落 settings。JNI 已经实时生效，
    /// settings 只是持久化/给 ContentObserver 对齐，不需要挡在按键路径上。
    private let mediaBrightnessIdleDelay: TimeInterval = 0.4

    private func adjustMediaBrightness(increase: Bool) {
        guard !isPresetBusy, !presetConfiguration.applicationIncomplete else { return }
        guard isConnected else { return log("未连接") }
        // 焦点不在目标显示器上时不处理（Hook 对 144/145 已经放过事件，这里再兜一层）
        guard shouldHandleMediaBrightnessForFocus() else { return }

        let current = mediaBrightnessPreview ?? intValue("picture_backlight", default: 50)
        // 首次按键时记住真实起点，后面的渐变不要拿刚更新过的目标值当 from。
        if mediaBrightnessHardware == nil { mediaBrightnessHardware = current }
        let next: Int
        if mediaBrightnessNativeOSD {
            // 系统 OSD 固定 16 格，按用户步长（如 10）会出现「一格 / 两格」乱跳，
            // 所以开原生 OSD 时固定每按一次移动一格。
            let chiclets = NativeOSD.chicletCount
            let chiclet = Int((Double(current) / 100 * Double(chiclets)).rounded())
            let target = min(max(chiclet + (increase ? 1 : -1), 0), chiclets)
            next = clamp(Int((Double(target) / Double(chiclets) * 100).rounded()), 1, 100)
        } else {
            let step = max(1, mediaBrightnessStep)
            next = clamp(AppState.alignToStep(current, step: step, increasing: increase), 1, 100)
        }
        mediaBrightnessPreview = next
        currentValues["picture_backlight"] = String(next)

        // 视觉反馈立刻跟上手（OSD/HUD 显示到目标值）
        if mediaBrightnessNativeOSD, NativeOSD.shared.showBrightness(value: next) {
            // 原生 OSD 自带淡出，不需要收尾
        } else {
            HUDWindow.shared.show(title: "背光", value: "\(next)")
        }

        // Daemon 模式下 JNI 写入已经是毫秒级，可以按原生逻辑跟随按键：
        // 每次按键只更新预览/OSD，JNI 用「最新值覆盖」方式追，settings 停手后再落。
        if adb.isDaemonChannelReady {
            mediaBrightnessCommit?.cancel()
            mediaBrightnessCommit = nil
            mediaBrightnessFastGeneration &+= 1
            let generation = mediaBrightnessFastGeneration
            mediaBrightnessIdleWork?.cancel()
            mediaBrightnessIdleWork = nil
            pumpMediaBrightnessFast()
            scheduleMediaBrightnessIdlePersistence(generation: generation)
            return
        }

        mediaBrightnessIdleWork?.cancel()
        mediaBrightnessIdleWork = nil
        // 首次按下立即下发：按键即响应，不等去抖。
        // 之后连按只更新预览，由收尾任务在「当前下发完成」后再补一次最终值，
        // 既不会堆积好几条渐变，也不会把第一次的响应拖到停手之后。
        if !mediaBrightnessCommitInFlight, mediaBrightnessCommit == nil {
            commitMediaBrightness()
        }
        scheduleMediaBrightnessTrailing()
    }

    /// 安排收尾提交：`mediaBrightnessCommitDelay` 内没有新按键才补；
    /// 若那时还有下发在跑，就顺延到它结束，避免和进行中的渐变抢设备队列。
    private func scheduleMediaBrightnessTrailing() {
        mediaBrightnessCommit?.cancel()
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            if self.mediaBrightnessCommitInFlight {
                self.scheduleMediaBrightnessTrailing()
                return
            }
            self.mediaBrightnessCommit = nil
            self.commitMediaBrightness()
        }
        mediaBrightnessCommit = work
        DispatchQueue.main.asyncAfter(deadline: .now() + mediaBrightnessCommitDelay, execute: work)
    }

    /// 把当前预览值下发到显示器（渐变）。目标值和已下发值相同时跳过，避免空跑一次。
    private func commitMediaBrightness() {
        guard !isPresetBusy, !presetConfiguration.applicationIncomplete, isConnected else { return }
        guard let value = mediaBrightnessPreview, mediaBrightnessHardware != value else { return }
        // 从「已下发到硬件的值」出发做渐变；首次没有记录时以设备当前值为起点。
        let from = mediaBrightnessHardware ?? intValue("picture_backlight", default: value)
        let commitGeneration = mediaBrightnessCommitGeneration.begin()
        mediaBrightnessCommitInFlight = true
        setPictureSlider(title: "背光", value: value, jniKey: "g_disp__disp_back_light",
                         settingsKeys: ["picture_backlight", "xiaomi_picture_backlight"],
                         syncItem: "backlight", jniRampFrom: from) { [weak self] in
            guard let self else { return }
            guard self.mediaBrightnessCommitGeneration.isCurrent(commitGeneration) else { return }
            self.mediaBrightnessCommitInFlight = false
            // 如果切换到 Daemon 模式时还有旧提交在跑，等它结束后立即接上快速路径。
            if self.adb.isDaemonChannelReady {
                self.pumpMediaBrightnessFast()
            }
        }
    }

    /// Daemon 模式下的原生跟随：只写 JNI，不把 settings 放进按键关键路径。
    /// 同一时间最多一个写在途；新按键只更新预览，完成后自动追最新值。
    /// 单格 6–7% 的跳变拆成 1% 微步（约 40–48ms），减少高亮区背光跳变。
    private func pumpMediaBrightnessFast() {
        guard adb.isDaemonChannelReady,
              !mediaBrightnessFastInFlight,
              !mediaBrightnessCommitInFlight,
              isConnected,
              !isPresetBusy,
              !presetConfiguration.applicationIncomplete,
              let target = mediaBrightnessPreview else { return }
        let from = mediaBrightnessHardware ?? target
        guard from != target else { return }

        let plan = BrightnessRampPlanner.plan(from: from, to: target)
        let request = connectionIntent.generation
        let identity = adb.ip
        let writeEpoch = mediaBrightnessExternalWriteEpoch
        mediaBrightnessFastInFlight = true

        deviceQueue.async {
            let current = DispatchQueue.main.sync {
                self.isConnected
                    && self.connectionIntent.isCurrent(request)
                    && self.adb.ip == identity
                    && !self.isPresetBusy
                    && !self.presetConfiguration.applicationIncomplete
            }
            if current {
                self.adb.transaction {
                    if plan.useRamp {
                        self.adb.jniRamp(key: "g_disp__disp_back_light", from: from, to: target,
                                         settingsKeys: [], stepMs: plan.stepMs, step: plan.step)
                    } else {
                        self.adb.jniSet(key: "g_disp__disp_back_light", value: String(target))
                    }
                }
            }
            DispatchQueue.main.async {
                // 滑块/菜单/预设已经接管时，旧 target 不能覆盖新的硬件基准，
                // 也不能再从旧起点 pump 一次（否则会先掉回旧值再升上去）。
                guard self.mediaBrightnessExternalWriteEpoch == writeEpoch else { return }
                self.mediaBrightnessFastInFlight = false
                guard current,
                      self.isConnected,
                      self.connectionIntent.isCurrent(request),
                      self.adb.ip == identity else { return }
                self.mediaBrightnessHardware = target
                if self.mediaBrightnessPreview != self.mediaBrightnessHardware {
                    self.pumpMediaBrightnessFast()
                }
            }
        }
    }

    /// 停手后只落一次 settings；期间又有按键就取消重排。
    private func scheduleMediaBrightnessIdlePersistence(generation: Int) {
        mediaBrightnessIdleWork?.cancel()
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            guard self.mediaBrightnessFastGeneration == generation else { return }
            if self.mediaBrightnessFastInFlight || self.mediaBrightnessCommitInFlight {
                self.scheduleMediaBrightnessIdlePersistence(generation: generation)
                return
            }
            self.mediaBrightnessIdleWork = nil
            self.persistMediaBrightnessSettings(generation: generation)
        }
        mediaBrightnessIdleWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + mediaBrightnessIdleDelay, execute: work)
    }

    /// 把最终背光值同步回 settings。JNI 已经是目标值，这一步只负责持久化，
    /// 同时复用 `runPictureChange` 的预设自动保存/延迟回读语义。
    private func persistMediaBrightnessSettings(generation: Int) {
        guard let value = mediaBrightnessPreview else { return }
        runPictureChange { [weak self] in
            guard let self else { return }
            let stillCurrent = DispatchQueue.main.sync {
                self.mediaBrightnessFastGeneration == generation
                    && self.mediaBrightnessPreview == value
            }
            guard stillCurrent else { return }
            self.adb.settingsPutBatch([
                ("picture_backlight", String(value)),
                ("xiaomi_picture_backlight", String(value))
            ])
            // 快速跟随期间可能有页面刷新读到中间值；停手落盘后把 UI 也钉回最终值。
            DispatchQueue.main.async {
                guard self.mediaBrightnessFastGeneration == generation else { return }
                self.currentValues["picture_backlight"] = String(value)
                self.currentValues["xiaomi_picture_backlight"] = String(value)
            }
        }
    }

    // MARK: - 音量调节键（绝对设置 + 停手后一次下发）

    /// 音量预览值：连按/长按时拿它当基准；设备回读只在空闲时刷新，
    /// 不会因为中间某次回读跳变把音量带回旧值。
    var mediaVolumePreview: Int?
    /// 最近一次真正下发到设备的音量
    var mediaVolumeHardware: Int?
    /// 设备当前是否静音（nil = 未知）
    @Published var mediaVolumeMuted: Bool?
    /// 连按期间出现过「静音状态下按音量键」，收尾时需要先解除静音
    private var mediaVolumeNeedsUnmute = false
    /// 待下发的收尾任务（尾部去抖）
    private var mediaVolumeCommit: DispatchWorkItem?
    /// 是否有一次下发正在跑
    private var mediaVolumeCommitInFlight = false
    /// 外部写入（滑块/菜单）的代际；按键提交完成时用它判断自己是否已被接管。
    private var mediaVolumeExternalWriteEpoch = 0
    private var mediaVolumeReadGeneration: UInt64 = 0
    /// 是否正在进行未知静音状态的首次探测切换
    private var mediaMuteToggleInFlight = false
    private var mediaMuteQueryGeneration: UInt64 = 0
    /// 回退通道只提示一次，避免连按刷屏
    private var mediaVolumeFallbackLogged = false

    /// 收尾提交延迟：首次按下立即下发，这个延迟只决定连按中间值何时被合并。
    private let mediaVolumeCommitDelay: TimeInterval = 0.12

    /// 默认音频输出是否就是目标显示器 —— 音量键接管门。
    /// 读不到输出设备时返回 false：宁可交给系统，也不要吞掉按键却没反应。
    func shouldHandleNativeVolume() -> Bool {
        guard mediaVolumeKeysEnabled, isConnected else { return false }
        guard mediaVolumeOutputGateEnabled else { return true }
        return AudioOutputMonitor.defaultOutputMatches(configuredName: mediaVolumeOutputName)
    }

    /// 空闲时回读一次音量/静音状态（连接后 + 每 5 秒）。
    /// 连按/待下发期间跳过，避免把预览基准带偏。
    func refreshMediaVolumeState() {
        guard isConnected else { return }
        guard !mediaVolumeCommitInFlight, mediaVolumeCommit == nil else { return }
        guard mediaVolumePreview == nil || mediaVolumePreview == mediaVolumeHardware else { return }
        let request = connectionIntent.generation
        let identity = adb.ip
        let client = adb
        let readGeneration = mediaVolumeReadGeneration
        runBackground {
            var volume: Int?
            var muted: Bool?
            if client.isDaemonMode,
               let q = try? client.daemonQuery(flags: ["volume", "muted"]) {
                if let rv = q.flags["volume"], let v = Int(rv), (0...100).contains(v) { volume = v }
                if let rm = q.flags["muted"] { muted = (rm == "1" || rm.lowercased() == "true") }
            }
            if volume == nil { volume = client.mediaVolume() }
            if muted == nil { muted = client.mediaMuted() }
            DispatchQueue.main.async {
                guard self.isConnected,
                      self.connectionIntent.isCurrent(request),
                      self.adb.ip == identity,
                      self.mediaVolumeReadGeneration == readGeneration,
                      !self.mediaVolumeCommitInFlight,
                      self.mediaVolumeCommit == nil else { return }
                if let volume {
                    self.mediaVolumePreview = volume
                    self.mediaVolumeHardware = volume
                    self.currentValues["volume_music_speaker"] = String(volume)
                }
                if let muted { self.mediaVolumeMuted = muted }
            }
        }
    }

    private struct MediaKeyDecision {
        let allowed: Bool
        let reason: String
        let detail: String

        var rawValue: String {
            "reason=\(reason) \(detail)"
        }
    }

    private func mediaKeyDecision(for keyType: Int32) -> MediaKeyDecision {
        guard isConnected else {
            return MediaKeyDecision(allowed: false, reason: "disconnected", detail: "connection=\(connectionStatus)")
        }
        if isPresetBusy {
            return MediaKeyDecision(allowed: false, reason: "preset-busy", detail: "operation=\(presetOperationText)")
        }
        if presetConfiguration.applicationIncomplete {
            return MediaKeyDecision(allowed: false, reason: "preset-incomplete", detail: "preset=\(activePresetName)")
        }
        if HotkeyManager.isBrightnessKeyType(keyType) {
            let allowed = shouldHandleMediaBrightnessForFocus()
            let detail = allowed
                ? "channel=brightness"
                : "focus=\(focusedDisplayID() ?? 0) target=\(targetMonitorDisplayID ?? 0)"
            return MediaKeyDecision(allowed: allowed,
                                    reason: allowed ? "allowed" : "brightness-focus",
                                    detail: detail)
        }
        if HotkeyManager.isVolumeKeyType(keyType) {
            guard mediaVolumeKeysEnabled else {
                return MediaKeyDecision(allowed: false, reason: "volume-disabled", detail: "keys=false")
            }
            guard mediaVolumeOutputGateEnabled else {
                return MediaKeyDecision(allowed: true, reason: "allowed", detail: "channel=volume gate=off")
            }
            let allowed = shouldHandleNativeVolume()
            return MediaKeyDecision(
                allowed: allowed,
                reason: allowed ? "allowed" : "audio-output-mismatch",
                detail: "configured=\"\(mediaVolumeOutputName)\" \(AudioOutputMonitor.diagnosticStatus)")
        }
        return MediaKeyDecision(allowed: false, reason: "unhandled-key-type", detail: "keyType=\(keyType)")
    }

    private var lastMediaKeyDecisionSignature = ""
    private var lastMediaKeyDecisionAt = Date.distantPast
    private var lastKeyEventLogAt = Date.distantPast

    private func logMediaKeyDecision(keyType: Int32, decision: MediaKeyDecision) {
        guard hotkeyDebugEnabled else { return }
        let signature = "\(keyType):\(decision.rawValue)"
        let now = Date()
        if signature == lastMediaKeyDecisionSignature,
           now.timeIntervalSince(lastMediaKeyDecisionAt) < 1.0 {
            return
        }
        lastMediaKeyDecisionSignature = signature
        lastMediaKeyDecisionAt = now
        log("媒体键诊断: 类型 \(keyType) \(decision.allowed ? "允许接管" : "交回系统")"
            + " · reason=\(decision.reason) \(decision.detail)"
            + " · \(hotkeyManager.diagnosticStatus)")
        guard HotkeyManager.isVolumeKeyType(keyType) else { return }
        let configuredName = mediaVolumeOutputName
        DispatchQueue.global(qos: .utility).async { [weak self] in
            let live = AudioOutputMonitor.defaultOutputDeviceName() ?? "nil"
            DispatchQueue.main.async {
                guard let self, self.hotkeyDebugEnabled else { return }
                self.log("媒体键诊断: 音频实时输出 configured=\"\(configuredName)\" live=\"\(live)\"")
            }
        }
    }

    private func logMediaKeyEnvironment(_ reason: String) {
        guard hotkeyDebugEnabled else { return }
        let live = AudioOutputMonitor.defaultOutputDeviceName() ?? "nil"
        log("媒体键环境: \(reason) · \(hotkeyManager.diagnosticStatus)"
            + " · \(AudioOutputMonitor.diagnosticStatus) live=\"\(live)\""
            + " · connected=\(isConnected) daemonReady=\(adb.isDaemonChannelReady)")
    }

    private func runMediaControlHealthCheck(reason: String) {
        guard hotkeyDebugEnabled, isConnected else { return }
        let request = connectionIntent.generation
        let identity = adb.ip
        let client = adb
        runBackground {
            var backlight: String?
            var volume: Int?
            if client.isDaemonMode,
               let query = try? client.daemonQuery(
                settingsKeys: ["picture_backlight"],
                jniKeys: ["g_disp__disp_back_light"],
                flags: ["volume"]
               ) {
                backlight = query.jni["g_disp__disp_back_light"].map(String.init)
                if backlight == nil { backlight = query.settings["picture_backlight"] }
                if let raw = query.flags["volume"], let value = Int(raw), (0...100).contains(value) {
                    volume = value
                }
            } else {
                let values = client.settingsGetBatch(["picture_backlight"])
                backlight = values["picture_backlight"]
                if let hardware = client.jniBatchGet(keys: ["g_disp__disp_back_light"])["g_disp__disp_back_light"] {
                    backlight = hardware
                }
                volume = client.mediaVolume()
            }
            if volume == nil { volume = client.mediaVolume() }
            let backlightValue = backlight ?? "nil"
            let volumeValue = volume.map(String.init) ?? "nil"
            DispatchQueue.main.async {
                guard self.connectionIntent.isCurrent(request), self.adb.ip == identity else { return }
                self.log("控制通道诊断: \(reason) · backlight=\(backlightValue) volume=\(volumeValue)")
            }
        }
    }

    private func adjustMediaVolume(increase: Bool) {
        guard isConnected else { return log("未连接") }
        guard shouldHandleNativeVolume() else { return }

        let base = mediaVolumePreview ?? mediaVolumeHardware ?? 50
        let next: Int
        if mediaVolumeNativeOSD {
            // 系统 OSD 固定 16 格；开原生 OSD 时每按一次移动一格（和系统音量键一致）
            let chiclets = NativeOSD.chicletCount
            let chiclet = Int((Double(base) / 100 * Double(chiclets)).rounded())
            let target = min(max(chiclet + (increase ? 1 : -1), 0), chiclets)
            next = clamp(Int((Double(target) / Double(chiclets) * 100).rounded()), 0, 100)
        } else {
            let step = max(1, mediaVolumeStep)
            next = clamp(AppState.alignToStep(base, step: step, increasing: increase), 0, 100)
        }

        // 静音时按音量键先解除静音（和 macOS/Android 原生行为一致）
        if mediaVolumeMuted == true { mediaVolumeNeedsUnmute = true }
        mediaVolumePreview = next
        mediaVolumeMuted = false
        currentValues["volume_music_speaker"] = String(next)

        if mediaVolumeNativeOSD, NativeOSD.shared.showVolume(value: next) {
            // 原生 OSD 自带淡出，不需要收尾
        } else {
            HUDWindow.shared.show(title: "音量", value: "\(next)")
        }

        // 首次按下立即下发；之后连按只更新预览，由收尾任务合并成最后一次
        if !mediaVolumeCommitInFlight, mediaVolumeCommit == nil {
            commitMediaVolume()
        }
        scheduleMediaVolumeTrailing()
    }

    /// 安排收尾提交；若那时还有下发在跑，就顺延到它结束。
    private func scheduleMediaVolumeTrailing() {
        mediaVolumeCommit?.cancel()
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            if self.mediaVolumeCommitInFlight {
                self.scheduleMediaVolumeTrailing()
                return
            }
            self.mediaVolumeCommit = nil
            self.commitMediaVolume()
        }
        mediaVolumeCommit = work
        DispatchQueue.main.asyncAfter(deadline: .now() + mediaVolumeCommitDelay, execute: work)
    }

    /// 把当前预览值绝对写到设备。目标值和已下发值相同时跳过，避免空跑一次。
    private func commitMediaVolume() {
        guard isConnected, let value = mediaVolumePreview else { return }
        let unmute = mediaVolumeNeedsUnmute
        guard mediaVolumeHardware != value || unmute else { return }
        let request = connectionIntent.generation
        let identity = adb.ip
        let writeEpoch = mediaVolumeExternalWriteEpoch
        mediaVolumeReadGeneration &+= 1
        mediaVolumeNeedsUnmute = false
        mediaVolumeCommitInFlight = true
        let showUI = showVolumeOSD
        runBackground {
            let usedBinder = self.adb.setMediaVolume(value, unmuteFirst: unmute, showUI: showUI)
            DispatchQueue.main.async {
                guard self.isConnected,
                      self.connectionIntent.isCurrent(request),
                      self.adb.ip == identity,
                      self.mediaVolumeExternalWriteEpoch == writeEpoch else { return }
                self.mediaVolumeCommitInFlight = false
                self.mediaVolumeHardware = value
                if !usedBinder, !self.mediaVolumeFallbackLogged {
                    self.mediaVolumeFallbackLogged = true
                    self.log("音量键: AudioService binder 不可用，已回退 input keyevent")
                }
            }
        }
    }

    /// UI 滑块 / 自定义快捷键 / 菜单栏直接设置显示器音量（0~100）。
    func setMediaVolumeValue(_ value: Int, unmuteIfNeeded: Bool = true) {
        guard isConnected else { return log("未连接") }
        let request = connectionIntent.generation
        let identity = adb.ip
        let target = clamp(value, 0, 100)
        let shouldUnmute = unmuteIfNeeded && mediaVolumeMuted == true
        if shouldUnmute { mediaVolumeMuted = false }
        // 滑块/菜单是权威写入：取消按键尾部提交，并让在途按键提交完成时不要回写旧值。
        mediaVolumeExternalWriteEpoch &+= 1
        mediaVolumeReadGeneration &+= 1
        mediaMuteQueryGeneration &+= 1
        mediaVolumeCommit?.cancel()
        mediaVolumeCommit = nil
        mediaVolumeCommitInFlight = false
        mediaVolumeNeedsUnmute = false
        mediaVolumePreview = target
        mediaVolumeHardware = target
        currentValues["volume_music_speaker"] = String(target)
        let showUI = showVolumeOSD
        runBackground {
            let usedBinder = self.adb.setMediaVolume(target, unmuteFirst: shouldUnmute, showUI: showUI)
            DispatchQueue.main.async {
                guard self.isConnected,
                      self.connectionIntent.isCurrent(request),
                      self.adb.ip == identity else { return }
                self.log("音量: \(target)")
                if !usedBinder, !self.mediaVolumeFallbackLogged {
                    self.mediaVolumeFallbackLogged = true
                    self.log("音量控制: AudioService binder 不可用，已回退 input keyevent")
                }
            }
        }
    }

    /// UI 静音按钮 / 自定义快捷键直接切换静音，不经过 Mac 音频输出门控。
    func toggleMediaMuteExplicit(showHUD: Bool = true) {
        guard isConnected else { return log("未连接") }
        resolveAndToggleMediaMute(showHUD: showHUD, allowNativeOSD: false)
    }

    private func toggleMediaMute() {
        guard isConnected else { return log("未连接") }
        guard shouldHandleNativeVolume() else { return }
        resolveAndToggleMediaMute(showHUD: true, allowNativeOSD: true)
    }

    private func resolveAndToggleMediaMute(showHUD: Bool, allowNativeOSD: Bool) {
        if let known = mediaVolumeMuted {
            applyMediaMute(!known, showHUD: showHUD, allowNativeOSD: allowNativeOSD)
        } else {
            guard !mediaMuteToggleInFlight else { return }
            mediaMuteToggleInFlight = true
            let request = connectionIntent.generation
            let identity = adb.ip
            let client = adb
            mediaMuteQueryGeneration &+= 1
            let queryGeneration = mediaMuteQueryGeneration
            // 状态未知（刚连接/被外部改过）：先回读再切换
            runBackground {
                let current = client.mediaMuted() ?? false
                DispatchQueue.main.async {
                    guard self.isConnected,
                          self.connectionIntent.isCurrent(request),
                          self.adb.ip == identity,
                          self.mediaMuteQueryGeneration == queryGeneration else { return }
                    self.mediaMuteToggleInFlight = false
                    self.applyMediaMute(!current, showHUD: showHUD, allowNativeOSD: allowNativeOSD)
                }
            }
        }
    }

    private func applyMediaMute(_ muted: Bool, showHUD: Bool = true, allowNativeOSD: Bool = true) {
        let request = connectionIntent.generation
        let identity = adb.ip
        mediaMuteQueryGeneration &+= 1
        mediaMuteToggleInFlight = false
        mediaVolumeMuted = muted
        // 更新的静音动作覆盖掉「按键先解除静音」的意图，避免收尾提交把它又打开
        mediaVolumeNeedsUnmute = false
        if showHUD {
            if allowNativeOSD, mediaVolumeNativeOSD, NativeOSD.shared.showMute() {
                // 原生静音 OSD
            } else {
                HUDWindow.shared.show(title: "静音", value: muted ? "开" : "关")
            }
        }
        let showUI = showVolumeOSD
        runBackground {
            let usedBinder = self.adb.setMediaMuted(muted, showUI: showUI)
            DispatchQueue.main.async {
                guard self.isConnected,
                      self.connectionIntent.isCurrent(request),
                      self.adb.ip == identity else { return }
                self.log("静音: \(muted ? "开" : "关")")
                if !usedBinder, !self.mediaVolumeFallbackLogged {
                    self.mediaVolumeFallbackLogged = true
                    self.log("静音键: AudioService binder 不可用，已回退 input keyevent")
                }
            }
        }
    }

    // MARK: - 多屏焦点判断

    /// 目标显示器的 displayID（按系统名称匹配）
    private var targetMonitorDisplayID: CGDirectDisplayID? {
        let name = mediaBrightnessDisplayName.trimmingCharacters(in: .whitespaces)
        guard !name.isEmpty else { return nil }
        for screen in NSScreen.screens {
            guard screen.localizedName.localizedCaseInsensitiveContains(name),
                  let number = screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber
            else { continue }
            return CGDirectDisplayID(number.uint32Value)
        }
        return nil
    }

    /// 鼠标所在的显示器。多屏时用它当「焦点」判据 —— 比取最前面的窗口更直观。
    private func focusedDisplayID() -> CGDirectDisplayID? {
        let mouse = NSEvent.mouseLocation
        if let screen = NSScreen.screens.first(where: { NSMouseInRect(mouse, $0.frame, false) }),
           let number = screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber {
            return CGDirectDisplayID(number.uint32Value)
        }
        return NSScreen.main.flatMap { screen in
            (screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber)
                .map { CGDirectDisplayID($0.uint32Value) }
        }
    }

    /// 多屏焦点门：配置了目标名时，只有目标屏存在且鼠标位于其上才拦截亮度键。
    func shouldHandleMediaBrightnessForFocus() -> Bool {
        let configuredName = mediaBrightnessDisplayName.trimmingCharacters(in: .whitespaces)
        let target = targetMonitorDisplayID
        if mediaBrightnessFocusOnly, !configuredName.isEmpty, target == nil {
            if !didLogMissingBrightnessTarget {
                didLogMissingBrightnessTarget = true
                log("亮度焦点门: 未找到目标显示器 \"\(configuredName)\"，亮度键已交回系统")
            }
        } else {
            didLogMissingBrightnessTarget = false
        }
        return AppState.shouldHandleBrightnessFocus(
            focusOnly: mediaBrightnessFocusOnly,
            configuredName: configuredName,
            targetDisplayID: target,
            focusedDisplayID: focusedDisplayID()
        )
    }

    static func shouldHandleBrightnessFocus(focusOnly: Bool,
                                            configuredName: String,
                                            targetDisplayID: CGDirectDisplayID?,
                                            focusedDisplayID: CGDirectDisplayID?) -> Bool {
        guard focusOnly else { return true }
        guard !configuredName.trimmingCharacters(in: .whitespaces).isEmpty else { return true }
        guard let targetDisplayID else { return false }
        return focusedDisplayID == targetDisplayID
    }

    /// 菜单栏面板里的滑块松手：直接设到指定值（而不是加减一个步长）。
    func setMenuBarItem(_ id: String, to value: Int) {
        applyAdjustment(param: id, delta: 0, absolute: value)
    }

    /// 调整可调参数的统一入口。`absolute` 非空时直接采用该值，否则按 `delta` 加减。
    private func applyAdjustment(param: String, delta: Int, absolute: Int?) {
        guard !isPresetBusy, !presetConfiguration.applicationIncomplete else { return }
        guard isConnected else { return log("未连接") }

        /// 暂存一次调整。与 cycleStep 一致：纯尾部，每次改动都重新开始完整倒计时，
        /// 停手后才下发。连续调整时基准取上一次的预览值，所以能连续推进而不是卡住。
        func stage(_ key: String, _ label: String, range: ClosedRange<Int>,
                   fallback: Int, alignToStep: Bool = false, apply: @escaping (Int) -> Void) {
            let base: Int
            if let absolute {
                base = absolute
            } else if alignToStep {
                // 首次调整先对齐到步长的倍数，避免出现 6 → 16 这种「半格」起始值
                let current = adjustPendingValues[param] ?? intValue(key, default: fallback)
                base = AppState.alignToStep(current, step: abs(delta), increasing: delta > 0)
            } else {
                base = (adjustPendingValues[param] ?? intValue(key, default: fallback)) + delta
            }
            let next = clamp(base, range.lowerBound, range.upperBound)
            adjustPendingValues[param] = next
            currentValues[key] = String(next)

            let delay = effectiveHotkeyDelay
            adjustPendingWork[param]?.cancel()
            adjustPendingWork[param] = nil

            guard delay > 0 else {
                HUDWindow.shared.show(title: label, value: "\(next)")
                adjustPendingValues[param] = nil
                apply(next)
                return
            }

            HUDWindow.shared.show(title: label, value: "\(next)", countdown: delay)
            let work = DispatchWorkItem { [weak self] in
                guard let self else { return }
                self.adjustPendingWork[param] = nil
                self.adjustPendingValues[param] = nil
                apply(next)
                HUDWindow.shared.endCountdown()
            }
            adjustPendingWork[param] = work
            DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
        }

        switch param {
        case "backlight":
            stage("picture_backlight", "背光", range: 1...100, fallback: 50, alignToStep: true) { [weak self] v in
                self?.setPictureSlider(title: "背光", value: v, jniKey: "g_disp__disp_back_light",
                                       settingsKeys: ["picture_backlight", "xiaomi_picture_backlight"],
                                       syncItem: "backlight")
            }
        case "black_level":
            stage("picture_brightness", "黑色级别", range: 0...100, fallback: 50) { [weak self] v in
                self?.setPictureSlider(title: "黑色级别", value: v, jniKey: nil,
                                       settingsKeys: ["picture_brightness"], syncItem: "black_level")
            }
        // 黑色级别/对比度/饱和度/色调/锐度 在原版里都只写 settings，没有 JNI 键
        case "contrast":
            stage("picture_contrast", "对比度", range: 0...100, fallback: 50) { [weak self] v in
                self?.setPictureSlider(title: "对比度", value: v, jniKey: nil,
                                       settingsKeys: ["picture_contrast"], syncItem: "contrast")
            }
        case "saturation":
            stage("picture_saturation", "饱和度", range: 0...100, fallback: 50) { [weak self] v in
                self?.setPictureSlider(title: "饱和度", value: v, jniKey: nil,
                                       settingsKeys: ["picture_saturation"], syncItem: "saturation")
            }
        case "hue":
            stage("picture_hue", "色调", range: 0...100, fallback: 50) { [weak self] v in
                self?.setPictureSlider(title: "色调", value: v, jniKey: nil,
                                       settingsKeys: ["picture_hue"], syncItem: "hue")
            }
        case "sharpness":
            stage("picture_sharpness", "锐度", range: 0...100, fallback: 50) { [weak self] v in
                self?.setPictureSlider(title: "锐度", value: v, jniKey: nil,
                                       settingsKeys: ["picture_sharpness"], syncItem: "sharpness")
            }
        case "red_gain":
            stage("picture_red_gain", "红色增益", range: 524...1524, fallback: 1024) { [weak self] v in
                self?.setColorGain(title: "红色增益", settingsKey: "picture_red_gain",
                                   jniKey: "g_video__clr_gain_r", value: v)
            }
        case "green_gain":
            stage("picture_green_gain", "绿色增益", range: 524...1524, fallback: 1024) { [weak self] v in
                self?.setColorGain(title: "绿色增益", settingsKey: "picture_green_gain",
                                   jniKey: "g_video__clr_gain_g", value: v)
            }
        case "blue_gain":
            stage("picture_blue_gain", "蓝色增益", range: 524...1524, fallback: 1024) { [weak self] v in
                self?.setColorGain(title: "蓝色增益", settingsKey: "picture_blue_gain",
                                   jniKey: "g_video__clr_gain_b", value: v)
            }
        case "atmosphere_illumination":
            // 这一项的 settings 存的是原始挡位（0~14），界面显示 +1（1~15）
            let baseUI = adjustPendingValues[param]
                ?? (intValue("atmosphere_light_illumination", default: 9) + 1)
            let nextUI = clamp(baseUI + delta, 1, 15)
            adjustPendingValues[param] = nextUI
            currentValues["atmosphere_light_illumination"] = String(nextUI - 1)

            let delay = effectiveHotkeyDelay
            adjustPendingWork[param]?.cancel()
            adjustPendingWork[param] = nil

            guard delay > 0 else {
                HUDWindow.shared.show(title: "屏幕灯亮度", value: "\(nextUI)")
                adjustPendingValues[param] = nil
                setLightIllumination(nextUI)
                return
            }

            HUDWindow.shared.show(title: "屏幕灯亮度", value: "\(nextUI)", countdown: delay)
            let work = DispatchWorkItem { [weak self] in
                guard let self else { return }
                self.adjustPendingWork[param] = nil
                self.adjustPendingValues[param] = nil
                self.setLightIllumination(nextUI)
                HUDWindow.shared.endCountdown()
            }
            adjustPendingWork[param] = work
            DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
        case "volume":
            stage("volume_music_speaker", "音量", range: 0...100, fallback: mediaVolumeHardware ?? 15) { [weak self] v in
                self?.setMediaVolumeValue(v)
            }
        default:
            break
        }
    }
}
