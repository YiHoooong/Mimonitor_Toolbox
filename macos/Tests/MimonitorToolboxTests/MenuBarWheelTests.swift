#if canImport(Cocoa)
import XCTest
@testable import MimonitorToolbox

final class MenuBarWheelTests: XCTestCase {
    func testPhysicalDeltaHonorsNaturalScrollingInversion() {
        // 自然滚动关闭时，滚动方向与硬件一致；开启时 AppKit 会自动翻转，需要还原。
        XCTAssertEqual(
            MenuBarWheelBehavior.physicalDelta(scrollingDeltaY: 1, isDirectionInvertedFromDevice: false),
            1
        )
        XCTAssertEqual(
            MenuBarWheelBehavior.physicalDelta(scrollingDeltaY: 1, isDirectionInvertedFromDevice: true),
            -1
        )
    }

    func testDiscreteWheelAccumulatesOneNotchToTenLinesPerStep() {
        // 实测一次滚轮拨动会拆成 0.1+0.86+3.86+5.49 四个事件，合计 10.3 行，应触发一格。
        var accumulator = MenuBarWheelStepAccumulator()
        XCTAssertEqual(accumulator.consume(delta: 0.1, precise: false), 0)
        XCTAssertEqual(accumulator.consume(delta: 0.86, precise: false), 0)
        XCTAssertEqual(accumulator.consume(delta: 3.86, precise: false), 0)
        XCTAssertEqual(accumulator.consume(delta: 5.49, precise: false), 1)
        XCTAssertEqual(accumulator.consume(delta: -10.65, precise: false), -1)
        XCTAssertEqual(accumulator.consume(delta: -21.74, precise: false), -2)
    }

    func testDiscreteWheelIgnoresTinyTailEvents() {
        var accumulator = MenuBarWheelStepAccumulator()
        XCTAssertEqual(accumulator.consume(delta: 0.1, precise: false), 0)
        XCTAssertEqual(accumulator.consume(delta: -0.1, precise: false), 0)
        XCTAssertEqual(accumulator.consume(delta: 0.49, precise: false), 0)
    }

    func testPreciseTrackpadNeedsTenPointsPerStep() {
        var accumulator = MenuBarWheelStepAccumulator()
        XCTAssertEqual(accumulator.consume(delta: 6, precise: true), 0)
        XCTAssertEqual(accumulator.consume(delta: 6, precise: true), 1)
        // 剩下的 2pt 继续保留，再滚 8pt 就能凑出下一格。
        XCTAssertEqual(accumulator.consume(delta: 8, precise: true), 1)
    }

    func testSwitchingInputPrecisionDropsOldRemainder() {
        var accumulator = MenuBarWheelStepAccumulator()
        XCTAssertEqual(accumulator.consume(delta: 4, precise: true), 0)
        XCTAssertEqual(accumulator.consume(delta: 4, precise: true), 0)
        XCTAssertEqual(accumulator.consume(delta: 4, precise: true), 1)
        // 切到滚轮时丢掉触控板剩下的 2pt；滚轮 6 行还攒不够一格。
        XCTAssertEqual(accumulator.consume(delta: 6, precise: false), 0)
        XCTAssertEqual(accumulator.consume(delta: 4, precise: false), 1)
        // 切回触控板时丢掉滚轮余量。
        XCTAssertEqual(accumulator.consume(delta: 6, precise: true), 0)
    }

    func testResetDropsPendingRemainder() {
        var accumulator = MenuBarWheelStepAccumulator()
        XCTAssertEqual(accumulator.consume(delta: 6, precise: true), 0)
        accumulator.reset()
        XCTAssertEqual(accumulator.consume(delta: 6, precise: true), 0)
        XCTAssertEqual(accumulator.consume(delta: 4, precise: true), 1)
    }

    func testRateLimiterAllowsOneStepPerHundredMilliseconds() {
        var limiter = MenuBarWheelStepRateLimiter()
        XCTAssertTrue(limiter.allowsStep(at: 10))
        XCTAssertFalse(limiter.allowsStep(at: 10.03))
        XCTAssertFalse(limiter.allowsStep(at: 10.09))
        XCTAssertTrue(limiter.allowsStep(at: 10.11))
        XCTAssertTrue(limiter.allowsStep(at: 10.25))
        limiter.reset()
        XCTAssertTrue(limiter.allowsStep(at: 10.26))
    }

    func testFrameContainsConvertsAXTopLeftToCocoaCoordinates() {
        // 图标在 1080 高屏幕的菜单栏 (1244, 3)，24×24。
        let frame = MenuBarItemFrame(x: 1244, y: 3, width: 24, height: 24)
        XCTAssertEqual(frame.cocoaRect(primaryScreenHeight: 1080), CGRect(x: 1244, y: 1053, width: 24, height: 24))
        XCTAssertTrue(frame.contains(cocoaPoint: CGPoint(x: 1256, y: 1065), primaryScreenHeight: 1080))
        XCTAssertFalse(frame.contains(cocoaPoint: CGPoint(x: 1256, y: 500), primaryScreenHeight: 1080))
        XCTAssertFalse(frame.contains(cocoaPoint: CGPoint(x: 1300, y: 1065), primaryScreenHeight: 1080))
    }

    func testEmptyFrameNeverMatches() {
        let frame = MenuBarItemFrame(x: 0, y: 0, width: 0, height: 0)
        XCTAssertFalse(frame.contains(cocoaPoint: .zero, primaryScreenHeight: 1080))
    }
}
#endif
