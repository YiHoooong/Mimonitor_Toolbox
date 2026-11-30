import SwiftUI
import MimonitorPresetCore

struct AutomaticTasksView: View {
    @EnvironmentObject var state: AppState
    @State private var editing: ScheduledPresetTask?
    @State private var deleting: ScheduledPresetTask?
    @State private var showDelete = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                Text("自动任务").font(.title2.bold())
                Text("每天按本地时间切换预设，时段结束返回任务开始前的预设（使用其最新值）。支持跨午夜；时段重叠时靠下的任务优先。")
                    .foregroundColor(.secondary)
                Label("应用需保持运行，关闭窗口驻留菜单栏也可执行；睡眠期间不执行，唤醒或重连后重新判断。", systemImage: "info.circle")
                    .font(.callout).foregroundColor(.secondary)
                SectionCard(title: "调度状态") {
                    Text(state.automaticTaskStatus).foregroundColor(.secondary)
                    if let session = state.presetConfiguration.session {
                        let previous = state.presetConfiguration.presets.first { $0.id == session.previousPresetID }?.name ?? "无预设"
                        Text("本轮任务结束后返回：\(previous)").font(.callout)
                    }
                }
                ForEach(Array(state.presetConfiguration.tasks.enumerated()), id: \.element.id) { index, task in
                    SectionCard(title: taskTitle(task)) {
                        VStack(alignment: .leading, spacing: 8) {
                            Text(presetName(task.presetID)).font(.headline)
                            HStack(spacing: 12) {
                                Toggle("启用", isOn: Binding(
                                    get: { task.enabled },
                                    set: { enabled in var updated = task; updated.enabled = enabled; state.saveAutomaticTask(updated) }
                                ))
                                .toggleStyle(.switch).fixedSize()
                                if state.multiDeviceModeEnabled {
                                    Menu {
                                        ForEach(state.devicePickerIPs, id: \.self) { ip in
                                            Toggle(isOn: rowTargetBinding(task, ip)) {
                                                Text(state.deviceDisplayLabel(forIP: ip))
                                            }
                                        }
                                    } label: {
                                        Label(targetSummary(task), systemImage: "display.2")
                                    }
                                    .fixedSize()
                                    .help("指定到点生效的屏幕；不选则作用于当前活跃屏")
                                }
                                if state.presetConfiguration.session?.taskID == task.id,
                                   state.presetConfiguration.session?.appliedTargetID == task.presetID {
                                    Text("已执行").font(.callout).foregroundColor(.accentColor)
                                }
                                Spacer()
                                Button { state.moveAutomaticTask(id: task.id, offset: -1) } label: {
                                    Image(systemName: "arrow.up")
                                }
                                .help("上移，降低重叠时的优先级").disabled(index == 0)
                                Button { state.moveAutomaticTask(id: task.id, offset: 1) } label: {
                                    Image(systemName: "arrow.down")
                                }
                                .help("下移，提高重叠时的优先级").disabled(index == state.presetConfiguration.tasks.count - 1)
                                Button("编辑") { editing = task }
                                Button("删除…", role: .destructive) { deleting = task; showDelete = true }
                            }
                        }
                    }
                }
                Button {
                    editing = ScheduledPresetTask(presetID: state.presetConfiguration.presets.first?.id ?? PicturePreset.baselineID,
                                                   start: "18:00", end: "20:00")
                } label: {
                    Label("新增自动任务", systemImage: "plus").frame(maxWidth: .infinity).padding(14)
                }
            }
            .padding(24)
            .disabled(state.isPresetOperationInFlight)
        }
        .onAppear { state.checkAutomaticTasks() }
        .sheet(item: $editing) { task in
            AutomaticTaskSheet(task: task, presets: state.presetConfiguration.presets) { state.saveAutomaticTask($0) }
        }
        .alert("删除自动任务？", isPresented: $showDelete, presenting: deleting) { task in
            Button("取消", role: .cancel) {}
            Button("删除", role: .destructive) { state.deleteAutomaticTask(id: task.id) }
        } message: { _ in
            Text("若它正在生效，会重新判断剩余任务；没有其他命中任务时返回本轮开始前的预设。")
        }
    }
    private func presetName(_ id: String) -> String {
        id == PicturePreset.baselineID ? "无预设" : state.presetConfiguration.presets.first { $0.id == id }?.name ?? "预设已删除"
    }
    private func taskTitle(_ task: ScheduledPresetTask) -> String {
        let time = "\(task.start)-\(task.end)"
        let base = task.name.isEmpty ? "\(task.start) – \(task.end)" : "\(task.name)（\(time)）"
        return base + (isOvernight(task) ? " · 跨午夜" : "")
    }
    private func targetSummary(_ task: ScheduledPresetTask) -> String {
        let labels = task.targetIPs.map { state.deviceDisplayLabel(forIP: $0) }
        return labels.isEmpty ? "生效屏幕: 未指定" : "生效屏幕: " + labels.joined(separator: "、")
    }
    private func rowTargetBinding(_ task: ScheduledPresetTask, _ ip: String) -> Binding<Bool> {
        Binding(
            get: { task.targetIPs.contains(ip) },
            set: { on in
                var updated = task
                if on { if !updated.targetIPs.contains(ip) { updated.targetIPs.append(ip) } }
                else { updated.targetIPs.removeAll { $0 == ip } }
                state.saveAutomaticTask(updated)
            }
        )
    }
    private func isOvernight(_ task: ScheduledPresetTask) -> Bool {
        guard let start = PresetSchedule.minute(task.start), let end = PresetSchedule.minute(task.end) else { return false }
        return start > end
    }
}

private struct AutomaticTaskSheet: View {
    @Environment(\.dismiss) private var dismiss
    @EnvironmentObject var state: AppState
    @State private var task: ScheduledPresetTask
    let presets: [PicturePreset]
    let save: (ScheduledPresetTask) -> Void
    init(task: ScheduledPresetTask, presets: [PicturePreset], save: @escaping (ScheduledPresetTask) -> Void) {
        _task = State(initialValue: task); self.presets = presets; self.save = save
    }
    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("自动任务").font(.title2)
            // 不用 Form：macOS Form 的标签列在窄窗口里会和控件挤压错乱，
            // 改为「标签在上、控件在下」的纵向布局，宽度自适应不重叠。
            VStack(alignment: .leading, spacing: 4) {
                Text("任务名称（可选）").font(.callout).foregroundColor(.secondary)
                TextField("如：自动游戏模式", text: $task.name)
                    .textFieldStyle(.roundedBorder)
            }
            VStack(alignment: .leading, spacing: 4) {
                Text("时段内使用").font(.callout).foregroundColor(.secondary)
                Picker("时段内使用", selection: $task.presetID) {
                    Text("无预设").tag(PicturePreset.baselineID)
                    ForEach(presets) { preset in Text(preset.name).tag(preset.id) }
                }
                .labelsHidden()
                .pickerStyle(.menu)
            }
            HStack(spacing: 20) {
                VStack(alignment: .leading, spacing: 4) {
                    Text("开始时间").font(.callout).foregroundColor(.secondary)
                    DatePicker("开始时间", selection: timeBinding(start: true), displayedComponents: .hourAndMinute)
                        .labelsHidden()
                }
                VStack(alignment: .leading, spacing: 4) {
                    Text("结束时间").font(.callout).foregroundColor(.secondary)
                    DatePicker("结束时间", selection: timeBinding(start: false), displayedComponents: .hourAndMinute)
                        .labelsHidden()
                }
            }
            Toggle("启用任务", isOn: $task.enabled)
            Toggle("杜比/HDR 时延迟至状态变化后生效", isOn: $task.deferWhileHDR)
            if state.multiDeviceModeEnabled {
                VStack(alignment: .leading, spacing: 6) {
                    Text("生效屏幕")
                        .font(.callout).foregroundColor(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    ForEach(state.devicePickerIPs, id: \.self) { ip in
                        Toggle(state.deviceDisplayLabel(forIP: ip), isOn: sheetTargetBinding(ip))
                    }
                }
            }
            Text("每天按所选时间执行，支持跨午夜，例如 23:00–02:00。开始时间包含在时段内，结束时间不包含；两者不能相同。")
                .font(.callout).foregroundColor(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            if !task.isValid { Text("请填写有效且不同的开始、结束时间。") .font(.callout).foregroundColor(.orange) }
            if state.multiDeviceModeEnabled && task.targetIPs.isEmpty {
                Text("多屏模式下必须至少指定一台生效屏幕。").font(.callout).foregroundColor(.orange)
            }
            HStack {
                Spacer()
                Button("取消") { dismiss() }.keyboardShortcut(.cancelAction)
                Button("保存") { save(task); dismiss() }.keyboardShortcut(.defaultAction)
                    .disabled(!task.isValid || (state.multiDeviceModeEnabled && task.targetIPs.isEmpty))
            }
        }
        .padding(24).frame(width: 460)
    }

    private func sheetTargetBinding(_ ip: String) -> Binding<Bool> {
        Binding(
            get: { task.targetIPs.contains(ip) },
            set: { on in
                if on { if !task.targetIPs.contains(ip) { task.targetIPs.append(ip) } }
                else { task.targetIPs.removeAll { $0 == ip } }
            }
        )
    }

    private func timeBinding(start: Bool) -> Binding<Date> {
        Binding(
            get: { PresetSchedule.timeDate(start ? task.start : task.end) ?? Date() },
            set: { date in
                let text = PresetSchedule.timeText(date)
                if start { task.start = text } else { task.end = text }
            }
        )
    }
}
