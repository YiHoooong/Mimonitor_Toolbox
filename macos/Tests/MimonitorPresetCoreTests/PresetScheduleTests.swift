import XCTest
@testable import MimonitorPresetCore

final class PresetScheduleTests: XCTestCase {
    func testDailyAndOvernightIntervalsIncludeStartButExcludeEnd() {
        let cases: [(String, String, Int, Bool)] = [
            ("09:00", "10:00", 539, false), ("09:00", "10:00", 540, true),
            ("09:00", "10:00", 600, false), ("23:00", "02:00", 1380, true),
            ("23:00", "02:00", 60, true), ("23:00", "02:00", 120, false),
        ]
        for (start, end, minute, expected) in cases {
            let task = ScheduledPresetTask(presetID: "p", start: start, end: end)
            XCTAssertEqual(task.contains(minute: minute), expected)
        }
    }

    func testMalformedEqualAndDisabledIntervalsNeverRun() {
        for (start, end) in [("9:00", "10:00"), ("24:00", "10:00"),
                             ("09:60", "10:00"), ("09:00", "09:00")] {
            XCTAssertFalse(ScheduledPresetTask(presetID: "p", start: start, end: end).isValid)
        }
        let disabled = ScheduledPresetTask(presetID: "p", start: "09:00", end: "10:00", enabled: false)
        XCTAssertFalse(disabled.contains(minute: 550))
    }

    func testDeferWhileHDRDecodesWithBackwardCompat() throws {
        let old = #"{"id":"t","presetID":"p","start":"08:00","end":"10:00","enabled":true}"#
        let legacy = try JSONDecoder().decode(ScheduledPresetTask.self, from: Data(old.utf8))
        XCTAssertFalse(legacy.deferWhileHDR)
        // 新增字段对旧配置的默认值
        XCTAssertEqual(legacy.name, "")
        XCTAssertEqual(legacy.targetIPs, [])
        let new = #"{"id":"t","presetID":"p","start":"08:00","end":"10:00","enabled":true,"deferWhileHDR":true}"#
        let modern = try JSONDecoder().decode(ScheduledPresetTask.self, from: Data(new.utf8))
        XCTAssertTrue(modern.deferWhileHDR)
    }

    func testDeferWhileHDRDoesNotChangePeriodMatching() {
        let task = ScheduledPresetTask(presetID: "p", start: "09:00", end: "10:00", deferWhileHDR: true)
        XCTAssertTrue(task.contains(minute: 550))
        XCTAssertEqual(PresetSchedule.activeTask([task], minute: 550)?.id, task.id)
    }

    func testLastMatchingTaskWins() {
        let a = ScheduledPresetTask(presetID: "a", start: "09:00", end: "11:00")
        let b = ScheduledPresetTask(presetID: "b", start: "10:00", end: "12:00")
        XCTAssertEqual(PresetSchedule.activeTask([a, b], minute: 630)?.presetID, "b")
        XCTAssertEqual(PresetSchedule.activeTask([b, a], minute: 630)?.presetID, "a")
    }
}
