import Foundation
import MimonitorPresetCore

extension AppState {
    // MARK: - 显示器侧 HDR 判定策略

    /// 多显示器场景（已连 ≥2 台显示器，或 Mac 接入 ≥2 块外接屏）下必须严格按各显示器自身
    /// `picture_mode` 判定 HDR/SDR，禁止使用主机全局 EDR 避免跨屏互相污染。
    var isMonitorSideHDRDetectionActive: Bool {
        MultiDeviceSlotPolicy.shouldUseMonitorSideHDR(
            multiDeviceModeEnabled: multiDeviceModeEnabled,
            connectedDeviceCount: connectedDeviceCount,
            externalDisplayCount: HDRDetector.externalDisplayCount()
        )
    }

    /// 活跃显示器严格按自身 `picture_mode` 判定的当前 HDR 信号状态。
    func monitorSideActiveHdrSignalState() -> Bool {
        let modeText = activePictureSceneMode.map(String.init) ?? currentValues["picture_mode"]
        if let modeText, !modeText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return HDRDetector.monitorSideHDR(pictureMode: modeText)
        }
        return hdrLastState ?? false
    }

    /// 当处于显示器侧 HDR 判定模式、且活跃屏尚未读到 `picture_mode` 时，发起一次轻量回读。
    func probeActiveMonitorPictureModeForHDR() {
        guard isConnected, !adb.ip.isEmpty else { return }
        let request = connectionIntent.generation
        let identity = adb.ip
        let client = adb
        runBackground {
            var fetched: [String: String] = [:]
            if client.isDaemonMode,
               let q = try? client.daemonQuery(settingsKeys: ["picture_mode", "picture_preset_scenario", "power_picture_off"]) {
                for (k, v) in q.settings where !v.isEmpty && v != "null" && v != "N/A" {
                    fetched[k] = v
                }
            }
            if fetched["picture_mode"] == nil {
                let raw = client.settingsGet("picture_mode").trimmingCharacters(in: .whitespacesAndNewlines)
                if !raw.isEmpty && raw != "null" && raw != "N/A" {
                    fetched["picture_mode"] = raw
                }
            }
            guard !fetched.isEmpty else { return }
            DispatchQueue.main.async {
                guard !self.shuttingDown,
                      self.isConnected,
                      self.connectionIntent.isCurrent(request),
                      self.adb.ip == identity else { return }
                var changed = false
                for (k, v) in fetched where self.currentValues[k] != v {
                    self.currentValues[k] = v
                    changed = true
                }
                if changed || self.hdrLastState == nil {
                    self.pollHdrState(force: false)
                }
            }
        }
    }

    /// 解析某台显示器快照的生效场景模式（非 0 的 `picture_preset_scenario` 优先，否则退回 `picture_mode`）。
    static func resolveSessionPictureSceneMode(_ values: [String: String]) -> Int? {
        if let rawScenario = values["picture_preset_scenario"]?.trimmingCharacters(in: .whitespacesAndNewlines),
           let scenario = Int(rawScenario), scenario != 0 {
            return scenario
        }
        guard let rawMode = values["picture_mode"]?.trimmingCharacters(in: .whitespacesAndNewlines) else {
            return nil
        }
        return Int(rawMode)
    }

    /// 后台线程安全：解析目标显示器自身的 HDR 状态（优先使用其会话缓存的 `picture_mode` / `hdrLastState`，
    /// 缺失时现读目标屏的 `picture_mode`，绝不使用全局 `HDRDetector.hostSideHDRState()`）。
    func resolveTargetMonitorSideHDR(session: DeviceSession, client: AdbClient) -> Bool {
        if let mode = Self.resolveSessionPictureSceneMode(session.currentValues) {
            return HDRDetector.monitorSideHDR(pictureMode: String(mode))
        }
        if let cached = session.hdrLastState {
            return cached
        }
        return resolveFreshMonitorSideHDR(client: client, cachedValues: session.currentValues)
    }

    /// 后台线程安全：强制现读目标显示器的 `picture_mode` 判定 HDR（用于预设应用、基线还原与自动任务），
    /// 读取失败时回退到缓存的 `picture_mode`，绝不使用全局 `HDRDetector.hostSideHDRState()`。
    func resolveFreshMonitorSideHDR(client: AdbClient, cachedValues: [String: String]) -> Bool {
        var freshMode: String?
        if client.isDaemonMode,
           let q = try? client.daemonQuery(settingsKeys: ["picture_mode", "picture_preset_scenario"]) {
            if let rawScenario = q.settings["picture_preset_scenario"]?.trimmingCharacters(in: .whitespacesAndNewlines),
               let scenario = Int(rawScenario), scenario != 0 {
                freshMode = String(scenario)
            } else if let rawMode = q.settings["picture_mode"]?.trimmingCharacters(in: .whitespacesAndNewlines),
                      !rawMode.isEmpty, rawMode != "null", rawMode != "N/A" {
                freshMode = rawMode
            }
        }
        if freshMode == nil {
            let raw = client.settingsGet("picture_mode").trimmingCharacters(in: .whitespacesAndNewlines)
            if !raw.isEmpty && raw != "null" && raw != "N/A" {
                freshMode = raw
            }
        }
        if let freshMode {
            return HDRDetector.monitorSideHDR(pictureMode: freshMode)
        }
        if let cachedMode = Self.resolveSessionPictureSceneMode(cachedValues) {
            return HDRDetector.monitorSideHDR(pictureMode: String(cachedMode))
        }
        return HDRDetector.monitorSideHDR(pictureMode: cachedValues["picture_mode"])
    }

    // MARK: - 后台连接会话初始探测 & Daemon 实时监听

    /// 后台连接成功（`switchTo == false`）后立即探测一次初始状态：
    /// 填充 `picture_mode` / `picture_preset_scenario` / `power_picture_off`、`hdrLastState`、
    /// `hdrLastKnownPrimaryMode`，并推送该设备独立的 `ld_memory.properties` 暂停标志。
    func probeInitialSessionState(ip: String, client: AdbClient) {
        let keys = ["picture_mode", "picture_preset_scenario", "power_picture_off"]
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            guard let self else { return }
            var values: [String: String] = [:]
            if client.isDaemonMode,
               let q = try? client.daemonQuery(settingsKeys: keys) {
                for key in keys {
                    if let v = q.settings[key], !v.isEmpty, v != "null", v != "N/A" {
                        values[key] = v
                    }
                }
            }
            if values.isEmpty {
                values = client.settingsGetBatch(keys)
            }

            DispatchQueue.main.async {
                guard !self.shuttingDown,
                      self.multiDeviceModeEnabled,
                      self.sessionClients[ip] === client,
                      var session = self.multiDevicePool.sessions[ip],
                      session.isConnected else { return }
                for (k, v) in values {
                    session.currentValues[k] = v
                }
                if !RegisterMap.isScreenOffOnline(session.currentValues) {
                    let modeInt = Self.resolveSessionPictureSceneMode(session.currentValues)
                    let modeText = modeInt.map(String.init) ?? session.currentValues["picture_mode"]
                    if let modeText, !modeText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        let isHDR = HDRDetector.monitorSideHDR(pictureMode: modeText)
                        session.hdrLastState = isHDR
                        session.hdrStateSource = "显示器模式"
                        if let modeInt,
                           RegisterMap.isHDRPictureMode(String(modeInt)) == isHDR,
                           let primary = RegisterMap.primaryPictureMode(for: modeInt) {
                            session.hdrLastKnownPrimaryMode = primary
                        }
                    }
                }
                self.multiDevicePool.upsert(session)
                self.syncMultiDeviceLdState(forIP: ip, force: true)
            }
        }
    }

    /// 处理非活跃已连显示器的实时 Daemon 推送事件（主线程调用）。
    func handleMultiDeviceDaemonEvent(ip: String, key: String, value: String) {
        guard !shuttingDown, multiDeviceModeEnabled, !isPresetBusy else { return }
        guard let client = sessionClients[ip],
              var session = multiDevicePool.sessions[ip],
              session.isConnected else { return }

        let sinceWrite = ProcessInfo.processInfo.systemUptime - client.lastLocalWriteUptime
        if sinceWrite < 1.6 { return }

        if key.hasPrefix("jni:") {
            let jniKey = String(key.dropFirst("jni:".count))
            session.currentValues[jniKey] = value
        } else {
            session.currentValues[key] = value
            if key == "picture_mode" {
                session.currentValues.removeValue(forKey: "picture_preset_scenario")
            }
        }

        let pages = RegisterMap.classifyWatchedKeyPages(key)
        if !pages.isEmpty {
            session.loadedPages.subtract(pages)
        }
        multiDevicePool.upsert(session)

        if key == "picture_mode" {
            evaluateMultiDeviceHdrTransition(ip: ip)
        } else if key == "jni:g_video__picture_mode" {
            // JNI 推送为 MTK 内部枚举，不能直接覆盖小米侧 picture_mode；回读一次 settings picture_mode 再评估。
            DispatchQueue.global(qos: .userInitiated).async { [weak self] in
                guard let self else { return }
                let raw = client.settingsGet("picture_mode").trimmingCharacters(in: .whitespacesAndNewlines)
                guard !raw.isEmpty, raw != "null", raw != "N/A" else { return }
                DispatchQueue.main.async {
                    guard !self.shuttingDown,
                          self.multiDeviceModeEnabled,
                          ip != self.adb.ip,
                          self.sessionClients[ip] === client,
                          var latest = self.multiDevicePool.sessions[ip],
                          latest.isConnected else { return }
                    latest.currentValues["picture_mode"] = raw
                    latest.currentValues.removeValue(forKey: "picture_preset_scenario")
                    self.multiDevicePool.upsert(latest)
                    self.evaluateMultiDeviceHdrTransition(ip: ip)
                }
            }
        }
    }

    /// 评估非活跃已连显示器是否发生 HDR↔SDR 切换，并在 0.65s 防抖后执行对应联动：
    /// 1) 若该屏激活了预设：套用该预设对应槽位的画质参数；
    /// 2) 否则若处于同步模式且为主控屏同步目标，且主控屏已记录对应槽位改动：套用主控屏对应槽位参数；
    /// 3) 否则执行 HDR 模式组跟随与电脑端精密控光记忆。
    func evaluateMultiDeviceHdrTransition(ip: String) {
        guard !shuttingDown, multiDeviceModeEnabled, !isPresetBusy else { return }
        guard ip != adb.ip else { return }
        guard var session = multiDevicePool.sessions[ip], session.isConnected else { return }
        guard !RegisterMap.isScreenOffOnline(session.currentValues) else { return }

        let modeInt = Self.resolveSessionPictureSceneMode(session.currentValues)
        let modeText = modeInt.map(String.init) ?? session.currentValues["picture_mode"]
        guard let modeText, !modeText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }

        let newIsHDR = HDRDetector.monitorSideHDR(pictureMode: modeText)
        let oldState = session.hdrLastState
        let preSwitchPrimary = session.hdrLastKnownPrimaryMode

        session.hdrLastState = newIsHDR
        session.hdrStateSource = "显示器模式"

        if oldState == nil || oldState == newIsHDR {
            if let modeInt,
               RegisterMap.isHDRPictureMode(String(modeInt)) == newIsHDR,
               let primary = RegisterMap.primaryPictureMode(for: modeInt) {
                session.hdrLastKnownPrimaryMode = primary
            }
            multiDevicePool.upsert(session)
            return
        }

        multiDevicePool.upsert(session)

        pendingMultiHdrWorkByIP[ip]?.cancel()
        let work = DispatchWorkItem { [weak self] in
            self?.executeMultiDeviceHdrTransition(
                ip: ip,
                newIsHDR: newIsHDR,
                preSwitchPrimary: preSwitchPrimary
            )
        }
        pendingMultiHdrWorkByIP[ip] = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.65, execute: work)
    }

    private func executeMultiDeviceHdrTransition(ip: String, newIsHDR: Bool, preSwitchPrimary: Int?) {
        pendingMultiHdrWorkByIP.removeValue(forKey: ip)
        guard !shuttingDown, multiDeviceModeEnabled, !isPresetBusy, !isPresetOperationInFlight else { return }
        guard ip != adb.ip else { return }
        guard let client = sessionClients[ip],
              let session = multiDevicePool.sessions[ip],
              session.isConnected,
              !RegisterMap.isScreenOffOnline(session.currentValues) else { return }
        if let latestHdr = session.hdrLastState, latestHdr != newIsHDR { return }

        let label = deviceDisplayLabel(forIP: ip)
        let slotLabel = newIsHDR ? "HDR" : "SDR"

        // 1. 该屏处于某个预设：按该屏自身 HDR/SDR 状态应用预设画质槽位
        if let presetID = multiDeviceActivePresetID(forIP: ip),
           let preset = presetConfiguration.presets.first(where: { $0.id == presetID }) {
            let slotValues = PicturePresetPlan.composePictureOnlyValues(
                values: preset.values,
                hdrValues: preset.hdrValues,
                isHDR: newIsHDR
            )
            guard !slotValues.isEmpty else { return }
            let presetName = preset.name
            DispatchQueue.global(qos: .userInitiated).async { [weak self] in
                guard let self else { return }
                let device = AdbPresetDevice(adb: client, identity: ip)
                do {
                    let report = try device.apply(slotValues)
                    DispatchQueue.main.async {
                        guard !self.shuttingDown,
                              var updated = self.multiDevicePool.sessions[ip],
                              updated.isConnected else { return }
                        for (k, v) in slotValues {
                            updated.currentValues[k] = v
                        }
                        if let modeStr = slotValues["picture_mode"],
                           let modeInt = Int(modeStr),
                           let primary = RegisterMap.primaryPictureMode(for: modeInt) {
                            updated.currentValues.removeValue(forKey: "picture_preset_scenario")
                            updated.hdrLastKnownPrimaryMode = primary
                        }
                        updated.loadedPages.subtract(["picture", "game"])
                        self.multiDevicePool.upsert(updated)
                        self.log("[多屏·\(label)] \(slotLabel) 切换，已应用预设「\(presetName)」\(slotLabel) 画质：\(report.summary)")
                    }
                } catch {
                    DispatchQueue.main.async {
                        self.log("[多屏·\(label)] \(slotLabel) 切换应用预设「\(presetName)」失败：\(error.localizedDescription)")
                    }
                }
            }
            return
        }

        // 2. 无预设但处于多屏同步目标：套用主控屏已记录的对应槽位参数
        if multiDeviceSyncEnabled, syncTargetIPs.contains(ip) {
            let syncedSlot = PicturePresetPlan.filterHdrPictureValues(
                masterSyncedSlotStore.composed(isHDR: newIsHDR)
            )
            if !syncedSlot.isEmpty {
                DispatchQueue.global(qos: .userInitiated).async { [weak self] in
                    guard let self else { return }
                    self.applyPartialPictureSlotValues(syncedSlot, to: client, isHDR: newIsHDR)
                    DispatchQueue.main.async {
                        guard !self.shuttingDown,
                              var updated = self.multiDevicePool.sessions[ip],
                              updated.isConnected else { return }
                        for (k, v) in syncedSlot {
                            updated.currentValues[k] = v
                        }
                        if let modeStr = syncedSlot["picture_mode"],
                           let modeInt = Int(modeStr),
                           let primary = RegisterMap.primaryPictureMode(for: modeInt) {
                            updated.currentValues.removeValue(forKey: "picture_preset_scenario")
                            updated.hdrLastKnownPrimaryMode = primary
                        }
                        updated.loadedPages.subtract(["picture", "game"])
                        self.multiDevicePool.upsert(updated)
                        self.log("[多屏·\(label)] \(slotLabel) 切换，已同步主控屏 \(slotLabel) 画面设置（\(syncedSlot.count) 项）")
                    }
                }
                return
            }
        }

        // 3. 无预设且无主控同步覆盖：执行 HDR 模式组跟随 + 电脑端分区控光记忆
        let followEnabled = hdrPictureModeFollowEnabled
        let targetMode: Int? = followEnabled
            ? (preSwitchPrimary ?? session.hdrLastKnownPrimaryMode).map {
                RegisterMap.resolveTargetPictureMode($0, isHDR: newIsHDR)
            }
            : nil
        let pcLdLevel: Int? = (hdrMemoryEnabled && !hdrMemoryOnDevice)
            ? localDimmingMemory()[newIsHDR ? "hdr" : "sdr"]
            : nil
        guard targetMode != nil || pcLdLevel != nil else { return }

        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            guard let self else { return }
            var wroteMode: Int?
            var wroteLd: Int?
            client.transaction {
                if let targetMode {
                    let raw = client.settingsGet("picture_mode").trimmingCharacters(in: .whitespacesAndNewlines)
                    if Int(raw) != targetMode {
                        client.settingsPut("picture_mode", String(targetMode))
                        client.refreshPq()
                        wroteMode = targetMode
                    }
                }
                if let pcLdLevel {
                    if wroteMode != nil {
                        Thread.sleep(forTimeInterval: 0.5)
                    }
                    let raw = client.settingsGet("picture_local_dimming").trimmingCharacters(in: .whitespacesAndNewlines)
                    if Int(raw) != pcLdLevel {
                        try? client.batchWrites {
                            client.jniSet(key: "g_video__vid_local_dimming", value: String(pcLdLevel))
                            client.settingsPut("picture_local_dimming", String(pcLdLevel))
                            client.settingsPut("tv_picture_video_local_dimming", String(pcLdLevel))
                            client.refreshPq()
                        }
                        wroteLd = pcLdLevel
                    }
                }
            }

            guard wroteMode != nil || wroteLd != nil else { return }
            DispatchQueue.main.async {
                guard !self.shuttingDown,
                      var updated = self.multiDevicePool.sessions[ip],
                      updated.isConnected else { return }
                if let wroteMode {
                    updated.currentValues["picture_mode"] = String(wroteMode)
                    updated.currentValues.removeValue(forKey: "picture_preset_scenario")
                    if let primary = RegisterMap.primaryPictureMode(for: wroteMode) {
                        updated.hdrLastKnownPrimaryMode = primary
                    }
                    let targetLabel = RegisterMap.sceneNames[wroteMode] ?? "\(wroteMode)"
                    self.log("[多屏·\(label)] HDR/SDR 模式组跟随（\(slotLabel)）：自动切换至 \(targetLabel)")
                }
                if let wroteLd {
                    updated.currentValues["picture_local_dimming"] = String(wroteLd)
                    let names = ["关", "低", "中", "高"]
                    let levelName = (0..<names.count).contains(wroteLd) ? names[wroteLd] : "\(wroteLd)"
                    self.log("[多屏·\(label)] \(slotLabel) 精密控光记忆：\(levelName)")
                }
                updated.loadedPages.subtract(["picture", "game"])
                self.multiDevicePool.upsert(updated)
            }
        }
    }

    /// 后台线程安全：将主控屏记录的局部画面键写入目标显示器（只写存在的键，避免全量校验失败）。
    private func applyPartialPictureSlotValues(_ values: [String: String], to client: AdbClient, isHDR: Bool) {
        client.transaction {
            if let rawMode = values["picture_mode"],
               let mode = Int(rawMode.trimmingCharacters(in: .whitespacesAndNewlines)) {
                let resolved: Int
                if let primary = RegisterMap.primaryPictureMode(for: mode) {
                    resolved = RegisterMap.resolveTargetPictureMode(primary, isHDR: isHDR)
                } else {
                    resolved = mode
                }
                client.settingsPut("picture_mode", String(resolved))
                Thread.sleep(forTimeInterval: 0.3)
            }
            try? client.batchWrites {
                if let v = values["picture_backlight"] {
                    client.jniSet(key: "g_disp__disp_back_light", value: v)
                    client.refreshPq()
                    client.settingsPutBatch([("picture_backlight", v), ("xiaomi_picture_backlight", v)])
                }
                for key in ["picture_brightness", "picture_contrast", "picture_saturation", "picture_hue", "picture_sharpness"] {
                    if let v = values[key] {
                        client.settingsPut(key, v)
                    }
                }
                if let rawTemp = values["picture_color_temperature"], let sv = Int(rawTemp) {
                    let jv = RegisterMap.colorTempToMtk[sv] ?? 0
                    client.jniSet(key: "g_video__clr_temp", value: String(jv))
                    client.settingsPut("picture_color_temperature", String(jv))
                    client.refreshPq()
                }
                if values["picture_red_gain"] != nil || values["picture_green_gain"] != nil || values["picture_blue_gain"] != nil {
                    let r = values["picture_red_gain"] ?? "1024"
                    let g = values["picture_green_gain"] ?? "1024"
                    let b = values["picture_blue_gain"] ?? "1024"
                    let customMtk = String(RegisterMap.colorTempToMtk[3] ?? 0)
                    client.jniSet(key: "g_video__clr_temp", value: customMtk)
                    client.settingsPut("picture_color_temperature", customMtk)
                    client.setColorGains(red: r, green: g, blue: b)
                    client.settingsPut("picture_red_gain", r)
                    client.settingsPut("picture_green_gain", g)
                    client.settingsPut("picture_blue_gain", b)
                    client.refreshPq()
                }
                if let v = values["picture_local_dimming"] {
                    client.jniSet(key: "g_video__vid_local_dimming", value: v)
                    client.settingsPut("picture_local_dimming", v)
                    client.settingsPut("tv_picture_video_local_dimming", v)
                    client.refreshPq()
                }
                if let v = values["tv_picture_light_sensor"] {
                    client.jniSet(key: "g_video__light_sensor_switch", value: v, upd: 1)
                    client.settingsPut("tv_picture_light_sensor", v)
                }
                if isHDR, let rawTone = values["settings_display_hdr_color_tone"],
                   let ui = Int(rawTone),
                   let mtk = RegisterMap.hdrToneMappingUIToMtk[ui] {
                    client.hdrToneMapping(String(mtk))
                    client.settingsPut("picture_hdr_tone_mapping", String(mtk))
                    client.settingsPut("settings_display_hdr_color_tone", String(ui))
                    client.refreshPq()
                }
                if let v = values["picture_dynamic_definition"] {
                    client.jniSet(key: "g_video__vid_insert_black", value: v)
                    client.settingsPut("picture_dynamic_definition", v)
                    client.refreshPq()
                }
                if let v = values["picture_response_time"] {
                    client.jniSet(key: "g_video__vid_od_response_time", value: v)
                    client.settingsPut("picture_response_time", v)
                    client.refreshPq()
                }
                if let v = values["tv_picture_advanced_video_color_space"] {
                    client.jniSet(key: "g_video__vid_gamut_mapping_mode", value: v)
                    client.settingsPut("tv_picture_advanced_video_color_space", v)
                    client.settingsPut("tv_picture_video_color_space", v)
                    client.refreshPq()
                }
            }
        }
    }

    // MARK: - 按设备独立同步 `ld_memory.properties`

    /// 将指定设备的 `suspended` 标志同步到该设备的 `ld_memory.properties`（仅看该设备自身是否激活预设）。
    func syncMultiDeviceLdState(forIP ip: String, force: Bool = false) {
        guard hdrMemoryOnDevice, hdrMemoryEnabled else { return }
        let trimmed = ip.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        let client: AdbClient?
        if trimmed == adb.ip, isConnected {
            client = adb
        } else if multiDevicePool.sessions[trimmed]?.isConnected == true {
            client = sessionClients[trimmed]
        } else {
            client = nil
        }
        guard let targetClient = client else { return }

        let desiredSuspended = (multiDeviceActivePresetID(forIP: trimmed) != nil)
            || isPresetBusy
            || presetConfiguration.applicationIncomplete
        guard force || ldDeviceSuspendedPushedByIP[trimmed] != desiredSuspended else { return }
        ldDeviceSuspendedPushedByIP[trimmed] = desiredSuspended
        if trimmed == adb.ip {
            ldDeviceSuspendedPushed = desiredSuspended
        }
        pushLdState(
            to: targetClient,
            ip: trimmed,
            enabled: hdrMemoryEnabled,
            suspended: desiredSuspended,
            bucketValues: nil,
            ensureDaemon: false
        )
    }

    /// 多屏且开启同步时，将 `hdrMemoryOnDevice` 开关或手动学到的 LD 桶值同步下发到 `syncTargetIPs`；
    /// 未开启同步时什么都不做（仅主控屏 `adb.ip` 生效）。
    func broadcastLdMemorySettingIfSynced(
        enabled: Bool? = nil,
        bucketValues: [String: Int]? = nil,
        ensureDaemon: Bool = false
    ) {
        guard multiDeviceModeEnabled, multiDeviceSyncEnabled else { return }
        let activeIP = adb.ip
        let effectiveEnabled = enabled ?? hdrMemoryEnabled
        for ip in multiDevicePool.connectedIPs where ip != activeIP && syncTargetIPs.contains(ip) {
            guard let client = sessionClients[ip] else { continue }
            let suspended = (multiDeviceActivePresetID(forIP: ip) != nil)
                || isPresetBusy
                || presetConfiguration.applicationIncomplete
            ldDeviceSuspendedPushedByIP[ip] = suspended
            pushLdState(
                to: client,
                ip: ip,
                enabled: effectiveEnabled,
                suspended: suspended,
                bucketValues: bucketValues,
                ensureDaemon: ensureDaemon
            )
        }
    }

    private func pushLdState(
        to client: AdbClient,
        ip: String,
        enabled: Bool,
        suspended: Bool,
        bucketValues: [String: Int]?,
        ensureDaemon: Bool
    ) {
        let stateFile = ldStateFilePath
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            guard let self else { return }
            client.transaction {
                if ensureDaemon { _ = try? client.ensureDaemon() }
                let existing = self.parseLdStateFile(client.shell("cat \(stateFile)"))
                var merged: [String: String] = [
                    "enabled": enabled ? "1" : "0",
                    "suspended": suspended ? "1" : "0",
                ]
                for key in ["sdr", "hdr"] {
                    if let raw = existing[key] { merged[key] = raw }
                    if let value = bucketValues?[key] { merged[key] = String(max(0, min(3, value))) }
                }
                let content = merged.keys.sorted().map { "\($0)=\(merged[$0] ?? "")" }.joined(separator: "\n") + "\n"
                let tmp = stateFile + ".tmp"
                _ = client.shell("mkdir -p /sdcard/Download/Mimonitor_Toolbox && printf '%s' '\(content)' > \(tmp) && mv \(tmp) \(stateFile)")
                client.settingsPut("mimonitor_ld_memory_enabled", enabled ? "1" : "0")
                client.settingsPut("mimonitor_ld_memory_suspended", suspended ? "1" : "0")
            }
            DispatchQueue.main.async {
                self.ldDeviceSuspendedPushedByIP[ip] = suspended
                if ip == self.adb.ip {
                    self.ldDeviceSuspendedPushed = suspended
                    self.updateHdrMemoryStatus()
                }
            }
        }
    }
}
