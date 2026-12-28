import Foundation

public struct SemVer: Comparable, Equatable, Sendable {
    public let major: Int
    public let minor: Int
    public let patch: Int

    public init(major: Int, minor: Int, patch: Int) {
        self.major = major
        self.minor = minor
        self.patch = patch
    }

    public init?(_ raw: String) {
        var text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if text.hasPrefix("v"), text.count > 1 {
            text.removeFirst()
        }
        let parts = text.split(separator: ".", omittingEmptySubsequences: false)
        guard parts.count == 3 else { return nil }
        var nums: [Int] = []
        nums.reserveCapacity(3)
        for part in parts {
            guard !part.isEmpty, part.utf8.allSatisfy({ $0 >= 48 && $0 <= 57 }),
                  let value = Int(part) else {
                return nil
            }
            nums.append(value)
        }
        self.major = nums[0]
        self.minor = nums[1]
        self.patch = nums[2]
    }

    public var stringValue: String { "\(major).\(minor).\(patch)" }

    public static func < (lhs: SemVer, rhs: SemVer) -> Bool {
        if lhs.major != rhs.major { return lhs.major < rhs.major }
        if lhs.minor != rhs.minor { return lhs.minor < rhs.minor }
        return lhs.patch < rhs.patch
    }
}

public struct AppUpdateInfo: Equatable, Sendable {
    public let version: String
    public let tag: String
    public let url: String
    public let notes: String
    public let latestTag: String

    public init(version: String, tag: String, url: String, notes: String, latestTag: String) {
        self.version = version
        self.tag = tag
        self.url = url
        self.notes = notes
        self.latestTag = latestTag
    }
}

public enum UpdateCheckDecision: Equatable, Sendable {
    case updateAvailable(AppUpdateInfo)
    case upToDate(AppUpdateInfo)
    case skipped(AppUpdateInfo)
    case devBuild(AppUpdateInfo)
}

public enum UpdateCheckerError: Error, LocalizedError, Equatable {
    case invalidManifest
    case missingPlatform(String)
    case invalidVersion(String)
    case untrustedURL(String)

    public var errorDescription: String? {
        switch self {
        case .invalidManifest:
            return "更新清单格式无效"
        case .missingPlatform(let platform):
            return "更新清单缺少 \(platform) 信息"
        case .invalidVersion(let version):
            return "更新清单版本号无效：\(version)"
        case .untrustedURL(let url):
            return "更新链接不在受信任仓库域名下：\(url)"
        }
    }
}

public enum UpdateChecker {
    public static let repoSlug = "YiHoooong/Mimonitor_Toolbox"
    public static let allowedURLPrefix = "https://github.com/\(repoSlug)/"
    public static let manifestURL = URL(string: "\(allowedURLPrefix)releases/latest/download/update.json")!
    public static let releasesPageURL = URL(string: "\(allowedURLPrefix)releases")!
    public static let autoCheckInterval: TimeInterval = 24 * 3600
    public static let requestTimeout: TimeInterval = 6

    public static func normalizeVersion(_ raw: String) -> String {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if let parsed = SemVer(trimmed) {
            return parsed.stringValue
        }
        return trimmed
    }

    public static func parseManifest(_ data: Data, platform: String = "macos") throws -> AppUpdateInfo {
        guard let root = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw UpdateCheckerError.invalidManifest
        }
        guard let entry = root[platform] as? [String: Any] else {
            throw UpdateCheckerError.missingPlatform(platform)
        }
        let rawVersion = (entry["version"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard let semver = SemVer(rawVersion) else {
            throw UpdateCheckerError.invalidVersion(rawVersion)
        }
        let version = semver.stringValue
        let rawTag = (entry["tag"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let tag = rawTag.isEmpty ? "v\(version)" : rawTag
        let url = (entry["url"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard url.hasPrefix(allowedURLPrefix), URL(string: url) != nil else {
            throw UpdateCheckerError.untrustedURL(url)
        }
        let notes = (entry["notes"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let rawLatest = (root["latest_tag"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let latestTag = rawLatest.isEmpty ? tag : rawLatest
        return AppUpdateInfo(version: version, tag: tag, url: url, notes: notes, latestTag: latestTag)
    }

    public static func shouldAutoCheck(
        enabled: Bool,
        lastCheckTimestamp: TimeInterval,
        now: TimeInterval
    ) -> Bool {
        guard enabled else { return false }
        guard lastCheckTimestamp > 0 else { return true }
        return (now - lastCheckTimestamp) >= autoCheckInterval
    }

    public static func evaluate(
        info: AppUpdateInfo,
        currentVersion: String,
        skippedVersion: String = "",
        manual: Bool = false
    ) -> UpdateCheckDecision {
        guard let current = SemVer(currentVersion) else {
            return manual ? .devBuild(info) : .upToDate(info)
        }
        guard let remote = SemVer(info.version), remote > current else {
            return .upToDate(info)
        }
        if !manual, !skippedVersion.isEmpty, normalizeVersion(skippedVersion) == info.version {
            return .skipped(info)
        }
        return .updateAvailable(info)
    }
}
