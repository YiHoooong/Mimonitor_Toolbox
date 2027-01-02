"""程序联动的倒计时和切换结果悬浮窗。"""

from math import ceil

from PyQt6.QtCore import QAbstractAnimation, QEasingCurve, QEvent, QSignalBlocker, Qt, QVariantAnimation, pyqtSignal
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import QApplication, QGraphicsOpacityEffect, QHBoxLayout, QWidget
from qfluentwidgets import PrimaryPushButton, PushButton

from .widgets import OsdHud


class Program320Hud(OsdHud):
    _EXTRA_HEIGHT = 44
    proceed = pyqtSignal()
    cancelled = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.title_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.val_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)

        # 与投影卡片同级，避免嵌套图形效果。仅此区域接收悬停，外圈阴影不暂停。
        self._surface = QWidget(self)
        self._surface.setGeometry(self.frame.geometry())
        self._actions = QWidget(self._surface)
        actions_layout = QHBoxLayout(self._actions)
        actions_layout.setContentsMargins(0, 0, 0, 0)
        actions_layout.setSpacing(10)
        cancel = PushButton("取消切换", self._actions)
        proceed = PrimaryPushButton("立即切换", self._actions)
        proceed.setStyleSheet("QPushButton { background: #6944dc; color: white; border: 0;"
                              " border-radius: 6px; padding: 5px; }"
                              "QPushButton:hover { background: #7551eb; }"
                              "QPushButton:pressed { background: #5937c4; }")
        for button in (cancel, proceed):
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            actions_layout.addWidget(button, 1)
        cancel.clicked.connect(self._cancel)
        proceed.clicked.connect(self._proceed)
        self._opacity = QGraphicsOpacityEffect(self._actions)
        self._opacity.setOpacity(0)
        self._actions.setGraphicsEffect(self._opacity)
        self._actions.hide()
        self._expand = QVariantAnimation(self)
        self._expand.valueChanged.connect(self._resize_card)
        self._fade = QVariantAnimation(self)
        self._fade.valueChanged.connect(self._position_actions)
        self._fade.finished.connect(self._finish_fade)

        # 进度、暂停和完成信号共用进度条的线性动画。
        self._title = ""
        self._title_suffix = None
        self._countdown = self.countdown_bar._anim
        self._countdown.valueChanged.connect(self._update_title)
        self._countdown.finished.connect(self._proceed)
        self._surface.installEventFilter(self)
        QApplication.instance().aboutToQuit.connect(self.stop)

    def show_countdown(self, title: str, value: str, seconds: float) -> None:
        duration_ms = ceil(seconds * 1000)
        self.stop()
        if duration_ms <= 0:
            self.proceed.emit()
            return

        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        self.countdown_bar.show()
        self.countdown_bar.start(duration_ms)
        self._show_card(title, value)
        # 连续显示时，上一轮的 Leave 事件可能尚未送达。
        if self._surface.underMouse() and self.frame.geometry().contains(self.mapFromGlobal(QCursor.pos())):
            self._pause_countdown()

    def remaining_seconds(self) -> float:
        if self._countdown.state() == QAbstractAnimation.State.Stopped:
            return 0.0
        return (self._countdown.duration() - self._countdown.currentTime()) / 1000

    def is_paused(self) -> bool:
        return self._countdown.state() == QAbstractAnimation.State.Paused

    def show_result(self, title: str, value: str) -> None:
        self._show_notice(title, value, 3000)

    def show_switching(self, title: str, value: str) -> None:
        self._show_notice(title, value, 12000)

    def _show_notice(self, title, value, timeout_ms):
        self.stop()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._show_card(title, value)
        self.timer.start(timeout_ms)

    def stop(self) -> None:
        """收起悬浮窗，并清理动画与计时器。"""
        if self.isVisible():
            self.hide()
        else:
            self._clear_pending()

    def hideEvent(self, event):
        self._clear_pending()
        super().hideEvent(event)

    def _clear_pending(self):
        self.timer.stop()
        self.anim.stop()
        self.end_countdown()
        self._expand.stop()
        self._fade.stop()
        self._actions.hide()
        self._opacity.setOpacity(0)
        self._resize_card(0)

    def eventFilter(self, source, event):
        if source is self._surface:
            if event.type() == QEvent.Type.Enter:
                self._pause_countdown()
            elif event.type() == QEvent.Type.Leave and self.is_paused():
                self._countdown.resume()
                self._set_actions_visible(False)
                self._update_title()
        return super().eventFilter(source, event)

    def _pause_countdown(self):
        if self._countdown.state() == QAbstractAnimation.State.Running:
            self._countdown.pause()
            self._set_actions_visible(True)
            self._update_title()

    def _set_actions_visible(self, visible):
        if visible:
            self._position_actions(self._opacity.opacity())
            self._actions.show()
        # 快速进出时从当前帧反转，按剩余距离缩短时长。
        for animation, start, end, duration in (
                (self._expand, (self.frame.height() - self._hud_size.height()) / self._EXTRA_HEIGHT,
                 float(visible), 180 if visible else 150),
                (self._fade, self._opacity.opacity(), float(visible), 150)):
            # 修改时长和曲线时 Qt 会按旧时间重算数次，不能把中间值传给窗口。
            with QSignalBlocker(animation):
                animation.stop()
                animation.setDuration(max(1, round(duration * abs(end - start))))
                animation.setEasingCurve(QEasingCurve.Type.OutCubic if visible else QEasingCurve.Type.InCubic)
                animation.setStartValue(start)
                animation.setEndValue(end)
                animation.start()

    def _resize_card(self, progress):
        extra = round(self._EXTRA_HEIGHT * progress)
        height = self._hud_size.height() + extra
        self.setFixedHeight(self.SHADOW_TOP + height + self.SHADOW_BOTTOM)
        # 将新增高度全部留在进度条下方，文字和进度条不参与重排。
        self.frame.layout().setContentsMargins(self.CONTENT_MARGIN_X, self.CONTENT_MARGIN_Y,
                                               self.CONTENT_MARGIN_X, self.CONTENT_MARGIN_Y + extra)
        self.frame.resize(self._hud_size.width(), height)
        self._surface.setGeometry(self.frame.geometry())

    def _position_actions(self, opacity):
        self._opacity.setOpacity(opacity)
        bar = self.countdown_bar.geometry()
        self._actions.setGeometry(bar.x(), 105 + round(4 * (1 - opacity)), bar.width(), 32)

    def _finish_fade(self):
        if not self.is_paused():
            self._actions.hide()

    def _show_card(self, title, value):
        self._title = title
        self._title_suffix = None
        self.val_lbl.setText(value)
        self._apply_style()
        self._update_title()
        if self.windowOpacity() < 1.0:
            self.setWindowOpacity(1.0)
        self.move(*self._target_pos())
        self.show()
        self.raise_()

    def _update_title(self):
        suffix = ""
        if self._countdown.state() != QAbstractAnimation.State.Stopped:
            seconds = ceil(self.remaining_seconds())
            suffix = f" · 已暂停（剩余 {seconds} 秒）" if self.is_paused() else f" · {seconds} 秒"
        if suffix == self._title_suffix:
            return
        self._title_suffix = suffix

        margins = self.frame.layout().contentsMargins()
        metrics = self.title_lbl.fontMetrics()
        title_width = self.frame.contentsRect().width() - margins.left() - margins.right()
        available = max(0, title_width - metrics.horizontalAdvance(suffix))
        title = metrics.elidedText(self._title, Qt.TextElideMode.ElideMiddle, available)
        self.title_lbl.setText(title + suffix)

    def _proceed(self):
        self._finish(self.proceed)

    def _cancel(self):
        self._finish(self.cancelled)

    def _finish(self, signal):
        if self.countdown_bar.isVisible():
            self.stop()
            signal.emit()
