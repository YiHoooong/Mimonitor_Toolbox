import CoreAudio
import Foundation

/// 当前默认音频输出设备的查询（CoreAudio）。
///
/// 音量键接管的前提是「声音真的从显示器出来」：只有默认输出设备名匹配时
/// 才拦截，否则原样交回系统（去调内置扬声器 / AirPods 的音量）。
///
/// 注意 Mac 上显示器音频可能以两种名字出现：
///   - DisplayPort/HDMI 直连：`Mi Monitor`
///   - 经过 eqMac 等虚拟声卡转发：`Mi Monitor (eqMac)`
/// 所以匹配用「包含」而不是全等，默认关键字 `Mi Monitor` 两种都能命中。
enum AudioOutputMonitor {
    private struct OutputSnapshot {
        let deviceID: AudioDeviceID
        let name: String?
    }

    private static let cacheLock = NSLock()
    private static var cachedDeviceID: AudioDeviceID?
    private static var cachedOutputName: String?
    private static var cachedAt = Date.distantPast
    private static var refreshGeneration: UInt64 = 0
    private static var cacheEnabled = false
    private static var listenerInstalled = false
    private static var deviceListenerInstalled = false
    private static var recheckWork: [DispatchWorkItem] = []
    private static var lastRefreshReason = "none"
    private static let cacheLifetime: TimeInterval = 1.0
    private static let unstableCacheLifetime: TimeInterval = 0.15

    private static let deviceNameListener: AudioObjectPropertyListenerBlock = { _, _ in
        let name = refreshCachedOutputName(reason: "device-name")
        if name == nil || name?.isEmpty == true {
            scheduleRecheck(generation: currentRefreshGeneration())
        }
    }

    /// 开始监听默认输出设备变化。App 启动时调用一次；之后音量键门控直接读缓存，
    /// 避免每次按键都在 CGEventTap 回调里做两次 CoreAudio 查询。
    static func startObservingDefaultOutput() {
        cacheLock.lock()
        let installed = listenerInstalled
        listenerInstalled = true
        cacheLock.unlock()
        guard !installed else { return }

        var address = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyDefaultOutputDevice,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain)
        let status = AudioObjectAddPropertyListenerBlock(
            AudioObjectID(kAudioObjectSystemObject),
            &address,
            DispatchQueue.main
        ) { _, _ in
            invalidateCache(reason: "default-output")
        }
        cacheLock.lock()
        cacheEnabled = status == noErr
        cacheLock.unlock()
        invalidateCache(reason: "start")
    }

    static func invalidateCache(reason: String) {
        cacheLock.lock()
        refreshGeneration &+= 1
        let generation = refreshGeneration
        let previousDeviceID = deviceListenerInstalled ? cachedDeviceID : nil
        deviceListenerInstalled = false
        cachedDeviceID = nil
        cachedOutputName = nil
        cachedAt = .distantPast
        recheckWork.forEach { $0.cancel() }
        recheckWork.removeAll()
        cacheLock.unlock()
        if let previousDeviceID {
            removeDeviceNameListener(deviceID: previousDeviceID)
        }
        _ = refreshCachedOutputName(reason: reason)
        scheduleRecheck(generation: generation)
    }

    @discardableResult
    private static func refreshCachedOutputName(reason: String) -> String? {
        cacheLock.lock()
        lastRefreshReason = reason
        cacheLock.unlock()
        guard let snapshot = queryDefaultOutputSnapshot() else {
            updateCache(nil)
            return nil
        }
        updateCache(snapshot)
        return snapshot.name
    }

    private static func updateCache(_ snapshot: OutputSnapshot?) {
        cacheLock.lock()
        let previousDeviceID = cachedDeviceID
        let previousListenerInstalled = deviceListenerInstalled
        let shouldRebind = previousDeviceID != snapshot?.deviceID || !previousListenerInstalled
        if shouldRebind {
            deviceListenerInstalled = false
            cachedDeviceID = snapshot?.deviceID
        }
        cachedOutputName = snapshot?.name
        cachedAt = Date()
        cacheLock.unlock()
        guard shouldRebind else { return }
        if previousListenerInstalled, let previousDeviceID {
            removeDeviceNameListener(deviceID: previousDeviceID)
        }
        guard let deviceID = snapshot?.deviceID else { return }
        let installed = addDeviceNameListener(deviceID: deviceID)
        cacheLock.lock()
        if cachedDeviceID == deviceID {
            deviceListenerInstalled = installed
        }
        cacheLock.unlock()
    }

    private static func addDeviceNameListener(deviceID: AudioDeviceID) -> Bool {
        var address = AudioObjectPropertyAddress(
            mSelector: kAudioObjectPropertyName,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain)
        return AudioObjectAddPropertyListenerBlock(
            deviceID, &address, DispatchQueue.main, deviceNameListener
        ) == noErr
    }

    private static func removeDeviceNameListener(deviceID: AudioDeviceID) {
        var address = AudioObjectPropertyAddress(
            mSelector: kAudioObjectPropertyName,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain)
        AudioObjectRemovePropertyListenerBlock(
            deviceID, &address, DispatchQueue.main, deviceNameListener
        )
    }

    private static func currentRefreshGeneration() -> UInt64 {
        cacheLock.lock()
        defer { cacheLock.unlock() }
        return refreshGeneration
    }

    private static func scheduleRecheck(generation: UInt64) {
        cacheLock.lock()
        recheckWork.forEach { $0.cancel() }
        recheckWork.removeAll()
        cacheLock.unlock()
        for delay: TimeInterval in [0.3, 1.0] {
            let work = DispatchWorkItem {
                guard generation == currentRefreshGeneration() else { return }
                _ = refreshCachedOutputName(reason: String(format: "recheck-%.1fs", delay))
            }
            cacheLock.lock()
            recheckWork.append(work)
            cacheLock.unlock()
            DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
        }
    }

    private static func cachedOrDefaultOutputName() -> String? {
        cacheLock.lock()
        let cached = cachedOutputName
        let enabled = cacheEnabled
        let cachedAt = cachedAt
        let deviceListenerInstalled = deviceListenerInstalled
        cacheLock.unlock()
        let lifetime = deviceListenerInstalled ? cacheLifetime : unstableCacheLifetime
        if enabled, CachePolicy.canUse(cached, cachedAt: cachedAt, now: Date(), lifetime: lifetime) {
            return cached
        }
        return refreshCachedOutputName(reason: "cache-miss")
    }

    enum CachePolicy {
        static func canUse(_ name: String?, cachedAt: Date, now: Date, lifetime: TimeInterval) -> Bool {
            guard let name, !name.isEmpty else { return false }
            let age = now.timeIntervalSince(cachedAt)
            return age >= 0 && age < lifetime
        }
    }

    static var diagnosticStatus: String {
        cacheLock.lock()
        defer { cacheLock.unlock() }
        let name = cachedOutputName.map { "\"\($0)\"" } ?? "nil"
        return "listener=\(listenerInstalled) deviceListener=\(deviceListenerInstalled) "
            + "deviceID=\(cachedDeviceID.map(String.init) ?? "nil") cached=\(name) "
            + "generation=\(refreshGeneration) reason=\(lastRefreshReason)"
    }

    /// 默认输出设备的名称。查不到（无输出设备 / CoreAudio 异常）时返回 nil。
    static func defaultOutputDeviceName() -> String? {
        queryDefaultOutputSnapshot()?.name
    }

    private static func queryDefaultOutputSnapshot() -> OutputSnapshot? {
        var deviceID = AudioDeviceID(kAudioObjectUnknown)
        var deviceSize = UInt32(MemoryLayout<AudioDeviceID>.size)
        var deviceAddress = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyDefaultOutputDevice,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain)
        var status = AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject),
                                                &deviceAddress, 0, nil,
                                                &deviceSize, &deviceID)
        guard status == noErr, deviceID != AudioDeviceID(kAudioObjectUnknown) else { return nil }

        var name: Unmanaged<CFString>?
        var nameSize = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
        var nameAddress = AudioObjectPropertyAddress(
            mSelector: kAudioObjectPropertyName,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain)
        status = withUnsafeMutablePointer(to: &name) { pointer in
            AudioObjectGetPropertyData(deviceID, &nameAddress, 0, nil, &nameSize, pointer)
        }
        guard status == noErr else {
            return OutputSnapshot(deviceID: deviceID, name: nil)
        }
        return OutputSnapshot(deviceID: deviceID, name: name.map { $0.takeRetainedValue() as String })
    }

    /// 默认输出设备名是否匹配配置的关键字。抽成纯函数方便单测。
    ///
    /// - 配置为空：视为「不过滤」，返回 true。
    /// - 读不到设备名：返回 false（宁可放行给系统，也不要吞掉按键却没反应）。
    static func matches(configuredName: String, outputName: String?) -> Bool {
        let keyword = configuredName.trimmingCharacters(in: .whitespaces)
        guard !keyword.isEmpty else { return true }
        guard let outputName, !outputName.isEmpty else { return false }
        return outputName.localizedCaseInsensitiveContains(keyword)
    }

    /// 便捷入口：直接按当前默认输出设备判断。
    static func defaultOutputMatches(configuredName: String) -> Bool {
        guard !configuredName.trimmingCharacters(in: .whitespaces).isEmpty else { return true }
        return matches(configuredName: configuredName, outputName: cachedOrDefaultOutputName())
    }
}
