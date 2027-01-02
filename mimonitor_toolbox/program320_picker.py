"""程序联动的文件选择和拖放输入。"""

from contextlib import ExitStack
import ctypes
import ntpath
import os
import sys

from PyQt6.QtCore import QEvent, QObject, QStandardPaths, Qt
from PyQt6.QtGui import QKeySequence, QPainter, QPen
from PyQt6.QtWidgets import QApplication, QFileDialog, QLabel, QWidget
from qfluentwidgets import LineEdit, isDarkTheme

from . import win_processes
from .program320_core import valid_target
from .win_processes import _ComGuid, _com_vcall


__all__ = ["pick_launch_target", "LaunchTargetEdit", "install_exe_drop", "is_launcher"]

_TITLE = "选择游戏快捷方式或启动程序"
_FILE_TYPES = (("快捷方式 (*.lnk)", "*.lnk"), ("程序 (*.exe)", "*.exe"))
_EXE_SUFFIXES = (".exe",)
_TARGET_SUFFIXES = (".lnk", ".exe")

_CLSID_FILE_OPEN_DIALOG = _ComGuid("DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7")
_IID_FILE_OPEN_DIALOG = _ComGuid("D57C7288-D4AD-4768-BE02-9D969532D960")
_IID_SHELL_ITEM = _ComGuid("43826D1E-E718-42EE-BC55-A1E261C37BFE")
_CSIDL_DESKTOP = 0x0000  # 虚拟桌面，包含个人桌面和公共桌面。
_COINIT_APARTMENTTHREADED = 0x2
_COINIT_DISABLE_OLE1DDE = 0x4
_CLSCTX_INPROC_SERVER = 0x1
_HRESULT_CANCELLED = 0x800704C7
_SIGDN_FILESYSPATH = 0x80058000
_FOS_NOCHANGEDIR = 0x00000008
_FOS_FORCEFILESYSTEM = 0x00000040
_FOS_PATHMUSTEXIST = 0x00000800
_FOS_FILEMUSTEXIST = 0x00001000
_FOS_NODEREFERENCELINKS = 0x00100000
_HRESULT = ctypes.c_int32
_POINTER_OUT = ctypes.POINTER(ctypes.c_void_p)
_GUID_POINTER = ctypes.POINTER(_ComGuid)


class _FilterSpec(ctypes.Structure):
    _fields_ = [("name", ctypes.c_wchar_p), ("pattern", ctypes.c_wchar_p)]


def _win_function(library, name, result_type, *argument_types):
    function = getattr(library, name)
    function.restype = result_type
    function.argtypes = argument_types
    return function


def _check_hresult(result):
    if result < 0:
        raise OSError(f"Windows 文件选择器 HRESULT 0x{result & 0xffffffff:08X}")


def _release(interface):
    if interface:
        _com_vcall(interface, 2, ctypes.c_uint32)(interface)  # IUnknown::Release


def _configure_dialog(dialog, desktop):
    specs = (_FilterSpec * len(_FILE_TYPES))(*(_FilterSpec(*item) for item in _FILE_TYPES))
    options = (_FOS_NOCHANGEDIR | _FOS_FORCEFILESYSTEM | _FOS_PATHMUSTEXIST |
               _FOS_FILEMUSTEXIST | _FOS_NODEREFERENCELINKS)
    _check_hresult(_com_vcall(dialog, 9, _HRESULT, ctypes.c_uint32)(dialog, options))  # SetOptions
    set_file_types = _com_vcall(dialog, 4, _HRESULT, ctypes.c_uint, ctypes.POINTER(_FilterSpec))
    _check_hresult(set_file_types(dialog, len(specs), specs))
    _check_hresult(_com_vcall(dialog, 5, _HRESULT, ctypes.c_uint)(dialog, 1))  # SetFileTypeIndex
    _check_hresult(_com_vcall(dialog, 17, _HRESULT, ctypes.c_wchar_p)(dialog, _TITLE))  # SetTitle
    # SetFolder 优先于 Shell 记住的上次位置。
    _check_hresult(_com_vcall(dialog, 12, _HRESULT, ctypes.c_void_p)(dialog, desktop))  # SetFolder


def _pick_windows(parent) -> str:
    ole = ctypes.WinDLL("ole32")
    shell = ctypes.WinDLL("shell32")
    initialize = _win_function(ole, "CoInitializeEx", _HRESULT, ctypes.c_void_p, ctypes.c_uint32)
    uninitialize = _win_function(ole, "CoUninitialize", None)
    free = _win_function(ole, "CoTaskMemFree", None, ctypes.c_void_p)
    create = _win_function(ole, "CoCreateInstance", _HRESULT, _GUID_POINTER, ctypes.c_void_p,
                           ctypes.c_uint32, _GUID_POINTER, _POINTER_OUT)
    get_desktop = _win_function(shell, "SHGetSpecialFolderLocation", _HRESULT, ctypes.c_void_p,
                                ctypes.c_int, _POINTER_OUT)
    shell_item = _win_function(shell, "SHCreateItemFromIDList", _HRESULT, ctypes.c_void_p,
                               _GUID_POINTER, _POINTER_OUT)

    with ExitStack() as resources:
        _check_hresult(initialize(None, _COINIT_APARTMENTTHREADED | _COINIT_DISABLE_OLE1DDE))
        resources.callback(uninitialize)

        dialog = ctypes.c_void_p()
        resources.callback(_release, dialog)
        _check_hresult(create(ctypes.byref(_CLSID_FILE_OPEN_DIALOG), None, _CLSCTX_INPROC_SERVER,
                              ctypes.byref(_IID_FILE_OPEN_DIALOG), ctypes.byref(dialog)))

        desktop_id = ctypes.c_void_p()
        resources.callback(free, desktop_id)
        _check_hresult(get_desktop(None, _CSIDL_DESKTOP, ctypes.byref(desktop_id)))
        desktop = ctypes.c_void_p()
        resources.callback(_release, desktop)
        _check_hresult(shell_item(desktop_id, ctypes.byref(_IID_SHELL_ITEM), ctypes.byref(desktop)))
        _configure_dialog(dialog, desktop)

        hwnd = int(parent.window().winId()) if parent is not None else None
        show = _com_vcall(dialog, 3, _HRESULT, ctypes.c_void_p)
        result = show(dialog, hwnd)
        if (result & 0xffffffff) == _HRESULT_CANCELLED:
            return ""
        _check_hresult(result)

        item = ctypes.c_void_p()
        resources.callback(_release, item)
        get_result = _com_vcall(dialog, 20, _HRESULT, _POINTER_OUT)
        _check_hresult(get_result(dialog, ctypes.byref(item)))
        filename = ctypes.c_void_p()
        resources.callback(free, filename)
        display_name = _com_vcall(item, 5, _HRESULT, ctypes.c_uint32, _POINTER_OUT)
        _check_hresult(display_name(item, _SIGDN_FILESYSPATH, ctypes.byref(filename)))
        return ctypes.wstring_at(filename) if filename else ""


def _is_local_target(path, suffixes):
    if ntpath.splitext(path)[1].casefold() not in suffixes:
        return False
    return valid_target(path) or (
        os.name != "nt" and path.startswith("/") and not path.startswith("//")
        and not any(ord(char) < 32 for char in path)
    )


def pick_launch_target(parent) -> str:
    """从桌面选择快捷方式或程序，取消时返回空字符串。"""
    if sys.platform == "win32":
        try:
            path = _pick_windows(parent)
        except (OSError, AttributeError, ctypes.ArgumentError):
            pass
        else:
            return path if _is_local_target(path, _TARGET_SUFFIXES) else ""

    desktop = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DesktopLocation)
    path, _ = QFileDialog.getOpenFileName(
        parent, _TITLE, desktop, ";;".join(label for label, _ in _FILE_TYPES),
        options=QFileDialog.Option.DontUseNativeDialog | QFileDialog.Option.DontResolveSymlinks,
    )
    return path if _is_local_target(path, _TARGET_SUFFIXES) else ""


def _file_from_drop(event, suffixes):
    urls = event.mimeData().urls()
    if len(urls) != 1 or not urls[0].isLocalFile():
        return ""
    path = urls[0].toLocalFile()
    return path if _is_local_target(path, suffixes) and os.path.isfile(path) else ""


def _accept_file_reference(event, path):
    if path:
        for action in (Qt.DropAction.CopyAction, Qt.DropAction.LinkAction):
            if event.possibleActions() & action:
                event.setDropAction(action)
                event.accept()
                return True
    event.ignore()
    return False


class LaunchTargetEdit(LineEdit):
    """接受单个快捷方式或程序文件，同时保留可编辑的启动地址。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._drag_path = ""
        self.setAcceptDrops(True)
        self.setClearButtonEnabled(True)

    def _set_drag_path(self, path):
        if path != self._drag_path:
            self._drag_path = path
            self.update()

    def dragEnterEvent(self, event):
        path = "" if self.isReadOnly() else _file_from_drop(event, _TARGET_SUFFIXES)
        accepted = _accept_file_reference(event, path)
        self._set_drag_path(path if accepted else "")

    def dragMoveEvent(self, event):
        _accept_file_reference(event, "" if self.isReadOnly() else self._drag_path)

    def dragLeaveEvent(self, event):
        self._set_drag_path("")
        event.accept()

    def dropEvent(self, event):
        self._set_drag_path("")
        path = "" if self.isReadOnly() else _file_from_drop(event, _TARGET_SUFFIXES)
        if _accept_file_reference(event, path):
            self.selectAll()
            self.insert(path)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._drag_path:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(self.focusedBorderColor(), 2))
            painter.drawRoundedRect(self.rect().adjusted(1, 1, -2, -2), 5, 5)

    def paste(self):
        if self.isReadOnly():
            return
        text = QApplication.clipboard().text().strip()
        if len(text) > 2 and text[0] in ('"', "'") and text[-1] == text[0]:
            path = text[1:-1]
            if _is_local_target(path, _TARGET_SUFFIXES):
                self.insert(path)
                return
        super().paste()

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Paste):
            self.paste()
            event.accept()
            return
        super().keyPressEvent(event)


def is_launcher(exe):
    name = ntpath.basename(exe).casefold()
    return name.endswith("launcher.exe") or name in {
        "steam.exe", "battle.net.exe", "battlenet.exe", "wegame.exe", "eadesktop.exe",
        "origin.exe", "ubisoftconnect.exe", "upc.exe", "riotclientservices.exe",
    }


class _ExeDropFilter(QObject):
    def __init__(self, widget, callback):
        super().__init__(widget)
        self.callback = callback
        self.path = ""
        self.overlay = QLabel(getattr(widget, "table", widget))
        self.overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.overlay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.overlay.setTextFormat(Qt.TextFormat.PlainText)
        self.overlay.hide()

    def _preview(self, path):
        if self.path == path:
            return
        self.path = path
        if not path:
            self.overlay.hide()
            return
        label = self.overlay
        background, text, border = ("#28243c", "#f3efff", "#b9a7ff") if isDarkTheme() else (
            "#f3f0ff", "#382869", "#6944dc")
        label.setStyleSheet(f"background: {background}; color: {text}; border: 2px dashed {border};"
                            "border-radius: 8px; font-size: 16px; font-weight: 600;")
        label.setGeometry(label.parentWidget().rect())
        name = label.fontMetrics().elidedText(ntpath.basename(path), Qt.TextElideMode.ElideMiddle,
                                              max(1, label.width() - 40))
        label.setText(f"＋\n\n松开鼠标添加程序\n{name}")
        label.raise_()
        label.show()

    def _hint(self, text):
        hint = getattr(self.parent(), "hint", None)
        if hint is not None:
            hint.setText(text)

    def _add(self, path):
        if path.casefold().endswith(".lnk"):
            # 仅在放下时读取目标，不执行快捷方式，也不把启动参数当作进程路径。
            try:
                details = win_processes._read_lnk_details([path])
            except (OSError, ctypes.ArgumentError):
                details = []
            path = details[0][0] if details else ""
            if is_launcher(path):
                self._hint("这个快捷方式指向启动器。请从列表选择游戏本体，或点击「添加文件…」选择游戏 EXE。")
                return
            if not _is_local_target(path, _EXE_SUFFIXES) or not os.path.isfile(path):
                self._hint("找不到快捷方式指向的本地程序，请直接拖入游戏 EXE。")
                return
        self.callback(path)

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind == QEvent.Type.Hide and watched is self.parent():
            self._preview("")
        if kind not in (QEvent.Type.DragEnter, QEvent.Type.DragMove, QEvent.Type.DragLeave, QEvent.Type.Drop):
            return False
        widget = self.parent()
        if not isinstance(watched, QWidget) or not (watched is widget or widget.isAncestorOf(watched)):
            return False
        if watched.window() is not widget.window():
            return False
        if kind == QEvent.Type.DragLeave:
            self._preview("")
            return False
        if kind == QEvent.Type.DragMove and self.path:
            _accept_file_reference(event, self.path)
            return True
        if not event.mimeData().hasUrls():
            return False
        path = _file_from_drop(event, _TARGET_SUFFIXES)
        accepted = _accept_file_reference(event, path)
        self._preview(path if accepted and kind != QEvent.Type.Drop else "")
        if not path:
            self._hint("请一次拖入一个本地程序文件（.exe）或快捷方式（.lnk）。")
        elif not accepted:
            self._hint("无法以移动方式添加程序，请按住 Ctrl 再拖入，或点击「添加文件…」。")
        elif kind == QEvent.Type.Drop:
            self._add(path)
        return True


def install_exe_drop(widget, callback):
    """在窗口及其子控件接收单个程序文件，每次放下只调用一次。"""
    drop_filter = getattr(widget, "_exe_drop_filter", None)
    if drop_filter is None:
        widget.setAcceptDrops(True)
        drop_filter = widget._exe_drop_filter = _ExeDropFilter(widget, callback)
        # 子控件可以自行接收拖放，因此在 Qt 把事件交给控件前检查所属窗口。
        QApplication.instance().installEventFilter(drop_filter)
    else:
        drop_filter.callback = callback
