"""Win32 boundary tests.  All native calls are replaced; no real mode changes."""

import ctypes
import importlib
import sys
import threading
import unittest
from unittest import mock

from mimonitor_toolbox import win_processes as win


def _rule(rule_id="game", exe="Game.exe", path="", fallback=True):
    return {"id": rule_id, "exe": exe, "path": path, "allow_name_fallback": fallback}


class WindowSupplementTests(unittest.TestCase):
    def test_shell_links_release_only_owned_com_initialization(self):
        for hr in (0, 1, -2147417850, -2147467259):
            with mock.patch.object(win.sys, 'platform', 'win32'), \
                    mock.patch.object(win.ctypes, 'WinDLL', create=True) as dll:
                ole = dll.return_value
                ole.CoInitializeEx.return_value = hr
                ole.CoCreateInstance.return_value = -1
                self.assertEqual(win._read_lnk_details(['game.lnk']), [])
                ole.CoInitializeEx.assert_called_once_with(None, 2)
                self.assertEqual(ole.CoUninitialize.call_count, int(hr in (0, 1)))
                self.assertEqual(ole.CoCreateInstance.call_count, int(hr != -2147467259))

    def test_find_process_path_matches_case_and_skips_unreadable(self):
        items = [{'exe': 'game.exe', 'path': ''}, {'exe': 'GAME.exe', 'path': r'C:\G\game.exe'}]
        with mock.patch.object(win, 'list_programs', return_value=items):
            self.assertEqual(win.find_process_path('Game.EXE'), r'C:\G\game.exe')
            self.assertEqual(win.find_process_path(''), '')

    def test_find_exe_location_searches_shortcut_dirs_without_prompt(self):
        links = [(r'G:\Program Files (x86)\Overwatch\Overwatch Launcher.exe', r'G:\Program Files (x86)\Overwatch')]
        with mock.patch.object(win, 'find_process_path', return_value=''), \
                mock.patch.object(win, '_registry_exe_candidates', return_value=([], [])), \
                mock.patch.object(win, '_known_shell_dirs', return_value=['C:\\Start']), \
                mock.patch.object(win, '_lnk_files', return_value=['a.lnk']), \
                mock.patch.object(win, '_read_lnk_details', return_value=links), \
                mock.patch.object(win.os.path, 'isfile', side_effect=lambda p: p.endswith(r'_retail_\Overwatch.exe')), \
                mock.patch.object(win.os.path, 'isdir', return_value=True), \
                mock.patch.object(win, '_search_exe_tree', return_value=[r'G:\Program Files (x86)\Overwatch\_retail_\Overwatch.exe']) as tree:
            self.assertEqual(win.find_exe_location('Overwatch.exe', force=True),
                             r'G:\Program Files (x86)\Overwatch\_retail_\Overwatch.exe')
            # Second lookup is served from cache without scanning again.
            win.find_exe_location('Overwatch.exe')
        self.assertEqual(tree.call_count, 1)
    def test_missing_game_is_available_to_picker_and_observer(self):
        api = mock.Mock()
        api.window_pids.return_value = {1, 2, 3, 4}
        api.image_path.side_effect = {1: '', 2: r'C:\Games\Game.exe', 3: None, 4: r'C:\Other\Game.exe'}.__getitem__
        api.snapshot.side_effect = lambda: win._include_window_processes(api, [(1, 'existing.exe')])
        api.window_titles.return_value = {2: 'Game'}
        api.current_pid.return_value = 1
        api.session_id.side_effect = lambda pid: 2 if pid == 4 else 1
        with mock.patch.object(win, '_get_api', return_value=api):
            self.assertEqual([p['pid'] for p in win.list_programs()], [1, 2])
        self.assertEqual(win._sample(api, win._normalise_rules([_rule()])), ({2: {'game'}}, False))


class _Stop:
    """Deterministic Event substitute for idle and error-loop tests."""

    def __init__(self, waits=1):
        self.set_flag = False
        self.waits = []
        self.remaining = waits

    def is_set(self):
        return self.set_flag

    def set(self):
        self.set_flag = True

    def wait(self, seconds):
        self.waits.append(seconds)
        self.remaining -= 1
        if self.remaining <= 0:
            self.set()
        return self.is_set()


class _FakeAPI:
    def __init__(self, processes=()):
        self.processes = list(processes)
        self.sessions = {}
        self.paths = {}
        self.titles = {}
        self.closed = []
        self.opens = []
        self.snapshots = 0
        self.priority_calls = 0

    def current_pid(self):
        return 100

    def session_id(self, pid):
        value = self.sessions.get(pid, 1)
        if isinstance(value, Exception):
            raise value
        return value

    def snapshot(self):
        self.snapshots += 1
        return list(self.processes)

    def image_path(self, pid):
        return self.paths.get(pid)

    def window_titles(self):
        return self.titles

    def lower_thread_priority(self):
        self.priority_calls += 1

    def open_process(self, pid, access):
        self.opens.append((pid, access))
        return pid + 1000

    def close(self, handle):
        self.closed.append(handle)

    def wait(self, handles, timeout_ms):
        return None


class ProcessListingTests(unittest.TestCase):
    def test_non_windows_is_importable_and_queries_are_unavailable(self):
        with mock.patch.object(sys, "platform", "linux"), mock.patch.object(
            ctypes, "WinDLL", create=True
        ) as load:
            importlib.reload(win)
            self.assertEqual(win.list_programs(), [])
            self.assertIsNone(win.current_mode())
            with self.assertRaises(RuntimeError):
                win.fix_mode((1920, 1080, 320))
            stop = _Stop()
            emitted = []
            win.watch([_rule()], 300, stop, emitted.append)
            self.assertEqual(emitted, [None])
            load.assert_not_called()

    def test_listing_filters_sessions_and_preserves_inaccessible_programs(self):
        api = _FakeAPI([(30, "Other.exe"), (20, "Game.exe"), (10, "Admin.exe"), (40, "Gone.exe")])
        api.sessions = {30: 2, 40: OSError("already exited")}
        api.paths[20] = r"C:\Games\Game.exe"
        api.titles[20] = "Playing · Settings"
        with mock.patch.object(win, "_get_api", return_value=api):
            self.assertEqual(win.list_programs(), [
                {"pid": 10, "exe": "Admin.exe", "path": "", "title": ""},
                {"pid": 20, "exe": "Game.exe", "path": r"C:\Games\Game.exe", "title": "Playing · Settings"},
            ])

    def test_listing_snapshot_failure_is_not_raised_to_the_picker(self):
        api = _FakeAPI()
        with mock.patch.object(api, "snapshot", side_effect=OSError("denied")), mock.patch.object(
            win, "_get_api", return_value=api
        ):
            self.assertEqual(win.list_programs(), [])


class ProcessSampleTests(unittest.TestCase):
    def test_filename_match_ignores_case_and_needs_no_path_or_process_open(self):
        api = _FakeAPI([(20, "GAME.EXE"), (21, "NotGame.exe")])
        with mock.patch.object(api, "image_path", side_effect=AssertionError("unneeded query")):
            matches, unknown = win._sample(api, win._normalise_rules([_rule()]))
        self.assertEqual(matches, {20: {"game"}})
        self.assertFalse(unknown)
        self.assertEqual(api.opens, [])

    def test_locked_paths_use_windows_normalisation_and_not_name_on_mismatch(self):
        api = _FakeAPI([(20, "GAME.EXE")])
        api.paths[20] = r"C:\Games\Game.exe"
        rules = [_rule("exact", path="c:/games/./game.exe"),
                 _rule("wrong", path=r"D:\Games\Game.exe", fallback=True)]
        self.assertEqual(win._sample(api, win._normalise_rules(rules)), ({20: {"exact"}}, False))

    def test_denied_path_is_unknown_unless_name_fallback_was_allowed(self):
        api = _FakeAPI([(20, "Game.exe")])
        locked = _rule(path=r"C:\Games\Game.exe", fallback=False)
        self.assertEqual(win._sample(api, win._normalise_rules([locked])), ({}, True))
        locked["allow_name_fallback"] = True
        self.assertEqual(win._sample(api, win._normalise_rules([locked])), ({20: {"game"}}, False))

    def test_other_sessions_are_excluded_but_failed_candidate_session_is_unknown(self):
        api = _FakeAPI([(20, "Game.exe"), (21, "Game.exe")])
        api.sessions = {20: 2, 21: OSError("session unavailable")}
        self.assertEqual(win._sample(api, win._normalise_rules([_rule()])), ({}, True))
        api.sessions[21] = 2
        self.assertEqual(win._sample(api, win._normalise_rules([_rule()])), ({}, False))


class ProcessWatchTests(unittest.TestCase):
    def test_empty_rules_and_already_stopped_observer_do_not_scan(self):
        api = _FakeAPI()
        stop = _Stop()
        emitted = []
        with mock.patch.object(win, "_get_api", return_value=api):
            win.watch([], 300, stop, emitted.append)
            win.watch([_rule()], 300, stop, emitted.append)
        self.assertEqual(emitted, [set()])
        self.assertEqual(api.snapshots, 0)
        self.assertEqual(api.opens, [])

    def test_idle_empty_uses_clamped_event_wait_not_handles(self):
        for poll, expected in ((1, 0.15), (5000, 1.0), (None, 0.3)):
            with self.subTest(poll=poll):
                api = _FakeAPI()
                stop = _Stop()
                emitted = []
                with mock.patch.object(win, "_get_api", return_value=api):
                    win.watch([_rule()], poll, stop, emitted.append)
                self.assertEqual(emitted, [set()])
                self.assertEqual(stop.waits, [expected])
                self.assertEqual(api.priority_calls, 1)
                self.assertEqual(api.opens, [])

    def test_snapshot_failure_is_unknown_with_stop_aware_backoff(self):
        api = _FakeAPI()
        stop = _Stop(waits=3)
        emitted = []
        with mock.patch.object(api, "snapshot", side_effect=OSError("denied")), mock.patch.object(
            win, "_get_api", return_value=api
        ):
            win.watch([_rule()], 150, stop, emitted.append)
        self.assertEqual(emitted, [None, None, None])
        self.assertEqual(stop.waits, [1.0, 2.0, 5.0])

    def test_all_handles_denied_is_unknown_and_retries_without_spinning(self):
        api = _FakeAPI([(20, "Game.exe")])
        stop = _Stop(waits=2)
        emitted = []
        with mock.patch.object(api, "open_process", return_value=None), mock.patch.object(
            win, "_get_api", return_value=api
        ):
            win.watch([_rule()], 150, stop, emitted.append)
        self.assertEqual(emitted, [{"game"}, None, {"game"}, None])
        self.assertEqual(stop.waits, [1.0, 2.0])
        self.assertEqual(api.snapshots, 2)

    def test_active_heartbeat_uses_no_new_snapshot_and_closes_on_stop(self):
        api = _FakeAPI([(20, "Game.exe")])
        stop = threading.Event()
        emitted = []
        clock = [0.0]

        def wait(_handles, timeout_ms):
            clock[0] += timeout_ms / 1000.0
            return None

        def emit(value):
            emitted.append(value)
            if len(emitted) == 3:
                stop.set()

        with mock.patch.object(win, "_get_api", return_value=api), mock.patch.object(
            win.time, "monotonic", side_effect=lambda: clock[0]
        ), mock.patch.object(api, "wait", side_effect=wait):
            win.watch([_rule()], 300, stop, emit)
        self.assertEqual(emitted, [{"game"}] * 3)
        self.assertEqual(api.snapshots, 1)
        self.assertEqual(api.closed, [1020])
        self.assertEqual(api.opens, [(20, win._SYNCHRONIZE)])

    def test_last_exit_rescans_immediately_before_reporting_empty(self):
        api = _FakeAPI()
        stop = threading.Event()
        emitted = []
        samples = [[(20, "Game.exe")], [(21, "Child.exe")], []]
        api.snapshot = mock.Mock(side_effect=samples)
        api.wait = mock.Mock(return_value=0)

        def emit(value):
            emitted.append(value)
            if not value:
                stop.set()

        with mock.patch.object(win, "_get_api", return_value=api):
            win.watch([_rule(), _rule("child", "Child.exe")], 300, stop, emit)
        self.assertEqual(emitted, [{"game"}, {"child"}, set()])
        self.assertEqual(api.snapshot.call_count, 3)
        self.assertEqual(api.closed, [1020, 1021])

    def test_multiple_processes_remain_a_union_until_the_last_exit(self):
        api = _FakeAPI([(20, "Game.exe"), (21, "Other.exe")])
        stop = threading.Event()
        emitted = []
        waits = [0, None]

        def wait(_handles, timeout_ms):
            if timeout_ms == 0:
                return waits.pop(0) if waits else None
            return None

        def emit(value):
            emitted.append(value)
            if len(emitted) == 2:
                stop.set()

        with mock.patch.object(win, "_get_api", return_value=api), mock.patch.object(
            api, "wait", side_effect=wait
        ):
            win.watch([_rule(), _rule("other", "Other.exe")], 300, stop, emit)
        self.assertEqual(emitted, [{"game", "other"}, {"other"}])
        self.assertEqual(api.snapshots, 1)
        self.assertCountEqual(api.closed, [1020, 1021])

    def test_synchronize_denied_uses_cached_query_handle_at_low_frequency(self):
        api = _FakeAPI([(20, "Game.exe")])
        stop = threading.Event()
        emitted = []
        clock = [0.0]

        def open_process(pid, access):
            api.opens.append((pid, access))
            return None if access == win._SYNCHRONIZE else 2020

        def wait(seconds):
            clock[0] += seconds
            return False

        def emit(value):
            emitted.append(value)
            if len(emitted) == 6:
                stop.set()

        with mock.patch.object(win, "_get_api", return_value=api), mock.patch.object(
            api, "open_process", side_effect=open_process
        ), mock.patch.object(api, "exit_code", return_value=win._STILL_ACTIVE, create=True) as query, mock.patch.object(
            win.time, "monotonic", side_effect=lambda: clock[0]
        ), mock.patch.object(stop, "wait", side_effect=wait), mock.patch.object(
            api, "wait", side_effect=AssertionError("query-only handle cannot be waited on")
        ):
            win.watch([_rule()], 300, stop, emit)
        self.assertEqual(api.snapshots, 1)
        self.assertEqual(query.call_count, 2)
        self.assertEqual(api.closed, [2020])
        self.assertEqual(api.opens, [(20, win._SYNCHRONIZE), (20, win._PROCESS_QUERY_LIMITED_INFORMATION)])

    def test_wait_failure_never_reports_a_certain_empty(self):
        api = _FakeAPI([(20, "Game.exe")])
        stop = _Stop()
        emitted = []
        with mock.patch.object(win, "_get_api", return_value=api), mock.patch.object(
            api, "wait", side_effect=OSError("wait failed")
        ):
            win.watch([_rule()], 300, stop, emitted.append)
        self.assertEqual(emitted, [{"game"}, None])
        self.assertEqual(api.closed, [1020])
        self.assertEqual(stop.waits, [1.0])

    def test_emitter_failure_still_releases_active_handles(self):
        api = _FakeAPI([(20, "Game.exe"), (21, "Other.exe")])
        stop = threading.Event()
        emitted = []

        def emit(value):
            emitted.append(value)
            if len(emitted) > 1:
                raise RuntimeError("receiver gone")

        with mock.patch.object(win, "_get_api", return_value=api), mock.patch.object(
            api, "wait", side_effect=[0, None]
        ), self.assertRaisesRegex(RuntimeError, "receiver gone"):
            win.watch([_rule(), _rule("other", "Other.exe")], 300, stop, emit)
        self.assertCountEqual(api.closed, [1020, 1021])

    def test_stop_during_native_wait_is_bounded_and_does_not_leak(self):
        api = _FakeAPI([(20, "Game.exe")])
        stop = threading.Event()
        reached_wait = threading.Event()
        worker_errors = []

        def native_wait(_handles, timeout_ms):
            if timeout_ms:
                self.assertLessEqual(timeout_ms, 100)
                reached_wait.set()
                stop.wait(timeout_ms / 1000.0)
            return None

        def run():
            try:
                win.watch([_rule()], 300, stop, lambda _ids: None)
            except BaseException as error:
                worker_errors.append(error)

        with mock.patch.object(win, "_get_api", return_value=api), mock.patch.object(
            api, "wait", side_effect=native_wait
        ):
            worker = threading.Thread(target=run, daemon=True)
            worker.start()
            try:
                self.assertTrue(reached_wait.wait(1))
            finally:
                stop.set()
                worker.join(1)
        self.assertFalse(worker.is_alive())
        self.assertEqual(worker_errors, [])
        self.assertEqual(api.closed, [1020])

    def test_more_than_64_handles_are_batched_and_closed(self):
        api = _FakeAPI([(pid, "Game.exe") for pid in range(200, 330)])
        stop = threading.Event()
        batch_sizes = []

        def wait(handles, timeout_ms):
            batch_sizes.append(len(handles))
            if timeout_ms:
                stop.set()
            return None

        with mock.patch.object(win, "_get_api", return_value=api), mock.patch.object(
            api, "wait", side_effect=wait
        ):
            win.watch([_rule()], 300, stop, lambda _ids: None)
        self.assertEqual(batch_sizes[:3], [64, 64, 2])
        self.assertLessEqual(max(batch_sizes), 64)
        self.assertEqual(len(set(api.closed)), 130)


class DisplayModeTests(unittest.TestCase):
    def setUp(self):
        self.display = {"device_name": r"\\.\DISPLAY2", "device_id": r"\\?\DISPLAY#XMI27B3#target"}
        self.api = mock.Mock()
        self.api.read_mode.side_effect = self.read_mode
        self.api.change_mode.return_value = 0
        self.api_patch = mock.patch.object(win, "_get_api", return_value=self.api)
        self.display_patch = mock.patch.object(win._windows, "list_windows_displays", return_value=[self.display])
        self.api_patch.start()
        self.display_patch.start()
        self.addCleanup(self.api_patch.stop)
        self.addCleanup(self.display_patch.stop)

    @staticmethod
    def read_mode(_device, mode):
        mode.dmPelsWidth, mode.dmPelsHeight, mode.dmDisplayFrequency = 3840, 2160, 160
        return True

    def test_current_mode_reads_only_the_exact_unique_product(self):
        other = {"device_name": r"\\.\DISPLAY1", "device_id": r"\\?\DISPLAY#XMI3009#other"}
        with mock.patch.object(win._windows, "list_windows_displays", return_value=[other, self.display]):
            self.assertEqual(win.current_mode(), (3840, 2160, 160))
        self.assertEqual(self.api.read_mode.call_args.args[0], self.display["device_name"])
        self.api.change_mode.assert_not_called()

    def test_missing_or_ambiguous_target_does_not_touch_a_mode(self):
        for displays in ([], [{"device_name": "OTHER", "device_id": "OTHER"}], [self.display] * 2):
            with self.subTest(displays=displays), mock.patch.object(
                win._windows, "list_windows_displays", return_value=displays
            ):
                self.assertIsNone(win.current_mode())
                with self.assertRaises(RuntimeError):
                    win.fix_mode((1920, 1080, 320))
        self.api.read_mode.assert_not_called()
        self.api.change_mode.assert_not_called()

    def test_unreadable_or_unspecified_current_mode_is_unknown(self):
        self.api.read_mode.return_value = False
        self.api.read_mode.side_effect = None
        self.assertIsNone(win.current_mode())
        with self.assertRaises(RuntimeError):
            win.fix_mode((1920, 1080, 320))
        self.api.read_mode.side_effect = lambda _name, _mode: True
        self.assertIsNone(win.current_mode())
        self.api.change_mode.assert_not_called()

    def test_fix_tests_first_and_defaults_to_a_temporary_change(self):
        win.fix_mode((1920, 1080, 320))
        self.assertEqual([call.args[2] for call in self.api.change_mode.call_args_list], [win._CDS_TEST, 0])
        for call in self.api.change_mode.call_args_list:
            name, mode, _flags = call.args
            self.assertEqual(name, self.display["device_name"])
            self.assertEqual((mode.dmPelsWidth, mode.dmPelsHeight, mode.dmDisplayFrequency), (1920, 1080, 320))
            self.assertEqual(mode.dmSize, ctypes.sizeof(mode))
            self.assertEqual(mode.dmFields, win._DM_PELSWIDTH | win._DM_PELSHEIGHT | win._DM_DISPLAYFREQUENCY)

    def test_save_is_explicit_and_test_does_not_mutate_the_applied_mode(self):
        def change(_name, mode, flags):
            if flags == win._CDS_TEST:
                mode.dmPelsWidth = 1
            else:
                self.assertEqual(mode.dmPelsWidth, 1920)
            return 0

        self.api.change_mode.side_effect = change
        win.fix_mode((1920, 1080, 320), save=True)
        self.assertEqual(self.api.change_mode.call_args.args[2], win._CDS_UPDATEREGISTRY)

    def test_failed_test_never_applies_and_failed_apply_is_raised(self):
        self.api.change_mode.return_value = -2
        with self.assertRaisesRegex(RuntimeError, "CDS_TEST.*-2"):
            win.fix_mode((1920, 1080, 320))
        self.assertEqual(self.api.change_mode.call_count, 1)
        self.api.change_mode.reset_mock()
        self.api.change_mode.side_effect = [0, 1]
        with self.assertRaisesRegex(RuntimeError, "ChangeDisplaySettingsExW.*1"):
            win.fix_mode((1920, 1080, 320))

    def test_invalid_mode_is_rejected_before_native_calls(self):
        for mode in ((0, 1080, 320), (1920, 1080), (1920, 1080, True), (1920, 1080, 320.0),
                     (2 ** 32, 1080, 320), "1920,1080,320"):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                win.fix_mode(mode)
        self.api.read_mode.assert_not_called()
        self.api.change_mode.assert_not_called()


class NativeBoundaryTests(unittest.TestCase):
    def make_api(self):
        functions = {}

        class DLL:
            def __getattr__(self, name):
                return functions.setdefault(name, mock.Mock())

        with mock.patch.object(ctypes, "WinDLL", return_value=DLL(), create=True):
            return win._Win32API(), functions

    def test_native_signatures_keep_handles_and_callbacks_pointer_sized(self):
        _api, functions = self.make_api()
        for name in ("CreateToolhelp32Snapshot", "OpenProcess", "GetCurrentThread"):
            self.assertIs(functions[name].restype, win.wt.HANDLE)
        self.assertIs(functions["WaitForSingleObject"].argtypes[0], win.wt.HANDLE)
        self.assertIs(functions["ChangeDisplaySettingsExW"].argtypes[2], win.wt.HWND)
        self.assertEqual(functions["EnumWindows"].argtypes[0]._argtypes_, (win.wt.HWND, win.wt.LPARAM))

    def test_snapshot_closes_on_success_and_iteration_error(self):
        for error in (win._ERROR_NO_MORE_FILES, 5):
            with self.subTest(error=error):
                api, functions = self.make_api()
                functions["CreateToolhelp32Snapshot"].return_value = 1001

                def first(_snapshot, pointer):
                    entry = pointer._obj
                    entry.th32ProcessID = 20
                    entry.szExeFile = "Game.exe"
                    self.assertEqual(entry.dwSize, ctypes.sizeof(entry))
                    return True

                functions["Process32FirstW"].side_effect = first
                functions["Process32NextW"].return_value = False
                with mock.patch.object(win, "_last_error", return_value=error):
                    if error == win._ERROR_NO_MORE_FILES:
                        self.assertEqual(api.snapshot(), [(20, "Game.exe")])
                    else:
                        with self.assertRaises(OSError):
                            api.snapshot()
                functions["CloseHandle"].assert_called_once_with(1001)

    def test_image_query_closes_its_handle_even_when_access_query_fails(self):
        api, functions = self.make_api()
        functions["OpenProcess"].return_value = 1001
        functions["QueryFullProcessImageNameW"].return_value = False
        self.assertIsNone(api.image_path(20))
        functions["CloseHandle"].assert_called_once_with(1001)
        functions["OpenProcess"].assert_called_once_with(win._PROCESS_QUERY_LIMITED_INFORMATION, False, 20)

    def test_native_wait_decodes_indices_timeouts_and_failures(self):
        api, functions = self.make_api()
        functions["WaitForSingleObject"].return_value = win._WAIT_TIMEOUT
        self.assertIsNone(api.wait([1001], 100))
        functions["WaitForSingleObject"].assert_called_once_with(1001, 100)
        functions["WaitForMultipleObjects"].return_value = 1
        self.assertEqual(api.wait([1001, 1002], 100), 1)
        count, array, wait_all, timeout = functions["WaitForMultipleObjects"].call_args.args
        self.assertEqual((count, list(array), wait_all, timeout), (2, [1001, 1002], False, 100))
        functions["WaitForSingleObject"].return_value = 0xFFFFFFFF
        with self.assertRaises(OSError):
            api.wait([1001], 0)

    def test_invalid_snapshot_never_attempts_to_close_an_invalid_handle(self):
        api, functions = self.make_api()
        functions["CreateToolhelp32Snapshot"].return_value = win._INVALID_HANDLE_VALUE
        with self.assertRaises(OSError):
            api.snapshot()
        functions["CloseHandle"].assert_not_called()

    def test_visible_titles_are_deduplicated_by_pid(self):
        api, functions = self.make_api()
        functions["IsWindowVisible"].side_effect = lambda hwnd: hwnd != 3
        functions["GetWindowTextLengthW"].return_value = 4

        def get_pid(_hwnd, pointer):
            pointer._obj.value = 20
            return 1

        def get_title(_hwnd, buffer, _length):
            buffer.value = "Game"
            return 4

        def enum(callback, _parameter):
            for hwnd in (1, 2, 3):
                callback(hwnd, 0)
            return True

        functions["GetWindowThreadProcessId"].side_effect = get_pid
        functions["GetWindowTextW"].side_effect = get_title
        functions["EnumWindows"].side_effect = enum
        self.assertEqual(api.window_titles(), {20: "Game"})


if __name__ == "__main__":
    unittest.main()
