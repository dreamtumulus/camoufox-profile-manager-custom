"""守住浏览器窗口的位置和最大化状态，免得网页从窗口几何里看出破绽。

11-22 实测（新身份 1536x864、缩放 1.25，本机 4K 150%）：
- 网页读到的 screen.*、screenX/screenY 固定是指纹值；outerWidth/innerWidth、mozInnerScreenX/Y、
  鼠标事件的 screenX/screenY 是真实值。
- 拖动窗口：screenX 还是 0，mozInnerScreenX 和鼠标 screenX 却跟着真实位置走，对不上；
  拖到右边去，鼠标 screenX 还会超出指纹屏幕宽度。
- 点最大化（或双击标题栏）：Windows 按本机 4K 铺满，网页看到窗口 3090x1688，比指纹屏幕 1536x864 还大。
- 改大小：outer/inner 一起变，窗口比屏幕小是正常的，不处理。

所以（用户 11-22 选定）窗口锁死，只能最小化和关闭：
- 去掉系统窗口的"可改大小边框"和"可最大化"属性（拉边框、双击标题栏、拖到屏幕顶部、Win+↑ 都靠它们）；
  Firefox 自己画的最大化按钮和可拖动的标题栏由 launch_identity 写的 userChrome.css 隐藏/禁掉。
下面的纠正留着兜底（Alt+空格菜单、Win+Shift+方向键这类漏网的）：
- 窗口被最大化：马上还原，再挪回原位。
- 窗口被挪走：等用户松开鼠标、窗口停稳后挪回原位，大小不动（拖左/上边框改大小也会挪位置，同样挪回）。
- "原位"= 每个窗口第一次看到时（Camoufox 已经按指纹摆好）的位置。最小化不管。
只调 Windows 窗口 API，不碰 Playwright，跑在自己的后台线程里。
"""

import ctypes
import os
import threading
import time
from ctypes import wintypes

from desktop_mover import _cmdline

_u32 = ctypes.WinDLL("user32", use_last_error=True)
_u32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
_u32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
_u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_u32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]

GW_OWNER = 4
GA_ROOT = 2
GWL_EXSTYLE = -20
GWL_STYLE = -16
WS_EX_TOOLWINDOW = 0x00000080
WS_THICKFRAME, WS_MAXIMIZEBOX = 0x00040000, 0x00010000
SWP_NOMOVE, SWP_FRAMECHANGED = 0x0002, 0x0020
_u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
_u32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
_u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
_u32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
SW_RESTORE = 9
SWP_NOSIZE, SWP_NOZORDER, SWP_NOACTIVATE = 0x0001, 0x0004, 0x0010
VK_LBUTTON, VK_RBUTTON = 0x01, 0x02
POLL = 0.5


def _rect(hwnd):
    r = wintypes.RECT()
    if not _u32.GetWindowRect(hwnd, ctypes.byref(r)):
        return None
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def _lock(hwnd):
    """去掉可改大小边框和可最大化属性；Firefox 改回来（比如切全屏再退出）的话下一轮再去掉。返回这次有没有改"""
    style = _u32.GetWindowLongPtrW(hwnd, GWL_STYLE)
    if not style & (WS_THICKFRAME | WS_MAXIMIZEBOX):
        return False
    _u32.SetWindowLongPtrW(hwnd, GWL_STYLE, style & ~(WS_THICKFRAME | WS_MAXIMIZEBOX))
    _u32.SetWindowPos(hwnd, None, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED)
    return True


def _mouse_down():
    return bool((_u32.GetAsyncKeyState(VK_LBUTTON) | _u32.GetAsyncKeyState(VK_RBUTTON)) & 0x8000)


class _Finder:
    """找这个身份（按 profile 路径认，原因见 desktop_mover）的顶层窗口。进程是不是本身份的结果按 PID 缓存，
    不用每 0.5 秒把所有窗口的进程命令行都读一遍；缓存 60 秒清一次，防 PID 复用"""

    def __init__(self, profile):
        self.prof = os.path.normcase(os.path.abspath(profile))
        self.cache, self.cache_at = {}, time.monotonic()

    def windows(self):
        if time.monotonic() - self.cache_at > 60:
            self.cache, self.cache_at = {}, time.monotonic()
        found = []
        proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def cb(hwnd, _):
            if not _u32.IsWindowVisible(hwnd) or _u32.GetWindow(hwnd, GW_OWNER):
                return True
            if _u32.GetAncestor(hwnd, GA_ROOT) != hwnd or _u32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
                return True
            cls = ctypes.create_unicode_buffer(64)
            _u32.GetClassNameW(hwnd, cls, 64)
            if cls.value != "MozillaWindowClass":
                return True
            pid = wintypes.DWORD()
            _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            mine = self.cache.get(pid.value)
            if mine is None:
                mine = self.cache[pid.value] = self.prof in os.path.normcase(_cmdline(pid.value))
            if mine:
                found.append(hwnd)
            return True

        _u32.EnumWindows(proc(cb), 0)
        return found


def guard_windows(profile, stop_event: threading.Event, log=print):
    """一直守到 stop_event 置位（浏览器关掉时）"""
    # 本线程按物理像素取/设窗口坐标，不受进程 DPI 感知设置影响
    _u32.SetThreadDpiAwarenessContext(-4)
    finder = _Finder(profile)
    home = {}   # hwnd -> (x, y)
    last = {}   # hwnd -> 上一轮的 rect，用来判断窗口停稳了没有
    told = set()
    while not stop_event.wait(POLL):
        try:
            hwnds = finder.windows()
        except Exception as e:
            log(f"守窗口：找窗口出错（忽略）：{type(e).__name__}")
            continue
        for hwnd in list(home):
            if hwnd not in hwnds and not _u32.IsWindow(hwnd):
                home.pop(hwnd, None)
                last.pop(hwnd, None)
        for hwnd in hwnds:
            try:
                if _u32.IsIconic(hwnd):
                    continue
                if _lock(hwnd) and "lock" not in told:
                    told.add("lock")
                    log("窗口已锁定：不能改大小、不能最大化、不能拖动，只能最小化和关闭")
                if _u32.IsZoomed(hwnd):
                    if _mouse_down():
                        continue   # 可能正按着标题栏往下拖出最大化，松开再说
                    _u32.ShowWindow(hwnd, SW_RESTORE)
                    if hwnd in home:
                        x, y = home[hwnd]
                        _u32.SetWindowPos(hwnd, None, x, y, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
                    if "zoom" not in told:
                        told.add("zoom")
                        log("窗口被最大化了，已还原（最大化会让网页看到比指纹屏幕还大的窗口）")
                    last[hwnd] = _rect(hwnd)
                    continue
                r = _rect(hwnd)
                if not r:
                    continue
                if hwnd not in home:
                    home[hwnd] = r[:2]
                    last[hwnd] = r
                    continue
                stable, last[hwnd] = last.get(hwnd) == r, r
                if r[:2] == home[hwnd] or not stable or _mouse_down():
                    continue
                x, y = home[hwnd]
                _u32.SetWindowPos(hwnd, None, x, y, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
                last[hwnd] = _rect(hwnd)
                if "move" not in told:
                    told.add("move")
                    log("窗口被挪动了，已挪回原位（挪动后网页能从鼠标坐标看出真实位置，和指纹对不上）")
            except Exception as e:
                log(f"守窗口出错（忽略）：{type(e).__name__}: {e}")
