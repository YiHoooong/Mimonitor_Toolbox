import Foundation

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

    var id: String { ip }

    init(
        ip: String,
        status: DeviceSessionStatus = .disconnected,
        currentValues: [String: String] = [:],
        loadedPages: Set<String> = [],
        activeSource: String = "未知",
        activeSoundOutput: String = "未知",
        is4KUI: Bool = false,
        guardianStatus: String = "状态：未检测"
    ) {
        self.ip = ip
        self.status = status
        self.currentValues = currentValues
        self.loadedPages = loadedPages
        self.activeSource = activeSource
        self.activeSoundOutput = activeSoundOutput
        self.is4KUI = is4KUI
        self.guardianStatus = guardianStatus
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
