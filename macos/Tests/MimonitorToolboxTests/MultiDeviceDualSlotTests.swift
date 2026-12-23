import XCTest
import MimonitorPresetCore
@testable import MimonitorToolbox

final class MultiDeviceDualSlotTests: XCTestCase {

    // MARK: - DeviceDualSlotBaseline

    func testBaselineEmptyState() {
        let baseline = DeviceDualSlotBaseline()
        XCTAssertTrue(baseline.isEmpty)
        XCTAssertTrue(baseline.composed(isHDR: false).isEmpty)
        XCTAssertTrue(baseline.composed(isHDR: true).isEmpty)
    }

    func testBaselineFreshSdrAndHdrCaptureAndPreserveOppositeSlot() {
        let sdrCapture = [
            "picture_mode": "14",
            "picture_backlight": "45",
            "picture_contrast": "50",
            "freesync": "0",
            PicturePresetPlan.soundOutputKey: "5",
        ]
        let hdrCapture = [
            "picture_mode": "18",
            "picture_backlight": "92",
            "picture_contrast": "60",
            "freesync": "1",
        ]

        // 1. Fresh SDR capture
        let afterSdr = DeviceDualSlotBaseline().updating(captured: sdrCapture, isHDR: false)
        XCTAssertFalse(afterSdr.isEmpty)
        XCTAssertTrue(afterSdr.hdrValues.isEmpty)
        XCTAssertEqual(afterSdr.composed(isHDR: false), sdrCapture)
        // Composing HDR from SDR-only baseline routes picture_mode (14 -> 18) and keeps shared keys only
        XCTAssertEqual(afterSdr.composed(isHDR: true), [
            "picture_mode": "18",
            "freesync": "0",
            PicturePresetPlan.soundOutputKey: "5",
        ])

        // 2. Subsequent HDR capture preserves SDR picture values and updates shared keys
        let afterBoth = afterSdr.updating(captured: hdrCapture, isHDR: true)
        XCTAssertEqual(afterBoth.values["picture_mode"], "14")
        XCTAssertEqual(afterBoth.values["picture_backlight"], "45")
        XCTAssertEqual(afterBoth.values["picture_contrast"], "50")
        XCTAssertEqual(afterBoth.values["freesync"], "1")
        XCTAssertEqual(afterBoth.values[PicturePresetPlan.soundOutputKey], "5")
        XCTAssertEqual(afterBoth.hdrValues, [
            "picture_mode": "18",
            "picture_backlight": "92",
            "picture_contrast": "60",
        ])

        XCTAssertEqual(afterBoth.composed(isHDR: false), [
            "picture_mode": "14",
            "picture_backlight": "45",
            "picture_contrast": "50",
            "freesync": "1",
            PicturePresetPlan.soundOutputKey: "5",
        ])
        XCTAssertEqual(afterBoth.composed(isHDR: true), [
            "picture_mode": "18",
            "picture_backlight": "92",
            "picture_contrast": "60",
            "freesync": "1",
            PicturePresetPlan.soundOutputKey: "5",
        ])

        // 3. Subsequent SDR update preserves existing HDR slot
        let updatedSdr = afterBoth.updating(captured: [
            "picture_mode": "10",
            "picture_backlight": "35",
            "freesync": "0",
        ], isHDR: false)
        XCTAssertEqual(updatedSdr.hdrValues, [
            "picture_mode": "18",
            "picture_backlight": "92",
            "picture_contrast": "60",
        ])
        XCTAssertEqual(updatedSdr.composed(isHDR: false), [
            "picture_mode": "10",
            "picture_backlight": "35",
            "freesync": "0",
            PicturePresetPlan.soundOutputKey: "5",
        ])
        XCTAssertEqual(updatedSdr.composed(isHDR: true)["picture_backlight"], "92")
        XCTAssertEqual(updatedSdr.composed(isHDR: true)["freesync"], "0")
    }

    func testBaselineFreshHdrCaptureStoresSharedInValuesAndPictureInHdrValues() {
        let hdrCapture = [
            "picture_mode": "16",
            "picture_backlight": "95",
            "freesync": "1",
        ]
        let baseline = DeviceDualSlotBaseline().updating(captured: hdrCapture, isHDR: true)
        XCTAssertEqual(baseline.values, ["freesync": "1"])
        XCTAssertEqual(baseline.hdrValues, ["picture_mode": "16", "picture_backlight": "95"])
        XCTAssertEqual(baseline.composed(isHDR: true), hdrCapture)
        // SDR fallback routes game HDR mode 16 -> SDR mode 10 + shared freesync
        XCTAssertEqual(baseline.composed(isHDR: false), ["freesync": "1", "picture_mode": "10"])
    }

    func testBaselineDecodesLegacyFlatSdrAndHdrJsonAndRoundtripsDualSlot() throws {
        // Legacy flat SDR blob
        let legacySdrData = try JSONEncoder().encode([
            "picture_mode": "14",
            "picture_backlight": "48",
            "freesync": "0",
        ])
        let decodedSdr = try JSONDecoder().decode(DeviceDualSlotBaseline.self, from: legacySdrData)
        XCTAssertEqual(decodedSdr.values, ["picture_mode": "14", "picture_backlight": "48", "freesync": "0"])
        XCTAssertTrue(decodedSdr.hdrValues.isEmpty)
        XCTAssertEqual(decodedSdr.composed(isHDR: false)["picture_backlight"], "48")

        // Legacy flat HDR blob splits picture keys into hdrValues and shared keys into values
        let legacyHdrData = try JSONEncoder().encode([
            "picture_mode": "18",
            "picture_backlight": "90",
            "freesync": "1",
            PicturePresetPlan.soundOutputKey: "8",
        ])
        let decodedHdr = try JSONDecoder().decode(DeviceDualSlotBaseline.self, from: legacyHdrData)
        XCTAssertEqual(decodedHdr.values, ["freesync": "1", PicturePresetPlan.soundOutputKey: "8"])
        XCTAssertEqual(decodedHdr.hdrValues, ["picture_mode": "18", "picture_backlight": "90"])
        XCTAssertEqual(decodedHdr.composed(isHDR: true), [
            "picture_mode": "18",
            "picture_backlight": "90",
            "freesync": "1",
            PicturePresetPlan.soundOutputKey: "8",
        ])
        XCTAssertEqual(decodedHdr.composed(isHDR: false), [
            "picture_mode": "14",
            "freesync": "1",
            PicturePresetPlan.soundOutputKey: "8",
        ])

        // Empty legacy JSON object
        let emptyDecoded = try JSONDecoder().decode(DeviceDualSlotBaseline.self, from: Data("{}".utf8))
        XCTAssertTrue(emptyDecoded.isEmpty)

        // New dual-slot JSON roundtrip
        let dualSlot = DeviceDualSlotBaseline(
            values: ["picture_mode": "14", "picture_backlight": "42", "freesync": "1"],
            hdrValues: ["picture_mode": "18", "picture_backlight": "96"]
        )
        let encoded = try JSONEncoder().encode(dualSlot)
        let roundtripped = try JSONDecoder().decode(DeviceDualSlotBaseline.self, from: encoded)
        XCTAssertEqual(roundtripped, dualSlot)

        // Mixed dictionary migration (device_baselines_v1 format)
        let mixedJson = """
        {
          "192.168.1.10": {"picture_mode": "14", "picture_backlight": "50", "freesync": "0"},
          "192.168.1.11": {"values": {"picture_mode": "10", "freesync": "1"}, "hdrValues": {"picture_mode": "16", "picture_backlight": "88"}}
        }
        """
        let map = try JSONDecoder().decode([String: DeviceDualSlotBaseline].self, from: Data(mixedJson.utf8))
        XCTAssertEqual(map["192.168.1.10"]?.values["picture_backlight"], "50")
        XCTAssertEqual(map["192.168.1.11"]?.hdrValues["picture_backlight"], "88")
        XCTAssertEqual(map["192.168.1.11"]?.values["picture_mode"], "10")
    }

    // MARK: - MasterSyncedSlotStore

    func testMasterSyncedSlotStoreTracksSdrHdrAndSharedIndependently() {
        var store = MasterSyncedSlotStore()
        XCTAssertTrue(store.isEmpty)

        store.record(values: [
            "picture_mode": "14",
            "picture_backlight": "40",
            "freesync": "0",
        ], isHDR: false)
        XCTAssertFalse(store.isEmpty)
        XCTAssertEqual(store.composed(isHDR: false), [
            "picture_mode": "14",
            "picture_backlight": "40",
            "freesync": "0",
        ])
        XCTAssertEqual(store.composed(isHDR: true), [
            "picture_mode": "18",
            "freesync": "0",
        ])

        store.record(values: [
            "picture_mode": "18",
            "picture_backlight": "95",
            "freesync": "1",
        ], isHDR: true)
        XCTAssertEqual(store.composed(isHDR: false), [
            "picture_mode": "14",
            "picture_backlight": "40",
            "freesync": "1",
        ])
        XCTAssertEqual(store.composed(isHDR: true), [
            "picture_mode": "18",
            "picture_backlight": "95",
            "freesync": "1",
        ])

        // Single-key updates only affect the matching slot for picture keys, and both slots for shared keys
        store.recordSingle(key: "picture_backlight", value: "55", isHDR: false)
        store.recordSingle(key: "picture_contrast", value: "62", isHDR: true)
        store.recordSingle(key: PicturePresetPlan.soundOutputKey, value: "8", isHDR: true)

        XCTAssertEqual(store.composed(isHDR: false)["picture_backlight"], "55")
        XCTAssertNil(store.composed(isHDR: false)["picture_contrast"])
        XCTAssertEqual(store.composed(isHDR: false)[PicturePresetPlan.soundOutputKey], "8")

        XCTAssertEqual(store.composed(isHDR: true)["picture_backlight"], "95")
        XCTAssertEqual(store.composed(isHDR: true)["picture_contrast"], "62")
        XCTAssertEqual(store.composed(isHDR: true)[PicturePresetPlan.soundOutputKey], "8")

        store.clear()
        XCTAssertTrue(store.isEmpty)
        XCTAssertTrue(store.composed(isHDR: false).isEmpty)
        XCTAssertTrue(store.composed(isHDR: true).isEmpty)
    }

    // MARK: - MultiDeviceSlotPolicy

    func testShouldUseMonitorSideHDRMatrix() {
        // Solo external display: keep host-side EDR fast path
        XCTAssertFalse(MultiDeviceSlotPolicy.shouldUseMonitorSideHDR(
            multiDeviceModeEnabled: false, connectedDeviceCount: 1, externalDisplayCount: 1
        ))
        XCTAssertFalse(MultiDeviceSlotPolicy.shouldUseMonitorSideHDR(
            multiDeviceModeEnabled: true, connectedDeviceCount: 1, externalDisplayCount: 1
        ))
        XCTAssertFalse(MultiDeviceSlotPolicy.shouldUseMonitorSideHDR(
            multiDeviceModeEnabled: false, connectedDeviceCount: 1, externalDisplayCount: 0
        ))

        // 2+ external displays: always monitor-side to avoid cross-screen EDR poisoning
        XCTAssertTrue(MultiDeviceSlotPolicy.shouldUseMonitorSideHDR(
            multiDeviceModeEnabled: false, connectedDeviceCount: 1, externalDisplayCount: 2
        ))
        XCTAssertTrue(MultiDeviceSlotPolicy.shouldUseMonitorSideHDR(
            multiDeviceModeEnabled: true, connectedDeviceCount: 1, externalDisplayCount: 2
        ))

        // 2+ connected monitor sessions (even if one is on another input so externalDisplayCount == 1)
        XCTAssertTrue(MultiDeviceSlotPolicy.shouldUseMonitorSideHDR(
            multiDeviceModeEnabled: true, connectedDeviceCount: 2, externalDisplayCount: 1
        ))
        XCTAssertTrue(MultiDeviceSlotPolicy.shouldUseMonitorSideHDR(
            multiDeviceModeEnabled: true, connectedDeviceCount: 2, externalDisplayCount: 2
        ))
    }

    func testPresetActionTargetIPsSingleUnsyncedAndSynced() {
        let connected = ["192.168.1.10", "192.168.1.11", "192.168.1.12", "192.168.1.11"]
        let synced: Set<String> = ["192.168.1.11", "192.168.1.99"]

        // Single-device mode: only activeIP even if sync flag is true
        XCTAssertEqual(
            MultiDeviceSlotPolicy.presetActionTargetIPs(
                multiDeviceModeEnabled: false,
                multiDeviceSyncEnabled: true,
                activeIP: " 192.168.1.10 ",
                connectedIPs: connected,
                syncTargetIPs: synced
            ),
            ["192.168.1.10"]
        )

        // Multi-device unsynced: only activeIP
        XCTAssertEqual(
            MultiDeviceSlotPolicy.presetActionTargetIPs(
                multiDeviceModeEnabled: true,
                multiDeviceSyncEnabled: false,
                activeIP: "192.168.1.10",
                connectedIPs: connected,
                syncTargetIPs: synced
            ),
            ["192.168.1.10"]
        )

        // Multi-device synced: master first, then connected & synced targets, stable order, deduplicated
        XCTAssertEqual(
            MultiDeviceSlotPolicy.presetActionTargetIPs(
                multiDeviceModeEnabled: true,
                multiDeviceSyncEnabled: true,
                activeIP: "192.168.1.10",
                connectedIPs: connected,
                syncTargetIPs: synced
            ),
            ["192.168.1.10", "192.168.1.11"]
        )

        // Empty activeIP handling
        XCTAssertEqual(
            MultiDeviceSlotPolicy.presetActionTargetIPs(
                multiDeviceModeEnabled: false,
                multiDeviceSyncEnabled: false,
                activeIP: "   ",
                connectedIPs: connected,
                syncTargetIPs: synced
            ),
            []
        )
        XCTAssertEqual(
            MultiDeviceSlotPolicy.presetActionTargetIPs(
                multiDeviceModeEnabled: true,
                multiDeviceSyncEnabled: true,
                activeIP: "",
                connectedIPs: connected,
                syncTargetIPs: synced
            ),
            ["192.168.1.11"]
        )
    }

    func testShouldBroadcastSlotEditImmediately() {
        XCTAssertTrue(MultiDeviceSlotPolicy.shouldBroadcastSlotEditImmediately(masterIsHDR: false, targetIsHDR: false))
        XCTAssertTrue(MultiDeviceSlotPolicy.shouldBroadcastSlotEditImmediately(masterIsHDR: true, targetIsHDR: true))
        XCTAssertFalse(MultiDeviceSlotPolicy.shouldBroadcastSlotEditImmediately(masterIsHDR: true, targetIsHDR: false))
        XCTAssertFalse(MultiDeviceSlotPolicy.shouldBroadcastSlotEditImmediately(masterIsHDR: false, targetIsHDR: true))
    }

    func testShouldClearTargetPresetOnSyncBroadcast() {
        XCTAssertFalse(MultiDeviceSlotPolicy.shouldClearTargetPresetOnSyncBroadcast(
            masterActivePresetID: "preset-a",
            targetActivePresetID: "preset-a"
        ))
        XCTAssertTrue(MultiDeviceSlotPolicy.shouldClearTargetPresetOnSyncBroadcast(
            masterActivePresetID: "preset-a",
            targetActivePresetID: "preset-b"
        ))
        XCTAssertTrue(MultiDeviceSlotPolicy.shouldClearTargetPresetOnSyncBroadcast(
            masterActivePresetID: nil,
            targetActivePresetID: "preset-a"
        ))
        XCTAssertTrue(MultiDeviceSlotPolicy.shouldClearTargetPresetOnSyncBroadcast(
            masterActivePresetID: "preset-a",
            targetActivePresetID: nil
        ))
        XCTAssertTrue(MultiDeviceSlotPolicy.shouldClearTargetPresetOnSyncBroadcast(
            masterActivePresetID: nil,
            targetActivePresetID: nil
        ))
        XCTAssertTrue(MultiDeviceSlotPolicy.shouldClearTargetPresetOnSyncBroadcast(
            masterActivePresetID: "",
            targetActivePresetID: ""
        ))
    }

    // MARK: - DeviceSession Runtime Fields & Pool Snapshot Roundtrip

    func testDeviceSessionDefaultRuntimeFieldsAndPoolRoundtrip() {
        let defaultSession = DeviceSession(ip: "192.168.1.10")
        XCTAssertNil(defaultSession.hdrLastState)
        XCTAssertNil(defaultSession.hdrLastKnownPrimaryMode)
        XCTAssertEqual(defaultSession.hdrStateSource, "")
        XCTAssertNil(defaultSession.crosshairLastMode)
        XCTAssertNil(defaultSession.ldDeviceSuspendedPushed)

        var pool = MultiDeviceSessionPool()
        let left = DeviceSession(
            ip: "192.168.1.10",
            status: .connected("左屏"),
            currentValues: ["picture_mode": "18"],
            loadedPages: ["picture"],
            activeSource: "29",
            activeSoundOutput: "5",
            is4KUI: true,
            guardianStatus: "运行中",
            hdrLastState: true,
            hdrLastKnownPrimaryMode: 14,
            hdrStateSource: "显示器模式",
            crosshairLastMode: "18",
            ldDeviceSuspendedPushed: true
        )
        let right = DeviceSession(
            ip: "192.168.1.11",
            status: .connected("右屏"),
            currentValues: ["picture_mode": "10"],
            loadedPages: ["picture", "game"],
            activeSource: "23",
            activeSoundOutput: "8",
            is4KUI: false,
            guardianStatus: "未运行",
            hdrLastState: false,
            hdrLastKnownPrimaryMode: 10,
            hdrStateSource: "显示器模式",
            crosshairLastMode: "10",
            ldDeviceSuspendedPushed: false
        )
        pool.upsert(left)
        pool.upsert(right)
        pool.setActive(ip: left.ip)

        XCTAssertEqual(pool.sessions["192.168.1.10"], left)
        XCTAssertEqual(pool.sessions["192.168.1.11"], right)
        XCTAssertEqual(pool.sessions["192.168.1.10"]?.hdrLastState, true)
        XCTAssertEqual(pool.sessions["192.168.1.11"]?.hdrLastState, false)
        XCTAssertEqual(pool.sessions["192.168.1.10"]?.hdrLastKnownPrimaryMode, 14)
        XCTAssertEqual(pool.sessions["192.168.1.11"]?.hdrLastKnownPrimaryMode, 10)
        XCTAssertEqual(pool.sessions["192.168.1.10"]?.crosshairLastMode, "18")
        XCTAssertEqual(pool.sessions["192.168.1.11"]?.crosshairLastMode, "10")
        XCTAssertEqual(pool.sessions["192.168.1.10"]?.ldDeviceSuspendedPushed, true)
        XCTAssertEqual(pool.sessions["192.168.1.11"]?.ldDeviceSuspendedPushed, false)
    }
}
