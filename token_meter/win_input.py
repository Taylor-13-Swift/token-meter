"""本机低级键鼠钩子。钩子里只分类，不保存普通按键的键值。"""

from __future__ import annotations

import ctypes
import queue
import threading
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104
WM_LBUTTONDOWN = 0x0201
WM_RBUTTONDOWN = 0x0204
WM_MBUTTONDOWN = 0x0207
WM_MOUSEWHEEL = 0x020A
WM_MOUSEHWHEEL = 0x020E
WM_QUIT = 0x0012
LLKHF_UP = 0x80
QUEUE_MAX = 8000

_MODIFIER_VK = {0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C}
_IGNORED_VK = {0x14, 0x90, 0x91}  # CapsLock, NumLock, ScrollLock

LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

user32.SetWindowsHookExW.argtypes = [
    ctypes.c_int,
    HOOKPROC,
    wintypes.HINSTANCE,
    wintypes.DWORD,
]
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
user32.CallNextHookEx.restype = LRESULT
user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
user32.UnhookWindowsHookEx.restype = wintypes.BOOL
user32.GetMessageW.argtypes = [
    ctypes.POINTER(wintypes.MSG),
    wintypes.HWND,
    wintypes.UINT,
    wintypes.UINT,
]
user32.GetMessageW.restype = ctypes.c_int
user32.PeekMessageW.argtypes = [
    ctypes.POINTER(wintypes.MSG),
    wintypes.HWND,
    wintypes.UINT,
    wintypes.UINT,
    wintypes.UINT,
]
user32.PeekMessageW.restype = wintypes.BOOL
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostThreadMessageW.restype = wintypes.BOOL


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt_x", ctypes.c_long),
        ("pt_y", ctypes.c_long),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


def assert_struct_layout() -> None:
    if ctypes.sizeof(ctypes.c_void_p) != 8:
        raise RuntimeError("只支持 64 位 Python")
    if ctypes.sizeof(KBDLLHOOKSTRUCT) != 24 or ctypes.sizeof(MSLLHOOKSTRUCT) != 32:
        raise RuntimeError(
            "键鼠结构体大小和 64 位 Windows 不一致，已拒绝安装钩子："
            f" key={ctypes.sizeof(KBDLLHOOKSTRUCT)} mouse={ctypes.sizeof(MSLLHOOKSTRUCT)}"
        )


def _vk_name(vk: int) -> str:
    if 0x30 <= vk <= 0x39:
        return chr(vk)
    if 0x41 <= vk <= 0x5A:
        return chr(vk)
    if 0x70 <= vk <= 0x7B:
        return f"F{vk - 0x6F}"
    named = {
        0x08: "Backspace",
        0x09: "Tab",
        0x0D: "Enter",
        0x1B: "Esc",
        0x20: "Space",
        0x21: "PageUp",
        0x22: "PageDown",
        0x23: "End",
        0x24: "Home",
        0x25: "Left",
        0x26: "Up",
        0x27: "Right",
        0x28: "Down",
        0x2D: "Insert",
        0x2E: "Delete",
    }
    return named.get(vk, f"VK{vk}")


def _modifiers_down() -> tuple[bool, bool, bool]:
    def down(vk: int) -> bool:
        return bool(user32.GetAsyncKeyState(vk) & 0x8000)

    ctrl = down(0x11) or down(0xA2) or down(0xA3)
    alt = down(0x12) or down(0xA4) or down(0xA5)
    win = down(0x5B) or down(0x5C)
    return ctrl, alt, win


def classify_key(vk: int) -> tuple[str, str] | None:
    """返回 ('char','') 或 ('hotkey', 名称)。普通字符不把键值带出钩子。"""
    if vk in _MODIFIER_VK or vk in _IGNORED_VK:
        return None
    ctrl, alt, win = _modifiers_down()
    if ctrl or alt or win:
        parts = []
        if ctrl:
            parts.append("Ctrl")
        if alt:
            parts.append("Alt")
        if win:
            parts.append("Win")
        parts.append(_vk_name(vk))
        return ("hotkey", "+".join(parts))
    return ("char", "")


class WinListener:
    def __init__(self, events: queue.Queue):
        assert_struct_layout()
        self.events = events
        self.dropped = 0
        self._kb_hook = None
        self._mouse_hook = None
        self._kb_cb = HOOKPROC(self._on_key)
        self._mouse_cb = HOOKPROC(self._on_mouse)
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._ready = threading.Event()
        self._error = ""

    def start(self) -> None:
        if self._thread is not None:
            return
        self._ready.clear()
        self._error = ""
        self._thread = threading.Thread(target=self._loop, name="token-meter-hook", daemon=False)
        self._thread.start()
        if not self._ready.wait(timeout=3):
            raise RuntimeError("键鼠钩子线程没有在 3 秒内就绪")
        if self._error:
            raise RuntimeError(self._error)

    def stop(self) -> None:
        thread = self._thread
        if thread is None:
            return
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        thread.join(timeout=2)
        self._thread = None

    def _push(self, item: tuple) -> None:
        try:
            self.events.put_nowait(item)
        except queue.Full:
            self.dropped += 1

    def _on_key(self, n_code, w_param, l_param):
        try:
            if n_code >= 0 and w_param in (WM_KEYDOWN, WM_SYSKEYDOWN):
                info = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if (info.flags & LLKHF_UP) == 0:
                    classified = classify_key(int(info.vkCode))
                    if classified is not None:
                        kind, name = classified
                        stamp = time.monotonic()
                        if kind == "char":
                            self._push(("char", stamp))
                        else:
                            self._push(("hotkey", name, stamp))
        except Exception:
            pass
        return user32.CallNextHookEx(None, n_code, w_param, l_param)

    def _on_mouse(self, n_code, w_param, l_param):
        try:
            if n_code >= 0 and w_param in (
                WM_LBUTTONDOWN,
                WM_RBUTTONDOWN,
                WM_MBUTTONDOWN,
                WM_MOUSEWHEEL,
                WM_MOUSEHWHEEL,
            ):
                info = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                stamp = time.monotonic()
                if w_param == WM_LBUTTONDOWN:
                    self._push(("click", "left", stamp))
                elif w_param == WM_RBUTTONDOWN:
                    self._push(("click", "right", stamp))
                elif w_param == WM_MBUTTONDOWN:
                    self._push(("click", "middle", stamp))
                else:
                    delta = ctypes.c_short((int(info.mouseData) >> 16) & 0xFFFF).value
                    if w_param == WM_MOUSEWHEEL:
                        self._push(("scroll", "up" if delta > 0 else "down", stamp))
                    elif delta != 0:
                        self._push(("scroll", "right" if delta > 0 else "left", stamp))
        except Exception:
            pass
        return user32.CallNextHookEx(None, n_code, w_param, l_param)

    def _loop(self) -> None:
        self._thread_id = kernel32.GetCurrentThreadId()
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
        self._kb_hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kb_cb, None, 0)
        self._mouse_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._mouse_cb, None, 0)
        if not self._kb_hook or not self._mouse_hook:
            err = kernel32.GetLastError()
            self._error = f"安装键鼠钩子失败，Windows 错误码 {err}"
            self._unhook()
            self._ready.set()
            return
        self._ready.set()
        while True:
            status = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if status == 0 or status == -1:
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        self._unhook()

    def _unhook(self) -> None:
        if self._kb_hook:
            user32.UnhookWindowsHookEx(self._kb_hook)
            self._kb_hook = None
        if self._mouse_hook:
            user32.UnhookWindowsHookEx(self._mouse_hook)
            self._mouse_hook = None


def check_hooks() -> str:
    events: queue.Queue = queue.Queue(maxsize=16)
    listener = WinListener(events)
    listener.start()
    listener.stop()
    return "ok"


_PID_CACHE: dict[int, str] = {}


def foreground_window() -> tuple[str, str]:
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return "unknown", ""
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(max(length, 0) + 1)
    user32.GetWindowTextW(hwnd, buf, len(buf))
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return _process_name(int(pid.value)), buf.value


def _process_name(pid: int) -> str:
    if pid <= 0:
        return "unknown"
    cached = _PID_CACHE.get(pid)
    if cached:
        return cached
    access = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION
    handle = kernel32.OpenProcess(access, False, pid)
    if not handle:
        return "unknown"
    try:
        size = wintypes.DWORD(260)
        buf = ctypes.create_unicode_buffer(260)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return "unknown"
        name = buf.value.replace("\\", "/").rsplit("/", 1)[-1] or "unknown"
    finally:
        kernel32.CloseHandle(handle)
    if len(_PID_CACHE) > 128:
        _PID_CACHE.clear()
    _PID_CACHE[pid] = name
    return name


kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
kernel32.GetCurrentThreadId.restype = wintypes.DWORD
