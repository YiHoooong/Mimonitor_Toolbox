"""Windows 程序联动卡片；只负责编辑配置，不直接操作显示器或启动游戏。"""

from concurrent.futures import Future
from copy import deepcopy
import ntpath
import os
import re
import subprocess
import sys
import threading
from time import monotonic
import uuid

from PyQt6.QtCore import QStandardPaths, Qt, QTime, QTimer
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QTableWidgetItem,
    QVBoxLayout,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    DoubleSpinBox,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    RadioButton,
    SimpleCardWidget,
    SpinBox,
    SubtitleLabel,
    SwitchButton,
    TableWidget,
    isDarkTheme,
    qconfig,
)

from .core import load_settings
from . import program320_core as _program320_core
from . import win_processes
from .program320_picker import LaunchTargetEdit, pick_launch_target, install_exe_drop, is_launcher
from .windows import get_executable_path


PROGRAM320_HOTKEY_ACTIONS = (
    ("mode_320_toggle", "320Hz 模式 开关切换"),
    ("program320_pause_toggle", "程序联动 暂停 / 继续"),
)
_RULE_ID = re.compile(r"[0-9a-f]{32}\Z")
_DEFAULT_EXIT_MS = 6000
_MAX_ENTER_MS = 10000
_MAX_EXIT_MS = 60000
_POPUP_LABELS = {(True, True): "全部", (True, False): "启动", (False, True): "退出", (False, False): "关闭"}

# 所有可变数据通过环境变量传递，绝不拼进 PowerShell 源码。读取原 .lnk
# 仅用于复制官方游戏图标；新链接只给 Toolbox 传规则 ID，不传启动目标。
_SHORTCUT_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut($env:MIMONITOR320_LINK)
$link.TargetPath = $env:MIMONITOR320_EXE
$link.Arguments = $env:MIMONITOR320_ARGS
$link.WorkingDirectory = $env:MIMONITOR320_CWD
$link.Description = '320Hz launch: verify display mode before starting the game'
$icon = $env:MIMONITOR320_ICON
if ($icon -and $icon.EndsWith('.lnk', [StringComparison]::OrdinalIgnoreCase)) {
    $original = $shell.CreateShortcut($icon)
    if ($original.IconLocation) { $link.IconLocation = $original.IconLocation }
    elseif ($original.TargetPath) { $link.IconLocation = $original.TargetPath + ',0' }
} elseif ($icon) { $link.IconLocation = $icon + ',0' }
$link.Save()
"""


def _local_absolute_path(value):
    """排除 UNC、设备路径、驱动器相对路径及 Windows 非法字符。"""
    if not isinstance(value, str) or any(ord(char) < 32 for char in value):
        return False
    drive, tail = ntpath.splitdrive(value)
    return bool(
        re.fullmatch(r"[A-Za-z]:", drive)
        and tail.startswith(("\\", "/"))
        and not any(char in value[2:] for char in '<>:"|?*')
    )


def validate_launch_target(value):
    """预设目标接受本地 EXE、快捷方式或官方启动 URL。"""
    if not isinstance(value, str):
        raise ValueError("启动目标必须是文本。")
    if any(ord(char) < 32 for char in value):
        raise ValueError("启动目标不能包含换行或控制字符。")
    target = value.strip()
    if not target:
        return ""
    if _program320_core.valid_target(target):
        return target
    raise ValueError("请选择本地绝对路径的 .exe / .lnk，或填写 steam://rungameid/数字、battlenet://… 。")


def _validate_shortcut(destination, rule):
    if not _local_absolute_path(destination) or not destination.lower().endswith(".lnk"):
        raise ValueError("快捷方式必须保存为本地绝对路径的 .lnk。")
    rule_id = rule.get("id", "")
    if not isinstance(rule_id, str) or not _RULE_ID.fullmatch(rule_id):
        raise ValueError("规则 ID 无效，请重新保存规则。")
    target = validate_launch_target(rule.get("launch_target", ""))
    if target.lower().endswith(".lnk") and ntpath.normcase(ntpath.normpath(destination)) == ntpath.normcase(ntpath.normpath(target)):
        raise ValueError("不能覆盖游戏的官方快捷方式，请换一个名称保存 320Hz 启动快捷方式。")
    return rule_id, target


def create_game_shortcut(destination, rule, *, executable=None):
    """用户明确点击后创建 .lnk。单独封装，测试可完全替换 subprocess。"""
    if sys.platform != "win32":
        raise OSError("桌面快捷方式仅支持 Windows。")
    destination = os.fspath(destination)
    rule_id, target = _validate_shortcut(destination, rule)
    executable = executable or get_executable_path()
    if not _local_absolute_path(executable):
        raise ValueError("无法确定 Toolbox 的本地绝对启动路径。")
    arguments = ["--minimized", "--play320", rule_id]
    if executable.lower().endswith((".py", ".pyw")):
        arguments.insert(0, executable)
        pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        executable = pythonw if os.path.isfile(pythonw) else sys.executable
    env = os.environ.copy()
    env.update({
        "MIMONITOR320_LINK": destination,
        "MIMONITOR320_EXE": executable,
        "MIMONITOR320_ARGS": subprocess.list2cmdline(arguments),
        "MIMONITOR320_CWD": ntpath.dirname(executable),
        "MIMONITOR320_ICON": rule.get("exe_path") or rule.get("path") or
                            (target if target.lower().endswith(".lnk") else "") or executable,
    })
    # 不使用 shell=True，不设置执行策略；脚本内容与路径、引号、URL 参数无关。
    subprocess.run(
        ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _SHORTCUT_SCRIPT],
        env=env, check=True, capture_output=True, text=True, timeout=15,
        creationflags=0x08000000,
    )
    return destination


def _table(parent, columns):
    table = TableWidget(parent)
    table.setColumnCount(len(columns))
    table.setHorizontalHeaderLabels(columns)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.verticalHeader().hide()
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    table.horizontalHeader().setStretchLastSection(True)
    table.setMinimumHeight(155)
    return table


class _ProgramDialog(QDialog):
    def __init__(self, name, parent):
        super().__init__(parent)
        self.setObjectName(name)
        self._apply_background()
        qconfig.themeChangedFinished.connect(self._apply_background)

    def _apply_background(self):
        background = "#202020" if isDarkTheme() else "#f9f9f9"
        self.setStyleSheet(f"QDialog#{self.objectName()} {{ background-color: {background}; }}")


class RunningProgramDialog(_ProgramDialog):
    """只在用户请求时枚举程序；失败明示，不把失败显示为空列表。"""

    def __init__(self, parent=None):
        super().__init__("program320RunningDialog", parent)
        self.chosen_program = None
        self.setWindowTitle("添加程序")
        self.resize(960, 540)
        self.setMinimumSize(660, 380)
        layout = QVBoxLayout(self)
        search_row = QHBoxLayout()
        self.search_edit = LineEdit(self)
        self.search_edit.setPlaceholderText("搜索程序文件名、窗口标题或路径")
        self.add_file_button = PushButton("添加文件…", self)
        self.add_file_button.setToolTip("选择程序文件，也可直接拖入 .exe 程序文件或快捷方式")
        search_row.addWidget(self.search_edit, 1)
        search_row.addWidget(self.add_file_button)
        layout.addLayout(search_row)
        self.table = _table(self, ["程序", "窗口标题", "完整路径", "PID"])
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(64)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.resizeSection(0, 175)
        header.resizeSection(1, 235)
        header.resizeSection(3, 80)
        self.table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.table.setWordWrap(False)
        layout.addWidget(self.table, 1)
        self.hint = CaptionLabel("", self)
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        row = QHBoxLayout()
        self.refresh_button = PushButton("刷新程序列表", self)
        self.refresh_button.setToolTip('重新扫描运行中的程序 (F5)')
        refresh_shortcut = QShortcut(QKeySequence('F5'), self)
        refresh_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        refresh_shortcut.activated.connect(self.reload)
        self.result_count = CaptionLabel('', self)
        self.add_button = PrimaryPushButton("下一步", self)
        cancel = PushButton("取消", self)
        row.addWidget(self.refresh_button)
        row.addWidget(self.result_count)
        row.addStretch(1)
        row.addWidget(self.add_button)
        row.addWidget(cancel)
        layout.addLayout(row)
        self._programs = []
        self.search_edit.textChanged.connect(self._filter)
        self.add_file_button.clicked.connect(self._browse_file)
        self.refresh_button.clicked.connect(self.reload)
        self.table.itemSelectionChanged.connect(
            lambda: self.add_button.setEnabled(self.selected_program() is not None))
        self.table.itemDoubleClicked.connect(lambda _item: self._accept_selection())
        self.add_button.clicked.connect(self._accept_selection)
        cancel.clicked.connect(self.reject)
        install_exe_drop(self, self._accept_file)
        self.reload()

    def reload(self):
        previous = self.selected_program()
        self.refresh_button.setEnabled(False)
        self.result_count.setText('正在刷新…')
        try:
            programs = win_processes.list_programs()
            if not isinstance(programs, list):
                raise ValueError("进程枚举未返回有效列表")
            self._programs = sorted(
                [item for item in programs if isinstance(item, dict) and item.get("exe")],
                key=lambda item: (not bool(item.get("title")), str(item["exe"]).casefold(), str(item.get("pid", ""))),
            )
            self.hint.setText("可直接拖入 .exe 程序文件或快捷方式。请选择游戏本体，避免常驻启动器影响退出判断。")
            if not self._programs:
                self.hint.setText('未找到可选程序，可拖入 .exe 程序文件或快捷方式，或点击「添加文件…」。')
        except Exception as error:
            self._programs = []
            self.hint.setText(f"无法读取运行中程序，请重试或点击「添加文件…」。{error}")
        self.refresh_button.setEnabled(True)
        self._updated = QTime.currentTime().toString('HH:mm:ss')
        self._filter(previous=previous)

    def _filter(self, _text=None, *, previous=None):
        query = self.search_edit.text().strip().casefold()
        items = [item for item in self._programs if query in " ".join(
            str(item.get(key, "") or "") for key in ("exe", "title", "path", "pid")).casefold()]
        selected = 0
        self.table.clearSelection()
        self.table.setRowCount(len(items))
        for row, program in enumerate(items):
            if previous and (program.get('pid'), program['exe']) == (previous.get('pid'), previous['exe']):
                selected = row
            for col, key in enumerate(("exe", "title", "path", "pid")):
                text = str(program.get(key, "") or "")
                if key == "path" and not text:
                    text = "路径不可读（仍可按文件名匹配）"
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                if col == 0:
                    item.setData(Qt.ItemDataRole.UserRole, program)
                self.table.setItem(row, col, item)
        self.add_button.setEnabled(False)
        if items:
            self.table.selectRow(selected)
            # 过滤后原来就选中第 0 行时，Qt 不一定再次发送选择变化信号。
            self.add_button.setEnabled(self.selected_program() is not None)
        count = f'{len(items)} / {len(self._programs)}' if query else str(len(items))
        self.result_count.setText(f'{count} 个进程 · {self._updated} 已刷新')

    def selected_program(self):
        rows = self.table.selectionModel().selectedRows()
        if rows:
            item = self.table.item(rows[0].row(), 0)
            return deepcopy(item.data(Qt.ItemDataRole.UserRole)) if item is not None else None
        return None

    def _accept_selection(self):
        self._accept_program(self.selected_program())

    def _browse_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择游戏程序", "", "程序 (*.exe)")
        if path:
            self._accept_file(path)

    def _accept_file(self, path):
        if not _local_absolute_path(path) or not path.lower().endswith(".exe"):
            self.hint.setText("请选择本地 .exe 程序文件。")
            return
        self._accept_program({"exe": ntpath.basename(path), "path": path})

    def _accept_program(self, program):
        if program is not None:
            self.chosen_program = program
            self.accept()


class ProgramRuleDialog(_ProgramDialog):
    """为已选程序编辑匹配、延迟和弹窗设置。"""

    def __init__(self, rule=None, parent=None):
        super().__init__("program320RuleDialog", parent)
        self._original = deepcopy(rule or {})
        self._rule_id = self._original.get("id") or uuid.uuid4().hex
        self._exe_path = self._original.get("exe_path", "")
        self.setWindowTitle("编辑程序规则" if rule and rule.get("id") else "添加程序规则")
        self.resize(660, 460)
        layout = QVBoxLayout(self)
        layout.addWidget(SubtitleLabel("程序联动规则", self))
        self.exe_edit = LineEdit(self)
        self.exe_edit.setText(str(self._original.get("exe", "")))
        self.exe_edit.setReadOnly(True)
        layout.addWidget(self.exe_edit)
        self.launcher_hint = CaptionLabel("这可能是常驻启动器，建议选择真正的游戏程序，否则游戏退出后可能不会恢复。", self)
        self.launcher_hint.setWordWrap(True)
        layout.addWidget(self.launcher_hint)
        match_row = QHBoxLayout()
        self.name_match_radio = RadioButton("文件名匹配", self)
        self.path_match_radio = RadioButton("完整路径匹配", self)
        (self.path_match_radio if self._original.get("path") else self.name_match_radio).setChecked(True)
        match_row.addWidget(self.name_match_radio)
        match_row.addWidget(self.path_match_radio)
        match_row.addStretch(1)
        layout.addLayout(match_row)
        path_row = QHBoxLayout()
        self.path_edit = LineEdit(self)
        self.path_edit.setPlaceholderText("可选：游戏 .exe 的完整路径")
        self.path_edit.setText(str(self._original.get("path") or self._original.get("exe_path") or ""))
        self.browse_exe_button = PushButton("选择程序…", self)
        path_row.addWidget(self.path_edit, 1)
        path_row.addWidget(self.browse_exe_button)
        layout.addLayout(path_row)
        self.fallback_check = CheckBox("路径不可读时允许按文件名匹配（同名程序也会触发）", self)
        self.fallback_check.setChecked(bool(self._original.get("allow_name_fallback", True)))
        layout.addWidget(self.fallback_check)
        delays = QGridLayout()
        self.enter_spin = _DelaySpinBox(_integer(self._original.get("enter_ms"), 0), _MAX_ENTER_MS, self)
        self.exit_spin = _DelaySpinBox(_integer(self._original.get("exit_ms"), _DEFAULT_EXIT_MS), _MAX_EXIT_MS, self)
        self.enter_popup_check = CheckBox("显示切换弹窗", self)
        self.enter_popup_check.setAccessibleName("启动时显示切换弹窗")
        self.enter_popup_check.setChecked(bool(self._original.get("enter_popup", True)))
        self.exit_popup_check = CheckBox("显示切换弹窗", self)
        self.exit_popup_check.setAccessibleName("退出时显示切换弹窗")
        self.exit_popup_check.setChecked(bool(self._original.get("exit_popup", True)))
        delays.addWidget(BodyLabel("启动延迟", self), 0, 0)
        delays.addWidget(self.enter_spin, 0, 1)
        delays.addWidget(self.enter_popup_check, 0, 2)
        delays.addWidget(BodyLabel("退出延迟", self), 1, 0)
        delays.addWidget(self.exit_spin, 1, 1)
        delays.addWidget(self.exit_popup_check, 1, 2)
        delays.setColumnStretch(3, 1)
        layout.addLayout(delays)
        hint = CaptionLabel("添加规则后，游戏启动才会触发切换。要提前切换，请生成并使用 320Hz 桌面快捷方式。", self)
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.error_label = CaptionLabel("", self)
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet("color: #d83b01;")
        layout.addWidget(self.error_label)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.save_button = PrimaryPushButton("保存规则", self)
        cancel = PushButton("取消", self)
        buttons.addWidget(self.save_button)
        buttons.addWidget(cancel)
        layout.addLayout(buttons)
        self.exe_edit.textChanged.connect(self._update_launcher_hint)
        self.path_match_radio.toggled.connect(self._update_path_enabled)
        self.browse_exe_button.clicked.connect(self._browse_exe)
        self.save_button.clicked.connect(self._save)
        cancel.clicked.connect(self.reject)
        self._update_path_enabled()
        self._update_launcher_hint()

    def _update_path_enabled(self):
        full_path = self.path_match_radio.isChecked()
        self.path_edit.setEnabled(full_path)
        self.fallback_check.setVisible(full_path)

    def _update_launcher_hint(self):
        self.launcher_hint.setVisible(is_launcher(self.exe_edit.text().strip()))

    def _browse_exe(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择游戏程序", self.path_edit.text(), "程序 (*.exe)")
        if not path:
            return
        if not _local_absolute_path(path) or not path.lower().endswith(".exe"):
            self.error_label.setText("请选择本地 .exe 程序文件。")
            return
        self._exe_path = path
        self.exe_edit.setText(ntpath.basename(path))
        self.path_edit.setText(path)
        self.error_label.clear()

    def rule(self):
        result = deepcopy(self._original)
        exe = self.exe_edit.text().strip()
        if len(exe) <= 4 or not exe.lower().endswith(".exe") or exe != ntpath.basename(exe) or any(
                ord(char) < 32 or char in '<>:"/\\|?*' for char in exe):
            raise ValueError("请选择游戏本体的 .exe 文件。")
        full_path = self.path_match_radio.isChecked()
        path = self.path_edit.text().strip() if full_path else ""
        if full_path and (not _local_absolute_path(path) or ntpath.basename(path).casefold() != exe.casefold()):
            raise ValueError("锁定路径须为本地绝对路径，且文件名与上方程序一致。")
        rule_id = self._rule_id
        if not isinstance(rule_id, str) or not _RULE_ID.fullmatch(rule_id):
            raise ValueError("规则 ID 无效，请删除后重新添加。")
        result.update({
            "id": rule_id, "exe": exe, "path": path,
            "allow_name_fallback": self.fallback_check.isChecked(),
            "enter_ms": self.enter_spin.milliseconds(),
            "exit_ms": self.exit_spin.milliseconds(),
            "enter_popup": self.enter_popup_check.isChecked(),
            "exit_popup": self.exit_popup_check.isChecked(),
            "launch_target": self._original.get('launch_target', ''),
        })
        if self._exe_path or "exe_path" in result:
            result["exe_path"] = self._exe_path
        return result

    def _save(self):
        try:
            self.rule()
        except ValueError as error:
            self.error_label.setText(str(error))
            return
        self.accept()


def _integer(value, default):
    try:
        return int(value) if not isinstance(value, bool) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _delay_text(milliseconds, default):
    seconds = f"{_integer(milliseconds, default) / 1000:.3f}".rstrip("0").rstrip(".")
    return f"{seconds} 秒"


class _DelaySpinBox(DoubleSpinBox):
    def __init__(self, milliseconds, maximum_ms, parent):
        super().__init__(parent)
        self.setDecimals(3)
        self.setRange(0, maximum_ms / 1000)
        self.setSingleStep(0.1)
        self.setSuffix(" 秒")
        self.setValue(milliseconds / 1000)

    def textFromValue(self, value):
        text = super().textFromValue(value)
        locale = self.locale()
        decimal_point = locale.decimalPoint()
        if decimal_point in text:
            return text.rstrip(locale.zeroDigit()).rstrip(decimal_point)
        return text

    def milliseconds(self):
        return round(self.value() * 1000)


class Program320Card(SimpleCardWidget):
    """可先构造后 bind(controller)。refresh() 明确重读控制器最新配置。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("program320Card")
        self._controller = None
        self.create_shortcut_button = None
        self._rules = []
        self._dirty = False
        self._updating = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)
        title_row = QHBoxLayout()
        title_row.addWidget(SubtitleLabel("按程序自动切换 320Hz", self))
        title_row.addStretch(1)
        self.enabled_switch = SwitchButton(self)
        self.enabled_switch.setOnText("已启用")
        self.enabled_switch.setOffText("未启用")
        title_row.addWidget(self.enabled_switch)
        layout.addLayout(title_row)
        self.status_label = BodyLabel("等待联动控制器就绪", self)
        self.status_label.setObjectName("program320Status")
        self.status_label.setWordWrap(True)
        self.status_label.setContentsMargins(0, 6, 0, 6)
        layout.addWidget(self.status_label)
        hint = CaptionLabel("游戏启动时切换至 1080P 320Hz，所有游戏退出后恢复原显示模式。", self)
        hint.setWordWrap(True)
        layout.addWidget(hint)
        binding_row = QHBoxLayout()
        self.binding_label = CaptionLabel("显示器连接后自动识别", self)
        self.binding_label.setWordWrap(True)
        self.pair_button = PushButton("重新识别", self)
        self.pair_button.setToolTip("一般会自动识别当前已连接的显示器，无需点击。仅在需要手动刷新绑定时使用。")
        self.pause_button = PushButton("暂停联动", self)
        binding_row.addWidget(self.binding_label, 1)
        binding_row.addWidget(self.pair_button)
        binding_row.addWidget(self.pause_button)
        layout.addLayout(binding_row)

        self.pending_bar = QFrame(self)
        self.pending_bar.setObjectName("program320Pending")
        self.pending_bar.setStyleSheet("#program320Pending { background: rgba(255,185,0,45); border-radius: 6px; }")
        pending_layout = QVBoxLayout(self.pending_bar)
        pending_text = BodyLabel("有尚未确认的恢复记录，已暂停自动处理。请选择恢复 4K，或确认保持现状。", self.pending_bar)
        pending_text.setWordWrap(True)
        pending_layout.addWidget(pending_text)
        pending_row = QHBoxLayout()
        self.restore_button = PushButton("恢复 4K 160Hz", self.pending_bar)
        self.keep_button = PushButton("保持现状", self.pending_bar)
        pending_row.addWidget(self.restore_button)
        pending_row.addWidget(self.keep_button)
        pending_row.addStretch(1)
        pending_layout.addLayout(pending_row)
        layout.addWidget(self.pending_bar)
        self.pending_bar.hide()

        self.fix_bar = QFrame(self)
        fix_layout = QHBoxLayout(self.fix_bar)
        fix_layout.setContentsMargins(0, 0, 0, 0)
        fix_hint = CaptionLabel("显示器档位已切换，但 Windows 刷新率尚未匹配。", self.fix_bar)
        fix_hint.setWordWrap(True)
        self.fix_save_check = CheckBox("保存为 Windows 默认", self.fix_bar)
        self.fix_button = PushButton("修正刷新率", self.fix_bar)
        fix_layout.addWidget(fix_hint, 1)
        fix_layout.addWidget(self.fix_save_check)
        fix_layout.addWidget(self.fix_button)
        layout.addWidget(self.fix_bar)
        self.fix_bar.hide()

        self.rules_table = _table(self, ["程序", "匹配方式", "启动延迟", "退出延迟", "弹窗"])
        self.rules_table.horizontalHeader().setStretchLastSection(False)
        self.rules_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.rules_table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.rules_table.setMaximumHeight(230)
        self.rules_table.setObjectName("program320Rules")
        layout.addWidget(self.rules_table)
        rule_row = QHBoxLayout()
        self.add_button = PushButton("添加程序", self)
        self.edit_button = PushButton("编辑规则", self)
        self.delete_button = PushButton("删除规则", self)
        for button in (self.add_button, self.edit_button, self.delete_button):
            rule_row.addWidget(button)
        rule_row.addStretch(1)
        layout.addLayout(rule_row)
        name_hint = CaptionLabel("默认按文件名匹配，同名程序也会触发；可在规则中锁定完整路径。多程序同时运行时，全部退出才恢复。", self)
        name_hint.setWordWrap(True)
        layout.addWidget(name_hint)

        options = QGridLayout()
        options.addWidget(BodyLabel("空闲轮询间隔", self), 0, 0)
        self.poll_spin = SpinBox(self)
        self.poll_spin.setRange(150, 1000)
        self.poll_spin.setSuffix(" ms")
        options.addWidget(self.poll_spin, 0, 1)
        options.setColumnStretch(2, 1)
        layout.addLayout(options)
        self.force_restore_check = CheckBox("若启动前已是 320Hz，退出游戏时也切回 4K 160Hz", self)
        layout.addWidget(self.force_restore_check)
        self.chain_hint = CaptionLabel("时间段任务的 320Hz 规则将在当前时段任务链结束后切换，亮度等其他设置仍照常执行。", self)
        self.chain_hint.setWordWrap(True)
        layout.addWidget(self.chain_hint)
        self.wait_bar = QFrame(self)
        waiting = QHBoxLayout(self.wait_bar)
        waiting.setContentsMargins(0, 0, 0, 0)
        self.wait_label = BodyLabel('', self)
        self.wait_label.setWordWrap(True)
        self.cancel_wait_button = PushButton('取消等待并恢复', self)
        waiting.addWidget(self.wait_label, 1)
        waiting.addWidget(self.cancel_wait_button)
        layout.insertWidget(2, self.wait_bar)
        self.wait_bar.hide()
        save_row = QHBoxLayout()
        self.feedback_label = CaptionLabel("", self)
        self.feedback_label.setWordWrap(True)
        self.save_button = PrimaryPushButton("保存程序联动设置", self)
        save_row.addWidget(self.feedback_label, 1)
        save_row.addWidget(self.save_button)
        layout.addLayout(save_row)

        self.enabled_switch.checkedChanged.connect(self._mark_dirty)
        self.poll_spin.valueChanged.connect(self._mark_dirty)
        self.cancel_wait_button.clicked.connect(lambda: self._invoke('cancel_wait'))
        self.force_restore_check.toggled.connect(self._mark_dirty)
        self.rules_table.itemSelectionChanged.connect(self._selection_changed)
        self.rules_table.itemDoubleClicked.connect(lambda _item: self._edit_rule())
        self.save_button.clicked.connect(self.save)
        self.pair_button.clicked.connect(lambda: self._invoke("pair"))
        self.pause_button.clicked.connect(lambda: self._invoke("toggle_pause"))
        self.restore_button.clicked.connect(lambda: self._invoke("resolve", restore=True))
        self.keep_button.clicked.connect(lambda: self._invoke("resolve", restore=False))
        self.fix_button.clicked.connect(lambda: self._invoke("fix", save=self.fix_save_check.isChecked()))
        self.add_button.clicked.connect(self._add_running)
        self.edit_button.clicked.connect(self._edit_rule)
        self.delete_button.clicked.connect(self._delete_rule)
        self.refresh()

    def create_launch_card(self, parent):
        card = SimpleCardWidget(parent)
        card.setObjectName('program320LaunchCard')
        row = QHBoxLayout(card)
        row.setContentsMargins(20, 18, 20, 18)
        labels = QVBoxLayout()
        labels.addWidget(SubtitleLabel('预切启动', card))
        labels.addWidget(CaptionLabel('先切换至 320Hz，再启动游戏。', card))
        row.addLayout(labels, 1)
        self.create_shortcut_button = PushButton('创建快捷方式', card)
        self.create_shortcut_button.setEnabled(self._controller is not None)
        self.create_shortcut_button.clicked.connect(self._open_launch_dialog)
        row.addWidget(self.create_shortcut_button)
        return card

    def _open_launch_dialog(self):
        if self._controller is None:
            return
        dialog = LaunchShortcutDialog(self._controller, self.window())
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def bind(self, controller):
        if self._controller is not None:
            try:
                self._controller.status_changed.disconnect(self._on_status_changed)
                if hasattr(self._controller, 'wait_changed'):
                    self._controller.wait_changed.disconnect(self._on_wait)
            except (TypeError, RuntimeError):
                pass
        self._controller = controller
        if self.create_shortcut_button is not None:
            self.create_shortcut_button.setEnabled(controller is not None)
        if controller is not None:
            controller.status_changed.connect(self._on_status_changed)
            if hasattr(controller, 'wait_changed'):
                controller.wait_changed.connect(self._on_wait)
        self._on_wait(getattr(controller, 'wait_text', ''))
        self.refresh()
        config = self._config()
        self.status_label.setText(
            "等待联动控制器就绪" if controller is None else
            "联动已暂停" if config.get("paused", False) else
            "已启用，等待程序状态" if config.get("enabled", False) else "程序联动未启用")
        self.pending_bar.hide()
        self.fix_bar.hide()

    def _config(self):
        config = self._controller.config if self._controller is not None else load_settings().get("program_320", {})
        return deepcopy(config) if isinstance(config, dict) else {}

    def refresh(self):
        config = self._config()
        self._updating = True
        try:
            self.enabled_switch.setChecked(bool(config.get("enabled", False)))
            self.poll_spin.setValue(_integer(config.get("poll_ms"), 300))
            self.force_restore_check.setChecked(bool(config.get("force_restore", False)))
            rules = config.get("rules", [])
            self._rules = [rule for rule in rules if isinstance(rule, dict)] if isinstance(rules, list) else []
            self._original_paths = {r['id']: r.get('exe_path', '') for r in self._rules}
            legacy_exit_ms = min(_MAX_EXIT_MS, max(0, _integer(config.get("exit_ms"), _DEFAULT_EXIT_MS)))
            for rule in self._rules:
                rule.setdefault("exit_ms", legacy_exit_ms)
            self._render_rules(config.get("selected_id", ""))
        finally:
            self._updating = False
        self._dirty = False
        self.feedback_label.setText("")
        self._sync_binding(config)
        self._update_actions()

    def _sync_binding(self, config):
        serialno, model, source = (config.get(key, "") for key in ("serialno", "model", "source"))
        source_label = {"29": "DP (29)", "30": "USB-C (30)"}.get(str(source), "未确认输入源")
        self.binding_label.setText(f"已配对：{model} · {serialno} · {source_label}" if serialno else "显示器连接后自动识别")
        self.pause_button.setText("继续联动" if config.get("paused", False) else "暂停联动")

    def _on_status_changed(self, text, pending, fixable):
        # 只同步状态和绑定标签，不重建表格或覆盖尚未保存的控件值。
        self._sync_binding(self._config())
        self.status_label.setText(str(text))
        self.status_label.updateGeometry()
        self.status_label.update()
        QTimer.singleShot(0, self.status_label.repaint)
        self.pending_bar.setVisible(bool(pending))
        self.fix_bar.setVisible(bool(fixable))

    def _mark_dirty(self, *_args):
        if not self._updating:
            self._dirty = True
            self.feedback_label.setText("程序联动设置尚未保存。")

    def selected_rule(self):
        row = self.rules_table.currentRow()
        return self._rules[row] if 0 <= row < len(self._rules) else None

    def _on_wait(self, text):
        self.wait_label.setText(text)
        self.wait_bar.setVisible(bool(text))

    def _selection_changed(self):
        self._update_actions()
        self._mark_dirty()

    def _render_rules(self, selected_id=""):
        self.rules_table.setVisible(bool(self._rules))
        self.rules_table.setFixedHeight(min(220, 48 + 44 * len(self._rules)))
        self.rules_table.setRowCount(len(self._rules))
        selected_row = -1
        for row, rule in enumerate(self._rules):
            popups = (bool(rule.get("enter_popup", True)), bool(rule.get("exit_popup", True)))
            values = (rule.get("exe", ""), "完整路径" if rule.get("path") else "文件名",
                      _delay_text(rule.get("enter_ms"), 0), _delay_text(rule.get("exit_ms"), _DEFAULT_EXIT_MS),
                      _POPUP_LABELS[popups])
            for col, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setToolTip(str(rule.get("path") if col == 1 and rule.get("path") else value))
                self.rules_table.setItem(row, col, item)
            if rule.get("id") == selected_id:
                selected_row = row
        if self._rules:
            self.rules_table.selectRow(selected_row if selected_row >= 0 else 0)
        else:
            self.rules_table.setCurrentCell(-1, -1)

    def _update_actions(self):
        bound = self._controller is not None
        rule = self.selected_rule()
        for widget in (self.enabled_switch, self.save_button, self.pair_button, self.pause_button,
                       self.restore_button, self.keep_button, self.fix_button,
                       self.add_button):
            widget.setEnabled(bound)
        self.edit_button.setEnabled(bound and rule is not None)
        self.delete_button.setEnabled(bound and rule is not None)

    def _invoke(self, method, **kwargs):
        if self._controller is None:
            return False
        try:
            getattr(self._controller, method)(**kwargs)
            self._sync_binding(self._config())
            return True
        except Exception as error:
            self.feedback_label.setText(f"操作未完成：{error}")
            return False

    def save(self):
        if self._controller is None:
            return False
        # 以此刻 controller.config 为底；从不把旧 UI 副本中的绑定/暂停状态写回。
        config = self._config()
        rule = self.selected_rule()
        saved = {r['id']: r for r in config.get('rules', [])}
        config.update({
            "enabled": self.enabled_switch.isChecked(), "poll_ms": self.poll_spin.value(),
            "force_restore": self.force_restore_check.isChecked(),
            "rules": deepcopy(self._rules), "selected_id": rule.get("id", "") if rule else "",
        })
        try:
            for entry in config['rules']:
                # 预切弹窗可能已经更新了启动方式和自动找到的路径。
                current = saved.get(entry['id'])
                if current:
                    entry['launch_target'] = current.get('launch_target', '')
                    if (entry.get('exe_path', '') == self._original_paths.get(entry['id'])
                            and entry['exe'] == current['exe'] and 'exe_path' in current):
                        entry['exe_path'] = current['exe_path']
                p = entry.get('exe_path', '')
                if p and not (_local_absolute_path(p) and p.lower().endswith('.exe')):
                    entry['exe_path'] = ''
            if self._controller.configure(config) is False:
                self.feedback_label.setText('设置未保存，请检查上方状态提示。')
                return False
        except Exception as error:
            self.feedback_label.setText(f"保存失败：{error}")
            return False
        self.refresh()
        self.feedback_label.setText("程序联动设置已保存。")
        return True

    def _store_rule(self, rule, index=None):
        if index is None:
            self._rules.append(deepcopy(rule))
        else:
            self._rules[index] = deepcopy(rule)
        self._render_rules(rule["id"])
        self._mark_dirty()
        self._update_actions()

    def _edit_dialog(self, rule, index=None):
        dialog = ProgramRuleDialog(rule, self.window())
        try:
            if dialog.exec():
                self._store_rule(dialog.rule(), index)
        finally:
            dialog.deleteLater()

    def _add_running(self):
        dialog = RunningProgramDialog(self.window())
        try:
            if not dialog.exec():
                return
            program = dialog.chosen_program
        finally:
            dialog.deleteLater()
        if program:
            self._edit_dialog({"exe": program["exe"], "exe_path": str(program.get("path") or "")})

    def _edit_rule(self):
        rule = self.selected_rule()
        if rule:
            self._edit_dialog(rule, self.rules_table.currentRow())

    def _delete_rule(self):
        row = self.rules_table.currentRow()
        if 0 <= row < len(self._rules):
            self._rules.pop(row)
            self._render_rules()
            self._mark_dirty()
            self._update_actions()


class LaunchShortcutDialog(_ProgramDialog):
    def __init__(self, controller, parent=None):
        super().__init__('program320LaunchDialog', parent)
        self._controller = controller
        self._rules = deepcopy(controller.config.get('rules', []))
        self._custom = {r['id'] for r in self._rules if r.get('launch_target')}
        self.setWindowTitle('创建预切启动快捷方式')
        self.resize(610, 390)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)
        self._lookup = None
        self._lookup_timer = QTimer(self)
        self._lookup_timer.setInterval(50)
        self._lookup_timer.timeout.connect(self._poll_lookup)
        layout.addWidget(SubtitleLabel('创建预切启动快捷方式', self))
        hint = CaptionLabel('使用生成的快捷方式时，工具箱会先切换至 320Hz，确认切换成功后再启动游戏。', self)
        hint.setWordWrap(True)
        layout.addWidget(hint)
        grid = QGridLayout()
        self.game_combo = ComboBox(self)
        self.game_combo.setPlaceholderText('请选择游戏' if self._rules else '请先添加并保存程序规则')
        metrics = self.game_combo.fontMetrics()
        for rule in self._rules:
            label = rule['exe'] + (' · ' + rule['path'] if rule.get('path') else '')
            self.game_combo.addItem(metrics.elidedText(label, Qt.TextElideMode.ElideMiddle, 380))
        self.game_combo.setCurrentIndex(-1)
        self.game_combo.setEnabled(bool(self._rules))
        self.launch_edit = LaunchTargetEdit(self)
        self.launch_edit.setPlaceholderText('选择或拖入游戏快捷方式…')
        self.browse_target_button = PushButton('浏览…', self)
        self.direct_radio = RadioButton('直接启动游戏', self)
        self.shortcut_radio = RadioButton('通过快捷方式启动（适用于战网、Steam 等平台）', self)
        grid.addWidget(BodyLabel('选择游戏', self), 0, 0)
        grid.addWidget(self.game_combo, 0, 1, 1, 2)
        grid.addWidget(BodyLabel('启动方式', self), 1, 0)
        grid.addWidget(self.direct_radio, 1, 1, 1, 2)
        grid.addWidget(self.shortcut_radio, 2, 1, 1, 2)
        grid.addWidget(self.launch_edit, 3, 1)
        grid.addWidget(self.browse_target_button, 3, 2)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        self.exe_path_label = CaptionLabel('', self)
        self.exe_path_label.setWordWrap(True)
        layout.addWidget(self.exe_path_label)
        launch_row = QHBoxLayout()
        launch_row.addWidget(BodyLabel('等待游戏启动', self))
        self.wait_spin = SpinBox(self)
        self.wait_spin.setRange(0, 86400)
        self.wait_spin.setSpecialValueText('无限等待')
        self.wait_spin.setSuffix(' 秒')
        self.wait_spin.setValue(_integer(controller.config.get('launch_wait_s'), 180))
        launch_row.addWidget(self.wait_spin)
        launch_row.addWidget(CaptionLabel('所有游戏通用，0 表示无限等待', self))
        launch_row.addStretch(1)
        layout.addLayout(launch_row)
        self.feedback_label = CaptionLabel('', self)
        self.feedback_label.setWordWrap(True)
        layout.addWidget(self.feedback_label, 1)
        buttons = QHBoxLayout()
        self.shortcut_button = PrimaryPushButton('生成桌面快捷方式', self)
        self.cancel_button = PushButton('取消', self)
        buttons.addStretch(1)
        buttons.addWidget(self.shortcut_button)
        buttons.addWidget(self.cancel_button)
        layout.addLayout(buttons)
        self.game_combo.currentIndexChanged.connect(self._select_game)
        self.launch_edit.textChanged.connect(self._change_target)
        self.shortcut_radio.toggled.connect(self._change_launch_mode)
        self.browse_target_button.clicked.connect(self._browse_target)
        self.shortcut_button.clicked.connect(self._shortcut)
        self.cancel_button.clicked.connect(self.reject)
        self.finished.connect(self._cancel_lookup)
        self._select_game()

    def selected_rule(self):
        index = self.game_combo.currentIndex()
        return self._rules[index] if 0 <= index < len(self._rules) else None

    def _cancel_lookup(self):
        self._lookup_timer.stop()
        self._lookup = None

    def _select_game(self):
        rule = self.selected_rule()
        self.game_combo.setToolTip((rule.get('path') or rule['exe']) if rule else '')
        custom = bool(rule and rule['id'] in self._custom)
        (self.shortcut_radio if custom else self.direct_radio).setChecked(True)
        self.launch_edit.setText(rule.get('launch_target', '') if rule else '')
        self._change_launch_mode(custom)

    def _change_launch_mode(self, custom):
        self._cancel_lookup()
        rule = self.selected_rule()
        if rule:
            if custom:
                self._custom.add(rule['id'])
            else:
                self._custom.discard(rule['id'])
        self.launch_edit.setVisible(custom)
        self.browse_target_button.setVisible(custom)
        self._update_actions()
        self._update_launch_preview()

    def _update_actions(self):
        selected = self.selected_rule() is not None
        self.direct_radio.setEnabled(selected)
        self.shortcut_radio.setEnabled(selected)
        self.shortcut_button.setEnabled(selected and sys.platform == 'win32' and self._lookup is None)

    def _change_target(self, text):
        rule = self.selected_rule()
        if rule and self.shortcut_radio.isChecked():
            rule['launch_target'] = text.strip()
            self._update_launch_preview()

    def _browse_target(self):
        target = pick_launch_target(self)
        if target:
            self.launch_edit.setText(target)

    def _update_launch_preview(self):
        rule = self.selected_rule()
        self.feedback_label.clear()
        self.cancel_button.setText('取消')
        if not rule:
            self.exe_path_label.setText('仅列出已保存的程序规则。' if self._rules else '请先在自动切换卡片添加程序并保存设置。')
            self.exe_path_label.setToolTip('')
            return
        if self.shortcut_radio.isChecked():
            target = rule.get('launch_target', '')
            self.exe_path_label.setText(f"将通过「{ntpath.basename(target)}」启动游戏" if target else '')
            self.exe_path_label.setToolTip(target)
            return
        path = rule.get('exe_path') or rule.get('path') or ''
        self.exe_path_label.setText(f"将直接启动 {rule['exe']}")
        self.exe_path_label.setToolTip(path)

    def _shortcut(self):
        rule = self.selected_rule()
        if self._lookup is not None or not rule:
            return
        if self.shortcut_radio.isChecked():
            try:
                target = validate_launch_target(rule.get('launch_target', ''))
            except ValueError as error:
                self.feedback_label.setText(str(error))
                return
            if not target:
                self.feedback_label.setText('请选择快捷方式，或改为直接启动游戏。')
                return
            self._finish_shortcut(rule, '', target)
            return
        known = rule.get('exe_path') or rule.get('path') or ''
        if not known:
            exe = rule['exe']
            result = Future()

            def locate():
                try:
                    result.set_result(win_processes.find_exe_location(exe))
                except Exception as error:
                    result.set_exception(error)

            self.feedback_label.setText(f"正在电脑上查找 {exe}…")
            self._lookup = (rule, deepcopy(rule), result, monotonic() + 10)
            self._update_actions()
            self._lookup_timer.start()
            try:
                threading.Thread(target=locate, daemon=True, name='program320-locate').start()
            except RuntimeError as error:
                result.set_exception(error)
            return
        self._finish_shortcut(rule, known)

    def _poll_lookup(self):
        if self._lookup is None:
            return
        rule, snapshot, result, deadline = self._lookup
        changed = rule is not self.selected_rule() or rule != snapshot or self.shortcut_radio.isChecked()
        if not changed and not result.done() and monotonic() < deadline:
            return
        self._lookup_timer.stop()
        self._lookup = None
        self._update_actions()
        if changed:
            self.feedback_label.setText('游戏或启动方式已更改，请重新生成快捷方式。')
            return
        try:
            known = result.result(timeout=0)
        except Exception:
            # 超时或读取失败仍可手动选文件，迟到的结果不会再触发保存。
            known = ''
        self._finish_shortcut(rule, known)

    def _finish_shortcut(self, rule, known, target=''):
        if not target and not known:
            self.feedback_label.setText(f"请选择 {rule['exe']} 的程序文件。")
            chosen, _ = QFileDialog.getOpenFileName(
                self, f"电脑里没自动找到 {rule['exe']}，请手动选一次它的程序文件", "", "程序 (*.exe)")
            if not chosen:
                self.feedback_label.setText('未选择程序文件，没有生成快捷方式。')
                return
            known = chosen
        if known and not (_local_absolute_path(known) and known.lower().endswith('.exe')):
            self.feedback_label.setText('请选择本地 .exe 程序文件。')
            return
        desktop = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DesktopLocation)
        # exe 来自文件名，但仍去除文件系统保留字符，避免更改默认保存目录。
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", ntpath.splitext(rule.get("exe", "游戏"))[0])
        path, _ = QFileDialog.getSaveFileName(
            self, "生成 320Hz 启动快捷方式", os.path.join(desktop, f"{name} - 320Hz 启动.lnk"), "快捷方式 (*.lnk)")
        if not path:
            self.feedback_label.setText('已取消生成快捷方式。')
            return
        config = deepcopy(self._controller.config)
        saved = next((r for r in config['rules'] if r['id'] == rule['id']), None)
        if not saved or saved['exe'] != rule['exe'] or saved.get('path') != rule.get('path'):
            self.feedback_label.setText('程序规则已更改，请重新打开此窗口。')
            return
        saved['launch_target'] = target
        if known and not saved.get('exe_path'):
            saved['exe_path'] = known
        config['launch_wait_s'] = self.wait_spin.value()
        try:
            _validate_shortcut(path, saved)
            if self._controller.configure(config) is False:
                self.feedback_label.setText('启动设置未保存，未生成快捷方式。')
                return
        except Exception as error:
            self.feedback_label.setText(f'启动设置保存失败：{error}')
            return
        if known:
            rule['exe_path'] = saved['exe_path']
            self._update_launch_preview()
        try:
            create_game_shortcut(path, saved)
        except Exception as error:
            self.feedback_label.setText(f"启动设置已保存，快捷方式未生成：{error}")
            return
        self.cancel_button.setText('关闭')
        detail = target or saved.get('exe_path') or saved.get('path') or saved.get('exe')
        self.feedback_label.setText(f"快捷方式已生成，将启动：{detail}（请保持本版 Toolbox 位置不变）")


__all__ = ["Program320Card", "ProgramRuleDialog", "RunningProgramDialog", "LaunchShortcutDialog", "PROGRAM320_HOTKEY_ACTIONS",
           "create_game_shortcut", "validate_launch_target"]
