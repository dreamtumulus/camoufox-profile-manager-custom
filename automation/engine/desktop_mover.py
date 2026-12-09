"""把某个身份的 Camoufox 浏览器窗口移到指定的 Windows 虚拟桌面。

自动注册会批量弹窗口、抢焦点、盖在最前面，影响用户干别的。放弃无头是因为无头会改指纹，
所以窗口必须以有界面方式渲染。折中办法：启动后立刻把它移到另一个虚拟桌面（比如“桌面2”），
那里是正常显示状态（不是最小化/遮挡），Firefox 不会节流、CF 照常跑、指纹和手动打开完全一致，
只是不在用户当前桌面上出现。

Windows 没有“按序号把窗口移到第 N 个虚拟桌面”的公开 API，这里借 MScholtes 的 VirtualDesktop.exe
（tools/ 下，开源、自动识别系统 build）来做实际移动，本模块只负责可靠地找到“这个身份的那个窗口”。

认窗口为什么按 profile 路径而不是进程树：一开始按“本进程的后代进程”找窗口，但 Windows 的 PID
会复用——自动注册生灭大量进程时，某个 launch_identity 可能复用到别人祖先的旧 PID，进程树就会把
别的身份（甚至用户手动打开的窗口）错认成自己的后代、移错窗口（实测会把手动开的窗口拽去桌面2）。
改成读目标进程命令行里的 `-profile <本身份的唯一路径>` 来认，精确且完全不受 PID 复用影响。
"""

import ctypes
import os
import re
import subprocess
import time
from ctypes import wintypes
from pathlib import Path

VD_EXE = Path(__file__).resolve().parent / "tools" / "VirtualDesktop.exe"

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_u32 = ctypes.WinDLL("user32", use_last_error=True)
_ntdll = ctypes.WinDLL("ntdll")

GW_OWNER = 4
GA_ROOT = 2
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class PROCESS_BASIC_INFORMATION(ctypes.Structure):
    _fields_ = [("Reserved1", ctypes.c_void_p), ("PebBaseAddress", ctypes.c_void_p),
                ("Reserved2", ctypes.c_void_p * 2), ("UniqueProcessId", ctypes.c_void_p),
                ("Reserved3", ctypes.c_void_p)]


_k32.OpenProcess.restype = wintypes.HANDLE
_k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.ReadProcessMemory.restype = wintypes.BOOL
_k32.ReadProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                   ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
_ntdll.NtQueryInformationProcess.restype = wintypes.LONG
_ntdll.NtQueryInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                             wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)]
_u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]


def _read_mem(h, addr, size):
    buf = (ctypes.c_char * size)()
    n = ctypes.c_size_t(0)
    if not _k32.ReadProcessMemory(h, ctypes.c_void_p(addr), buf, size, ctypes.byref(n)):
        return None
    return buf.raw[:n.value]


def _cmdline(pid):
    """读目标进程的完整命令行（64 位，读 PEB）。读不到返回空串。"""
    h = _k32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
    if not h:
        return ""
    try:
        pbi = PROCESS_BASIC_INFORMATION()
        if _ntdll.NtQueryInformationProcess(h, 0, ctypes.byref(pbi), ctypes.sizeof(pbi), None) != 0:
            return ""
        if not pbi.PebBaseAddress:
            return ""
        # PEB(0x20)->ProcessParameters(0x70)->CommandLine(UNICODE_STRING: Length@0, Buffer@8)
        raw = _read_mem(h, pbi.PebBaseAddress + 0x20, 8)
        if not raw:
            return ""
        params = int.from_bytes(raw, "little")
        us = _read_mem(h, params + 0x70, 16)
        if not us:
            return ""
        length = int.from_bytes(us[0:2], "little")
        buffer = int.from_bytes(us[8:16], "little")
        if not length or not buffer:
            return ""
        data = _read_mem(h, buffer, length)
        return data.decode("utf-16-le", "ignore") if data else ""
    finally:
        _k32.CloseHandle(h)


def _browser_windows(profile):
    """可见顶层窗口里，属主进程命令行带 `profile` 路径的（就是这个身份的浏览器窗口），返回句柄。"""
    prof = os.path.normcase(os.path.abspath(profile))
    found = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _):
        if not _u32.IsWindowVisible(hwnd):
            return True
        if _u32.GetWindow(hwnd, GW_OWNER):              # 有属主的是子窗口/弹窗
            return True
        if _u32.GetAncestor(hwnd, GA_ROOT) != hwnd:     # 只要根窗口
            return True
        if _u32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
            return True
        r = RECT()
        if not _u32.GetWindowRect(hwnd, ctypes.byref(r)):
            return True
        if (r.right - r.left) < 120 or (r.bottom - r.top) < 120:
            return True
        pid = wintypes.DWORD()
        _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if prof in os.path.normcase(_cmdline(pid.value)):
            found.append(hwnd)
        return True

    _u32.EnumWindows(WNDENUMPROC(cb), 0)
    return found


def _move(hwnd, index, timeout=15):
    """index：桌面序号（0=桌面1），None = 用户当前所在的桌面"""
    target = "/GetCurrentDesktop" if index is None else f"/GetDesktop:{index}"
    subprocess.run(
        [str(VD_EXE), target, f"/MoveWindowHandle:{int(hwnd)}"],
        creationflags=0x08000000,  # CREATE_NO_WINDOW
        capture_output=True, timeout=timeout,
    )


def desktop_count():
    """当前 Windows 虚拟桌面数量；拿不到返回 0（面板用来显示/限制）。"""
    if not VD_EXE.exists():
        return 0
    try:
        out = subprocess.run([str(VD_EXE), "/Count"], creationflags=0x08000000,
                             capture_output=True, timeout=10, text=True)
        m = re.search(r"(\d+)", out.stdout or "")
        return int(m.group(1)) if m else 0
    except Exception:
        return 0


def move_browser_to_desktop(index, profile, log=print, timeout=20.0, stop_event=None):
    """等这个身份（按 profile 路径认）的浏览器窗口出现，把它的**所有**窗口移到虚拟桌面 index（0=桌面1，1=桌面2…）；
    index 为 None = 移到用户当前所在的桌面。

    会话恢复出的多个窗口不是同时冒出来的：第一次找到窗口后再多看 1.5 秒，把晚到的也一起移走
    （以前只移第一批，剩下的留在原桌面，下次恢复时窗口就分散在两个桌面上）。
    返回移动的窗口数。找不到工具或窗口不报错、不影响浏览器，只打一行日志。
    """
    if index is not None and index <= 0:
        return 0
    if not VD_EXE.exists():
        log(f"没找到 {VD_EXE.name}，跳过移动桌面")
        return 0
    where = "当前桌面" if index is None else f"桌面{index + 1}"
    deadline = time.monotonic() + timeout
    moved = set()
    settle = None   # 第一次找到窗口后，再看到这个时刻为止
    while time.monotonic() < (settle or deadline):
        if stop_event is not None and stop_event.is_set():
            return len(moved)
        for hwnd in _browser_windows(profile):
            if hwnd in moved:
                continue
            try:
                left = deadline - time.monotonic()
                if left <= 0 or (stop_event is not None and stop_event.is_set()):
                    return len(moved)
                _move(hwnd, index, timeout=min(15, left))
                moved.add(hwnd)
            except Exception as e:
                log(f"移动桌面失败（忽略）：{e}")
                return len(moved)
        if moved and settle is None:
            settle = min(deadline, time.monotonic() + 1.5)
        if stop_event is not None:
            stop_event.wait(0.2)
        else:
            time.sleep(0.2)
    if moved:
        log(f"{len(moved)} 个窗口已移到{where}")
    else:
        log(f"{timeout:.0f}s 内没等到浏览器窗口，没移动桌面")
    return len(moved)
