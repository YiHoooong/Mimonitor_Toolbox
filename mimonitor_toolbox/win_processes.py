"""Small, Qt-free Win32 boundary for program observation and display modes.

``watch`` runs synchronously in its caller's worker thread.  It reports a set of
matching rule IDs, an empty set for a certain miss, or ``None`` for an unknown
sample.  Once a process is found, only its cached handles are observed; another
system-wide snapshot is not taken until those processes have gone away.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import ntpath
import os
import sys
import time
import uuid
from dataclasses import dataclass

from . import windows as _windows


__all__ = ["list_programs", "find_exe_location", "watch", "current_mode", "fix_mode"]


_TH32CS_SNAPPROCESS = 0x00000002
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SYNCHRONIZE = 0x00100000
_STILL_ACTIVE = 259
_ERROR_NO_MORE_FILES = 18
_WAIT_OBJECT_0 = 0
_WAIT_TIMEOUT = 258
_MAXIMUM_WAIT_OBJECTS = 64
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_THREAD_PRIORITY_BELOW_NORMAL = -1
_STOP_WAIT_SECONDS = 0.1
_QUERY_INTERVAL_SECONDS = 1.0
_RETRY_DELAYS = (1.0, 2.0, 5.0, 15.0, 30.0)
_CDS_UPDATEREGISTRY = 0x00000001
_CDS_TEST = 0x00000002
_DM_PELSWIDTH = 0x00080000
_DM_PELSHEIGHT = 0x00100000
_DM_DISPLAYFREQUENCY = 0x00400000
_DISP_CHANGE_SUCCESSFUL = 0
_WNDENUMPROC = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(
    wt.BOOL, wt.HWND, wt.LPARAM
)


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", wt.LONG),
        ("dwFlags", wt.DWORD),
        ("szExeFile", wt.WCHAR * 260),
    ]


def _last_error():
    return getattr(ctypes, "get_last_error", lambda: 0)()


def _win_error(operation):
    return OSError(_last_error(), f"{operation} failed")


class _Win32API:
    """Declare every signature, notably pointer-sized process/window handles."""

    def __init__(self):
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        dword_out = ctypes.POINTER(wt.DWORD)
        mode_ptr = ctypes.POINTER(_windows._DEVMODEW)
        self._bind(self.kernel32, "CreateToolhelp32Snapshot", [wt.DWORD, wt.DWORD], wt.HANDLE)
        for name in ("Process32FirstW", "Process32NextW"):
            self._bind(self.kernel32, name, [wt.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)], wt.BOOL)
        self._bind(self.kernel32, "GetCurrentProcessId", [], wt.DWORD)
        self._bind(self.kernel32, "ProcessIdToSessionId", [wt.DWORD, dword_out], wt.BOOL)
        self._bind(self.kernel32, "OpenProcess", [wt.DWORD, wt.BOOL, wt.DWORD], wt.HANDLE)
        self._bind(self.kernel32, "QueryFullProcessImageNameW",
                   [wt.HANDLE, wt.DWORD, wt.LPWSTR, dword_out], wt.BOOL)
        self._bind(self.kernel32, "CloseHandle", [wt.HANDLE], wt.BOOL)
        self._bind(self.kernel32, "GetExitCodeProcess", [wt.HANDLE, dword_out], wt.BOOL)
        self._bind(self.kernel32, "WaitForSingleObject", [wt.HANDLE, wt.DWORD], wt.DWORD)
        self._bind(self.kernel32, "WaitForMultipleObjects",
                   [wt.DWORD, ctypes.POINTER(wt.HANDLE), wt.BOOL, wt.DWORD], wt.DWORD)
        self._bind(self.kernel32, "GetCurrentThread", [], wt.HANDLE)
        self._bind(self.kernel32, "SetThreadPriority", [wt.HANDLE, ctypes.c_int], wt.BOOL)
        self._bind(self.user32, "EnumWindows", [_WNDENUMPROC, wt.LPARAM], wt.BOOL)
        self._bind(self.user32, "IsWindowVisible", [wt.HWND], wt.BOOL)
        self._bind(self.user32, "GetWindowTextLengthW", [wt.HWND], ctypes.c_int)
        self._bind(self.user32, "GetWindowTextW", [wt.HWND, wt.LPWSTR, ctypes.c_int], ctypes.c_int)
        self._bind(self.user32, "GetWindowThreadProcessId", [wt.HWND, dword_out], wt.DWORD)
        self._bind(self.user32, "EnumDisplaySettingsExW",
                   [wt.LPCWSTR, wt.DWORD, mode_ptr, wt.DWORD], wt.BOOL)
        self._bind(self.user32, "ChangeDisplaySettingsExW",
                   [wt.LPCWSTR, mode_ptr, wt.HWND, wt.DWORD, ctypes.c_void_p], wt.LONG)

    @staticmethod
    def _bind(dll, name, arguments, result):
        function = getattr(dll, name)
        function.argtypes = arguments
        function.restype = result

    def current_pid(self):
        return self.kernel32.GetCurrentProcessId()

    def session_id(self, pid):
        session = wt.DWORD()
        if not self.kernel32.ProcessIdToSessionId(pid, ctypes.byref(session)):
            raise _win_error("ProcessIdToSessionId")
        return session.value

    def snapshot(self):
        snapshot = self.kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        if snapshot in (None, 0, _INVALID_HANDLE_VALUE):
            raise _win_error("CreateToolhelp32Snapshot")
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(entry)
            present = self.kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
            processes = []
            while present:
                if entry.th32ProcessID and entry.szExeFile:
                    processes.append((entry.th32ProcessID, entry.szExeFile))
                present = self.kernel32.Process32NextW(snapshot, ctypes.byref(entry))
            if _last_error() != _ERROR_NO_MORE_FILES:
                raise _win_error("Process32FirstW/Process32NextW")
            # 某些环境中的 Toolhelp 快照会漏掉有窗口的游戏。只补缺失的
            # 窗口所属进程，不根据窗口标题猜测文件名。
            return _include_window_processes(self, processes)
        finally:
            self.close(snapshot)

    def open_process(self, pid, access):
        return self.kernel32.OpenProcess(access, False, pid)

    def close(self, handle):
        self.kernel32.CloseHandle(handle)

    def image_path(self, pid):
        handle = self.open_process(pid, _PROCESS_QUERY_LIMITED_INFORMATION)
        if not handle:
            return None
        try:
            buffer = ctypes.create_unicode_buffer(32768)
            size = wt.DWORD(len(buffer))
            if not self.kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                return None
            return buffer.value or None
        finally:
            self.close(handle)

    def window_pids(self):
        owners = set()

        @_WNDENUMPROC
        def collect(hwnd, _parameter):
            pid = wt.DWORD()
            if self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) and pid.value:
                owners.add(pid.value)
            return True

        if not self.user32.EnumWindows(collect, 0):
            raise _win_error('EnumWindows')
        return owners

    def window_titles(self):
        titles = {}

        @_WNDENUMPROC
        def collect(hwnd, _parameter):
            if self.user32.IsWindowVisible(hwnd):
                length = self.user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    buffer = ctypes.create_unicode_buffer(min(length + 1, 32768))
                    pid = wt.DWORD()
                    self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    if self.user32.GetWindowTextW(hwnd, buffer, len(buffer)) > 0:
                        values = titles.setdefault(pid.value, [])
                        if buffer.value not in values:
                            values.append(buffer.value)
            return True

        if not self.user32.EnumWindows(collect, 0):
            raise _win_error("EnumWindows")
        return {pid: " · ".join(values) for pid, values in titles.items()}

    def lower_thread_priority(self):
        self.kernel32.SetThreadPriority(self.kernel32.GetCurrentThread(), _THREAD_PRIORITY_BELOW_NORMAL)

    def wait(self, handles, timeout_ms):
        if len(handles) == 1:
            result = self.kernel32.WaitForSingleObject(handles[0], timeout_ms)
        else:
            array = (wt.HANDLE * len(handles))(*handles)
            result = self.kernel32.WaitForMultipleObjects(len(handles), array, False, timeout_ms)
        if _WAIT_OBJECT_0 <= result < _WAIT_OBJECT_0 + len(handles):
            return result - _WAIT_OBJECT_0
        if result == _WAIT_TIMEOUT:
            return None
        raise _win_error("WaitForSingleObject/WaitForMultipleObjects")

    def exit_code(self, handle):
        code = wt.DWORD()
        if not self.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            raise _win_error("GetExitCodeProcess")
        return code.value

    def read_mode(self, device_name, mode):
        return bool(self.user32.EnumDisplaySettingsExW(
            device_name, _windows.ENUM_CURRENT_SETTINGS, ctypes.byref(mode), 0
        ))

    def change_mode(self, device_name, mode, flags):
        return self.user32.ChangeDisplaySettingsExW(device_name, ctypes.byref(mode), None, flags, None)


def _include_window_processes(api, processes):
    missing = api.window_pids().difference(pid for pid, _ in processes)
    for pid in missing:
        try:
            path = api.image_path(pid)
        except OSError:
            continue
        if path:
            processes.append((pid, ntpath.basename(path)))
    return processes


_native = None


def _get_api():
    global _native
    if sys.platform != "win32":
        return None
    if _native is None:
        try:
            _native = _Win32API()
        except (AttributeError, OSError):
            return None
    return _native


def list_programs() -> list[dict]:
    """List this session's processes; inaccessible paths/titles remain empty."""
    api = _get_api()
    if api is None:
        return []
    try:
        session = api.session_id(api.current_pid())
        processes = api.snapshot()
    except OSError:
        return []
    try:
        titles = api.window_titles()
    except OSError:
        titles = {}
    result = []
    for pid, exe in processes:
        try:
            if api.session_id(pid) != session:
                continue
        except OSError:
            continue
        try:
            path = api.image_path(pid) or ""
        except OSError:
            path = ""
        result.append({"pid": pid, "exe": exe, "path": path, "title": titles.get(pid, "")})
    return sorted(result, key=lambda item: (item["exe"].casefold(), item["pid"]))


def find_process_path(exe_name: str) -> str:
    """Return the full path of a currently running process with this file name."""
    name = str(exe_name or "").strip().casefold()
    if not name:
        return ""
    try:
        for item in list_programs():
            if item.get("exe", "").casefold() == name and item.get("path"):
                return item["path"]
    except OSError:
        return ""
    return ""


class _ComGuid(ctypes.Structure):
    _fields_ = [("d1", ctypes.c_uint32), ("d2", ctypes.c_uint16), ("d3", ctypes.c_uint16), ("d4", ctypes.c_ubyte * 8)]

    def __init__(self, text):
        raw = uuid.UUID(text).bytes_le
        d1 = ctypes.c_uint32.from_buffer_copy(raw[:4]).value
        d2 = ctypes.c_uint16.from_buffer_copy(raw[4:6]).value
        d3 = ctypes.c_uint16.from_buffer_copy(raw[6:8]).value
        super().__init__(d1, d2, d3, (ctypes.c_ubyte * 8)(*raw[8:]))


def _com_vcall(obj, index, restype, *argtypes):
    vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtable[index])


def _read_lnk_details(paths):
    """Read (target, working_dir) via Shell IShellLinkW; no third-party COM module."""
    if sys.platform != "win32" or not paths:
        return []
    # Qt 通常已初始化 STA。用 WinDLL 直接检查 HRESULT，避免 OleDLL 在
    # 已有其他线程模式时抛异常。只对本函数成功初始化的调用配对释放。
    ole = ctypes.WinDLL('ole32')
    ole.CoUninitialize.restype = None
    init = ole.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    if init not in (0, 1, -2147417850):  # RPC_E_CHANGED_MODE 复用现有模式
        return []
    out = []
    try:
        for link in paths:
            p = ctypes.c_void_p()
            pp = ctypes.c_void_p()
            try:
                hr = ole.CoCreateInstance(ctypes.byref(_ComGuid("00021401-0000-0000-C000-000000000046")), None, 1,
                                          ctypes.byref(_ComGuid("000214F9-0000-0000-C000-000000000046")),
                                          ctypes.byref(p))
                if hr != 0 or not p:
                    continue
                hr = _com_vcall(p, 0, ctypes.c_long, ctypes.POINTER(_ComGuid), ctypes.POINTER(ctypes.c_void_p))(
                    p, ctypes.byref(_ComGuid("0000010B-0000-0000-C000-000000000046")), ctypes.byref(pp))
                if hr != 0 or not pp:
                    continue
                if _com_vcall(pp, 5, ctypes.c_long, ctypes.c_wchar_p, wt.DWORD)(pp, str(link), 0) != 0:
                    continue
                buf = ctypes.create_unicode_buffer(1024)
                if _com_vcall(p, 3, ctypes.c_long, ctypes.c_wchar_p, ctypes.c_int, ctypes.c_void_p, wt.DWORD)(
                        p, buf, 1024, None, 4) != 0:
                    buf.value = ""
                work = ctypes.create_unicode_buffer(1024)
                if _com_vcall(p, 8, ctypes.c_long, ctypes.c_wchar_p, ctypes.c_int)(p, work, 1024) != 0:
                    work.value = ""
                out.append((buf.value, work.value))
            except (OSError, ctypes.ArgumentError):
                continue
            finally:
                for obj in (pp, p):
                    if obj and obj.value:
                        try:
                            _com_vcall(obj, 2, ctypes.c_ulong)(obj)
                        except Exception:
                            pass
    finally:
        if init in (0, 1):
            ole.CoUninitialize()
    return out


def _search_exe_tree(root, exe_name, max_depth=3, budget=160):
    found = []
    name = exe_name.casefold()
    queue = [(root, 0)]
    visited = 0
    while queue and visited < budget:
        current, depth = queue.pop(0)
        visited += 1
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            if entry.name.casefold() == name:
                try:
                    if entry.is_file(follow_symlinks=False):
                        found.append(entry.path)
                except OSError:
                    pass
        if depth < max_depth:
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False) and entry.name.lower() not in (
                            "locales", "node_modules", ".git", "temp", "tmp", "redist", "redists"):
                        queue.append((entry.path, depth + 1))
                except OSError:
                    pass
    found.sort(key=lambda p: (p[len(root):].count(os.sep), len(p)))
    return found


def _shell_dirs(ids):
    dirs = []
    if sys.platform == "win32":
        try:
            for csidl in ids:
                buf = ctypes.create_unicode_buffer(260)
                if ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buf) == 0 and buf.value:
                    dirs.append(buf.value)
        except (OSError, AttributeError):
            pass
    return dirs


def _known_shell_dirs():
    dirs = _shell_dirs((0x02, 0x17, 0x10, 0x19))
    for path in (r"C:\ProgramData\Microsoft\Windows\Start Menu\Programs",):
        if path not in dirs:
            dirs.append(path)
    return [d for d in dirs if os.path.isdir(d)]


def _lnk_files(dirs, limit=800):
    result = []
    for root in dirs:
        queue = [(root, 0)]
        while queue and len(result) < limit:
            current, depth = queue.pop(0)
            try:
                entries = list(os.scandir(current))
            except OSError:
                continue
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False) and depth < 3 and entry.name.lower() not in (
                            "locales", "node_modules", ".git"):
                        queue.append((entry.path, depth + 1))
                    elif entry.name.lower().endswith(".lnk"):
                        result.append(entry.path)
                        if len(result) >= limit:
                            break
                except OSError:
                    pass
    return result


def _registry_exe_candidates(exe_name):
    direct, folders = [], []
    if sys.platform != "win32":
        return direct, folders
    try:
        import winreg
    except ImportError:
        return direct, folders
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                key = winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths" + "\\" + exe_name,
                                     0, winreg.KEY_READ | view)
                try:
                    value = winreg.QueryValueEx(key, "")[0]
                    if isinstance(value, str) and value:
                        direct.append(value.strip('"'))
                finally:
                    winreg.CloseKey(key)
            except OSError:
                pass
            try:
                uninstall = winreg.OpenKey(
                    hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", 0, winreg.KEY_READ | view)
            except OSError:
                continue
            try:
                index = 0
                while index < 600:
                    try:
                        subname = winreg.EnumKey(uninstall, index)
                    except OSError:
                        break
                    index += 1
                    try:
                        sub = winreg.OpenKey(uninstall, subname)
                        try:
                            for field in ("InstallLocation", "DisplayIcon"):
                                try:
                                    val = winreg.QueryValueEx(sub, field)[0]
                                except OSError:
                                    continue
                                if not isinstance(val, str) or not val:
                                    continue
                                val = val.strip('"').split(",")[0]
                                if os.path.isdir(val):
                                    folders.append(val)
                                elif val.lower().endswith(".exe"):
                                    folders.append(os.path.dirname(val))
                        finally:
                            winreg.CloseKey(sub)
                    except OSError:
                        pass
            finally:
                winreg.CloseKey(uninstall)
    return direct, folders


_EXE_LOC_CACHE = {}


def find_exe_location(exe_name: str, force: bool = False) -> str:
    """Best-effort full path for an exe by name, cached briefly for UI responsiveness."""
    name = os.path.basename(str(exe_name or "").strip())
    if not name or not name.lower().endswith(".exe"):
        return ""
    key = name.casefold()
    cached = _EXE_LOC_CACHE.get(key)
    if not force and cached and cached[1] > time.monotonic():
        return cached[0]
    found = find_process_path(name)
    direct, folders = _registry_exe_candidates(name)
    if not found:
        for path in direct:
            if ntpath.basename(path).casefold() == key and os.path.isfile(path):
                found = path
                break
    search_roots = list(folders)
    if not found:
        links = _read_lnk_details(_lnk_files(_known_shell_dirs(), limit=400))
        for target, work in links:
            if target and ntpath.basename(target).casefold() == key and os.path.isfile(target):
                found = target
                break
            for folder in (os.path.dirname(target) if target else "", work):
                if folder:
                    search_roots.append(folder)
    if not found:
        stem = ntpath.splitext(name)[0].casefold()
        roots = list(dict.fromkeys(search_roots))
        # 先看路径名里带游戏名的目录，避免逐个触碰无关或断开的网络盘。
        for folder in [p for p in roots if stem and stem in p.casefold()]:
            hits = _search_exe_tree(folder, name, max_depth=3, budget=80)
            if hits:
                found = hits[0]
                break
        if not found:
            for folder in roots[:120]:
                direct_hit = os.path.join(folder, name)
                if os.path.isfile(direct_hit):
                    found = direct_hit
                    break
    _EXE_LOC_CACHE[key] = (found, time.monotonic() + (300 if found else 10))
    return found


def _normalise_rules(rules):
    result = []
    for rule in rules:
        rule_id = str(rule.get("id", "")).strip()
        exe = ntpath.basename(str(rule.get("exe", "")).strip()).casefold()
        if rule_id and exe:
            path = str(rule.get("path") or "").strip()
            result.append((rule_id, exe, ntpath.normcase(ntpath.normpath(path)) if path else "",
                           bool(rule.get("allow_name_fallback", True))))
    return result


def _sample(api, rules):
    session = api.session_id(api.current_pid())
    processes = api.snapshot()
    by_name = {}
    for rule in rules:
        by_name.setdefault(rule[1], []).append(rule)
    matches = {}
    unknown = False
    for pid, exe in processes:
        candidates = by_name.get(exe.casefold(), ())
        if not candidates:
            continue
        try:
            if api.session_id(pid) != session:
                continue
        except OSError:
            unknown = True
            continue
        path = None
        if any(rule[2] for rule in candidates):
            try:
                path = api.image_path(pid)
            except OSError:
                pass
            if path:
                path = ntpath.normcase(ntpath.normpath(path))
        for rule_id, _exe, expected_path, fallback in candidates:
            if not expected_path or path == expected_path or (not path and fallback):
                matches.setdefault(pid, set()).add(rule_id)
            elif not path:
                unknown = True
    return matches, unknown


@dataclass
class _ProcessHandle:
    handle: int
    rule_ids: set[str]
    synchronize: bool


def _open_handles(api, matches):
    handles = []
    try:
        for pid, rule_ids in matches.items():
            handle = api.open_process(pid, _SYNCHRONIZE)
            synchronize = bool(handle)
            if not handle:
                handle = api.open_process(pid, _PROCESS_QUERY_LIMITED_INFORMATION)
            if handle:
                handles.append(_ProcessHandle(handle, rule_ids, synchronize))
        return handles
    except BaseException:
        for process in handles:
            api.close(process.handle)
        raise


def _rule_ids(handles):
    return set().union(*(process.rule_ids for process in handles))


def _wait_for_processes(api, handles, stop, emit, interval):
    """Return false for wait failures, true for exit/stop; always close handles."""
    next_emit = time.monotonic() + interval
    next_query = 0.0
    failed = False
    changed = False

    def remove(process):
        handles.remove(process)
        api.close(process.handle)

    try:
        while handles and not stop.is_set():
            now = time.monotonic()
            if now >= next_query:
                for process in list(handles):
                    if process.synchronize:
                        continue
                    try:
                        exited = api.exit_code(process.handle) != _STILL_ACTIVE
                    except OSError:
                        exited = True
                        failed = True
                    if exited:
                        remove(process)
                        changed = True
                next_query = now + _QUERY_INTERVAL_SECONDS
            synchronous = [process for process in handles if process.synchronize]
            for offset in range(0, len(synchronous), _MAXIMUM_WAIT_OBJECTS):
                group = synchronous[offset:offset + _MAXIMUM_WAIT_OBJECTS]
                while group and not stop.is_set():
                    try:
                        signalled = api.wait([process.handle for process in group], 0)
                    except OSError:
                        for process in group:
                            remove(process)
                        failed = changed = True
                        break
                    if signalled is None:
                        break
                    remove(group.pop(signalled))
                    changed = True
            if not handles or stop.is_set():
                break
            if changed or now >= next_emit:
                emit(_rule_ids(handles))
                next_emit = now + interval
                changed = False
                if stop.is_set():
                    break
            delay = min(_STOP_WAIT_SECONDS, max(0.001, next_emit - time.monotonic()))
            synchronous = [process for process in handles if process.synchronize]
            if synchronous:
                group = synchronous[:_MAXIMUM_WAIT_OBJECTS]
                try:
                    # The next zero-time probe removes signalled processes.
                    api.wait([process.handle for process in group], max(1, int(delay * 1000)))
                except OSError:
                    for process in group:
                        remove(process)
                    failed = changed = True
            else:
                stop.wait(delay)
        return not failed
    finally:
        for process in handles:
            api.close(process.handle)
        handles.clear()


def watch(rules, poll_ms, stop, emit):
    """Observe until ``stop`` is set, without starting or owning a thread.

    Idle polling is bounded to 150..1000 ms (default 300 ms).  Active processes
    produce cached-handle heartbeats at the same interval, not new snapshots.
    A handle wait is sliced to at most 100 ms so a threading.Event can stop it.
    If neither SYNCHRONIZE nor query access is available, report UNKNOWN and
    retry with a stop-aware backoff rather than spinning or claiming EMPTY.
    """
    rules = _normalise_rules(rules)
    try:
        interval = min(1000, max(150, int(poll_ms))) / 1000.0
    except (TypeError, ValueError, OverflowError):
        interval = 0.3
    api = _get_api()
    if api is not None and not stop.is_set():
        try:
            api.lower_thread_priority()
        except OSError:
            pass
    retries = 0

    def backoff():
        nonlocal retries
        delay = _RETRY_DELAYS[min(retries, len(_RETRY_DELAYS) - 1)]
        retries += 1
        return stop.wait(delay)

    while not stop.is_set():
        if not rules:
            emit(set())
            stop.wait(interval)
            continue
        try:
            if api is None:
                raise OSError("Win32 process observation is unavailable")
            matches, unknown = _sample(api, rules)
        except OSError:
            emit(None)
            if backoff():
                break
            continue
        if stop.is_set():
            break
        emit(set().union(*matches.values()) if matches else None if unknown else set())
        if stop.is_set():
            break
        if not matches:
            retries = 0
            stop.wait(interval)
            continue
        try:
            handles = _open_handles(api, matches)
        except OSError:
            handles = []
        if not handles:
            emit(None)
            if backoff():
                break
            continue
        retries = 0
        if not _wait_for_processes(api, handles, stop, emit, interval):
            if not stop.is_set():
                emit(None)
                if backoff():
                    break
        # No EMPTY here: rescan immediately, including a newly started child.


def _target_display():
    matches = [display for display in _windows.list_windows_displays()
               if _windows.display_product_code(display.get("device_id", "")).upper() == "XMI27B3"]
    return matches[0]["device_name"] if len(matches) == 1 else None


def _read_mode(api, device_name):
    mode = _windows._DEVMODEW()
    mode.dmSize = ctypes.sizeof(mode)
    return mode if api.read_mode(device_name, mode) else None


def current_mode() -> tuple[int, int, int] | None:
    """Read only the unique XMI27B3 display, never another/ambiguous monitor."""
    api = _get_api()
    if api is None:
        return None
    try:
        device_name = _target_display()
        mode = _read_mode(api, device_name) if device_name else None
        if mode is not None and mode.dmPelsWidth > 0 and mode.dmPelsHeight > 0 and mode.dmDisplayFrequency > 1:
            return mode.dmPelsWidth, mode.dmPelsHeight, mode.dmDisplayFrequency
    except OSError:
        pass
    return None


def fix_mode(mode, save=False) -> None:
    """Explicitly test then set a unique target's mode; raise on any failure.

    The default is temporary (flags=0).  Only ``save=True`` requests a registry
    update.  This function is intentionally never called by the observer.
    """
    if not isinstance(mode, (tuple, list)) or len(mode) != 3 or any(
        isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= 0xFFFFFFFF
        for value in mode
    ):
        raise ValueError("mode must contain positive integer width, height and Hz")
    api = _get_api()
    if api is None:
        raise RuntimeError("Windows display-mode APIs are unavailable")
    device_name = _target_display()
    if device_name is None:
        raise RuntimeError("Exactly one XMI27B3 display is required")
    requested = _read_mode(api, device_name)
    if requested is None:
        raise RuntimeError("Could not read the XMI27B3 display mode")
    requested.dmPelsWidth, requested.dmPelsHeight, requested.dmDisplayFrequency = mode
    requested.dmFields = _DM_PELSWIDTH | _DM_PELSHEIGHT | _DM_DISPLAYFREQUENCY
    test_mode = _windows._DEVMODEW.from_buffer_copy(requested)
    result = api.change_mode(device_name, test_mode, _CDS_TEST)
    if result != _DISP_CHANGE_SUCCESSFUL:
        raise RuntimeError(f"CDS_TEST failed ({result})")
    result = api.change_mode(device_name, requested, _CDS_UPDATEREGISTRY if save else 0)
    if result != _DISP_CHANGE_SUCCESSFUL:
        raise RuntimeError(f"ChangeDisplaySettingsExW failed ({result})")
