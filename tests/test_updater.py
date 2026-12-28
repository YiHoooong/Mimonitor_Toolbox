import io
import json
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QUrl
from PyQt6.QtWidgets import QApplication
from qfluentwidgets import qconfig

from mimonitor_toolbox import updater
from mimonitor_toolbox.main_window import App


def _manifest_bytes(win_ver="3.2.4", mac_ver="3.2.4", notes="- fix bug"):
    payload = {
        "schema_version": 1,
        "latest_tag": f"v{mac_ver}",
        "windows": {
            "version": win_ver,
            "tag": f"v{win_ver}",
            "url": "https://github.com/YiHoooong/Mimonitor_Toolbox/releases",
            "notes": notes,
        },
        "macos": {
            "version": mac_ver,
            "tag": f"v{mac_ver}",
            "url": "https://github.com/YiHoooong/Mimonitor_Toolbox/releases",
            "notes": notes,
        },
    }
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


class _FakeResponse:
    def __init__(self, data: bytes):
        self._buf = io.BytesIO(data)

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestUpdaterCore(unittest.TestCase):
    def test_parse_semver_and_compare(self):
        self.assertEqual(updater.parse_semver("3.2.3"), (3, 2, 3))
        self.assertEqual(updater.parse_semver("v3.10.0"), (3, 10, 0))
        self.assertIsNone(updater.parse_semver("0.0.0-dev"))
        self.assertIsNone(updater.parse_semver("3.2.3-rc1"))
        self.assertTrue(updater.is_newer_version("3.2.4", "3.2.3"))
        self.assertTrue(updater.is_newer_version("3.10.0", "3.2.9"))
        self.assertFalse(updater.is_newer_version("3.2.3", "3.2.3"))
        self.assertFalse(updater.is_newer_version("3.2.1", "3.2.3"))
        self.assertFalse(updater.is_newer_version("3.2.4", "0.0.0-dev"))

    def test_parse_update_manifest_validation(self):
        info = updater.parse_update_manifest(_manifest_bytes("3.2.1", "3.2.3", "- win note"), platform="windows")
        self.assertEqual(info.version, "3.2.1")
        self.assertEqual(info.tag, "v3.2.1")
        self.assertEqual(info.latest_tag, "v3.2.3")
        self.assertEqual(info.notes, "- win note")

        bad_url = json.dumps({
            "windows": {"version": "3.2.5", "tag": "v3.2.5", "url": "https://evil.example/x"}
        })
        with self.assertRaises(ValueError):
            updater.parse_update_manifest(bad_url, platform="windows")

    def test_should_auto_check(self):
        self.assertFalse(updater.should_auto_check({"auto_check_updates": False, "last_update_check_ts": 0}, now=1000))
        self.assertTrue(updater.should_auto_check({"auto_check_updates": True, "last_update_check_ts": 0}, now=1000))
        self.assertFalse(updater.should_auto_check({"auto_check_updates": True, "last_update_check_ts": 1000}, now=1000 + 3600))
        self.assertTrue(
            updater.should_auto_check(
                {"auto_check_updates": True, "last_update_check_ts": 1000},
                now=1000 + updater.AUTO_CHECK_INTERVAL_SECONDS,
            )
        )

    def test_evaluate_update(self):
        info = updater.parse_update_manifest(_manifest_bytes("3.2.4", "3.2.4"), platform="windows")
        self.assertEqual(updater.evaluate_update(info, "3.2.3", "", manual=False), "update_available")
        self.assertEqual(updater.evaluate_update(info, "3.2.4", "", manual=False), "up_to_date")
        self.assertEqual(updater.evaluate_update(info, "3.2.5", "", manual=False), "up_to_date")
        self.assertEqual(updater.evaluate_update(info, "3.2.3", "3.2.4", manual=False), "skipped")
        self.assertEqual(updater.evaluate_update(info, "3.2.3", "3.2.4", manual=True), "update_available")
        self.assertEqual(updater.evaluate_update(info, "0.0.0-dev", "", manual=False), "up_to_date")
        self.assertEqual(updater.evaluate_update(info, "0.0.0-dev", "", manual=True), "dev_build")

    def test_fetch_update_manifest_with_mock_opener(self):
        seen_headers = {}

        def fake_opener(req, timeout=0):
            seen_headers["ua"] = req.get_header("User-agent")
            seen_headers["timeout"] = timeout
            return _FakeResponse(_manifest_bytes("3.2.9", "3.2.9", "- note"))

        info = updater.fetch_update_manifest(opener=fake_opener, timeout=5)
        self.assertEqual(info.version, "3.2.9")
        self.assertEqual(seen_headers["timeout"], 5)
        self.assertTrue((seen_headers["ua"] or "").startswith("MimonitorToolbox/"))


class TestUpdaterWindowIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._qapp = QApplication.instance() or QApplication([])

    def _make_window(self, app_version="0.0.0-dev"):
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        settings_path = os.path.join(tmp_dir.name, "settings.json")
        settings = {"auto_check_updates": True, "last_update_check_ts": 0, "skipped_update_version": ""}
        with patch("mimonitor_toolbox.core.get_settings_path", return_value=settings_path), \
             patch("mimonitor_toolbox.main_window.load_settings", side_effect=lambda: dict(settings)), \
             patch("mimonitor_toolbox.pages.load_settings", side_effect=lambda: dict(settings)), \
             patch("mimonitor_toolbox.main_window.get_app_version", return_value=app_version), \
             patch("mimonitor_toolbox.pages.get_app_version", return_value=app_version), \
             patch.object(App, "register_global_hotkeys"), \
             patch.object(App, "setup_tray"), \
             patch.object(App, "_auto_connect_on_startup"), \
             patch.object(App, "_maybe_auto_check_updates"), \
             patch("mimonitor_toolbox.main_window.QTimer.singleShot"):
            win = App()
        return win, settings, settings_path

    def _close_window(self, win):
        win._cleanup_done = True
        try:
            qconfig.themeChangedFinished.disconnect(win._refresh_theme_sensitive_widgets)
        except Exception:
            pass
        try:
            style_hints = getattr(win, "_style_hints_ref", None)
            if style_hints is not None and hasattr(style_hints, "colorSchemeChanged"):
                style_hints.colorSchemeChanged.disconnect(win._on_system_theme_event)
        except Exception:
            pass
        for name in (
            "adb_keepalive_timer",
            "adb_server_monitor_timer",
            "hdr_memory_timer",
            "_hdr_mode_follow_timer",
            "_hdr_preset_slot_timer",
            "_auto_task_timer",
            "_preset_sync_timer",
            "_daemon_watch_debounce_timer",
        ):
            timer = getattr(win, name, None)
            if timer is not None:
                timer.stop()
        for timer in getattr(win, "_slider_debounce_timers", {}).values():
            timer.stop()
        win.hide()
        win.deleteLater()
        self._qapp.processEvents()

    def test_update_home_button_title_tray_skip_and_dismiss(self):
        win, store, settings_path = self._make_window(app_version="3.2.1")
        try:
            def save_settings(patch_dict):
                store.update(patch_dict)
                return dict(store)

            self.assertEqual(win.windowTitle(), "红米 G Pro 27U Toolbox v3.2.1")
            self.assertTrue(win.btn_home_update.isHidden())

            info = updater.parse_update_manifest(_manifest_bytes("3.2.4", "3.2.4", "- new feature"))
            with patch("mimonitor_toolbox.core.get_settings_path", return_value=settings_path), \
                 patch("mimonitor_toolbox.main_window.load_settings", side_effect=lambda: dict(store)), \
                 patch("mimonitor_toolbox.main_window.update_settings", side_effect=save_settings), \
                 patch("mimonitor_toolbox.main_window.get_app_version", return_value="3.2.1"), \
                 patch("mimonitor_toolbox.main_window.QTimer.singleShot"), \
                 patch.object(win, "_refresh_pages"), \
                 patch("mimonitor_toolbox.main_window.QDesktopServices.openUrl") as open_url:
                win.adb.ip = "192.168.5.205"
                win._on_status("已连接: 192.168.5.205")
                self.assertEqual(win.windowTitle(), "红米 G Pro 27U Toolbox v3.2.1 - 已连接 (192.168.5.205)")

                win._on_update_check_finished(False, info, "")
                self.assertFalse(win.btn_home_update.isHidden())
                self.assertEqual(win.btn_home_update.text(), "发现新版本 v3.2.4")
                self.assertGreater(store["last_update_check_ts"], 0)

                win.btn_home_update.click()
                open_url.assert_called_once_with(QUrl(updater.RELEASES_PAGE_URL))

                menu = win.build_tray_menu()
                texts = [a.text() for a in menu.actions()]
                self.assertIn("发现新版本 v3.2.4", texts)
                menu.deleteLater()

                win.dismiss_update_banner()
                self.assertTrue(win.btn_home_update.isHidden())
                menu2 = win.build_tray_menu()
                texts2 = [a.text() for a in menu2.actions()]
                self.assertNotIn("发现新版本 v3.2.4", texts2)
                menu2.deleteLater()

                # Skipping persists the version
                win._available_update = info
                win.skip_available_update()
                self.assertEqual(store["skipped_update_version"], "3.2.4")
                self.assertIsNone(win._available_update)

                # Manual network failure shows status text cleanly
                win._on_update_check_finished(True, None, "timeout")
                self.assertIn("检查更新失败", win.update_status_label.text())
        finally:
            self._close_window(win)


if __name__ == "__main__":
    unittest.main()
