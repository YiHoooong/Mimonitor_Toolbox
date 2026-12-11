import Foundation
import SwiftUI

extension AppState {
    /// 多显示器模式下的所有已连接 IP（保持稳定排序，切换当前控制目标时不跳动位置）。
    var connectedSessionIPs: [String] {
        multiDevicePool.connectedIPs
    }

    /// 当前已连接的显示器总数（单屏模式下为 0 或 1）。
    var connectedDeviceCount: Int {
        if multiDeviceModeEnabled {
            let count = multiDevicePool.connectedCount
            if count > 0 { return count }
        }
        return isConnected ? 1 : 0
    }

    /// 查询某台 IP 在多设备模式下的会话状态。
    func sessionStatus(forIP ip: String) -> DeviceSessionStatus {
        let trimmed = ip.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return .disconnected }
        if multiDeviceModeEnabled, let session = multiDevicePool.sessions[trimmed] {
            return session.status
        }
        if adb.ip == trimmed {
            switch connectionStatus {
            case .connected(let detail): return .connected(detail)
            case .connecting: return .connecting
            case .disconnected, .scanning: return .disconnected
            }
        }
        return .disconnected
    }

    /// 切换「多显示器同时连接模式（实验性）」开关。
    /// 关闭时自动断开非当前活跃的其余连接，保证单屏模式 100% 干净。
    func setMultiDeviceModeEnabled(_ enabled: Bool) {
        guard multiDeviceModeEnabled != enabled else { return }
        multiDeviceModeEnabled = enabled
        UserDefaults.standard.set(enabled, forKey: "multi_device_mode_enabled")

        if enabled {
            // 把当前已连接的单屏同步进多会话池
            if !adb.ip.isEmpty {
                saveActiveSessionSnapshot()
                sessionClients[adb.ip] = adb
                multiDevicePool.setActive(ip: adb.ip)
            }
            log("已开启多显示器同时连接模式（实验性）")
        } else {
            // 关闭时清理所有非当前活跃设备的连接，退回单屏模式
            if !adb.ip.isEmpty {
                multiDevicePool.setActive(ip: adb.ip)
            }
            let toDisconnect = multiDevicePool.pruneNonActiveForSingleDeviceMode()
            for ip in toDisconnect {
                if let client = sessionClients.removeValue(forKey: ip) {
                    DispatchQueue.global(qos: .utility).async {
                        _ = client.disconnect(ip: ip)
                    }
                }
            }
            if !toDisconnect.isEmpty {
                log("已关闭多显示器模式，已断开其余 \(toDisconnect.count) 台设备连接")
            } else {
                log("已关闭多显示器模式，恢复标准单屏模式")
            }
        }
    }

    /// 把当前界面状态保存回 `multiDevicePool` 中对应的 `DeviceSession`。
    func saveActiveSessionSnapshot() {
        let currentIP = adb.ip.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !currentIP.isEmpty else { return }
        let status: DeviceSessionStatus
        switch connectionStatus {
        case .connected(let detail): status = .connected(detail)
        case .connecting: status = .connecting
        case .disconnected, .scanning: status = .disconnected
        }
        let snapshot = DeviceSession(
            ip: currentIP,
            status: status,
            currentValues: currentValues,
            loadedPages: loadedPages,
            activeSource: activeSource,
            activeSoundOutput: activeSoundOutput,
            is4KUI: is4KUI,
            guardianStatus: guardianStatus
        )
        multiDevicePool.upsert(snapshot)
        sessionClients[currentIP] = adb
    }

    /// 多显示器模式：连接指定 IP（不断开其他已连设备）。
    /// `switchTo` 为 true 时连接成功后强制切换控制目标（菜单栏/设备列表显式切换用）。
    func connectMultiDevice(ip rawIP: String, switchTo: Bool = false) {
        let ip = rawIP.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !ip.isEmpty else { log("请输入显示器 IP 地址"); return }

        // 若该设备已在会话池中连着，直接瞬切过去
        if let existing = multiDevicePool.sessions[ip], existing.isConnected {
            activateMultiDeviceSession(ip: ip)
            return
        }
        if let existing = multiDevicePool.sessions[ip], existing.isConnecting {
            log("\(deviceDisplayLabel(forIP: ip)) 正在连接中，请稍候")
            return
        }

        // 先保存当前活跃设备状态
        if !adb.ip.isEmpty {
            saveActiveSessionSnapshot()
        }

        let client: AdbClient
        if let existingClient = sessionClients[ip] {
            client = existingClient
        } else if adb.ip.isEmpty && !isConnected {
            client = adb
        } else {
            client = AdbClient(connectionMode: connectionMode)
        }
        client.ip = ip
        client.connectionMode = connectionMode
        attachDaemonEventCallback(to: client)
        sessionClients[ip] = client

        var session = multiDevicePool.sessions[ip] ?? DeviceSession(ip: ip)
        session.status = .connecting
        multiDevicePool.upsert(session)

        let label = deviceDisplayLabel(forIP: ip)
        log("[多屏] 正在连接 \(label)...")

        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            guard let self else { return }
            let (ok, stateText) = client.ensureConnected()
            if ok {
                client.unignoreScanIP(ip)
                client.ensureJars()
                var daemonReady = false
                if client.isDaemonMode {
                    daemonReady = (try? client.ensureDaemon(check: false)) ?? false
                }
                let identity = client.getDeviceIdentity()
                let model = identity.model
                let serial = identity.serial

                DispatchQueue.main.async {
                    guard self.multiDeviceModeEnabled else {
                        // 用户在连接中途关闭了多屏模式
                        if self.adb.ip != ip {
                            DispatchQueue.global(qos: .utility).async { _ = client.disconnect(ip: ip) }
                        }
                        return
                    }
                    self.recordKnownDevice(ip: ip, model: model, serial: serial)
                    let detail = self.connectedDetail(ip: ip, model: model)
                    var updated = self.multiDevicePool.sessions[ip] ?? DeviceSession(ip: ip)
                    updated.status = .connected(detail)
                    self.multiDevicePool.upsert(updated)
                    self.sessionClients[ip] = client
                    // 同步开启时，新连上的屏自动纳入同步目标
                    if self.multiDeviceSyncEnabled, ip != self.adb.ip, !self.syncTargetIPs.contains(ip) {
                        self.syncTargetIPs.insert(ip)
                        self.persistSyncTargets()
                    }

                    if !model.isEmpty { self.scannedDeviceModels[ip] = model }
                    if !self.scannedDevices.contains(ip) {
                        self.scannedDevices.insert(ip, at: 0)
                    }

                    self.log("[多屏] 已连接: \(detail)" + (self.connectionMode == .daemon
                        ? (daemonReady ? "（Daemon 就绪）" : "（标准 ADB 回退）") : ""))

                    // 若当前还没有活跃已连接设备，或显式要求切换，则激活这台
                    if switchTo || !self.isConnected || self.adb.ip == ip {
                        self.activateMultiDeviceSession(ip: ip)
                    }
                }
            } else {
                DispatchQueue.main.async {
                    self.multiDevicePool.remove(ip: ip)
                    self.sessionClients.removeValue(forKey: ip)
                    self.log("[多屏] 连接 \(label) 失败: \(stateText)")
                }
            }
        }
    }

    /// 多显示器模式：毫秒级切换当前控制的已连接显示器（不断开原连接）。
    func activateMultiDeviceSession(ip rawIP: String) {
        let ip = rawIP.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !ip.isEmpty else { return }
        guard let targetSession = multiDevicePool.sessions[ip],
              let targetClient = sessionClients[ip] else {
            // 尚未连接则直接发起连接，并在连上后切换到该屏
            connectMultiDevice(ip: ip, switchTo: true)
            return
        }

        if adb.ip == ip && isConnected {
            return
        }

        // 1. 保存当前活跃设备快照
        if !adb.ip.isEmpty && adb.ip != ip {
            saveActiveSessionSnapshot()
        }

        // 2. 取消正在进行的防抖/临时状态
        pendingPresetSave?.cancel()
        pendingPresetSave = nil
        cancelAllPendingWorkAndTimers()
        resetMediaControlState(invalidatePages: false)
        stopSourcePolling()

        // 3. 切换底层 AdbClient 与状态快照
        targetClient.ip = ip
        targetClient.connectionMode = connectionMode
        self.adb = targetClient
        self.multiDevicePool.setActive(ip: ip)
        UserDefaults.standard.set(ip, forKey: "saved_ip")

        switch targetSession.status {
        case .connected(let detail): self.connectionStatus = .connected(detail)
        case .connecting: self.connectionStatus = .connecting
        case .disconnected: self.connectionStatus = .disconnected
        }
        self.currentValues = targetSession.currentValues
        self.loadedPages = targetSession.loadedPages
        self.loadingPages = []
        self.activeSource = targetSession.activeSource
        self.activeSoundOutput = targetSession.activeSoundOutput
        self.is4KUI = targetSession.is4KUI
        self.guardianStatus = targetSession.guardianStatus
        self.selectedDevice = ip
        self.ipInput = ip
        self.mediaVolumePreview = nil
        self.mediaVolumeHardware = nil
        self.mediaVolumeMuted = nil
        self.hdrLastState = nil

        log("[多屏] 已切换控制目标至 \(deviceDisplayLabel(forIP: ip))")

        // 4. 按需刷新：从未拉取过、或被同步调节失效的页面都要重读
        if targetSession.isConnected {
            let stale = ["picture", "game", "source"].filter { !targetSession.loadedPages.contains($0) }
            if !stale.isEmpty {
                for page in stale { self.refreshPage(page) }
                self.pollHdrState(force: true)
                self.check4KState()
                self.checkGuardian()
                self.refreshMediaVolumeState()
            }
        }
    }

    /// 多显示器模式：仅断开指定 IP 的设备；若断开的是当前活跃设备，自动切到另一台在线设备。
    func disconnectMultiDevice(ip rawIP: String) {
        let ip = rawIP.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !ip.isEmpty else { return }

        let wasActive = (adb.ip == ip)
        if wasActive { resetMediaControlState(invalidatePages: false) }
        let client = sessionClients.removeValue(forKey: ip) ?? (wasActive ? adb : nil)
        let nextIP = multiDevicePool.remove(ip: ip)
        // 断开的屏不再是同步目标，避免残留导致"离线仍勾选"
        if syncTargetIPs.remove(ip) != nil { persistSyncTargets() }

        if let client {
            client.resetDaemonState(removeForward: false)
            DispatchQueue.global(qos: .utility).async {
                _ = client.disconnect(ip: ip)
            }
        }
        log("[多屏] 已断开 \(deviceDisplayLabel(forIP: ip))")

        if wasActive {
            // 先清掉已断开设备的身份，否则 activate 第一步的快照保存
            // 会把它以「已连接」状态重新写回会话池
            adb.ip = ""
            connectionStatus = .disconnected
            if let nextIP, !nextIP.isEmpty {
                // 切到另一台仍在线的显示器
                activateMultiDeviceSession(ip: nextIP)
            } else {
                // 没有任何在线设备了，回到未连接状态
                self.adb = AdbClient(connectionMode: connectionMode)
                attachDaemonEventCallback(to: self.adb)
                self.connectionStatus = .disconnected
                self.currentValues = [:]
                self.loadedPages = []
                self.loadingPages = []
                self.activeSource = "未知"
                self.activeSoundOutput = "未知"
                self.stopSourcePolling()
            }
        }
    }

    /// 一键连接所有已知显示器（仅多屏模式）。
    func connectAllKnownDevices() {
        guard multiDeviceModeEnabled else { return }
        let ips = devicePickerIPs
        guard !ips.isEmpty else {
            log("[多屏] 设备列表为空，请先扫描内网或手动输入 IP 连接")
            return
        }
        log("[多屏] 开始批量连接 \(ips.count) 台显示器...")
        for ip in ips {
            if !sessionStatus(forIP: ip).isConnected && !sessionStatus(forIP: ip).isConnecting {
                connectMultiDevice(ip: ip)
            }
        }
    }

    /// 同步调节：当开启「同步调节全部已连显示器」时，将写入并发下发到其余已连会话。
    /// `work` 收到目标 client 与其会话快照（值类型，主线程读取后传入，后台安全），
    /// 供调用方按目标自身状态解析写入值（如画面模式需按各屏 SDR/HDR 分别落槽）。
    /// `invalidatingPages` 写入后从目标会话缓存剔除这些页，切换过去时按需重读，
    /// 避免同步改了硬件但 UI 仍显示旧值。
    func broadcastToOtherConnectedSessions(
        description: String,
        invalidatingPages: [String] = [],
        work: @escaping (AdbClient, DeviceSession) -> Void
    ) {
        guard multiDeviceModeEnabled, multiDeviceSyncEnabled else { return }
        let activeIP = adb.ip
        // 只向「同步目标」多选中的屏下发（未勾选的不接收同步）。
        let targets: [(String, AdbClient, DeviceSession)] = multiDevicePool.connectedIPs.compactMap { ip in
            guard ip != activeIP, syncTargetIPs.contains(ip), let client = sessionClients[ip],
                  let session = multiDevicePool.sessions[ip] else { return nil }
            return (ip, client, session)
        }
        guard !targets.isEmpty else { return }

        for (ip, client, session) in targets {
            DispatchQueue.global(qos: .userInitiated).async {
                work(client, session)
            }
            if !invalidatingPages.isEmpty {
                var updated = session
                updated.loadedPages.subtract(invalidatingPages)
                multiDevicePool.upsert(updated)
            }
            // 主同步下目标屏跟随活跃屏写入 → 退出它自己的预设（同步 A 状态）。
            setDevicePreset(ip: ip, id: nil)
        }
        _ = description
    }
}
