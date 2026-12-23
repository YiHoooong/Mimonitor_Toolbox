import Foundation
import MimonitorPresetCore

/// 多显示器模式下单台设备的连接状态（纯 Foundation，便于单测）。
enum DeviceSessionStatus: Equatable {
    case disconnected
    case connecting
    case connected(String)

    var isConnected: Bool {
        if case .connected = self { return true }
        return false
    }

    var isConnecting: Bool {
        if case .connecting = self { return true }
        return false
    }

    var displayText: String {
        switch self {
        case .disconnected: return "未连接"
        case .connecting: return "连接中..."
        case .connected(let detail): return "已连接 (\(detail))"
        }
    }
}

/// 单台显示器的独立会话快照（仅在开启「多显示器同时连接模式」时保留多份并存）。
struct DeviceSession: Equatable, Identifiable {
    let ip: String
    var status: DeviceSessionStatus
    var currentValues: [String: String]
    var loadedPages: Set<String>
    var activeSource: String
    var activeSoundOutput: String
    var is4KUI: Bool
    var guardianStatus: String
    var hdrLastState: Bool?
    var hdrLastKnownPrimaryMode: Int?
    var hdrStateSource: String
    var crosshairLastMode: String?
    var ldDeviceSuspendedPushed: Bool?

    var id: String { ip }

    init(
        ip: String,
        status: DeviceSessionStatus = .disconnected,
        currentValues: [String: String] = [:],
        loadedPages: Set<String> = [],
        activeSource: String = "未知",
        activeSoundOutput: String = "未知",
        is4KUI: Bool = false,
        guardianStatus: String = "状态：未检测",
        hdrLastState: Bool? = nil,
        hdrLastKnownPrimaryMode: Int? = nil,
        hdrStateSource: String = "",
        crosshairLastMode: String? = nil,
        ldDeviceSuspendedPushed: Bool? = nil
    ) {
        self.ip = ip
        self.status = status
        self.currentValues = currentValues
        self.loadedPages = loadedPages
        self.activeSource = activeSource
        self.activeSoundOutput = activeSoundOutput
        self.is4KUI = is4KUI
        self.guardianStatus = guardianStatus
        self.hdrLastState = hdrLastState
        self.hdrLastKnownPrimaryMode = hdrLastKnownPrimaryMode
        self.hdrStateSource = hdrStateSource
        self.crosshairLastMode = crosshairLastMode
        self.ldDeviceSuspendedPushed = ldDeviceSuspendedPushed
    }

    var isConnected: Bool { status.isConnected }
    var isConnecting: Bool { status.isConnecting }
}

/// 多显示器会话集合的纯逻辑管理（便于单元测试与状态一致性保障）。
struct MultiDeviceSessionPool: Equatable {
    private(set) var sessions: [String: DeviceSession] = [:]
    private(set) var activeIP: String = ""

    var connectedIPs: [String] {
        sessions.values
            .filter(\.isConnected)
            .map(\.ip)
            .sorted()
    }

    var connectedCount: Int {
        sessions.values.filter(\.isConnected).count
    }

    mutating func upsert(_ session: DeviceSession) {
        sessions[session.ip] = session
    }

    mutating func setActive(ip: String) {
        activeIP = ip
    }

    /// 移除指定 IP 的会话；若移除的正是当前激活设备，自动回退到另一台已连接设备（若存在）。
    @discardableResult
    mutating func remove(ip: String) -> String? {
        sessions.removeValue(forKey: ip)
        if activeIP == ip {
            let next = connectedIPs.first ?? ""
            activeIP = next
            return next.isEmpty ? nil : next
        }
        return activeIP.isEmpty ? nil : activeIP
    }

    /// 关闭多设备模式时调用：返回所有需要断开的非活跃设备 IP，并从池中清理。
    mutating func pruneNonActiveForSingleDeviceMode() -> [String] {
        let toDisconnect = sessions.keys.filter { $0 != activeIP }.sorted()
        for ip in toDisconnect {
            sessions.removeValue(forKey: ip)
        }
        return toDisconnect
    }
}

/// 单台显示器的双槽位「无预设」基线（多屏独立存储，兼容旧版扁平 `[String: String]` JSON 迁移）。
public struct DeviceDualSlotBaseline: Codable, Equatable {
    /// SDR 画面参数 + 非画面共享参数（FreeSync、声音输出等）。
    public var values: [String: String]
    /// HDR 画面参数（仅包含 `PicturePresetPlan.pictureSettingKeys` 内的画质键）。
    public var hdrValues: [String: String]

    public init(values: [String: String] = [:], hdrValues: [String: String] = [:]) {
        self.values = values
        self.hdrValues = hdrValues
    }

    public var isEmpty: Bool {
        values.isEmpty && hdrValues.isEmpty
    }

    private enum CodingKeys: String, CodingKey {
        case values
        case hdrValues
    }

    public init(from decoder: Decoder) throws {
        if let legacy = try? decoder.singleValueContainer().decode([String: String].self) {
            let isLegacyHDR = legacy["picture_mode"]
                .flatMap { Int($0.trimmingCharacters(in: .whitespacesAndNewlines)) }
                .map { PicturePresetPlan.hdrModes.contains($0) } ?? false
            if isLegacyHDR {
                let (pic, shared) = PicturePresetPlan.splitPresetValues(legacy)
                self.values = shared
                self.hdrValues = pic
            } else {
                self.values = legacy
                self.hdrValues = [:]
            }
            return
        }
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.values = try container.decodeIfPresent([String: String].self, forKey: .values) ?? [:]
        self.hdrValues = try container.decodeIfPresent([String: String].self, forKey: .hdrValues) ?? [:]
    }

    public func composed(isHDR: Bool) -> [String: String] {
        PicturePresetPlan.composePresetValues(values: values, hdrValues: hdrValues, isHDR: isHDR)
    }

    /// 按与 `PresetEngine` 一致的双槽位规则增量更新当前信号态（SDR/HDR）的基线快照，保留另一槽位与共享键。
    public func updating(captured: [String: String], isHDR: Bool) -> DeviceDualSlotBaseline {
        let (pic, shared) = PicturePresetPlan.splitPresetValues(captured)
        let (oldSdrPic, oldShared) = PicturePresetPlan.splitPresetValues(values)
        let mergedShared = oldShared.merging(shared) { _, fresh in fresh }
        let existingHdrPic = PicturePresetPlan.filterHdrPictureValues(hdrValues)
        let legacyHdrInSdr = !oldSdrPic.isEmpty && existingHdrPic.isEmpty
            && oldSdrPic["picture_mode"]
                .flatMap { Int($0.trimmingCharacters(in: .whitespacesAndNewlines)) }
                .map { PicturePresetPlan.hdrModes.contains($0) } == true

        if isHDR {
            let preservedSdrPic = legacyHdrInSdr ? [:] : oldSdrPic
            return DeviceDualSlotBaseline(
                values: mergedShared.merging(preservedSdrPic) { _, p in p },
                hdrValues: pic
            )
        }
        return DeviceDualSlotBaseline(
            values: mergedShared.merging(pic) { _, p in p },
            hdrValues: legacyHdrInSdr ? oldSdrPic : existingHdrPic
        )
    }
}

/// 多屏同步调节在「无预设」状态下记录的主控屏 SDR / HDR 双槽位参数缓存。
public struct MasterSyncedSlotStore: Equatable {
    /// SDR 画面参数 + 共享非画面参数。
    public var sdrValues: [String: String]
    /// HDR 画面参数（仅画质键）。
    public var hdrValues: [String: String]

    public init(sdrValues: [String: String] = [:], hdrValues: [String: String] = [:]) {
        self.sdrValues = sdrValues
        self.hdrValues = hdrValues
    }

    public var isEmpty: Bool {
        sdrValues.isEmpty && hdrValues.isEmpty
    }

    public mutating func record(values: [String: String], isHDR: Bool) {
        let (pic, shared) = PicturePresetPlan.splitPresetValues(values)
        for (key, value) in shared {
            sdrValues[key] = value
        }
        if isHDR {
            for (key, value) in pic {
                hdrValues[key] = value
            }
        } else {
            for (key, value) in pic {
                sdrValues[key] = value
            }
        }
    }

    public mutating func recordSingle(key: String, value: String, isHDR: Bool) {
        if PicturePresetPlan.isPictureSettingKey(key) {
            if isHDR {
                hdrValues[key] = value
            } else {
                sdrValues[key] = value
            }
        } else {
            sdrValues[key] = value
        }
    }

    public func composed(isHDR: Bool) -> [String: String] {
        PicturePresetPlan.composePresetValues(values: sdrValues, hdrValues: hdrValues, isHDR: isHDR)
    }

    public mutating func clear() {
        sdrValues.removeAll()
        hdrValues.removeAll()
    }
}

/// 多显示器 HDR 判定与双槽位同步广播的纯决策策略（独立于 Single-Device `MimonitorPresetCore`）。
public enum MultiDeviceSlotPolicy {
    /// 当存在 2 台及以上已连显示器，或主机接入 2 块及以上外接屏时，必须使用各显示器自身的 `picture_mode`
    /// 判定 HDR，避免 macOS 全局 EDR 检测在双屏场景下互相污染。
    public static func shouldUseMonitorSideHDR(
        multiDeviceModeEnabled: Bool,
        connectedDeviceCount: Int,
        externalDisplayCount: Int
    ) -> Bool {
        connectedDeviceCount >= 2 || externalDisplayCount >= 2
    }

    /// 计算一次预设操作（应用/还原）的目标设备 IP 列表（主控屏在前，已勾选且在线的同步目标紧随其后，稳定去重）。
    public static func presetActionTargetIPs(
        multiDeviceModeEnabled: Bool,
        multiDeviceSyncEnabled: Bool,
        activeIP: String,
        connectedIPs: [String],
        syncTargetIPs: Set<String>
    ) -> [String] {
        let trimmedActive = activeIP.trimmingCharacters(in: .whitespacesAndNewlines)
        guard multiDeviceModeEnabled, multiDeviceSyncEnabled else {
            return trimmedActive.isEmpty ? [] : [trimmedActive]
        }
        var result: [String] = []
        var seen: Set<String> = []
        if !trimmedActive.isEmpty {
            result.append(trimmedActive)
            seen.insert(trimmedActive)
        }
        for rawIP in connectedIPs {
            let ip = rawIP.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !ip.isEmpty, ip != trimmedActive, syncTargetIPs.contains(ip), seen.insert(ip).inserted else {
                continue
            }
            result.append(ip)
        }
        return result
    }

    /// 主控屏与目标屏处于相同信号态（同为 SDR 或同为 HDR）时立即广播画质改动，避免跨槽位写入。
    public static func shouldBroadcastSlotEditImmediately(
        masterIsHDR: Bool,
        targetIsHDR: Bool
    ) -> Bool {
        masterIsHDR == targetIsHDR
    }

    /// 仅当主控屏与目标屏共用同一个非空预设 ID 时保留目标屏预设标记；其余情况同步广播应让目标屏退出自身预设。
    public static func shouldClearTargetPresetOnSyncBroadcast(
        masterActivePresetID: String?,
        targetActivePresetID: String?
    ) -> Bool {
        if let masterID = masterActivePresetID, !masterID.isEmpty,
           let targetID = targetActivePresetID, masterID == targetID {
            return false
        }
        return true
    }
}
