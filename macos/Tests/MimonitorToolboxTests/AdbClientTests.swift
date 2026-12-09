import Foundation
import XCTest
@testable import MimonitorToolbox

final class AdbClientTests: XCTestCase {
    func testScanProbeReadsModelFromExplicitTargetAndLeavesCurrentIpUnchanged() throws {
        try fake("""
        case "$1" in
          connect|disconnect) [ "$2" = "192.168.1.40:5555" ] || exit 2 ;;
          -s)
            [ "$2" = "192.168.1.40:5555" ] || exit 2
            case "$3" in
              get-state) echo device ;;
              shell) echo MiTV-Monitor ;;
            esac ;;
          *) exit 2 ;;
        esac
        """) { client in
            let device = client.probeScannedDevice(ip: "192.168.1.40")
            XCTAssertEqual(device, ScannedDevice(ip: "192.168.1.40", model: "MiTV-Monitor"))
            XCTAssertEqual(client.ip, "192.168.1.20")
        }
    }

    func testScanProbeParsesStructuredSerialAlongWithModel() throws {
        try fake("""
        case "$1" in
          connect|disconnect) [ "$2" = "192.168.1.41:5555" ] || exit 2 ;;
          -s)
            [ "$2" = "192.168.1.41:5555" ] || exit 2
            case "$3" in
              get-state) echo device ;;
              shell)
                echo "model=MiTV-MUFF1"
                echo "serial=SN-LEFT-001"
                echo "boot_serial=SN-LEFT-001"
                echo "wlan_mac=aa:bb:cc:dd:ee:ff"
                echo "eth_mac="
                ;;
            esac ;;
          *) exit 2 ;;
        esac
        """) { client in
            let device = client.probeScannedDevice(ip: "192.168.1.41")
            XCTAssertEqual(device, ScannedDevice(ip: "192.168.1.41", model: "MiTV-MUFF1", serial: "SN-LEFT-001"))
        }
    }

    func testScanProbeRejectsUnauthorizedAndFailedModelReads() throws {
        try fake("""
        case "$3" in
          get-state) echo unauthorized ;;
          shell) echo MiTV-Monitor ;;
        esac
        """) { client in XCTAssertNil(client.probeScannedDevice(ip: "192.168.1.40")) }
        try fake("""
        case "$3" in
          get-state) echo device ;;
          shell) echo 'error: device offline'; exit 1 ;;
        esac
        """) { client in XCTAssertNil(client.probeScannedDevice(ip: "192.168.1.40")) }
    }
    private func fake(_ script: String, test: (AdbClient) throws -> Void) throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent("preset-adb-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let executable = directory.appendingPathComponent("adb")
        try ("#!/bin/sh\n" + script).write(to: executable, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: executable.path)
        let client = AdbClient(adbPath: executable.path)
        client.ip = "192.168.1.20"
        try test(client)
    }

    /// 与 `fake` 类似，但把每次 adb 调用的首参（命令名）记进日志，便于断言是否重启了 server。
    private func fakeAdbLogging(_ script: String, test: (AdbClient, URL) throws -> Void) throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent("adb-log-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let log = directory.appendingPathComponent("calls.log")
        let executable = directory.appendingPathComponent("adb")
        let full = "#!/bin/sh\necho \"$1\" >> \"\(log.path)\"\n" + script
        try full.write(to: executable, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: executable.path)
        let client = AdbClient(adbPath: executable.path)
        client.ip = "192.168.1.20"
        try test(client, log)
    }

    /// 问题 3：共享 server 上还有别的设备在线时，本机连接失败绝不能重启 server（会踢掉其余设备）。
    func testEnsureConnectedKeepsSharedServerWhenOtherDeviceOnline() throws {
        try fakeAdbLogging("""
        case "$1" in
          -s) case "$3" in
                get-state) echo unauthorized ;;
                shell) exit 1 ;;
              esac ;;
          connect) exit 1 ;;
          devices) printf 'List of devices attached\\n192.168.1.99:5555\\tdevice\\n' ;;
          *) exit 0 ;;
        esac
        """) { client, log in
            let result = client.ensureConnected()
            XCTAssertFalse(result.ok)
            let calls = (try? String(contentsOf: log, encoding: .utf8)) ?? ""
            XCTAssertTrue(calls.contains("devices"), "应先查询共享 server 上的其他设备")
            XCTAssertFalse(calls.contains("kill-server"), "有其他设备在线时不应重启共享 server")
        }
    }

    /// 单屏恢复行为保留：没有其他设备在线时，连接失败仍允许重启 server 自救。
    func testEnsureConnectedRestartsServerWhenNoOtherDeviceOnline() throws {
        try fakeAdbLogging("""
        case "$1" in
          -s) case "$3" in
                get-state) echo unauthorized ;;
                shell) exit 1 ;;
              esac ;;
          connect) exit 1 ;;
          devices) printf 'List of devices attached\\n' ;;
          *) exit 0 ;;
        esac
        """) { client, log in
            let result = client.ensureConnected()
            XCTAssertFalse(result.ok)
            let calls = (try? String(contentsOf: log, encoding: .utf8)) ?? ""
            XCTAssertTrue(calls.contains("kill-server"), "无其他设备在线时应保留重启 server 的自救路径")
        }
    }

    func testCheckedShellRejectsNonzeroExitAndBinderExceptions() throws {
        try fake("echo 'device offline'; exit 1\n") { client in
            XCTAssertThrowsError(try client.checkedShell("settings list global", target: "192.168.1.20:5555"))
        }
        try fake("echo 'Parcel: Exception occurred'; exit 0\n") { client in
            XCTAssertThrowsError(try client.checkedShell("service call TvService", target: "192.168.1.20:5555"))
        }
    }

    func testCheckedShellUsesCapturedTargetNotChangedIp() throws {
        try fake("printf '%s\\n' \"$@\"\n") { client in
            client.ip = "192.168.1.30"
            let output = try client.checkedShell("echo test", target: "192.168.1.20:5555")
            XCTAssertTrue(output.contains("192.168.1.20:5555"))
            XCTAssertFalse(output.contains("192.168.1.30:5555"))
        }
    }

    func testTransactionPreventsCommandsFromInterleavingWithPresetBatch() throws {
        try fake("printf '%s\\n' \"$@\"\n") { client in
            let lock = NSLock()
            var order: [String] = []
            let started = DispatchSemaphore(value: 0)
            let contenderStarted = DispatchSemaphore(value: 0)
            let finished = DispatchGroup()
            finished.enter()
            DispatchQueue.global().async {
                client.transaction {
                    _ = client.shell("first")
                    lock.lock(); order.append("first"); lock.unlock()
                    started.signal()
                    contenderStarted.wait()
                    Thread.sleep(forTimeInterval: 0.05)
                    _ = client.shell("second")
                    lock.lock(); order.append("second"); lock.unlock()
                }
                finished.leave()
            }
            finished.enter()
            DispatchQueue.global().async {
                started.wait()
                contenderStarted.signal()
                _ = client.shell("contender")
                lock.lock(); order.append("contender"); lock.unlock()
                finished.leave()
            }
            XCTAssertEqual(finished.wait(timeout: .now() + 5), .success)
            XCTAssertEqual(order, ["first", "second", "contender"])
        }
    }

    func testDisconnectUsesCapturedTargetAfterCurrentIpWasCleared() throws {
        let directory = FileManager.default.temporaryDirectory
            .appendingPathComponent("mimonitor-adb-test-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }

        let fakeAdb = directory.appendingPathComponent("adb")
        try "#!/bin/sh\nprintf '%s\\n' \"$@\"\n".write(to: fakeAdb, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: fakeAdb.path)

        let client = AdbClient(adbPath: fakeAdb.path)
        client.ip = ""

        XCTAssertEqual(client.disconnect(ip: "192.168.1.20"), "disconnect\n192.168.1.20:5555\n")
    }

    func testSetSoundOutputUsesTvServiceAndChecksErrors() throws {
        try fake("printf '%s\\n' \"$@\"\n") { client in
            XCTAssertNoThrow(try client.setSoundOutput(8))
        }
        try fake("echo 'Parcel: Exception occurred'; exit 0\n") { client in
            XCTAssertThrowsError(try client.setSoundOutput(5))
        }
    }

    func testServiceCallParcelParsingAndVolumeVerification() throws {
        XCTAssertTrue(AdbClient.serviceCallSucceeded("Result: Parcel(00000000 00000019   '........')"))
        XCTAssertFalse(AdbClient.serviceCallSucceeded("Result: Parcel(Exception occurred)"))
        XCTAssertEqual(AdbClient.parseServiceCallInt("Result: Parcel(\t00000000 00000019   '........')"), 25)
        XCTAssertNil(AdbClient.parseServiceCallInt("Result: Parcel(00000000    '....')"))

        try fake("""
        case "$*" in
          *"service call audio 22 i32 3"*) echo "Result: Parcel(\t00000000 0000002a   '....*...')" ;;
          *"service call audio 17 i32 3"*) echo "Result: Parcel(\t00000000 00000001   '........')" ;;
          *"service call audio 12 i32 3 i32 42 i32 1"*) echo "Result: Parcel(00000000    '....')" ;;
          *) echo "Result: Parcel(00000000    '....')" ;;
        esac
        """) { client in
            XCTAssertEqual(client.mediaVolume(), 42)
            XCTAssertEqual(client.mediaMuted(), true)
            XCTAssertTrue(client.setMediaVolume(42, showUI: true))
        }
    }

    func testAdbEnvironmentDisablesMDNSForEveryServerStartupPath() {
        let client = AdbClient(adbPath: "/usr/bin/true", serverPort: "5038")
        let env = client.adbEnvironment(base: [:])
        XCTAssertEqual(env["ANDROID_ADB_SERVER_PORT"], "5038")
        XCTAssertEqual(env["ADB_MDNS"], "0")

        let explicit = client.adbEnvironment(base: ["ADB_MDNS": "1"])
        XCTAssertEqual(explicit["ADB_MDNS"], "1")
    }

    func testVolumeVerificationDoesNotMaskMuteBinderTransaction() throws {
        let log = FileManager.default.temporaryDirectory
            .appendingPathComponent("adb-mute-verify-\(UUID().uuidString).log")
        defer { try? FileManager.default.removeItem(at: log) }

        try fake("""
        case "$*" in
          *"service call audio 22 i32 3"*) echo "Result: Parcel(\t00000000 0000002a   '....*...')" ;;
          *"service call audio 17 i32 3"*) echo "Result: Parcel(\t00000000 00000000   '........')" ;;
          *"service call audio 12"*) echo "Result: Parcel(00000000    '....')" ;;
          *"service call audio 10"*) echo "Result: Parcel(00000000    '....')" ;;
          *"input keyevent"*) echo "$*" >> "\(log.path)" ;;
          *) echo "" ;;
        esac
        """) { client in
            XCTAssertTrue(client.setMediaVolume(42))
            // txn 12 已验证通过；txn 10 返回成功但静音状态没变，必须独立回读并回退。
            XCTAssertFalse(client.setMediaMuted(true))
            let commands = (try? String(contentsOf: log, encoding: .utf8)) ?? ""
            XCTAssertTrue(commands.contains("KEYCODE_VOLUME_MUTE"))
        }
    }

    func testMuteVerificationDoesNotMaskVolumeBinderTransaction() throws {
        let log = FileManager.default.temporaryDirectory
            .appendingPathComponent("adb-volume-verify-\(UUID().uuidString).log")
        defer { try? FileManager.default.removeItem(at: log) }

        try fake("""
        case "$*" in
          *"service call audio 22 i32 3"*) echo "Result: Parcel(\t00000000 00000028   '....(...)'" ;;
          *"service call audio 17 i32 3"*) echo "Result: Parcel(\t00000000 00000001   '........')" ;;
          *"service call audio 12"*) echo "Result: Parcel(00000000    '....')" ;;
          *"service call audio 10"*) echo "Result: Parcel(00000000    '....')" ;;
          *"input keyevent"*) echo "$*" >> "\(log.path)" ;;
          *) echo "" ;;
        esac
        """) { client in
            XCTAssertTrue(client.setMediaMuted(true))
            // txn 10 已验证通过；txn 12 返回成功但音量没变，必须独立回读并回退。
            XCTAssertFalse(client.setMediaVolume(42))
            let commands = (try? String(contentsOf: log, encoding: .utf8)) ?? ""
            XCTAssertTrue(commands.contains("KEYCODE_VOLUME_UP"))
        }
    }

    func testScanProbeCachesUnauthorizedAndNonMitvIPsUntilCleared() throws {
        let logFile = FileManager.default.temporaryDirectory
            .appendingPathComponent("adb-scan-cache-\(UUID().uuidString).log")
        defer { try? FileManager.default.removeItem(at: logFile) }

        try fake("""
        echo "$*" >> "\(logFile.path)"
        case "$1" in
          connect|disconnect) exit 0 ;;
          -s)
            case "$2:$3" in
              "192.168.1.50:5555:get-state") echo unauthorized ;;
              "192.168.1.60:5555:get-state") echo device ;;
              "192.168.1.60:5555:shell") echo "Pixel 8" ;;
              "192.168.1.70:5555:get-state") echo device ;;
              "192.168.1.70:5555:shell") echo "MiTV-MFFU1" ;;
            esac ;;
        esac
        """) { client in
            XCTAssertNil(client.probeScannedDevice(ip: "192.168.1.50"))
            XCTAssertEqual(client.probeScannedDevice(ip: "192.168.1.60")?.model, "Pixel 8")
            XCTAssertEqual(client.probeScannedDevice(ip: "192.168.1.70")?.model, "MiTV-MFFU1")

            let firstCount = (try? String(contentsOf: logFile))?.split(separator: "\n").count ?? 0
            // Repeat auto probes skip unauthorized / non-MiTV IPs without invoking adb connect
            XCTAssertNil(client.probeScannedDevice(ip: "192.168.1.50"))
            XCTAssertNil(client.probeScannedDevice(ip: "192.168.1.60"))
            let afterSkippedCount = (try? String(contentsOf: logFile))?.split(separator: "\n").count ?? 0
            XCTAssertEqual(firstCount, afterSkippedCount)

            client.clearIgnoredScanIPs()
            XCTAssertEqual(client.probeScannedDevice(ip: "192.168.1.60")?.model, "Pixel 8")
            let afterClearedCount = (try? String(contentsOf: logFile))?.split(separator: "\n").count ?? 0
            XCTAssertGreaterThan(afterClearedCount, afterSkippedCount)
        }
    }

    func testScreenOffOnlineMatchesMtkInvertedAudioOnlySemantics() {
        // MTK g_audio__audio only / power_picture_off: 0 = 息屏(关闭画面), 1 = 正常亮屏
        XCTAssertTrue(RegisterMap.isScreenOffOnline(["power_picture_off": "0"]))
        XCTAssertTrue(RegisterMap.isScreenOffOnline(["power_picture_off": " 0\n"]))
        XCTAssertFalse(RegisterMap.isScreenOffOnline(["power_picture_off": "1"]))
        XCTAssertFalse(RegisterMap.isScreenOffOnline(["power_picture_off": "null"]))
        XCTAssertFalse(RegisterMap.isScreenOffOnline(["power_picture_off": ""]))
        XCTAssertFalse(RegisterMap.isScreenOffOnline([:]))
    }

    func testClassifyWatchedKeyPagesMapsDeviceEventsToTargetPages() {
        XCTAssertEqual(RegisterMap.classifyWatchedKeyPages("picture_mode"), ["picture", "game"])
        XCTAssertEqual(RegisterMap.classifyWatchedKeyPages("picture_preset_scenario"), ["picture", "game"])
        XCTAssertEqual(RegisterMap.classifyWatchedKeyPages("power_picture_off"), ["picture", "game"])
        XCTAssertEqual(RegisterMap.classifyWatchedKeyPages("jni:g_disp__disp_back_light"), ["picture"])
        XCTAssertEqual(RegisterMap.classifyWatchedKeyPages("front_sight_index"), ["game"])
        XCTAssertEqual(RegisterMap.classifyWatchedKeyPages("mitv.tvplayer.hdmi.last.source"), ["source", "game", "picture"])
        XCTAssertEqual(RegisterMap.classifyWatchedKeyPages("atmosphere_light_color_value"), ["light"])
        XCTAssertEqual(RegisterMap.classifyWatchedKeyPages("unrelated_key"), [])
    }

    func testParseIsDisplayingExternalSource() {
        XCTAssertEqual(
            AdbClient.parseIsDisplayingExternalSource(
                "  mCurrentFocus=Window{1a2b3c u0 com.xiaomi.mitv.tvplayer/com.xiaomi.mitv.tvplayer.ExternalSourceActivity}\n"
            ),
            true
        )
        XCTAssertEqual(
            AdbClient.parseIsDisplayingExternalSource(
                "  mCurrentFocus=Window{1a2b3c u0 StatusBar}\n"
                    + "  mFocusedApp=AppWindowToken{4d5e6f ActivityRecord{com.xiaomi.mitv.tvplayer/.ExternalSourceActivity}}\n"
            ),
            true
        )
        XCTAssertEqual(
            AdbClient.parseIsDisplayingExternalSource(
                "  mCurrentFocus=Window{9a8b7c u0 com.ktcp.tvvideo/com.ktcp.video.activity.HomeActivity}\n"
                    + "  mFocusedApp=AppWindowToken{112233 ActivityRecord{com.ktcp.tvvideo/.activity.HomeActivity}}\n"
            ),
            false
        )
        XCTAssertNil(AdbClient.parseIsDisplayingExternalSource(""))
        XCTAssertNil(AdbClient.parseIsDisplayingExternalSource("error: device offline"))
    }
}
