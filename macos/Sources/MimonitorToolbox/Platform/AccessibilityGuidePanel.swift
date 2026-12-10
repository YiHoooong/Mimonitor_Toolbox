import Cocoa
import SwiftUI

/// 置顶辅助功能授权引导悬浮窗。
///
/// 在覆盖更新或启用了快捷键/媒体键却未授予辅助功能权限时弹出，
/// 保持在 `.floating` 层级避免被「系统设置」遮挡，并提供：
/// 1. 可直接拖入「系统设置 → 辅助功能」列表的 App 图标；
/// 2. 一键 `tccutil reset Accessibility` 清理旧“假勾选”记录并跳转系统设置；
/// 3. 每秒轮询 `AXIsProcessTrusted()`，授权完成后自动关闭并恢复快捷键。
final class AccessibilityGuidePanelController: NSObject, NSWindowDelegate {
    static let shared = AccessibilityGuidePanelController()

    private var panel: NSPanel?
    private var pollTimer: Timer?
    private var onAuthorized: (() -> Void)?

    private override init() {
        super.init()
    }

    func show(isVersionUpdated: Bool, onAuthorized: @escaping () -> Void) {
        self.onAuthorized = onAuthorized
        if HotkeyManager.isTrusted {
            close()
            onAuthorized()
            return
        }

        let contentView = AccessibilityGuideView(
            isVersionUpdated: isVersionUpdated,
            onResetAndOpen: {
                _ = HotkeyManager.resetAccessibilityPermission()
                HotkeyManager.openAccessibilitySettings()
            },
            onOpenSettingsOnly: {
                HotkeyManager.openAccessibilitySettings()
            },
            onDismiss: { [weak self] in
                self?.close()
            }
        )

        let hosting = NSHostingView(rootView: contentView)
        if let existing = panel {
            existing.contentView = hosting
            existing.makeKeyAndOrderFront(nil)
            startPolling()
            return
        }

        let newPanel = NSPanel(
            contentRect: NSRect(x: 0, y: 0, width: 380, height: 340),
            styleMask: [.titled, .closable, .nonactivatingPanel, .utilityWindow],
            backing: .buffered,
            defer: false
        )
        newPanel.title = "辅助功能权限引导"
        newPanel.level = .floating
        newPanel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        newPanel.isFloatingPanel = true
        newPanel.hidesOnDeactivate = false
        newPanel.isReleasedWhenClosed = false
        newPanel.delegate = self
        newPanel.contentView = hosting
        newPanel.center()
        newPanel.makeKeyAndOrderFront(nil)
        self.panel = newPanel
        startPolling()
    }

    func close() {
        pollTimer?.invalidate()
        pollTimer = nil
        panel?.orderOut(nil)
    }

    func windowWillClose(_ notification: Notification) {
        pollTimer?.invalidate()
        pollTimer = nil
    }

    private func startPolling() {
        pollTimer?.invalidate()
        pollTimer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in
            guard let self else { return }
            if HotkeyManager.isTrusted {
                let callback = self.onAuthorized
                self.close()
                callback?()
            }
        }
    }
}

private struct AccessibilityGuideView: View {
    let isVersionUpdated: Bool
    let onResetAndOpen: () -> Void
    let onOpenSettingsOnly: () -> Void
    let onDismiss: () -> Void

    @State private var resetTip: String?

    private var appBundleURL: URL { Bundle.main.bundleURL }
    private var appDisplayName: String {
        appBundleURL.deletingPathExtension().lastPathComponent
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 10) {
                Image(systemName: "hand.raised.circle.fill")
                    .font(.system(size: 28))
                    .foregroundColor(.orange)
                VStack(alignment: .leading, spacing: 2) {
                    Text("需要授予辅助功能权限")
                        .font(.headline)
                    Text(isVersionUpdated
                         ? "检测到应用已覆盖更新，旧勾选已失效，需重新授权后快捷键才能恢复。"
                         : "已启用全局快捷键或媒体键接管，未授权前快捷键将不可用。")
                        .font(.caption)
                        .foregroundColor(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }

            // 可拖拽 App 图标区域：直接拖入「系统设置 → 辅助功能」列表即可添加
            HStack(spacing: 12) {
                Image(nsImage: NSApp.applicationIconImage)
                    .resizable()
                    .frame(width: 44, height: 44)
                    .cornerRadius(9)
                    .shadow(radius: 2)
                VStack(alignment: .leading, spacing: 3) {
                    Text(appDisplayName)
                        .font(.subheadline.weight(.semibold))
                    Text("按住此卡片，直接拖进「辅助功能」列表即可添加")
                        .font(.caption)
                        .foregroundColor(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer()
                Image(systemName: "arrow.up.right.square")
                    .foregroundColor(.secondary)
            }
            .padding(12)
            .background(
                RoundedRectangle(cornerRadius: 10)
                    .fill(Color(NSColor.controlBackgroundColor))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 10)
                    .strokeBorder(style: StrokeStyle(lineWidth: 1, dash: [5, 3]))
                    .foregroundColor(Color.accentColor.opacity(0.6))
            )
            .onDrag {
                NSItemProvider(contentsOf: appBundleURL) ?? NSItemProvider()
            }

            if let resetTip {
                Text(resetTip)
                    .font(.caption)
                    .foregroundColor(.secondary)
            }

            VStack(spacing: 8) {
                Button {
                    onResetAndOpen()
                    resetTip = "已清理旧记录并打开系统设置，请拖入上方图标并开启开关。"
                } label: {
                    Text("重置旧记录并打开系统设置")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)

                HStack(spacing: 8) {
                    Button("仅打开系统设置") {
                        onOpenSettingsOnly()
                    }
                    .buttonStyle(.bordered)
                    .frame(maxWidth: .infinity)

                    Button("暂不授权（快捷键不可用）") {
                        onDismiss()
                    }
                    .buttonStyle(.bordered)
                    .frame(maxWidth: .infinity)
                }
                .controlSize(.regular)
            }

            HStack(spacing: 6) {
                ProgressView()
                    .controlSize(.small)
                Text("等待授权中… 在系统设置中勾选后本窗口将自动关闭")
                    .font(.caption)
                    .foregroundColor(.secondary)
            }
        }
        .padding(18)
        .frame(width: 380)
    }
}
