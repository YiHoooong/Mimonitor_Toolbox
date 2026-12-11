#if canImport(Cocoa)
import XCTest
@testable import MimonitorToolbox

final class MediaControlTests: XCTestCase {
    func testBeginReturnsTheCurrentCommitToken() {
        var generation = MediaCommitGeneration()

        let token = generation.begin()

        XCTAssertTrue(generation.isCurrent(token))
    }

    func testNewCommitInvalidatesPreviousToken() {
        var generation = MediaCommitGeneration()
        let first = generation.begin()
        let second = generation.begin()

        XCTAssertFalse(generation.isCurrent(first))
        XCTAssertTrue(generation.isCurrent(second))
    }

    func testInvalidateRejectsInFlightToken() {
        var generation = MediaCommitGeneration()
        let token = generation.begin()

        generation.invalidate()

        XCTAssertFalse(generation.isCurrent(token))
    }

    func testFocusGatePassesThroughWhenConfiguredTargetIsMissing() {
        XCTAssertFalse(AppState.shouldHandleBrightnessFocus(
            focusOnly: true,
            configuredName: "Mi Monitor",
            targetDisplayID: nil,
            focusedDisplayID: 1
        ))
    }

    func testFocusGateHandlesOnlyWhenMouseIsOnTargetDisplay() {
        XCTAssertTrue(AppState.shouldHandleBrightnessFocus(
            focusOnly: true,
            configuredName: "Mi Monitor",
            targetDisplayID: 2,
            focusedDisplayID: 2
        ))
        XCTAssertFalse(AppState.shouldHandleBrightnessFocus(
            focusOnly: true,
            configuredName: "Mi Monitor",
            targetDisplayID: 2,
            focusedDisplayID: 1
        ))
    }

    func testFocusGateIsDisabledWithoutAFocusOnlySettingOrTargetName() {
        XCTAssertTrue(AppState.shouldHandleBrightnessFocus(
            focusOnly: false,
            configuredName: "Mi Monitor",
            targetDisplayID: nil,
            focusedDisplayID: 1
        ))
        XCTAssertTrue(AppState.shouldHandleBrightnessFocus(
            focusOnly: true,
            configuredName: "   ",
            targetDisplayID: nil,
            focusedDisplayID: 1
        ))
    }
}
#endif
