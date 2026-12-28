#if os(macOS)
import AppKit
import Foundation
import MimonitorPresetCore
import SwiftUI
import XCTest
@testable import MimonitorToolbox

@MainActor
final class UiSnapshotTests: XCTestCase {
    private func snapshotDirectory() throws -> URL {
        let packageRoot = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent() // MimonitorToolboxTests
            .deletingLastPathComponent() // Tests
            .deletingLastPathComponent() // macos
        let dir = packageRoot.appendingPathComponent(".ui-snapshots", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }

    private func renderPNG<V: View>(_ view: V, width: CGFloat, height: CGFloat, to fileURL: URL) throws {
        _ = NSApplication.shared
        let rect = NSRect(x: 0, y: 0, width: width, height: height)
        let root = view
            .frame(width: width, height: height, alignment: .topLeading)
            .background(Color(nsColor: .windowBackgroundColor))
            .environment(\.colorScheme, .dark)

        let hosting = NSHostingView(rootView: root)
        hosting.frame = rect
        let window = NSWindow(
            contentRect: rect,
            styleMask: [.titled],
            backing: .buffered,
            defer: false
        )
        window.appearance = NSAppearance(named: .darkAqua)
        window.contentView = hosting
        window.layoutIfNeeded()
        hosting.layoutSubtreeIfNeeded()
        RunLoop.main.run(until: Date().addingTimeInterval(0.2))
        hosting.layoutSubtreeIfNeeded()

        guard let rep = hosting.bitmapImageRepForCachingDisplay(in: hosting.bounds) else {
            XCTFail("Failed to allocate NSBitmapImageRep for \(fileURL.lastPathComponent)")
            return
        }
        hosting.cacheDisplay(in: hosting.bounds, to: rep)
        guard let data = rep.representation(using: .png, properties: [:]) else {
            XCTFail("Failed to encode PNG for \(fileURL.lastPathComponent)")
            return
        }
        try data.write(to: fileURL, options: .atomic)
        window.orderOut(nil)
    }

    func testGenerateIssue45UiSnapshots() throws {
        guard ProcessInfo.processInfo.environment["GENERATE_UI_SNAPSHOTS"] == "1" else {
            throw XCTSkip("Set GENERATE_UI_SNAPSHOTS=1 to render macOS UI snapshots")
        }

        let dir = try snapshotDirectory()
        let savedFollow = UserDefaults.standard.object(forKey: "hdr_picture_mode_follow_enabled")
        defer {
            if let savedFollow {
                UserDefaults.standard.set(savedFollow, forKey: "hdr_picture_mode_follow_enabled")
            } else {
                UserDefaults.standard.removeObject(forKey: "hdr_picture_mode_follow_enabled")
            }
        }

        let dualPreset = PicturePreset(
            id: "preset-cinema",
            name: "观影模式",
            values: [
                "picture_mode": "9",
                "picture_backlight": "45",
                "picture_contrast": "55",
                "freesync": "0",
            ],
            hdrValues: [
                "picture_mode": "17",
                "picture_backlight": "92",
                "picture_contrast": "60",
                "picture_local_dimming": "3",
            ]
        )
        let hdrOnlyPreset = PicturePreset(
            id: "preset-hdr-game",
            name: "HDR 游戏",
            values: ["freesync": "1"],
            hdrValues: [
                "picture_mode": "16",
                "picture_backlight": "100",
                "picture_contrast": "58",
                "picture_local_dimming": "3",
            ]
        )
        let sdrPreset = PicturePreset(
            id: "preset-office",
            name: "日间办公",
            values: [
                "picture_mode": "14",
                "picture_backlight": "38",
                "picture_contrast": "50",
                "freesync": "0",
            ]
        )

        // 1. PictureView with active preset in HDR mode
        let hdrState = AppState()
        hdrState.adb.ip = "192.168.1.20"
        hdrState.connectionStatus = .connected("192.168.1.20")
        hdrState.loadedPages = ["picture", "presets"]
        hdrState.loadingPages = []
        hdrState.hdrLastState = true
        hdrState.hdrPictureModeFollowEnabled = true
        hdrState.currentValues = [
            "picture_mode": "17",
            "picture_backlight": "92",
            "picture_brightness": "50",
            "picture_contrast": "60",
            "picture_saturation": "50",
            "picture_hue": "50",
            "picture_sharpness": "30",
            "picture_color_temperature": "1",
            "picture_local_dimming": "3",
            "tv_picture_light_sensor": "0",
        ]
        var hdrConfig = PresetConfiguration()
        hdrConfig.presets = [dualPreset, hdrOnlyPreset, sdrPreset]
        hdrConfig.activePresetID = dualPreset.id
        hdrConfig.activeDeviceIdentity = "192.168.1.20"
        hdrConfig.baseline = PresetBaseline(
            deviceIdentity: "192.168.1.20",
            values: ["picture_mode": "14", "picture_backlight": "50"],
            hdrValues: ["picture_mode": "18", "picture_backlight": "80"]
        )
        hdrState.presetConfiguration = hdrConfig

        try renderPNG(
            PictureView().environmentObject(hdrState),
            width: 780,
            height: 760,
            to: dir.appendingPathComponent("picture_view_hdr_preset.png")
        )

        // 2. PictureView with no preset active (mode-follow switch enabled)
        let noPresetState = AppState()
        noPresetState.adb.ip = "192.168.1.20"
        noPresetState.connectionStatus = .connected("192.168.1.20")
        noPresetState.loadedPages = ["picture", "presets"]
        noPresetState.loadingPages = []
        noPresetState.hdrLastState = false
        noPresetState.hdrPictureModeFollowEnabled = true
        noPresetState.currentValues = [
            "picture_mode": "14",
            "picture_backlight": "50",
            "picture_brightness": "50",
            "picture_contrast": "50",
            "picture_saturation": "50",
            "picture_hue": "50",
            "picture_sharpness": "30",
            "picture_color_temperature": "1",
            "picture_local_dimming": "2",
            "tv_picture_light_sensor": "0",
        ]
        var noPresetConfig = PresetConfiguration()
        noPresetConfig.presets = [dualPreset, hdrOnlyPreset, sdrPreset]
        noPresetConfig.activePresetID = nil
        noPresetConfig.activeDeviceIdentity = "192.168.1.20"
        noPresetState.presetConfiguration = noPresetConfig

        try renderPNG(
            PictureView().environmentObject(noPresetState),
            width: 780,
            height: 720,
            to: dir.appendingPathComponent("picture_view_no_preset.png")
        )

        // 3. PresetsView with dual-slot, HDR-only, and normal presets
        try renderPNG(
            PresetsView().environmentObject(hdrState),
            width: 780,
            height: 760,
            to: dir.appendingPathComponent("presets_view.png")
        )

        for name in ["picture_view_hdr_preset.png", "picture_view_no_preset.png", "presets_view.png"] {
            let path = dir.appendingPathComponent(name).path
            XCTAssertTrue(FileManager.default.fileExists(atPath: path), "Missing snapshot: \(name)")
        }
    }

    func testPresetsViewMultiDeviceSyncSnapshot() throws {
        guard ProcessInfo.processInfo.environment["GENERATE_UI_SNAPSHOTS"] == "1" else {
            throw XCTSkip("Set GENERATE_UI_SNAPSHOTS=1 to render macOS UI snapshots")
        }

        let dir = try snapshotDirectory()
        let savedSync = UserDefaults.standard.object(forKey: "multi_device_sync_enabled")
        let savedSyncTargets = UserDefaults.standard.object(forKey: "sync_targets_v1")
        defer {
            if let savedSync {
                UserDefaults.standard.set(savedSync, forKey: "multi_device_sync_enabled")
            } else {
                UserDefaults.standard.removeObject(forKey: "multi_device_sync_enabled")
            }
            if let savedSyncTargets {
                UserDefaults.standard.set(savedSyncTargets, forKey: "sync_targets_v1")
            } else {
                UserDefaults.standard.removeObject(forKey: "sync_targets_v1")
            }
        }

        let dualPreset = PicturePreset(
            id: "preset-cinema",
            name: "观影模式",
            values: [
                "picture_mode": "9",
                "picture_backlight": "45",
                "picture_contrast": "55",
                "freesync": "0",
            ],
            hdrValues: [
                "picture_mode": "17",
                "picture_backlight": "92",
                "picture_contrast": "60",
                "picture_local_dimming": "3",
            ]
        )
        let sdrPreset = PicturePreset(
            id: "preset-office",
            name: "日间办公",
            values: [
                "picture_mode": "14",
                "picture_backlight": "38",
                "picture_contrast": "50",
                "freesync": "0",
            ]
        )

        let leftIP = "192.168.1.20"
        let rightIP = "192.168.1.21"
        let now = Date()

        let syncState = AppState()
        syncState.multiDeviceModeEnabled = true
        syncState.adb.ip = leftIP
        syncState.connectionStatus = .connected("左屏 27U · \(leftIP)")
        syncState.loadedPages = ["picture", "presets"]
        syncState.loadingPages = []
        syncState.hdrLastState = true
        syncState.knownDevices = [
            KnownDevice(
                id: "SN-27U-LEFT",
                ip: leftIP,
                model: "MiTV-MUFF1",
                serial: "SN-27U-LEFT",
                alias: "左屏 27U",
                lastSeenAt: now
            ),
            KnownDevice(
                id: "SN-27U-RIGHT",
                ip: rightIP,
                model: "MiTV-MUFF1",
                serial: "SN-27U-RIGHT",
                alias: "右屏 27U",
                lastSeenAt: now
            ),
        ]

        var pool = MultiDeviceSessionPool()
        pool.upsert(DeviceSession(
            ip: leftIP,
            status: .connected("左屏 27U · \(leftIP)"),
            currentValues: [
                "picture_mode": "17",
                "picture_backlight": "92",
                "picture_contrast": "60",
            ],
            loadedPages: ["picture", "presets"],
            hdrLastState: true
        ))
        pool.upsert(DeviceSession(
            ip: rightIP,
            status: .connected("右屏 27U · \(rightIP)"),
            currentValues: [
                "picture_mode": "9",
                "picture_backlight": "45",
                "picture_contrast": "55",
            ],
            loadedPages: ["picture", "presets"],
            hdrLastState: false
        ))
        pool.setActive(ip: leftIP)
        syncState.multiDevicePool = pool
        syncState.syncTargetIPs = [rightIP]
        syncState.multiDeviceSyncEnabled = true
        syncState.devicePresets = [
            leftIP: dualPreset.id,
            rightIP: dualPreset.id,
        ]

        var config = PresetConfiguration()
        config.presets = [dualPreset, sdrPreset]
        config.activePresetID = dualPreset.id
        config.activeDeviceIdentity = leftIP
        config.baseline = PresetBaseline(
            deviceIdentity: leftIP,
            values: ["picture_mode": "14", "picture_backlight": "50"],
            hdrValues: ["picture_mode": "18", "picture_backlight": "80"]
        )
        syncState.presetConfiguration = config

        let fileURL = dir.appendingPathComponent("presets_view_multidevice_sync.png")
        try renderPNG(
            PresetsView().environmentObject(syncState),
            width: 780,
            height: 760,
            to: fileURL
        )
        XCTAssertTrue(FileManager.default.fileExists(atPath: fileURL.path), "Missing snapshot: \(fileURL.lastPathComponent)")
    }

    func testGenerateIssue47UpdateUiSnapshots() throws {
        guard ProcessInfo.processInfo.environment["GENERATE_UI_SNAPSHOTS"] == "1" else {
            throw XCTSkip("Set GENERATE_UI_SNAPSHOTS=1 to render macOS UI snapshots")
        }

        let dir = try snapshotDirectory()
        let updateState = AppState()
        updateState.adb.ip = "192.168.1.20"
        updateState.connectionStatus = .connected("192.168.1.20")
        updateState.loadedPages = ["home", "tools"]
        updateState.availableUpdate = AppUpdateInfo(
            version: "3.2.4",
            tag: "v3.2.4",
            url: UpdateChecker.releasesPageURL.absoluteString,
            notes: "- 新增分端自动检查更新与新版本提醒\n- 修复 ADB 保活守护检测空响应误报",
            latestTag: "v3.2.4"
        )
        updateState.updateBannerDismissed = false
        updateState.updateStatusText = "发现新版本 v3.2.4（点击查看更新内容或前往下载）。"

        try renderPNG(
            ContentView().environmentObject(updateState),
            width: 1020,
            height: 660,
            to: dir.appendingPathComponent("content_view_update_banner.png")
        )

        try renderPNG(
            UpdateDetailsSheet().environmentObject(updateState),
            width: 480,
            height: 360,
            to: dir.appendingPathComponent("update_details_sheet.png")
        )

        try renderPNG(
            UpdateAboutSectionCard().environmentObject(updateState).padding(24),
            width: 760,
            height: 260,
            to: dir.appendingPathComponent("tools_view_update_card.png")
        )

        for name in [
            "content_view_update_banner.png",
            "update_details_sheet.png",
            "tools_view_update_card.png",
        ] {
            let path = dir.appendingPathComponent(name).path
            XCTAssertTrue(FileManager.default.fileExists(atPath: path), "Missing snapshot: \(name)")
        }
    }
}
#endif
