import AppKit
import Foundation

extension AppState {
    var currentAppVersion: String {
        let raw = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? ""
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? "0.0.0-dev" : trimmed
    }

    var currentAppVersionDisplay: String {
        let ver = currentAppVersion
        return SemVer(ver) != nil ? "v\(ver)" : "开发版本 (\(ver))"
    }

    func scheduleStartupUpdateCheck() {
        DispatchQueue.main.asyncAfter(deadline: .now() + 4.5) { [weak self] in
            guard let self, !self.shuttingDown else { return }
            let lastCheck = UserDefaults.standard.double(forKey: "last_update_check_ts")
            let now = Date().timeIntervalSince1970
            guard UpdateChecker.shouldAutoCheck(
                enabled: self.autoCheckUpdates,
                lastCheckTimestamp: lastCheck,
                now: now
            ) else { return }
            self.checkForUpdates(manual: false)
        }
    }

    func checkForUpdates(manual: Bool) {
        guard !isCheckingUpdates, !shuttingDown else { return }
        isCheckingUpdates = true
        if manual {
            updateStatusText = "正在检查更新…"
        }

        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = UpdateChecker.requestTimeout
        config.timeoutIntervalForResource = UpdateChecker.requestTimeout
        let session = URLSession(configuration: config)

        var request = URLRequest(url: UpdateChecker.manifestURL)
        request.setValue("MimonitorToolbox/\(currentAppVersion)", forHTTPHeaderField: "User-Agent")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        request.cachePolicy = .reloadIgnoringLocalCacheData

        session.dataTask(with: request) { [weak self] data, response, error in
            defer { session.finishTasksAndInvalidate() }
            DispatchQueue.main.async {
                guard let self else { return }
                self.isCheckingUpdates = false
                if !manual {
                    UserDefaults.standard.set(Date().timeIntervalSince1970, forKey: "last_update_check_ts")
                }

                if let error {
                    self.handleUpdateCheckFailure(manual: manual, message: error.localizedDescription)
                    return
                }
                if let http = response as? HTTPURLResponse, !(200...299).contains(http.statusCode) {
                    self.handleUpdateCheckFailure(manual: manual, message: "HTTP \(http.statusCode)")
                    return
                }
                guard let data else {
                    self.handleUpdateCheckFailure(manual: manual, message: "响应为空")
                    return
                }
                do {
                    let info = try UpdateChecker.parseManifest(data, platform: "macos")
                    self.handleUpdateCheckSuccess(manual: manual, info: info)
                } catch {
                    self.handleUpdateCheckFailure(manual: manual, message: error.localizedDescription)
                }
            }
        }.resume()
    }

    private func handleUpdateCheckFailure(manual: Bool, message: String) {
        if manual {
            updateStatusText = "检查更新失败（网络不可达），可直接打开 GitHub Releases 查看。"
            log("检查更新失败：\(message)")
        } else {
            log("自动检查更新失败（已忽略）：\(message)")
        }
    }

    private func handleUpdateCheckSuccess(manual: Bool, info: AppUpdateInfo) {
        let skipped = UserDefaults.standard.string(forKey: "skipped_update_version") ?? ""
        let decision = UpdateChecker.evaluate(
            info: info,
            currentVersion: currentAppVersion,
            skippedVersion: skipped,
            manual: manual
        )
        switch decision {
        case .updateAvailable(let update):
            availableUpdate = update
            updateBannerDismissed = false
            updateStatusText = "发现新版本 v\(update.version)（点击查看更新内容或前往下载）。"
            log("发现新版本 v\(update.version)")
            if manual { showUpdateSheet = true }
        case .devBuild(let update):
            availableUpdate = update
            updateBannerDismissed = !manual
            updateStatusText = "当前为开发版本，最新正式版为 v\(update.version)。"
            if manual { showUpdateSheet = true }
        case .skipped(let update):
            availableUpdate = nil
            updateStatusText = "已跳过版本 v\(update.version)。"
        case .upToDate:
            availableUpdate = nil
            updateStatusText = "当前已是最新版本（\(currentAppVersionDisplay)）。"
            if manual {
                log("检查更新完成：当前已是最新版本（\(currentAppVersionDisplay)）")
            }
        }
    }

    func skipAvailableUpdate() {
        guard let update = availableUpdate else { return }
        UserDefaults.standard.set(update.version, forKey: "skipped_update_version")
        availableUpdate = nil
        updateBannerDismissed = true
        showUpdateSheet = false
        updateStatusText = "已跳过版本 v\(update.version)。"
        log("已跳过新版本提醒：v\(update.version)")
    }

    func dismissUpdateBanner() {
        updateBannerDismissed = true
    }

    func openUpdateDownloadPage() {
        openReleasesPage()
    }

    func openReleasesPage() {
        NSWorkspace.shared.open(UpdateChecker.releasesPageURL)
    }
}
