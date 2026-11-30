import XCTest
@testable import MimonitorToolbox

final class MultiDeviceSessionTests: XCTestCase {
    func testAdbClientSerialSupportsPlainIPAndHostPort() {
        XCTAssertEqual(AdbClient.serial(for: ""), "")
        XCTAssertEqual(AdbClient.serial(for: "192.168.1.20"), "192.168.1.20:5555")
        XCTAssertEqual(AdbClient.serial(for: "127.0.0.1:5556"), "127.0.0.1:5556")
        XCTAssertEqual(AdbClient.serial(for: "  10.0.0.8:5557  "), "10.0.0.8:5557")
    }

    func testSessionPoolTracksMultipleConnectedDevicesAndSwitchesOnRemove() {
        var pool = MultiDeviceSessionPool()
        pool.upsert(DeviceSession(ip: "127.0.0.1:5555", status: .connected("左屏 · 127.0.0.1:5555")))
        pool.upsert(DeviceSession(ip: "127.0.0.1:5556", status: .connected("右屏 · 127.0.0.1:5556")))
        pool.setActive(ip: "127.0.0.1:5555")

        XCTAssertEqual(pool.connectedCount, 2)
        XCTAssertEqual(pool.connectedIPs, ["127.0.0.1:5555", "127.0.0.1:5556"])

        // 断开当前激活设备时，自动回退到另一台在线设备
        let next = pool.remove(ip: "127.0.0.1:5555")
        XCTAssertEqual(next, "127.0.0.1:5556")
        XCTAssertEqual(pool.activeIP, "127.0.0.1:5556")
        XCTAssertEqual(pool.connectedCount, 1)
    }

    func testPruneNonActiveForSingleDeviceModeKeepsOnlyActiveDevice() {
        var pool = MultiDeviceSessionPool()
        pool.upsert(DeviceSession(ip: "192.168.1.10", status: .connected("主屏")))
        pool.upsert(DeviceSession(ip: "192.168.1.11", status: .connected("副屏1")))
        pool.upsert(DeviceSession(ip: "192.168.1.12", status: .connecting))
        pool.setActive(ip: "192.168.1.10")

        let pruned = pool.pruneNonActiveForSingleDeviceMode()
        XCTAssertEqual(pruned, ["192.168.1.11", "192.168.1.12"])
        XCTAssertEqual(pool.sessions.keys.sorted(), ["192.168.1.10"])
        XCTAssertEqual(pool.activeIP, "192.168.1.10")
    }
}
