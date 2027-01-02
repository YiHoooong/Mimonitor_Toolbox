"""程序联动 UI 的离屏测试；不创建真实桌面链接，不枚举/启动真实游戏。"""

from copy import deepcopy
import os
import subprocess
import unittest
from unittest import mock

import _isolation  # noqa: F401  先隔离配置与 LOCALAPPDATA

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PyQt6.QtCore import QEvent, QObject, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPalette, QPixmap
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget

from mimonitor_toolbox import pages, program320_ui as ui


_qt_application = QApplication.instance() or QApplication([])
_ID_A = "a" * 32
_ID_B = "b" * 32


def _rule(rule_id=_ID_A, **kwargs):
    result = {
        "id": rule_id, "exe": "Overwatch.exe", "path": "", "allow_name_fallback": True,
        "enter_ms": 0, "exit_ms": 6000, "enter_popup": True, "exit_popup": True,
        "launch_target": "battlenet://Pro",
    }
    result.update(kwargs)
    return result


class _Controller(QObject):
    status_changed = pyqtSignal(str, bool, bool)

    def __init__(self, config=None):
        super().__init__()
        self.config = {
            "enabled": False, "paused": False, "poll_ms": 300, "exit_ms": 6000,
            "force_restore": False, "serialno": "SERIAL-A", "model": "MiTV-MFFU1", "source": "29",
            "selected_id": _ID_A, "rules": [_rule()],
        }
        self.config.update(deepcopy(config or {}))
        self.calls = []

    def configure(self, config):
        self.calls.append(("configure", deepcopy(config)))
        self.config = deepcopy(config)

    def pair(self):
        self.calls.append(("pair",))

    def toggle_pause(self):
        self.calls.append(("toggle_pause",))
        self.config["paused"] = not self.config["paused"]

    def resolve(self, restore):
        self.calls.append(("resolve", restore))

    def fix(self, save):
        self.calls.append(("fix", save))

    def run_pre_switch_launch(self, rule_id):
        self.calls.append(("run_pre_switch_launch", rule_id))


class _PageHost(pages.PagesMixin, QWidget):
    """只构造页面；不构造 App，因而没有托盘/热键/ADB/自动连接。"""

    def _noop(self, *_args, **_kwargs):
        return False

    _open_adb_cmd = _noop
    _open_shell = _noop
    _install_apk = _noop
    _toggle_autostart = _noop
    _toggle_hotkey_countdown = _noop
    _toggle_freesync_mode_memory = _noop
    _crosshair_game_mode_only_enabled = _noop
    _toggle_crosshair_game_mode_only = _noop
    _update_crosshair_mode_status_label = _noop
    _toggle_show_volume_osd = _noop
    _toggle_4k_ui = _noop
    _check_guardian_status = _noop
    _deploy_guardian = _noop
    _start_guardian = _noop


class _WidgetTests(unittest.TestCase):
    def setUp(self):
        self.widgets = []
        self.settings_patch = mock.patch.object(ui, "load_settings", return_value={})
        self.settings_patch.start()
        self.addCleanup(self.settings_patch.stop)
        processes_patch = mock.patch.object(ui.win_processes, "list_programs", return_value=[])
        self.enumerate_programs = processes_patch.start()
        self.addCleanup(processes_patch.stop)
        # 即便某条测试意外触发快捷方式分支，也不能真的调用 PowerShell。
        self.spawn_patch = mock.patch.object(ui.subprocess, "run")
        self.spawn = self.spawn_patch.start()
        self.addCleanup(self.spawn_patch.stop)

    def keep(self, widget):
        self.widgets.append(widget)
        return widget

    def tearDown(self):
        for widget in reversed(self.widgets):
            widget.hide()
            widget.deleteLater()
        _qt_application.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        _qt_application.processEvents()

    def card(self, config=None):
        controller = _Controller(config)
        card = self.keep(ui.Program320Card())
        card.bind(controller)
        return card, controller

    def launch(self, config=None):
        controller = _Controller(config)
        dialog = self.keep(ui.LaunchShortcutDialog(controller))
        dialog.game_combo.setCurrentIndex(0)
        return dialog, controller

    def generate(self, dialog):
        with mock.patch.object(ui.QFileDialog, 'getSaveFileName', return_value=(r'C:\Tests\game.lnk', '')), \
                mock.patch.object(ui, 'create_game_shortcut') as create:
            dialog.shortcut_button.click()
        create.assert_called_once()


class LaunchTargetTests(unittest.TestCase):
    def test_only_local_links_and_official_game_urls_are_accepted(self):
        for value in (
            "", r"C:\Games\Overwatch.lnk", r"D:\Game links\O'Brien & game.lnk",
            "C:/Games/守望先锋.LNK", "steam://rungameid/2357570", "battlenet://Pro",
            "battlenet://game/launch?product=ow&region=cn",
        ):
            with self.subTest(value=value):
                self.assertEqual(ui.validate_launch_target(value), value)

    def test_final_validation_uses_shared_core_policy(self):
        with mock.patch.object(ui._program320_core, "valid_target", return_value=False) as validate:
            with self.assertRaises(ValueError):
                ui.validate_launch_target("battlenet://Pro")
        validate.assert_called_once_with("battlenet://Pro")

    def test_arbitrary_commands_urls_unc_and_relative_targets_are_rejected(self):
        for value in (
            r"game.lnk", r"C:game.lnk", r"\game.lnk", r"\\server\share\game.lnk",
            r"\\?\C:\game.lnk", '"C:\\Games\\game.lnk"',
            "https://example.com/game", "file:///C:/game.lnk", "shell:startup",
            "steam://rungameid/1 --bad", "steam://rungameid/not-a-number",
            "battlenet://", "battlenet://Pro\nwhoami", "battlenet://Pro something", "\n", None,
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    ui.validate_launch_target(value)

    def test_absolute_exe_is_a_valid_direct_launch_target(self):
        self.assertEqual(ui.validate_launch_target(r'C:\Games\Overwatch.exe'),
                         r'C:\Games\Overwatch.exe')


class ShortcutTests(unittest.TestCase):
    def test_fixed_script_gets_all_values_only_through_environment(self):
        destination = r"C:\Tests\O'Brien & 320Hz.lnk"
        target = r"D:\Games\O'Brien & $(whoami).lnk"
        executable = r"C:\Tool box\MonitorToolbox.exe"
        with mock.patch.object(ui.sys, "platform", "win32"), mock.patch.object(ui.subprocess, "run") as run:
            result = ui.create_game_shortcut(destination, _rule(launch_target=target), executable=executable)
        self.assertEqual(result, destination)
        command = run.call_args.args[0]
        self.assertEqual(command[-1], ui._SHORTCUT_SCRIPT)
        self.assertNotIn(destination, command[-1])
        self.assertNotIn(target, command[-1])
        self.assertNotIn(executable, command[-1])
        self.assertNotIn("-ExecutionPolicy", command)
        options = run.call_args.kwargs
        self.assertNotIn("shell", options)
        self.assertTrue(options["check"])
        self.assertEqual(options["env"]["MIMONITOR320_LINK"], destination)
        self.assertEqual(options["env"]["MIMONITOR320_EXE"], executable)
        self.assertEqual(options["env"]["MIMONITOR320_ICON"], target)
        self.assertEqual(options["env"]["MIMONITOR320_ARGS"], f"--minimized --play320 {_ID_A}")
        self.assertNotIn("--launch-target", options["env"]["MIMONITOR320_ARGS"])
        self.assertEqual(options["timeout"], 15)

    def test_source_launch_uses_pythonw_and_quoted_script_argument(self):
        with mock.patch.object(ui.sys, "platform", "win32"), \
                mock.patch.object(ui.sys, "executable", r"C:\Python\python.exe"), \
                mock.patch.object(ui.os.path, "isfile", return_value=True), \
                mock.patch.object(ui.subprocess, "run") as run:
            ui.create_game_shortcut(r"C:\Tests\game.lnk", _rule(), executable=r"C:\Tool box\monitor_controller.py")
        env = run.call_args.kwargs["env"]
        self.assertTrue(env["MIMONITOR320_EXE"].endswith("pythonw.exe"))
        self.assertEqual(env["MIMONITOR320_ARGS"], f'"C:\\Tool box\\monitor_controller.py" --minimized --play320 {_ID_A}')

    def test_invalid_shortcut_or_rule_never_spawns(self):
        with mock.patch.object(ui.sys, "platform", "win32"), mock.patch.object(ui.subprocess, "run") as run:
            for destination, rule in (
                ("game.lnk", _rule()), (r"\\server\game.lnk", _rule()),
                (r"C:\Tests\game.exe", _rule()), (r"C:\Tests\game.lnk", _rule(rule_id="abc;whoami")),
                (r"C:\Tests\game.lnk", _rule(launch_target="cmd.exe /c whoami")),
            ):
                with self.subTest(destination=destination, rule=rule), self.assertRaises(ValueError):
                    ui.create_game_shortcut(destination, rule, executable=r"C:\Toolbox\MonitorToolbox.exe")
            run.assert_not_called()

    def test_shortcut_without_launch_target_uses_exe_icon(self):
        exe = r"C:\Games\Game\game.exe"
        with mock.patch.object(ui.sys, "platform", "win32"), mock.patch.object(ui.subprocess, "run") as run:
            ui.create_game_shortcut(r"C:\Tests\game.lnk", _rule(launch_target="", exe_path=exe),
                                    executable=r"C:\Toolbox\MonitorToolbox.exe")
        env = run.call_args.kwargs["env"]
        self.assertEqual(env["MIMONITOR320_ICON"], exe)
        self.assertEqual(env["MIMONITOR320_ARGS"], f"--minimized --play320 {_ID_A}")

    def test_non_windows_rejected_without_spawn(self):
        with mock.patch.object(ui.sys, "platform", "linux"), mock.patch.object(ui.subprocess, "run") as run:
            with self.assertRaises(OSError):
                ui.create_game_shortcut(r"C:\Tests\game.lnk", _rule())
            run.assert_not_called()

    def test_never_overwrites_the_official_link_it_will_launch(self):
        with mock.patch.object(ui.sys, "platform", "win32"), mock.patch.object(ui.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "不能覆盖"):
                ui.create_game_shortcut(
                    r"C:\Games\official.lnk", _rule(launch_target="c:/Games/OFFICIAL.lnk"),
                    executable=r"C:\Toolbox\MonitorToolbox.exe")
            run.assert_not_called()


class RuleDialogTests(_WidgetTests):
    def test_new_rule_defaults_to_filename_matching_and_both_popups(self):
        dialog = self.keep(ui.ProgramRuleDialog({"exe": "Overwatch.exe"}))
        rule = dialog.rule()
        self.assertRegex(rule["id"], r"^[0-9a-f]{32}$")
        self.assertEqual(rule["id"], dialog.rule()["id"])
        self.assertEqual(rule["path"], "")
        self.assertTrue(rule["allow_name_fallback"])
        self.assertEqual(rule["enter_ms"], 0)
        self.assertEqual(rule["exit_ms"], 6000)
        self.assertTrue(rule["enter_popup"])
        self.assertTrue(rule["exit_popup"])
        self.assertTrue(dialog.exe_edit.isReadOnly())
        self.assertTrue(dialog.name_match_radio.isChecked())
        self.assertFalse(dialog.path_match_radio.isChecked())
        self.assertFalse(dialog.path_edit.isEnabled())
        self.assertTrue(dialog.fallback_check.isHidden())
        self.assertEqual(dialog.enter_spin.cleanText(), "0")
        self.assertEqual(dialog.exit_spin.cleanText(), "6")

    def test_edit_retains_id_and_explicit_full_path_settings(self):
        original = _rule(path=r"C:\Games\Overwatch.exe", allow_name_fallback=False,
                         enter_ms=501, exit_ms=6251, enter_popup=False)
        dialog = self.keep(ui.ProgramRuleDialog(original))
        self.assertEqual(dialog.rule(), original)
        self.assertTrue(dialog.path_match_radio.isChecked())
        self.assertFalse(dialog.name_match_radio.isChecked())
        self.assertFalse(dialog.fallback_check.isHidden())
        self.assertEqual(dialog.enter_spin.value(), 0.501)
        self.assertEqual(dialog.exit_spin.value(), 6.251)
        dialog.enter_spin.setValue(10.1)
        dialog.exit_spin.setValue(61)
        updated = dialog.rule()
        self.assertEqual(updated["id"], _ID_A)
        self.assertEqual(updated["enter_ms"], 10000)
        self.assertEqual(updated["exit_ms"], 60000)
        self.assertEqual(original["enter_ms"], 501)

    def test_decimal_seconds_hide_trailing_zeros_without_losing_millisecond_precision(self):
        dialog = self.keep(ui.ProgramRuleDialog(_rule(enter_ms=1250, exit_ms=6205)))
        self.assertEqual(dialog.enter_spin.cleanText(), f"1{dialog.enter_spin.locale().decimalPoint()}25")
        self.assertEqual(dialog.exit_spin.cleanText(), f"6{dialog.exit_spin.locale().decimalPoint()}205")
        self.assertEqual(dialog.rule()["exit_ms"], 6205)

    def test_path_lock_must_match_exe_and_requires_local_absolute_path(self):
        dialog = self.keep(ui.ProgramRuleDialog({"exe": "Overwatch.exe"}))
        dialog.path_match_radio.setChecked(True)
        for path in ("", r"Games\Overwatch.exe", r"C:\Games\Other.exe", r"\\server\Overwatch.exe"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                dialog.path_edit.setText(path)
                dialog.rule()
        dialog.path_edit.setText(r"C:\Games\overwatch.EXE")
        self.assertEqual(dialog.rule()["path"], r"C:\Games\overwatch.EXE")

    def test_clearing_lock_removes_path_instead_of_keeping_hidden_restriction(self):
        dialog = self.keep(ui.ProgramRuleDialog(_rule(path=r"C:\Games\Overwatch.exe")))
        dialog.name_match_radio.setChecked(True)
        self.assertFalse(dialog.path_match_radio.isChecked())
        self.assertTrue(dialog.fallback_check.isHidden())
        self.assertEqual(dialog.rule()["path"], "")

    def test_replacing_the_exe_updates_the_path_used_for_direct_launch(self):
        old_exe = r'C:\Games\Overwatch.exe'
        new_exe = r'D:\Games\New.exe'
        for locked in (False, True):
            with self.subTest(locked=locked):
                rule = _rule(path=old_exe if locked else '', exe_path=old_exe, launch_target='')
                dialog = self.keep(ui.ProgramRuleDialog(rule))
                with mock.patch.object(ui.QFileDialog, 'getOpenFileName', return_value=(new_exe, '')):
                    dialog.browse_exe_button.click()
                updated = dialog.rule()
                self.assertEqual(updated['id'], _ID_A)
                self.assertEqual(updated['exe'], 'New.exe')
                self.assertEqual(updated['exe_path'], new_exe)
                self.assertEqual(updated['path'], new_exe if locked else '')

    def test_launcher_is_warning_not_a_ban(self):
        dialog = self.keep(ui.ProgramRuleDialog({"exe": "steam.exe"}))
        self.assertFalse(dialog.launcher_hint.isHidden())
        self.assertEqual(dialog.rule()["exe"], "steam.exe")
        with mock.patch.object(ui.QFileDialog, 'getOpenFileName', return_value=(r'C:\Games\Overwatch.exe', '')):
            dialog.browse_exe_button.click()
        self.assertTrue(dialog.launcher_hint.isHidden())

    def test_exe_is_filename_not_a_command(self):
        for exe in ("", ".exe", "game", r"C:\Games\game.exe", "game.exe --arg", "a\ngame.exe"):
            dialog = self.keep(ui.ProgramRuleDialog({"exe": exe}))
            with self.subTest(exe=exe), self.assertRaises(ValueError):
                dialog.rule()

    def test_target_only_edited_in_preswitch_section(self):
        dialog = self.keep(ui.ProgramRuleDialog({"exe": "Overwatch.exe"}))
        self.assertFalse(hasattr(dialog, 'launch_edit'))
        dialog, controller = self.launch()
        dialog.launch_edit.setText('https://example.com/game')
        dialog._shortcut()
        self.assertIn('.lnk', dialog.feedback_label.text())
        self.assertEqual(controller.calls, [])
        self.spawn.assert_not_called()


class DialogThemeTests(_WidgetTests):
    def test_dialog_background_follows_fluent_theme_when_window_palette_differs(self):
        for dialog_class in (ui.RunningProgramDialog, ui.ProgramRuleDialog):
            for dark in (False, True):
                with self.subTest(dialog=dialog_class.__name__, dark=dark), \
                        mock.patch.object(ui, 'isDarkTheme', return_value=dark):
                    dialog = self.keep(dialog_class())
                    palette = dialog.palette()
                    palette.setColor(QPalette.ColorRole.Window, QColor('#f9f9f9' if dark else '#202020'))
                    dialog.setPalette(palette)
                    image = QPixmap(dialog.size())
                    dialog.render(image)
                    expected = '#202020' if dark else '#f9f9f9'
                    self.assertEqual(image.toImage().pixelColor(2, 2).name(), expected)


class RunningProgramDialogTests(_WidgetTests):
    def _dialog(self, programs=None, error=None):
        enum = self.enumerate_programs
        enum.return_value = programs or []
        enum.side_effect = error
        return self.keep(ui.RunningProgramDialog()), enum

    def test_lists_exe_window_title_path_and_pid_with_search(self):
        dialog, enum = self._dialog([
            {"pid": 9, "exe": "game.exe", "path": r"C:\Games\game.exe", "title": "My Game"},
            {"pid": 4, "exe": "helper.exe", "path": "", "title": ""},
        ])
        enum.assert_called_once_with()
        self.assertEqual(dialog.table.rowCount(), 2)
        self.assertEqual(dialog.table.item(0, 1).text(), "My Game")
        self.assertEqual(dialog.table.item(0, 3).text(), "9")
        dialog.search_edit.setText("helper")
        self.assertEqual(dialog.table.rowCount(), 1)
        self.assertEqual(dialog.selected_program()["exe"], "helper.exe")
        self.assertTrue(dialog.add_button.isEnabled())
        self.assertIn("路径不可读", dialog.table.item(0, 2).text())
        dialog.search_edit.setText("not running")
        self.assertEqual(dialog.table.rowCount(), 0)
        self.assertIsNone(dialog.selected_program())
        self.assertFalse(dialog.add_button.isEnabled())

    def test_refresh_updates_filtered_results_and_keeps_selected_pid(self):
        first = dict(pid=10, exe='game.exe', title='A', path='')
        second = dict(first, pid=20)
        dialog, enum = self._dialog([first])
        dialog.search_edit.setText('game')
        enum.return_value = [second, first]
        dialog.refresh_button.click()
        self.assertEqual(dialog.table.rowCount(), 2)
        self.assertEqual(dialog.selected_program()['pid'], 10)
        self.assertIn('2 / 2', dialog.result_count.text())
        enum.return_value = []
        dialog.refresh_button.click()
        self.assertIsNone(dialog.selected_program())
        self.assertEqual(dialog.table.rowCount(), 0)
        self.assertFalse(dialog.add_button.isEnabled())

    def test_f5_refreshes_while_search_has_focus(self):
        dialog, enum = self._dialog()
        dialog.show()
        dialog.search_edit.setFocus()
        _qt_application.processEvents()
        enum.return_value = [dict(pid=1, exe='Game.exe')]
        QTest.keyClick(dialog.search_edit, Qt.Key.Key_F5)
        self.assertEqual(enum.call_count, 2)
        self.assertEqual(dialog.selected_program()['exe'], 'Game.exe')

    def test_next_and_double_click_confirm_the_selected_process(self):
        program = dict(pid=1, exe='Game.exe', path=r'C:\Games\Game.exe')
        for use_next in (True, False):
            with self.subTest(use_next=use_next):
                dialog, _ = self._dialog([program])
                if use_next:
                    dialog.add_button.click()
                else:
                    dialog.table.itemDoubleClicked.emit(dialog.table.item(0, 0))
                self.assertEqual(dialog.result(), ui.QDialog.DialogCode.Accepted)
                self.assertEqual(dialog.chosen_program, program)

    def test_cancelling_file_picker_keeps_search_and_selection(self):
        dialog, _ = self._dialog([dict(pid=1, exe='Game.exe')])
        dialog.search_edit.setText('game')
        with mock.patch.object(ui.QFileDialog, 'getOpenFileName', return_value=('', '')):
            dialog.add_file_button.click()
        self.assertIsNone(dialog.chosen_program)
        self.assertEqual(dialog.selected_program()['exe'], 'Game.exe')
        self.assertEqual(dialog.search_edit.text(), 'game')

    def test_exe_drop_confirms_a_file_independently_of_process_selection(self):
        with mock.patch.object(ui, 'install_exe_drop') as install:
            dialog, _ = self._dialog()
        owner, callback = install.call_args.args
        self.assertIs(owner, dialog)
        callback(r'C:\Games\Game.EXE')
        self.assertEqual(dialog.result(), ui.QDialog.DialogCode.Accepted)
        self.assertEqual(dialog.chosen_program, {'exe': 'Game.EXE', 'path': r'C:\Games\Game.EXE'})

    def test_long_caption_and_path_fit_at_minimum_width(self):
        from PyQt6.QtWidgets import QApplication
        dialog, _ = self._dialog([dict(pid=1000, exe='game.exe', title='a'*800, path='b'*1200)])
        dialog.resize(660, 400)
        dialog.show()
        QApplication.processEvents()
        self.assertEqual(dialog.table.horizontalScrollBar().maximum(), 0)
        self.assertGreaterEqual(dialog.table.columnWidth(2), 100)
        self.assertEqual(dialog.table.item(0, 2).toolTip(), 'b'*1200)

    def test_failed_enumeration_is_explicit_and_retryable(self):
        dialog, enum = self._dialog(error=OSError("snapshot unavailable"))
        self.assertIn("无法读取", dialog.hint.text())
        self.assertIn("snapshot unavailable", dialog.hint.text())
        self.assertEqual(dialog.table.rowCount(), 0)
        self.assertFalse(dialog.add_button.isEnabled())
        enum.side_effect = None
        enum.return_value = [{"pid": 7, "exe": "game.exe", "path": "", "title": "Game"}]
        dialog.refresh_button.click()
        self.assertEqual(dialog.table.rowCount(), 1)
        self.assertTrue(dialog.add_button.isEnabled())


class CardTests(_WidgetTests):
    def test_construct_before_controller_and_bind_enables_actions(self):
        card = self.keep(ui.Program320Card())
        self.assertFalse(card.save_button.isEnabled())
        self.assertFalse(card.pair_button.isEnabled())
        self.assertTrue(card.pending_bar.isHidden())
        self.assertTrue(card.fix_bar.isHidden())
        controller = _Controller()
        card.bind(controller)
        self.assertTrue(card.save_button.isEnabled())
        self.assertTrue(card.add_button.isEnabled())
        self.assertEqual(card.poll_spin.value(), 300)
        self.assertFalse(hasattr(card, 'exit_spin'))
        self.assertIn("SERIAL-A", card.binding_label.text())
        self.assertIn("DP (29)", card.binding_label.text())
        self.assertEqual(controller.calls, [])

    def test_refresh_rereads_config_without_saving(self):
        card, controller = self.card()
        controller.config.update({"poll_ms": 150, "source": "30", "paused": True})
        card.refresh()
        self.assertEqual(card.poll_spin.value(), 150)
        self.assertIn("USB-C (30)", card.binding_label.text())
        self.assertEqual(card.pause_button.text(), "继续联动")
        self.assertEqual(controller.calls, [])

    def test_legacy_rule_inherits_exit_delay_while_explicit_delay_is_kept(self):
        legacy = _rule()
        for name in ('exit_ms', 'enter_popup', 'exit_popup'):
            del legacy[name]
        card, controller = self.card({'exit_ms': 9251, 'rules': [legacy, _rule(_ID_B, exit_ms=0)]})
        self.assertEqual(card.rules_table.item(0, 3).text(), '9.251 秒')
        self.assertEqual(card.rules_table.item(0, 4).text(), '全部')
        self.assertEqual(card.rules_table.item(1, 3).text(), '0 秒')
        self.assertNotIn('exit_ms', controller.config['rules'][0])
        self.assertTrue(card.save())
        self.assertEqual([rule['exit_ms'] for rule in controller.config['rules']], [9251, 0])

    def test_table_shows_matching_delays_and_all_four_popup_settings(self):
        card, _ = self.card({'rules': [
            _rule(_ID_A, path=r'C:\Games\Overwatch.exe', enter_ms=1250, exit_ms=6101),
            _rule(_ID_B, exit_popup=False),
            _rule('c' * 32, enter_popup=False),
            _rule('d' * 32, enter_popup=False, exit_popup=False),
        ]})
        table = card.rules_table
        self.assertEqual([table.horizontalHeaderItem(col).text() for col in range(table.columnCount())],
                         ['程序', '匹配方式', '启动延迟', '退出延迟', '弹窗'])
        self.assertEqual([table.item(0, col).text() for col in range(4)],
                         ['Overwatch.exe', '完整路径', '1.25 秒', '6.101 秒'])
        self.assertEqual(table.item(1, 1).text(), '文件名')
        self.assertEqual([table.item(row, 4).text() for row in range(4)], ['全部', '启动', '退出', '关闭'])

    def test_saving_keeps_latest_binding_paused_and_unowned_config_fields(self):
        card, controller = self.card()
        card.enabled_switch.setChecked(True)
        card.poll_spin.setValue(450)
        card.force_restore_check.setChecked(True)
        # 模拟打开卡片后重新配对；不得把旧绑定写回。
        controller.config.update({"serialno": "SERIAL-B", "model": "New Model", "source": "30", "paused": True, "future": 7})
        card.save_button.click()
        saved = controller.config
        self.assertEqual((saved["serialno"], saved["model"], saved["source"]), ("SERIAL-B", "New Model", "30"))
        self.assertTrue(saved["paused"])
        self.assertTrue(saved["enabled"])
        self.assertTrue(saved["force_restore"])
        self.assertEqual(saved["poll_ms"], 450)
        self.assertEqual(saved["future"], 7)
        self.assertEqual(saved["selected_id"], _ID_A)
        self.assertEqual(saved["rules"], [_rule()])

    def test_status_updates_non_modal_pending_and_fix_actions(self):
        card, controller = self.card()
        controller.status_changed.emit("恢复记录待确认", True, True)
        self.assertEqual(card.status_label.text(), "恢复记录待确认")
        self.assertFalse(card.pending_bar.isHidden())
        self.assertFalse(card.fix_bar.isHidden())
        card.restore_button.click()
        card.keep_button.click()
        card.fix_button.click()
        card.fix_save_check.setChecked(True)
        card.fix_button.click()
        self.assertEqual(controller.calls, [("resolve", True), ("resolve", False), ("fix", False), ("fix", True)])
        controller.status_changed.emit("观察中", False, False)
        self.assertTrue(card.pending_bar.isHidden())
        self.assertTrue(card.fix_bar.isHidden())
        self.spawn.assert_not_called()

    def test_status_keeps_unsaved_draft_while_refreshing_binding_and_pause(self):
        card, controller = self.card()
        card.poll_spin.setValue(500)
        controller.config.update({"serialno": "NEW", "paused": True})
        controller.status_changed.emit("暂停中", False, False)
        self.assertEqual(card.poll_spin.value(), 500)
        self.assertIn("NEW", card.binding_label.text())
        self.assertEqual(card.pause_button.text(), "继续联动")
        self.assertTrue(card._dirty)

    def test_pair_and_pause_delegate_only_to_controller(self):
        card, controller = self.card()
        card.pair_button.click()
        card.pause_button.click()
        self.assertEqual(controller.calls, [("pair",), ("toggle_pause",)])
        self.assertEqual(card.pause_button.text(), "继续联动")
        card.pause_button.click()
        self.assertEqual(controller.calls[-1], ("toggle_pause",))
        self.assertEqual(card.pause_button.text(), "暂停联动")
        self.spawn.assert_not_called()

    def test_rebinding_disconnects_old_signal_and_is_idempotent(self):
        card, controller = self.card()
        card.bind(controller)
        self.assertEqual(controller.receivers(controller.status_changed), 1)
        other = _Controller()
        card.bind(other)
        other.status_changed.emit("new", False, False)
        controller.status_changed.emit("old", True, True)
        self.assertEqual(card.status_label.text(), "new")
        self.assertTrue(card.pending_bar.isHidden())
        card.bind(None)
        self.assertFalse(hasattr(card, 'play_button'))
        self.assertFalse(card.save_button.isEnabled())

    def test_launch_entry_opens_fresh_unselected_dialog_only_for_saved_rules(self):
        card = self.keep(ui.Program320Card())
        entry = self.keep(card.create_launch_card(None))
        self.assertFalse(card.create_shortcut_button.isEnabled())
        self.assertIs(card.create_shortcut_button.parent(), entry)
        controller = _Controller()
        card.bind(controller)
        card._store_rule(_rule(_ID_B, exe='B.exe'))
        self.assertFalse(hasattr(card, 'game_combo'))
        opened = []
        with mock.patch.object(ui.LaunchShortcutDialog, 'exec', new=lambda dialog: opened.append(dialog)):
            card.create_shortcut_button.click()
            card.create_shortcut_button.click()
        self.assertEqual(len(opened), 2)
        for dialog in opened:
            self.assertEqual(dialog.game_combo.count(), 1)
            self.assertEqual(dialog.game_combo.currentIndex(), -1)
            self.assertIsNone(dialog.selected_rule())
            self.assertFalse(dialog.shortcut_button.isEnabled())
        opened[0].game_combo.setCurrentIndex(0)
        self.assertEqual(card.selected_rule()['id'], _ID_B)
        self.assertIsNone(opened[1].selected_rule())
        self.assertFalse(controller.calls)

    def test_long_game_path_elided_without_changing_selection(self):
        path = 'D:\\' + 'Games\\' * 65 + 'Overwatch.exe'
        _, controller = self.card({'rules': [_rule(path=path)]})
        dialog = self.keep(ui.LaunchShortcutDialog(controller))
        dialog.game_combo.setCurrentIndex(0)
        self.assertLess(len(dialog.game_combo.currentText()), len(path))
        self.assertEqual(dialog.game_combo.toolTip(), path)
        self.assertEqual(dialog.selected_rule()['path'], path)

    def test_launch_and_main_save_merge_only_their_own_edits(self):
        card, controller = self.card({'rules': [_rule(), _rule(_ID_B, exe='B.exe')]})
        card._store_rule(_rule(_ID_B, exe='B.exe', exit_ms=1234), 1)
        card.poll_spin.setValue(500)
        dialog = self.keep(ui.LaunchShortcutDialog(controller))
        dialog.game_combo.setCurrentIndex(1)
        dialog.launch_edit.setText('steam://rungameid/2')
        dialog.wait_spin.setValue(56)
        card.rules_table.selectRow(0)
        self.assertEqual(dialog.selected_rule()['id'], _ID_B)
        controller.config.update(paused=True, serialno='NEW')
        expected = deepcopy(controller.config)
        expected['rules'][1]['launch_target'] = 'steam://rungameid/2'
        expected['launch_wait_s'] = 56
        self.generate(dialog)
        self.assertEqual(controller.config, expected)
        self.assertTrue(card._dirty)
        self.assertEqual(card.poll_spin.value(), 500)
        expected['rules'][1]['exit_ms'] = 1234
        expected['poll_ms'] = 500
        self.assertTrue(card.save())
        self.assertEqual(controller.config, expected)

    def test_main_save_keeps_cached_launch_path_unless_user_changed_exe(self):
        for changed in (True, False):
            card, controller = self.card()
            cached = r'C:\Games\Overwatch.exe'
            edited = r'D:\Games\Overwatch.exe'
            if changed:
                card._store_rule(_rule(exe_path=edited), 0)
            controller.config['rules'][0].update(exe_path=cached, launch_target='')
            self.assertTrue(card.save())
            saved = controller.config['rules'][0]
            self.assertEqual(saved['exe_path'], edited if changed else cached)
            self.assertEqual(saved['launch_target'], '')

    def test_deleted_rule_and_official_link_overwrite_do_not_save(self):
        for deleted in (True, False):
            dialog, controller = self.launch()
            if deleted:
                controller.config['rules'].clear()
            else:
                dialog.launch_edit.setText(r'C:\Tests\game.lnk')
            with mock.patch.object(ui.QFileDialog, 'getSaveFileName', return_value=(r'C:\Tests\game.lnk', '')), \
                    mock.patch.object(ui, 'create_game_shortcut') as create:
                dialog._shortcut()
            create.assert_not_called()
            self.assertFalse(controller.calls)

    def test_failed_launch_save_does_not_generate(self):
        dialog, controller = self.launch()
        with mock.patch.object(ui.QFileDialog, 'getSaveFileName', return_value=(r'C:\Tests\game.lnk', '')), \
                mock.patch.object(controller, 'configure', return_value=False), \
                mock.patch.object(ui, 'create_game_shortcut') as create:
            dialog._shortcut()
        self.assertIn('未保存', dialog.feedback_label.text())
        create.assert_not_called()

    def test_changing_mode_or_cancelling_stops_lookup_even_if_mode_changes_back(self):
        for cancel in (True, False):
            dialog, controller = self.launch({'rules': [_rule(launch_target='')]})
            with mock.patch.object(ui.threading, 'Thread'), mock.patch.object(ui.QFileDialog, 'getSaveFileName') as save:
                dialog._shortcut()
                result = dialog._lookup[2]
                if cancel:
                    dialog.cancel_button.click()
                else:
                    dialog.shortcut_radio.click()
                    dialog.direct_radio.click()
                result.set_result(r'C:\Games\Overwatch.exe')
                dialog._poll_lookup()
            self.assertFalse(dialog._lookup_timer.isActive())
            save.assert_not_called()
            self.assertFalse(controller.calls)

    def test_game_picker_keeps_each_target_and_wait_separate_from_exit(self):
        dialog, controller = self.launch({'rules': [_rule(), _rule(_ID_B, exe='Other.exe', launch_target='')]})
        self.assertEqual(dialog.wait_spin.value(), 180)
        dialog.game_combo.setCurrentIndex(1)
        self.assertEqual(dialog.launch_edit.text(), '')
        self.assertTrue(dialog.direct_radio.isChecked())
        dialog.shortcut_radio.click()
        dialog.launch_edit.setText('steam://rungameid/1')
        dialog.game_combo.setCurrentIndex(0)
        self.assertEqual(dialog.launch_edit.text(), 'battlenet://Pro')
        dialog.launch_edit.setText('battlenet://Other')
        dialog.game_combo.setCurrentIndex(1)
        self.assertEqual(dialog.launch_edit.text(), 'steam://rungameid/1')
        dialog.wait_spin.setValue(0)
        self.generate(dialog)
        self.assertEqual(controller.config['rules'][0]['launch_target'], 'battlenet://Pro')
        self.assertEqual(controller.config['rules'][1]['launch_target'], 'steam://rungameid/1')
        self.assertEqual(controller.config['launch_wait_s'], 0)
        self.assertEqual([rule['exit_ms'] for rule in controller.config['rules']], [6000, 6000])

    def test_wait_bar_and_cancel_remain_on_auto_card(self):
        card, controller = self.card()
        controller.cancel_wait = mock.Mock()
        card._on_wait('无限等待')
        self.assertFalse(card.wait_bar.isHidden())
        card.cancel_wait_button.click()
        controller.cancel_wait.assert_called_once_with()
        card._on_wait('')
        self.assertTrue(card.wait_bar.isHidden())

    def test_saving_selected_rule_does_not_launch(self):
        card, controller = self.card({"rules": [_rule(), _rule(_ID_B, exe="Other.exe", launch_target="steam://rungameid/1")]})
        card.rules_table.selectRow(1)
        card.save()
        self.assertEqual(controller.config["selected_id"], _ID_B)
        self.assertEqual(len(controller.calls), 1)
        self.assertEqual(controller.calls[0][0], "configure")
        self.spawn.assert_not_called()

    def test_empty_rules_disable_selection_actions(self):
        card, controller = self.card({"rules": []})
        dialog = self.keep(ui.LaunchShortcutDialog(controller))
        self.assertIn('保存', dialog.exe_path_label.text())
        for button in (card.edit_button, card.delete_button, dialog.shortcut_button, dialog.game_combo):
            self.assertFalse(button.isEnabled())
        self.assertIsNone(card.selected_rule())
        card.save()
        self.assertEqual(controller.config["selected_id"], "")

    def test_no_launch_target_still_allows_shortcut(self):
        card, _ = self.card({"rules": [_rule(launch_target="")]})
        self.assertTrue(card.edit_button.isEnabled())
        self.assertFalse(hasattr(card, 'play_button'))
        dialog, _ = self.launch({'rules': [_rule(launch_target='')]})
        self.assertTrue(dialog.shortcut_button.isEnabled())

    def test_launch_mode_preserves_draft_until_direct_is_saved(self):
        dialog, controller = self.launch({'rules': [_rule(exe_path=r'C:\Games\Overwatch.exe')]})
        self.assertTrue(dialog.shortcut_radio.isChecked())
        self.assertFalse(dialog.launch_edit.isHidden())
        dialog.direct_radio.click()
        self.assertTrue(dialog.launch_edit.isHidden())
        self.assertTrue(dialog.browse_target_button.isHidden())
        dialog.shortcut_radio.click()
        self.assertEqual(dialog.launch_edit.text(), 'battlenet://Pro')
        dialog.direct_radio.click()
        self.generate(dialog)
        self.assertEqual(controller.config['rules'][0]['launch_target'], '')

    def test_empty_shortcut_does_not_fall_back_to_direct(self):
        dialog, controller = self.launch({'rules': [_rule(launch_target=''), _rule(_ID_B, exe='B.exe')]})
        self.assertTrue(dialog.launch_edit.isHidden())
        dialog.shortcut_radio.click()
        with mock.patch.object(ui.win_processes, 'find_exe_location') as locate:
            dialog._shortcut()
            locate.assert_not_called()
        self.assertIn('请选择快捷方式', dialog.feedback_label.text())
        dialog.game_combo.setCurrentIndex(1)
        self.assertFalse(controller.calls)
        dialog.game_combo.setCurrentIndex(0)
        self.assertTrue(dialog.shortcut_radio.isChecked())
        self.assertFalse(dialog.launch_edit.isHidden())

    def test_browse_uses_shared_launch_picker_and_feedback_matches(self):
        dialog, _ = self.launch({'rules': [_rule(launch_target='', exe_path=r'C:\Games\game.exe')]})
        dialog.shortcut_radio.click()
        target = r'C:\Games\official.lnk'
        self.assertIsInstance(dialog.launch_edit, ui.LaunchTargetEdit)
        self.assertEqual(dialog.launch_edit.placeholderText(), '选择或拖入游戏快捷方式…')
        with mock.patch.object(ui, 'pick_launch_target', side_effect=[target, '']) as pick, \
                mock.patch.object(ui.QFileDialog, 'getSaveFileName', return_value=(r'C:\Tests\game.lnk', '')), \
                mock.patch.object(ui, 'create_game_shortcut'):
            dialog.browse_target_button.click()
            dialog.browse_target_button.click()
            self.assertEqual(dialog.launch_edit.text(), target)
            self.assertEqual(pick.call_args_list, [mock.call(dialog), mock.call(dialog)])
            dialog._shortcut()
        self.assertIn(target, dialog.feedback_label.text())

    def test_clearing_launch_edit_keeps_shortcut_mode_until_a_target_is_chosen(self):
        dialog, controller = self.launch()
        dialog.launch_edit.clear()
        self.assertTrue(dialog.shortcut_radio.isChecked())
        dialog._shortcut()
        self.assertFalse(controller.calls)

    def test_status_update_repaints_without_overwriting_unsaved_controls(self):
        card, controller = self.card()
        with mock.patch.object(card, 'refresh') as refresh:
            controller.status_changed.emit('已连接，等待游戏启动', False, False)
            refresh.assert_not_called()
        self.assertEqual(card.status_label.text(), '已连接，等待游戏启动')
        card.poll_spin.setValue(500)
        card.force_restore_check.setChecked(True)
        controller.status_changed.emit('正在检测游戏', True, False)
        self.assertEqual(card.status_label.text(), '正在检测游戏')
        self.assertEqual(card.poll_spin.value(), 500)
        self.assertTrue(card.force_restore_check.isChecked())
        self.assertFalse(card.pending_bar.isHidden())

    def test_add_edit_delete_keep_uuid_selection_and_dont_mutate_controller_until_save(self):
        card, controller = self.card()
        added = _rule(_ID_B, exe="Other.exe")
        card._store_rule(added)
        self.assertEqual(card.selected_rule()["id"], _ID_B)
        self.assertEqual(controller.config["rules"], [_rule()])
        added["exe"] = "mutated.exe"
        self.assertEqual(card.selected_rule()["exe"], "Other.exe")
        card._store_rule(_rule(_ID_B, exe="Renamed.exe"), 1)
        card.save()
        self.assertEqual(controller.config["rules"][1]["id"], _ID_B)
        self.assertEqual(controller.config["rules"][1]["exe"], "Renamed.exe")
        card.delete_button.click()
        self.assertEqual(card.rules_table.rowCount(), 1)
        card.save()
        self.assertEqual(controller.config["selected_id"], _ID_A)

    def test_double_click_edits_selected_rule_and_saves_milliseconds_for_each_delay(self):
        card, controller = self.card({'rules': [_rule(), _rule(_ID_B, exe='Other.exe')]})

        def edit(dialog):
            self.assertEqual(dialog.exe_edit.text(), 'Other.exe')
            dialog.enter_spin.setValue(1.257)
            dialog.exit_spin.setValue(9.05)
            dialog.exit_popup_check.setChecked(False)
            dialog.save_button.click()
            return dialog.result()

        card.rules_table.selectRow(1)
        with mock.patch.object(ui.ProgramRuleDialog, 'exec', new=edit):
            card.rules_table.itemDoubleClicked.emit(card.rules_table.item(1, 3))
        self.assertEqual(card.rules_table.item(1, 4).text(), '启动')
        self.assertFalse(controller.calls)
        self.assertTrue(card.save())
        self.assertEqual(controller.config['rules'], [
            _rule(), _rule(_ID_B, exe='Other.exe', enter_ms=1257, exit_ms=9050, exit_popup=False),
        ])

    def test_add_file_from_running_selector_opens_editor_with_filename_defaults(self):
        card, controller = self.card({'exit_ms': 12000})
        path = r'C:\Games\Other.exe'

        def choose(dialog):
            dialog.add_file_button.click()
            return dialog.result()

        def edit(dialog):
            self.assertEqual(dialog.path_edit.text(), path)
            self.assertTrue(dialog.name_match_radio.isChecked())
            dialog.save_button.click()
            return dialog.result()

        with mock.patch.object(ui.QFileDialog, 'getOpenFileName', return_value=(path, '')), \
                mock.patch.object(ui.RunningProgramDialog, 'exec', new=choose), \
                mock.patch.object(ui.ProgramRuleDialog, 'exec', new=edit):
            card.add_button.click()
        self.assertEqual(card.selected_rule()["exe"], "Other.exe")
        self.assertEqual(card.selected_rule()["path"], "")
        self.assertEqual(card.selected_rule()["exe_path"], path)
        self.assertEqual(card.selected_rule()["exit_ms"], 6000)
        self.assertTrue(card.selected_rule()["allow_name_fallback"])
        self.assertEqual(len(controller.config["rules"]), 1)
        self.spawn.assert_not_called()

    def test_add_running_uses_chosen_exe_without_implicitly_locking_readable_path(self):
        card, _ = self.card()
        program = {"pid": 2, "exe": "Other.exe", "path": r"C:\Games\Other.exe", "title": "Other"}
        original = ui.ProgramRuleDialog

        def editor(*args):
            instance = self.keep(original(*args))
            instance.exec = mock.Mock(return_value=1)
            return instance

        chooser = mock.Mock()
        chooser.exec.return_value = 1
        chooser.chosen_program = program
        with mock.patch.object(ui, "RunningProgramDialog", return_value=chooser), \
                mock.patch.object(ui, "ProgramRuleDialog", side_effect=editor):
            card.add_button.click()
        self.assertEqual(card.selected_rule()["exe"], "Other.exe")
        self.assertEqual(card.selected_rule()["path"], "")
        self.assertTrue(card.selected_rule()["allow_name_fallback"])
        self.assertEqual(card.selected_rule()["exe_path"], r"C:\Games\Other.exe")
        self.spawn.assert_not_called()

    def _wait_for_lookup(self, dialog):
        for _ in range(100):
            if dialog._lookup is None:
                return
            QTest.qWait(10)
        self.fail('查找未完成')

    def test_lookup_error_allows_manual_selection_and_retry(self):
        dialog, _ = self.launch({'rules': [_rule(launch_target='', exe_path='')]})
        with mock.patch.object(ui.win_processes, 'find_exe_location', side_effect=OSError('COM')), \
                mock.patch.object(ui.QFileDialog, 'getOpenFileName', return_value=('', '')) as pick:
            dialog._shortcut()
            self._wait_for_lookup(dialog)
        pick.assert_called_once()
        self.assertNotIn('正在电脑上查找', dialog.feedback_label.text())
        self.assertFalse(dialog._lookup_timer.isActive())

    def test_timeout_and_changed_selection_ignore_late_result(self):
        for change in (True, False):
            dialog, controller = self.launch({'rules': [_rule(launch_target='', exe_path=''), _rule(_ID_B, exe='B.exe')]})
            with mock.patch.object(ui.threading, 'Thread') as worker, \
                    mock.patch.object(ui.QFileDialog, 'getOpenFileName', return_value=('', '')) as pick, \
                    mock.patch.object(ui, 'monotonic', return_value=10) as clock:
                dialog._shortcut()
                result = dialog._lookup[2]
                dialog._shortcut()
                worker.assert_called_once()
                if change:
                    dialog.game_combo.setCurrentIndex(1)
                else:
                    clock.return_value = 21
                dialog._poll_lookup()
                result.set_result(r'C:\Games\Overwatch.exe')
                dialog._poll_lookup()
                self.assertEqual(pick.call_count, int(not change))
                self.assertFalse(controller.calls)
                self.assertIsNone(dialog._lookup)

    def test_shortcut_auto_finds_exe_without_asking(self):
        dialog, _ = self.launch({'rules': [_rule(launch_target='', exe_path='')]})
        with mock.patch.object(ui.sys, 'platform', 'win32'), \
                mock.patch.object(ui.win_processes, 'find_exe_location', return_value=r'C:\Games\game.exe') as locate, \
                mock.patch.object(ui.QFileDialog, 'getOpenFileName') as pick, \
                mock.patch.object(ui.QFileDialog, 'getSaveFileName', return_value=(r'C:\Tests\game.lnk', '')), \
                mock.patch.object(ui, 'create_game_shortcut') as create:
            dialog._shortcut()
            self._wait_for_lookup(dialog)
        pick.assert_not_called()
        locate.assert_called_once_with('Overwatch.exe')
        self.assertEqual(create.call_args.args[1]['exe_path'], r'C:\Games\game.exe')
        self.assertIn('将直接启动 Overwatch.exe', dialog.exe_path_label.text())
        self.assertEqual(dialog.exe_path_label.toolTip(), r'C:\Games\game.exe')
        self.assertIn('将启动', dialog.feedback_label.text())

    def test_shortcut_asks_only_after_auto_search_fails(self):
        dialog, _ = self.launch({'rules': [_rule(launch_target='', exe_path='')]})
        with mock.patch.object(ui.sys, 'platform', 'win32'), \
                mock.patch.object(ui.win_processes, 'find_exe_location', return_value=''), \
                mock.patch.object(ui.QFileDialog, 'getOpenFileName', return_value=(r'C:\Games\game.exe', '')) as pick, \
                mock.patch.object(ui.QFileDialog, 'getSaveFileName', return_value=(r'C:\Tests\game.lnk', '')), \
                mock.patch.object(ui, 'create_game_shortcut') as create:
            dialog._shortcut()
            self._wait_for_lookup(dialog)
        pick.assert_called_once()
        self.assertEqual(create.call_args.args[1]['exe_path'], r'C:\Games\game.exe')

    def test_shortcut_cancels_cleanly_if_exe_pick_declined(self):
        dialog, controller = self.launch({'rules': [_rule(launch_target='', exe_path='')]})
        with mock.patch.object(ui.win_processes, 'find_exe_location', return_value=''), \
                mock.patch.object(ui.QFileDialog, 'getOpenFileName', return_value=('', '')), \
                mock.patch.object(ui, 'create_game_shortcut') as create:
            dialog._shortcut()
            self._wait_for_lookup(dialog)
        create.assert_not_called()
        self.assertEqual(controller.calls, [])
        self.assertIn('未选择程序文件', dialog.feedback_label.text())

    def test_failed_configure_or_controller_action_shows_inline_error(self):
        card, controller = self.card()
        with mock.patch.object(controller, "configure", side_effect=OSError("cannot save")):
            self.assertFalse(card.save())
            self.assertIn("cannot save", card.feedback_label.text())
        with mock.patch.object(controller, "pair", side_effect=OSError("disconnected")):
            card.pair_button.click()
            self.assertIn("disconnected", card.feedback_label.text())

    def test_shortcut_button_saves_then_uses_user_chosen_path_only(self):
        dialog, controller = self.launch()
        with mock.patch.object(ui.sys, "platform", "win32"), \
                mock.patch.object(ui.QFileDialog, "getSaveFileName", return_value=(r"C:\Tests\game.lnk", "")), \
                mock.patch.object(ui, "create_game_shortcut") as create:
            dialog._shortcut()
        self.assertEqual(controller.calls[0][0], "configure")
        create.assert_called_once_with(r"C:\Tests\game.lnk", _rule())
        self.spawn.assert_not_called()

    def test_cancel_shortcut_dialog_never_creates_or_launches(self):
        dialog, controller = self.launch()
        dialog.wait_spin.setValue(12)
        dialog.launch_edit.setText('steam://rungameid/2')
        with mock.patch.object(ui.QFileDialog, "getSaveFileName", return_value=("", "")), \
                mock.patch.object(ui, "create_game_shortcut") as create:
            dialog._shortcut()
        create.assert_not_called()
        self.assertFalse(controller.calls)
        self.spawn.assert_not_called()

    def test_shortcut_failure_is_visible_without_popup_or_launch(self):
        dialog, _ = self.launch()
        with mock.patch.object(ui.QFileDialog, "getSaveFileName", return_value=(r"C:\Tests\game.lnk", "")), \
                mock.patch.object(ui, "create_game_shortcut", side_effect=subprocess.TimeoutExpired("powershell", 15)):
            dialog._shortcut()
        self.assertIn("未生成", dialog.feedback_label.text())
        self.spawn.assert_not_called()


class PageIntegrationTests(_WidgetTests):
    def test_windows_card_is_stored_on_host_above_time_tasks(self):
        host = self.keep(_PageHost())
        with mock.patch.object(pages.sys, "platform", "win32"):
            page = host._make_auto_task_page()
        page.setParent(host)
        self.assertIsInstance(host._program320_card, ui.Program320Card)
        layout = page.widget().layout()
        self.assertLess(layout.indexOf(host._program320_card), layout.indexOf(host.auto_task_cards_host))
        self.assertEqual(layout.itemAt(1).widget(), host._program320_card)
        self.assertEqual(layout.itemAt(2).widget().objectName(), 'program320LaunchCard')

    def test_non_windows_does_not_create_card(self):
        host = self.keep(_PageHost())
        with mock.patch.object(pages.sys, "platform", "darwin"):
            page = host._make_auto_task_page()
        page.setParent(host)
        self.assertFalse(hasattr(host, "_program320_card"))

    def test_new_hotkey_actions_exist_and_default_to_unbound(self):
        host = self.keep(_PageHost())
        with mock.patch.object(pages.sys, "platform", "win32"), \
                mock.patch.object(pages, "load_settings", return_value={}):
            page = host._make_tools_page()
        page.setParent(host)
        self.assertEqual({item[0] for item in ui.PROGRAM320_HOTKEY_ACTIONS}, {
            "mode_320_toggle", "program320_pause_toggle",
        })
        for action, _label in ui.PROGRAM320_HOTKEY_ACTIONS:
            mod, key = host.hotkey_combos[action]
            self.assertEqual((mod.currentText(), key.currentText()), ("无", "无"))
        host._countdown_seconds_timer.stop()


if __name__ == "__main__":
    unittest.main()
