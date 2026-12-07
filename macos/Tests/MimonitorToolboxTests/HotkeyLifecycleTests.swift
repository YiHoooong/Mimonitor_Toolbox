#if canImport(Cocoa)
import Cocoa
import CoreFoundation
import XCTest
@testable import MimonitorToolbox

final class HotkeyLifecycleTests: XCTestCase {
    private final class FakeEventTap: HotkeyManager.EventTap {
        private(set) var valid = true
        fileprivate var enabled = false
        private(set) var invalidated = false
        private(set) var sourcesCreated = 0
        var validSource = true
        private var port: CFMachPort?

        var isValid: Bool { valid && !invalidated }
        var isEnabled: Bool { isValid && enabled }

        func setEnabled(_ enabled: Bool) {
            guard isValid else { return }
            self.enabled = enabled
        }

        func invalidate() {
            enabled = false
            invalidated = true
            port.map(CFMachPortInvalidate)
            port = nil
        }

        func makeRunLoopSource() -> CFRunLoopSource? {
            sourcesCreated += 1
            guard validSource else { return nil }
            port.map(CFMachPortInvalidate)
            let newPort = CFMachPortCreate(kCFAllocatorDefault, { _, _, _, _ in }, nil, nil)
            guard let newPort else { return nil }
            port = newPort
            return CFMachPortCreateRunLoopSource(kCFAllocatorDefault, newPort, 0)
        }
    }

    func testStartReusesHealthyTap() {
        let tap = FakeEventTap()
        var factoryCalls = 0
        let manager = HotkeyManager { _, _ in
            factoryCalls += 1
            return tap
        }
        defer { manager.stop() }

        XCTAssertTrue(manager.start())
        XCTAssertTrue(manager.start())
        XCTAssertEqual(factoryCalls, 1)
        XCTAssertEqual(tap.sourcesCreated, 1)
    }

    func testStartReplacesDisabledTap() {
        let disabledTap = FakeEventTap()
        let replacementTap = FakeEventTap()
        var factoryCalls = 0
        let manager = HotkeyManager { _, _ in
            factoryCalls += 1
            return factoryCalls == 1 ? disabledTap : replacementTap
        }
        defer { manager.stop() }

        XCTAssertTrue(manager.start())
        disabledTap.enabled = false
        XCTAssertTrue(manager.start())
        XCTAssertEqual(factoryCalls, 2)
        XCTAssertTrue(disabledTap.invalidated)
        XCTAssertTrue(replacementTap.isEnabled)
    }

    func testStartReplacesInvalidTap() {
        let invalidTap = FakeEventTap()
        let replacementTap = FakeEventTap()
        var factoryCalls = 0
        let manager = HotkeyManager { _, _ in
            factoryCalls += 1
            return factoryCalls == 1 ? invalidTap : replacementTap
        }
        defer { manager.stop() }

        XCTAssertTrue(manager.start())
        invalidTap.invalidate()
        XCTAssertTrue(manager.start())
        XCTAssertEqual(factoryCalls, 2)
        XCTAssertTrue(replacementTap.isEnabled)
    }

    func testRestartAlwaysInvalidatesAndRecreatesTap() {
        let firstTap = FakeEventTap()
        let secondTap = FakeEventTap()
        var factoryCalls = 0
        let manager = HotkeyManager { _, _ in
            factoryCalls += 1
            return factoryCalls == 1 ? firstTap : secondTap
        }
        defer { manager.stop() }

        XCTAssertTrue(manager.start())
        XCTAssertTrue(manager.restart())
        XCTAssertEqual(factoryCalls, 2)
        XCTAssertTrue(firstTap.invalidated)
        XCTAssertFalse(firstTap.isEnabled)
        XCTAssertTrue(secondTap.isEnabled)
        XCTAssertTrue(secondTap.isValid)
        XCTAssertTrue(manager.diagnosticStatus.contains("valid=true enabled=true"))
    }

    func testStopInvalidatesTapAndCanBeCalledRepeatedly() {
        let tap = FakeEventTap()
        let manager = HotkeyManager { _, _ in tap }
        XCTAssertTrue(manager.start())

        manager.stop()
        manager.stop()
        XCTAssertTrue(tap.invalidated)
        XCTAssertFalse(tap.isValid)
        XCTAssertFalse(tap.isEnabled)
        XCTAssertTrue(manager.diagnosticStatus.contains("exists=false"))
    }

    func testMissingRunLoopSourceDoesNotLeaveLiveTap() {
        let tap = FakeEventTap()
        tap.validSource = false
        let manager = HotkeyManager { _, _ in tap }

        XCTAssertFalse(manager.start())
        XCTAssertTrue(tap.invalidated)
        XCTAssertTrue(manager.diagnosticStatus.contains("exists=false"))
    }
}
#endif
