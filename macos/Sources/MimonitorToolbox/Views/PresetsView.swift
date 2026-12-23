import SwiftUI
import MimonitorPresetCore

struct PresetsView: View {
    @EnvironmentObject var state: AppState
    @State private var editor: PresetNameRequest?
    @State private var deleting: PicturePreset?
    @State private var showDelete = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                Text("预设模式").font(.title2.bold())
                Text("从当前显示器设置创建预设。应用后，在画面页、声音输出、快捷键或菜单栏中的调整会自动保存到当前预设。")
                    .foregroundColor(.secondary)
                Text("菜单栏已加入 \(state.presetConfiguration.menuBarPresets.count)/4 个预设（含无预设）。")
                    .font(.callout).foregroundColor(.secondary)
                if state.multiDeviceModeEnabled {
                    if state.multiDeviceSyncEnabled {
                        Label("多屏同步已开启：应用或修改预设将同步到当前主控屏及已勾选的同步屏幕（各自按 HDR/SDR 状态匹配对应配置）。",
                              systemImage: "rectangle.on.rectangle")
                            .font(.callout)
                            .foregroundColor(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    } else {
                        let currentLabel = state.deviceDisplayLabel(forIP: state.adb.ip)
                        let targetText = currentLabel.isEmpty ? "当前选中的显示器" : "当前选中的显示器（\(currentLabel)）"
                        Label("多屏模式（未开同步）：预设操作仅作用于\(targetText)。",
                              systemImage: "display")
                            .font(.callout)
                            .foregroundColor(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                if !state.isConnected {
                    Label("未连接显示器，可以管理名称；创建、应用和编辑需要先连接。", systemImage: "wifi.slash")
                        .foregroundColor(.secondary)
                }
                PresetCard(title: "无预设", summary: "不使用任何预设，仅修改当前显示器状态",
                           currentOn: currentOn(nil), applicationIncomplete: false,
                           showInMenuBar: menuBarBinding(PicturePreset.baselineID),
                           canEnableMenuBar: state.presetConfiguration.canEnableMenuBarPreset(id: PicturePreset.baselineID)) {
                    Button { state.restoreBaselineFromUI(edit: true) } label: {
                        Text("编辑画面").frame(width: 64)
                    }
                    .disabled(!state.isConnected || (!baselineIsCurrent && !state.canRestoreBaseline))
                    Button { state.restoreBaselineFromUI() } label: {
                        Text("应用").frame(width: 48)
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(!state.isConnected || !state.canRestoreBaseline || (baselineIsCurrent && !hasSyncedTargetNotUsing(nil)))
                }
                ForEach(state.presetConfiguration.presets) { preset in
                    PresetCard(title: preset.name, summary: summary(preset),
                               currentOn: currentOn(preset.id),
                               applicationIncomplete: state.activePresetID == preset.id && state.presetConfiguration.applicationIncomplete,
                               showInMenuBar: menuBarBinding(preset.id),
                               canEnableMenuBar: state.presetConfiguration.canEnableMenuBarPreset(id: preset.id)) {
                        Menu {
                            Button("重命名") { editor = PresetNameRequest(preset: preset) }
                            Button("删除…", role: .destructive) { deleting = preset; showDelete = true }
                        } label: {
                            Image(systemName: "ellipsis").frame(width: 24, height: 24)
                        }
                        .menuStyle(.borderlessButton)
                        .menuIndicator(.hidden)
                        .fixedSize()
                        .frame(width: 28, height: 28)
                        .background(Theme.control, in: RoundedRectangle(cornerRadius: 6))
                        .help("管理预设")
                        .accessibilityLabel("管理预设 \(preset.name)")
                        Button { state.applyPresetFromUI(id: preset.id, edit: true) } label: {
                            Text("编辑画面").frame(width: 64)
                        }
                        .disabled(!state.isConnected)
                        Button { state.applyPresetFromUI(id: preset.id) } label: {
                            Text("应用").frame(width: 48)
                        }
                        .buttonStyle(.borderedProminent)
                        .disabled(!state.isConnected || (isPresetCurrent(preset.id) && !hasSyncedTargetNotUsing(preset.id)))
                    }
                }
                Button {
                    editor = PresetNameRequest(preset: nil)
                } label: {
                    Label("从当前设置新建预设", systemImage: "plus")
                        .frame(maxWidth: .infinity).padding(14)
                }
                .disabled(!state.isConnected || state.presetConfiguration.applicationIncomplete)
            }
            .padding(24)
            .disabled(state.isPresetOperationInFlight)
        }
        .sheet(item: $editor) { request in
            PresetNameSheet(preset: request.preset) { name in
                if let preset = request.preset { state.renamePreset(id: preset.id, name: name) }
                else { state.createPreset(name: name) }
            }
        }
        .alert("删除预设？", isPresented: $showDelete, presenting: deleting) { preset in
            Button("取消", role: .cancel) {}
            Button("删除", role: .destructive) { state.deletePreset(id: preset.id) }
        } message: { preset in
            Text("删除「\(preset.name)」及引用它的自动任务。正在使用时会先切回无预设；若它是任务结束后的返回目标，届时改回无预设。")
        }
    }

    private var baselineIsCurrent: Bool {
        state.isConnected && state.activePresetID == nil && !state.presetConfiguration.applicationIncomplete
    }

    private func isPresetCurrent(_ id: String) -> Bool {
        state.activePresetID == id && !state.presetConfiguration.applicationIncomplete
    }

    private var syncActionTargetIPs: [String] {
        MultiDeviceSlotPolicy.presetActionTargetIPs(
            multiDeviceModeEnabled: state.multiDeviceModeEnabled,
            multiDeviceSyncEnabled: state.multiDeviceSyncEnabled,
            activeIP: state.adb.ip,
            connectedIPs: state.connectedSessionIPs,
            syncTargetIPs: state.syncTargetIPs
        )
    }

    private func hasSyncedTargetNotUsing(_ presetID: String?) -> Bool {
        guard state.multiDeviceModeEnabled, state.multiDeviceSyncEnabled else { return false }
        let using = Set(state.devicesUsingPreset(presetID))
        return syncActionTargetIPs.contains { ip in
            ip != state.adb.ip && !using.contains(ip)
        }
    }

    private func menuBarBinding(_ id: String) -> Binding<Bool> {
        Binding(
            get: { state.presetConfiguration.normalizedMenuBarPresetIDs.contains(id) },
            set: { state.setPresetMenuBarVisibility(id: id, visible: $0) }
        )
    }

    private func currentOn(_ id: String?) -> [String] {
        state.devicesUsingPreset(id).map { state.deviceDisplayLabel(forIP: $0) }
    }

    private func summary(_ preset: PicturePreset) -> String {
        let preferredPicture: [String: String]
        if state.hdrLastState == true, !preset.hdrValues.isEmpty {
            preferredPicture = preset.hdrValues
        } else if preset.values["picture_mode"] != nil {
            preferredPicture = preset.values
        } else if !preset.hdrValues.isEmpty {
            preferredPicture = preset.hdrValues
        } else {
            preferredPicture = preset.values
        }
        let mode = Int(preferredPicture["picture_mode"] ?? "") ?? -1
        let modeName = RegisterMap.sceneNames[mode] ?? (mode >= 0 ? "模式 \(mode)" : "未设模式")
        var parts = [
            modeName,
            "背光 \(preferredPicture["picture_backlight"] ?? "—")",
            "对比度 \(preferredPicture["picture_contrast"] ?? "—")",
            "FreeSync \(preset.values["freesync"] == "1" ? "开" : "关")",
        ]
        if let rawSound = preset.values[RegisterMap.soundOutputKey],
           let soundId = RegisterMap.normalizeSoundOutput(rawSound),
           let soundName = RegisterMap.soundOutputNames[soundId] {
            parts.append("声音 \(soundName)")
        }
        let itemCount = Set(preset.values.keys).union(preset.hdrValues.keys).count
        parts.append("共 \(itemCount) 项")
        return parts.joined(separator: " · ")
    }
}

/// One layout for the ordinary state and saved presets. The primary action is always last.
private struct PresetCard<Actions: View>: View {
    let title: String
    let summary: String
    /// 当前正在使用该预设的屏幕显示名（空 = 无屏使用）。
    let currentOn: [String]
    let applicationIncomplete: Bool
    @Binding var showInMenuBar: Bool
    let canEnableMenuBar: Bool
    @ViewBuilder let actions: Actions

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 12) {
                Text(title).font(.headline).lineLimit(1)
                if !currentOn.isEmpty {
                    Label("当前使用：\(currentOn.joined(separator: "、"))", systemImage: "checkmark.circle.fill")
                        .font(.callout).foregroundColor(.blue)
                        .fixedSize(horizontal: false, vertical: true)
                } else if applicationIncomplete {
                    Label("应用未完成", systemImage: "exclamationmark.circle.fill")
                        .font(.callout).foregroundColor(.orange).fixedSize()
                }
                Spacer(minLength: 0)
            }
            Text(summary).font(.callout).foregroundColor(.secondary)
                .frame(maxWidth: .infinity, alignment: .leading)
            HStack(spacing: 8) {
                Toggle("在菜单栏显示", isOn: $showInMenuBar)
                    .toggleStyle(.switch).controlSize(.small).fixedSize()
                    .disabled(!showInMenuBar && !canEnableMenuBar)
                    .help(canEnableMenuBar ? "将此预设加入菜单栏" : "菜单栏最多添加 4 个预设，请先关闭一个已有选项")
                Spacer(minLength: 0)
                actions
            }
            .buttonStyle(.bordered)
            .controlSize(.regular)
            .frame(minHeight: 28)
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Theme.card, in: RoundedRectangle(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Theme.stroke))
    }
}

private struct PresetNameRequest: Identifiable {
    let id = UUID()
    let preset: PicturePreset?
}

private struct PresetNameSheet: View {
    @Environment(\.dismiss) private var dismiss
    let preset: PicturePreset?
    let save: (String) -> Void
    @State private var name: String
    init(preset: PicturePreset?, save: @escaping (String) -> Void) {
        self.preset = preset; self.save = save
        _name = State(initialValue: preset?.name ?? "")
    }
    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text(preset == nil ? "新建预设" : "重命名预设").font(.title2)
            TextField("预设名称", text: $name).textFieldStyle(.roundedBorder)
            Text(preset == nil ? "读取当前设备设置后创建，并进入画面页继续调整。" : "重名时会自动添加序号；已有任务引用不受影响。")
                .font(.callout).foregroundColor(.secondary)
            HStack {
                Spacer()
                Button("取消") { dismiss() }.keyboardShortcut(.cancelAction)
                Button("保存") { save(name); dismiss() }
                    .keyboardShortcut(.defaultAction)
                    .disabled(name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(24).frame(width: 420)
    }
}
