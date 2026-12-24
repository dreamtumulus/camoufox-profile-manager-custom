"""启动单个身份的浏览器，关掉浏览器窗口后退出。面板会以子进程方式调用它。

用法：uv run launch_identity.py <名称>
"""

import json
import os
import platform
import random
import shutil
import sys
import threading
import time
import warnings
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

import camoufox.utils as camoufox_utils
from camoufox.addons import DefaultAddons
from camoufox.fingerprints import handle_window_size
from camoufox.host_rendering import host_gpu as probe_host_gpu
from camoufox.humanize import myuri, raw
from camoufox.sync_api import Camoufox

from desktop_mover import move_browser_to_desktop
from window_guard import guard_windows
from firefox_session import restored_tab_count
from identity_store import (
    OS,
    browser_proxy,
    identity_color,
    is_running,
    load_account,
    load_fingerprint,
    load_meta,
    mask_proxy,
    profile_dir,
    set_identity_salt,
    set_locale,
    set_window_size,
)
from network import locale_preferences, lookup_exit, main_locale
from relay import hold, relay_proxy, relay_summaries, release
from task_runner import TaskRunner, fail_queued_task, has_queued_job
from task_runner import TaskCancelled, task_cancelled, task_stage

# 传入的指纹就是 Camoufox 自己的生成器产出后存下来的，固定它是为了每次打开都是同一台机器
warnings.filterwarnings("ignore", message="Passing your own fingerprint")

GPU_CACHE = Path(__file__).resolve().parent / "host_gpu.json"
GPU_PROBE_TIMEOUT = 120.0   # 显卡探测最多等这么久（Camoufox 自己是 30 秒，新电脑第一次不够，见 cached_host_gpu）
# 浏览器窗口尺寸。传了 fingerprint 时 Camoufox 不理会 window 参数，所以启动时直接改指纹副本；fingerprint.json 不改。
# 11-22 起新身份的屏幕和窗口按"真实 Windows 电脑"来：第一次打开时从下面的"显示器 + 缩放"组合里按占比随机挑一个，
# 屏幕 = 物理分辨率 / 缩放（网页像素），可用区域 = 屏幕减 48 的 Win11 任务栏，像素比 = 缩放，窗口最大化 = 可用区域、位置 (0,0)。
#   - 像素比要同时写进指纹（window.devicePixelRatio）和 Firefox 的 layout.css.devPixelsPerPx，浏览器才按它渲染，
#     屏幕/窗口/像素比三者对得上。Camoufox 只在像素比 != 1 时才设这个 pref，等于 1 时不设，本机 150% 缩放就漏给网页
#     （11-22 实测网页拿到 1.5），所以这里每次都显式写，1 也写。
#   - 只挑物理尺寸放得进本机显示器的组合（本机 4K 3840x2160，下表全部放得下）。
#   - 真最大化时网页看到窗口 = 可用区域 + 16、位置 (-8,-8)，但 Camoufox 启动时会夹成 = 可用区域、(0,0)
#     （clamp_window_dimensions/position），这里直接按夹完的算；内窗口按原指纹的工具栏高度推。
#   - 权重：StatCounter 2026-10 全球桌面分辨率（它统计的就是网页像素的 screen 尺寸）：1920x1080 27.82%、
#     1536x864 9.13%、1366x768 7.48%、1280x720 4.44%、2560x1440 3.79%（2K 100% 和 4K 150% 两种显示器都报这个，按 2:1 分）。
#     2048x1152 不在前几名，给个小权重。2K 150%（1706.67x960）不收：小数网页像素，Firefox 报出来的值没实测过。
#     1080p 150%（1280x720）不收：Camoufox 的 raise_screen_to_modern_floor 会把屏幕抬到 1366x768，窗口还是 1280x672，
#     屏幕和窗口对不上（11-22 实测）。
# 第一次打开时把挑中的结果记进 identity.json 的 window_size，之后照着用，不随本机显示器变化：
#   {"mode": "display", "screen": [宽, 高], "dpr": 像素比, "size": [窗口宽, 窗口高]}
# 以前打开过的身份（已固定指纹盐、没有 window_size）一直是 1280x720，照旧并补记 [1280, 720]，不改老号，也不设像素比
# （老号网页一直看到的是本机的 1.5，改了等于换显示器）。window_size 是 [宽, 高] 的照旧用 Camoufox 的 handle_window_size，
# 它不是幂等的（screenX 会累加），每次启动只能调一次。11-22 当天中间版本记的 "maximized" / {"mode": "maximized"} 照旧最大化。
LEGACY_WINDOW_SIZE = (1280, 720)
WIN_TASKBAR = 48
DEFAULT_CHROME_HEIGHT = 85   # 最大化 Firefox 的标签栏 + 工具栏高度（网页像素），原指纹里推不出来时用
# (物理宽, 物理高, 缩放, 权重)
DISPLAY_MODES = (
    (1920, 1080, 1.0, 27.8),    # 1080p 100% -> 1920x1080
    (1920, 1080, 1.25, 9.1),    # 1080p 125% -> 1536x864
    (1366, 768, 1.0, 7.5),      # 768p 100%  -> 1366x768
    (2560, 1440, 1.0, 2.5),     # 2K 100%    -> 2560x1440
    (3840, 2160, 1.5, 1.3),     # 4K 150%    -> 2560x1440（本机）
    (2560, 1440, 1.25, 0.8),    # 2K 125%    -> 2048x1152
)


def host_display() -> Optional[dict]:
    """本机主显示器：物理像素尺寸、物理可用区域、缩放比例；取不到返回 None"""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        import ctypes.wintypes as wt
        user32 = ctypes.windll.user32
        user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.MonitorFromPoint.restype = ctypes.c_void_p
        user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]

        # 临时按"每显示器 DPI 感知"取物理像素，不管本进程别处有没有设过 DPI 感知
        old = user32.SetThreadDpiAwarenessContext(-4)
        try:
            mon = user32.MonitorFromPoint(wt.POINT(0, 0), 1)   # 主显示器（窗口开在 0,0）
            info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
            if not user32.GetMonitorInfoW(mon, ctypes.byref(info)):
                return None
            dx, dy = wt.UINT(), wt.UINT()
            if ctypes.windll.shcore.GetDpiForMonitor(ctypes.c_void_p(mon), 0, ctypes.byref(dx), ctypes.byref(dy)) != 0:
                return None
        finally:
            if old:
                user32.SetThreadDpiAwarenessContext(old)
        m, w = info.rcMonitor, info.rcWork
        return {"size": (m.right - m.left, m.bottom - m.top), "work": (w.right - w.left, w.bottom - w.top),
                "scale": dx.value / 96}
    except Exception as e:
        print(f"取本机显示器信息失败：{e}", flush=True)
        return None


def pick_display(host: Optional[dict]) -> tuple:
    """挑一个物理尺寸放得进本机的 (网页像素屏幕宽, 高, 像素比)；本机信息取不到就全表里挑。

    12-09 中间有一版改成「直接用本机的物理分辨率」：本机是 5120x1440 的带鱼屏，结果每个身份的窗口都是
    5120x1392、锁死在 (0,0) 盖住整个桌面，网页拿到的也是极少见的 5120x1440 屏幕；同一天弹选图题并没有因此变少
    （15:43 那次照样弹）。当天登录、SSO 的失败实际是代理中转的并发上限造成的（见 socks_bridge），和屏幕无关。
    所以改回按表挑：表里都是常见显示器，窗口最宽 2560，付款页这些步骤一直是在这些尺寸下跑通的。"""
    modes = list(DISPLAY_MODES)
    if host:
        hw, hh = host["work"]
        modes = [m for m in DISPLAY_MODES if m[0] <= host["size"][0] and m[1] <= host["size"][1]
                 and m[0] <= hw and (m[1] - WIN_TASKBAR * m[2]) <= hh]
        if not modes:   # 本机显示器比表里的都小：就用本机自己的
            pw, ph = host["size"]
            modes = [(pw, ph, host["scale"], 1)]
    pw, ph, dpr, _ = random.SystemRandom().choices(modes, weights=[m[3] for m in modes])[0]
    return round(pw / dpr), round(ph / dpr), dpr


def known_screen(screen) -> bool:
    """这块屏幕（网页像素）是不是表里的常见显示器"""
    try:
        return tuple(int(v) for v in screen) in {(round(m[0] / m[2]), round(m[1] / m[2])) for m in DISPLAY_MODES}
    except (TypeError, ValueError):
        return False


def chrome_height(window: dict, screen: dict) -> int:
    """原指纹里最大化 Firefox 的标签栏 + 工具栏高度（去掉伸出屏幕的边框）"""
    outer, inner = window.get("outerHeight"), window.get("innerHeight")
    ah = screen.get("availHeight") or screen.get("height")
    if outer and inner and ah:
        h = outer - inner - max(0, outer - ah)
        if 60 <= h <= 140:
            return h
    return DEFAULT_CHROME_HEIGHT


def apply_display(fingerprint: dict, sw: int, sh: int, dpr: float) -> tuple:
    """把指纹副本改成这块屏幕 + 最大化窗口，返回外窗口 (宽, 高)"""
    screen = fingerprint.setdefault("screen", {})
    window = fingerprint.setdefault("window", {})
    chrome = chrome_height(window, screen)
    aw, ah = sw, sh - WIN_TASKBAR
    screen.update(width=sw, height=sh, availWidth=aw, availHeight=ah, availLeft=0, availTop=0)
    window.update(outerWidth=aw, outerHeight=ah, innerWidth=aw, innerHeight=max(1, ah - chrome),
                  screenX=0, screenY=0, devicePixelRatio=dpr)
    return aw, ah


def maximize_window(fingerprint: dict, cap: Optional[tuple] = None) -> Optional[tuple]:
    """（11-22 中间版本记的 "maximized"）按指纹原有屏幕最大化，不超过 cap"""
    screen = fingerprint.setdefault("screen", {})
    window = fingerprint.setdefault("window", {})
    sw, sh = screen.get("width"), screen.get("height")
    if not (sw and sh):
        return None
    aw = min(screen.get("availWidth") or sw, sw)
    ah = orig_ah = min(screen.get("availHeight") or sh, sh)
    if aw >= sw and ah >= sh:
        ah = sh - WIN_TASKBAR
        screen["availHeight"] = ah
        screen.setdefault("availTop", 0)
    size = []
    for i, (axis, avail, orig) in enumerate((("Width", aw, aw), ("Height", ah, orig_ah))):
        target = min(avail, cap[i]) if cap and cap[i] else avail
        outer, inner = window.get(f"outer{axis}"), window.get(f"inner{axis}")
        if inner and outer:
            border = max(0, outer - orig)
            chrome = max(0, outer - inner - border)
            if target < avail:
                chrome += border
            window[f"inner{axis}"] = max(1, target - chrome)
        window[f"outer{axis}"] = target
        size.append(target)
    window["screenX"] = 0
    window["screenY"] = 0
    return tuple(size)


def apply_window_size(name: str, meta: dict, fingerprint: dict) -> Optional[float]:
    """按身份记下的窗口改指纹副本；返回要强制的像素比（老身份返回 None，不设）"""
    saved = meta.get("window_size")
    if isinstance(saved, list) and len(saved) == 2 and all(isinstance(v, int) and v > 0 for v in saved):
        handle_window_size(fingerprint, *saved)
        return None
    if isinstance(saved, dict) and saved.get("mode") == "display":
        (sw, sh), dpr = saved["screen"], float(saved["dpr"])
        if not known_screen((sw, sh)):
            # 12-09 那一版记下的本机带鱼屏（比如 5120x1440）：换成表里放得进本机的常见显示器，只换这一次。
            # 本机比表里的都小时 pick_display 还是给本机自己的尺寸，那种不动
            nw, nh, ndpr = pick_display(host_display())
            if (nw, nh) != (sw, sh):
                size = apply_display(fingerprint, nw, nh, ndpr)
                set_window_size(name, {"mode": "display", "screen": [nw, nh], "dpr": ndpr, "size": list(size)})
                print(f"屏幕从 {sw}x{sh} 改成常见显示器 {nw}x{nh} 缩放 {ndpr:g}，窗口最大化 {size[0]}x{size[1]}"
                      f"（原来记的是本机的带鱼屏，窗口会盖住整个桌面）", flush=True)
                return ndpr
        apply_display(fingerprint, sw, sh, dpr)
        return dpr
    if isinstance(saved, dict) and saved.get("mode") == "maximized":
        if maximize_window(fingerprint, tuple(saved.get("size") or ()) or None):
            return None
    if saved == "maximized" and maximize_window(fingerprint):
        return None
    if saved is None and not isinstance(meta.get("identity_salt"), int):
        sw, sh, dpr = pick_display(host_display())
        size = apply_display(fingerprint, sw, sh, dpr)
        set_window_size(name, {"mode": "display", "screen": [sw, sh], "dpr": dpr, "size": list(size)})
        print(f"已固定屏幕：{sw}x{sh} 缩放 {dpr:g}，窗口最大化 {size[0]}x{size[1]}", flush=True)
        return dpr
    handle_window_size(fingerprint, *LEGACY_WINDOW_SIZE)
    if saved is None:
        set_window_size(name, list(LEGACY_WINDOW_SIZE))
        print(f"已固定窗口尺寸：{LEGACY_WINDOW_SIZE[0]}x{LEGACY_WINDOW_SIZE[1]}", flush=True)
    return None


# canvas 用 Firefox 自己的按站点随机化：同一网站同一会话内不变，不同网站之间不同，每次启动重新生成。
# 和 camoufox-profile-manager 默认（未开 stable_canvas）相同。11-15 实测 Firefox 158 默认就是这个行为，
# 这里显式写上，免得以后浏览器默认值变了
CANVAS_PREFS = {
    "privacy.fingerprintingProtection": True,
    "privacy.fingerprintingProtection.overrides": (
        "-AllTargets,+EfficientCanvasRandomization,+ScreenAvailToResolution,+MaxTouchPointsCollapse"
    ),
    # 支付页的 Stripe.js 需要 m.stripe.network / r.stripe.com；Firefox 的
    # 跟踪保护/指纹保护 URL 分类器会把它们拦掉（NS_ERROR_FINGERPRINTING_URI / NS_ERROR_ABORT）。
    "privacy.trackingprotection.enabled": False,
    "privacy.trackingprotection.pbmode.enabled": False,
    "privacy.trackingprotection.fingerprinting.enabled": False,
    "privacy.trackingprotection.cryptomining.enabled": False,
    "privacy.trackingprotection.socialtracking.enabled": False,
    "privacy.trackingprotection.emailtracking.enabled": False,
    "privacy.trackingprotection.emailtracking.pbmode.enabled": False,
}
# 带着任务启动、又有会话要恢复时，启动期间不放行这些域名（claude.ai 前端 JS，约 6MB）。
# Playwright 要等恢复的页面加载完（readyState=complete）才返回，10-29 实测期间经代理下了 6.2MB，
# 代理慢时任务一直"等待浏览器执行"几分钟、甚至撞 180 秒启动超时。脚本只用页面的 HTML，不需要这些 JS。
HOLD_ON_TASK_LAUNCH = ("assets-proxy.anthropic.com",)
# 启动偶发卡死：Camoufox 恢复会话时某个窗口没初始化完，Playwright 一直等不到（stderr 里有
# "juggler/TargetRegistry.js: Error: gBrowser never populated"），等满超时才报错。10-29 统计 799 次启动有 9 次，
# 9 次全是这个；卡住的再等也不会好，杀掉重启就行。带任务启动（拦了 assets-proxy）正常 3 秒内返回，
# 60 秒没返回就当卡住、最多试 3 次；手动打开的页面要完整加载，代理慢时实测要 126 秒，所以保持 180 秒、只重启 1 次。
# 关掉 COOP（跨源打开者策略，Firefox 的 browser.tabs.remote.useCrossOriginOpenerPolicy = false）。
# 2026-11-30 用户要求关掉再试一次（成员登录时 hCaptcha 选图题比例很高）；之前用户要求过不要关。
# 对所有身份的每次启动都生效；Camoufox 每次启动都会把这个开关重写一遍，所以改回 False 再打开就恢复了。
# 关掉会让 Camoufox 打一行 LeakWarning（提示这是个和普通 Firefox 不一样的地方），是预期的
DISABLE_COOP = False   # 11-30 关掉试过一轮：选图题照出，和 COOP 无关，用户要求改回打开

# 拟人输入（Camoufox 的 humanize）。camoufox 0.5.10 起改了做法：不再由浏览器自己做，而是驱动端（myuri）做，
# 分鼠标 / 键盘 / 滚轮三个通道，每个通道 myuri()（拟人）或 raw()（原样）；以前传「最长秒数」的写法新版直接报错。
# 我们的选择（和升级前的效果对齐——以前只有鼠标轨迹是拟人的）：
#   鼠标 myuri：脚本每点一下，鼠标按真人轨迹移过去；
#   键盘 raw：打字节奏由 human.py 自己控制。myuri 的打字会故意打错再改，卡号、邮箱这些不能让它来；
#   滚轮 raw：滚动也是 human.py 自己做的。
# HUMANIZE_MOUSE_SPEED：鼠标移动速度的倍数（1 = myuri 默认）。2026-11-30 用户要求压缩执行时间，旧版当时把单次移动
# 上限从 1.5 秒收到 0.9 秒，这里对应调快
HUMANIZE_MOUSE_SPEED = 1.5


def humanize_setting(seed=None) -> dict:
    """给 Camoufox 的 humanize 参数。seed 给了就固定「这个人」的手法（同一个身份每次都是同一个人的鼠标习惯）"""
    setting = {"mouse": myuri(), "keyboard": raw(), "scroll": raw(),
               "settings": {"mouse": {"speed_factor": HUMANIZE_MOUSE_SPEED}}}
    if seed is not None:
        setting["seed"] = int(seed) & 0x7FFFFFFF
    return setting

# 带任务启动也给 180 秒：无头/有头在慢机器和远代理下会超过 60 秒（2026-12-09 实测 67s）
LAUNCH_TIMEOUT = {True: 180, False: 180}
LAUNCH_ATTEMPTS = {True: 3, False: 2}
# 预热好的浏览器磁盘缓存种子（主要是 claude.ai 的静态 JS，来自 assets-proxy.anthropic.com）。
# 新身份首次启动前拷进它的 profile，这些 JS 就从本地读、不再走代理下载。用 warm_cache.py 生成/更新。
CACHE_SEED = Path(__file__).resolve().parent / "cache_seed" / "cache2"


# Camoufox 的 Firefox 策略文件（以前用来给 uBlock 下发 autoUpdate=false，省每个新号约 3.3MB 规则表流量）。
# 策略文件在 Camoufox 安装目录里（不在项目里），Camoufox 升级会换新目录、设置会丢，所以每次启动前检查，缺了就补上。
# 12-06：uBlock 早就不加载了（11-27 用户要求，见下面 exclude_addons），这项托管设置用不上，不再写
# （用户：「uBlock插件是故意不启动的」）。v159 安装目录里没有 distribution/policies.json，文件不在就新建。
# 现在策略文件只用来让 Camoufox 信任 Whistle（本机 8888 端口的抓包 / 改包代理，命令行叫 w2）的根证书
# （12-06 用户：「用A装证书」）：Firefox 策略 Certificates.Install，每个身份浏览器启动时自动导入它自己的证书库。
# 只影响 Camoufox，不碰 Windows 证书库。证书文件不在（没装 Whistle / 换了位置）就不加。
# 注意：信任了它只是「流量经过 Whistle 时不报证书错误」，流量走不走 Whistle 由代理那边决定；
# 经过 Whistle 并被解密的域名，服务器看到的是 Whistle 的 TLS 指纹（12-06 实测 JA4 会变）
WHISTLE_ROOT_CERT = Path.home() / ".WhistleAppData" / ".whistle" / "certs" / "root.crt"


def _policies_path() -> Path:
    from camoufox.pkgman import camoufox_path
    return Path(camoufox_path(download_if_missing=False)) / "distribution" / "policies.json"


def ensure_policies() -> None:
    """Camoufox 的 Firefox 策略文件（distribution/policies.json）里要有的：信任 Whistle 根证书。
    缺了就补上（文件不在就新建），已经有了不动。出错只打一行，不影响启动"""
    try:
        path = _policies_path()
        try:
            data = json.loads(path.read_text("utf-8"))
        except FileNotFoundError:
            data = {}
        policies = data.setdefault("policies", {})
        did = []
        if WHISTLE_ROOT_CERT.is_file():
            install = policies.setdefault("Certificates", {}).setdefault("Install", [])
            if str(WHISTLE_ROOT_CERT) not in install:
                install.append(str(WHISTLE_ROOT_CERT))
                did.append(f"信任 Whistle 根证书（{WHISTLE_ROOT_CERT.name}）")
        if not did:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"policies.json.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
        for i in range(20):   # 另一个浏览器正好在启动读它时会被拒，重试几次
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if i == 19:
                    raise
                time.sleep(0.05)
        print(f"Camoufox 策略文件已更新：{'、'.join(did)}（{path}）", flush=True)
    except Exception as e:
        print(f"更新 Camoufox 策略文件失败（不影响启动）：{e}", flush=True)


def seed_cache(name: str) -> None:
    """身份首次启动（自己的 cache2 还空着）时，把缓存种子拷进去。已有缓存就不动。"""
    seed = CACHE_SEED
    if not seed.is_dir():
        return
    cache = profile_dir(name) / "cache2"
    entries = cache / "entries"
    if entries.is_dir() and any(entries.iterdir()):
        return   # 这个身份已经有缓存了，别覆盖
    try:
        shutil.copytree(seed, cache, dirs_exist_ok=True)
        n = sum(1 for _ in (cache / "entries").glob("*")) if (cache / "entries").is_dir() else 0
        print(f"已注入缓存种子：{n} 条", flush=True)
    except OSError as e:
        print(f"注入缓存种子失败（忽略，照常下载）：{e}", flush=True)


def cached_host_gpu(executable_path, headless, env, prefs):
    """Camoufox 每次启动前都会按同样的界面模式开一个临时 Firefox 读本机显卡，
    有界面时会闪一个窗口，还要多花约 5 秒。本机实测无头和有界面读到的显卡完全一致，
    所以改成无头探测，并按「电脑名 + 浏览器程序路径」缓存结果。换显卡或驱动后删掉 host_gpu.json 即可重新探测。
    带电脑名是因为项目会整个拷到云电脑上跑（12-06），那边显卡不一样，不能读这台电脑留下的结果。
    """
    key = f"{os.environ.get('COMPUTERNAME') or platform.node()}|{executable_path}"
    try:
        cache = json.loads(GPU_CACHE.read_text("utf-8"))
    except (OSError, ValueError):
        cache = {}
    if key in cache:
        return tuple(cache[key]) if cache[key] else None
    # 新电脑第一次启动这个 2.5GB 的浏览器特别慢（多半是杀毒在扫刚装的文件），Camoufox 写死的 30 秒探测超时会超
    # （12-07 第二台成员机第一次开浏览器就因此失败，第二次几秒就好）。所以放宽到 GPU_PROBE_TIMEOUT 秒，超时再试一次。
    # 探测成功一次就记进 host_gpu.json，以后不再探测，只有新电脑第一次会多等
    import camoufox.host_rendering as host_rendering
    host_rendering.HOST_GPU_PROBE_TIMEOUT_S = max(float(getattr(host_rendering, "HOST_GPU_PROBE_TIMEOUT_S", 30)), GPU_PROBE_TIMEOUT)
    for attempt in (1, 2):
        try:
            gpu = probe_host_gpu(executable_path, True, env, prefs)
            break
        except TimeoutError:
            if attempt == 2:
                raise
            print(f"显卡探测 {GPU_PROBE_TIMEOUT:.0f} 秒没回应（新电脑第一次启动常见），再试一次", flush=True)
    cache[key] = list(gpu) if gpu else None
    tmp = GPU_CACHE.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(cache, ensure_ascii=False), "utf-8")
    os.replace(tmp, GPU_CACHE)
    return gpu


camoufox_utils.host_gpu = cached_host_gpu

# 指纹盐：Camoufox 把传进去的整个 fingerprint 字典做 sha256 当盐，字体、语音、显卡、媒体设备、噪声种子都由它派生。
# 我们传之前会改副本（handle_window_size），所以以后改窗口尺寸或往副本里加改任何字段，所有身份会一起"换机器"。
# 因此首次启动时按原算法算一次（和以前每次启动算出来的完全一样，已有身份不变），存进 identity.json，
# 之后只认存下的值。只替换本次启动传入的那个 fingerprint 对象，别的调用照原样算。
_original_identity_salt = camoufox_utils.identity_salt
_PINNED_SALT = {"fingerprint": None, "salt": None}


def pinned_identity_salt(pinned=None):
    if pinned is not None and pinned is _PINNED_SALT["fingerprint"]:
        return _PINNED_SALT["salt"]
    return _original_identity_salt(pinned)


camoufox_utils.identity_salt = pinned_identity_salt

# 窗口顶部的颜色条（按身份区分颜色）+ 工具栏左边的邮箱标签。只改浏览器自己的界面，网页读不到；
# 颜色条用内阴影画、标签放在工具栏里，工具栏高度不变，不影响窗口尺寸相关的指纹。
# 邮箱标签 11-22 用户要求去掉过，12-06 又要回来（「把以前窗口左上角显示邮箱的功能加回去」），样式照原来的。
# 每次启动整文件重写，已经开着的窗口下次打开才有
# 11-22 起窗口锁死（用户要求，只能最小化和关闭），配合 window_guard 去掉系统的可改大小边框、可最大化属性：
#   - 隐藏 Firefox 自己画的最大化/还原按钮（标题栏是 Firefox 画的，系统属性管不到它的按钮）；
#   - 标签栏/工具栏都设成不可拖动，窗口拖不走，双击空白处也不再触发最大化。
# 窗口挪动、最大化后网页能从 mozInnerScreenX、鼠标 screenX、outerWidth 看出和指纹对不上（见 window_guard）。
WINDOW_LABEL_CSS = """/* launch_identity.py 自动生成，每次打开身份时重写 */
#nav-bar-customization-target::before {
  content: "%(label)s";
  align-self: center;
  margin-inline: 4px 8px;
  padding: 3px 10px;
  border-radius: 6px;
  background: %(color)s;
  color: #fff;
  font: 600 12px/16px system-ui, sans-serif;
  white-space: nowrap;
}
#navigator-toolbox {
  box-shadow: inset 0 3px 0 %(color)s !important;
}
.titlebar-max, .titlebar-restore {
  display: none !important;
}
#navigator-toolbox, #navigator-toolbox *, #titlebar, #TabsToolbar, #TabsToolbar *, .titlebar-spacer {
  -moz-window-dragging: no-drag !important;
}
"""


def write_window_label(name: str) -> None:
    chrome = profile_dir(name) / "chrome"
    chrome.mkdir(parents=True, exist_ok=True)
    # 显示邮箱：以账号配置里的为准（老式身份名字不是邮箱，邮箱另存在 account.json）；没有就显示身份名
    try:
        email = str(load_account(name).get("email") or "").strip()
    except Exception:
        email = ""
    text = email or name
    label = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    css = WINDOW_LABEL_CSS % {"label": label, "color": identity_color(name)}
    (chrome / "userChrome.css").write_text(css, "utf-8")


BRIDGE_CONNECT_TRIES = 3      # 连上游 SOCKS5 失败时一共试几次
BRIDGE_IDLE = 900             # 一条隧道两头都没动静这么久才收掉（长轮询、流式响应中间会停很久）


def socks_bridge(proxy_url: str) -> str:
    """把带账号密码的 SOCKS5 代理包成本地 HTTP 代理（浏览器只连 127.0.0.1 上的这个中转，CONNECT；
    中转用 PySocks 带账号密码连上游 SOCKS5，域名交给代理那边解析）。每个身份一个进程，进程退出时线程跟着结束。

    不限制同时开几条隧道。12-09 第一版写了「同时最多 8 条，多的排队」，理由是住宅代理会掐并发——实测不成立
    （同一条代理 HTTP / SOCKS5 各同时开 40 条隧道，握手、保持 12 秒都正常）。浏览器的连接是长连接，8 条很快被
    claude.ai、Cloudflare、hCaptcha 占满，后面的域名只能干等前面的空闲超时：当天 14:38 登录页点了 Continue 之后
    signin 那个 JS 排了三分多钟才下来（期间页面写着 Couldn't finish loading），付款页要连的域名更多（Stripe 一家就十来个）。"""
    import select
    import socket
    import threading
    from urllib.parse import unquote

    import socks

    parts = urlsplit(proxy_url)
    host, port = parts.hostname or "", parts.port or 1080
    user = unquote(parts.username or "")
    password = unquote(parts.password or "")

    def connect(thost: str, tport: int):
        last = None
        for attempt in range(BRIDGE_CONNECT_TRIES):
            try:
                return socks.create_connection(
                    (thost, tport), timeout=30, proxy_type=socks.SOCKS5,
                    proxy_addr=host, proxy_port=int(port), proxy_username=user or None,
                    proxy_password=password or None, proxy_rdns=True,
                )
            except Exception as e:      # 网关偶尔秒拒 / 断开：稍等再连，浏览器感知不到
                last = e
                time.sleep(0.4 * (attempt + 1))
        raise last

    def handle(conn):
        upstream = None
        try:
            conn.settimeout(30)
            head = b""
            while b"\r\n\r\n" not in head and len(head) < 65536:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                head += chunk
            line = head.split(b"\r\n", 1)[0].decode("latin-1", "replace")
            method, target, _ = (line.split(" ") + ["", "", ""])[:3]
            if method.upper() != "CONNECT":
                conn.sendall(b"HTTP/1.1 405 Method Not Allowed\r\n\r\n")
                return
            if ":" not in target:
                target += ":443"
            thost, tport = target.rsplit(":", 1)
            try:
                upstream = connect(thost, int(tport))
            except Exception:
                conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
                return
            conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            upstream.settimeout(None)
            conn.settimeout(None)
            while True:
                ready, _, _ = select.select([conn, upstream], [], [], BRIDGE_IDLE)
                if not ready:
                    break
                if conn in ready:
                    data = conn.recv(65536)
                    if not data:
                        break
                    upstream.sendall(data)
                if upstream in ready:
                    data = upstream.recv(65536)
                    if not data:
                        break
                    conn.sendall(data)
        except Exception:
            pass
        finally:
            for sock in (conn, upstream):
                try:
                    if sock is not None:
                        sock.close()
                except Exception:
                    pass

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(256)

    def serve():
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            threading.Thread(target=handle, args=(conn,), daemon=True).start()

    threading.Thread(target=serve, daemon=True, name="socks-bridge").start()
    local = f"http://127.0.0.1:{listener.getsockname()[1]}"
    print(f"SOCKS5 代理经本地中转：{local}", flush=True)
    return local


def browser_options(name: str, headless: bool = False, exit_info: Optional[dict] = None) -> dict:
    """exit_info：面板打开前已经查好的出口 {ip, region, timezone}，不传就自己查"""
    meta = load_meta(name)
    proxy = browser_proxy(meta.get("proxy"))   # 网关域名换成 IP，只影响浏览器这条路
    print(f"身份：{name}  代理：{mask_proxy(proxy) or '无（本机网络）'}", flush=True)
    fingerprint = load_fingerprint(name)   # 每次从文件新读一份，下面只改这份副本
    dpr = apply_window_size(name, meta, fingerprint)
    salt = meta.get("identity_salt")
    if not isinstance(salt, int):
        # 首次：按 Camoufox 原算法（改过窗口尺寸之后的副本）算，和改动前每次启动的值相同
        salt = _original_identity_salt(fingerprint)
        set_identity_salt(name, salt)
        print(f"已固定指纹盐：{salt}", flush=True)
    _PINNED_SALT.update(fingerprint=fingerprint, salt=salt)
    options = {
        "persistent_context": True,
        "user_data_dir": str(profile_dir(name)),
        "fingerprint": fingerprint,
        "os": OS,
        # CANVAS_PREFS 已启用 Firefox 原生按会话随机化（+EfficientCanvasRandomization），
        # 设为 False 避免身份自带独立 GPU 与宿主机显卡不同时触发非确定性的 RFP 占位图。
        "canvas_noise": False,
        # 不加载 Camoufox 自带的 uBlock Origin（11-27 用户要求默认关闭）。要恢复就删掉这一行
        "exclude_addons": [DefaultAddons.UBO],
        # 按出口 IP 对齐时区/地理位置/WebRTC：有代理按代理出口，没有就按本机实际出口
        "geoip": True,
        # 把浏览器绑到身份声明的核数上，页面测出来的核数和报的一致
        "pin_cpu_cores": True,
        # 自动化任务里的鼠标按真人轨迹移动（只影响脚本控制的鼠标）
        "humanize": humanize_setting(salt),
        "disable_coop": DISABLE_COOP,
        "headless": headless,
        "firefox_user_prefs": {
            # 启动时恢复上次关闭时的窗口和标签页。不能用 browser.startup.page=3：
            # 有界面模式下它会让 Playwright 启动卡死；resume_session_once 是 Firefox 更新重启时用的
            # "恢复一次"开关，用完自动复位，但 Playwright 每次启动都会重新写入，所以等于每次都恢复
            "browser.sessionstore.resume_session_once": True,
            # 会话 cookie 和表单内容也随会话恢复，和原版 Firefox 一样（Camoufox 默认是 2：不保存）
            "browser.sessionstore.privacy_level": 0,
            # 让 Firefox 读配置目录里的 chrome/userChrome.css（窗口顶部的身份颜色条）
            "toolkit.legacyUserProfileCustomizations.stylesheets": True,
            # 磁盘缓存：开大、关掉智能调节，免得注入的种子缓存被当成超额清掉
            "browser.cache.disk.enable": True,
            "browser.cache.disk.smart_size.enabled": False,
            "browser.cache.disk.capacity": 1048576,   # 1GB（KB 为单位）
            # 关掉跳转追踪防护（11-21 用户要求）：注册时 Firefox 把 claude.ai 判成 bounce tracker，
            # 3600 秒内没有用户操作就清掉它的数据（cookie 里有 sessionKey），自动注册的号没人点过页面
            "privacy.bounceTrackingProtection.mode": 0,
            # 不让把标签页拖出来变成新窗口：新窗口开在鼠标位置、不是指纹里的 (0,0)（窗口锁死，见 WINDOW_LABEL_CSS）
            "browser.tabs.allowTabDetach": False,
            # SOCKS5 让代理端解析域名：本机 DNS 对 claude.ai 可能是污染/不可达的（2026-12-09 实测）
            "network.proxy.socks_remote_dns": True,
            **CANVAS_PREFS,
        },
    }
    # 这个身份固定用哪个已装的浏览器版本（identity.json 的 browser_version，比如 official/159.0-beta.47）。
    # 正常身份没有这一项，用 Camoufox 当前启用的版本。2026-12-01 加的，做对比实验用：升级到 159 之后登录、授权几乎不再弹
    # hCaptcha 选图题，用户要退回 158 实测是不是浏览器版本的原因（scripts/_exp_browser_version.py 给测试身份写这一项）。
    # 只能指到本机已经装着的版本（camoufox list），不会去下载；包会提示「不是配套版本」，照常启动
    pinned = str(meta.get("browser_version") or "").strip()
    if pinned:
        options["browser"] = pinned
        print(f"浏览器版本固定为：{pinned}", flush=True)
    if dpr is not None:
        # 按身份的缩放渲染（1 也写，否则本机 Windows 缩放会漏给网页），Camoufox 用 setdefault，不会再盖掉
        options["firefox_user_prefs"]["layout.css.devPixelsPerPx"] = f"{dpr:g}"
    gpu_info = fingerprint.get("gpu") or {}
    gpu_vendor, gpu_renderer = gpu_info.get("vendor"), gpu_info.get("renderer")
    if isinstance(gpu_vendor, str) and gpu_vendor and isinstance(gpu_renderer, str) and gpu_renderer:
        try:
            from camoufox.webgl import firefox_gpus, is_software_renderer

            if (
                gpu_renderer != "Mozilla"
                and not is_software_renderer(gpu_renderer)
                and (gpu_vendor, gpu_renderer) in firefox_gpus("win")
            ):
                options["webgl_config"] = (gpu_vendor, gpu_renderer)
        except Exception:
            pass
    write_window_label(name)
    if proxy:
        parts = urlsplit(proxy)
        if parts.scheme in ("socks5", "socks5h") and (parts.username or parts.password):
            # Firefox 不会给 SOCKS5 带账号密码：包一层本地 HTTP 中转（见 socks_bridge）
            options["proxy"] = {"server": socks_bridge(proxy)}
        else:
            # 浏览器连本地中转，中转再连代理网关；网关偶尔秒拒的请求由中转自动重试
            options["proxy"] = relay_proxy(proxy)

    # 出口用面板查好的，或自己查：明文 HTTP 比 Camoufox 内置的 HTTPS 查询快，还能拿到国家来定语言
    locale = meta.get("locale")
    if exit_info is None:
        try:
            exit_info = lookup_exit(proxy)
        except ValueError as e:
            # 查不到就交给 Camoufox 自己查（代理真坏了它也会报错）；已定好的语言照用
            print(f"查出口失败，交给 Camoufox 处理：{e}", flush=True)
    if exit_info:
        options["geoip"] = exit_info["ip"]
        region = exit_info["region"]
        # 语言首次按出口国家定下后固定；只有出口换了国家才重选
        if region and (not locale or meta.get("locale_region") != region):
            locale = main_locale(region) or locale
            if locale:
                set_locale(name, locale, region)
        print(f"出口：{exit_info['ip']}  {region or '?'}  {exit_info['timezone'] or ''}", flush=True)
    if locale:
        options["locale"] = locale_preferences(locale)
    print(f"语言：{', '.join(locale_preferences(locale)) if locale else '由 Camoufox 按出口随机选'}", flush=True)
    return options


def tidy_startup_pages(context, expected_tabs: int, wait_seconds: float = 1) -> None:
    """Playwright 启动持久化浏览器时，总会额外开一个 about:blank 新窗口（命令行带的起始页），排在 pages 最后。
    有会话要恢复时它是多余的，而且有害：脚本的 ctx.page 取最后一个页面，正好是它，一打开网址就成了真窗口存进会话，
    窗口越积越多；批量执行时窗口还会被挪到不同桌面，下次手动打开、关掉一个，另一个在别的桌面上还开着
    （10-29 用户反映"点 X 关闭，窗口从桌面1跑到桌面2，不会真正关闭"）。
    所以等会话恢复出来后把它关掉；没有会话（新号）时它是唯一的窗口，留着。
    以前这样攒下来的重复窗口（两个窗口开着同一个 claude.ai 地址）也顺手关掉，地址相同的只留第一个。
    实测 launch 返回时恢复的标签已经都在 pages 里了，懒加载的标签显示的也是真实地址，不会被误认成空白页。"""
    if not expected_tabs:
        return
    # 实测 launch 返回时多开的空白页要么已经在了、要么这次根本没有（恢复多窗口时它会被复用），所以只稍等一下
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline and context.pages and len(context.pages) < expected_tabs + 1:
        context.pages[0].wait_for_timeout(200)
    pages = context.pages
    drop = []
    if len(pages) > 1 and pages[-1].url == "about:blank":
        drop.append(pages[-1])
    seen = set()
    for p in pages:
        if p in drop or p.url == "about:blank":
            continue
        if p.url in seen:
            drop.append(p)
        seen.add(p.url)
    if len(drop) >= len(pages):
        return
    for p in drop:
        try:
            p.close()
        except Exception as e:
            print(f"关多余窗口失败（忽略）：{e}", flush=True)
    if drop:
        print(f"关掉了 {len(drop)} 个多余的窗口/标签（启动时多开的空白页、重复的页面），留下 {len(pages) - len(drop)} 个", flush=True)


def watch_closed_during_launch(name: str, done: threading.Event, aborting: threading.Event) -> None:
    """启动期间盯着浏览器：Firefox 起来后独占 profile/parent.lock。如果 Playwright 还没启动完它就退出了
    （用户这时点了 X 关窗口），Playwright 察觉不到，要一直等到 180 秒启动超时，这 3 分钟里面板一直显示运行中
    （10-29 用户反映"手动点击窗口关闭后 面板还是显示运行中"，实测就是这样）。所以锁没了就直接结束本进程，
    退出码 0，面板显示未打开。
    aborting：这次启动快到超时了，Playwright 马上会自己杀掉浏览器、由 main() 重启，这时锁没了不算用户关窗口。"""
    seen = gone = 0
    while not done.wait(0.5):
        if aborting.is_set():
            return
        if is_running(name):
            seen, gone = 1, 0
        elif seen:
            gone += 1
            if gone >= 2:   # 连续 1 秒都没锁才算，不是一闪而过
                print("浏览器在启动过程中被关掉了，不等 Playwright 启动超时，直接退出", flush=True)
                fail_queued_task(name, "浏览器在启动过程中被关掉了")
                os._exit(0)


def main():
    name = sys.argv[1]
    task_id = os.environ.get("PANEL_TASK_ID") or None
    task_launch = os.environ.get("PANEL_TASK_LAUNCH") == "1" or has_queued_job(name)
    if task_launch and task_cancelled(name, task_id):
        print("启动前任务已取消，不再打开浏览器", flush=True)
        return
    stage = lambda message, seconds=None: task_stage(name, message, seconds, expected_id=task_id) if task_launch else None
    prepared = time.monotonic()
    try:
        spawned_at = float(os.environ.get("PANEL_SPAWNED_AT", ""))
    except ValueError:
        spawned_at = time.time()
    stage("启动器载入", max(0, time.time() - spawned_at))
    # 禁用「启动时按住 Shift 进故障排除(安全)模式」：窗口弹出抢焦点时用户正好按着 Shift（打字等）
    # 会误触发那个弹窗，进去后扩展和自定义（含身份标签、指纹相关）被禁用，绝不能用它注册/用号
    os.environ["MOZ_DISABLE_SAFE_MODE_KEY"] = "1"
    ensure_policies()   # 让 Camoufox 信任 Whistle 根证书（策略文件）
    panel_exit = os.environ.get("PANEL_EXIT_INFO")
    headless = os.environ.get("PANEL_HEADLESS") == "1"   # 自动注册时后台无头跑，不弹窗口
    try:
        options = browser_options(name, headless=headless, exit_info=json.loads(panel_exit) if panel_exit else None)
        seed_cache(name)   # 首次启动注入缓存种子，省得重复下载静态 JS
        expected_tabs = restored_tab_count(profile_dir(name))   # 启动后会话文件就被挪走了，得先数
        # 被任务带起来的（批量执行时自动打开）：启动期间不下 claude.ai 前端 JS，任务不用等恢复的页面加载完。
        # 手动打开的不拦，页面照常完整加载
        held = bool(expected_tabs) and task_launch
        if held:
            hold(HOLD_ON_TASK_LAUNCH)
            print("带着任务启动：启动期间不下 claude.ai 前端 JS（assets-proxy），恢复的页面只加载 HTML", flush=True)
        stage("启动器准备", time.monotonic() - prepared)
        timeout, attempts = LAUNCH_TIMEOUT[task_launch], LAUNCH_ATTEMPTS[task_launch]
        try:
            for attempt in range(1, attempts + 1):
                if task_launch and task_cancelled(name, task_id):
                    raise TaskCancelled("任务已取消，不再启动或重试浏览器")
                launch_started = time.monotonic()
                stage(f"启动浏览器 {attempt}/{attempts}")
                context_manager = Camoufox(**options, timeout=timeout * 1000)
                launched, aborting = threading.Event(), threading.Event()
                threading.Thread(target=watch_closed_during_launch, args=(name, launched, aborting), daemon=True,
                                 name="launch-watch").start()
                # 快到超时时告诉盯锁线程：接下来浏览器没了是 Playwright 超时杀的，不是用户关窗口
                timer = threading.Timer(max(1, timeout - 3), aborting.set)
                timer.daemon = True
                timer.start()
                try:
                    context = context_manager.__enter__()
                    stage(f"浏览器启动 {attempt}/{attempts}", time.monotonic() - launch_started)
                    break
                except Exception as e:
                    if aborting.is_set() and type(e).__name__ == "TimeoutError" and attempt < attempts:
                        print(f"启动 {timeout} 秒没返回（Camoufox 偶发卡死：恢复会话时窗口没初始化完），"
                              f"已被关掉，重新启动（第 {attempt + 1}/{attempts} 次）", flush=True)
                        continue
                    raise
                finally:
                    timer.cancel()
                    launched.set()
        finally:
            if held:
                print(f"启动完成，放开 assets-proxy（启动期间拦下 {release()} 个连接）", flush=True)
    except Exception as e:
        if isinstance(e, TaskCancelled):
            print(str(e), flush=True)
            return
        if type(e).__name__ == "TargetClosedError":
            # 启动到一半浏览器没了（多半是用户点了 X）：不是启动失败，按正常关闭退出，面板显示未打开
            print("浏览器在启动过程中被关掉了", flush=True)
            fail_queued_task(name, "浏览器在启动过程中被关掉了")
            os._exit(0)
        fail_queued_task(name, f"浏览器没能启动：{str(e).splitlines()[0] if str(e) else type(e).__name__}"[:300])
        raise
    # 一启动完就开始听"浏览器关了"：后面整理窗口、挪桌面要几秒，这期间用户关窗口的话，
    # 晚注册会错过关闭事件，serve() 就永远等下去
    runner = TaskRunner(name, context)
    # 所有浏览器一启动就挂上被动抓包（2026-12-03 用户要求「所有监听」）：手动打开、没跑过脚本的窗口也记。
    # 只订阅事件、不拦截，页面感知不到；挂不上不影响浏览器照常用
    try:
        import net_capture
        print(f"抓包监听已挂上 → logs/{net_capture.attach(context, name).path.name}", flush=True)
    except Exception as e:
        print(f"抓包监听没挂上（忽略）：{type(e).__name__}: {str(e)[:120]}", flush=True)
    if expected_tabs:
        runner.expect_restored()   # 恢复的标签页可能晚几秒才到，到了再把多出来的空白页关掉（只留一个标签页）
    log = lambda m: print(m, flush=True)
    stop_moving = threading.Event()
    try:
        try:
            tidy_started = time.monotonic()
            tidy_startup_pages(context, expected_tabs, wait_seconds=0 if task_launch else 1)
            stage("整理启动标签页", time.monotonic() - tidy_started)
            # 窗口放到哪个虚拟桌面（见 desktop_mover）：自动注册/批量指定了桌面就全部挪过去，不抢当前桌面的焦点、
            # 不挡屏幕；手动打开的全部拉到用户当前所在的桌面——Firefox 会把恢复的窗口放回上次所在的桌面，
            # 不拉回来的话有的窗口会出现在别的桌面上
            try:
                desk = int(os.environ.get("PANEL_DESKTOP", "0") or 0)
            except ValueError:
                desk = 0
            def move_windows():
                started = time.monotonic()
                try:
                    if desk >= 2:
                        move_browser_to_desktop(desk - 1, str(profile_dir(name)), log=log, stop_event=stop_moving)
                    elif not headless and expected_tabs:
                        move_browser_to_desktop(None, str(profile_dir(name)), log=log, timeout=5, stop_event=stop_moving)
                except Exception as e:
                    log(f"移动窗口失败（不影响任务）：{type(e).__name__}")
                log(f"窗口整理耗时：{time.monotonic() - started:.2f}s（{'后台' if task_launch else '前台'}）")

            if not headless and sys.platform == "win32":
                # 窗口被最大化就还原、被挪走就挪回原位（见 window_guard），浏览器关掉时随 stop_moving 一起停
                threading.Thread(target=guard_windows, args=(str(profile_dir(name)), stop_moving, log),
                                 daemon=True, name="window-guard").start()
            if task_launch:
                # 此线程只操作 Windows 窗口，不调用 Playwright；任务线程可立即取任务。
                threading.Thread(target=move_windows, daemon=True, name="move-windows").start()
            else:
                move_windows()
        except Exception as e:   # 多半是这期间浏览器被关了；serve() 会马上察觉并退出
            log(f"启动后整理窗口出错（忽略）：{type(e).__name__}: {str(e)[:120]}")
        # 一直开着，面板发来的自动化任务在这个浏览器里执行，直到窗口被关掉
        runner.serve()
    finally:
        stop_moving.set()
        context_manager.__exit__(None, None, None)
        for line in relay_summaries():
            print(line, flush=True)


if __name__ == "__main__":
    main()
