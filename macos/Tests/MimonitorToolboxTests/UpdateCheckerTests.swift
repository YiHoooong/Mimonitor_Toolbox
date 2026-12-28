import Foundation
import XCTest
@testable import MimonitorToolbox

final class UpdateCheckerTests: XCTestCase {
    private func manifestData(
        macVersion: String = "3.2.3",
        winVersion: String = "3.2.1",
        notes: String = "- fix guardian empty response",
        url: String? = nil
    ) -> Data {
        let macURL = url ?? "https://github.com/YiHoooong/Mimonitor_Toolbox/releases"
        let obj: [String: Any] = [
            "schema_version": 1,
            "latest_tag": "v\(macVersion)",
            "macos": [
                "version": macVersion,
                "tag": "v\(macVersion)",
                "url": macURL,
                "notes": notes,
            ],
            "windows": [
                "version": winVersion,
                "tag": "v\(winVersion)",
                "url": "https://github.com/YiHoooong/Mimonitor_Toolbox/releases",
                "notes": "- win note",
            ],
        ]
        return try! JSONSerialization.data(withJSONObject: obj)
    }

    func testSemVerParsingAndOrdering() {
        XCTAssertEqual(SemVer("3.2.3"), SemVer(major: 3, minor: 2, patch: 3))
        XCTAssertEqual(SemVer("v3.10.1"), SemVer(major: 3, minor: 10, patch: 1))
        XCTAssertNil(SemVer("0.0.0-dev"))
        XCTAssertNil(SemVer("3.2.3-beta1"))
        XCTAssertNil(SemVer("3.2"))
        XCTAssertTrue(SemVer("3.10.0")! > SemVer("3.2.9")!)
        XCTAssertFalse(SemVer("3.2.3")! > SemVer("3.2.3")!)
    }

    func testParseManifestReadsMacOSFieldOnly() throws {
        let info = try UpdateChecker.parseManifest(manifestData(macVersion: "3.2.3", winVersion: "3.2.1"))
        XCTAssertEqual(info.version, "3.2.3")
        XCTAssertEqual(info.tag, "v3.2.3")
        XCTAssertEqual(info.notes, "- fix guardian empty response")
        XCTAssertEqual(info.latestTag, "v3.2.3")
    }

    func testParseManifestRejectsUntrustedURL() {
        XCTAssertThrowsError(
            try UpdateChecker.parseManifest(manifestData(url: "https://evil.example/app.dmg"))
        ) { error in
            guard case UpdateCheckerError.untrustedURL = error else {
                return XCTFail("Expected untrustedURL, got \(error)")
            }
        }
    }

    func testShouldAutoCheckRespectsToggleAndDailyInterval() {
        XCTAssertFalse(UpdateChecker.shouldAutoCheck(enabled: false, lastCheckTimestamp: 0, now: 1000))
        XCTAssertTrue(UpdateChecker.shouldAutoCheck(enabled: true, lastCheckTimestamp: 0, now: 1000))
        XCTAssertFalse(UpdateChecker.shouldAutoCheck(enabled: true, lastCheckTimestamp: 1000, now: 4600))
        XCTAssertTrue(
            UpdateChecker.shouldAutoCheck(
                enabled: true,
                lastCheckTimestamp: 1000,
                now: 1000 + UpdateChecker.autoCheckInterval
            )
        )
    }

    func testEvaluateDecisions() throws {
        let info = try UpdateChecker.parseManifest(manifestData(macVersion: "3.2.4", winVersion: "3.2.1"))
        XCTAssertEqual(UpdateChecker.evaluate(info: info, currentVersion: "3.2.3"), .updateAvailable(info))
        XCTAssertEqual(UpdateChecker.evaluate(info: info, currentVersion: "3.2.4"), .upToDate(info))
        XCTAssertEqual(UpdateChecker.evaluate(info: info, currentVersion: "3.2.5"), .upToDate(info))
        XCTAssertEqual(
            UpdateChecker.evaluate(info: info, currentVersion: "3.2.3", skippedVersion: "3.2.4", manual: false),
            .skipped(info)
        )
        XCTAssertEqual(
            UpdateChecker.evaluate(info: info, currentVersion: "3.2.3", skippedVersion: "v3.2.4", manual: true),
            .updateAvailable(info)
        )
        XCTAssertEqual(
            UpdateChecker.evaluate(info: info, currentVersion: "0.0.0-dev", manual: false),
            .upToDate(info)
        )
        XCTAssertEqual(
            UpdateChecker.evaluate(info: info, currentVersion: "0.0.0-dev", manual: true),
            .devBuild(info)
        )
    }
}
