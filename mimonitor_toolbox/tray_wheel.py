"""系统托盘图标上的鼠标滚轮监听（Windows）。

用 WH_MOUSE_LL 低级鼠标钩子接住滚轮事件，仅当光标落在托盘图标矩形内时消费该事件并
回报滚轮格数。钩子回调运行在安装线程（Qt 主线程）的消息循环里，因此安装/卸载必须在
主线程进行，且回调要尽快返回。

注意坐标系：托盘图标矩形（QSystemTrayIcon.geometry）和 QCursor.pos() 都是 Qt 逻辑坐标
（受系统缩放影响），而 MSLLHOOKSTRUCT.pt 是物理像素；所以生产代码要通过 point_provider
传入 QCursor.pos()，不能直接拿事件里的物理坐标去和 Qt 矩形做比较。
"""

import ctypes

WHEEL_DELTA = 120
WH_MOUSE_LL = 14
WM_MOUSEWHEEL = 0x020A
HC_ACTION = 0

_WPARAM = ctypes.c_size_t
_LPARAM = ctypes.c_ssize_t
_LRESULT = ctypes.c_ssize_t
_WINFUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
_HOOKPROC = _WINFUNCTYPE(_LRESULT, ctypes.c_int, _WPARAM, _LPARAM)


class _POINT(ctypes.Structure):
    # 固定 32 位，避免在非 Windows 平台测试时 wintypes.LONG 变成 8 字节。
    _fields_ = [("x", ctypes.c_int32), ("y", ctypes.c_int32)]


class _MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", _POINT),
        ("mouseData", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


def split_wheel_steps(remainder, delta, wheel_delta=WHEEL_DELTA):
    """把本格滚轮增量并入未满一格的余量，返回 (完整格数, 新余量)。

    高精度滚轮/触控板一次只给几个单位的增量，累加到 WHEEL_DELTA 才调一次亮度；
    多个标准刻度（如 240）则一次调多格。向下取整方向与 delta 一致。
    """
    total = int(remainder) + int(delta)
    steps = abs(total) // wheel_delta
    if total < 0:
        steps = -steps
    return steps, total - steps * wheel_delta


def _load_user32():
    loader = getattr(ctypes, "WinDLL", None)
    if loader is None:
        return None
    try:
        user32 = loader("user32", use_last_error=True)
        user32.SetWindowsHookExW.argtypes = (ctypes.c_int, _HOOKPROC, ctypes.c_void_p, ctypes.c_uint32)
        user32.SetWindowsHookExW.restype = ctypes.c_void_p
        user32.CallNextHookEx.argtypes = (ctypes.c_void_p, ctypes.c_int, _WPARAM, _LPARAM)
        user32.CallNextHookEx.restype = _LRESULT
        user32.UnhookWindowsHookEx.argtypes = (ctypes.c_void_p,)
        user32.UnhookWindowsHookEx.restype = ctypes.c_int
        return user32
    except Exception:
        return None


class TrayWheelHook:
    """WH_MOUSE_LL 滚轮钩子：光标在托盘图标上时拦截滚轮并回调 on_wheel(格数)。

    rect_provider 返回 Qt 逻辑坐标里的图标矩形；point_provider 可选，返回同一坐标系里的
    当前光标位置。不传 point_provider 时退回到钩子事件的物理坐标，只适合无缩放或测试。
    """

    def __init__(self, rect_provider, on_wheel, user32=None, point_provider=None):
        self._rect_provider = rect_provider
        self._point_provider = point_provider
        self._on_wheel = on_wheel
        self._user32 = user32
        self._hook = None
        self._callback = None
        self._remainder = 0

    @property
    def installed(self):
        return bool(self._hook)

    def install(self):
        if self._hook:
            return True
        user32 = self._user32 if self._user32 is not None else _load_user32()
        if user32 is None:
            return False
        try:
            callback = _HOOKPROC(self._handle_mouse_hook)
            hook = user32.SetWindowsHookExW(WH_MOUSE_LL, callback, None, 0)
        except Exception:
            return False
        if not hook:
            return False
        self._user32 = user32
        self._callback = callback
        self._hook = hook
        self._remainder = 0
        return True

    def uninstall(self):
        hook = self._hook
        self._hook = None
        self._callback = None
        self._remainder = 0
        if hook and self._user32 is not None:
            self._user32.UnhookWindowsHookEx(hook)

    def _handle_mouse_hook(self, n_code, w_param, l_param):
        if n_code < 0 or w_param != WM_MOUSEWHEEL:
            return self._call_next(n_code, w_param, l_param)
        try:
            if not l_param:
                return self._call_next(n_code, w_param, l_param)
            event = _MSLLHOOKSTRUCT.from_address(l_param)
            delta = ctypes.c_short((int(event.mouseData) >> 16) & 0xFFFF).value
            if self._point_provider is None:
                x, y = event.pt.x, event.pt.y
            else:
                point = self._point_provider()
                x, y = point.x(), point.y()
            rect = self._rect_provider()
            if rect is None or not rect.contains(x, y):
                self._remainder = 0
                return self._call_next(n_code, w_param, l_param)
            steps, self._remainder = split_wheel_steps(self._remainder, delta)
            if steps:
                self._on_wheel(steps)
            return 1
        except Exception:
            # 钩子里的异常绝不能向外冒，否则系统输入会被卡住；放行更安全。
            self._remainder = 0
            return self._call_next(n_code, w_param, l_param)

    def _call_next(self, n_code, w_param, l_param):
        if self._user32 is None:
            return 0
        try:
            return int(self._user32.CallNextHookEx(self._hook, n_code, w_param, l_param))
        except Exception:
            return 0
