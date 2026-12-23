import Foundation

public enum PresetCommand: Equatable {
    case setting(String, String)
    case jni(String, String, Int)
    case refresh
    case colorGains(String, String, String)
    case hdrToneMapping(String)
    case soundOutput(String)
}

/// Native Swift port of the device's picture write sequences. No process/language bridge.
public enum PicturePresetPlan {
    public static let soundOutputKey = "mitv.settings.db.sound.device.output_device"
    public static let validSoundOutputs: Set<Int> = [0, 5, 8]
    public static let colorTempToMtk = [0: 1, 1: 2, 2: 3, 3: 0, 4: 4, 5: 5, 8: 6]
    public static let hdrToneMappingToMtk = [0: 5, 1: 0, 2: 2, 3: 1]
    public static let hdrModes: Set<Int> = [4, 5, 6, 13, 15, 16, 17, 18, 19, 22,
                                            25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35,
                                            55, 59, 61, 76]
    public static let settingsKeys = [
        "picture_mode", "tv_picture_light_sensor", "picture_backlight", "xiaomi_picture_backlight",
        "picture_brightness", "picture_contrast", "picture_saturation", "picture_hue", "picture_sharpness",
        "picture_color_temperature", "picture_red_gain", "picture_green_gain", "picture_blue_gain",
        "picture_local_dimming", "tv_picture_video_local_dimming", "picture_hdr_tone_mapping",
        "settings_display_hdr_color_tone", "picture_dynamic_definition", "picture_response_time",
        "tv_picture_advanced_video_color_space", "tv_picture_video_color_space",
        MemcSupport.primarySettingKey,
    ]
    public static let jniKeys = [
        "g_disp__disp_back_light", "g_video__vid_gamut_mapping_mode", "g_video__clr_temp",
        "g_video__vid_local_dimming", "g_video__light_sensor_switch",
        "g_video__vid_hdr_tone_mapping_mode", "g_video__vid_od_response_time",
        "g_video__vid_insert_black", "g_video__clr_gain_r", "g_video__clr_gain_g", "g_video__clr_gain_b",
        MemcSupport.normalJniKey, MemcSupport.gameJniKey, "g_video__picture_mode",
    ]
    public static let knownHdmiEdidVersions: Set<Int> = [1, 3, 5, 6]

    public static let pictureModeGroups: [Int: Set<Int>] = [
        14: [14, 69, 70, 71, 72, 73, 18, 30, 31, 32, 33, 34],
        10: [10, 64, 65, 66, 67, 68, 16, 25, 26, 27, 28, 29, 13],
        9: [9, 17],
    ]
    public static let sdrPrimaryPictureModes: [Int: Int] = [14: 14, 10: 10, 9: 9]
    public static let hdrPrimaryPictureModes: [Int: Int] = [14: 18, 10: 16, 9: 17]

    public static let pictureSettingKeys: Set<String> = Set(settingsKeys).union([
        MemcSupport.gameSettingKey,
        MemcSupport.gamePrefSettingKey,
        MemcSupport.saveMemcSettingKey,
    ])

    public static func isPictureSettingKey(_ key: String) -> Bool {
        pictureSettingKeys.contains(key)
    }

    public static func splitPresetValues(_ values: [String: String]) -> (picture: [String: String], shared: [String: String]) {
        var picture: [String: String] = [:]
        var shared: [String: String] = [:]
        for (key, value) in values {
            if isPictureSettingKey(key) {
                picture[key] = value
            } else {
                shared[key] = value
            }
        }
        return (picture, shared)
    }

    public static func filterHdrPictureValues(_ values: [String: String]) -> [String: String] {
        values.filter { isPictureSettingKey($0.key) }
    }

    public static func primaryPictureMode(for mode: Int) -> Int? {
        for primary in [14, 10, 9] {
            if pictureModeGroups[primary]?.contains(mode) == true { return primary }
        }
        return nil
    }

    public static func resolveTargetPictureMode(_ primary: Int, isHDR: Bool) -> Int {
        let table = isHDR ? hdrPrimaryPictureModes : sdrPrimaryPictureModes
        return table[primary] ?? primary
    }

    public static func resolvePresetPictureMode(values: [String: String], isHDR: Bool) -> Int? {
        guard let raw = values["picture_mode"],
              let mode = Int(raw.trimmingCharacters(in: .whitespacesAndNewlines)) else {
            return nil
        }
        if isHDR {
            if hdrModes.contains(mode) { return mode }
            if let primary = primaryPictureMode(for: mode) {
                return resolveTargetPictureMode(primary, isHDR: true)
            }
            return mode
        }
        if !hdrModes.contains(mode) { return mode }
        if let primary = primaryPictureMode(for: mode) {
            return resolveTargetPictureMode(primary, isHDR: false)
        }
        return mode
    }

    public static func composePresetValues(
        values: [String: String],
        hdrValues: [String: String],
        isHDR: Bool
    ) -> [String: String] {
        let (sdrPic, shared) = splitPresetValues(values)
        let hdrPic = filterHdrPictureValues(hdrValues)
        let legacyHdrInValues: Bool = {
            guard !sdrPic.isEmpty, hdrPic.isEmpty,
                  let rawMode = sdrPic["picture_mode"],
                  let mode = Int(rawMode.trimmingCharacters(in: .whitespacesAndNewlines)) else {
                return false
            }
            return hdrModes.contains(mode)
        }()

        if isHDR {
            if !hdrPic.isEmpty {
                return shared.merging(hdrPic) { _, pic in pic }
            }
            if legacyHdrInValues {
                return shared.merging(sdrPic) { _, pic in pic }
            }
            if !sdrPic.isEmpty, let routed = resolvePresetPictureMode(values: sdrPic, isHDR: true) {
                var result = shared
                result["picture_mode"] = String(routed)
                return result
            }
            return shared
        }

        if !sdrPic.isEmpty && !legacyHdrInValues {
            return shared.merging(sdrPic) { _, pic in pic }
        }
        let fallbackPic = hdrPic.isEmpty ? sdrPic : hdrPic
        if !fallbackPic.isEmpty, let routed = resolvePresetPictureMode(values: fallbackPic, isHDR: false) {
            var result = shared
            result["picture_mode"] = String(routed)
            return result
        }
        return shared
    }

    public static func composePictureOnlyValues(
        values: [String: String],
        hdrValues: [String: String],
        isHDR: Bool
    ) -> [String: String] {
        filterHdrPictureValues(composePresetValues(values: values, hdrValues: hdrValues, isHDR: isHDR))
    }

    public static func freesyncKey(source: String) -> String {
        ["29", "30"].contains(source.trimmingCharacters(in: .whitespacesAndNewlines))
            ? "g_video__dp_adaptive_sync" : "g_video__freesync_switch"
    }

    public static func hdmiEdidVersion(mode320: Bool, freesync: Bool) -> Int {
        switch (mode320, freesync) {
        case (false, false): return 1
        case (false, true): return 3
        case (true, false): return 6
        case (true, true): return 5
        }
    }

    public static func parseHdmiEdidFlags(edidRaw: String?, freesyncRaw: String?) -> (mode320: Bool, freesync: Bool) {
        let edid = edidRaw.flatMap { Int($0.trimmingCharacters(in: .whitespacesAndNewlines)) }
        let fs = freesyncRaw.flatMap { Int($0.trimmingCharacters(in: .whitespacesAndNewlines)) }
        let mode320 = edid == 5 || edid == 6
        let freesync: Bool
        if let edid, knownHdmiEdidVersions.contains(edid) {
            freesync = (edid == 3 || edid == 5)
        } else {
            freesync = (fs == 3)
        }
        return (mode320, freesync)
    }

    public static func normalize(settings: [String: String], jni: [String: String], source: String) -> [String: String] {
        var values: [String: String] = [:]
        for key in settingsKeys {
            if let raw = settings[key], let value = Int(raw.trimmingCharacters(in: .whitespacesAndNewlines)) {
                values[key] = String(value)
            }
        }
        func override(_ jniKey: String, _ keys: [String], map: [Int: Int]? = nil) {
            guard let raw = jni[jniKey], let value = Int(raw.trimmingCharacters(in: .whitespacesAndNewlines)) else { return }
            let mapped = map == nil ? value : map?[value]
            if let mapped { for key in keys { values[key] = String(mapped) } }
            else { for key in keys { values.removeValue(forKey: key) } }
        }
        override("g_disp__disp_back_light", ["picture_backlight", "xiaomi_picture_backlight"])
        override("g_video__vid_gamut_mapping_mode", ["tv_picture_advanced_video_color_space", "tv_picture_video_color_space"])
        override("g_video__clr_temp", ["picture_color_temperature"], map: [1: 0, 2: 1, 3: 2, 0: 3, 4: 4, 5: 5, 6: 8])
        override("g_video__vid_local_dimming", ["picture_local_dimming", "tv_picture_video_local_dimming"])
        override("g_video__light_sensor_switch", ["tv_picture_light_sensor"])
        override("g_video__vid_hdr_tone_mapping_mode", ["picture_hdr_tone_mapping"])
        override("g_video__vid_hdr_tone_mapping_mode", ["settings_display_hdr_color_tone"], map: [5: 0, 0: 1, 2: 2, 1: 3])
        override("g_video__vid_od_response_time", ["picture_response_time"])
        override("g_video__vid_insert_black", ["picture_dynamic_definition"])
        let memcMode = MemcSupport.parseInt(jni["g_video__picture_mode"]) ?? MemcSupport.parseInt(values["picture_mode"])
        if MemcSupport.isGameMode(memcMode),
           let gameMemc = MemcSupport.parseInt(settings[MemcSupport.gameSettingKey]) {
            values[MemcSupport.primarySettingKey] = String(gameMemc)
        }
        override(MemcSupport.jniKey(forPictureMode: memcMode), [MemcSupport.primarySettingKey])
        override("g_video__clr_gain_r", ["picture_red_gain"])
        override("g_video__clr_gain_g", ["picture_green_gain"])
        override("g_video__clr_gain_b", ["picture_blue_gain"])
        let fsKey = freesyncKey(source: source)
        if fsKey == "g_video__freesync_switch",
           let edidRaw = jni["g_fusion_picture__hdmi_edid_version"],
           let edid = Int(edidRaw.trimmingCharacters(in: .whitespacesAndNewlines)),
           knownHdmiEdidVersions.contains(edid) {
            values["freesync"] = (edid == 3 || edid == 5) ? "1" : "0"
        } else if let raw = jni[fsKey], let value = Int(raw.trimmingCharacters(in: .whitespacesAndNewlines)) {
            if fsKey == "g_video__freesync_switch" {
                if value == 0 || value == 2 { values["freesync"] = "0" }
                else if value == 3 { values["freesync"] = "1" }
            } else if value == 0 || value == 1 {
                values["freesync"] = value == 1 ? "1" : "0"
            }
        }
        if let raw = settings[soundOutputKey], let value = normalizeSoundOutput(raw) {
            values[soundOutputKey] = String(value)
        }
        return values
    }

    public static func normalizeSoundOutput(_ value: Int) -> Int? {
        let normalized = value == 3 ? 8 : value
        return validSoundOutputs.contains(normalized) ? normalized : nil
    }

    public static func normalizeSoundOutput(_ raw: String) -> Int? {
        guard let value = Int(raw.trimmingCharacters(in: .whitespacesAndNewlines)) else { return nil }
        return normalizeSoundOutput(value)
    }

    public static func apply(_ values: [String: String], source: String,
                             hdmi320: Bool? = nil,
                             isHDR: Bool? = nil,
                             execute: (PresetCommand) throws -> Void) -> PresetApplyReport {
        var effectiveValues = values
        if let isHDR, effectiveValues["picture_mode"] != nil,
           let routed = resolvePresetPictureMode(values: effectiveValues, isHDR: isHDR) {
            effectiveValues["picture_mode"] = String(routed)
        }
        let pictureKeysPresent = Set(effectiveValues.keys.filter { isPictureSettingKey($0) })
        let modeOnlyPicture = pictureKeysPresent == ["picture_mode"]
        let noPictureKeys = pictureKeysPresent.isEmpty

        var report = PresetApplyReport()
        func number(_ key: String, range: ClosedRange<Int>? = nil) throws -> Int {
            guard let raw = effectiveValues[key], let value = Int(raw.trimmingCharacters(in: .whitespacesAndNewlines)) else {
                throw PresetError("\(key) 没有有效值")
            }
            if let range, !range.contains(value) { throw PresetError("\(key) 的值 \(value) 超出范围") }
            return value
        }
        func text(_ key: String, range: ClosedRange<Int>? = nil) throws -> String {
            String(try number(key, range: range))
        }
        func item(_ label: String, _ commands: () throws -> [PresetCommand]) {
            do {
                for command in try commands() { try execute(command) }
                report.applied.append(label)
            } catch { report.failed.append("\(label): \(error.localizedDescription)") }
        }
        func jniSetting(_ label: String, _ key: String, _ setting: String,
                        alias: String? = nil, range: ClosedRange<Int>) {
            item(label) {
                let value = try text(setting, range: range)
                var commands: [PresetCommand] = [.jni(key, value, 3), .setting(setting, value)]
                if let alias { commands.append(.setting(alias, value)) }
                commands.append(.refresh)
                return commands
            }
        }
        // FreeSync locks the monitor in game mode. It MUST precede picture_mode.
        if effectiveValues["freesync"] == nil {
            report.skipped.append("FreeSync：预设未记录此项，保持现状")
        } else {
            item("FreeSync") {
                let key = freesyncKey(source: source)
                let on = try number("freesync", range: 0...1) == 1
                var commands: [PresetCommand] = [
                    .jni(key, on ? (key == "g_video__freesync_switch" ? "3" : "1") : "0", 3),
                ]
                if key == "g_video__freesync_switch", let hdmi320 {
                    commands.append(.jni(
                        "g_fusion_picture__hdmi_edid_version",
                        String(hdmiEdidVersion(mode320: hdmi320, freesync: on)),
                        3
                    ))
                }
                commands.append(.refresh)
                return commands
            }
        }
        let pictureParameterLabels = [
            "自动调整亮度", "背光", "黑色级别", "对比度", "饱和度", "色调", "锐度",
            "色温", "色增益", "精密控光", "HDR 色调映射", "动态清晰度", "运动补偿",
            "灰阶响应时间", "色域",
        ]
        if noPictureKeys {
            report.skipped.append("画面模式：当前预设未包含画面参数")
            for label in pictureParameterLabels {
                report.skipped.append("\(label)：当前预设未包含画面参数")
            }
        } else {
            // Mode changes reset parameter defaults, so every parameter follows this command.
            item("画面模式") { [.setting("picture_mode", try text("picture_mode", range: 0...100))] }
            if modeOnlyPicture {
                let reason = "当前信号态尚未保存其它画面参数，仅切换画面模式"
                for label in pictureParameterLabels {
                    report.skipped.append("\(label)：\(reason)")
                }
            } else {
                item("自动调整亮度") {
                    let value = try text("tv_picture_light_sensor", range: 0...1)
                    return [.jni("g_video__light_sensor_switch", value, 1), .setting("tv_picture_light_sensor", value)]
                }
                item("背光") {
                    let value = try text("picture_backlight", range: 1...100)
                    return [.jni("g_disp__disp_back_light", value, 3), .refresh,
                            .setting("picture_backlight", value), .setting("xiaomi_picture_backlight", value)]
                }
                for (label, key) in [("黑色级别", "picture_brightness"), ("对比度", "picture_contrast"),
                                     ("饱和度", "picture_saturation"), ("色调", "picture_hue"), ("锐度", "picture_sharpness")] {
                    item(label) { [.setting(key, try text(key, range: 0...100))] }
                }
                item("色温") {
                    let value = try number("picture_color_temperature")
                    guard let mtk = colorTempToMtk[value] else { throw PresetError("未知色温枚举") }
                    return [.jni("g_video__clr_temp", String(mtk), 3), .setting("picture_color_temperature", String(mtk)), .refresh]
                }
                if (try? number("picture_color_temperature")) == 3 {
                    item("色增益") {
                        let r = try text("picture_red_gain", range: 524...1524)
                        let g = try text("picture_green_gain", range: 524...1524)
                        let b = try text("picture_blue_gain", range: 524...1524)
                        return [.jni("g_video__clr_temp", "0", 3), .setting("picture_color_temperature", "0"),
                                .colorGains(r, g, b), .setting("picture_red_gain", r),
                                .setting("picture_green_gain", g), .setting("picture_blue_gain", b), .refresh]
                    }
                } else { report.skipped.append("色增益：仅自定义色温生效") }
                jniSetting("精密控光", "g_video__vid_local_dimming", "picture_local_dimming",
                           alias: "tv_picture_video_local_dimming", range: 0...3)
                if let mode = try? number("picture_mode"), hdrModes.contains(mode) {
                    item("HDR 色调映射") {
                        let ui = try number("settings_display_hdr_color_tone")
                        guard let mtk = hdrToneMappingToMtk[ui] else { throw PresetError("未知 HDR 色调映射枚举") }
                        return [.hdrToneMapping(String(mtk)), .setting("picture_hdr_tone_mapping", String(mtk)),
                                .setting("settings_display_hdr_color_tone", String(ui)), .refresh]
                    }
                } else { report.skipped.append("HDR 色调映射：当前预设不是 HDR 模式") }
                jniSetting("动态清晰度", "g_video__vid_insert_black", "picture_dynamic_definition", range: 0...3)
                if effectiveValues[MemcSupport.primarySettingKey] == nil {
                    report.skipped.append("运动补偿：预设未记录此项，保持现状")
                } else {
                    item("运动补偿") {
                        let value = try number(MemcSupport.primarySettingKey, range: 0...4)
                        let mode = try? number("picture_mode")
                        return MemcSupport.writeCommands(value: value, pictureMode: mode)
                    }
                }
                jniSetting("灰阶响应时间", "g_video__vid_od_response_time", "picture_response_time", range: 1...3)
                jniSetting("色域", "g_video__vid_gamut_mapping_mode", "tv_picture_advanced_video_color_space",
                           alias: "tv_picture_video_color_space", range: 0...7)
            }
        }
        if effectiveValues[soundOutputKey] != nil {
            item("声音输出") {
                let rawValue = try number(soundOutputKey)
                guard let normalized = normalizeSoundOutput(rawValue) else {
                    throw PresetError("\(soundOutputKey) 的值 \(rawValue) 无效")
                }
                let valueText = String(normalized)
                return [.soundOutput(valueText), .setting(soundOutputKey, valueText)]
            }
        }
        return report
    }
}
