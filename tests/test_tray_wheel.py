import ctypes
import unittest

from PyQt6.QtCore import QPoint, QRect

from mimonitor_toolbox import tray_wheel


class FakeUser32:
    """替代 user32：记录 SetWindowsHookExW / CallNextHookEx / UnhookWindowsHookEx。"""

    def __init__(self, handle=0x1234, hook_result=None):
        self.handle = handle
        self.hook_result = handle if hook_result is None else hook_result
        self.hook_calls = []
        self.proc = None
        self.unhook_calls = []
        self.next_calls = []
        self.next_result = 42

    def SetWindowsHookExW(self, id_hook, proc, module, thread_id):
        self.hook_calls.append((id_hook, proc, module, thread_id))
        self.proc = proc
        return self.hook_result

    def UnhookWindowsHookEx(self, hook):
        self.unhook_calls.append(hook)
        return 1

    def CallNextHookEx(self, hook, n_code, w_param, l_param):
        self.next_calls.append((hook, n_code, w_param, l_param))
        return self.next_result


def _event(x, y, delta, low_word=0):
    event = tray_wheel._MSLLHOOKSTRUCT()
    event.pt.x = x
    event.pt.y = y
    event.mouseData = ((int(delta) & 0xFFFF) << 16) | low_word
    return event


def _make_hook(calls, fake=None, rect=None):
    fake = fake or FakeUser32()
    state = {"rect": rect if rect is not None else QRect(100, 100, 32, 32)}
    hook = tray_wheel.TrayWheelHook(lambda: state["rect"], calls.append, user32=fake)
    return hook, fake, state


class SplitWheelStepsTests(unittest.TestCase):
    def test_full_notches(self):
        self.assertEqual(tray_wheel.split_wheel_steps(0, 120), (1, 0))
        self.assertEqual(tray_wheel.split_wheel_steps(0, -120), (-1, 0))
        self.assertEqual(tray_wheel.split_wheel_steps(0, 240), (2, 0))
        self.assertEqual(tray_wheel.split_wheel_steps(0, -240), (-2, 0))

    def test_partial_deltas_accumulate(self):
        self.assertEqual(tray_wheel.split_wheel_steps(0, 119), (0, 119))
        self.assertEqual(tray_wheel.split_wheel_steps(119, 1), (1, 0))
        self.assertEqual(tray_wheel.split_wheel_steps(0, -60), (0, -60))
        self.assertEqual(tray_wheel.split_wheel_steps(-60, -60), (-1, 0))

    def test_partial_delta_crossing_notch_uses_truncation_toward_zero(self):
        self.assertEqual(tray_wheel.split_wheel_steps(100, -120), (0, -20))
        self.assertEqual(tray_wheel.split_wheel_steps(60, -120), (0, -60))
        self.assertEqual(tray_wheel.split_wheel_steps(119, 240), (2, 119))


class TrayWheelHookTests(unittest.TestCase):
    def test_install_registers_low_level_mouse_hook_and_uninstall_releases_it(self):
        calls = []
        hook, fake, _state = _make_hook(calls)
        self.assertFalse(hook.installed)
        self.assertTrue(hook.install())
        self.assertTrue(hook.installed)
        self.assertEqual(len(fake.hook_calls), 1)
        id_hook, proc, module, thread_id = fake.hook_calls[0]
        self.assertEqual(id_hook, tray_wheel.WH_MOUSE_LL)
        self.assertIsNone(module)
        self.assertEqual(thread_id, 0)
        self.assertIs(proc, fake.proc)

        self.assertTrue(hook.install())
        self.assertEqual(len(fake.hook_calls), 1)

        hook.uninstall()
        self.assertFalse(hook.installed)
        self.assertEqual(fake.unhook_calls, [fake.handle])
        hook.uninstall()
        self.assertEqual(fake.unhook_calls, [fake.handle])

    def test_install_failure_stays_inactive(self):
        calls = []
        hook, fake, _state = _make_hook(calls, fake=FakeUser32(hook_result=0))
        self.assertFalse(hook.install())
        self.assertFalse(hook.installed)
        hook.uninstall()
        self.assertEqual(fake.unhook_calls, [])

    def test_wheel_over_icon_is_consumed_and_reports_steps(self):
        calls = []
        hook, fake, _state = _make_hook(calls)
        hook.install()
        event = _event(112, 112, 120, low_word=0x0003)
        result = fake.proc(0, tray_wheel.WM_MOUSEWHEEL, ctypes.addressof(event))
        self.assertEqual(result, 1)
        self.assertEqual(calls, [1])
        self.assertEqual(fake.next_calls, [])

        event = _event(112, 112, -240)
        result = fake.proc(0, tray_wheel.WM_MOUSEWHEEL, ctypes.addressof(event))
        self.assertEqual(result, 1)
        self.assertEqual(calls, [1, -2])
        self.assertEqual(fake.next_calls, [])

    def test_wheel_outside_icon_passes_through_and_resets_partial_delta(self):
        calls = []
        hook, fake, _state = _make_hook(calls)
        hook.install()

        inside = _event(112, 112, 60)
        self.assertEqual(fake.proc(0, tray_wheel.WM_MOUSEWHEEL, ctypes.addressof(inside)), 1)
        self.assertEqual(calls, [])

        outside = _event(10, 10, 60)
        self.assertEqual(fake.proc(0, tray_wheel.WM_MOUSEWHEEL, ctypes.addressof(outside)), 42)
        self.assertEqual(calls, [])
        self.assertEqual(len(fake.next_calls), 1)
        self.assertEqual(fake.next_calls[0][0], fake.handle)

        self.assertEqual(fake.proc(0, tray_wheel.WM_MOUSEWHEEL, ctypes.addressof(inside)), 1)
        self.assertEqual(calls, [])
        self.assertEqual(fake.proc(0, tray_wheel.WM_MOUSEWHEEL, ctypes.addressof(inside)), 1)
        self.assertEqual(calls, [1])

    def test_high_resolution_scroll_accumulates_until_a_full_notch(self):
        calls = []
        hook, fake, _state = _make_hook(calls)
        hook.install()

        for delta in (60, 60, 60, 60):
            event = _event(110, 110, delta)
            self.assertEqual(fake.proc(0, tray_wheel.WM_MOUSEWHEEL, ctypes.addressof(event)), 1)
        self.assertEqual(calls, [1, 1])

        event = _event(110, 110, -120)
        self.assertEqual(fake.proc(0, tray_wheel.WM_MOUSEWHEEL, ctypes.addressof(event)), 1)
        self.assertEqual(calls, [1, 1, -1])

    def test_point_provider_matches_qt_logical_coordinates_not_physical_event(self):
        calls = []
        fake = FakeUser32()
        hook = tray_wheel.TrayWheelHook(
            lambda: QRect(1388, 895, 40, 40),
            calls.append,
            user32=fake,
            point_provider=lambda: QPoint(1408, 915),
        )
        hook.install()
        event = _event(2815, 1830, 120)
        self.assertEqual(fake.proc(0, tray_wheel.WM_MOUSEWHEEL, ctypes.addressof(event)), 1)
        self.assertEqual(calls, [1])

        def outside():
            return QPoint(10, 10)

        hook._point_provider = outside
        event = _event(1408, 915, 120)
        self.assertEqual(fake.proc(0, tray_wheel.WM_MOUSEWHEEL, ctypes.addressof(event)), 42)
        self.assertEqual(calls, [1])

    def test_non_wheel_messages_and_negative_hook_code_pass_through(self):
        calls = []
        hook, fake, _state = _make_hook(calls)
        hook.install()
        event = _event(110, 110, 120)

        self.assertEqual(fake.proc(0, 0x0201, ctypes.addressof(event)), 42)
        self.assertEqual(fake.proc(-1, tray_wheel.WM_MOUSEWHEEL, ctypes.addressof(event)), 42)
        self.assertEqual(fake.proc(0, tray_wheel.WM_MOUSEWHEEL, 0), 42)
        self.assertEqual(calls, [])
        self.assertEqual(len(fake.next_calls), 3)

    def test_null_rect_and_errors_pass_through_without_blocking_input(self):
        calls = []
        hook, fake, state = _make_hook(calls, rect=QRect())
        hook.install()
        event = _event(0, 0, 120)
        self.assertEqual(fake.proc(0, tray_wheel.WM_MOUSEWHEEL, ctypes.addressof(event)), 42)
        self.assertEqual(calls, [])

        state["rect"] = QRect(100, 100, 32, 32)
        inside = _event(110, 110, 120)

        def broken_provider():
            raise RuntimeError("geometry unavailable")

        hook._rect_provider = broken_provider
        self.assertEqual(fake.proc(0, tray_wheel.WM_MOUSEWHEEL, ctypes.addressof(inside)), 42)

        def broken_handler(steps):
            calls.append(steps)
            raise RuntimeError("adjust failed")

        hook._rect_provider = lambda: state["rect"]
        hook._on_wheel = broken_handler
        self.assertEqual(fake.proc(0, tray_wheel.WM_MOUSEWHEEL, ctypes.addressof(inside)), 42)
        self.assertEqual(calls, [1])

    def test_without_user32_it_stays_inactive_and_never_install(self):
        calls = []
        hook = tray_wheel.TrayWheelHook(lambda: QRect(0, 0, 10, 10), calls.append)
        self.assertFalse(hook.installed)
        event = _event(50, 50, 120)
        self.assertEqual(hook._handle_mouse_hook(0, tray_wheel.WM_MOUSEWHEEL, ctypes.addressof(event)), 0)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
