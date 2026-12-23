import Foundation

/// Shared by the memory switches (HDR local-dimming memory, FreeSync memory, and HDR picture-mode follow)
/// and their action handlers.
public struct PresetControlPolicy {
    private let configuration: PresetConfiguration
    private let deviceIdentity: String?
    private let isSwitching: Bool

    public init(configuration: PresetConfiguration, deviceIdentity: String?, isSwitching: Bool) {
        self.configuration = configuration
        self.deviceIdentity = deviceIdentity
        self.isSwitching = isSwitching
    }

    public var memoriesLocked: Bool {
        let hasActivePreset = configuration.activePresetID != nil
            && configuration.activeDeviceIdentity == deviceIdentity
        return hasActivePreset || isSwitching || configuration.applicationIncomplete
    }
    public func effectiveMemoryEnabled(savedPreference: Bool) -> Bool {
        savedPreference && !memoriesLocked
    }
    /// HDR 切换时保持当前画面模式同样受预设互斥锁约束：激活预设期间由预设双槽接管。
    public func effectiveHdrPictureModeFollowEnabled(savedPreference: Bool) -> Bool {
        effectiveMemoryEnabled(savedPreference: savedPreference)
    }
    public func memoryPreferenceChange(requested: Bool) -> Bool? {
        memoriesLocked ? nil : requested
    }
}
