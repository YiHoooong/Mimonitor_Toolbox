import AppKit
import Foundation
import MimonitorPresetCore

extension AppState {
    var activePresetID: String? {
        presetConfiguration.activeDeviceIdentity == adb.ip ? presetConfiguration.activePresetID : nil
    }
    var activePresetName: String {
        presetConfiguration.presets.first { $0.id == activePresetID }?.name ?? "无预设"
    }
    var presetControlPolicy: PresetControlPolicy {
        PresetControlPolicy(configuration: presetConfiguration, deviceIdentity: adb.ip, isSwitching: isPresetBusy)
    }
    var memoriesSuspendedByPreset: Bool { presetControlPolicy.memoriesLocked }
    var effectiveHdrMemoryEnabled: Bool {
        presetControlPolicy.effectiveMemoryEnabled(savedPreference: hdrMemoryEnabled)
    }
    var effectiveFreesyncMemoryEnabled: Bool {
        presetControlPolicy.effectiveMemoryEnabled(savedPreference: freesyncMemoryEnabled)
    }
    var canRestoreBaseline: Bool {
        isConnected && presetConfiguration.baseline?.deviceIdentity == adb.ip
            && !(presetConfiguration.baseline?.values.isEmpty ?? true)
    }

    func startPresetFeatures() {
        presetConfiguration = presetEngine.configuration
        if let error = presetEngine.loadError { presetError = error; log(error) }
        presetTimer = Timer(timeInterval: 15, repeats: true) { [weak self] _ in
            self?.checkAutomaticTasks()
        }
        if let timer = presetTimer { RunLoop.main.add(timer, forMode: .common) }
        presetWakeObserver = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didWakeNotification, object: nil, queue: .main
        ) { [weak self] _ in self?.checkAutomaticTasks() }
        updateAutomaticTaskStatus()
    }

    private func currentMinute() -> Int {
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
        if let wanted, wanted.deferWhileHDR,
           HDRDetector.isHDR(pictureMode: currentValues["picture_mode"]) { return }
        let targetID = wanted?.presetID ?? presetConfiguration.session?.previousPresetID
        let targetName = presetConfiguration.presets.first { $0.id == targetID }?.name ?? "无预设"
        runPresetOperation("自动任务切换", automatic: true, refresh: true,
                           switchHUDTitle: "预设：\(targetName)") { engine, device in
            // The device queue may have been busy. Do not execute a window that already ended.
            try engine.reconcile(minute: self.currentMinute(), device: device,
                                 isHDR: HDRDetector.isHDR(pictureMode: self.currentValues["picture_mode"]))
        }
    }

    /// 多屏指定屏幕任务：时段起点幂等，向勾选且在线的屏幕逐台应用预设（不管理单屏会话/还原）。
    private func runMultiTargetTask(_ task: ScheduledPresetTask, minute: Int) {
        guard let occurrence = PresetSchedule.occurrenceStart(task, minute: minute) else { return }
        if multiTaskAppliedOccurrence[task.id] == occurrence { return }
        guard task.presetID != PicturePreset.baselineID,
              let values = presetConfiguration.presets.first(where: { $0.id == task.presetID })?.values,
              !values.isEmpty else { return }
        let targets: [(String, AdbClient)] = task.targetIPs.compactMap { ip in
            guard let client = sessionClients[ip],
                  let session = multiDevicePool.sessions[ip], session.isConnected else { return nil }
            if task.deferWhileHDR,
               HDRDetector.isHDR(pictureMode: session.currentValues["picture_mode"]) { return nil }
            return (ip, client)
        }
        guard !targets.isEmpty else { return }  // 全离线或全被 HDR 延迟：下一轮再判断
        multiTaskAppliedOccurrence[task.id] = occurrence
        let name = presetConfiguration.presets.first { $0.id == task.presetID }?.name ?? "预设"
        let presetID = task.presetID
        deviceQueue.async {
            for (ip, client) in targets {
                let device = AdbPresetDevice(adb: client, identity: ip)
                do {
                    let report = try device.apply(values)
                    DispatchQueue.main.async {
                        self.log("[自动任务·\(ip)] 应用 \(name)：\(report.summary)")
                        self.setDevicePreset(ip: ip, id: presetID)
                        var updated = self.multiDevicePool.sessions[ip] ?? DeviceSession(ip: ip)
                        updated.loadedPages.subtract(["picture", "game", "source"])
                        self.multiDevicePool.upsert(updated)
                    }
                } catch {
                    DispatchQueue.main.async {
                        self.log("[自动任务·\(ip)] 应用 \(name) 失败：\(error.localizedDescription)")
                    }
                }
            }
        }
    }

    func createPreset(name: String) {
        runPresetOperation("新建预设", navigateToPicture: true) { engine, device in
            guard let device else { throw PresetError("请先连接显示器") }
            try engine.create(name: name, device: device)
        }
    }
    func applyPreset(id: String, edit: Bool = false) {
        if edit && activePresetID == id && !isPresetOperationInFlight && !presetConfiguration.applicationIncomplete {
            requestedPage = .picture
            return
        }
        let name = presetConfiguration.presets.first { $0.id == id }?.name ?? "预设"
        runPresetOperation("应用预设", refresh: true, navigateToPicture: edit,
                           switchHUDTitle: "预设：\(name)") { engine, device in
            guard let device else { throw PresetError("请先连接显示器") }
            try engine.apply(id: id, device: device)
        }
    }
    /// 把预设应用到指定屏幕集合（仅多屏模式）：活跃屏走引擎（保留基线/自动保存），其余屏直写并记录“当前预设”。
    func applyPresetToDevices(id: String, ips: [String]) {
        guard multiDeviceModeEnabled else {
            if ips.contains(adb.ip) { applyPreset(id: id) }
            return
        }
        guard let preset = presetConfiguration.presets.first(where: { $0.id == id }) else { return }
        let values = preset.values
        let wantsActive = ips.contains(adb.ip)
        let others: [(String, AdbClient)] = ips.compactMap { ip in
            guard ip != adb.ip, let client = sessionClients[ip],
                  multiDevicePool.sessions[ip]?.isConnected == true else { return nil }
            return (ip, client)
        }
        for (ip, _) in others { setDevicePreset(ip: ip, id: id) }
        if wantsActive, isConnected {
            applyPreset(id: id)   // 引擎路径，完成时会同步活跃屏标记
        }
        guard !others.isEmpty else { return }
        let name = preset.name
        let needBaselineIPs = others.map(\.0).filter { deviceBaselines[$0] == nil }
        deviceQueue.async {
            // 首次向非活跃屏写入预设前，捕获它当前状态作为「无预设」基线，供之后按屏还原。
            for (ip, client) in others where needBaselineIPs.contains(ip) {
                let d = AdbPresetDevice(adb: client, identity: ip)
                if let base = try? d.capture(), !base.isEmpty {
                    DispatchQueue.main.async { self.setDeviceBaseline(ip: ip, values: base) }
                }
            }
            for (ip, client) in others {
                let device = AdbPresetDevice(adb: client, identity: ip)
                do {
                    let report = try device.apply(values)
                    DispatchQueue.main.async {
                        self.log("[预设·\(ip)] 应用 \(name)：\(report.summary)")
                        var updated = self.multiDevicePool.sessions[ip] ?? DeviceSession(ip: ip)
                        updated.loadedPages.subtract(["picture", "game", "source"])
                        self.multiDevicePool.upsert(updated)
                    }
                } catch {
                    DispatchQueue.main.async {
                        self.log("[预设·\(ip)] 应用 \(name) 失败：\(error.localizedDescription)")
                    }
                }
            }
        }
    }

    /// 把预设应用到指定屏幕集合...（多屏「无预设」按屏还原）。
    func restoreBaselineToDevices(ips: [String]) {
        guard multiDeviceModeEnabled else {
            if ips.contains(adb.ip) || ips.isEmpty { restoreBaseline() }
            return
        }
        if ips.contains(adb.ip), isConnected { restoreBaseline() }  // 活跃屏走引擎基线
        let others = ips.filter { $0 != adb.ip }
        let targets: [(String, AdbClient, [String: String])] = others.compactMap { ip in
            guard let client = sessionClients[ip], multiDevicePool.sessions[ip]?.isConnected == true,
                  let base = deviceBaselines[ip], !base.isEmpty else { return nil }
            return (ip, client, base)
        }
        for ip in others { setDevicePreset(ip: ip, id: nil) }
        guard !targets.isEmpty else { return }
        deviceQueue.async {
            for (ip, client, base) in targets {
                let device = AdbPresetDevice(adb: client, identity: ip)
                do {
                    let report = try device.apply(base)
                    DispatchQueue.main.async {
                        self.log("[无预设·\(ip)] 还原基线：\(report.summary)")
                        var updated = self.multiDevicePool.sessions[ip] ?? DeviceSession(ip: ip)
                        updated.loadedPages.subtract(["picture", "game", "source"])
                        self.multiDevicePool.upsert(updated)
                    }
                } catch {
                    DispatchQueue.main.async {
                        self.log("[无预设·\(ip)] 还原基线失败：\(error.localizedDescription)")
                    }
                }
            }
        }
    }
    func restoreBaseline(edit: Bool = false) {
        if edit && isConnected && activePresetID == nil && !isPresetOperationInFlight
            && !presetConfiguration.applicationIncomplete {
            requestedPage = .picture
            return
        }
        runPresetOperation("应用无预设", refresh: true, navigateToPicture: edit,
                           switchHUDTitle: "预设：无预设") { engine, device in
            guard let device else { throw PresetError("请先连接显示器") }
            try engine.restore(device: device)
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
        let hudTitle = presetConfiguration.activePresetID == id ? "预设：无预设" : nil
        runPresetOperation("删除预设", refresh: true, switchHUDTitle: hudTitle) { engine, device in
            try engine.delete(id: id, device: device)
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

    private func schedulePresetSave(id: String, request: Int, revision: Int, delay: TimeInterval) {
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
            self.runPresetOperation("自动保存当前预设", automatic: true, flushAutosave: false) { engine, device in
                guard let device else { throw PresetError("显示器暂不可用，待连接恢复后保存") }
                try engine.synchronize(id: id, device: device)
            }
        }
        pendingPresetSave = save
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: save)
    }

    private func runPresetOperation(_ label: String, automatic: Bool = false, refresh: Bool = false,
                                    navigateToPicture: Bool = false, flushAutosave: Bool = true,
                                    switchHUDTitle: String? = nil,
                                    operation: @escaping (PresetEngine, AdbPresetDevice?) throws -> Void) {
        guard !isPresetOperationInFlight else { return }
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
        mediaBrightnessExternalWriteEpoch &+= 1
        mediaBrightnessPreview = nil
        mediaBrightnessHardware = nil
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
                            try self.presetEngine.synchronize(id: saveID, device: device)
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
