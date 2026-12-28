import SwiftUI
import MimonitorPresetCore

struct ContentView: View {
    @EnvironmentObject var state: AppState
    @Environment(\.scenePhase) private var scenePhase
    @State private var selection: Page? = .home

    var body: some View {
        NavigationSplitView {
            // 全部交给系统：List + .sidebar 提供原生选中态、悬停、拖拽和键盘导航，
            // NavigationSplitView 则让侧边栏用上系统材质，并自动延伸到标题栏下方。
            List(selection: $selection) {
                if state.multiDeviceModeEnabled && state.connectedSessionIPs.count >= 2 {
                    Section("当前控制（\(state.connectedSessionIPs.count) 台在线）") {
                        ForEach(state.connectedSessionIPs, id: \.self) { ip in
                            let isActive = state.adb.ip == ip
                            Button {
                                state.activateMultiDeviceSession(ip: ip)
                            } label: {
                                HStack(spacing: 6) {
                                    Circle()
                                        .fill(isActive ? Color.green : Color.secondary.opacity(0.4))
                                        .frame(width: 7, height: 7)
                                    Text(state.deviceDisplayLabel(forIP: ip))
                                        .lineLimit(1)
                                        .truncationMode(.middle)
                                    Spacer()
                                    if isActive {
                                        Image(systemName: "checkmark")
                                            .font(.caption2)
                                            .foregroundColor(.accentColor)
                                    }
                                }
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
                Section("显示器") {
                    pageRows([.home, .picture, .game, .source, .light, .remote])
                }
                Section("自动化") {
                    pageRows([.presets, .autoTasks])
                }
                Section("设置") {
                    pageRows([.menuBar, .tools])
                }
            }
            .listStyle(.sidebar)
            .navigationSplitViewColumnWidth(min: 210, ideal: 228, max: 280)
        } detail: {
            VStack(spacing: 0) {
                if let update = state.availableUpdate, !state.updateBannerDismissed {
                    HStack(spacing: 10) {
                        Image(systemName: "arrow.down.circle.fill")
                            .foregroundColor(.accentColor)
                        Text("发现新版本 v\(update.version)")
                            .font(.callout.weight(.medium))
                        Spacer()
                        Button("查看详情") { state.showUpdateSheet = true }
                            .buttonStyle(.borderedProminent)
                            .controlSize(.small)
                        Button("跳过此版本") { state.skipAvailableUpdate() }
                            .buttonStyle(.bordered)
                            .controlSize(.small)
                        Button {
                            state.dismissUpdateBanner()
                        } label: {
                            Image(systemName: "xmark")
                                .font(.caption)
                                .foregroundColor(.secondary)
                        }
                        .buttonStyle(.plain)
                        .help("本次忽略")
                    }
                    .padding(.horizontal, 16)
                    .padding(.vertical, 8)
                    .background(Color.accentColor.opacity(0.10))
                    Divider()
                }
                Group {
                    if let selection {
                        detailView(for: selection)
                    } else {
                        Text("请选择一个页面")
                            .foregroundColor(.secondary)
                            .frame(maxWidth: .infinity, maxHeight: .infinity)
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(.background)
            }
        }
        .navigationSplitViewStyle(.balanced)
        // 用户去系统设置授权后切回来，权限状态要自动刷新
        .onChange(of: scenePhase) { phase in
            if phase == .active { state.refreshAccessibilityStatus() }
        }
        .onChange(of: state.requestedPage) { page in
            guard let page else { return }
            selection = page
            state.requestedPage = nil
        }
        .onChange(of: selection) { page in
            guard let page else { return }
            // 未连接时不允许进入需要连接的页面（对应原版 _on_page_changed 的弹回主页）
            if state.needsConnection(page) && !state.isConnected {
                state.log("未连接显示器，请先在主页连接！")
                selection = .home
                return
            }
            state.onPageAppear(page)
        }
        .overlay {
            if state.isPresetBusy {
                ZStack {
                    Color.black.opacity(0.10)
                    VStack(spacing: 12) {
                        ProgressView()
                        Text(state.presetOperationText).font(.callout)
                    }
                    .padding(24)
                    .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 12))
                }
            }
        }
        .alert("预设应用错误", isPresented: Binding(
            get: { state.presetError != nil },
            set: { if !$0 { state.presetError = nil } }
        )) {
            Button("好", role: .cancel) { state.presetError = nil }
        } message: { Text(state.presetError ?? "") }
        .alert(state.memcPrompt?.title ?? "运动补偿", isPresented: Binding(
            get: { state.memcPrompt != nil },
            set: { if !$0 { state.memcPrompt = nil } }
        )) {
            if let prompt = state.memcPrompt, prompt.canSwitchToMovie {
                Button("切至电影模式并开启") {
                    let level = prompt.pendingLevel
                    state.memcPrompt = nil
                    state.switchToMovieAndEnableMemc(level)
                }
            }
            Button("知道了", role: .cancel) { state.memcPrompt = nil }
        } message: { Text(state.memcPrompt?.message ?? "") }
        .sheet(isPresented: $state.showUpdateSheet) {
            UpdateDetailsSheet()
                .environmentObject(state)
        }
    }

    @ViewBuilder
    private func pageRows(_ pages: [Page]) -> some View {
        ForEach(pages) { page in
            Label(page.title, systemImage: page.icon)
                .tag(page)
        }
    }

    @ViewBuilder
    private func detailView(for page: Page) -> some View {
        switch page {
        case .home: HomeView()
        case .picture: PictureView()
        case .presets: PresetsView()
        case .autoTasks: AutomaticTasksView()
        case .game: GameView()
        case .source: SourceView()
        case .light: LightView()
        case .menuBar: MenuBarSettingsView()
        case .tools: ToolsView()
        case .remote: RemoteView()
        }
    }
}

struct UpdateDetailsSheet: View {
    @EnvironmentObject var state: AppState
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            if let update = state.availableUpdate {
                Text("发现新版本 v\(update.version)")
                    .font(.title3.bold())
                Text("当前版本：\(state.currentAppVersionDisplay) · 最新版本：v\(update.version)")
                    .font(.callout)
                    .foregroundColor(.secondary)
                ScrollView {
                    Text(update.notes.isEmpty ? "暂无详细更新说明，请前往 GitHub Releases 页面查看。" : update.notes)
                        .font(.callout)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .textSelection(.enabled)
                        .padding(12)
                }
                .frame(minHeight: 120, maxHeight: 260)
                .background(Theme.control, in: RoundedRectangle(cornerRadius: 8))
                HStack(spacing: 10) {
                    Button("跳过此版本") {
                        state.skipAvailableUpdate()
                        dismiss()
                    }
                    Spacer()
                    Button("稍后再说") { dismiss() }
                    Button("前往下载页") {
                        state.openUpdateDownloadPage()
                        dismiss()
                    }
                    .buttonStyle(.borderedProminent)
                }
            } else {
                Text("当前暂无可用更新")
                    .font(.callout)
                    .foregroundColor(.secondary)
                HStack {
                    Spacer()
                    Button("关闭") { dismiss() }
                }
            }
        }
        .padding(20)
        .frame(width: 440)
    }
}
