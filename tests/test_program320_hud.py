"""程序联动悬浮窗的离屏交互测试。"""

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QEvent, QPointF, QRect, Qt
from PyQt6.QtGui import QEnterEvent
from PyQt6.QtTest import QSignalSpy, QTest
from PyQt6.QtWidgets import QAbstractButton, QApplication

from mimonitor_toolbox.program320_hud import Program320Hud
from mimonitor_toolbox.widgets import OsdHud


class Program320HudTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if cls.app.platformName() != "offscreen":
            raise unittest.SkipTest("HUD tests require the offscreen Qt platform")

    def setUp(self):
        self.hud = Program320Hud()
        self.events = []
        self.hud.proceed.connect(lambda: self._record("proceed"))
        self.hud.cancelled.connect(lambda: self._record("cancelled"))
        self.buttons = {
            button.text(): button for button in self.hud.findChildren(QAbstractButton)
        }

    def tearDown(self):
        self.hud.stop()
        self.hud.deleteLater()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def _record(self, signal):
        self.events.append((signal, self.hud.isVisible(), self.hud.remaining_seconds()))

    def _enter(self):
        surface = self.hud._surface
        local = surface.rect().center()
        event = QEnterEvent(QPointF(local), QPointF(surface.mapToParent(local)), QPointF(surface.mapToGlobal(local)))
        self.app.sendEvent(surface, event)

    def _leave(self):
        self.app.sendEvent(self.hud._surface, QEvent(QEvent.Type.Leave))

    def test_countdown_advances_and_hides_before_proceed(self):
        proceed = QSignalSpy(self.hud.proceed)
        self.hud.show_countdown("即将切换", "320 Hz", 0.6)
        self.assertTrue(self.hud.isVisible())
        self.assertTrue(self.hud.countdown_bar.isVisible())
        self.assertEqual(self.hud.title_lbl.text(), "即将切换 · 1 秒")
        self.assertEqual(self.hud.val_lbl.text(), "320 Hz")
        self.assertFalse(any(button.isVisible() for button in self.buttons.values()))
        QTest.qWait(80)
        self.assertTrue(0 < self.hud.remaining_seconds() < 0.6)
        self.assertTrue(0 < self.hud.countdown_bar.get_progress() < 1)
        self.assertTrue(proceed.wait(1500))
        self.assertEqual(list(proceed), [[]])
        self.assertEqual(self.events, [("proceed", False, 0.0)])

    def test_tenth_of_a_second_has_no_extra_hold(self):
        proceed = QSignalSpy(self.hud.proceed)
        self.hud.show_countdown("即将切换", "320 Hz", 0.1)
        self.assertEqual(self.hud._countdown.duration(), 100)
        self.assertTrue(proceed.wait(1000))
        self.assertEqual(self.events, [("proceed", False, 0.0)])

    def test_title_retains_rounded_seconds_and_pause_even_when_elided(self):
        title = "游戏启动时切换显示模式" * 20 + "（测试）"
        self.hud.show_countdown(title, "320 Hz", 2.3)
        visible_title = self.hud.title_lbl.text()
        self.assertIn("…", visible_title)
        self.assertTrue(visible_title.endswith("（测试） · 3 秒"))

        self.hud._countdown.setCurrentTime(500)
        self.assertTrue(self.hud.title_lbl.text().endswith(" · 2 秒"))
        self._enter()
        self.assertTrue(self.hud.title_lbl.text().endswith(" · 已暂停（剩余 2 秒）"))
        self._leave()
        self.assertTrue(self.hud.title_lbl.text().endswith(" · 2 秒"))

    def test_hover_freezes_remaining_time_and_leave_resumes(self):
        proceed = QSignalSpy(self.hud.proceed)
        self.hud.show_countdown("返回", "160 Hz", 0.4)
        QTest.qWait(60)
        before = self.hud.geometry().topLeft()
        self._enter()
        self.assertTrue(self.hud.is_paused())
        self.assertEqual(self.hud.geometry().topLeft(), before)
        self.assertEqual(set(self.buttons), {"取消切换", "立即切换"})
        self.assertTrue(all(button.isVisible() for button in self.buttons.values()))
        remaining = self.hud.remaining_seconds()
        progress = self.hud.countdown_bar.get_progress()
        QTest.qWait(450)
        self.assertEqual(self.hud.remaining_seconds(), remaining)
        self.assertEqual(self.hud.countdown_bar.get_progress(), progress)
        self.assertEqual(self.events, [])

        self._leave()
        self.assertFalse(self.hud.is_paused())
        self.assertTrue(self.hud._actions.isVisible())
        self.assertTrue(QSignalSpy(self.hud._fade.finished).wait(500))
        self.assertFalse(any(button.isVisible() for button in self.buttons.values()))
        self.assertTrue(proceed.wait(1500))
        self.assertEqual(self.events, [("proceed", False, 0.0)])

    def test_hover_buttons_finish_once_and_clear_before_callback(self):
        proceed = QSignalSpy(self.hud.proceed)
        cancelled = QSignalSpy(self.hud.cancelled)
        for text in ("取消切换", "立即切换"):
            self.hud.show_countdown("即将切换", "320 Hz", 0.3)
            self._enter()
            self.hud._expand.setCurrentTime(180)
            self.hud._fade.setCurrentTime(150)
            QTest.mouseClick(self.buttons[text], Qt.MouseButton.LeftButton)
            self.assertFalse(self.hud.is_paused())
        QTest.qWait(350)
        self.assertEqual(list(proceed), [[]])
        self.assertEqual(list(cancelled), [[]])
        self.assertEqual(self.events, [("cancelled", False, 0.0), ("proceed", False, 0.0)])

    def test_hover_reverses_in_place_and_keeps_shortcut_bar_identical(self):
        other = OsdHud()
        self.addCleanup(other.deleteLater)
        self.addCleanup(other.hide)
        with patch('mimonitor_toolbox.widgets.user32', None):
            other.show_hud('背光', '65', countdown=6)
        hud = self.hud
        hud.show_countdown('游戏退出', '160 Hz', 6)
        other.countdown_bar._anim.pause()
        other.countdown_bar._anim.setCurrentTime(2400)
        hud._countdown.setCurrentTime(2400)
        self.assertEqual(other.frame.geometry(), QRect(24, 20, 360, 112))
        self.assertEqual(other.countdown_bar.geometry(), QRect(26, 88, 308, 5))
        self.assertEqual(hud.frame.geometry(), other.frame.geometry())
        self.assertEqual(hud.pos(), other.pos())
        self._enter()
        self.assertEqual((hud._expand.duration(), hud._fade.duration()), (180, 150))
        self.assertEqual(hud._actions.y(), 109)
        hud._expand.setCurrentTime(60)
        hud._fade.setCurrentTime(60)
        height, opacity = hud.frame.height(), hud._opacity.opacity()
        self.assertTrue(112 < height < 156)
        self.assertTrue(0 < opacity < 1)
        changes = QSignalSpy(hud._expand.valueChanged)
        self._leave()
        self.assertFalse(len(changes))
        self.assertEqual((hud.frame.height(), hud._opacity.opacity()), (height, opacity))
        hud._expand.setCurrentTime(80)
        hud._fade.setCurrentTime(80)
        height, opacity = hud.frame.height(), hud._opacity.opacity()
        self._enter()
        self.assertEqual((hud.frame.height(), hud._opacity.opacity()), (height, opacity))
        hud._expand.setCurrentTime(180)
        hud._fade.setCurrentTime(150)
        self.assertEqual((hud.frame.height(), hud._actions.y(), hud._opacity.opacity()), (156, 105, 1))
        for widget in ('title_lbl', 'val_lbl', 'countdown_bar'):
            self.assertEqual(getattr(hud, widget).geometry(), getattr(other, widget).geometry())
        self.assertEqual(hud.countdown_bar.grab().toImage(), other.countdown_bar.grab().toImage())
        self._leave()
        self.assertEqual((hud._expand.duration(), hud._fade.duration()), (150, 150))

    def test_shadow_is_transparent_at_edges_and_hover_is_card_only(self):
        hud = self.hud
        for dark in (True, False):
            with patch('mimonitor_toolbox.widgets.isDarkTheme', return_value=dark):
                hud.show_countdown('游戏启动', '320 Hz', 6)
                self.app.sendEvent(hud, QEnterEvent(QPointF(8, 8), QPointF(8, 8), QPointF()))
                self.assertFalse(hud.is_paused())
                self._enter()
                for t in (0, 60, 180):
                    hud._expand.setCurrentTime(t)
                    hud._fade.setCurrentTime(t)
                    self.assertEqual(hud.frame.geometry(), hud._surface.geometry())
                    image = hud.grab().toImage()
                    for x in (0, image.width() - 1):
                        for y in (0, image.height() - 1):
                            self.assertEqual(image.pixelColor(x, y).alpha(), 0)
                    self.assertEqual(hud.countdown_bar.geometry(), QRect(26, 88, 308, 5))
                scale = image.devicePixelRatio()
                self.assertEqual(image.pixelColor(round(250 * scale), round(140 * scale)).name(), '#6944dc')

    def test_switching_replaces_hover_and_is_not_interactive(self):
        hud = self.hud
        hud.show_countdown('启动', '320 Hz', 6)
        self._enter()
        hud._expand.setCurrentTime(80)
        hud.show_switching('游戏启动', '正在切换至 1080P 320Hz')
        self._enter()
        self.assertTrue(hud.isVisible())
        self.assertTrue(hud.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        self.assertEqual(hud.frame.height(), 112)
        self.assertEqual(hud.title_lbl.text(), '游戏启动')
        self.assertFalse(hud._actions.isVisible() or hud.countdown_bar.isVisible())
        self.assertEqual(hud.timer.interval(), 12000)
        hud.show_result('完成', '320 Hz')
        self.assertEqual(hud.timer.interval(), 3000)
        self.assertEqual(self.events, [])

    def test_stop_and_close_clear_without_signals(self):
        self.hud.show_countdown("即将切换", "320 Hz", 0.2)
        self._enter()
        self.hud.stop()
        self.assertFalse(self.hud.isVisible())
        self.assertFalse(self.hud.is_paused())
        self.assertEqual(self.hud.remaining_seconds(), 0.0)

        self.hud.show_countdown("即将切换", "320 Hz", 0.2)
        self.hud.close()
        QTest.qWait(250)
        self.assertEqual(self.events, [])

    def test_stop_also_clears_a_pending_timer_when_already_hidden(self):
        self.hud.timer.start(200)
        self.hud.stop()
        self.assertFalse(self.hud.timer.isActive())
        self.assertFalse(self.hud.isVisible())
        self.assertEqual(self.events, [])

    def test_zero_delay_proceeds_with_hud_already_hidden(self):
        self.hud.show_countdown("即将切换", "320 Hz", 0.5)
        self.hud.show_countdown("立即切换", "160 Hz", 0.0)
        self.assertEqual(self.events, [("proceed", False, 0.0)])

    def test_result_stays_three_seconds_then_fades(self):
        fade_finished = QSignalSpy(self.hud.anim.finished)
        self.hud.show_countdown("即将切换", "320 Hz", 0.2)
        self.hud.show_result("已切换", "320 Hz")
        self.assertTrue(self.hud.isVisible())
        self.assertEqual(self.hud.title_lbl.text(), "已切换")
        self.assertFalse(self.hud.countdown_bar.isVisible())
        self.assertFalse(any(button.isVisible() for button in self.buttons.values()))
        self.assertEqual(self.hud.timer.interval(), 3000)
        self.assertTrue(self.hud.timer.isActive())
        self.assertTrue(fade_finished.wait(4500))
        self.assertFalse(self.hud.isVisible())
        self.assertEqual(self.events, [])

    def test_new_countdown_cancels_result_fade(self):
        self.hud.show_result("已切换", "320 Hz")
        self.hud.hide_smooth()
        QTest.qWait(50)
        self.hud.show_countdown("即将恢复", "160 Hz", 1.0)
        QTest.qWait(270)
        self.assertTrue(self.hud.isVisible())
        self.assertEqual(self.hud.windowOpacity(), 1.0)
        self.assertFalse(self.hud.timer.isActive())
        self.assertEqual(self.events, [])

    def test_window_and_buttons_use_no_activation_and_no_focus_flags(self):
        self.assertTrue(self.hud.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
        self.assertTrue(self.hud.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
        self.assertFalse(self.hud.testAttribute(Qt.WidgetAttribute.WA_QuitOnClose))
        self.hud.show_countdown("即将切换", "320 Hz", 1.0)
        self.assertFalse(self.hud.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        for button in self.buttons.values():
            self.assertEqual(button.focusPolicy(), Qt.FocusPolicy.NoFocus)
        self.hud.show_result("已切换", "320 Hz")
        self.assertTrue(self.hud.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
