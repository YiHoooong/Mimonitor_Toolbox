import AppKit
import Foundation
import MimonitorPresetCore

extension AppState {
    var activePresetID: String? {
        if multiDeviceModeEnabled {
            return multiDeviceActivePresetID(forIP: adb.ip)
        }
        return presetConfiguration.activeDeviceIdentity == adb.ip ? presetConfiguration.activePresetID : nil
    }
    var activePresetName: String {
        presetConfiguration.presets.first { $0.id == activePresetID }?.name ?? "无预设"
    }
    var activePresetHdrSlot: String? {
        guard let isHDR = hdrLastState else { return nil }
        return isHDR ? "HDR" : "SDR"
    }
    var activePresetBannerText: String {
        let name = activePresetName
        if let slot = activePresetHdrSlot {
            return "当前使用的预设「\(name)」· \(slot)，画质改动将保存到 \(slot) 配置"
        }
        return "当前使用的预设「\(name)」，修改的内容将保存到预设"
    }
    var presetControlPolicy: PresetControlPolicy {
        PresetControlPolicy(configuration: presetConfiguration, deviceIdentity: adb.ip, isSwitching: isPresetBusy)
    }
    var memoriesSuspendedByPreset: Bool {
        if multiDeviceModeEnabled {
            return activePresetID != nil || isPresetBusy || presetConfiguration.applicationIncomplete
        }
        return presetControlPolicy.memoriesLocked
    }
    var effectiveHdrMemoryEnabled: Bool {
        hdrMemoryEnabled && !memoriesSuspendedByPreset
    }
    var effectiveHdrPictureModeFollowEnabled: Bool {
        hdrPictureModeFollowEnabled && !memoriesSuspendedByPreset
    }
    var effectiveFreesyncMemoryEnabled: Bool {
        freesyncMemoryEnabled && !memoriesSuspendedByPreset
    }
    var canRestoreBaseline: Bool {
        if multiDeviceModeEnabled {
            return canRestoreMultiDeviceBaseline
        }
        return isConnected && presetConfiguration.baseline?.deviceIdentity == adb.ip
            && !(presetConfiguration.baseline?.isEmpty ?? true)
    }

    func startPresetFeatures() {
        presetConfiguration = presetEngine.configuration
        if let error = presetEngine.loadError { presetError = error; log(error) }
        if multiDeviceModeEnabled {
            seedMultiDevicePresetStateOnStartup()
        }
        presetTimer = Timer(timeInterval: 15, repeats: true) { [weak self] _ in
            self?.checkAutomaticTasks()
        }
        if let timer = presetTimer { RunLoop.main.add(timer, forMode: .common) }
        presetWakeObserver = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didWakeNotification, object: nil, queue: .main
        ) { [weak self] _ in self?.checkAutomaticTasks() }
        updateAutomaticTaskStatus()
    }

    func currentMinute() -> Int {
        let parts = Calendar.current.dateComponents([.hour, .minute], from: Date())
        return (parts.hour ?? 0) * 60 + (parts.minute ?? 0)
    }

    func updateAutomaticTaskStatus() {
        let wanted = PresetSchedule.activeTask(presetConfiguration.tasks, minute: currentMinute())
        if multiDeviceModeEnabled, let wanted, !wanted.targetIPs.isEmpty {
            let name = presetConfiguration.presets.first { $0.id == wanted.presetID }?.name ?? "无预设"
            automaticTaskStatus = "当前时段：\(wanted.start)–\(wanted.end) · \(name)（指定 \(wanted.targetIPs.count) 屏）"
        } else if let session = presetConfiguration.session, session.deviceIdentity != adb.ip, isConnected {
            automaticTaskStatus = "等待原显示器 \(session.deviceIdentity)，不会向当前设备还原"
        } else if let wanted {
            let name = presetConfiguration.presets.first { $0.id == wanted.presetID }?.name ?? "无预设"
            let waiting = isConnected ? "" : "，等待连接显示器"
            automaticTaskStatus = "当前时段：\(wanted.start)–\(wanted.end) · \(name)\(waiting)"
        } else if presetConfiguration.session != nil {
            automaticTaskStatus = isConnected ? "时段已结束，等待返回原预设" : "时段已结束，连接后返回原预设"
        } else { automaticTaskStatus = "当前没有任务生效" }
    }

    func checkAutomaticTasks() {
        updateAutomaticTaskStatus()
        guard isConnected, !isPresetOperationInFlight, presetEngine.loadError == nil else { return }
        if pendingPresetSave == nil, let id = pendingPresetSaveID, activePresetID == id,
           pendingPresetSaveDevice == adb.ip,
           !presetConfiguration.applicationIncomplete {
            schedulePresetSave(id: id, request: connectionIntent.generation, revision: pictureEditRevision, delay: 1.2)
        }
        let minute = currentMinute()
        let wanted = PresetSchedule.activeTask(presetConfiguration.tasks, minute: minute)
        // 多屏 + 指定屏幕：到点向这些在线屏幕扇出，不走单屏会话/还原逻辑；未指定则跳过（多屏无“当前屏”回退）。
        if multiDeviceModeEnabled, let wanted {
            if wanted.targetIPs.isEmpty { return }
            runMultiTargetTask(wanted, minute: minute)
            return
        }
        if let session = presetConfiguration.session, session.deviceIdentity != adb.ip { return }
        if let wanted {
            if presetConfiguration.session?.taskID == wanted.id,
               presetConfiguration.session?.appliedTargetID == wanted.presetID,
               presetConfiguration.session?.occurrenceStart == PresetSchedule.occurrenceStart(wanted, minute: minute),
               !presetConfiguration.applicationIncomplete { return }
        } else if presetConfiguration.session == nil { return }
        let isHDR = currentHdrSignalState()
        if let wanted, wanted.deferWhileHDR, isHDR { return }
        let targetID = wanted?.presetID ?? presetConfiguration.session?.previousPresetID
        let targetName = presetConfiguration.presets.first { $0.id == targetID }?.name ?? "无预设"
        runPresetOperation("自动任务切换", automatic: true, refresh: true,
                           switchHUDTitle: "预设：\(targetName)") { engine, device in
            // The device queue may have been busy. Do not execute a window that already ended.
            try engine.reconcile(minute: self.currentMinute(), device: device, isHDR: isHDR)
        }
    }

    func createPreset(name: String) {
        let isHDR = currentHdrSignalState()
        runPresetOperation("新建预设", navigateToPicture: true) { engine, device in
            guard let device else { throw PresetError("请先连接显示器") }
            try engine.create(name: name, device: device, isHDR: isHDR)
        }
    }

    /// UI 统一应用预设入口：单屏走纯单屏路径，多屏委托给 `AppState+MultiDevicePresets.swift`。
    func applyPresetFromUI(id: String, edit: Bool = false) {
        if multiDeviceModeEnabled {
            applyMultiDevicePresetFromUI(id: id, edit: edit)
        } else {
            applyPreset(id: id, edit: edit)
        }
    }

    /// UI 统一还原「无预设」入口：单屏走纯单屏路径，多屏委托给 `AppState+MultiDevicePresets.swift`。
    func restoreBaselineFromUI(edit: Bool = false) {
        if multiDeviceModeEnabled {
            restoreMultiDeviceBaselineFromUI(edit: edit)
        } else {
            restoreBaseline(edit: edit)
        }
    }

    func applyPreset(id: String, edit: Bool = false) {
        if edit && activePresetID == id && !isPresetOperationInFlight && !presetConfiguration.applicationIncomplete {
            requestedPage = .picture
            return
        }
        let isHDR = currentHdrSignalState()
        let name = presetConfiguration.presets.first { $0.id == id }?.name ?? "预设"
        runPresetOperation("应用预设", refresh: true, navigateToPicture: edit,
                           switchHUDTitle: "预设：\(name)") { engine, device in
            guard let device else { throw PresetError("请先连接显示器") }
            try engine.apply(id: id, device: device, isHDR: isHDR)
        }
    }

    func restoreBaseline(edit: Bool = false) {
        if edit && isConnected && activePresetID == nil && !isPresetOperationInFlight
            && !presetConfiguration.applicationIncomplete {
            requestedPage = .picture
            return
        }
        let isHDR = currentHdrSignalState()
        runPresetOperation("应用无预设", refresh: true, navigateToPicture: edit,
                           switchHUDTitle: "预设：无预设") { engine, device in
            guard let device else { throw PresetError("请先连接显示器") }
            try engine.restore(device: device, isHDR: isHDR)
        }
    }
    func renamePreset(id: String, name: String) {
        runPresetOperation("重命名预设") { engine, _ in try engine.rename(id: id, name: name) }
    }
    func setPresetMenuBarVisibility(id: String, visible: Bool) {
        runPresetOperation("更新预设菜单栏显示") { engine, _ in
            try engine.setMenuBarVisibility(id: id, visible: visible)
        }
    }
    func deletePreset(id: String) {
        if multiDeviceModeEnabled {
            deleteMultiDevicePreset(id: id)
            return
        }
        let isHDR = currentHdrSignalState()
        let hudTitle = presetConfiguration.activePresetID == id ? "预设：无预设" : nil
        runPresetOperation("删除预设", refresh: true, switchHUDTitle: hudTitle) { engine, device in
            try engine.delete(id: id, device: device, isHDR: isHDR)
        }
    }
    func saveAutomaticTask(_ task: ScheduledPresetTask) {
        runPresetOperation("保存自动任务") { engine, _ in try engine.saveTask(task) }
    }
    func deleteAutomaticTask(id: String) {
        runPresetOperation("删除自动任务") { engine, _ in try engine.deleteTask(id: id) }
    }
    func moveAutomaticTask(id: String, offset: Int) {
        runPresetOperation("调整任务顺序") { engine, _ in try engine.moveTask(id: id, offset: offset) }
    }

    /// Every picture write (including hotkeys and menu-bar controls) goes through this path.
    /// Capture the preset identity NOW, not when the delayed readback eventually runs.
    func runPictureChange(delay: TimeInterval = 1.2, completion: (() -> Void)? = nil, _ work: @escaping () -> Void) {
        guard isConnected, !isPresetBusy, !presetConfiguration.applicationIncomplete else { completion?(); return }
        let request = connectionIntent.generation
        let identity = adb.ip
        let presetID = activePresetID
        pictureEditRevision &+= 1
        let revision = pictureEditRevision
        if presetID != nil { pendingPresetSaveID = presetID; pendingPresetSaveDevice = identity }
        pendingPresetSave?.cancel()
        pendingPresetSave = nil
        deviceQueue.async {
            let current = DispatchQueue.main.sync {
                self.isConnected && self.connectionIntent.isCurrent(request) && self.adb.ip == identity
            }
            guard current else { DispatchQueue.main.async { completion?() }; return }
            self.adb.transaction(work)
            self.pictureSettleUntil = Date().addingTimeInterval(delay)
            DispatchQueue.main.async {
                if self.connectionIntent.isCurrent(request), self.adb.ip == identity,
                   self.activePresetID == presetID, self.pictureEditRevision == revision,
                   !self.isPresetBusy, let presetID {
                    self.schedulePresetSave(id: presetID, request: request, revision: revision, delay: delay)
                }
                completion?()
            }
        }
    }

    func schedulePresetSave(id: String, request: Int, revision: Int, delay: TimeInterval) {
        let save = DispatchWorkItem { [weak self] in
            guard let self else { return }
            self.pendingPresetSave = nil
            guard self.isConnected,
                  self.connectionIntent.isCurrent(request), self.activePresetID == id,
                  self.pictureEditRevision == revision, !self.presetConfiguration.applicationIncomplete else { return }
            if self.hasPendingDeviceControls || self.isPresetOperationInFlight {
                self.schedulePresetSave(id: id, request: request, revision: revision, delay: 0.5)
                return
            }
            let isHDR = self.currentHdrSignalState()
            if self.multiDeviceModeEnabled {
                self.synchronizeMultiDevicePreset(id: id, ip: self.adb.ip, client: self.adb, isHDR: isHDR)
                return
            }
            self.runPresetOperation("自动保存当前预设", automatic: true, flushAutosave: false) { engine, device in
                guard let device else { throw PresetError("显示器暂不可用，待连接恢复后保存") }
                try engine.synchronize(id: id, device: device, isHDR: isHDR)
            }
        }
        pendingPresetSave = save
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: save)
    }

    /// HDR <-> SDR 切换时防抖应用当前活跃预设的对应画面槽位（跳过 FreeSync/声音等共享键，不触发自动保存）。
    func scheduleActivePresetSlotForHdrChange(isHDR: Bool, delay: TimeInterval = 0.65) {
        cancelPendingHdrPresetSlotApply()
        let request = connectionIntent.generation
        let work = DispatchWorkItem { [weak self] in
            self?.applyActivePresetSlotForHdrChange(isHDR: isHDR, request: request)
        }
        pendingHdrPresetSlotWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    func applyActivePresetSlotForHdrChange(isHDR: Bool, request: Int? = nil) {
        if multiDeviceModeEnabled {
            applyMultiDeviceActivePresetSlotForHdrChange(isHDR: isHDR, request: request)
            return
        }
        pendingHdrPresetSlotWork = nil
        let targetRequest = request ?? connectionIntent.generation
        guard isConnected, connectionIntent.isCurrent(targetRequest),
              !RegisterMap.isScreenOffOnline(currentValues) else { return }
        if let currentHdr = hdrLastState, currentHdr != isHDR { return }
        guard let activeID = activePresetID, !presetConfiguration.applicationIncomplete else { return }
        if isPresetOperationInFlight || hasPendingDeviceControls {
            scheduleActivePresetSlotForHdrChange(isHDR: isHDR, delay: 0.4)
            return
        }

        let identity = adb.ip
        let presetName = activePresetName
        let slotLabel = isHDR ? "HDR" : "SDR"
        invalidateMediaBrightnessForExternalWrite()

        deviceQueue.async {
            let stillValid = DispatchQueue.main.sync {
                self.isConnected && self.connectionIntent.isCurrent(targetRequest)
                    && self.adb.ip == identity && self.activePresetID == activeID
                    && !self.presetConfiguration.applicationIncomplete
            }
            guard stillValid else { return }
            let device = AdbPresetDevice(adb: self.adb, identity: identity)
            guard let slotValues = self.presetEngine.activePictureSlotValues(forDeviceIdentity: identity, isHDR: isHDR),
                  !slotValues.isEmpty else { return }
            do {
                let report = try self.adb.transaction {
                    try self.presetEngine.applyActivePictureSlot(isHDR: isHDR, device: device)
                }
                DispatchQueue.main.async {
                    guard self.isConnected, self.connectionIntent.isCurrent(targetRequest),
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
                    let summary = report?.summary ?? "完成"
                    self.log("[预设·\(slotLabel)] 自动应用「\(presetName)」\(slotLabel) 画质配置：\(summary)")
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

    private func runPresetOperation(_ label: String, automatic: Bool = false, refresh: Bool = false,
                                    navigateToPicture: Bool = false, flushAutosave: Bool = true,
                                    switchHUDTitle: String? = nil,
                                    operation: @escaping (PresetEngine, AdbPresetDevice?) throws -> Void) {
        guard !isPresetOperationInFlight else { return }
        cancelPendingHdrModeFollow()
        cancelPendingHdrPresetSlotApply()
        let isHDR = currentHdrSignalState()
        let request = connectionIntent.generation
        let identity = adb.ip
        let connected = isConnected
        let saveID = pendingPresetSaveDevice == identity ? pendingPresetSaveID : nil
        pendingPresetSave?.cancel()
        pendingPresetSave = nil
        if saveID != nil { pendingPresetSaveID = nil; pendingPresetSaveDevice = nil }
        isPresetOperationInFlight = true
        isPresetBusy = refresh || navigateToPicture
        presetOperationText = label
        // 预设/自动任务直接写 JNI+settings，不走 setPictureSlider，
        // 所以这里丢掉背光预览，下次亮度键以新的设备值为准。
        invalidateMediaBrightnessForExternalWrite()
        if refresh || navigateToPicture { invalidatePictureRefreshesForPreset() }
        let hudToken = switchHUDTitle.map { HUDWindow.shared.beginOperation(title: $0) }
        updateHdrMemoryStatus()
        updateFreesyncMemoryStatus()

        deviceQueue.async {
            let current = DispatchQueue.main.sync {
                self.isConnected && self.connectionIntent.isCurrent(request) && self.adb.ip == identity
            }
            let device = connected && current ? AdbPresetDevice(adb: self.adb, identity: identity) : nil
            var reports: [PresetApplyReport] = []
            self.presetEngine.onReport = { reports.append($0) }
            var errorText: String?
            var savedEdits = saveID == nil
            do {
                try self.adb.transaction {
                    if device != nil, Date() < self.pictureSettleUntil {
                        Thread.sleep(until: self.pictureSettleUntil)
                    }
                    if flushAutosave, let saveID, let device {
                        // Never save mixed values from a failed application into the original preset.
                        if !self.presetEngine.configuration.applicationIncomplete {
                            do {
                                try self.presetEngine.synchronize(id: saveID, device: device, isHDR: isHDR)
                            } catch {
                                DispatchQueue.main.async {
                                    self.log("切换前保存当前预设失败（继续执行）：\(error.localizedDescription)")
                                }
                            }
                        }
                        savedEdits = true
                    }
                    try operation(self.presetEngine, device)
                    if !flushAutosave { savedEdits = true }
                }
            } catch { errorText = error.localizedDescription }
            self.presetEngine.onReport = nil
            let configuration = self.presetEngine.configuration

            DispatchQueue.main.async {
                self.presetConfiguration = configuration
                self.syncActivePresetMark()
                self.isPresetOperationInFlight = false
                self.isPresetBusy = false
                self.presetOperationText = ""
                self.updateHdrMemoryStatus()
                self.updateFreesyncMemoryStatus()
                self.updateAutomaticTaskStatus()
                if !savedEdits, let saveID,
                   configuration.activePresetID == saveID, configuration.activeDeviceIdentity == identity,
                   self.pendingPresetSaveID == nil || (self.pendingPresetSaveID == saveID && self.pendingPresetSaveDevice == identity) {
                    self.pendingPresetSaveID = saveID
                    self.pendingPresetSaveDevice = identity
                    if self.pendingPresetSave == nil, self.isConnected, self.adb.ip == identity,
                       !configuration.applicationIncomplete {
                        self.schedulePresetSave(id: saveID, request: self.connectionIntent.generation, revision: self.pictureEditRevision, delay: 3)
                    }
                }
                if let errorText {
                    if !automatic || errorText != self.lastAutomaticTaskError {
                        self.log("\(label)失败：\(errorText)")
                    }
                    if automatic { self.lastAutomaticTaskError = errorText }
                    else { self.presetError = errorText }
                } else {
                    self.lastAutomaticTaskError = ""
                    self.log("\(label)完成")
                    for report in reports {
                        self.log(report.summary)
                        for skipped in report.skipped { self.log("跳过：\(skipped)") }
                    }
                    if navigateToPicture, self.connectionIntent.isCurrent(request), self.isConnected {
                        self.requestedPage = .picture
                    }
                }
                if refresh, self.isConnected, self.connectionIntent.isCurrent(request) {
                    self.forceRefreshPage("picture")
                    self.forceRefreshPage("game")
                    self.forceRefreshPage("source")
                }
                if let hudToken {
                    let result = HUDOperationResult.completion(
                        isCurrentConnection: self.isConnected && self.connectionIntent.isCurrent(request) && self.adb.ip == identity,
                        hasError: errorText != nil, verifiedApplications: reports.map { $0.ok })
                    HUDWindow.shared.finishOperation(token: hudToken, result: result,
                                                    title: result == .success ? "预设：\(self.activePresetName)" : nil)
                }
                if !automatic { self.checkAutomaticTasks() }
            }
        }
    }
}
