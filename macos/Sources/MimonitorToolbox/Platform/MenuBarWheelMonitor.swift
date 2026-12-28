#if canImport(Cocoa)
import AppKit
import ApplicationServices

/// 菜单栏图标滚轮调光：把滚轮事件换算成步数，并判断光标是否落在图标上。
enum MenuBarWheelBehavior {
    /// 去掉「自然滚动」对坐标轴的翻转，得到和硬件方向一致的 delta（向上为正）。
    static func physicalDelta(scrollingDeltaY: CGFloat, isDirectionInvertedFromDevice: Bool) -> CGFloat {
        isDirectionInvertedFromDevice ? -scrollingDeltaY : scrollingDeltaY
    }

    /// 鼠标滚轮一格：macOS 会把一次拨动拆成多个事件、总增量约 10~20 行
    ///（实测 0.1+0.86+3.86+5.49=10.3），按 10 行累积成一格。
    static let discreteStepUnit: CGFloat = 10
    /// 触控板没有固定刻度，10pt 约等于一格。
    static let preciseStepUnit: CGFloat = 10
}

/// 把连续滚动累积成整数格。滚轮按 10 行、触控板按 10pt 累积；输入精度变化时丢弃旧余量。
struct MenuBarWheelStepAccumulator {
    private var remainder: CGFloat = 0
    private var lastPrecise: Bool?

    mutating func consume(delta: CGFloat, precise: Bool) -> Int {
        if lastPrecise != precise {
            remainder = 0
        }
        lastPrecise = precise
        let unit = precise ? MenuBarWheelBehavior.preciseStepUnit : MenuBarWheelBehavior.discreteStepUnit
        remainder += delta
        let steps = Int(remainder / unit)
        remainder -= CGFloat(steps) * unit
        return steps
    }

    mutating func reset() {
        remainder = 0
        lastPrecise = nil
    }
}

/// 限制滚轮连续触发频率：鼠标自由滚轮会连续产生大量事件，不能每攒够 10 行就跳一格；
/// 每 0.1 秒最多提交一格，和系统滚轮加速解耦。
struct MenuBarWheelStepRateLimiter {
    let minimumInterval: TimeInterval
    private var lastStepTime: TimeInterval?

    init(minimumInterval: TimeInterval = 0.1) {
        self.minimumInterval = minimumInterval
    }

    mutating func allowsStep(at time: TimeInterval) -> Bool {
        if let lastStepTime, time - lastStepTime < minimumInterval {
            return false
        }
        lastStepTime = time
        return true
    }

    mutating func reset() {
        lastStepTime = nil
    }
}

/// 菜单栏图标在屏幕上的矩形。AX 坐标原点在左上，Cocoa 鼠标坐标原点在左下。
struct MenuBarItemFrame: Equatable {
    let x: CGFloat
    let y: CGFloat
    let width: CGFloat
    let height: CGFloat

    func cocoaRect(primaryScreenHeight: CGFloat) -> CGRect {
        CGRect(x: x, y: primaryScreenHeight - y - height, width: width, height: height)
    }

    func contains(cocoaPoint: CGPoint, primaryScreenHeight: CGFloat) -> Bool {
        width > 0 && height > 0
            && cocoaRect(primaryScreenHeight: primaryScreenHeight).contains(cocoaPoint)
    }
}

extension MenuBarItemFrame {
    /// 读取本应用自己的菜单栏图标 AX 位置。
    ///
    /// macOS 26+ 的菜单栏图标由 MenuBarAgent 绘制，其他进程读不到，
    /// 但本进程读自己的 AXExtrasMenuBar 仍可用；图标收进折叠区时没有值。
    /// 必须在主线程调用：AppKit 会在调用线程的进程内回答自己的 AX 请求。
    static func ownMenuBarItem() -> MenuBarItemFrame? {
        let app = AXUIElementCreateApplication(getpid())
        guard let bar = copyAttribute(app, "AXExtrasMenuBar"),
              CFGetTypeID(bar) == AXUIElementGetTypeID() else {
            return nil
        }
        let barElement = bar as! AXUIElement
        guard let children = copyAttribute(barElement, "AXChildren") as? [AXUIElement],
              var item = children.first else {
            return nil
        }
        // MenuBarAgent 有时会把真正的图标包在一层没有 action 的 group 里。
        for _ in 0..<3 {
            var actionNames: CFArray?
            AXUIElementCopyActionNames(item, &actionNames)
            if let actions = actionNames as? [String], !actions.isEmpty { break }
            guard let nested = copyAttribute(item, "AXChildren") as? [AXUIElement],
                  let first = nested.first else { break }
            item = first
        }
        guard let position = copyAttribute(item, "AXPosition"),
              let size = copyAttribute(item, "AXSize"),
              CFGetTypeID(position) == AXValueGetTypeID(),
              CFGetTypeID(size) == AXValueGetTypeID() else {
            return nil
        }
        var point = CGPoint.zero
        var extent = CGSize.zero
        guard AXValueGetValue(position as! AXValue, .cgPoint, &point),
              AXValueGetValue(size as! AXValue, .cgSize, &extent),
              extent.width > 0, extent.height > 0 else {
            return nil
        }
        return MenuBarItemFrame(x: point.x, y: point.y, width: extent.width, height: extent.height)
    }

    private static func copyAttribute(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success else { return nil }
        return value
    }
}

/// 观察菜单栏图标上的滚轮事件。
///
/// 只监听不拦截：滚轮留给系统/图标本身处理；收到的事件只有光标在图标上时才换算成步数。
/// 图标在折叠区或菜单栏空间不足时 ownMenuBarItem() 没有 frame，因此不会误触。
final class MenuBarWheelMonitor {
    private let onSteps: (Int) -> Void
    private let frameProvider: () -> MenuBarItemFrame?
    private let primaryScreenHeight: () -> CGFloat
    private let frameCacheLifetime: TimeInterval
    private var globalMonitor: Any?
    private var localMonitor: Any?
    private var accumulator = MenuBarWheelStepAccumulator()
    private var rateLimiter = MenuBarWheelStepRateLimiter()
    private var cachedFrame: (frame: MenuBarItemFrame?, at: Date)?

    init(
        onSteps: @escaping (Int) -> Void,
        frameCacheLifetime: TimeInterval = 0.25,
        primaryScreenHeight: @escaping () -> CGFloat = { NSScreen.screens.first?.frame.maxY ?? 0 },
        frameProvider: @escaping () -> MenuBarItemFrame? = MenuBarItemFrame.ownMenuBarItem
    ) {
        self.onSteps = onSteps
        self.frameCacheLifetime = frameCacheLifetime
        self.primaryScreenHeight = primaryScreenHeight
        self.frameProvider = frameProvider
    }

    deinit { stop() }

    func start() {
        guard globalMonitor == nil else { return }
        // 光标在菜单栏图标上时事件通常发给 MenuBarAgent，需要全局监听；
        // 若事件发给本进程自己的视图，则由本地监听兜底。
        globalMonitor = NSEvent.addGlobalMonitorForEvents(matching: [.scrollWheel]) { [weak self] event in
            self?.receive(event)
        }
        localMonitor = NSEvent.addLocalMonitorForEvents(matching: [.scrollWheel]) { [weak self] event in
            self?.receive(event)
            return event
        }
    }

    func stop() {
        if let globalMonitor { NSEvent.removeMonitor(globalMonitor) }
        globalMonitor = nil
        if let localMonitor { NSEvent.removeMonitor(localMonitor) }
        localMonitor = nil
        accumulator.reset()
        rateLimiter.reset()
    }

    private func receive(_ event: NSEvent) {
        let snapshot = MenuBarWheelEvent(event: event)
        if Thread.isMainThread {
            process(snapshot)
        } else {
            DispatchQueue.main.async { [weak self] in self?.process(snapshot) }
        }
    }

    private func process(_ event: MenuBarWheelEvent) {
        // 触控板惯性滚动在手指离开后才生效，不能继续累加；横向滑动也不调亮度。
        guard !event.isMomentum, abs(event.scrollDeltaY) >= abs(event.scrollDeltaX) else {
            accumulator.reset()
            return
        }
        let delta = MenuBarWheelBehavior.physicalDelta(
            scrollingDeltaY: event.scrollDeltaY,
            isDirectionInvertedFromDevice: event.isDirectionInvertedFromDevice
        )
        guard delta != 0 else { return }
        guard let frame = currentFrame(),
              frame.contains(cocoaPoint: event.mouseLocation,
                             primaryScreenHeight: primaryScreenHeight()) else {
            accumulator.reset()
            return
        }
        let steps = accumulator.consume(delta: delta, precise: event.hasPreciseScrollingDeltas)
        guard steps != 0, rateLimiter.allowsStep(at: event.timestamp) else { return }
        // 一次提交一格；连续滚动由 rateLimiter 按 0.1 秒节流。
        onSteps(steps > 0 ? 1 : -1)
    }

    private func currentFrame() -> MenuBarItemFrame? {
        if let cachedFrame, Date().timeIntervalSince(cachedFrame.at) < frameCacheLifetime {
            return cachedFrame.frame
        }
        let frame = frameProvider()
        cachedFrame = (frame, Date())
        return frame
    }
}

private struct MenuBarWheelEvent {
    let scrollDeltaX: CGFloat
    let scrollDeltaY: CGFloat
    let timestamp: TimeInterval
    let isDirectionInvertedFromDevice: Bool
    let hasPreciseScrollingDeltas: Bool
    let isMomentum: Bool
    let mouseLocation: CGPoint

    init(event: NSEvent) {
        scrollDeltaX = event.scrollingDeltaX
        scrollDeltaY = event.scrollingDeltaY
        timestamp = event.timestamp
        isDirectionInvertedFromDevice = event.isDirectionInvertedFromDevice
        hasPreciseScrollingDeltas = event.hasPreciseScrollingDeltas
        isMomentum = !event.momentumPhase.isEmpty
        mouseLocation = NSEvent.mouseLocation
    }
}
#endif
