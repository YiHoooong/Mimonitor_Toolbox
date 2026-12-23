import XCTest
@testable import MimonitorPresetCore

final class PicturePresetPlanTests: XCTestCase {
    private let values = [
        "freesync": "0", "picture_mode": "18", "tv_picture_light_sensor": "1",
        "picture_backlight": "52", "picture_brightness": "50", "picture_contrast": "60",
        "picture_saturation": "51", "picture_hue": "49", "picture_sharpness": "30",
        "picture_color_temperature": "3", "picture_red_gain": "1024",
        "picture_green_gain": "1100", "picture_blue_gain": "950",
        "picture_local_dimming": "3", "settings_display_hdr_color_tone": "0",
        "picture_dynamic_definition": "0", MemcSupport.primarySettingKey: "2",
        "picture_response_time": "2",
        "tv_picture_advanced_video_color_space": "6",
    ]

    func testFreeSyncAndModeAreWrittenBeforeModeDependentParameters() {
        var commands: [PresetCommand] = []
        let result = PicturePresetPlan.apply(values, source: "29") { commands.append($0) }
        XCTAssertTrue(result.ok)
        XCTAssertEqual(result.applied.count, 17)
        XCTAssertEqual(Array(commands.prefix(3)), [
            .jni("g_video__dp_adaptive_sync", "0", 3), .refresh,
            .setting("picture_mode", "18"),
        ])
        XCTAssertTrue(commands.contains(.jni("g_video__light_sensor_switch", "1", 1)))
        XCTAssertTrue(commands.contains(.colorGains("1024", "1100", "950")))
        XCTAssertTrue(commands.contains(.hdrToneMapping("5")))
        XCTAssertTrue(commands.contains(.setting("picture_hdr_tone_mapping", "5")))
        XCTAssertTrue(commands.contains(.setting("settings_display_hdr_color_tone", "0")))
        XCTAssertTrue(commands.contains(.setting("tv_picture_video_color_space", "6")))
    }

    func testHdmiFreeSyncUsesItsOwnOnEnum() {
        var changed = values; changed["freesync"] = "1"
        var first: PresetCommand?
        _ = PicturePresetPlan.apply(changed, source: "23") { if first == nil { first = $0 } }
        XCTAssertEqual(first, .jni("g_video__freesync_switch", "3", 3))
    }

    func testStandardTemperatureAndSdrSkipInapplicableCommands() {
        var changed = values
        changed["picture_mode"] = "14"; changed["picture_color_temperature"] = "1"
        var commands: [PresetCommand] = []
        let report = PicturePresetPlan.apply(changed, source: "30") { commands.append($0) }
        XCTAssertTrue(report.ok)
        XCTAssertEqual(report.skipped.count, 2)
        XCTAssertFalse(commands.contains(.colorGains("1024", "1100", "950")))
        XCTAssertFalse(commands.contains(.hdrToneMapping("5")))
    }

    func testFailedItemStopsItsRemainingCommandsButOtherItemsStillApply() {
        var commands: [PresetCommand] = []
        let report = PicturePresetPlan.apply(values, source: "29") { command in
            if command == .jni("g_disp__disp_back_light", "52", 3) { throw PresetError("设备错误") }
            commands.append(command)
        }
        XCTAssertFalse(report.ok)
        XCTAssertEqual(report.failed.count, 1)
        XCTAssertFalse(commands.contains(.setting("picture_backlight", "52")))
        XCTAssertTrue(commands.contains(.setting("picture_contrast", "60")))
        XCTAssertTrue(commands.contains(.jni("g_video__vid_gamut_mapping_mode", "6", 3)))
    }

    func testInvalidColorGainNeverReachesDeviceAndMissingFreeSyncIsSkipped() {
        var changed = values
        changed["picture_red_gain"] = "4000"; changed.removeValue(forKey: "freesync")
        var commands: [PresetCommand] = []
        let report = PicturePresetPlan.apply(changed, source: "29") { commands.append($0) }
        XCTAssertFalse(report.ok)
        XCTAssertEqual(report.failed.count, 1)
        XCTAssertEqual(report.skipped.count, 1)
        XCTAssertFalse(commands.contains(.colorGains("4000", "1100", "950")))
    }

    func testCaptureUsesHardwareEnumsAndRejectsInvalidValues() {
        let normalized = PicturePresetPlan.normalize(
            settings: ["picture_mode": "14", "picture_backlight": "40", "picture_contrast": "null"],
            jni: ["g_disp__disp_back_light": "52", "g_video__clr_temp": "6",
                  "g_video__vid_local_dimming": "2", "g_video__vid_hdr_tone_mapping_mode": "5",
                  "g_video__dp_adaptive_sync": "1"], source: "29")
        XCTAssertEqual(normalized["picture_backlight"], "52")
        XCTAssertEqual(normalized["picture_color_temperature"], "8")
        XCTAssertEqual(normalized["picture_local_dimming"], "2")
        XCTAssertEqual(normalized["settings_display_hdr_color_tone"], "0")
        XCTAssertEqual(normalized["freesync"], "1")
        XCTAssertNil(normalized["picture_contrast"])
        XCTAssertNil(normalized["g_video__clr_temp"])
    }

    func testUnknownHardwareEnumsDoNotRetainMisleadingSettingsValues() {
        let values = PicturePresetPlan.normalize(
            settings: ["picture_color_temperature": "1", "settings_display_hdr_color_tone": "0"],
            jni: ["g_video__clr_temp": "99", "g_video__vid_hdr_tone_mapping_mode": "-1",
                  "g_video__dp_adaptive_sync": "-1"], source: "29")
        XCTAssertNil(values["picture_color_temperature"])
        XCTAssertNil(values["settings_display_hdr_color_tone"])
        XCTAssertNil(values["freesync"])
    }

    func testSoundOutputNormalizesLegacyArcAndAppliesBeforeSettings() {
        let normalized = PicturePresetPlan.normalize(
            settings: [PicturePresetPlan.soundOutputKey: "3"], jni: [:], source: "29")
        XCTAssertEqual(normalized[PicturePresetPlan.soundOutputKey], "8")

        let rejected = PicturePresetPlan.normalize(
            settings: [PicturePresetPlan.soundOutputKey: "99"], jni: [:], source: "29")
        XCTAssertNil(rejected[PicturePresetPlan.soundOutputKey])

        var changed = values
        changed[PicturePresetPlan.soundOutputKey] = "3"
        var commands: [PresetCommand] = []
        let report = PicturePresetPlan.apply(changed, source: "29") { commands.append($0) }
        XCTAssertTrue(report.ok)
        XCTAssertEqual(report.applied.count, 18)
        XCTAssertTrue(report.applied.contains("声音输出"))
        XCTAssertEqual(Array(commands.suffix(2)), [
            .soundOutput("8"),
            .setting(PicturePresetPlan.soundOutputKey, "8"),
        ])
    }

    func testInvalidSoundOutputFailsWithoutCallingDevice() {
        var changed = values
        changed[PicturePresetPlan.soundOutputKey] = "99"
        var commands: [PresetCommand] = []
        let report = PicturePresetPlan.apply(changed, source: "29") { commands.append($0) }
        XCTAssertFalse(report.ok)
        XCTAssertEqual(report.failed.count, 1)
        XCTAssertFalse(commands.contains { if case .soundOutput = $0 { return true }; return false })
    }

    func testLegacyPresetWithoutMemcSkipsGracefully() {
        var changed = values
        changed.removeValue(forKey: MemcSupport.primarySettingKey)
        var commands: [PresetCommand] = []
        let report = PicturePresetPlan.apply(changed, source: "29") { commands.append($0) }
        XCTAssertTrue(report.ok)
        XCTAssertTrue(report.skipped.contains { $0.hasPrefix("运动补偿：") })
        XCTAssertFalse(commands.contains(.jni(MemcSupport.normalJniKey, "2", 3)))
    }

    func testMemcRoutesByNormalVsGamePictureModeAndToleratesCustomLevel() {
        var normal = values
        normal["picture_mode"] = "9"
        normal[MemcSupport.primarySettingKey] = "3"
        var normalCmds: [PresetCommand] = []
        let normalReport = PicturePresetPlan.apply(normal, source: "29") { normalCmds.append($0) }
        XCTAssertTrue(normalReport.ok)
        XCTAssertTrue(normalCmds.contains(.jni(MemcSupport.normalJniKey, "3", 3)))
        XCTAssertTrue(normalCmds.contains(.setting(MemcSupport.primarySettingKey, "3")))
        XCTAssertTrue(normalCmds.contains(.setting(MemcSupport.saveMemcSettingKey, "3")))
        XCTAssertFalse(normalCmds.contains(.jni(MemcSupport.gameJniKey, "3", 3)))

        for gameMode in ["10", "64", "13", "16", "15", "19"] {
            var game = values
            game["picture_mode"] = gameMode
            game[MemcSupport.primarySettingKey] = "4"
            var gameCmds: [PresetCommand] = []
            let gameReport = PicturePresetPlan.apply(game, source: "29") { gameCmds.append($0) }
            XCTAssertTrue(gameReport.ok)
            XCTAssertTrue(gameCmds.contains(.jni(MemcSupport.gameJniKey, "4", 3)))
            XCTAssertTrue(gameCmds.contains(.setting(MemcSupport.gameSettingKey, "4")))
            XCTAssertTrue(gameCmds.contains(.setting(MemcSupport.gamePrefSettingKey, "4")))
            XCTAssertTrue(gameCmds.contains(.setting(MemcSupport.saveMemcSettingKey, "4")))
            XCTAssertFalse(gameCmds.contains(.jni(MemcSupport.normalJniKey, "4", 3)))
        }
    }

    func testMemcNormalizeUsesModeSpecificHardwareJni() {
        let normal = PicturePresetPlan.normalize(
            settings: ["picture_mode": "9", MemcSupport.primarySettingKey: "0"],
            jni: [MemcSupport.normalJniKey: "2", MemcSupport.gameJniKey: "0"],
            source: "23"
        )
        XCTAssertEqual(normal[MemcSupport.primarySettingKey], "2")

        let game = PicturePresetPlan.normalize(
            settings: ["picture_mode": "64", MemcSupport.primarySettingKey: "0"],
            jni: [MemcSupport.normalJniKey: "0", MemcSupport.gameJniKey: "3"],
            source: "23"
        )
        XCTAssertEqual(game[MemcSupport.primarySettingKey], "3")
    }

    func testHdrModesMatchMtkFirmwareEnums() {
        for hdrMode in [4, 5, 6, 13, 15, 16, 17, 18, 19, 25, 30, 34, 55, 59, 61, 76] {
            XCTAssertTrue(PicturePresetPlan.hdrModes.contains(hdrMode), "mode \(hdrMode) should be HDR/DV")
        }
        for sdrMode in [9, 10, 14, 64, 68, 69, 73, 75] {
            XCTAssertFalse(PicturePresetPlan.hdrModes.contains(sdrMode), "mode \(sdrMode) should be SDR")
        }
    }

    func testHdmiEdidMatrixAndReadbackFlags() {
        XCTAssertEqual(PicturePresetPlan.hdmiEdidVersion(mode320: false, freesync: false), 1)
        XCTAssertEqual(PicturePresetPlan.hdmiEdidVersion(mode320: false, freesync: true), 3)
        XCTAssertEqual(PicturePresetPlan.hdmiEdidVersion(mode320: true, freesync: false), 6)
        XCTAssertEqual(PicturePresetPlan.hdmiEdidVersion(mode320: true, freesync: true), 5)

        let stale = PicturePresetPlan.parseHdmiEdidFlags(edidRaw: "6", freesyncRaw: "3")
        XCTAssertTrue(stale.mode320)
        XCTAssertFalse(stale.freesync)

        let both = PicturePresetPlan.parseHdmiEdidFlags(edidRaw: "5", freesyncRaw: "3")
        XCTAssertTrue(both.mode320)
        XCTAssertTrue(both.freesync)

        let normalized = PicturePresetPlan.normalize(
            settings: ["picture_mode": "10"],
            jni: ["g_video__freesync_switch": "2", "g_fusion_picture__hdmi_edid_version": "6"],
            source: "23"
        )
        XCTAssertEqual(normalized["freesync"], "0")

        var cmds: [PresetCommand] = []
        var changed = values; changed["freesync"] = "1"
        _ = PicturePresetPlan.apply(changed, source: "23", hdmi320: true) { cmds.append($0) }
        XCTAssertEqual(Array(cmds.prefix(2)), [
            .jni("g_video__freesync_switch", "3", 3),
            .jni("g_fusion_picture__hdmi_edid_version", "5", 3),
        ])
    }

    func testComposePresetValuesSymmetricDualSlotAndModeOnlyFallback() {
        let sdrValues = [
            "freesync": "1",
            "picture_mode": "10",
            "picture_backlight": "45",
        ]
        let hdrValues = [
            "picture_mode": "16",
            "picture_backlight": "95",
        ]

        // Both slots populated
        let composedHdr = PicturePresetPlan.composePresetValues(values: sdrValues, hdrValues: hdrValues, isHDR: true)
        XCTAssertEqual(composedHdr["freesync"], "1")
        XCTAssertEqual(composedHdr["picture_mode"], "16")
        XCTAssertEqual(composedHdr["picture_backlight"], "95")

        let composedSdr = PicturePresetPlan.composePresetValues(values: sdrValues, hdrValues: hdrValues, isHDR: false)
        XCTAssertEqual(composedSdr["freesync"], "1")
        XCTAssertEqual(composedSdr["picture_mode"], "10")
        XCTAssertEqual(composedSdr["picture_backlight"], "45")

        // SDR-only preset applied in HDR -> mode-only fallback (10 -> 16) + shared keys
        let sdrOnlyToHdr = PicturePresetPlan.composePresetValues(values: sdrValues, hdrValues: [:], isHDR: true)
        XCTAssertEqual(sdrOnlyToHdr, ["freesync": "1", "picture_mode": "16"])

        // HDR-only preset applied in SDR -> mode-only fallback (16 -> 10) + shared keys
        let hdrOnlyToSdr = PicturePresetPlan.composePresetValues(values: ["freesync": "1"], hdrValues: hdrValues, isHDR: false)
        XCTAssertEqual(hdrOnlyToSdr, ["freesync": "1", "picture_mode": "10"])

        // Legacy HDR preset stored in `values`
        let legacyHdr = ["freesync": "0", "picture_mode": "18", "picture_backlight": "88"]
        let legacyToHdr = PicturePresetPlan.composePresetValues(values: legacyHdr, hdrValues: [:], isHDR: true)
        XCTAssertEqual(legacyToHdr["picture_mode"], "18")
        XCTAssertEqual(legacyToHdr["picture_backlight"], "88")
        let legacyToSdr = PicturePresetPlan.composePresetValues(values: legacyHdr, hdrValues: [:], isHDR: false)
        XCTAssertEqual(legacyToSdr, ["freesync": "0", "picture_mode": "14"])

        // Picture-only composition omits shared keys
        let picOnly = PicturePresetPlan.composePictureOnlyValues(values: sdrValues, hdrValues: hdrValues, isHDR: true)
        XCTAssertNil(picOnly["freesync"])
        XCTAssertEqual(picOnly["picture_mode"], "16")
        XCTAssertEqual(picOnly["picture_backlight"], "95")
    }

    func testApplyModeOnlyFallbackSkipsOtherPictureItemsAndRoutesMode() {
        var commands: [PresetCommand] = []
        let report = PicturePresetPlan.apply(["picture_mode": "14", "freesync": "0"], source: "29", isHDR: true) {
            commands.append($0)
        }
        XCTAssertTrue(report.ok)
        XCTAssertTrue(report.applied.contains("FreeSync"))
        XCTAssertTrue(report.applied.contains("画面模式"))
        XCTAssertEqual(report.applied.count, 2)
        XCTAssertTrue(commands.contains(.setting("picture_mode", "18")))
        XCTAssertTrue(report.skipped.contains { $0.hasPrefix("背光：") })
        XCTAssertFalse(commands.contains { if case .jni("g_disp__disp_back_light", _, _) = $0 { return true }; return false })
    }
}
