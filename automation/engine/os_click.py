"""系统级的鼠标点击：给浏览器窗口发 Windows 的鼠标消息，和真实鼠标点下去走的是同一条路。

为什么需要（2026-11-30）：Cloudflare「Verify you are human」的勾选框在跨域 iframe 里。脚本通过自动化通道发的
鼠标 / 键盘事件送不进去（位置点对了也毫无反应），除非启动时关掉 COOP——用户明确不关（"我鼠标能正常点击"）。
真实鼠标之所以能点，是因为它从操作系统进来、由浏览器自己分发到那个 iframe。这里就从操作系统这一层发：

    os_click.click(ctx, x, y)     x, y 是页面里的坐标（CSS 像素，和 bounding_box / getBoundingClientRect 同一套）

做法：找到这个身份的浏览器窗口（按 profile 路径认，同 window_guard），把页面坐标换成窗口客户区的物理像素，
PostMessage 发 WM_MOUSEMOVE（几步，像鼠标移过去）→ WM_LBUTTONDOWN → WM_LBUTTONUP。
不动用户真实的鼠标指针，窗口不在最前面、被别的窗口挡着也能点；窗口最小化时点不了（会先还原）。

坐标换算：页面坐标 + mozInnerScreenX/Y = 屏幕上的 CSS 像素位置（这两个值是真实的，见 window_guard 开头的实测），
乘以缩放得物理像素，再减掉窗口客户区左上角的屏幕位置。缩放用 窗口物理宽度 ÷ outerWidth 算，
不信 devicePixelRatio（那是指纹里的值，老身份没设过）。
"""

import ctypes
import random
import time
from ctypes import wintypes

from identity_store import profile_dir
from window_guard import _Finder

_u32 = ctypes.WinDLL("user32", use_last_error=True)
_u32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
_u32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
_u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_u32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
_u32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]

WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0200, 0x0201, 0x0202
MK_LBUTTON = 0x0001
SW_RESTORE = 9

GEOMETRY_JS = """() => ({ix: window.mozInnerScreenX, iy: window.mozInnerScreenY, ow: window.outerWidth, oh: window.outerHeight,
                         iw: window.innerWidth, ih: window.innerHeight, dpr: window.devicePixelRatio})"""


class OsClickError(RuntimeError):
    pass


def _lparam(x: int, y: int) -> int:
    return (int(y) & 0xFFFF) << 16 | (int(x) & 0xFFFF)


def _window(name: str):
    windows = _Finder(str(profile_dir(name))).windows()
    if not windows:
        raise OsClickError("没找到这个身份的浏览器窗口")
    return windows[0]


def locate(ctx, x: float, y: float) -> dict:
    """页面坐标 → 窗口客户区的物理像素。返回 {hwnd, cx, cy, scale, …}；换算不出来抛 OsClickError"""
    _u32.SetThreadDpiAwarenessContext(-4)        # 本线程按物理像素取窗口坐标
    hwnd = _window(ctx.name)
    if _u32.IsIconic(hwnd):
        _u32.ShowWindow(hwnd, SW_RESTORE)        # 最小化的窗口收不到鼠标消息，先还原
        time.sleep(0.6)
    geo = ctx.page.evaluate(GEOMETRY_JS)
    rect, client, origin = wintypes.RECT(), wintypes.RECT(), wintypes.POINT(0, 0)
    if not (_u32.GetWindowRect(hwnd, ctypes.byref(rect)) and _u32.GetClientRect(hwnd, ctypes.byref(client))
            and _u32.ClientToScreen(hwnd, ctypes.byref(origin))):
        raise OsClickError("取不到窗口位置")
    width = rect.right - rect.left
    if not geo.get("ow") or width <= 0:
        raise OsClickError(f"窗口尺寸不对：{geo} / {width}")
    # 缩放：窗口物理宽度 ÷ 网页看到的窗口宽度；和 devicePixelRatio 差不多就用后者（更准，没有边框误差）
    scale = width / geo["ow"]
    dpr = geo.get("dpr") or 0
    if dpr and abs(scale - dpr) / dpr < 0.06:
        scale = dpr
    sx, sy = (geo["ix"] + x) * scale, (geo["iy"] + y) * scale     # 屏幕上的物理像素
    cx, cy = round(sx - origin.x), round(sy - origin.y)           # 窗口客户区里的物理像素
    if not (0 <= cx < client.right and 0 <= cy < client.bottom):
        raise OsClickError(f"算出来的点 ({cx},{cy}) 不在窗口里（客户区 {client.right}x{client.bottom}，缩放 {scale:.2f}，{geo}）")
    return {"hwnd": hwnd, "cx": cx, "cy": cy, "scale": round(scale, 3), "client": (client.right, client.bottom),
            "origin": (origin.x, origin.y), "geo": geo}


def click(ctx, x: float, y: float) -> dict:
    """在页面坐标 (x, y) 上像真实鼠标一样点一下。返回换算信息（记日志用）"""
    where = locate(ctx, x, y)
    hwnd, cx, cy = where["hwnd"], where["cx"], where["cy"]
    # 从旁边移过来：几步 WM_MOUSEMOVE，最后停在目标点
    start_x, start_y = cx + random.randint(60, 160), cy + random.randint(40, 110)
    steps = random.randint(7, 12)
    for i in range(1, steps + 1):
        t = i / steps
        ease = t * t * (3 - 2 * t)                               # 两头慢、中间快
        px = round(start_x + (cx - start_x) * ease + (random.uniform(-2, 2) if i < steps else 0))
        py = round(start_y + (cy - start_y) * ease + (random.uniform(-2, 2) if i < steps else 0))
        _u32.PostMessageW(hwnd, WM_MOUSEMOVE, 0, _lparam(px, py))
        ctx.sleep(0.012, 0.03)
    ctx.sleep(0.15, 0.4)
    _u32.PostMessageW(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, _lparam(cx, cy))
    ctx.sleep(0.06, 0.13)
    _u32.PostMessageW(hwnd, WM_LBUTTONUP, 0, _lparam(cx, cy))
    return where
