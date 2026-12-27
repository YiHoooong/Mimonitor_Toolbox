import Foundation
import XCTest
@testable import MimonitorToolbox

final class GuardianStatusTests: XCTestCase {
    /// 合并 shell 成功跑通时的 11 行输出（key 无条件 echo，值可为空）。
    private func raw(
        acc: String = "com.yihoooong.monitorguardian/com.yihoooong.monitorguardian.AdbGuardianAccessibilityService",
        path: String = "package:/data/app/com.yihoooong.monitorguardian/base.apk",
        pid: String = "1234",
        mask: String = "-134250497",
        adbEnabled: String = "1",
        servicePort: String = "5555",
        persistPort: String = "5555",
        adbd: String = "running",
        stopped: String = "",
        legacy: String = ""
    ) -> String {
        """
        __ACC__=\(acc)
        __PATH__=\(path)
        __PID__=\(pid)
        __MASK__=\(mask)
        __ADB_EN__=\(adbEnabled)
        __WIFI_EN__=0
        __SRV_PORT__=\(servicePort)
        __PERSIST_PORT__=\(persistPort)
        __ADBD__=\(adbd)
        __STOPPED__=\(stopped)
        __LEGACY__=\(legacy)
        """
    }

    // 重连刚完成 / 设备刚唤醒时首条 shell 偶发空响应：应报"检测失败（未知）"，
    // 不能把缺失字段默认成空后误报成未安装/adb_enabled≠1/端口≠5555…六项全坏。
    func testEmptyResponseIsReadFailureNotAllChecksFailed() {
        let s = GuardianStatus.parse(raw: "")
        XCTAssertTrue(s.readFailed)
        XCTAssertFalse(s.ok)
        XCTAssertTrue(s.summary.contains("检测失败"))
        XCTAssertFalse(s.summary.contains("未安装"))
        XCTAssertFalse(s.summary.contains("mask 异常"))
    }

    func testDisconnectedResponseIsReadFailure() {
        let s = GuardianStatus.parse(raw: "error: device offline")
        XCTAssertTrue(s.readFailed)
        XCTAssertTrue(s.summary.contains("检测失败"))
        XCTAssertTrue(s.summary.contains("device offline"))
    }

    func testPartialResponseIsReadFailure() {
        let s = GuardianStatus.parse(raw: "__ACC__=x\n__PATH__=package:/data/app/base.apk")
        XCTAssertTrue(s.readFailed)
        XCTAssertFalse(s.ok)
    }

    func testHealthyResponseIsOk() {
        let s = GuardianStatus.parse(raw: raw())
        XCTAssertFalse(s.readFailed)
        XCTAssertTrue(s.ok, s.summary)
        XCTAssertTrue(s.summary.contains("正常"))
    }

    // shell 跑通但守护真没装（各 key 都在、值为空）仍应报未安装，而不是检测失败。
    func testGenuinelyNotInstalledStillReportsNotInstalled() {
        let s = GuardianStatus.parse(raw: raw(acc: "", path: "", pid: "", mask: "", adbEnabled: "0",
                                               servicePort: "", persistPort: "", adbd: ""))
        XCTAssertFalse(s.readFailed)
        XCTAssertFalse(s.installed)
        XCTAssertTrue(s.summary.contains("未安装"), s.summary)
    }
}
