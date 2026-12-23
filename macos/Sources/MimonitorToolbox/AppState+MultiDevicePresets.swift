import Foundation
import MimonitorPresetCore

/// 轻量级内存适配器：用于将多屏模式下捕获或对齐后的预设状态安全落盘到纯单屏 `PresetEngine`，
/// 避免直接修改 `MimonitorPresetCore/` 且不产生二次硬件写入。
private final class VirtualPresetDevice: PresetDevice {
    let identity: String
    private let capturedValues: [String: String]

    init(identity: String, capturedValues: [String: String]) {
        self.identity = identity
        self.capturedValues = capturedValues
    }

    func capture() throws -> [String: String] {
        capturedValues
    }

    func apply(_ values: [String: String]) throws -> PresetApplyReport {
        PresetApplyReport(applied: ["同步"], failed: [], skipped: [])
    }
}

extension AppState {
    // MARK: - 多屏预设标记 & 双槽基线持久化

    func persistDevicePresets() {
        if let data = try? JSONEncoder().encode(devicePresets) {
            UserDefaults.standard.set(data, forKey: "device_presets_v1")
        }
    }

    /// 设置某屏当前预设；`id` 为 nil 表示退出预设（无预设/基线）。
    func setDevicePreset(ip: String, id: String?) {
        let trimmed = ip.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        multiDevicePresetStateTouched = true
        if let id, !id.isEmpty {
            if devicePresets[trimmed] != id {
                devicePresets[trimmed] = id
                persistDevicePresets()
            }
        } else if devicePresets[trimmed] != nil {
            devicePresets.removeValue(forKey: trimmed)
            persistDevicePresets()
        }
    }

    func persistDeviceBaselines() {
        if let data = try? JSONEncoder().encode(deviceBaselines) {
            UserDefaults.standard.set(data, forKey: "device_baselines_v1")
        }
    }

    func setDeviceBaseline(ip: String, baseline: DeviceDualSlotBaseline) {
        let trimmed = ip.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, !baseline.isEmpty else { return }
        deviceBaselines[trimmed] = baseline
        persistDeviceBaselines()
    }

    @discardableResult
    func updateDeviceBaseline(ip: String, captured: [String: String], isHDR: Bool) -> DeviceDualSlotBaseline? {
        let trimmed = ip.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, !captured.isEmpty else { return nil }
        let existing = multiDeviceBaseline(forIP: trimmed) ?? DeviceDualSlotBaseline()
        let updated = existing.updating(captured: captured, isHDR: isHDR)
        setDeviceBaseline(ip: trimmed, baseline: updated)
        return updated
    }

    /// 在线屏幕：多屏模式为所有已连会话（并始终含当前活跃屏），单屏模式为当前活跃屏。
    var onlineScreenIPs: [String] {
        if multiDeviceModeEnabled {
            var ips = multiDevicePool.connectedIPs
            if isConnected, !adb.ip.isEmpty, !ips.contains(adb.ip) {
                ips.insert(adb.ip, at: 0)
            }
            return ips
        }
        return isConnected && !adb.ip.isEmpty ? [adb.ip] : []
    }

    /// 查询多屏模式下指定屏幕当前激活的预设 ID（nil = 无预设/基线）。
    func multiDeviceActivePresetID(forIP ip: String) -> String? {
        let trimmed = ip.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        if let id = devicePresets[trimmed], !id.isEmpty {
            return presetConfiguration.presets.contains(where: { $0.id == id }) ? id : nil
        }
        // 兼容尚未触发任何多屏写入的初始/测试场景：回退读取引擎当前身份
        if !multiDevicePresetStateTouched,
           presetConfiguration.activeDeviceIdentity == trimmed,
           let id = presetConfiguration.activePresetID,
           presetConfiguration.presets.contains(where: { $0.id == id }) {
            return id
        }
        return nil
    }

    /// 哪些在线屏正处于该预设（`id == nil` 表示「无预设/基线」）。
    func devicesUsingPreset(_ id: String?) -> [String] {
        onlineScreenIPs.filter { ip in
            if multiDeviceModeEnabled {
                return multiDeviceActivePresetID(forIP: ip) == id
            }
            return ip == adb.ip && activePresetID == id
        }
    }

    /// 查询指定屏幕可用的双槽基线（优先 `deviceBaselines[ip]`，其次匹配 `presetConfiguration.baseline`）。
    func multiDeviceBaseline(forIP ip: String) -> DeviceDualSlotBaseline? {
        let trimmed = ip.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        if let base = deviceBaselines[trimmed], !base.isEmpty {
            return base
        }
        if let engineBase = presetConfiguration.baseline,
           engineBase.deviceIdentity == trimmed,
           !engineBase.isEmpty {
            return DeviceDualSlotBaseline(values: engineBase.values, hdrValues: engineBase.hdrValues)
        }
        return nil
    }

    func hasMultiDeviceBaseline(forIP ip: String) -> Bool {
        multiDeviceBaseline(forIP: ip) != nil
    }

    var canRestoreMultiDeviceBaseline: Bool {
        guard isConnected else { return false }
        let targets = MultiDeviceSlotPolicy.presetActionTargetIPs(
            multiDeviceModeEnabled: multiDeviceModeEnabled,
            multiDeviceSyncEnabled: multiDeviceSyncEnabled,
            activeIP: adb.ip,
            connectedIPs: connectedSessionIPs,
            syncTargetIPs: syncTargetIPs
        )
        return targets.contains { hasMultiDeviceBaseline(forIP: $0) }
    }

    /// 单屏引擎操作（如新建预设）完成后，把活跃屏的预设标记与基线同步进多屏映射。
    func syncActivePresetMark() {
        guard multiDeviceModeEnabled, !adb.ip.isEmpty else { return }
        if presetConfiguration.activeDeviceIdentity == adb.ip {
            setDevicePreset(ip: adb.ip, id: presetConfiguration.activePresetID)
        }
        if let base = presetConfiguration.baseline,
           base.deviceIdentity == adb.ip,
           !base.isEmpty {
            setDeviceBaseline(
                ip: adb.ip,
                baseline: DeviceDualSlotBaseline(values: base.values, hdrValues: base.hdrValues)
            )
        }
    }

    /// 启动时或首次打开多屏模式时，把单屏引擎已有状态平滑迁入多屏字典（不覆盖已有记录）。
    func seedMultiDevicePresetStateOnStartup() {
        guard multiDeviceModeEnabled else { return }
        if devicePresets.isEmpty,
           let dev = presetConfiguration.activeDeviceIdentity, !dev.isEmpty,
           let id = presetConfiguration.activePresetID,
           presetConfiguration.presets.contains(where: { $0.id == id }) {
            devicePresets[dev] = id
            persistDevicePresets()
        }
        if let base = presetConfiguration.baseline,
           !base.deviceIdentity.isEmpty,
           !base.isEmpty,
           deviceBaselines[base.deviceIdentity] == nil {
            setDeviceBaseline(
                ip: base.deviceIdentity,
                baseline: DeviceDualSlotBaseline(values: base.values, hdrValues: base.hdrValues)
            )
        }
    }

    /// 从单屏切换到开启多屏模式时，把当前活跃屏的状态同步到多屏字典。
    func seedActiveMultiDeviceStateWhenEnabling() {
        guard !adb.ip.isEmpty else {
            seedMultiDevicePresetStateOnStartup()
            return
        }
        if presetConfiguration.activeDeviceIdentity == adb.ip {
            setDevicePreset(ip: adb.ip, id: presetConfiguration.activePresetID)
        }
        if let base = presetConfiguration.baseline,
           base.deviceIdentity == adb.ip,
           !base.isEmpty,
           deviceBaselines[adb.ip] == nil {
            setDeviceBaseline(
                ip: adb.ip,
                baseline: DeviceDualSlotBaseline(values: base.values, hdrValues: base.hdrValues)
            )
        }
    }

    // MARK: - 多屏预设 UI 统一入口

    func applyMultiDevicePresetFromUI(id: String, edit: Bool = false) {
        let targets = MultiDeviceSlotPolicy.presetActionTargetIPs(
            multiDeviceModeEnabled: multiDeviceModeEnabled,
            multiDeviceSyncEnabled: multiDeviceSyncEnabled,
            activeIP: adb.ip,
            connectedIPs: connectedSessionIPs,
            syncTargetIPs: syncTargetIPs
        )
        guard !targets.isEmpty else {
            presetError = "请先连接显示器"
            return
        }
        if edit, isConnected, !isPresetOperationInFlight, !presetConfiguration.applicationIncomplete,
           targets.allSatisfy({ multiDeviceActivePresetID(forIP: $0) == id }) {
            requestedPage = .picture
            return
        }
        applyPresetToDevices(id: id, ips: targets, navigateToPicture: edit)
    }

    func restoreMultiDeviceBaselineFromUI(edit: Bool = false) {
        let targets = MultiDeviceSlotPolicy.presetActionTargetIPs(
            multiDeviceModeEnabled: multiDeviceModeEnabled,
            multiDeviceSyncEnabled: multiDeviceSyncEnabled,
            activeIP: adb.ip,
            connectedIPs: connectedSessionIPs,
            syncTargetIPs: syncTargetIPs
        )
        guard !targets.isEmpty else {
            presetError = "请先连接显示器"
            return
        }
        if edit, isConnected, !isPresetOperationInFlight, !presetConfiguration.applicationIncomplete,
           targets.allSatisfy({ multiDeviceActivePresetID(forIP: $0) == nil }) {
            requestedPage = .picture
            return
        }
        restoreBaselineToDevices(ips: targets, navigateToPicture: edit)
    }

    // MARK: - 多屏预设应用 / 还原 / 删除

    /// 把预设应用到指定屏幕集合（多屏模式）：每台屏独立读取自身实时 `picture_mode` 判定 HDR/SDR，
    /// 首次应用前按各自双槽基线捕获，按各自 HDR/SDR 槽位组合下发。
    func applyPresetToDevices(id: String, ips: [String], navigateToPicture: Bool = false) {
        guard multiDeviceModeEnabled else {
            if ips.contains(adb.ip) { applyPreset(id: id, edit: navigateToPicture) }
            return
        }
        guard !isPresetOperationInFlight else { return }
        guard let preset = presetConfiguration.presets.first(where: { $0.id == id }) else {
            presetError = "预设已被删除"
            return
        }

        let activeIP = adb.ip
        let targetTuples: [(ip: String, client: AdbClient, cached: [String: String], baseline: DeviceDualSlotBaseline?, prevPresetID: String?)] = ips.compactMap { rawIP in
            let ip = rawIP.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !ip.isEmpty else { return nil }
            if ip == activeIP, isConnected {
                return (ip, adb, currentValues, multiDeviceBaseline(forIP: ip), multiDeviceActivePresetID(forIP: ip))
            }
            guard let client = sessionClients[ip],
                  let session = multiDevicePool.sessions[ip],
                  session.isConnected else { return nil }
            return (ip, client, session.currentValues, multiDeviceBaseline(forIP: ip), multiDeviceActivePresetID(forIP: ip))
        }
        guard !targetTuples.isEmpty else {
            presetError = "请先连接显示器"
            return
        }

        cancelPendingHdrModeFollow()
        cancelPendingHdrPresetSlotApply()
        for t in targetTuples {
            pendingMultiHdrWorkByIP.removeValue(forKey: t.ip)?.cancel()
        }
        if multiDeviceSyncEnabled {
            masterSyncedSlotStore.clear()
        }

        let saveID = pendingPresetSaveDevice == activeIP ? pendingPresetSaveID : nil
        let activeClientForAutosave = isConnected ? adb : nil
        let activeHdrForAutosave = currentHdrSignalState()
        pendingPresetSave?.cancel()
        pendingPresetSave = nil
        if saveID != nil {
            pendingPresetSaveID = nil
            pendingPresetSaveDevice = nil
        }

        let request = connectionIntent.generation
        let name = preset.name
        isPresetOperationInFlight = true
        isPresetBusy = true
        presetOperationText = "应用预设"
        invalidateMediaBrightnessForExternalWrite()
        invalidatePictureRefreshesForPreset()
        let hudToken = HUDWindow.shared.beginOperation(title: "预设：\(name)")
        updateHdrMemoryStatus()
        updateFreesyncMemoryStatus()

        deviceQueue.async {
            if let saveID, let activeClientForAutosave, !activeIP.isEmpty,
               !self.presetEngine.configuration.applicationIncomplete {
                if Date() < self.pictureSettleUntil {
                    Thread.sleep(until: self.pictureSettleUntil)
                }
                do {
                    let captured = try AdbPresetDevice(adb: activeClientForAutosave, identity: activeIP).capture()
                    try self.synchronizePresetValuesInEngine(
                        id: saveID,
                        identity: activeIP,
                        captured: captured,
                        isHDR: activeHdrForAutosave
                    )
                } catch {
                    DispatchQueue.main.async {
                        self.log("切换前保存当前预设失败（继续执行）：\(error.localizedDescription)")
                    }
                }
            }

            var succeededIPs: [String] = []
            var reports: [PresetApplyReport] = []
            var errorMessages: [String] = []
            var newBaselines: [String: DeviceDualSlotBaseline] = [:]

            for target in targetTuples {
                let device = AdbPresetDevice(adb: target.client, identity: target.ip)
                let targetIsHDR = self.resolveFreshMonitorSideHDR(client: target.client, cachedValues: target.cached)
                var currentBaseline = target.baseline

                // 首次从「无预设」进入预设（或尚无基线）时，先捕获该屏双槽基线
                if target.prevPresetID == nil || currentBaseline == nil || currentBaseline?.isEmpty == true {
                    do {
                        let captured = try device.capture()
                        if !captured.isEmpty {
                            let updatedBase = (currentBaseline ?? DeviceDualSlotBaseline())
                                .updating(captured: captured, isHDR: targetIsHDR)
                            currentBaseline = updatedBase
                            newBaselines[target.ip] = updatedBase
                        }
                    } catch {
                        errorMessages.append("[\(target.ip)] 无法读取无预设基线：\(error.localizedDescription)")
                        continue
                    }
                }

                let composed = PicturePresetPlan.composePresetValues(
                    values: preset.values,
                    hdrValues: preset.hdrValues,
                    isHDR: targetIsHDR
                )
                guard !composed.isEmpty else {
                    errorMessages.append("[\(target.ip)] 预设没有可写入的参数")
                    continue
                }

                do {
                    let report = try device.apply(composed)
                    reports.append(report)
                    if report.ok {
                        succeededIPs.append(target.ip)
                        if target.ip == activeIP {
                            let baseForEngine = currentBaseline?.composed(isHDR: targetIsHDR) ?? composed
                            self.alignEngineActiveState(
                                presetID: id,
                                identity: target.ip,
                                baselineValues: baseForEngine,
                                isHDR: targetIsHDR
                            )
                        }
                        DispatchQueue.main.async {
                            self.log("[预设·\(self.deviceDisplayLabel(forIP: target.ip))] 应用「\(name)」（\(targetIsHDR ? "HDR" : "SDR")）：\(report.summary)")
                        }
                    } else {
                        let detail = report.failed.joined(separator: "；")
                        errorMessages.append("[\(target.ip)] 预设未完整应用：\(report.summary)\(detail.isEmpty ? "" : "（\(detail)）")")
                    }
                } catch {
                    errorMessages.append("[\(target.ip)] 应用失败：\(error.localizedDescription)")
                }
            }

            let latestConfig = self.presetEngine.configuration

            DispatchQueue.main.async {
                self.presetConfiguration = latestConfig
                for (ip, base) in newBaselines {
                    self.setDeviceBaseline(ip: ip, baseline: base)
                }
                for ip in succeededIPs {
                    self.setDevicePreset(ip: ip, id: id)
                    if var session = self.multiDevicePool.sessions[ip] {
                        session.loadedPages.subtract(["picture", "game", "source"])
                        self.multiDevicePool.upsert(session)
                    }
                    self.syncMultiDeviceLdState(forIP: ip)
                }

                self.isPresetOperationInFlight = false
                self.isPresetBusy = false
                self.presetOperationText = ""
                self.updateHdrMemoryStatus()
                self.updateFreesyncMemoryStatus()
                self.updateAutomaticTaskStatus()

                if !errorMessages.isEmpty {
                    let combined = errorMessages.joined(separator: "\n")
                    self.log("应用预设失败：\(combined)")
                    self.presetError = combined
                } else {
                    self.lastAutomaticTaskError = ""
                    if navigateToPicture, self.connectionIntent.isCurrent(request), self.isConnected {
                        self.requestedPage = .picture
                    }
                }

                if succeededIPs.contains(activeIP), self.isConnected,
                   self.connectionIntent.isCurrent(request), self.adb.ip == activeIP {
                    self.forceRefreshPage("picture")
                    self.forceRefreshPage("game")
                    self.forceRefreshPage("source")
                }

                let result = HUDOperationResult.completion(
                    isCurrentConnection: self.isConnected && self.connectionIntent.isCurrent(request),
                    hasError: !errorMessages.isEmpty,
                    verifiedApplications: reports.map(\.ok)
                )
                HUDWindow.shared.finishOperation(
                    token: hudToken,
                    result: result,
                    title: result == .success ? "预设：\(name)" : nil
                )
            }
        }
    }

    /// 把指定屏幕集合还原回各自的「无预设」双槽基线（每台屏按各自实时 HDR/SDR 组合下发）。
    func restoreBaselineToDevices(ips: [String], navigateToPicture: Bool = false) {
        guard multiDeviceModeEnabled else {
            if ips.contains(adb.ip) || ips.isEmpty { restoreBaseline(edit: navigateToPicture) }
            return
        }
        guard !isPresetOperationInFlight else { return }

        let activeIP = adb.ip
        let targetTuples: [(ip: String, client: AdbClient, cached: [String: String], baseline: DeviceDualSlotBaseline?)] = ips.compactMap { rawIP in
            let ip = rawIP.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !ip.isEmpty else { return nil }
            if ip == activeIP, isConnected {
                return (ip, adb, currentValues, multiDeviceBaseline(forIP: ip))
            }
            guard let client = sessionClients[ip],
                  let session = multiDevicePool.sessions[ip],
                  session.isConnected else { return nil }
            return (ip, client, session.currentValues, multiDeviceBaseline(forIP: ip))
        }
        guard !targetTuples.isEmpty else {
            presetError = "请先连接显示器"
            return
        }

        let hasAnyBaseline = targetTuples.contains { $0.baseline != nil && !($0.baseline?.isEmpty ?? true) }
        if !hasAnyBaseline {
            let hadAnyPreset = targetTuples.contains { multiDeviceActivePresetID(forIP: $0.ip) != nil }
            if hadAnyPreset {
                for target in targetTuples {
                    setDevicePreset(ip: target.ip, id: nil)
                    syncMultiDeviceLdState(forIP: target.ip)
                }
                if multiDeviceSyncEnabled { masterSyncedSlotStore.clear() }
                updateHdrMemoryStatus()
                updateFreesyncMemoryStatus()
                if navigateToPicture, isConnected { requestedPage = .picture }
            } else {
                presetError = "还没有无预设的基线设置"
            }
            return
        }

        cancelPendingHdrModeFollow()
        cancelPendingHdrPresetSlotApply()
        for t in targetTuples {
            pendingMultiHdrWorkByIP.removeValue(forKey: t.ip)?.cancel()
        }
        if multiDeviceSyncEnabled {
            masterSyncedSlotStore.clear()
        }

        let saveID = pendingPresetSaveDevice == activeIP ? pendingPresetSaveID : nil
        let activeClientForAutosave = isConnected ? adb : nil
        let activeHdrForAutosave = currentHdrSignalState()
        pendingPresetSave?.cancel()
        pendingPresetSave = nil
        if saveID != nil {
            pendingPresetSaveID = nil
            pendingPresetSaveDevice = nil
        }

        let request = connectionIntent.generation
        isPresetOperationInFlight = true
        isPresetBusy = true
        presetOperationText = "应用无预设"
        invalidateMediaBrightnessForExternalWrite()
        invalidatePictureRefreshesForPreset()
        let hudToken = HUDWindow.shared.beginOperation(title: "预设：无预设")
        updateHdrMemoryStatus()
        updateFreesyncMemoryStatus()

        deviceQueue.async {
            if let saveID, let activeClientForAutosave, !activeIP.isEmpty,
               !self.presetEngine.configuration.applicationIncomplete {
                if Date() < self.pictureSettleUntil {
                    Thread.sleep(until: self.pictureSettleUntil)
                }
                do {
                    let captured = try AdbPresetDevice(adb: activeClientForAutosave, identity: activeIP).capture()
                    try self.synchronizePresetValuesInEngine(
                        id: saveID,
                        identity: activeIP,
                        captured: captured,
                        isHDR: activeHdrForAutosave
                    )
                } catch {
                    DispatchQueue.main.async {
                        self.log("切换前保存当前预设失败（继续执行）：\(error.localizedDescription)")
                    }
                }
            }

            var clearedIPs: [String] = []
            var reports: [PresetApplyReport] = []
            var errorMessages: [String] = []

            for target in targetTuples {
                guard let baseline = target.baseline, !baseline.isEmpty else {
                    clearedIPs.append(target.ip)
                    continue
                }
                let targetIsHDR = self.resolveFreshMonitorSideHDR(client: target.client, cachedValues: target.cached)
                let composed = baseline.composed(isHDR: targetIsHDR)
                guard !composed.isEmpty else {
                    clearedIPs.append(target.ip)
                    continue
                }
                let device = AdbPresetDevice(adb: target.client, identity: target.ip)
                do {
                    let report = try device.apply(composed)
                    reports.append(report)
                    if report.ok {
                        clearedIPs.append(target.ip)
                        if self.presetEngine.configuration.activeDeviceIdentity == target.ip,
                           self.presetEngine.configuration.baseline?.deviceIdentity == target.ip {
                            try? self.presetEngine.restore(
                                device: VirtualPresetDevice(identity: target.ip, capturedValues: [:]),
                                isHDR: targetIsHDR
                            )
                        }
                        DispatchQueue.main.async {
                            self.log("[无预设·\(self.deviceDisplayLabel(forIP: target.ip))] 还原基线（\(targetIsHDR ? "HDR" : "SDR")）：\(report.summary)")
                        }
                    } else {
                        let detail = report.failed.joined(separator: "；")
                        errorMessages.append("[\(target.ip)] 还原基线未完整应用：\(report.summary)\(detail.isEmpty ? "" : "（\(detail)）")")
                    }
                } catch {
                    errorMessages.append("[\(target.ip)] 还原基线失败：\(error.localizedDescription)")
                }
            }

            let latestConfig = self.presetEngine.configuration

            DispatchQueue.main.async {
                self.presetConfiguration = latestConfig
                for ip in clearedIPs {
                    self.setDevicePreset(ip: ip, id: nil)
                    if var session = self.multiDevicePool.sessions[ip] {
                        session.loadedPages.subtract(["picture", "game", "source"])
                        self.multiDevicePool.upsert(session)
                    }
                    self.syncMultiDeviceLdState(forIP: ip)
                }

                self.isPresetOperationInFlight = false
                self.isPresetBusy = false
                self.presetOperationText = ""
                self.updateHdrMemoryStatus()
                self.updateFreesyncMemoryStatus()
                self.updateAutomaticTaskStatus()

                if !errorMessages.isEmpty {
                    let combined = errorMessages.joined(separator: "\n")
                    self.log("应用无预设失败：\(combined)")
                    self.presetError = combined
                } else {
                    self.lastAutomaticTaskError = ""
                    if navigateToPicture, self.connectionIntent.isCurrent(request), self.isConnected {
                        self.requestedPage = .picture
                    }
                }

                if clearedIPs.contains(activeIP), self.isConnected,
                   self.connectionIntent.isCurrent(request), self.adb.ip == activeIP {
                    self.forceRefreshPage("picture")
                    self.forceRefreshPage("game")
                    self.forceRefreshPage("source")
                }

                let result = HUDOperationResult.completion(
                    isCurrentConnection: self.isConnected && self.connectionIntent.isCurrent(request),
                    hasError: !errorMessages.isEmpty,
                    verifiedApplications: reports.map(\.ok)
                )
                HUDWindow.shared.finishOperation(
                    token: hudToken,
                    result: result,
                    title: result == .success ? "预设：无预设" : nil
                )
            }
        }
    }

    /// 多屏删除预设：逐台把所有正在使用该预设的已连设备按其自身双槽基线与实时 HDR/SDR 还原，
    /// 清理所有陈旧的 `devicePresets` 映射，并从 `presetEngine` 删除预设与引用任务。
    func deleteMultiDevicePreset(id: String) {
        guard !isPresetOperationInFlight else { return }
        cancelPendingHdrModeFollow()
        cancelPendingHdrPresetSlotApply()
        pendingPresetSave?.cancel()
        pendingPresetSave = nil
        if pendingPresetSaveID == id {
            pendingPresetSaveID = nil
            pendingPresetSaveDevice = nil
        }

        let activeIP = adb.ip
        let request = connectionIntent.generation
        let usingIPs = devicesUsingPreset(id)
        let activeWasUsing = !activeIP.isEmpty && usingIPs.contains(activeIP)

        let rollbackTargets: [(ip: String, client: AdbClient, cached: [String: String], baseline: DeviceDualSlotBaseline?)] = usingIPs.compactMap { ip in
            if ip == activeIP, isConnected {
                return (ip, adb, currentValues, multiDeviceBaseline(forIP: ip))
            }
            guard let client = sessionClients[ip],
                  let session = multiDevicePool.sessions[ip],
                  session.isConnected else { return nil }
            return (ip, client, session.currentValues, multiDeviceBaseline(forIP: ip))
        }

        isPresetOperationInFlight = true
        isPresetBusy = activeWasUsing || !rollbackTargets.isEmpty
        presetOperationText = "删除预设"
        if activeWasUsing {
            invalidateMediaBrightnessForExternalWrite()
            invalidatePictureRefreshesForPreset()
        }
        let hudToken = activeWasUsing ? HUDWindow.shared.beginOperation(title: "预设：无预设") : nil
        updateHdrMemoryStatus()
        updateFreesyncMemoryStatus()

        deviceQueue.async {
            var reports: [PresetApplyReport] = []
            var rollbackErrors: [String] = []
            var rolledBackIPs: [String] = []

            for target in rollbackTargets {
                if let baseline = target.baseline, !baseline.isEmpty {
                    let targetIsHDR = self.resolveFreshMonitorSideHDR(client: target.client, cachedValues: target.cached)
                    let composed = baseline.composed(isHDR: targetIsHDR)
                    if !composed.isEmpty {
                        let device = AdbPresetDevice(adb: target.client, identity: target.ip)
                        do {
                            let report = try device.apply(composed)
                            reports.append(report)
                            rolledBackIPs.append(target.ip)
                            DispatchQueue.main.async {
                                self.log("[删除预设·\(self.deviceDisplayLabel(forIP: target.ip))] 已还原基线（\(targetIsHDR ? "HDR" : "SDR")）：\(report.summary)")
                            }
                        } catch {
                            rollbackErrors.append("[\(target.ip)] 还原基线失败：\(error.localizedDescription)")
                        }
                    } else {
                        rolledBackIPs.append(target.ip)
                    }
                } else {
                    rolledBackIPs.append(target.ip)
                }
            }

            var deleteError: String?
            do {
                // 已按屏完成双槽还原，传入占位虚拟设备避免 PresetEngine 重复写硬件或报未连接
                let dummy = VirtualPresetDevice(identity: "__multi_device_delete__", capturedValues: [:])
                try self.presetEngine.delete(id: id, device: dummy, isHDR: false)
            } catch {
                deleteError = error.localizedDescription
            }

            let latestConfig = self.presetEngine.configuration

            DispatchQueue.main.async {
                self.presetConfiguration = latestConfig
                if deleteError == nil {
                    let staleIPs = self.devicePresets.compactMap { $0.value == id ? $0.key : nil }
                    for ip in Set(staleIPs).union(rolledBackIPs) {
                        self.setDevicePreset(ip: ip, id: nil)
                        if var session = self.multiDevicePool.sessions[ip] {
                            session.loadedPages.subtract(["picture", "game", "source"])
                            self.multiDevicePool.upsert(session)
                        }
                        self.syncMultiDeviceLdState(forIP: ip)
                    }
                }

                self.isPresetOperationInFlight = false
                self.isPresetBusy = false
                self.presetOperationText = ""
                self.updateHdrMemoryStatus()
                self.updateFreesyncMemoryStatus()
                self.updateAutomaticTaskStatus()

                let allErrors = rollbackErrors + (deleteError.map { [$0] } ?? [])
                if !allErrors.isEmpty {
                    let combined = allErrors.joined(separator: "\n")
                    self.log("删除预设出现异常：\(combined)")
                    if let deleteError { self.presetError = deleteError }
                } else {
                    self.log("删除预设完成")
                }

                if activeWasUsing, self.isConnected,
                   self.connectionIntent.isCurrent(request), self.adb.ip == activeIP {
                    self.forceRefreshPage("picture")
                    self.forceRefreshPage("game")
                    self.forceRefreshPage("source")
                }

                if let hudToken {
                    let result = HUDOperationResult.completion(
                        isCurrentConnection: self.isConnected && self.connectionIntent.isCurrent(request),
                        hasError: !allErrors.isEmpty,
                        verifiedApplications: reports.map(\.ok)
                    )
                    HUDWindow.shared.finishOperation(
                        token: hudToken,
                        result: result,
                        title: result == .success ? "预设：无预设" : nil
                    )
                }
            }
        }
    }

    // MARK: - 多屏任意活跃显示器自动保存 & 切屏前刷盘

    /// 在多屏模式下将指定显示器（包括非 `activeDeviceIdentity` 的显示器 B）的画质改动自动保存回对应预设的当前 SDR/HDR 槽位。
    func synchronizeMultiDevicePreset(id: String, ip: String, client: AdbClient, isHDR: Bool) {
        let trimmedIP = ip.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmedIP.isEmpty else { return }
        deviceQueue.async {
            if Date() < self.pictureSettleUntil {
                Thread.sleep(until: self.pictureSettleUntil)
            }
            var errorText: String?
            do {
                let captured = try client.transaction {
                    try AdbPresetDevice(adb: client, identity: trimmedIP).capture()
                }
                try self.synchronizePresetValuesInEngine(
                    id: id,
                    identity: trimmedIP,
                    captured: captured,
                    isHDR: isHDR
                )
            } catch {
                errorText = error.localizedDescription
            }
            let latestConfig = self.presetEngine.configuration
            DispatchQueue.main.async {
                self.presetConfiguration = latestConfig
                if let errorText {
                    if errorText != self.lastAutomaticTaskError {
                        self.log("自动保存当前预设失败：\(errorText)")
                    }
                    self.lastAutomaticTaskError = errorText
                } else {
                    self.lastAutomaticTaskError = ""
                    if self.pendingPresetSaveID == id && self.pendingPresetSaveDevice == trimmedIP {
                        self.pendingPresetSaveID = nil
                        self.pendingPresetSaveDevice = nil
                    }
                    self.log("自动保存当前预设完成")
                }
            }
        }
    }

    /// 切换当前控制目标前调用：若原活跃屏有尚未落盘的预设修改，立刻使用原 `AdbClient` 在后台完成刷盘，
    /// 避免切屏取消定时器导致用户刚调好的画质丢失。
    func flushPendingPresetSaveBeforeSwitch() {
        let oldIP = adb.ip.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !oldIP.isEmpty, isConnected, !presetConfiguration.applicationIncomplete else {
            pendingPresetSave?.cancel()
            pendingPresetSave = nil
            return
        }
        let hasPending = (pendingPresetSave != nil)
            || (pendingPresetSaveDevice == oldIP && pendingPresetSaveID != nil)
        guard hasPending,
              let saveID = pendingPresetSaveID,
              pendingPresetSaveDevice == oldIP,
              multiDeviceActivePresetID(forIP: oldIP) == saveID else {
            pendingPresetSave?.cancel()
            pendingPresetSave = nil
            return
        }

        let oldClient = adb
        let oldIsHDR = currentHdrSignalState()
        pendingPresetSave?.cancel()
        pendingPresetSave = nil
        pendingPresetSaveID = nil
        pendingPresetSaveDevice = nil
        synchronizeMultiDevicePreset(id: saveID, ip: oldIP, client: oldClient, isHDR: oldIsHDR)
    }

    /// 多屏模式下活跃显示器 HDR↔SDR 切换时，按 `multiDeviceActivePresetID(forIP:)` 应用预设对应槽位（不依赖单屏引擎的 `activeDeviceIdentity`）。
    func applyMultiDeviceActivePresetSlotForHdrChange(isHDR: Bool, request: Int? = nil) {
        pendingHdrPresetSlotWork = nil
        let targetRequest = request ?? connectionIntent.generation
        guard isConnected, connectionIntent.isCurrent(targetRequest),
              !RegisterMap.isScreenOffOnline(currentValues) else { return }
        if let currentHdr = hdrLastState, currentHdr != isHDR { return }
        let identity = adb.ip
        guard let activeID = multiDeviceActivePresetID(forIP: identity),
              !presetConfiguration.applicationIncomplete,
              let preset = presetConfiguration.presets.first(where: { $0.id == activeID }) else { return }
        if isPresetOperationInFlight || hasPendingDeviceControls {
            scheduleActivePresetSlotForHdrChange(isHDR: isHDR, delay: 0.4)
            return
        }

        let slotValues = PicturePresetPlan.composePictureOnlyValues(
            values: preset.values,
            hdrValues: preset.hdrValues,
            isHDR: isHDR
        )
        guard !slotValues.isEmpty else { return }

        let presetName = preset.name
        let slotLabel = isHDR ? "HDR" : "SDR"
        let client = adb
        invalidateMediaBrightnessForExternalWrite()

        deviceQueue.async {
            let stillValid = DispatchQueue.main.sync {
                self.isConnected
                    && self.connectionIntent.isCurrent(targetRequest)
                    && self.adb.ip == identity
                    && self.multiDeviceActivePresetID(forIP: identity) == activeID
                    && !self.presetConfiguration.applicationIncomplete
            }
            guard stillValid else { return }
            let device = AdbPresetDevice(adb: client, identity: identity)
            do {
                let report = try device.apply(slotValues)
                DispatchQueue.main.async {
                    guard self.isConnected,
                          self.connectionIntent.isCurrent(targetRequest),
                          self.adb.ip == identity else { return }
                    for (k, v) in slotValues {
                        self.currentValues[k] = v
                    }
                    if let modeStr = slotValues["picture_mode"] {
                        self.currentValues.removeValue(forKey: "picture_preset_scenario")
                        if let modeInt = Int(modeStr) {
                            self.recordStablePrimaryPictureMode(modeInt, hdrState: isHDR)
                        }
                    }
                    self.reconcileCrosshairModeState()
                    self.log("[预设·\(slotLabel)] 自动应用「\(presetName)」\(slotLabel) 画质配置：\(report.summary)")
                    HUDWindow.shared.show(title: "预设：\(presetName)", value: "\(slotLabel) 配置")
                    self.forceRefreshPage("picture")
                    self.forceRefreshPage("game")
                }
            } catch {
                DispatchQueue.main.async {
                    self.log("[预设·\(slotLabel)] 自动应用「\(presetName)」\(slotLabel) 画质配置失败：\(error.localizedDescription)")
                }
            }
        }
    }

    // MARK: - 多屏指定屏幕自动任务

    /// 多屏指定屏幕任务：时段起点幂等，逐台现读每台屏自身 `picture_mode` 判定 HDR/SDR，
    /// 首次应用前按各自双槽基线捕获，按各自信号态组合下发。
    func runMultiTargetTask(_ task: ScheduledPresetTask, minute: Int) {
        guard let occurrence = PresetSchedule.occurrenceStart(task, minute: minute) else { return }
        if multiTaskAppliedOccurrence[task.id] == occurrence { return }
        guard !isPresetOperationInFlight else { return }

        let activeIP = adb.ip
        let isBaselineTask = (task.presetID == PicturePreset.baselineID)
        let preset = isBaselineTask ? nil : presetConfiguration.presets.first(where: { $0.id == task.presetID })
        if !isBaselineTask {
            guard let preset, !(preset.values.isEmpty && preset.hdrValues.isEmpty) else { return }
        }

        let targetTuples: [(ip: String, client: AdbClient, cached: [String: String], baseline: DeviceDualSlotBaseline?, prevPresetID: String?)] = task.targetIPs.compactMap { rawIP in
            let ip = rawIP.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !ip.isEmpty else { return nil }
            if ip == activeIP, isConnected {
                return (ip, adb, currentValues, multiDeviceBaseline(forIP: ip), multiDeviceActivePresetID(forIP: ip))
            }
            guard let client = sessionClients[ip],
                  let session = multiDevicePool.sessions[ip],
                  session.isConnected else { return nil }
            return (ip, client, session.currentValues, multiDeviceBaseline(forIP: ip), multiDeviceActivePresetID(forIP: ip))
        }
        guard !targetTuples.isEmpty else { return }

        // 先占位幂等标记；若最终有屏因 HDR 被延迟且尚未全部应用，会在完成回调里清除占位以便下一轮重试。
        multiTaskAppliedOccurrence[task.id] = occurrence
        let taskID = task.id
        let presetID = task.presetID
        let presetName = isBaselineTask ? "无预设" : (preset?.name ?? "预设")
        let deferWhileHDR = task.deferWhileHDR

        deviceQueue.async {
            var anyDeferred = false
            var appliedCount = 0

            for target in targetTuples {
                let wantedID: String? = isBaselineTask ? nil : presetID
                if target.prevPresetID == wantedID {
                    appliedCount += 1
                    continue
                }

                let targetIsHDR = self.resolveFreshMonitorSideHDR(client: target.client, cachedValues: target.cached)
                if deferWhileHDR, targetIsHDR {
                    anyDeferred = true
                    continue
                }

                let device = AdbPresetDevice(adb: target.client, identity: target.ip)
                if isBaselineTask {
                    guard let baseline = target.baseline, !baseline.isEmpty else { continue }
                    let composed = baseline.composed(isHDR: targetIsHDR)
                    guard !composed.isEmpty else { continue }
                    do {
                        let report = try device.apply(composed)
                        if report.ok {
                            appliedCount += 1
                            DispatchQueue.main.async {
                                self.log("[自动任务·\(self.deviceDisplayLabel(forIP: target.ip))] 应用 无预设（\(targetIsHDR ? "HDR" : "SDR")）：\(report.summary)")
                                self.setDevicePreset(ip: target.ip, id: nil)
                                self.invalidateMultiDeviceTargetPages(ip: target.ip)
                                self.syncMultiDeviceLdState(forIP: target.ip)
                            }
                        }
                    } catch {
                        DispatchQueue.main.async {
                            self.log("[自动任务·\(self.deviceDisplayLabel(forIP: target.ip))] 还原无预设失败：\(error.localizedDescription)")
                        }
                    }
                } else if let preset {
                    var currentBaseline = target.baseline
                    if target.prevPresetID == nil || currentBaseline == nil || currentBaseline?.isEmpty == true {
                        if let captured = try? device.capture(), !captured.isEmpty {
                            let updatedBase = (currentBaseline ?? DeviceDualSlotBaseline())
                                .updating(captured: captured, isHDR: targetIsHDR)
                            currentBaseline = updatedBase
                            DispatchQueue.main.async {
                                self.setDeviceBaseline(ip: target.ip, baseline: updatedBase)
                            }
                        }
                    }
                    let composed = PicturePresetPlan.composePresetValues(
                        values: preset.values,
                        hdrValues: preset.hdrValues,
                        isHDR: targetIsHDR
                    )
                    guard !composed.isEmpty else { continue }
                    do {
                        let report = try device.apply(composed)
                        if report.ok {
                            appliedCount += 1
                            DispatchQueue.main.async {
                                self.log("[自动任务·\(self.deviceDisplayLabel(forIP: target.ip))] 应用 \(presetName)（\(targetIsHDR ? "HDR" : "SDR")）：\(report.summary)")
                                self.setDevicePreset(ip: target.ip, id: presetID)
                                self.invalidateMultiDeviceTargetPages(ip: target.ip)
                                self.syncMultiDeviceLdState(forIP: target.ip)
                            }
                        }
                    } catch {
                        DispatchQueue.main.async {
                            self.log("[自动任务·\(self.deviceDisplayLabel(forIP: target.ip))] 应用 \(presetName) 失败：\(error.localizedDescription)")
                        }
                    }
                }
            }

            DispatchQueue.main.async {
                if anyDeferred || appliedCount == 0 {
                    if self.multiTaskAppliedOccurrence[taskID] == occurrence {
                        self.multiTaskAppliedOccurrence.removeValue(forKey: taskID)
                    }
                }
                self.updateHdrMemoryStatus()
                self.updateFreesyncMemoryStatus()
                self.updateAutomaticTaskStatus()
            }
        }
    }

    // MARK: - 内部辅助（仅在 deviceQueue 上调用引擎）

    /// 将捕获到的值通过纯单屏 `PresetEngine` 写入对应预设的 SDR/HDR 槽位并持久化。
    /// 必须在 `deviceQueue` 上调用。
    private func synchronizePresetValuesInEngine(
        id: String,
        identity: String,
        captured: [String: String],
        isHDR: Bool
    ) throws {
        guard !captured.isEmpty else { return }
        guard presetEngine.configuration.presets.contains(where: { $0.id == id }) else { return }
        if presetEngine.configuration.activePresetID == id,
           let engineDev = presetEngine.configuration.activeDeviceIdentity {
            try presetEngine.synchronize(
                id: id,
                device: VirtualPresetDevice(identity: engineDev, capturedValues: captured),
                isHDR: isHDR
            )
            return
        }
        let alignIdentity = presetEngine.configuration.session?.deviceIdentity ?? identity
        let alignDevice = VirtualPresetDevice(identity: alignIdentity, capturedValues: captured)
        try presetEngine.apply(id: id, device: alignDevice, isHDR: isHDR)
        try presetEngine.synchronize(id: id, device: alignDevice, isHDR: isHDR)
    }

    /// 必须在 `deviceQueue` 上调用：不触碰硬件，使单屏引擎的活跃预设与当前主控屏保持对齐。
    private func alignEngineActiveState(
        presetID: String,
        identity: String,
        baselineValues: [String: String],
        isHDR: Bool
    ) {
        guard presetEngine.configuration.session == nil
                || presetEngine.configuration.session?.deviceIdentity == identity else { return }
        let virtual = VirtualPresetDevice(identity: identity, capturedValues: baselineValues)
        try? presetEngine.apply(id: presetID, device: virtual, isHDR: isHDR)
    }

    private func invalidateMultiDeviceTargetPages(ip: String) {
        if var updated = multiDevicePool.sessions[ip] {
            updated.loadedPages.subtract(["picture", "game", "source"])
            multiDevicePool.upsert(updated)
        }
        if ip == adb.ip, isConnected {
            forceRefreshPage("picture")
            forceRefreshPage("game")
            forceRefreshPage("source")
        }
    }
}
