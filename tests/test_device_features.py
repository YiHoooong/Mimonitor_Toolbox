import os
import threading
import time
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest import mock

from PyQt6.QtCore import QObject

from mimonitor_toolbox import device_features, display_features


def adb_reconnect_via_module(adb_obj):
    """测试替身：走与 Adb.reconnect 相同的模块级调用，让 mock 生效。"""
    serial = f"{adb_obj.ip}:5555"
    device_features.adb_run(["disconnect", serial], timeout=3)
    state = device_features.adb_device_state(serial, timeout=2)
    if state == "device":
        return True, state
    device_features.adb_run(["connect", serial], timeout=5)
    state = device_features.adb_device_state(serial, timeout=3)
    return state == "device", state



class FakeTimer:
    def __init__(self, callback=None):
        self.callback = callback
        self.start_calls = []
        self.stop_calls = 0

    def start(self, interval=None):
        self.start_calls.append(interval)
        if self.callback:
            self.callback()

    def stop(self):
        self.stop_calls += 1


class FakeSignal:
    def __init__(self, callback=None):
        self.callback = callback
        self.events = []

    def emit(self, *args):
        self.events.append(args)
        if self.callback:
            self.callback(*args)


class ReconnectHost(device_features.DeviceFeaturesMixin):
    def __init__(self):
        self.adb = SimpleNamespace(
            ip="192.168.5.205",
            transaction=nullcontext,
            reconnect=lambda: adb_reconnect_via_module(self.adb),
        )
        self.adb_connected = False
        self._cleanup_done = False
        self._windows_session_ending = False
        self._connection_intent_generation = 0
        self._resume_reconnect_generation = 0
        self._resume_reconnect_attempt = 0
        self._resume_reconnect_active = False
        self._resume_reconnect_checking = False
        self._resume_waiting_for_network = False
        self._resume_network_signature = None
        self._resume_target_probe_checking = False
        self._resume_target_available = None
        self._resume_discovery_checking = False
        self._resume_discovery_cancel_event = None
        self._resume_discovery_exhausted = False
        self._connected_on_current_network = False
        self._resume_next_discovery_at = 0.0
        self._resume_manual_selection_required = False
        self._resume_retry_timer = FakeTimer()
        self._resume_network_timer = FakeTimer()
        self.status_signal = FakeSignal()
        self.logs = []
        self.resume_reconnect_finished = FakeSignal()
        self.connection_recovery_requested = FakeSignal()
        self.reconnect_target_probe_finished = FakeSignal()
        self.resume_discovery_finished = FakeSignal()
        self.devices_signal = FakeSignal()
        self._scan_id = 0
        self.ip_entry = SimpleNamespace(setText=lambda _value: None)

    def log(self, message):
        self.logs.append(message)


class DeviceFeatureContractTests(unittest.TestCase):
    """捕获设备生命周期方法漏迁或散回主窗口。"""

    def test_device_lifecycle_is_owned_by_device_mixin(self):
        from mimonitor_toolbox.device_features import DeviceFeaturesMixin

        expected = {
            "connect",
            "disconnect_adb",
            "scan_net",
            "_finish_scan",
            "_monitor_adb_server",
            "_keep_adb_alive",
            "_check_guardian_status",
            "_refresh_page_data",
        }
        self.assertTrue(expected.issubset(vars(DeviceFeaturesMixin)))

    def test_multiple_mitv_results_leave_device_selector_unselected(self):
        class Combo:
            def __init__(self):
                self.items = []
                self.current_index = None

            def blockSignals(self, _blocked):
                pass

            def clear(self):
                self.items.clear()

            def addItem(self, text):
                self.items.append(text)

            def setCurrentIndex(self, index):
                self.current_index = index

        host = SimpleNamespace(_scan_id=7, dev_combo=Combo())
        devices = [
            ("192.168.5.5", "MiTV-MFFU1"),
            ("192.168.5.6", "MiTV-SECOND"),
        ]

        device_features.DeviceFeaturesMixin._update_scanned_devices(
            host,
            7,
            devices,
        )

        self.assertEqual(host.dev_combo.current_index, -1)


class SourcePollingTests(unittest.TestCase):
    def test_device_features_initialize_source_polling_inactive(self):
        class Host(device_features.DeviceFeaturesMixin, QObject):
            pass

        host = Host()
        host.initialize_device_features()

        timer = getattr(host, "_source_poll_timer", None)
        self.assertIsNotNone(timer)
        self.assertEqual(timer.interval(), 2000)
        self.assertFalse(timer.isActive())

    def test_successful_software_source_switch_starts_live_polling(self):
        polling_starts = []

        class Host:
            current_vals = {"mitv.tvplayer.hdmi.last.source": 23}
            _source_names = {23: "HDMI 1", 24: "HDMI 2"}
            source_label = SimpleNamespace(setText=lambda _text: None)

            def check_connection(self):
                return True

            def _mark_adb_busy(self, _seconds):
                pass

            def _take_control_previous(self, key):
                return self.current_vals.get(key)

            def _run_adb_action(self, _label, _operation, on_success, _on_failure):
                on_success()

            def _optimistic_highlight(self, _key, _value):
                pass

            def _start_source_polling(self):
                polling_starts.append(True)

            def log(self, _message):
                pass

        display_features.DisplayFeaturesMixin._set(
            Host(),
            "mitv.tvplayer.hdmi.last.source",
            24,
            "HDMI 2",
        )

        self.assertEqual(polling_starts, [True])

    def test_live_source_polling_starts_only_while_source_page_is_active(self):
        page = SimpleNamespace(objectName=lambda: "sourcePage")
        class Host(device_features.DeviceFeaturesMixin):
            adb_connected = True
            stackedWidget = SimpleNamespace(currentWidget=lambda: page)
            _source_poll_timer = FakeTimer()
            _source_poll_armed = False

        host = Host()

        starter = getattr(
            device_features.DeviceFeaturesMixin,
            "_start_source_polling",
            None,
        )
        self.assertIsNotNone(starter)
        starter(host)

        self.assertTrue(host._source_poll_armed)
        self.assertEqual(host._source_poll_timer.start_calls, [2000])

    def test_leaving_source_page_stops_and_disarms_live_polling(self):
        page = SimpleNamespace(objectName=lambda: "homePage")

        class Host(device_features.DeviceFeaturesMixin):
            adb_connected = True
            stackedWidget = SimpleNamespace(widget=lambda _index: page)
            _PAGES_NEED_CONNECTION = set()
            _page_data_keys = {}
            _page_loaded = set()
            _page_loading = set()
            _source_poll_timer = FakeTimer()
            _source_poll_armed = True

        host = Host()
        host._on_page_changed(0)

        self.assertFalse(host._source_poll_armed)
        self.assertEqual(host._source_poll_timer.stop_calls, 1)

    def test_live_source_poll_reads_and_emits_current_source(self):
        reads = []
        page = SimpleNamespace(objectName=lambda: "sourcePage")

        class FakeAdb:
            def transaction(self):
                return nullcontext()

            def get(self, key, check=False):
                reads.append((key, check))
                if key == "mitv.settings.db.sound.device.output_device":
                    return "3"
                return "29"

        class Host(device_features.DeviceFeaturesMixin):
            adb_connected = True
            _cleanup_done = False
            _windows_session_ending = False
            _source_poll_armed = True
            _source_poll_checking = False
            stackedWidget = SimpleNamespace(currentWidget=lambda: page)
            adb = FakeAdb()
            values_signal = FakeSignal()

            def _adb_channel_busy(self):
                return False

        host = Host()
        poll = getattr(
            device_features.DeviceFeaturesMixin,
            "_poll_source_state",
            None,
        )
        self.assertIsNotNone(poll)
        with mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()):
            poll(host)

        self.assertEqual(
            reads,
            [
                ("mitv.tvplayer.hdmi.last.source", True),
                ("mitv.settings.db.sound.device.output_device", False),
            ],
        )
        self.assertEqual(
            host.values_signal.events,
            [(
                {
                    "mitv.tvplayer.hdmi.last.source": 29,
                    "mitv.settings.db.sound.device.output_device": 8,
                },
            )],
        )
        self.assertFalse(host._source_poll_checking)

    def test_live_source_poll_skips_while_adb_channel_is_busy(self):
        reads = []
        page = SimpleNamespace(objectName=lambda: "sourcePage")

        class FakeAdb:
            def transaction(self):
                return nullcontext()

            def get(self, key, check=False):
                reads.append((key, check))
                return "24"

        class Host(device_features.DeviceFeaturesMixin):
            adb_connected = True
            _cleanup_done = False
            _windows_session_ending = False
            _source_poll_armed = True
            _source_poll_checking = False
            stackedWidget = SimpleNamespace(currentWidget=lambda: page)
            adb = FakeAdb()
            values_signal = FakeSignal()

            def _adb_channel_busy(self):
                return True

        host = Host()
        with mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()):
            host._poll_source_state()

        self.assertEqual(reads, [])
        self.assertEqual(host.values_signal.events, [])
        self.assertFalse(host._source_poll_checking)

    def test_live_source_poll_does_not_overlap_an_inflight_read(self):
        reads = []
        page = SimpleNamespace(objectName=lambda: "sourcePage")

        class FakeAdb:
            def transaction(self):
                return nullcontext()

            def get(self, key, check=False):
                reads.append((key, check))
                return "24"

        class Host(device_features.DeviceFeaturesMixin):
            adb_connected = True
            _cleanup_done = False
            _windows_session_ending = False
            _source_poll_armed = True
            _source_poll_checking = True
            stackedWidget = SimpleNamespace(currentWidget=lambda: page)
            adb = FakeAdb()
            values_signal = FakeSignal()

            def _adb_channel_busy(self):
                return False

        host = Host()
        with mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()):
            host._poll_source_state()

        self.assertEqual(reads, [])
        self.assertEqual(host.values_signal.events, [])
        self.assertTrue(host._source_poll_checking)

    def test_manual_disconnect_stops_live_source_polling_immediately(self):
        stops = []

        class Host(device_features.DeviceFeaturesMixin):
            adb = SimpleNamespace(ip="192.168.5.205")
            status_signal = FakeSignal()

            def _invalidate_connection_intent(self):
                pass

            def _cancel_resume_reconnect(self):
                pass

            def _stop_source_polling(self):
                stops.append(True)

            def log(self, _message):
                pass

        host = Host()
        with mock.patch.object(device_features, "async_run"):
            host.disconnect_adb()

        self.assertEqual(stops, [True])
        self.assertEqual(host.adb.ip, "")

    def test_transient_live_source_read_failure_is_ignored_until_next_tick(self):
        page = SimpleNamespace(objectName=lambda: "sourcePage")

        class FakeAdb:
            def transaction(self):
                return nullcontext()

            def get(self, _key, check=False):
                raise RuntimeError("device offline")

        class Host(device_features.DeviceFeaturesMixin):
            adb_connected = True
            _cleanup_done = False
            _windows_session_ending = False
            _source_poll_armed = True
            _source_poll_checking = False
            stackedWidget = SimpleNamespace(currentWidget=lambda: page)
            adb = FakeAdb()
            values_signal = FakeSignal()

            def _adb_channel_busy(self):
                return False

        host = Host()
        errors = []
        with mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()):
            try:
                host._poll_source_state()
            except RuntimeError as exc:
                errors.append(str(exc))

        self.assertEqual(errors, [])
        self.assertEqual(host.values_signal.events, [])
        self.assertFalse(host._source_poll_checking)


class TerminalLaunchTests(unittest.TestCase):
    def test_adb_cmd_opens_without_connected_device_using_private_server(self):
        messages = []
        host = SimpleNamespace(
            adb=SimpleNamespace(ip=None),
            adb_connected=False,
            log=messages.append,
            _show_message_box=lambda *args: messages.append(args),
        )
        opener = getattr(device_features.DeviceFeaturesMixin, "_open_adb_cmd", None)
        self.assertIsNotNone(opener)

        adb_path = os.path.abspath(os.path.join("test-runtime", "adb.exe"))
        adb_dir = os.path.dirname(adb_path)

        with mock.patch.object(device_features.sys, "platform", "win32"), \
                mock.patch.object(device_features, "ADB", adb_path), \
                mock.patch.object(device_features, "ADB_SERVER_PORT", "5038"), \
                mock.patch.object(device_features.subprocess, "Popen") as popen:
            opener(host)

        popen.assert_called_once_with(
            [
                "cmd.exe",
                "/k",
                "title Mimonitor ADB CMD & doskey adb=adb.exe -P 5038 $*",
            ],
            cwd=adb_dir,
            creationflags=device_features.CREATE_NEW_CONSOLE,
        )
        self.assertEqual(messages, ["正在打开 ADB CMD..."])


class WindowsResumeReconnectTests(unittest.TestCase):
    def test_device_lifecycle_starts_without_an_implicit_reconnect_target(self):
        class Host(device_features.DeviceFeaturesMixin, QObject):
            pass

        host = Host()
        host.initialize_device_features()

        self.assertEqual(host.adb.ip, "")

    def test_duplicate_resume_notifications_start_only_one_cycle(self):
        host = ReconnectHost()
        starts = []
        host._start_resume_reconnect = starts.append

        with mock.patch.object(device_features.time, "monotonic", side_effect=[100.0, 101.0]):
            host._handle_windows_resume()
            host._handle_windows_resume()

        self.assertEqual(starts, ["Windows 唤醒"])

    def test_resume_reconnect_clears_stale_transport_and_recovers(self):
        host = ReconnectHost()
        start = getattr(host, "_start_resume_reconnect", None)
        finish = getattr(host, "_finish_resume_reconnect_attempt", None)
        self.assertIsNotNone(start)
        self.assertIsNotNone(finish)
        host.resume_reconnect_finished.callback = finish
        commands = []

        def fake_adb_run(args, timeout=10, check=False):
            commands.append(args)
            if args[-1] == "getprop ro.product.model":
                return "MiTV-MONITOR"
            return ""

        with mock.patch.object(device_features, "adb_device_state", side_effect=["offline", "offline", "device"]), \
                mock.patch.object(device_features, "adb_run", side_effect=fake_adb_run), \
                mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()):
            start("Windows 唤醒")

        self.assertFalse(host._resume_reconnect_active)
        self.assertEqual(host._resume_reconnect_attempt, 1)
        self.assertEqual(
            commands,
            [
                ["disconnect", "192.168.5.205:5555"],
                ["connect", "192.168.5.205:5555"],
                ["-s", "192.168.5.205:5555", "shell", "getprop ro.product.model"],
            ],
        )
        self.assertEqual(host.status_signal.events[-1], ("已连接: MiTV-MONITOR",))

    def test_resume_reconnect_stops_after_five_failures_and_waits_for_network(self):
        host = ReconnectHost()
        start = getattr(host, "_start_resume_reconnect", None)
        run_attempt = getattr(host, "_run_resume_reconnect_attempt", None)
        finish = getattr(host, "_finish_resume_reconnect_attempt", None)
        self.assertIsNotNone(start)
        self.assertIsNotNone(run_attempt)
        self.assertIsNotNone(finish)
        host.resume_reconnect_finished.callback = finish
        host._resume_retry_timer.callback = run_attempt
        host._network_signature = lambda: ((7, "192.168.5.8", "192.168.5.0/24"),)
        commands = []

        with mock.patch.object(device_features, "adb_device_state", return_value="offline") as get_state, \
                mock.patch.object(device_features, "adb_run", side_effect=lambda args, **kwargs: commands.append(args) or ""), \
                mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()):
            start("Windows 唤醒")

        self.assertEqual(host._resume_reconnect_attempt, 5)
        self.assertFalse(host._resume_reconnect_active)
        self.assertTrue(host._resume_waiting_for_network)
        # 每次 attempt：初始 get-state 1 次 + reconnect 内部 2 次 = 3 次
        self.assertEqual(get_state.call_count, 15)
        self.assertEqual(host._resume_retry_timer.start_calls, [3000, 3000, 3000, 3000])
        self.assertEqual(host._resume_network_timer.start_calls, [2000])
        self.assertEqual(
            commands.count(["connect", "192.168.5.205:5555"]),
            5,
        )
        self.assertIn("等待显示器或网络恢复", host.status_signal.events[-1][0])

    def test_fifth_failure_discovers_unique_mitv_and_switches_to_new_ip(self):
        host = ReconnectHost()
        reconnect_reasons = []
        entered_ips = []
        host.ip_entry = SimpleNamespace(setText=entered_ips.append)
        host._start_resume_reconnect = reconnect_reasons.append
        host.resume_discovery_finished.callback = lambda *args: (
            device_features.DeviceFeaturesMixin._finish_resume_discovery(host, *args)
        )

        with mock.patch.object(
            device_features,
            "scan_adb",
            return_value=[("192.168.5.5", "MiTV-MFFU1")],
        ), mock.patch.object(
            device_features,
            "async_run",
            side_effect=lambda fn: fn(),
        ), mock.patch.object(device_features, "update_settings") as save_settings:
            host._finish_resume_reconnect_attempt(0, 5, False, "not found")

        self.assertEqual(host.adb.ip, "192.168.5.5")
        self.assertEqual(entered_ips, ["192.168.5.5"])
        save_settings.assert_called_once_with({"saved_ip": "192.168.5.5"})
        self.assertEqual(reconnect_reasons, ["局域网发现显示器"])

    def test_waiting_recovery_stops_background_scan_after_one_pass_and_resets_on_network_change(self):
        host = ReconnectHost()
        host._resume_reconnect_generation = 4
        host._resume_waiting_for_network = True
        host._resume_network_signature = ((7, "192.168.5.8", "192.168.5.0/24"),)
        host._resume_next_discovery_at = 130.0
        host._network_signature = lambda: host._resume_network_signature
        host.reconnect_target_probe_finished.callback = host._finish_reconnect_target_probe
        host.resume_discovery_finished.callback = host._finish_resume_discovery

        with mock.patch.object(
            device_features.time,
            "monotonic",
            side_effect=[129.0, 130.0, 160.0],
        ), mock.patch.object(
            device_features,
            "is_tcp_endpoint_open",
            return_value=False,
        ) as tcp_probe, mock.patch.object(
            device_features,
            "scan_adb",
            return_value=[],
        ) as scan, mock.patch.object(
            device_features,
            "async_run",
            side_effect=lambda fn: fn(),
        ):
            host._check_resume_network_change()
            host._check_resume_network_change()
            # 此后即使再次进入周期检查，也不再重复扫描全网段，而改为单点探测旧 IP
            host._check_resume_network_change()

        scan.assert_called_once()
        self.assertTrue(host._resume_discovery_exhausted)
        self.assertEqual(host._resume_next_discovery_at, 0.0)
        self.assertEqual(tcp_probe.call_count, 2)

    def test_previously_connected_monitor_skips_subnet_scan_and_uses_fast_single_ip_probe(self):
        from mimonitor_toolbox import adb as adb_runtime

        host = ReconnectHost()
        host._resume_reconnect_generation = 4
        host._resume_target_available = True
        host._network_signature = lambda: ((7, "192.168.5.8", "192.168.5.0/24"),)
        host.resume_discovery_finished.callback = host._finish_resume_discovery
        host.reconnect_target_probe_finished.callback = host._finish_reconnect_target_probe
        adb_runtime.ignore_scan_ip(host.adb.ip)
        try:
            # 先经历一次连接成功：记录当前网段已验证过显示器，并清空端口缓存状态
            host._finish_resume_reconnect_attempt(4, 1, True, "MiTV-MFFU1")
            self.assertTrue(host._connected_on_current_network)
            self.assertIsNone(host._resume_target_available)
            self.assertNotIn(host.adb.ip, adb_runtime.get_ignored_scan_ips())

            # 后续显示器关机断连 5 次后，不应扫全网段，只启动 2 秒单点监听
            with mock.patch.object(device_features, "scan_adb") as scan, \
                    mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()), \
                    mock.patch.object(device_features, "is_tcp_endpoint_open", return_value=True):
                host._finish_resume_reconnect_attempt(4, 5, False, "offline")
                self.assertEqual(host._resume_network_timer.start_calls[-1], 2000)
                scan.assert_not_called()

                # 显示器重新开机打开 5555 端口：单点探测立刻触发重连（因为 _resume_target_available 已被重置为 None）
                attempts = []
                host._run_resume_reconnect_attempt = lambda: attempts.append("reconnect")
                host._check_resume_network_change()
                self.assertEqual(attempts, ["reconnect"])
        finally:
            adb_runtime.clear_ignored_scan_ips()

        # 若主机网络变化（如切 Wi-Fi / 网段变更），重置状态并清理忽略缓存
        host._resume_waiting_for_network = True
        host._connected_on_current_network = True
        host._resume_discovery_exhausted = True
        host._resume_network_signature = ((7, "192.168.5.8", "192.168.5.0/24"),)
        host._network_signature = lambda: ((9, "10.0.0.8", "10.0.0.0/24"),)
        host._run_resume_reconnect_attempt = lambda: None
        adb_runtime.ignore_scan_ip("192.168.1.50")
        try:
            host._check_resume_network_change()
            self.assertFalse(host._connected_on_current_network)
            self.assertFalse(host._resume_discovery_exhausted)
            self.assertEqual(adb_runtime.get_ignored_scan_ips(), set())
        finally:
            adb_runtime.clear_ignored_scan_ips()

    def test_fresh_old_ip_retry_cycle_preserves_existing_full_scan_deadline(self):
        host = ReconnectHost()
        host._resume_waiting_for_network = True
        host._resume_next_discovery_at = 200.0
        host._network_signature = lambda: ((7, "192.168.5.8", "192.168.5.0/24"),)
        host._run_resume_reconnect_attempt = lambda: None

        with mock.patch.object(
            device_features.time,
            "monotonic",
            return_value=100.0,
        ), mock.patch.object(device_features, "scan_adb") as scan:
            host._start_resume_reconnect("旧 IP 端口恢复")
            host._finish_resume_reconnect_attempt(
                host._resume_reconnect_generation,
                5,
                False,
                "not found",
            )

        scan.assert_not_called()
        self.assertEqual(host._resume_next_discovery_at, 200.0)

    def test_due_discovery_waits_for_inflight_old_ip_probe(self):
        host = ReconnectHost()
        host._resume_reconnect_generation = 4
        host._resume_waiting_for_network = True
        host._resume_network_signature = ((7, "192.168.5.8", "192.168.5.0/24"),)
        host._resume_target_probe_checking = True
        host._resume_next_discovery_at = 100.0
        host._network_signature = lambda: host._resume_network_signature

        with mock.patch.object(
            device_features.time,
            "monotonic",
            return_value=100.0,
        ), mock.patch.object(device_features, "scan_adb") as scan:
            host._check_resume_network_change()

        scan.assert_not_called()
        self.assertFalse(host._resume_discovery_checking)

    def test_recovery_discovery_waits_for_manual_scan_to_finish(self):
        host = ReconnectHost()
        host._resume_waiting_for_network = True
        host._scan_running = True

        with mock.patch.object(
            device_features.time,
            "monotonic",
            return_value=100.0,
        ), mock.patch.object(device_features, "scan_adb") as scan:
            host._start_resume_discovery()

        scan.assert_not_called()
        self.assertFalse(host._resume_discovery_checking)
        self.assertEqual(host._resume_next_discovery_at, 130.0)

    def test_manual_scan_is_ignored_while_recovery_discovery_is_running(self):
        host = ReconnectHost()
        host._connection_in_progress = False
        host._scan_running = False
        host._resume_discovery_checking = True
        host.scan_btn = SimpleNamespace(setEnabled=lambda _enabled: None)
        host.dev_combo = SimpleNamespace(clear=lambda: None)
        workers = []

        with mock.patch.object(device_features, "async_run", side_effect=workers.append):
            host.scan_net()

        self.assertEqual(workers, [])
        self.assertEqual(host.logs[-1], "显示器地址扫描已在进行中，忽略重复请求")

    def test_manual_scan_is_ignored_while_old_ip_probe_is_running(self):
        host = ReconnectHost()
        host._connection_in_progress = False
        host._scan_running = False
        host._resume_target_probe_checking = True
        host.scan_btn = SimpleNamespace(setEnabled=lambda _enabled: None)
        host.dev_combo = SimpleNamespace(clear=lambda: None)
        workers = []

        with mock.patch.object(device_features, "async_run", side_effect=workers.append):
            host.scan_net()

        self.assertEqual(workers, [])
        self.assertEqual(host.logs[-1], "旧 IP 状态探测正在进行，忽略内网扫描")

    def test_old_ip_probe_waits_for_manual_scan_to_finish(self):
        host = ReconnectHost()
        host._resume_reconnect_generation = 4
        host._resume_waiting_for_network = True
        host._scan_running = True
        host._resume_network_signature = ((7, "192.168.5.8", "192.168.5.0/24"),)
        host._network_signature = lambda: host._resume_network_signature

        with mock.patch.object(
            device_features,
            "is_tcp_endpoint_open",
        ) as probe, mock.patch.object(
            device_features,
            "async_run",
            side_effect=lambda fn: fn(),
        ):
            host._check_resume_network_change()

        probe.assert_not_called()
        self.assertFalse(host._resume_target_probe_checking)

    def test_recovery_does_not_auto_select_when_multiple_mitv_devices_are_found(self):
        host = ReconnectHost()
        host._resume_reconnect_generation = 4
        host._resume_waiting_for_network = True
        reconnect_reasons = []
        host._start_resume_reconnect = reconnect_reasons.append
        devices = [
            ("192.168.5.5", "MiTV-MFFU1"),
            ("192.168.5.6", "MiTV-SECOND"),
            ("192.168.5.7", "Android TV"),
        ]

        with mock.patch.object(device_features.time, "monotonic", return_value=100.0):
            host._finish_resume_discovery(4, devices, "")

        self.assertEqual(host.adb.ip, "192.168.5.205")
        self.assertEqual(reconnect_reasons, [])
        self.assertEqual(
            host.devices_signal.events,
            [(0, devices[:2])],
        )
        self.assertIn("发现 2 台", host.status_signal.events[-1][0])

    def test_multiple_device_ambiguity_blocks_later_single_result_from_switching_ip(self):
        host = ReconnectHost()
        host._resume_reconnect_generation = 4
        host._resume_waiting_for_network = True
        reconnect_reasons = []
        host._start_resume_reconnect = reconnect_reasons.append

        with mock.patch.object(
            device_features.time,
            "monotonic",
            side_effect=[100.0, 110.0],
        ), mock.patch.object(device_features, "update_settings") as save_settings:
            host._finish_resume_discovery(
                4,
                [
                    ("192.168.5.5", "MiTV-MFFU1"),
                    ("192.168.5.6", "MiTV-SECOND"),
                ],
                "",
            )
            host._finish_resume_discovery(
                4,
                [("192.168.5.5", "MiTV-MFFU1")],
                "",
            )

        self.assertEqual(host.adb.ip, "192.168.5.205")
        self.assertEqual(reconnect_reasons, [])
        save_settings.assert_not_called()

    def test_network_change_starts_a_fresh_five_attempt_cycle(self):
        host = ReconnectHost()
        check_network = getattr(host, "_check_resume_network_change", None)
        self.assertIsNotNone(check_network)
        host._resume_reconnect_generation = 4
        host._resume_reconnect_attempt = 5
        host._resume_waiting_for_network = True
        host._resume_network_signature = ((7, "192.168.5.8", "192.168.5.0/24"),)
        attempts = []
        host._run_resume_reconnect_attempt = lambda: attempts.append("attempt")

        host._network_signature = lambda: host._resume_network_signature
        check_network()
        self.assertEqual(attempts, [])

        host._network_signature = lambda: ((11, "192.168.6.9", "192.168.6.0/24"),)
        check_network()

        self.assertEqual(attempts, ["attempt"])
        self.assertEqual(host._resume_reconnect_generation, 5)
        self.assertEqual(host._resume_reconnect_attempt, 0)
        self.assertFalse(host._resume_waiting_for_network)

    def test_new_reconnect_cycle_releases_an_inflight_target_probe(self):
        host = ReconnectHost()
        host._resume_reconnect_generation = 4
        host._resume_reconnect_attempt = 5
        host._resume_waiting_for_network = True
        host._resume_target_probe_checking = True
        host._resume_network_signature = ((7, "192.168.5.8", "192.168.5.0/24"),)
        host._network_signature = lambda: ((11, "192.168.6.9", "192.168.6.0/24"),)
        host._run_resume_reconnect_attempt = lambda: None

        host._check_resume_network_change()

        self.assertFalse(host._resume_target_probe_checking)

    def test_display_wake_starts_a_fresh_cycle_when_target_port_reopens(self):
        host = ReconnectHost()
        host._resume_reconnect_generation = 4
        host._resume_reconnect_attempt = 5
        host._resume_waiting_for_network = True
        host._resume_network_signature = ((7, "192.168.5.8", "192.168.5.0/24"),)
        host._resume_target_available = None
        host._network_signature = lambda: host._resume_network_signature
        attempts = []
        host._run_resume_reconnect_attempt = lambda: attempts.append("attempt")
        finish_probe = getattr(host, "_finish_reconnect_target_probe", None)
        self.assertIsNotNone(finish_probe)
        host.reconnect_target_probe_finished.callback = finish_probe

        with mock.patch.object(
            device_features,
            "is_tcp_endpoint_open",
            side_effect=[False, True],
            create=True,
        ), mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()):
            host._check_resume_network_change()
            self.assertEqual(attempts, [])
            self.assertFalse(host._resume_target_available)

            host._check_resume_network_change()

        self.assertEqual(attempts, ["attempt"])
        self.assertEqual(host._resume_reconnect_generation, 5)
        self.assertFalse(host._resume_waiting_for_network)

    def test_continuously_open_target_does_not_start_repeated_cycles(self):
        host = ReconnectHost()
        host._resume_reconnect_generation = 4
        host._resume_waiting_for_network = True
        host._resume_target_available = False
        attempts = []
        host._run_resume_reconnect_attempt = lambda: attempts.append("attempt")

        host._finish_reconnect_target_probe(4, True)
        self.assertEqual(attempts, ["attempt"])

        host._resume_reconnect_active = False
        host._resume_waiting_for_network = True
        host._finish_reconnect_target_probe(5, True)
        host._finish_reconnect_target_probe(5, True)

        self.assertEqual(attempts, ["attempt"])

    def test_late_target_probe_result_is_ignored_after_cancellation(self):
        host = ReconnectHost()
        host._resume_reconnect_generation = 4
        host._resume_waiting_for_network = True
        host._resume_target_probe_checking = True
        attempts = []
        host._start_resume_reconnect = attempts.append

        host._cancel_resume_reconnect()
        host._finish_reconnect_target_probe(4, True)

        self.assertEqual(attempts, [])
        self.assertFalse(host._resume_waiting_for_network)
        self.assertIsNone(host._resume_target_available)

    def test_network_signature_keeps_each_physical_adapter_and_original_prefix(self):
        host = ReconnectHost()
        records = [
            SimpleNamespace(
                interface_index=7,
                interface_name="Wi-Fi",
                local_ip="192.168.5.8",
                prefix_length=24,
                metric=20,
                if_type=71,
                oper_status=1,
                hardware_interface=True,
                filter_interface=False,
                media_connected=True,
                endpoint_interface=False,
            ),
            SimpleNamespace(
                interface_index=11,
                interface_name="Ethernet",
                local_ip="192.168.5.9",
                prefix_length=24,
                metric=10,
                if_type=6,
                oper_status=1,
                hardware_interface=True,
                filter_interface=False,
                media_connected=True,
                endpoint_interface=False,
            ),
        ]

        with mock.patch.object(
            device_features,
            "enumerate_windows_adapter_addresses",
            return_value=records,
            create=True,
        ):
            signature = host._network_signature()

        self.assertEqual(
            signature,
            (
                (7, "Wi-Fi", "192.168.5.8", 24, 20, 71, 1, True),
                (11, "Ethernet", "192.168.5.9", 24, 10, 6, 1, True),
            ),
        )

        records[0].prefix_length = 23
        with mock.patch.object(
            device_features,
            "enumerate_windows_adapter_addresses",
            return_value=records,
            create=True,
        ):
            changed_signature = host._network_signature()

        self.assertNotEqual(changed_signature, signature)

    def test_unknown_network_signature_does_not_restart_waiting_cycle(self):
        host = ReconnectHost()
        host._resume_waiting_for_network = True
        host._resume_network_signature = (
            (7, "Wi-Fi", "192.168.5.8", 24, 20, 71, 1, True),
        )
        attempts = []
        host._run_resume_reconnect_attempt = lambda: attempts.append("attempt")
        host._network_signature = lambda: None

        host._check_resume_network_change()

        self.assertEqual(attempts, [])
        self.assertTrue(host._resume_waiting_for_network)

    def test_manual_disconnect_cancels_retries_and_network_waiting(self):
        host = ReconnectHost()
        host._resume_reconnect_active = True
        host._resume_reconnect_checking = True
        host._resume_waiting_for_network = True

        with mock.patch.object(device_features, "adb_run", return_value=""), \
                mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()):
            host.disconnect_adb()

        self.assertEqual(host.adb.ip, "")
        self.assertFalse(host._resume_reconnect_active)
        self.assertFalse(host._resume_reconnect_checking)
        self.assertFalse(host._resume_waiting_for_network)
        self.assertGreater(host._resume_retry_timer.stop_calls, 0)
        self.assertGreater(host._resume_network_timer.stop_calls, 0)

    def test_manual_disconnect_runs_after_an_inflight_resume_attempt(self):
        host = ReconnectHost()
        adb_lock = threading.RLock()

        class LockedAdb:
            ip = "192.168.5.205"

            def transaction(self):
                return adb_lock

        host.adb = LockedAdb()
        host.resume_reconnect_finished.callback = host._finish_resume_reconnect_attempt
        state_check_started = threading.Event()
        allow_resume = threading.Event()
        manual_worker_started = threading.Event()
        allow_manual = threading.Event()
        commands = []
        workers = []

        def fake_async_run(fn):
            worker = threading.Thread(target=fn, name=f"worker-{len(workers) + 1}")
            workers.append(worker)
            worker.start()

        state_calls = 0

        def fake_device_state(serial, timeout=3):
            nonlocal state_calls
            state_calls += 1
            if state_calls == 1:
                state_check_started.set()
                self.assertTrue(allow_resume.wait(2))
            return "offline"

        def fake_adb_run(args, timeout=10, check=False):
            if threading.current_thread().name == "worker-2":
                manual_worker_started.set()
                self.assertTrue(allow_manual.wait(2))
            with adb_lock:
                commands.append(args)
            return ""

        with mock.patch.object(device_features, "adb_device_state", side_effect=fake_device_state), \
                mock.patch.object(device_features, "adb_run", side_effect=fake_adb_run), \
                mock.patch.object(device_features, "async_run", side_effect=fake_async_run):
            host._start_resume_reconnect("Windows 唤醒")
            self.assertTrue(state_check_started.wait(2))
            host.disconnect_adb()
            self.assertTrue(manual_worker_started.wait(2))
            ip_while_manual_disconnect_is_pending = host.adb.ip
            allow_manual.set()
            time.sleep(0.05)
            allow_resume.set()
            for worker in workers:
                worker.join(2)
                self.assertFalse(worker.is_alive())

        self.assertEqual(ip_while_manual_disconnect_is_pending, "")
        self.assertEqual(commands[-1], ["disconnect", "192.168.5.205:5555"])

    def test_resume_worker_aborts_when_manual_disconnect_wins_the_race(self):
        host = ReconnectHost()
        test_case = self
        transaction_waiting = threading.Event()
        allow_transaction = threading.Event()
        manual_disconnect_done = threading.Event()
        commands = []
        workers = []

        class GatedTransaction:
            def __enter__(self):
                transaction_waiting.set()
                test_case.assertTrue(allow_transaction.wait(2))

            def __exit__(self, exc_type, exc_value, traceback):
                return False

        host.adb.transaction = GatedTransaction
        host.resume_reconnect_finished.callback = host._finish_resume_reconnect_attempt

        def fake_async_run(fn):
            worker = threading.Thread(target=fn)
            workers.append(worker)
            worker.start()

        def fake_adb_run(args, timeout=10, check=False):
            commands.append(args)
            if args[0] == "disconnect" and len(commands) == 1:
                manual_disconnect_done.set()
            return ""

        with mock.patch.object(device_features, "adb_device_state", return_value="offline"), \
                mock.patch.object(device_features, "adb_run", side_effect=fake_adb_run), \
                mock.patch.object(device_features, "async_run", side_effect=fake_async_run):
            host._start_resume_reconnect("Windows 唤醒")
            self.assertTrue(transaction_waiting.wait(2))
            host.disconnect_adb()
            self.assertTrue(manual_disconnect_done.wait(2))
            allow_transaction.set()
            for worker in workers:
                worker.join(2)
                self.assertFalse(worker.is_alive())

        self.assertNotIn(["connect", "192.168.5.205:5555"], commands)

    def test_keepalive_aborts_stale_reconnect_after_manual_disconnect(self):
        host = ReconnectHost()
        host.adb_connected = True
        host._adb_keepalive_checking = False
        host._adb_busy_until = 0.0
        state_check_started = threading.Event()
        allow_state_check = threading.Event()
        manual_disconnect_done = threading.Event()
        commands = []
        workers = []

        def fake_async_run(fn):
            worker = threading.Thread(target=fn)
            workers.append(worker)
            worker.start()

        def fake_device_state(serial, timeout=3):
            state_check_started.set()
            self.assertTrue(allow_state_check.wait(2))
            return "offline"

        def fake_adb_run(args, timeout=10, check=False):
            commands.append(args)
            if args[0] == "disconnect" and threading.current_thread() is not workers[0]:
                manual_disconnect_done.set()
            return ""

        with mock.patch.object(device_features, "adb_device_state", side_effect=fake_device_state), \
                mock.patch.object(device_features, "adb_run", side_effect=fake_adb_run), \
                mock.patch.object(device_features, "async_run", side_effect=fake_async_run):
            host._keep_adb_alive()
            self.assertTrue(state_check_started.wait(2))
            host.disconnect_adb()
            self.assertTrue(manual_disconnect_done.wait(2))
            allow_state_check.set()
            for worker in workers:
                worker.join(2)
                self.assertFalse(worker.is_alive())

        self.assertNotIn(["connect", "192.168.5.205:5555"], commands)

    def test_failed_keepalive_requests_display_sleep_recovery(self):
        host = ReconnectHost()
        host.adb_connected = True
        host._adb_keepalive_checking = False
        host._adb_busy_until = 0.0
        requests = []
        host.connection_recovery_requested.callback = lambda *args: requests.append(args)

        with mock.patch.object(device_features, "adb_device_state", side_effect=["offline", "offline", "offline"]), \
                mock.patch.object(device_features, "adb_run", return_value=""), \
                mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()):
            host._keep_adb_alive()

        self.assertEqual(
            requests,
            [(0, "192.168.5.205", "显示器休眠或临时断连")],
        )

    def test_delayed_recovery_request_cannot_apply_to_a_new_target(self):
        host = ReconnectHost()
        handler = getattr(host, "_handle_connection_recovery_request", None)
        self.assertIsNotNone(handler)
        starts = []
        host._start_resume_reconnect = starts.append
        host._connection_intent_generation = 8
        host.adb.ip = "192.168.6.206"

        handler(7, "192.168.5.205", "显示器休眠或临时断连")

        self.assertEqual(starts, [])

    def test_keepalive_drops_stale_result_after_target_changes(self):
        host = ReconnectHost()
        host.adb_connected = True
        host._adb_keepalive_checking = False
        host._adb_busy_until = 0.0
        state_calls = 0

        def fake_device_state(_serial, timeout=3):
            nonlocal state_calls
            state_calls += 1
            if state_calls == 2:
                host._invalidate_connection_intent()
                host.adb.ip = "192.168.6.206"
            return "offline"

        with mock.patch.object(device_features, "adb_device_state", side_effect=fake_device_state), \
                mock.patch.object(device_features, "adb_run", return_value=""), \
                mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()):
            host._keep_adb_alive()

        self.assertEqual(host.connection_recovery_requested.events, [])
        self.assertFalse(any(event[0].startswith("未连接") for event in host.status_signal.events))

    def test_server_monitor_aborts_stale_reconnect_after_manual_disconnect(self):
        host = ReconnectHost()
        host.adb_connected = True
        host._adb_server_monitor_checking = False
        host._adb_server_retry_after = 0.0
        host.adb_server_event = FakeSignal()
        server_probe_started = threading.Event()
        allow_server_probe = threading.Event()
        manual_disconnect_done = threading.Event()
        commands = []
        workers = []
        probe_calls = 0

        def fake_async_run(fn):
            worker = threading.Thread(target=fn)
            workers.append(worker)
            worker.start()

        def fake_server_alive(timeout=0.2):
            nonlocal probe_calls
            probe_calls += 1
            if probe_calls == 1:
                server_probe_started.set()
                self.assertTrue(allow_server_probe.wait(2))
                return False
            return True

        def fake_adb_run(args, timeout=10, check=False):
            commands.append(args)
            if args[0] == "disconnect":
                manual_disconnect_done.set()
            return ""

        with mock.patch.object(device_features, "is_adb_server_alive", side_effect=fake_server_alive), \
                mock.patch.object(device_features, "ensure_adb_server", return_value=True), \
                mock.patch.object(device_features, "adb_run", side_effect=fake_adb_run), \
                mock.patch.object(device_features, "async_run", side_effect=fake_async_run):
            host._monitor_adb_server()
            self.assertTrue(server_probe_started.wait(2))
            host.disconnect_adb()
            self.assertTrue(manual_disconnect_done.wait(2))
            allow_server_probe.set()
            for worker in workers:
                worker.join(2)
                self.assertFalse(worker.is_alive())

        self.assertNotIn(["connect", "192.168.5.205:5555"], commands)

    def test_server_monitor_and_keepalive_skip_while_connecting_or_scanning(self):
        host = ReconnectHost()
        host.adb_connected = False
        host._adb_server_monitor_checking = False
        host._adb_server_retry_after = 0.0
        host._adb_keepalive_checking = False
        host._adb_busy_until = 0.0
        host.adb_server_event = FakeSignal()

        with mock.patch.object(device_features, "is_adb_server_alive", return_value=False) as alive, \
                mock.patch.object(device_features, "adb_device_state") as state, \
                mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()):
            host._connection_in_progress = True
            host._scan_running = False
            host._monitor_adb_server()
            host._keep_adb_alive()

            host._connection_in_progress = False
            host._scan_running = True
            host._monitor_adb_server()
            host._keep_adb_alive()

        alive.assert_not_called()
        state.assert_not_called()
        self.assertEqual(host.adb_server_event.events, [])

    def test_server_monitor_warms_quietly_on_cold_start_then_alerts_if_killed_later(self):
        host = ReconnectHost()
        host.adb_connected = False
        host._adb_server_ever_alive = False
        host._adb_server_monitor_checking = False
        host._adb_server_retry_after = 0.0
        host.adb_server_event = FakeSignal()

        with mock.patch.object(device_features, "is_adb_server_alive", side_effect=[False, False]), \
                mock.patch.object(device_features, "ensure_adb_server", return_value=True), \
                mock.patch.object(device_features, "adb_run", return_value="connected"), \
                mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()):
            host._monitor_adb_server()
            self.assertEqual(host.adb_server_event.events, [("healthy", "")])
            self.assertTrue(host._adb_server_ever_alive)

            host.adb_server_event.events.clear()
            host._adb_server_monitor_checking = False
            host._monitor_adb_server()
            self.assertEqual(
                host.adb_server_event.events,
                [("restarting", ""), ("recovered", "connected")],
            )

    def test_manual_connect_worker_aborts_when_disconnect_finishes_first(self):
        host = ReconnectHost()
        host._connection_in_progress = False
        host._cancel_scan = lambda _reason: False
        host.ip_entry = SimpleNamespace(text=lambda: "192.168.5.205")
        host.message_signal = FakeSignal()
        calls = []
        workers = []
        host.adb.connect = lambda: calls.append("connect") or False

        with mock.patch.object(device_features, "async_run", side_effect=workers.append):
            host.connect()
            host.disconnect_adb()

        self.assertEqual(len(workers), 2)
        workers[1]()
        workers[0]()

        self.assertNotIn("connect", calls)

    def test_startup_connect_worker_aborts_when_disconnect_finishes_first(self):
        host = ReconnectHost()
        host._connection_in_progress = False
        host.ip_entry = SimpleNamespace(setText=lambda _value: None)
        host.auto_scan_signal = FakeSignal()
        calls = []
        workers = []
        host.adb.connect = lambda: calls.append("connect") or False

        with mock.patch.object(device_features, "load_settings", return_value={"saved_ip": "192.168.5.205"}), \
                mock.patch.object(device_features, "async_run", side_effect=workers.append):
            host._auto_connect_on_startup()
            host.disconnect_adb()

        self.assertEqual(len(workers), 2)
        workers[1]()
        workers[0]()

        self.assertNotIn("connect", calls)

    def test_startup_connect_skipped_after_cleanup(self):
        """回归：``_auto_connect_on_startup`` 由 ``QTimer.singleShot(900)`` 排程，
        程序退出（或测试里窗口已销毁）之后仍会被事件循环翻出来。那时再去连设备
        就晚了 —— 会留下一串指向已销毁对象的 adb 进程。

        它一度是唯一没有清理守卫的定时器回调；测试里为了不触发真实扫描把它
        patch 掉了，于是这条路径没人走，守卫被删也不会红。这两条用例守住它。
        """
        for flag in ("_cleanup_done", "_windows_session_ending"):
            with self.subTest(flag=flag):
                host = ReconnectHost()
                host.ip_entry = SimpleNamespace(setText=lambda _value: None)
                host.auto_scan_signal = FakeSignal()
                calls = []
                workers = []
                host.adb.connect = lambda: calls.append("connect") or True
                setattr(host, flag, True)

                with mock.patch.object(device_features, "load_settings",
                                       return_value={"saved_ip": "192.168.5.205"}), \
                        mock.patch.object(device_features, "async_run",
                                          side_effect=workers.append):
                    host._auto_connect_on_startup()

                self.assertEqual(workers, [], "置位后不该再排连接任务")
                self.assertEqual(calls, [], "置位后不该去连设备")

    def test_startup_scan_skipped_after_cleanup(self):
        """同一个守卫也要挡住「没有 saved_ip 就去扫内网」那条分支。"""
        host = ReconnectHost()
        host.auto_scan_signal = FakeSignal()
        host._cleanup_done = True

        with mock.patch.object(device_features, "load_settings",
                               return_value={"saved_ip": ""}):
            host._auto_connect_on_startup()

        self.assertEqual(host.auto_scan_signal.events, [], "清理后不该触发内网扫描")

    def test_startup_connect_still_runs_when_not_cleaned_up(self):
        """对照：守卫不能把正常路径一起挡掉。"""
        host = ReconnectHost()
        host.ip_entry = SimpleNamespace(setText=lambda _value: None)
        host.auto_scan_signal = FakeSignal()
        workers = []
        host.adb.connect = lambda: True

        with mock.patch.object(device_features, "load_settings",
                               return_value={"saved_ip": "192.168.5.205"}), \
                mock.patch.object(device_features, "async_run",
                                  side_effect=workers.append):
            host._auto_connect_on_startup()

        self.assertEqual(len(workers), 1, "正常路径应照常排一个连接任务")

    def test_adb_action_worker_aborts_when_disconnect_finishes_first(self):
        host = ReconnectHost()
        host.adb_connected = True
        host.adb_action_finished = FakeSignal(host._finish_adb_action)
        calls = []
        workers = []
        host.adb.ensure_connected = lambda: calls.append("ensure") or (True, "device")

        with mock.patch.object(device_features, "async_run", side_effect=workers.append):
            host._run_adb_action(
                "测试操作",
                lambda: calls.append("operation"),
                on_success=lambda: calls.append("success"),
                on_failure=lambda: calls.append("failure"),
            )
            host.disconnect_adb()

        self.assertEqual(len(workers), 2)
        workers[1]()
        workers[0]()

        self.assertNotIn("ensure", calls)
        self.assertNotIn("operation", calls)
        self.assertNotIn("success", calls)
        self.assertEqual(calls.count("failure"), 1)
        self.assertFalse(any("测试操作失败" in message for message in host.logs))


class NetworkSignatureTests(unittest.TestCase):
    """网络变化检测（_network_signature）要和扫描同一口径。"""

    def test_legacy_full_name_block_does_not_hide_a_similarly_named_adapter(self):
        import ipaddress

        from mimonitor_toolbox import device_features
        from mimonitor_toolbox.network_scan import RawAdapterAddress

        host = device_features.DeviceFeaturesMixin()
        host.log = lambda message: None
        records = [
            RawAdapterAddress(index, name, ipaddress.IPv4Address(ip), 24, 25, 6, 1, True)
            for index, name, ip in (
                (3, "以太网", "192.168.5.10"),
                (4, "以太网 2", "10.0.0.2"),
            )
        ]
        with mock.patch.object(device_features, "enumerate_windows_adapter_addresses",
                               return_value=records), \
                mock.patch.object(device_features, "load_settings",
                                  return_value={"scan_block_devices": ["以太网"]}):
            signature = host._network_signature()

        self.assertEqual([item[1] for item in signature], ["以太网 2"])

        with mock.patch.object(device_features, "enumerate_windows_adapter_addresses",
                               return_value=records[1:]), \
                mock.patch.object(device_features, "load_settings",
                                  return_value={"scan_block_devices": ["以太网"]}):
            signature = host._network_signature()
        self.assertEqual([item[1] for item in signature], ["以太网 2"])

    def test_hyperv_switch_adapter_counts_as_a_network(self):
        import ipaddress

        from mimonitor_toolbox import device_features
        from mimonitor_toolbox.network_scan import RawAdapterAddress

        host = device_features.DeviceFeaturesMixin()
        host.log = lambda message: None
        record = RawAdapterAddress(
            interface_index=2,
            interface_name="vEthernet (External)",
            local_ip=ipaddress.IPv4Address("192.168.1.5"),
            prefix_length=24,
            metric=25,
            if_type=6,
            oper_status=1,
            hardware_interface=False,
            adapter_description="Hyper-V Virtual Ethernet Adapter",
            endpoint_interface=True,
        )

        with mock.patch.object(device_features, "enumerate_windows_adapter_addresses",
                               return_value=[record]), \
                mock.patch.object(device_features, "load_settings",
                                  return_value={"scan_force_devices": [],
                                                "scan_force_subnets": []}):
            signature = host._network_signature()

        self.assertEqual(len(signature), 1)
        self.assertEqual(signature[0][1], "vEthernet (External)")


class GuardianHealthTests(unittest.TestCase):
    """issue #22：5G 下 adb_wifi_enabled 被固件置 0 时，5555 TCP ADB 仍正常，保活判定不应失败。"""

    def _status(self, *, wifi="0", adb_enabled="1", adbd="running", user_state="User 0: installed=true stopped=false"):
        accessibility = device_features.GUARDIAN_ACCESSIBILITY
        calls = []
        payload = "\n".join([
            f"__SERVICES__={accessibility}",
            f"__USER_STATE__={user_state}",
            "__LEGACY__=",
            "__INSTALLED__=package:/data/app/guardian.apk",
            "__PID__=4321",
            "__MASK__=-134250497",
            f"__ADB_EN__={adb_enabled}",
            f"__ADB_WIFI__={wifi}",
            "__SVC_PORT__=5555",
            "__PER_PORT__=5555",
            f"__ADBD__={adbd}",
        ])

        class FakeAdb:
            def transaction(self):
                return nullcontext()

            def shell(self, cmd):
                calls.append(cmd)
                return payload

        class Host(device_features.DeviceFeaturesMixin):
            adb = FakeAdb()

        status = device_features.DeviceFeaturesMixin._read_guardian_status(Host())
        self.assertEqual(len(calls), 1)
        return status

    def test_wifi_disabled_on_5g_still_healthy(self):
        status = self._status(wifi="0")
        self.assertEqual(status["adb_wifi_enabled"], "0")
        self.assertTrue(status["ok"])

    def test_adb_disabled_is_unhealthy(self):
        status = self._status(adb_enabled="0")
        self.assertFalse(status["ok"])

    def test_apply_guardian_status_surfaces_adbd_and_stopped_reasons(self):
        class FakeLabel:
            text = ""
            style = ""

            def setText(self, text):
                self.text = text

            def setStyleSheet(self, style):
                self.style = style

        class Host(device_features.DeviceFeaturesMixin):
            guardian_status_label = FakeLabel()

        host = Host()
        status = self._status(adbd="stopped", user_state="User 0: installed=true stopped=true")
        self.assertFalse(status["ok"])
        host._apply_guardian_status(status)
        self.assertIn("adbd 未运行", host.guardian_status_label.text)
        self.assertIn("保活应用被系统停止", host.guardian_status_label.text)

    def test_guardian_install_enables_ipreach_disconnect(self):
        shells = []

        class FakeAdb:
            ip = "192.168.1.9"

            def shell(self, cmd, timeout=None):
                shells.append(cmd)
                return ""

        class Host(device_features.DeviceFeaturesMixin):
            adb = FakeAdb()

            def _enable_guardian_accessibility(self):
                pass

            def _start_guardian_commands(self):
                pass

        with mock.patch.object(device_features, "adb_run", return_value="Success"):
            Host()._guardian_install_and_configure("guardian.apk")

        self.assertTrue(
            any("cmd wifi set-ipreach-disconnect enabled" in cmd for cmd in shells),
            f"Expected ipreach-disconnect command in {shells}",
        )


class SoundOutputDevicePipelineTests(unittest.TestCase):
    """声音输出在 sourcePage 键表、预设快照采集及轮询应用中的行为。"""

    def test_source_page_includes_sound_output_key(self):
        from mimonitor_toolbox import core

        class Probe(device_features.DeviceFeaturesMixin):
            pass

        probe = Probe()
        probe.initialize_device_features()
        self.assertIn(
            core.SOUND_OUTPUT_SETTINGS_KEY,
            probe._page_data_keys["sourcePage"]["settings"],
        )

    def test_read_picture_values_captures_and_normalizes_sound_output(self):
        from mimonitor_toolbox import core

        class FakeAdb:
            def transaction(self):
                return nullcontext()

            def shell(self, _cmd, check=False):
                return "picture_mode=14\npicture_contrast=50\n"

            def jni_batch_get_or_single(self, keys, check=False):
                if keys == ["g_video__freesync_switch"]:
                    return {"g_video__freesync_switch": "0"}
                return {}

            def get(self, key, check=False):
                if key == core.SOUND_OUTPUT_SETTINGS_KEY:
                    return "3"
                return "23"

        class Host(device_features.DeviceFeaturesMixin):
            adb = FakeAdb()

        vals = Host()._read_picture_values()
        self.assertEqual(vals[core.SOUND_OUTPUT_SETTINGS_KEY], 8)

    def test_read_picture_values_captures_320_game_menu_audio_and_light(self):
        from mimonitor_toolbox import core

        class FakeAdb:
            def transaction(self):
                return nullcontext()

            def shell(self, _cmd, check=False):
                return "\n".join([
                    "picture_mode=10",
                    "front_sight_index=null",
                    "mt_game_dynamic_ft=null",
                    "mt_game_scope=5",
                    "mt_game_scope_night=1",
                    "monitor_menu_fps_counter=2",
                    "monitor_menu_stopwatch=null",
                    "monitor_menu_timer=300",
                    "atmosphere_light_switcher_pm2=2",
                    "atmosphere_light_illumination=12",
                    "atmosphere_light_color_temp=null",
                    "atmosphere_light_color_value=3",
                ])

            def jni_batch_get_or_single(self, keys, check=False):
                mapping = {
                    "g_video__freesync_switch": "3",
                    "g_fusion_picture__hdmi_edid_version": "5",
                }
                return {k: mapping[k] for k in keys if k in mapping}

            def get(self, key, check=False):
                if key == core.SOUND_OUTPUT_SETTINGS_KEY:
                    return "8"
                return "23"

            def media_volume(self, check=False):
                return 42

            def media_muted(self, check=False):
                return True

        class Host(device_features.DeviceFeaturesMixin):
            adb = FakeAdb()

        vals = Host()._read_picture_values()
        self.assertEqual(vals["mode_320"], 1)
        self.assertEqual(vals["freesync"], 1)
        self.assertEqual(vals["front_sight_index"], 0)
        self.assertEqual(vals["mt_game_dynamic_ft"], 0)
        self.assertEqual(vals["mt_game_scope"], 5)
        self.assertEqual(vals["mt_game_scope_night"], 1)
        self.assertEqual(vals["monitor_menu_fps_counter"], 2)
        self.assertEqual(vals["monitor_menu_stopwatch"], 0)
        self.assertEqual(vals["monitor_menu_timer"], 300)
        self.assertEqual(vals["volume_music_speaker"], 42)
        self.assertEqual(vals["media_muted"], 1)
        self.assertEqual(vals["atmosphere_light_switcher_pm2"], 2)
        self.assertEqual(vals["atmosphere_light_illumination"], 12)
        self.assertEqual(vals["atmosphere_light_color_temp"], 1)
        self.assertEqual(vals["atmosphere_light_color_value"], 3)

    def test_apply_polled_values_normalizes_arc_and_updates_label_and_buttons(self):
        from mimonitor_toolbox import core

        highlighted = []

        class FakeLabel:
            def __init__(self):
                self.text = None

            def setText(self, text):
                self.text = text

        class Host(device_features.DeviceFeaturesMixin):
            current_vals = {}
            sliders = {}
            state_buttons = {
                core.SOUND_OUTPUT_SETTINGS_KEY: {0: "btn0", 8: "btn8", 5: "btn5"}
            }
            sound_output_label = FakeLabel()

            def _highlight_btn(self, btn, active):
                highlighted.append((btn, active))

        host = Host()
        host._apply_polled_values({core.SOUND_OUTPUT_SETTINGS_KEY: "3"})
        self.assertEqual(host.current_vals[core.SOUND_OUTPUT_SETTINGS_KEY], 8)
        self.assertEqual(host.sound_output_label.text, "HDMI(eARC)")
        self.assertEqual(
            highlighted,
            [("btn0", False), ("btn8", True), ("btn5", False)],
        )

    def test_source_poll_still_emits_source_if_sound_output_fails(self):
        from mimonitor_toolbox import core

        page = SimpleNamespace(objectName=lambda: "sourcePage")

        class FakeAdb:
            def transaction(self):
                return nullcontext()

            def get(self, key, check=False):
                if key == core.SOUND_OUTPUT_SETTINGS_KEY:
                    raise RuntimeError("not supported")
                return "24"

        class Host(device_features.DeviceFeaturesMixin):
            adb_connected = True
            _cleanup_done = False
            _windows_session_ending = False
            _source_poll_armed = True
            _source_poll_checking = False
            stackedWidget = SimpleNamespace(currentWidget=lambda: page)
            adb = FakeAdb()
            values_signal = FakeSignal()

            def _adb_channel_busy(self):
                return False

        host = Host()
        with mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()):
            host._poll_source_state()

        self.assertEqual(
            host.values_signal.events,
            [({"mitv.tvplayer.hdmi.last.source": 24},)],
        )

    def test_refresh_source_page_normalizes_arc_sound_output(self):
        from mimonitor_toolbox import core

        class FakeAdb:
            def transaction(self):
                return nullcontext()

            def shell(self, _cmd):
                return (
                    "mitv.tvplayer.hdmi.last.source=23\n"
                    f"{core.SOUND_OUTPUT_SETTINGS_KEY}=3\n"
                )

        class Host(device_features.DeviceFeaturesMixin):
            pass

        host = Host()
        host.initialize_device_features()
        host.adb_connected = True
        host.adb = FakeAdb()
        host.values_signal = FakeSignal()
        host.page_refresh_finished = FakeSignal()
        host._page_loading = set()
        host._page_loaded = set()
        host._mark_adb_busy = lambda _s=4.0: None
        host._show_loading_overlay = lambda _p: None
        host.log = lambda _m: None

        with mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()):
            host._refresh_page_data("sourcePage")

        self.assertEqual(
            host.values_signal.events,
            [({
                "mitv.tvplayer.hdmi.last.source": 23,
                core.SOUND_OUTPUT_SETTINGS_KEY: 8,
            },)],
        )
        self.assertEqual(
            host.page_refresh_finished.events,
            [("sourcePage", True)],
        )

    def test_refresh_source_page_and_poll_include_media_volume_and_mute(self):
        page = SimpleNamespace(objectName=lambda: "sourcePage")

        class FakeAdb:
            def transaction(self):
                return nullcontext()

            def shell(self, _cmd):
                return "mitv.tvplayer.hdmi.last.source=23\n"

            def get(self, key, check=False):
                return "23" if key == "mitv.tvplayer.hdmi.last.source" else "0"

            def media_volume(self, check=False):
                return 32

            def media_muted(self, check=False):
                return True

        class Host(device_features.DeviceFeaturesMixin):
            pass

        host = Host()
        host.initialize_device_features()
        host.adb_connected = True
        host.adb = FakeAdb()
        host.values_signal = FakeSignal()
        host.page_refresh_finished = FakeSignal()
        host._page_loading = set()
        host._page_loaded = set()
        host._mark_adb_busy = lambda _s=4.0: None
        host._show_loading_overlay = lambda _p: None
        host.log = lambda _m: None

        with mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()):
            host._refresh_page_data("sourcePage")

        self.assertEqual(
            host.values_signal.events[-1][0]["volume_music_speaker"],
            32,
        )
        self.assertEqual(
            host.values_signal.events[-1][0]["media_muted"],
            1,
        )

        host.values_signal.events.clear()
        host.stackedWidget = SimpleNamespace(currentWidget=lambda: page)
        host._source_poll_armed = True
        host._source_poll_checking = False
        host._adb_channel_busy = lambda: False

        with mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()):
            host._poll_source_state()

        self.assertEqual(host.values_signal.events[-1][0]["volume_music_speaker"], 32)
        self.assertEqual(host.values_signal.events[-1][0]["media_muted"], 1)

    def test_apply_polled_values_syncs_volume_slider_and_mute_button(self):
        synced = []
        highlighted = []
        fake_slider = SimpleNamespace(isSliderDown=lambda: False)

        class Host(device_features.DeviceFeaturesMixin):
            current_vals = {}
            sliders = {"volume_music_speaker": (fake_slider, "lbl")}
            state_buttons = {}
            sound_mute_btn = "mute_btn"

            def _sync_slider_value(self, slider, label_widget, display_val):
                synced.append((slider, label_widget, display_val))

            def _highlight_btn(self, btn, active):
                highlighted.append((btn, active))

        host = Host()
        host._apply_polled_values({"volume_music_speaker": 28, "media_muted": 1})
        self.assertEqual(host.current_vals["volume_music_speaker"], 28)
        self.assertEqual(host.current_vals["media_muted"], 1)
        self.assertEqual(synced, [(fake_slider, "lbl", 28)])
        self.assertEqual(highlighted, [("mute_btn", True)])


class MemcJniOverrideTests(unittest.TestCase):
    def test_apply_picture_jni_overrides_picks_normal_vs_game_memc_key(self):
        from mimonitor_toolbox.core import MEMC_GAME_JNI_KEY, MEMC_JNI_KEY, MEMC_SETTINGS_KEY

        jni = {MEMC_JNI_KEY: 2, MEMC_GAME_JNI_KEY: 3}

        normal_settings = {"picture_mode": 9, MEMC_SETTINGS_KEY: 0}
        device_features.apply_picture_jni_overrides(normal_settings, jni)
        self.assertEqual(normal_settings[MEMC_SETTINGS_KEY], 2)

        for game_mode in (10, 64, 13, 16):
            game_settings = {"picture_mode": game_mode, MEMC_SETTINGS_KEY: 0}
            device_features.apply_picture_jni_overrides(game_settings, jni)
            self.assertEqual(game_settings[MEMC_SETTINGS_KEY], 3)

    def test_picture_page_keys_include_memc_settings_and_both_jni_keys(self):
        from mimonitor_toolbox.core import MEMC_GAME_JNI_KEY, MEMC_JNI_KEY, MEMC_SETTINGS_KEY

        class Host(device_features.DeviceFeaturesMixin, QObject):
            pass

        host = Host()
        host.initialize_device_features()
        pic = host._page_data_keys["picturePage"]
        self.assertIn(MEMC_SETTINGS_KEY, pic["settings"])
        self.assertIn(MEMC_JNI_KEY, pic["jni"])
        self.assertIn(MEMC_GAME_JNI_KEY, pic["jni"])


class HdmiGameModeReadbackTests(unittest.TestCase):
    """HDMI 下游戏页回读需按 hdmi_edid 识别 5/6 与真实 FreeSync 状态。"""

    def test_parse_hdmi_edid_flags_all_combinations(self):
        from mimonitor_toolbox import core

        self.assertEqual(core.parse_hdmi_edid_flags(1, 0), (0, 0))
        self.assertEqual(core.parse_hdmi_edid_flags(3, 3), (0, 1))
        self.assertEqual(core.parse_hdmi_edid_flags(5, 3), (1, 1))
        self.assertEqual(core.parse_hdmi_edid_flags(6, 0), (1, 0))
        # OSD 单关 FS 留下 switch=2，或旧逻辑留下 switch=3，均以 edid=6 为准判定 FS 关
        self.assertEqual(core.parse_hdmi_edid_flags(6, 2), (1, 0))
        self.assertEqual(core.parse_hdmi_edid_flags(6, 3), (1, 0))
        # 未知/缺失 EDID 时回退 freesync_switch
        self.assertEqual(core.parse_hdmi_edid_flags(None, 3), (0, 1))


class DaemonSnapshotTests(unittest.TestCase):
    """混合加速 (Daemon) 下 _read_picture_values / _refresh_page_data / _poll_source_state 单次快照与回退。"""

    def _host(self, adb_obj):
        class Host(device_features.DeviceFeaturesMixin):
            def __init__(self):
                self.initialize_device_features()
                self.adb = adb_obj
                self.adb_connected = True
                self.logs = []
                self.values_signal = FakeSignal()
                self.jni_values_signal = FakeSignal()
                self.page_refresh_finished = FakeSignal()
                self._source_poll_armed = True
                self._source_poll_checking = False
                self._picture_mode_switch_seq = 0
                self._cleanup_done = False
                self._windows_session_ending = False

            def log(self, message):
                self.logs.append(message)

            def _mark_adb_busy(self, _seconds=0.0):
                pass

            def _adb_channel_busy(self):
                return False

            def _show_loading_overlay(self, _page):
                pass

            def _source_page_is_active(self):
                return True

        return Host()

    def test_read_picture_values_uses_daemon_snapshot_single_roundtrip(self):
        class DaemonAdb:
            connection_mode = "daemon"

            def __init__(self):
                self.queries = 0
                self.shell_calls = []

            def is_daemon_mode(self):
                return True

            def transaction(self):
                return nullcontext()

            def daemon_query(self, settings_keys=(), jni_keys=(), flags=(), check=False):
                self.queries += 1
                return {
                    "settings": {
                        "picture_mode": "14",
                        "picture_brightness": "70",
                        "picture_contrast": "50",
                        "atmosphere_light_switcher_pm2": "1",
                        "mitv.tvplayer.hdmi.last.source": "23",
                        device_features.SOUND_OUTPUT_SETTINGS_KEY: "8",
                    },
                    "jni": {
                        "g_disp__disp_back_light": 60,
                        "g_video__clr_temp": 1,
                        "g_video__vid_local_dimming": 2,
                        "g_video__vid_hdr_tone_mapping_mode": 0,
                        "g_video__light_sensor_switch": 0,
                        "g_video__freesync_switch": 3,
                        "g_fusion_picture__hdmi_edid_version": 5,
                    },
                    "flags": {"volume": "38", "muted": "0"},
                    "elapsed_ms": 11,
                }

            def shell(self, cmd, check=False):
                self.shell_calls.append(cmd)
                raise AssertionError("Daemon 快照命中时不应走 adb shell")

            def jni_batch_get_or_single(self, *_args, **_kwargs):
                raise AssertionError("Daemon 快照命中时不应额外查 JNI")

            def get(self, *_args, **_kwargs):
                raise AssertionError("Daemon 快照命中时不应额外 get")

            def media_volume(self, **_kwargs):
                raise AssertionError("Daemon 快照命中时不应额外查音量")

            def media_muted(self, **_kwargs):
                raise AssertionError("Daemon 快照命中时不应额外查静音")

        adb_obj = DaemonAdb()
        host = self._host(adb_obj)
        with mock.patch.object(device_features, "load_settings", return_value={"connection_mode": "daemon"}):
            vals = host._read_picture_values()

        self.assertEqual(adb_obj.queries, 1)
        self.assertEqual(vals["picture_mode"], 14)
        self.assertEqual(vals["picture_brightness"], 70)
        self.assertEqual(vals["picture_local_dimming"], 2)
        self.assertEqual(vals["mode_320"], 1)
        self.assertEqual(vals["freesync"], 1)
        self.assertEqual(vals[device_features.SOUND_OUTPUT_SETTINGS_KEY], 8)
        self.assertEqual(vals["volume_music_speaker"], 38)
        self.assertEqual(vals["media_muted"], 0)
        self.assertEqual(vals["atmosphere_light_switcher_pm2"], 1)

    def test_read_picture_values_falls_back_to_adb_when_daemon_returns_none(self):
        class FallbackAdb:
            connection_mode = "daemon"

            def __init__(self):
                self.shell_called = 0

            def is_daemon_mode(self):
                return True

            def transaction(self):
                return nullcontext()

            def daemon_query(self, **_kwargs):
                return None

            def shell(self, _cmd, check=False):
                self.shell_called += 1
                return "picture_mode=14\npicture_brightness=55\n"

            def get(self, key, check=False):
                if key == "mitv.tvplayer.hdmi.last.source":
                    return "29"
                if key == device_features.SOUND_OUTPUT_SETTINGS_KEY:
                    return "0"
                return ""

            def jni_batch_get_or_single(self, keys, check=False):
                out = {k: 0 for k in keys}
                if "g_disp__disp_back_light" in out:
                    out["g_disp__disp_back_light"] = 45
                if "g_video__vid_local_dimming" in out:
                    out["g_video__vid_local_dimming"] = 3
                if "g_video__dp_adaptive_sync" in out:
                    out["g_video__dp_adaptive_sync"] = 1
                if "g_fusion_picture__dp_edid_version" in out:
                    out["g_fusion_picture__dp_edid_version"] = 3
                return out

            def media_volume(self, **_kwargs):
                return 25

            def media_muted(self, **_kwargs):
                return True

        adb_obj = FallbackAdb()
        host = self._host(adb_obj)
        with mock.patch.object(device_features, "load_settings", return_value={"connection_mode": "daemon"}):
            vals = host._read_picture_values()

        self.assertEqual(adb_obj.shell_called, 1)
        self.assertEqual(vals["picture_local_dimming"], 3)
        self.assertEqual(vals["mode_320"], 1)
        self.assertEqual(vals["freesync"], 1)
        self.assertEqual(vals["volume_music_speaker"], 25)
        self.assertEqual(vals["media_muted"], 1)

    def test_refresh_page_data_and_poll_source_state_use_daemon_query(self):
        class DaemonAdb:
            connection_mode = "daemon"

            def __init__(self):
                self.calls = []

            def is_daemon_mode(self):
                return True

            def transaction(self):
                return nullcontext()

            def daemon_query(self, settings_keys=(), jni_keys=(), flags=(), check=False):
                self.calls.append((tuple(settings_keys), tuple(jni_keys), tuple(flags)))
                return {
                    "settings": {
                        "mitv.tvplayer.hdmi.last.source": "23",
                        device_features.SOUND_OUTPUT_SETTINGS_KEY: "8",
                        "picture_mode": "14",
                    },
                    "jni": {
                        "g_disp__disp_back_light": 52,
                        "g_video__freesync_switch": 3,
                        "g_fusion_picture__hdmi_edid_version": 5,
                    },
                    "flags": {"volume": "40", "muted": "1"},
                    "elapsed_ms": 8,
                }

            def shell(self, *_args, **_kwargs):
                raise AssertionError("Daemon 刷新命中时不该回退 adb shell")

            def get(self, *_args, **_kwargs):
                raise AssertionError("Daemon 轮询命中时不该回退 adb get")

            def media_volume(self, **_kwargs):
                raise AssertionError("Daemon 命中时不该调 media_volume")

            def media_muted(self, **_kwargs):
                raise AssertionError("Daemon 命中时不该调 media_muted")

        adb_obj = DaemonAdb()
        host = self._host(adb_obj)
        with mock.patch.object(device_features, "load_settings", return_value={"connection_mode": "daemon"}), \
                mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()):
            host._refresh_page_data("picturePage")
            host._refresh_page_data("sourcePage")
            host._poll_source_state()

        self.assertEqual(len(adb_obj.calls), 3)
        self.assertGreaterEqual(len(host.values_signal.events), 3)
        self.assertEqual(host.jni_values_signal.events[0][0]["g_disp__disp_back_light"], 52)
        self.assertEqual(host.values_signal.events[1][0]["volume_music_speaker"], 40)
        self.assertEqual(host.values_signal.events[1][0]["media_muted"], 1)
        self.assertEqual(host.values_signal.events[2][0]["mitv.tvplayer.hdmi.last.source"], 23)

    def test_refresh_page_data_uses_chinese_detail_logs_and_releases_busy_lock(self):
        from contextlib import nullcontext
        from mimonitor_toolbox import device_features

        class DaemonAdb:
            def is_daemon_mode(self):
                return True

            def transaction(self):
                return nullcontext()

            def daemon_query(self, settings_keys=(), jni_keys=(), flags=(), check=False):
                return {
                    "settings": {"picture_mode": "14"},
                    "jni": {k: 0 for k in jni_keys},
                    "flags": {},
                    "elapsed_ms": 5,
                }

            def shell(self, *_args, **_kwargs):
                return ""

        with mock.patch.object(device_features, "load_settings", return_value={"connection_mode": "daemon"}), \
                mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()):
            host = self._host(DaemonAdb())
            detail_logs = []
            host.log_detail = detail_logs.append
            host._hide_loading_overlay = lambda _name: None
            host._mark_adb_busy = lambda secs=2.0: setattr(
                host,
                "_adb_busy_until",
                max(host._adb_busy_until, time.monotonic() + secs),
            )
            host._refresh_page_data("picturePage")

        self.assertGreater(host._adb_busy_until, 0.0)
        host._finish_page_refresh("picturePage", True)
        self.assertEqual(host._adb_busy_until, 0.0)
        self.assertEqual(host.logs, [])
        self.assertEqual(
            detail_logs,
            ["正在刷新「画面设置」数据...", "「画面设置」数据刷新完成"],
        )

    def test_disconnect_adb_resets_daemon_state_and_skips_stale_emit_after_reconnect(self):
        from contextlib import nullcontext
        from mimonitor_toolbox import adb as adb_runtime, device_features

        adb_obj = adb_runtime.Adb("192.168.1.9", connection_mode="daemon")
        adb_obj._daemon_ip = "192.168.1.9"
        adb_obj._daemon_forward_port = 50001
        adb_obj._daemon_ready = True
        adb_obj._daemon_jar_healed_ip = "192.168.1.9"

        host = self._host(adb_obj)
        host.status_signal = FakeSignal()
        host._connection_intent_generation = 0
        host._scan_running = False
        host._cancel_resume_reconnect = lambda: None
        host._stop_source_polling = lambda: None
        host._invalidate_connection_intent = lambda: setattr(
            host, "_connection_intent_generation", host._connection_intent_generation + 1
        ) or host._connection_intent_generation

        queued = []
        with mock.patch.object(device_features, "async_run", side_effect=queued.append), \
                mock.patch.object(device_features, "adb_run", return_value="") as adb_run_mock:
            host.disconnect_adb()
            self.assertEqual(adb_obj.ip, "")
            self.assertIsNone(adb_obj._daemon_forward_port)
            self.assertFalse(adb_obj._daemon_ready)
            # 主线程点击断开即刻切回未连接状态，不等待后台 adb_run
            self.assertEqual(host.status_signal.events, [("未连接",)])
            # 断开期间立即发起了新连接意图，延迟执行的旧断开回调不应触发 adb disconnect 或重复覆盖状态
            host._invalidate_connection_intent()
            queued[0]()
            adb_run_mock.assert_not_called()
            self.assertEqual(host.status_signal.events, [("未连接",)])

    def test_disconnect_adb_recovers_when_ip_empty_or_connect_in_progress(self):
        from mimonitor_toolbox import adb as adb_runtime, device_features

        adb_obj = adb_runtime.Adb("", connection_mode="daemon")
        host = self._host(adb_obj)
        host.status_signal = FakeSignal()
        host.adb_connected = True
        host._connection_in_progress = True
        host._connection_intent_generation = 0
        host._scan_running = False
        host._cancel_resume_reconnect = lambda: None
        host._stop_source_polling = lambda: None
        host._invalidate_connection_intent = lambda: setattr(
            host, "_connection_intent_generation", host._connection_intent_generation + 1
        ) or host._connection_intent_generation

        with mock.patch.object(device_features, "async_run") as async_mock:
            host.disconnect_adb()

        async_mock.assert_not_called()
        self.assertFalse(host._connection_in_progress)
        self.assertEqual(host.status_signal.events, [("未连接",)])

    def test_connect_skips_connected_emit_when_disconnected_during_daemon_warm(self):
        from mimonitor_toolbox import adb as adb_runtime, device_features

        adb_obj = adb_runtime.Adb("192.168.1.9", connection_mode="daemon")
        host = self._host(adb_obj)
        host.ip_entry = mock.Mock()
        host.ip_entry.text.return_value = "192.168.1.9"
        host.status_signal = FakeSignal()
        host.message_signal = FakeSignal()
        host.adb_connected = False
        host._connection_in_progress = False
        host._connection_intent_generation = 0
        host._scan_running = False
        host._cancel_resume_reconnect = lambda: None
        host._cancel_scan = lambda reason=None: False
        host._stop_source_polling = lambda: None
        host._invalidate_connection_intent = lambda: setattr(
            host, "_connection_intent_generation", host._connection_intent_generation + 1
        ) or host._connection_intent_generation

        def cancel_during_warm(*args, **kwargs):
            host.disconnect_adb()
            return False

        with mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()), \
                mock.patch.object(device_features, "adb_run", return_value=""), \
                mock.patch.object(device_features, "ensure_adb_server", return_value=True), \
                mock.patch.object(device_features, "update_settings"), \
                mock.patch.object(device_features, "unignore_scan_ip"), \
                mock.patch.object(adb_obj, "connect", return_value=True), \
                mock.patch.object(adb_obj, "check_and_heal_jar", return_value=True), \
                mock.patch.object(adb_obj, "get_model", return_value="MiMonitor"), \
                mock.patch.object(device_features, "_warm_daemon_for_adb", side_effect=cancel_during_warm):
            host.connect()

        self.assertEqual(host.status_signal.events[-1], ("未连接",))
        self.assertNotIn(("已连接: MiMonitor",), host.status_signal.events)
        self.assertFalse(host._connection_in_progress)

    def test_keepalive_and_monitor_skip_during_active_resume_states(self):
        from mimonitor_toolbox import adb as adb_runtime, device_features

        for flag in (
            "_resume_reconnect_active",
            "_resume_waiting_for_network",
            "_resume_discovery_checking",
            "_resume_manual_selection_required",
        ):
            with self.subTest(flag=flag):
                host = self._host(adb_runtime.Adb("192.168.1.9"))
                setattr(host, flag, True)
                host._adb_keepalive_checking = False
                host._adb_server_monitor_checking = False
                host._adb_server_retry_after = 0.0
                host._adb_busy_until = 0.0
                with mock.patch.object(device_features, "async_run") as async_mock:
                    host._keep_adb_alive()
                    host._monitor_adb_server()
                async_mock.assert_not_called()

    def test_connect_failure_clears_ip_and_disconnect_captures_was_resuming(self):
        from mimonitor_toolbox import adb as adb_runtime, device_features

        adb_obj = adb_runtime.Adb("192.168.1.55")
        host = self._host(adb_obj)
        host.ip_entry = mock.Mock()
        host.ip_entry.text.return_value = "192.168.1.55"
        host.status_signal = FakeSignal()
        host.message_signal = FakeSignal()
        host.adb_connected = False
        host._connection_in_progress = False
        host._connection_intent_generation = 0
        host._scan_running = False
        host._cancel_resume_reconnect = lambda: None
        host._cancel_scan = lambda reason=None: False
        host._stop_source_polling = lambda: None
        host._invalidate_connection_intent = lambda: setattr(
            host, "_connection_intent_generation", host._connection_intent_generation + 1
        ) or host._connection_intent_generation

        with mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()), \
                mock.patch.object(device_features, "ensure_adb_server", return_value=True), \
                mock.patch.object(adb_obj, "connect", return_value=False):
            host.connect()

        self.assertEqual(adb_obj.ip, "")
        self.assertEqual(host.status_signal.events[-1], ("连接失败",))
        self.assertFalse(host._connection_in_progress)

        host2 = self._host(adb_runtime.Adb("192.168.1.55"))
        host2.status_signal = FakeSignal()
        host2.adb_connected = False
        host2._resume_reconnect_active = True
        host2._connection_in_progress = False
        host2._connection_intent_generation = 0
        host2._scan_running = False
        host2._cancel_resume_reconnect = lambda: setattr(host2, "_resume_reconnect_active", False)
        host2._stop_source_polling = lambda: None
        host2._invalidate_connection_intent = lambda: 1
        host2.disconnect_adb()
        self.assertEqual(host2.status_signal.events, [("未连接",)])

    def test_refresh_page_data_empty_shell_marks_unloaded_and_game_daemon_empty_jni_falls_back(self):
        from mimonitor_toolbox import adb as adb_runtime, device_features

        adb_empty = adb_runtime.Adb("192.168.1.9", connection_mode="adb")
        host = self._host(adb_empty)
        host.adb_connected = True
        host._page_data_keys = {"picturePage": {"settings": ["picture_backlight"], "jni": []}}
        host._page_loading = set()
        host._page_loaded = set()
        host.values_signal = FakeSignal()
        host.jni_values_signal = FakeSignal()
        host.page_refresh_finished = FakeSignal()
        host._show_loading_overlay = lambda _p: None
        host._hide_loading_overlay = lambda _p: None
        host._mark_adb_busy = lambda _s: None
        host._connection_intent_generation = 0

        with mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()), \
                mock.patch.object(adb_empty, "shell", return_value=""):
            host._refresh_page_data("picturePage")

        page_name, loaded = host.page_refresh_finished.events[0]
        self.assertEqual(page_name, "picturePage")
        self.assertFalse(loaded)

        daemon_adb = adb_runtime.Adb("192.168.1.9", connection_mode="daemon")
        host2 = self._host(daemon_adb)
        host2.adb_connected = True
        host2._page_data_keys = {
            "gamePage": {
                "settings": ["mitv.tvplayer.hdmi.last.source"],
                "jni": [],
                "jni_mode": True,
            }
        }
        host2._page_loading = set()
        host2._page_loaded = set()
        host2.values_signal = FakeSignal()
        host2.jni_values_signal = FakeSignal()
        host2.page_refresh_finished = FakeSignal()
        host2._show_loading_overlay = lambda _p: None
        host2._hide_loading_overlay = lambda _p: None
        host2._mark_adb_busy = lambda _s: None
        host2._connection_intent_generation = 0

        with mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()), \
                mock.patch.object(
                    daemon_adb,
                    "daemon_query",
                    return_value={"settings": {"mitv.tvplayer.hdmi.last.source": "HDMI1"}, "jni": {}},
                ), \
                mock.patch.object(
                    daemon_adb,
                    "shell",
                    return_value="mitv.tvplayer.hdmi.last.source=HDMI1\n",
                ), \
                mock.patch.object(
                    daemon_adb,
                    "jni_batch_get_or_single",
                    return_value={
                        "g_fusion_picture__hdmi_edid_version": "4",
                        "g_video__freesync_switch": "1",
                    },
                ) as jni_fallback:
            host2._refresh_page_data("gamePage")

        jni_fallback.assert_called_once()
        self.assertTrue(host2.page_refresh_finished.events[0][1])
        jv = host2.jni_values_signal.events[0][0]
        self.assertEqual(jv.get("mode_320"), 0)
        self.assertEqual(jv.get("freesync"), 0)

    def test_guardian_deployment_releases_transaction_during_sleep_and_checks_reconnect_error(self):
        from contextlib import contextmanager
        from mimonitor_toolbox import adb as adb_runtime, device_features

        adb_obj = adb_runtime.Adb("192.168.1.9")
        tx_state = {"active": False, "sleep_in_tx": None}

        @contextmanager
        def tracking_tx():
            tx_state["active"] = True
            try:
                yield
            finally:
                tx_state["active"] = False

        adb_obj.transaction = tracking_tx
        host = self._host(adb_obj)
        host.adb_connected = True
        host._connection_intent_generation = 0
        host.check_connection = lambda: True
        host.guardian_status_signal = FakeSignal()
        host.message_signal = FakeSignal()
        host._guardian_shell = lambda _cmd: ""
        host._guardian_install_and_configure = lambda _path: None
        host._read_guardian_status = lambda: {"ok": True}

        def fake_sleep(_secs):
            tx_state["sleep_in_tx"] = tx_state["active"]

        with mock.patch.object(device_features, "get_guardian_apk_path", return_value="guardian.apk"), \
                mock.patch.object(device_features.os.path, "exists", return_value=True), \
                mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()), \
                mock.patch.object(device_features.time, "sleep", side_effect=fake_sleep), \
                mock.patch.object(adb_obj, "reconnect", return_value=(False, "offline")):
            host._deploy_guardian()

        self.assertIs(tx_state["sleep_in_tx"], False)
        self.assertIn("error", host.guardian_status_signal.events[-1][0])

    def test_install_apk_disconnect_cleanup_and_polled_backlight_dedup(self):
        from PyQt6.QtWidgets import QLabel, QSlider
        from mimonitor_toolbox import adb as adb_runtime, device_features

        adb_obj = adb_runtime.Adb("192.168.1.9")
        host = self._host(adb_obj)
        host.adb_connected = True
        host._connection_intent_generation = 0
        host._apk_install_in_progress = False
        host.apk_install_finished = FakeSignal()
        host._install_dialog = None
        host._show_install_progress_dialog = lambda _name: None

        fake_install_dlg = mock.Mock()
        host._show_message_box = mock.Mock()
        with mock.patch.object(device_features.QFileDialog, "getOpenFileName", return_value=("demo.apk", "")), \
                mock.patch.object(device_features, "InstallProgressDialog", return_value=fake_install_dlg), \
                mock.patch.object(device_features, "async_run", side_effect=lambda fn: fn()), \
                mock.patch.object(device_features, "adb_run", side_effect=lambda *a, **k: setattr(host, "adb_connected", False) or "Success"):
            host._install_apk()

        self.assertEqual(host.apk_install_finished.events[0][0], False)
        host._on_apk_install_finished(*host.apk_install_finished.events[0])
        self.assertFalse(host._apk_install_in_progress)
        fake_install_dlg.accept.assert_called_once()
        fake_install_dlg.deleteLater.assert_called_once()

        slider = QSlider()
        slider.setRange(0, 100)
        label = QLabel()
        timer = mock.Mock()
        host2 = self._host(adb_obj)
        host2.current_vals = {}
        host2.sliders = {"backlight": (slider, label)}
        host2._slider_debounce_timers = {"backlight": timer}
        host2.state_buttons = {}
        host2._highlight_mode = lambda _m: None
        host2._active_picture_scene_mode = lambda: 0

        host2._apply_polled_values({
            "xiaomi_picture_backlight": 60,
            "picture_backlight": 40,
        })
        timer.stop.assert_called_once()
        self.assertEqual(slider.value(), 60)
        self.assertEqual(label.text(), "60")


if __name__ == "__main__":
    unittest.main()
