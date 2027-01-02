"""文件选择器与拖放的独立测试。Windows 和 Qt 文件对话框均由替身接管。"""

import ctypes
import os
from types import SimpleNamespace
import unittest
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PyQt6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PyQt6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDragMoveEvent, QDropEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLabel, QLineEdit, QTableWidget, QWidget

from mimonitor_toolbox import program320_picker as picker


_LINK = r"C:\Users\Public\Desktop\守望先锋 & 游戏.LNK"
_EXE = r"C:\Games\守望先锋.EXE"


def _return_pointer(address):
    def fill(*args):
        ctypes.cast(args[-1], ctypes.POINTER(ctypes.c_void_p)).contents.value = address
        return 0

    return fill


class NativePickerTests(unittest.TestCase):
    def setUp(self):
        self.filename = ctypes.create_unicode_buffer(_LINK)
        self.ole = SimpleNamespace(
            CoInitializeEx=mock.Mock(return_value=1),  # STA 已初始化时仍须配对释放。
            CoUninitialize=mock.Mock(),
            CoCreateInstance=mock.Mock(side_effect=_return_pointer(10)),
            CoTaskMemFree=mock.Mock(),
        )
        self.shell = SimpleNamespace(
            SHGetSpecialFolderLocation=mock.Mock(side_effect=_return_pointer(20)),
            SHCreateItemFromIDList=mock.Mock(side_effect=_return_pointer(30)),
        )
        self.show = mock.Mock(return_value=0)
        self.filter_specs = []
        self.set_options = mock.Mock(return_value=0)
        self.set_filter_index = mock.Mock(return_value=0)
        self.set_folder = mock.Mock(return_value=0)
        self.get_result = mock.Mock(side_effect=_return_pointer(40))
        self.get_display_name = mock.Mock(side_effect=_return_pointer(ctypes.addressof(self.filename)))
        self.release = mock.Mock()
        methods = {
            (10, 3): self.show,
            (10, 4): self._set_filters,
            (10, 5): self.set_filter_index,
            (10, 9): self.set_options,
            (10, 12): self.set_folder,
            (10, 17): mock.Mock(return_value=0),
            (10, 20): self.get_result,
            (40, 5): self.get_display_name,
        }
        for address in (10, 30, 40):
            methods[address, 2] = self.release
        dlls = {"ole32": self.ole, "shell32": self.shell}
        patches = (
            mock.patch.object(picker.ctypes, "WinDLL", side_effect=dlls.__getitem__, create=True),
            mock.patch.object(picker, "_com_vcall", side_effect=lambda obj, slot, *_: methods[obj.value, slot]),
            mock.patch.object(picker.sys, "platform", "win32"),
            mock.patch.object(picker.QFileDialog, "getOpenFileName", return_value=(_EXE, "")),
        )
        for patch in patches[:-1]:
            patch.start()
            self.addCleanup(patch.stop)
        self.qt_picker = patches[-1].start()
        self.addCleanup(patches[-1].stop)

    def _set_filters(self, _dialog, count, specs):
        self.filter_specs = [specs[index].pattern for index in range(count)]
        return 0

    def test_virtual_desktop_default_link_filter_and_original_shortcut(self):
        parent = mock.Mock()
        parent.window.return_value.winId.return_value = 42
        self.assertEqual(picker.pick_launch_target(parent), _LINK)
        self.assertEqual(self.shell.SHGetSpecialFolderLocation.call_args.args[1], 0)  # CSIDL_DESKTOP
        self.assertEqual(self.shell.SHCreateItemFromIDList.call_args.args[0].value, 20)
        self.assertEqual(self.set_folder.call_args.args[1].value, 30)
        self.assertEqual(self.filter_specs, ["*.lnk", "*.exe"])
        self.assertEqual(self.set_filter_index.call_args.args[1], 1)
        self.assertTrue(self.set_options.call_args.args[1] & 0x00100000)  # FOS_NODEREFERENCELINKS
        self.assertEqual(self.show.call_args.args[1], 42)
        self.assertEqual(self.get_display_name.call_args.args[1], 0x80058000)  # SIGDN_FILESYSPATH
        self.assertEqual([call.args[0].value for call in self.release.call_args_list], [40, 30, 10])
        self.assertEqual([call.args[0].value for call in self.ole.CoTaskMemFree.call_args_list],
                         [ctypes.addressof(self.filename), 20])
        self.ole.CoUninitialize.assert_called_once_with()
        self.qt_picker.assert_not_called()

    def test_native_cancel_never_opens_qt_dialog(self):
        self.show.return_value = ctypes.c_int32(0x800704C7).value
        self.assertEqual(picker.pick_launch_target(None), "")
        self.get_result.assert_not_called()
        self.qt_picker.assert_not_called()
        self.assertEqual([call.args[0].value for call in self.release.call_args_list], [30, 10])
        self.ole.CoUninitialize.assert_called_once_with()

    def test_native_failure_falls_back_to_qt_desktop_and_keeps_filters(self):
        self.shell.SHCreateItemFromIDList.side_effect = None
        self.shell.SHCreateItemFromIDList.return_value = ctypes.c_int32(0x80004005).value
        self.assertEqual(picker.pick_launch_target(None), _EXE)
        self.show.assert_not_called()
        self.qt_picker.assert_called_once()
        _parent, _title, desktop, filters = self.qt_picker.call_args.args
        self.assertEqual(desktop, picker.QStandardPaths.writableLocation(
            picker.QStandardPaths.StandardLocation.DesktopLocation))
        self.assertEqual(filters, "快捷方式 (*.lnk);;程序 (*.exe)")
        options = self.qt_picker.call_args.kwargs["options"]
        self.assertTrue(options & picker.QFileDialog.Option.DontResolveSymlinks)
        self.assertTrue(options & picker.QFileDialog.Option.DontUseNativeDialog)
        self.assertEqual(self.ole.CoTaskMemFree.call_args.args[0].value, 20)
        self.assertEqual(self.release.call_args.args[0].value, 10)
        self.ole.CoUninitialize.assert_called_once_with()


class QtDropTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        existing = {_EXE, _EXE.replace("\\", "/"), _LINK.replace("\\", "/")}
        files = mock.patch.object(picker.os.path, "isfile", side_effect=existing.__contains__)
        files.start()
        self.addCleanup(files.stop)

    def send_drag(self, widget, urls, actions=Qt.DropAction.CopyAction):
        mime = QMimeData()
        mime.setUrls(urls)
        args = (actions, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        enter = QDragEnterEvent(QPoint(2, 2), *args)
        drop = QDropEvent(QPointF(2, 2), *args)
        self.app.sendEvent(widget, enter)
        accepted = enter.isAccepted()
        self.app.sendEvent(widget, drop)
        return accepted, drop.isAccepted(), drop.dropAction()

    def test_launch_edit_highlights_drag_clears_on_leave_and_keeps_link(self):
        edit = picker.LaunchTargetEdit()
        url = QUrl.fromLocalFile(_LINK)
        mime = QMimeData()
        mime.setUrls([url])
        enter = QDragEnterEvent(QPoint(), Qt.DropAction.CopyAction, mime,
                                Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        self.app.sendEvent(edit, enter)
        self.assertTrue(enter.isAccepted())
        self.assertEqual(edit._drag_path, url.toLocalFile())
        self.app.sendEvent(edit, QDragLeaveEvent())
        self.assertEqual(edit._drag_path, "")
        self.assertEqual(self.send_drag(edit, [url])[:2], (True, True))
        self.assertEqual(edit.text(), url.toLocalFile())
        self.assertEqual(edit._drag_path, "")
        self.assertTrue(edit.isClearButtonEnabled())
        edit.clearButton.click()
        self.assertEqual(edit.text(), "")

    def test_launch_edit_pastes_quoted_path_and_preserves_protocol_urls(self):
        edit = picker.LaunchTargetEdit()
        clipboard = self.app.clipboard()
        self.addCleanup(clipboard.clear)
        clipboard.setText(f'"{_LINK}"')
        QTest.keyClick(edit, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(edit.text(), _LINK)
        for value in (f"'{_EXE}'", "steam://rungameid/2357570", "battlenet://Pro?region=cn"):
            with self.subTest(value=value):
                edit.selectAll()
                clipboard.setText(value)
                edit.paste()
                self.assertEqual(edit.text(), value if "://" in value else _EXE)

    def test_launch_edit_ignores_multiple_remote_and_non_file_drops(self):
        edit = picker.LaunchTargetEdit()
        edit.setText("battlenet://Pro")
        for urls in (
            [QUrl.fromLocalFile(_EXE), QUrl.fromLocalFile(_LINK)],
            [QUrl("https://example.invalid/Game.exe")],
            [QUrl("file://server/share/Game.exe")],
            [QUrl.fromLocalFile(r"C:\Games\directory.exe")],
            [QUrl.fromLocalFile(r"C:\Games\other.txt")],
        ):
            with self.subTest(urls=urls):
                self.assertFalse(self.send_drag(edit, urls)[0])
                self.assertEqual(edit._drag_path, "")
                self.assertEqual(edit.text(), "battlenet://Pro")

    def test_exe_filter_covers_nested_children_and_calls_current_callback_once(self):
        dialog = QWidget()
        container = QWidget(dialog)
        first = mock.Mock()
        callback = mock.Mock()
        picker.install_exe_drop(dialog, first)
        drop_filter = dialog._exe_drop_filter
        picker.install_exe_drop(dialog, callback)
        self.assertIs(dialog._exe_drop_filter, drop_filter)
        self.assertIs(drop_filter.parent(), dialog)
        edit = QLineEdit(container)
        url = QUrl.fromLocalFile(_EXE)
        actions = Qt.DropAction.CopyAction | Qt.DropAction.MoveAction
        self.assertEqual(self.send_drag(edit, [url], actions), (True, True, Qt.DropAction.CopyAction))
        callback.assert_called_once_with(url.toLocalFile())
        first.assert_not_called()
        self.assertEqual(edit.text(), "")
        callback.reset_mock()
        for urls in ([QUrl.fromLocalFile("C:/other.txt")], [url, url], [QUrl("https://example.invalid/Game.exe")]):
            self.assertFalse(self.send_drag(edit, urls)[0])
        self.assertFalse(self.send_drag(edit, [url], Qt.DropAction.MoveAction)[0])
        callback.assert_not_called()
        self.assertEqual(edit.text(), "")
        self.assertEqual(self.send_drag(container, [url])[:2], (True, True))
        callback.assert_called_once_with(url.toLocalFile())

    def make_picker(self):
        dialog = QWidget()
        dialog.table = QTableWidget(dialog)
        dialog.table.resize(600, 300)
        dialog.hint = QLabel(dialog)
        dialog.callback = mock.Mock()
        picker.install_exe_drop(dialog, dialog.callback)
        self.addCleanup(dialog.deleteLater)
        return dialog

    def test_preview_covers_list_and_resets_on_leave_drop_and_hide(self):
        dialog = self.make_picker()
        dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        dialog.show()
        overlay = dialog._exe_drop_filter.overlay
        mime = QMimeData()
        url = QUrl.fromLocalFile(_LINK)
        mime.setUrls([url])
        args = (Qt.DropAction.LinkAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        target = dialog.table.viewport()
        with mock.patch.object(picker.win_processes, "_read_lnk_details", return_value=[(_EXE, "")]) as read:
            for finish in ("leave", "hide", "drop"):
                dialog.show()
                self.app.sendEvent(target, QDragEnterEvent(QPoint(), *args))
                move = QDragMoveEvent(QPoint(), *args)
                self.app.sendEvent(target, move)
                self.assertTrue(move.isAccepted())
                self.assertTrue(overlay.isVisible())
                self.assertEqual(overlay.geometry(), dialog.table.rect())
                self.assertIn("松开鼠标添加程序", overlay.text())
                self.assertIn("守望先锋 & 游戏.LNK", overlay.text())
                read.assert_not_called()
                if finish == "leave":
                    self.app.sendEvent(target, QDragLeaveEvent())
                elif finish == "hide":
                    dialog.hide()
                else:
                    self.app.sendEvent(target, QDropEvent(QPointF(), *args))
                self.assertTrue(overlay.isHidden())
            read.assert_called_once_with([url.toLocalFile()])
        dialog.callback.assert_called_once_with(_EXE)

    def test_launcher_and_broken_shortcuts_stay_in_dialog(self):
        dialog = self.make_picker()
        for target, message in (("Overwatch Launcher.exe", "启动器"), ("Steam.EXE", "启动器"),
                                ("Battle.net.exe", "启动器"), ("missing.exe", "找不到"),
                                ("bad.txt", "找不到"), ("", "找不到")):
            details = [("C:/Games/" + target, "")] if target else []
            with self.subTest(target=target), mock.patch.object(
                    picker.win_processes, "_read_lnk_details", return_value=details):
                self.assertEqual(self.send_drag(dialog, [QUrl.fromLocalFile(_LINK)])[:2], (True, True))
                self.assertIn(message, dialog.hint.text())
                self.assertTrue(dialog._exe_drop_filter.overlay.isHidden())
                dialog.callback.assert_not_called()

    def test_invalid_and_move_only_drags_explain_how_to_retry(self):
        dialog = self.make_picker()
        url = QUrl.fromLocalFile(_EXE)
        for urls in ([url, url], [QUrl.fromLocalFile("C:/bad.txt")], [QUrl("file://host/Test.exe")]):
            self.assertFalse(self.send_drag(dialog, urls)[0])
            self.assertIn(".lnk", dialog.hint.text())
        self.assertFalse(self.send_drag(dialog, [url], Qt.DropAction.MoveAction)[0])
        self.assertIn("Ctrl", dialog.hint.text())
        dialog.callback.assert_not_called()


if __name__ == "__main__":
    unittest.main()
