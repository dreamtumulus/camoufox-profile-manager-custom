"""身份面板：列出身份、新建身份、点击打开对应身份的浏览器。

用法：
    uv run panel.py                  # 打开 http://127.0.0.1:8765
    uv run panel.py --port 9000 --no-open
"""

import argparse
import json
import os
import random
import re
import sqlite3
import subprocess
import sys
import threading
import time
import webbrowser
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from identity_store import (
    SEATS_FILE,
    auto_group_today,
    browser_proxy,
    create_identity,
    delete_identity,
    get_email,
    get_group,
    group_admins,
    identity_dir,
    is_locked,
    is_running,
    profile_dir,
    list_groups,
    list_identities,
    load_account,
    load_meta,
    load_team_seats,
    mask_proxy,
    normalize_proxy,
    purge_deleted,
    register_group,
    save_account,
    save_team_seats,
    set_email,
    set_group,
    set_group_admin,
    set_locked,
    set_note,
    set_proxy,
    validate_name,
)
import claude_direct
import proxy_inventory
from spawn import launcher_command
import cookie_store
from claude_regions import random_proxy, supported_region
import claude_web
import platforms
from desktop_mover import desktop_count
from naming import domains, random_domain, random_email, random_username
from network import claude_reachable, lookup_exit
from task_runner import (
    ACTIVE_STATES,
    cancel_global_job,
    forget_global,
    global_instances,
    global_status,
    global_running,
    update_global_params,
    start_global_job,
    TaskCancelled,
    drop_stale_command,
    fail_queued_task,
    has_queued_job,
    list_scripts,
    load_script,
    prepare_job,
    queue_job,
    signal_task,
    task_cancelled,
    task_stage,
    task_status,
    run_backend_job,
    write_status,
)

HERE = Path(__file__).resolve().parent
PAGE = HERE / "panel.html"
ROTATE_PAGE = HERE / "rotate.html"      # 团队轮换的总览页（/rotate，单独窗口）
NODES_PAGE = HERE / "nodes.html"        # 成员机页（/nodes，多机）
HUB = None                              # 成员机总管（node_hub.NodeHub），main() 里起；成员在别的电脑上跑时由它转（多机，12-07）


def _remote(name: str) -> str:
    """身份在别的电脑上：返回那台成员机的名字；在本机（或者没开成员机功能）返回空字符串"""
    return HUB.node_of(name) if HUB is not None else ""
FLOW_LOG_DIR = HERE / "logs" / "domain_flow"
FLOW_LOG_CHUNK = 400_000                # 一次最多读这么多字节的运行日志


def flow_log_tail(script: str, instance: str, offset) -> dict:
    """多实例脚本某一份这次执行的完整运行日志，从 offset 字节往后读一段。
    文件路径是脚本自己报在进度里的（progress.run_log），只认 logs/domain_flow/ 下面的 .log 文件。
    返回 {"text", "offset"（下次从这里接着读）, "size", "file"}；还没有日志文件时 text 是空的。
    offset 给负数 = 从末尾往前这么多字节开始（第一次打开时只看最后一段）"""
    status = global_status(script, instance) or {}
    raw = str((status.get("progress") or {}).get("run_log") or "")
    if not raw:
        return {"text": "", "offset": 0, "size": 0, "file": ""}
    path = Path(raw).resolve()
    if path.parent != FLOW_LOG_DIR.resolve() or path.suffix != ".log" or not path.is_file():
        raise ValueError("运行日志的位置不对")
    size = path.stat().st_size
    try:
        start = int(offset)
    except (TypeError, ValueError):
        start = 0
    start = max(0, size + start) if start < 0 else min(start, size)
    with path.open("rb") as fh:
        fh.seek(start)
        data = fh.read(FLOW_LOG_CHUNK)
    if start and start < size and offset and str(offset).startswith("-"):
        cut = data.find(b"\n") + 1       # 从中间开始读的：丢掉半截的第一行
        data, start = data[cut:], start + cut
    end = start + len(data)
    if end < size:
        cut = data.rfind(b"\n") + 1      # 没读到头：停在一整行的末尾，免得把一个字切成两半
        if cut:
            data, end = data[:cut], start + cut
    return {"text": data.decode("utf-8", "replace"), "offset": end, "size": size, "file": path.name}
# Claude 支持地区之外或无法识别的出口，需要人工确认。

_procs: dict[str, subprocess.Popen] = {}
_lock = threading.Lock()
_open_locks = {}

# 单个自动任务（自动注册/批量执行）的墙钟上限：超过还没结束，就从外部强杀它的进程树兜底。
# 正常注册约 2 分钟；理论最坏合法耗时（过 CF + 两次解码 + 等邮件 + verify）也在这之内。
# 为什么要外部强杀：脚本在启动器进程里同步跑 run(ctx)，page.evaluate 卡在 CDP 协议层时
# 没有任何客户端超时、也没法从脚本自己中断（Playwright 同步 API 非线程安全），只能从面板这侧
# 杀掉浏览器——进程一死，Playwright 的调用立刻报错解开，任务随之收尾判失败、面板接管删号。
TASK_MAX_SECONDS = 360


def _taskkill_tree(pid: int) -> None:
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                   capture_output=True, timeout=15)


def _identity_processes(name: str) -> tuple[list[int], list[int]]:
    """按命令行找这个身份的进程，返回 (启动器 pid 列表, 浏览器 pid 列表)。
    面板重启过（_procs 里没有）或启动器先死了的情况，只能这样找。
    浏览器按 -profile 后面的完整路径精确匹配（路径后必须紧跟引号、空格或结尾），
    不会误伤别的身份，也不会碰用户手动开的普通 Firefox。查一次约 1 秒，只在关闭/强杀时用。"""
    query = ("Get-CimInstance Win32_Process -Filter \"Name='camoufox.exe' OR CommandLine LIKE '%launch_identity.py%'\" "
             "| Select-Object ProcessId,Name,CommandLine | ConvertTo-Json -Compress")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", query],
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                             capture_output=True, timeout=20).stdout.decode("utf-8", "replace").strip()
        rows = json.loads(out) if out else []
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return [], []
    if isinstance(rows, dict):
        rows = [rows]
    profile = str(profile_dir(name)).lower()
    launchers, browsers = [], []
    for row in rows:
        cmd = (row.get("CommandLine") or "").lower()
        pid = row.get("ProcessId")
        if not pid or pid == os.getpid():
            continue
        if (row.get("Name") or "").lower() == "camoufox.exe":
            if re.search(re.escape(profile) + r"(?=[\"' ]|$)", cmd):
                browsers.append(pid)
        elif "launch_identity.py" in cmd:
            # 启动器命令行是 [python, launch_identity.py, 名称]，名称是最后一个参数（可能带引号）
            if re.search(r"launch_identity\.py\"?\s+\"?" + re.escape(name.lower()) + r"\"?\s*$", cmd):
                launchers.append(pid)
    return launchers, browsers


def _kill_orphan_browsers(name: str, wait: float = 8.0) -> bool:
    """启动器已经不在了、浏览器还占着 profile 锁（孤儿浏览器）：按 profile 路径找到 camoufox.exe 强杀，
    再等锁释放。返回锁是否已释放（False = 还占着，不能当作已关闭）。"""
    if not is_running(name):
        return True
    _, browsers = _identity_processes(name)
    for pid in browsers:
        try:
            _taskkill_tree(pid)
        except Exception:
            pass
    if browsers:
        print(f"[{name}] 清理孤儿浏览器进程：{browsers}", flush=True)
    deadline = time.monotonic() + wait
    while is_running(name):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.25)
    return True


def _kill_proc_tree(name: str) -> bool:
    """强杀某身份的启动器进程及其 camoufox 子进程（taskkill /T 杀整棵树，避免孤儿浏览器泄漏）。
    启动器已经退出、浏览器却还占着锁的，按 profile 路径找出来杀。返回是否真的发起了杀。
    在成员机上的交给成员机杀（下一轮同步过去）"""
    if _remote(name):
        HUB.request_kill(name)
        return True
    proc = _procs.get(name)
    killed = False
    if proc is not None and proc.poll() is None:
        killed = True
        try:
            _taskkill_tree(proc.pid)
        except Exception:
            try:
                proc.kill()   # taskkill 不可用时的退路：至少杀掉启动器，浏览器由下面按路径清
            except Exception:
                pass
    if is_running(name):
        killed = True
        _kill_orphan_browsers(name, wait=5)
    return killed


_RUN_SEEN = {}                 # 身份名 -> (上次查到浏览器开没开着, 这个结果用到什么时候)
_RUN_TTL = (15.0, 25.0)        # 不是面板这次打开的身份，隔这么久才重新看一次（随机，免得上千个同时到期）


def _running_cached(name: str, live: bool) -> bool:
    """浏览器开没开着。is_running 要到磁盘上看 profile/parent.lock，列表每 2 秒对每个身份都问一遍：
    8315 个身份时光这一项就要 1.3~1.5 秒，页面轮询一次要两秒半，整个面板都卡（2026-12-03 量出来的）。
    所以：面板这次打开过的（live）每次都实查，状态变了马上能看到；其它的把结果记 15~25 秒。
    代价：不经面板打开 / 关掉的浏览器，列表上最多晚 25 秒才变。
    在成员机上的不用记：成员机每轮同步都报一次开着哪些，直接问它（内存里查，不碰磁盘）"""
    if _remote(name):
        return HUB.running(name)
    now = time.monotonic()
    hit = _RUN_SEEN.get(name)
    if not live and hit and now < hit[1]:
        return hit[0]
    running = is_running(name)
    _RUN_SEEN[name] = (running, now + random.uniform(*_RUN_TTL))
    return running


def identity_status(name: str, cached: bool = False) -> dict:
    """cached=True 只给列表轮询用（见 _running_cached）；要据此决定开不开浏览器、下不下发任务的地方一律实查"""
    proc = _procs.get(name)
    if (proc is not None and proc.poll() is None) or (_running_cached(name, proc is not None) if cached else is_running(name)):
        return {"status": "running"}
    if proc is not None and proc.returncode != 0:
        log = identity_dir(name) / "launch.log"
        tail = log.read_text("utf-8", errors="replace").strip().splitlines()[-8:] if log.exists() else []
        return {"status": "failed", "detail": "\n".join(tail)}
    node = _remote(name)
    if node:
        # 多机：成员机报上来的「上次开浏览器失败」（启动日志在那台电脑上，这里只有它摘出来的那一行原因）
        why = HUB.launch_failure(name)
        if why:
            return {"status": "failed", "detail": f"成员机 {node} 上没启动起来：{why}"}
    return {"status": "stopped"}


class NeedsConfirm(Exception):
    """打开前需要用户确认：code 为 no_proxy（没配代理）或 not_us（出口不在美国）"""

    def __init__(self, code: str, message: str, **extra):
        super().__init__(message)
        self.code = code
        self.extra = extra


class ExitLookupFailed(Exception):
    """查不到出口 IP，代理多半不可用"""


class ProxyUnreachable(RuntimeError):
    """打开前检测：代理连不上 claude.ai（换 sid 也不行）"""


def _is_ip_failure(e: Exception) -> bool:
    """打开浏览器前因代理/出口 IP 失败：连不上 claude.ai、查不到出口、出口不在支持地区。自动注册里单独计数"""
    return isinstance(e, (ProxyUnreachable, ExitLookupFailed)) or (isinstance(e, NeedsConfirm) and e.code == "not_us")


class Locked(Exception):
    """身份已锁定，拒绝操作"""


class NoSeats(RuntimeError):
    """「加入 team」开跑前查席位不够（check_join_seats）：页面弹框说明，不用 3 秒就消失的提示"""


class AlreadyRunning(RuntimeError):
    """只用于确认浏览器确实已经运行，不能拿它吞掉网络或启动错误。"""


def _ensure_unlocked(name: str) -> None:
    # 锁定在服务端强制：打开、执行脚本、改代理、改账号配置都要先过这一关
    if is_locked(name):
        raise Locked(f"身份「{name}」已锁定，先解锁才能操作")


def toggle_lock(name: str, locked: bool) -> dict:
    name = validate_name(name)
    load_meta(name)
    if locked:
        # 脚本执行中不让锁：否则脚本停在"等你操作"时，锁着既不能继续也不能处理
        state = (task_status(name) or {}).get("state")
        running = identity_status(name)["status"] == "running"
        if state == "queued" or (running and state in ("running", "waiting")):
            raise RuntimeError(f"「{name}」正在执行脚本，先取消再锁定")
    set_locked(name, locked)
    return {"ok": True, "name": name, "locked": locked}


def check_proxy(text: str) -> dict:
    """通过代理查出口 IP，再用本地 GeoIP 库查国家和时区（和打开浏览器时 geoip 的结果一致）"""
    url = normalize_proxy(text)
    if not url:
        raise ValueError("请先填写代理")
    result = lookup_exit(browser_proxy(url))   # 和浏览器一样走 IP
    return {**result, "supported": supported_region(result.get("region"))}


MAX_PROXY_LINES = 5000


def batch_proxies(names, text: str, apply: bool = False) -> dict:
    """批量改代理：text 一行一个代理，按顺序分给勾选的身份，一个身份一个、互不重复。
    带 {rand} 的行是模板，固定代理分完后剩下的身份都用它（多条轮流），每个身份各生成一个随机 sid。

    只在勾选的这批身份里去重，不管没勾选的身份在用什么：重复的行只算一次；
    代理比身份少时，没分到的身份保持原代理，它们原来的代理不再分给别人，保证这批改完互不重复。
    锁定的身份跳过。apply=False 只预览不写。
    """
    if not isinstance(names, list) or not names or len(names) > MAX_DELETE:
        raise ValueError("身份列表不对")
    lines = (text or "").splitlines()
    if len(lines) > MAX_PROXY_LINES:
        raise ValueError(f"一次最多 {MAX_PROXY_LINES} 行")
    targets, locked, missing = [], [], []
    for raw in names:
        try:
            name = validate_name(raw)
            load_meta(name)
        except (ValueError, LookupError, OSError):
            missing.append(str(raw))
            continue
        if name in targets:
            continue
        (locked if is_locked(name) else targets).append(name)
    old = {n: load_meta(n).get("proxy") for n in targets}

    # 带 {rand} 的行是模板：不算重复、能分给任意多个身份，每分一个现生成一个随机 sid
    proxies, templates, seen, bad, dup = [], [], set(), [], 0
    for no, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            if "{rand}" in line:
                random_proxy(line, rotate_country=False)   # 先试填一次，格式不对这里就报
                if line in seen:
                    dup += 1
                else:
                    seen.add(line)
                    templates.append(line)
                continue
            url = normalize_proxy(line)
        except ValueError as e:
            bad.append({"line": no, "message": str(e)})
            continue
        if url in seen:
            dup += 1
            continue
        seen.add(url)
        proxies.append((no, url))

    # 代理不够时，排在后面没分到的勾选身份保留原代理；这些原代理不能再分给这批里的别人。
    # 去掉后代理更少、没分到的更多，反复算到稳定。有模板时人人都分得到，不存在这种情况
    taken = []
    while not templates:
        keep = {old[n]: n for n in targets[len(proxies):] if old[n]}
        hit = [(no, u) for no, u in proxies if u in keep]
        if not hit:
            break
        taken += [{"line": no, "proxy": mask_proxy(u), "owner": keep[u]} for no, u in hit]
        proxies = [(no, u) for no, u in proxies if u not in keep]
    taken.sort(key=lambda t: t["line"])
    proxies = [u for _, u in proxies]

    # 固定代理按顺序先分；剩下的身份轮流用各个模板，生成的地址在这批里不重复
    plan = [(n, u, False) for n, u in zip(targets, proxies)]
    if templates:
        used = set(proxies)
        for i, name in enumerate(targets[len(plan):]):
            tpl = templates[i % len(templates)]
            for _ in range(50):
                url = random_proxy(tpl, rotate_country=False)
                if url not in used:
                    break
            used.add(url)
            plan.append((name, url, True))
    results = []
    for name, url, rand in plan:
        row = {"name": name, "proxy": mask_proxy(url), "old": mask_proxy(old[name]), "rand": rand}
        if apply:
            try:
                set_proxy(name, url)
                row["ok"] = True
            except (OSError, ValueError, LookupError) as e:
                row.update(ok=False, message=str(e))
        results.append(row)
    return {
        "results": results,
        "unassigned": targets[len(plan):],   # 代理不够，没分到的身份（代理不变）
        "spare": max(0, len(proxies) - len(plan)),   # 身份不够，多出来没用上的固定代理
        "templates": len(templates),
        "locked": locked, "missing": missing, "bad": bad, "dup": dup, "taken": taken,
        "applied": apply,
    }


def _ensure_not_running(name: str) -> None:
    if identity_status(name)["status"] == "running":
        raise AlreadyRunning(f"身份「{name}」已经打开了")


IP_CHECK_TRIES = 100   # 当前 IP 不通时，最多换 100 个 sid；找到可用 IP 即停止。
# 每个 IP 最多两次 8 秒探测，给 100 次换 IP 留足时间；脚本执行仍用原来的看门狗。
OPEN_CHECK_MAX_SECONDS = (IP_CHECK_TRIES + 1) * 16 + 60


def _rotate_sid(proxy: str):
    """把 miyaip 代理里的 sid-<数字> 换成新随机数（换出口 IP）；没有 sid 返回 None（没法换）。"""
    if not _has_sid(proxy):
        return None
    return _SID_RE.sub(lambda m: m.group(1) + str(random.randint(100000, 999999)), proxy, count=1)


# miyaip 写 sid-<数字>，starryproxy 写 sessID-<数字>
_SID_RE = re.compile(r"((?:sid|sessID)-)\d+")


def _has_sid(proxy) -> bool:
    return bool(proxy and _SID_RE.search(proxy))


def ensure_claude_reachable(name: str, proxy: str, check=None):
    """打开窗口前：检测代理到 claude.ai 能不能连上，连不上就换 sid 重试，找到通的持久化并返回新代理。
    返回 (proxy, 说明, 出口)，出口是同一次请求顺带查到的（查不到为 None）。
    换满 IP_CHECK_TRIES 次还不通就抛 RuntimeError（不开死浏览器）。没 sid 可换时只测一次、不通就抛。"""
    check = check or (lambda: None)
    check()
    if os.environ.get("ZLS_SKIP_PROXY_CHECK") == "1":
        # 这条代理用 curl_cffi 测经常超时、浏览器里却 2 秒就过 CF（2026-12-09 实测）：
        # 跳过开窗前检查，直接开浏览器，让页面自己说话
        return proxy, "跳过开窗前代理检查（ZLS_SKIP_PROXY_CHECK=1）", None
    # 测浏览器实际走的那条路（网关域名换成 IP）；保存/返回的仍是身份原来的代理地址
    ok, info, exit_info = claude_reachable(browser_proxy(proxy), cancel_check=check)
    check()
    if ok:
        return proxy, f"连得上 claude.ai（{info}）", exit_info
    if not _has_sid(proxy):
        raise ProxyUnreachable(f"代理连不上 claude.ai（{info}），且没有 sid 可换")
    for i in range(1, IP_CHECK_TRIES + 1):
        check()
        proxy = _rotate_sid(proxy)
        ok, info, exit_info = claude_reachable(browser_proxy(proxy), cancel_check=check)
        check()
        if ok:
            set_proxy(name, proxy)  # 只保存已验证可用的代理，不在取消后继续修改。
            return proxy, f"换 sid 第 {i} 次连上 claude.ai（{info}）", exit_info
    raise ProxyUnreachable(f"换了 {IP_CHECK_TRIES} 个 sid 都连不上 claude.ai（{info}）")


def open_identity(name: str, confirm_no_proxy: bool = False, confirm_not_us: bool = False,
                  headless: bool = False, desktop: int = 0, task_id=None, cancelled=None) -> bool:
    name = validate_name(name)
    with _lock:
        lock = _open_locks.setdefault(name, threading.Lock())
    # 不把其它身份的网络检查锁住；同一身份则串行，避免重复检查、重复启动。
    while not lock.acquire(timeout=0.1):
        _check_open_request(name, task_id, cancelled)
    try:
        return _open_identity(name, confirm_no_proxy, confirm_not_us, headless, desktop, task_id, cancelled)
    finally:
        lock.release()


def _check_open_request(name, task_id=None, cancelled=None):
    if (cancelled is not None and cancelled()) or task_cancelled(name, task_id):
        if task_id:
            signal_task(name, "cancel", expected_id=task_id)
        raise TaskCancelled("启动已取消")


def _open_for_task(name, task_id, **options):
    try:
        return open_identity(name, task_id=task_id, **options)
    except AlreadyRunning:
        return False  # 确实由别处打开了，已入队的任务由它接手。
    except TaskCancelled:
        signal_task(name, "cancel", expected_id=task_id)
        raise
    except Exception as e:
        fail_queued_task(name, f"浏览器没有打开：{e}", expected_id=task_id)
        raise


def _open_identity(name, confirm_no_proxy, confirm_not_us, headless, desktop, task_id, cancelled):
    name = validate_name(name)
    check = lambda: _check_open_request(name, task_id, cancelled)
    check()
    _ensure_unlocked(name)
    proxy = load_meta(name).get("proxy")
    if not proxy and not confirm_no_proxy:
        raise NeedsConfirm("no_proxy", f"身份「{name}」没有配置代理")
    _ensure_not_running(name)
    # 打开前检测代理到 claude.ai 的连通性，连不上就换 sid（换出口 IP），持久化通的那个；
    # 同一个请求顺带拿到实际出口，支持地区都允许，未知/不支持地区需要确认。
    reach, exit_info = "没配代理，未检测", None
    started = time.monotonic()
    task_stage(name, "检测代理连通性和出口", expected_id=task_id)
    if proxy:
        proxy, reach, exit_info = ensure_claude_reachable(name, proxy, check=check)
    check()
    if not exit_info:  # 没配代理，或 trace 响应里没拿到 IP，才单独查出口
        try:
            exit_info = lookup_exit(browser_proxy(proxy))
        except ValueError as e:
            if os.environ.get("ZLS_SKIP_PROXY_CHECK") == "1":
                exit_info = {"ip": "", "region": "", "timezone": ""}
            else:
                raise ExitLookupFailed(f"查不到「{name}」的出口 IP，没有打开：{e}") from e
        check()
    task_stage(name, "代理连通性和出口检查", time.monotonic() - started, expected_id=task_id)
    if os.environ.get("ZLS_SKIP_PROXY_CHECK") == "1" and not exit_info.get("ip"):
        pass
    elif not supported_region(exit_info["region"]) and not confirm_not_us:
        where = exit_info["region"] or "未知国家"
        raise NeedsConfirm("not_us", f"「{name}」的出口 IP {exit_info['ip']} 在 {where}，不在 Claude 支持地区或无法识别", exit=exit_info)
    with _lock:
        check()
        _ensure_unlocked(name)
        _ensure_not_running(name)
        # 残留的命令文件（上次排了没执行到）会让启动器当成"带着已取消的任务启动"直接退出，手动打开也开不了（11-16）
        if drop_stale_command(name):
            print(f"{name}：清掉残留的 command.json（上次排了没执行到的命令）", flush=True)
        node = _remote(name)
        if node:
            # 多机：这个身份在成员机上，交给它在那台电脑上起浏览器（写一个开浏览器的请求，下一轮同步过去，0.5 秒左右）。
            # 代理检查、出口查询上面已经在这台做过了，结果一起带过去，那边不再查
            queued_id = task_id or ((task_status(name) or {}).get("id") if has_queued_job(name) else "")
            HUB.request_launch(name, exit_info=exit_info, headless=headless, desktop=desktop, task_id=queued_id or "")
            task_stage(name, f"交给成员机 {node} 打开浏览器", expected_id=task_id)
            return True
        # 每个身份一个独立进程，关掉浏览器窗口进程就退出；输出追加到 launch.log 方便排查（不覆盖上次的）。
        # 查到的出口交给启动器，省得它再查一遍
        log_path = identity_dir(name) / "launch.log"
        _trim_launch_log(log_path)
        with open(log_path, "a", encoding="utf-8") as log:
            log.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} 打开浏览器 =====\n")
            # 打开前的代理检查结果记下来，事后能确认每次打开都查过、查到了什么
            log.write(f"打开前代理检查：{reach}；出口 {exit_info['ip']} {exit_info['region'] or '?'}"
                      + ("（非支持地区或未知，已确认照开）" if not supported_region(exit_info["region"]) else "") + "\n")
            log.flush()
            queued_id = task_id or ((task_status(name) or {}).get("id") if has_queued_job(name) else "")
            _note_launch_mode(name, headless)
            _procs[name] = subprocess.Popen(
                launcher_command(name),
                cwd=HERE,
                stdout=log,
                stderr=subprocess.STDOUT,
                env={**os.environ, "PYTHONIOENCODING": "utf-8", "PANEL_EXIT_INFO": json.dumps(exit_info),
                     "PANEL_HEADLESS": "1" if headless else "0", "PANEL_DESKTOP": str(desktop),
                     "PANEL_TASK_ID": queued_id or "", "PANEL_TASK_LAUNCH": "1" if queued_id else "0",
                     "PANEL_SPAWNED_AT": str(time.time())},
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
    task_stage(name, "等待浏览器就绪", expected_id=task_id)
    return True


LAUNCH_LOG_MAX = 1 << 20   # launch.log 一直追加，超过 1MB 时只留最后 512KB


def _trim_launch_log(path: Path) -> None:
    try:
        if path.stat().st_size > LAUNCH_LOG_MAX:
            data = path.read_bytes()[-LAUNCH_LOG_MAX // 2:]
            path.write_bytes(data[data.find(b"\n") + 1:])   # 从整行开始
    except OSError:
        pass


def close_identity(name: str) -> dict:
    """关闭某身份的浏览器：给它下发 close_browser 脚本，在浏览器内部 context.close() 优雅关闭。
    这是在浏览器内部关的，和窗口在哪个虚拟桌面无关——点窗口 X 有时关不干净，用这个兜底。"""
    name = validate_name(name)
    if identity_status(name)["status"] != "running":
        raise RuntimeError("浏览器没开着")
    if _remote(name):
        # 多机：浏览器在成员机上，关闭脚本照样下发（同步过去由那边的浏览器执行），不在本机找进程
        queue_job(name, prepare_job("close_browser"), True)
        return {"ok": True}
    proc = _procs.get(name)
    if proc is None or proc.poll() is not None:
        # 面板这边没有活着的启动器：可能是面板重启过（启动器还在、照样能收关闭脚本），
        # 也可能启动器已经死了、浏览器成了孤儿（没人接关闭脚本，会一直显示运行中）——按命令行区分
        launchers, _ = _identity_processes(name)
        if not launchers:
            if not _kill_orphan_browsers(name):
                raise RuntimeError("启动器已退出，浏览器进程强杀后仍占着配置目录，稍后再试")
            return {"ok": True, "message": "启动器已不在，已强制关闭残留的浏览器进程"}
    queue_job(name, prepare_job("close_browser"), True)   # 有脚本在跑会报错，提示先取消
    return {"ok": True}


# ============ 人工介入：把某个身份的浏览器以有界面的方式交到用户手上 ============
# 2026-12-09 用户：「过程中，有一个可以打开浏览器人工介入的按钮，如果遇到问题我可以直接打开浏览器进行观测或者直接接手」。
# 套件里流程带起来的浏览器是无头的（ZLS_HEADLESS=1），出了问题什么都看不见。无头的浏览器变不成有界面的，所以：
#   - 没开着：直接有界面打开（会话恢复上次的页面，登录态都在）；
#   - 无头开着：取消它身上正在跑的脚本 → 优雅关掉 → 有界面重新打开（同一份浏览器数据，上次的页面会恢复）；
#   - 本来就是有界面开着：把窗口拉到用户当前所在的桌面。
# 有界面的浏览器照样接脚本：接手之后再点「开始 / 接着做」，流程就在这个看得见的窗口里跑，随时可以自己上手。
# 打开前的代理和出口检查同手动打开一样（要好几秒），所以放到后台线程里做，接口马上返回，进展用 takeover_status 查。
LAUNCH_MODE_FILE = "launch_mode.json"     # {"headless": 是不是无头, "at": 时刻}，每次起浏览器前写
TAKEOVER_FILE = "takeover.json"           # {"at": 时刻}：用户什么时候点了人工介入（批量开队看到它就停在这个母号上）
TAKEOVER_CLOSE_WAIT = 40                  # 等无头浏览器关掉最多这么多秒
_takeovers = {}                           # 身份名 -> {"state": running/done/failed, "message", "at"}


def _note_launch_mode(name: str, headless: bool) -> None:
    try:
        (identity_dir(name) / LAUNCH_MODE_FILE).write_text(
            json.dumps({"headless": bool(headless), "at": time.time()}), "utf-8")
    except OSError:
        pass


def launched_headless(name: str) -> bool:
    """开着的这个浏览器是不是无头起的。没有记录（这段代码装上之前起的）时按引擎的默认算"""
    try:
        return bool(json.loads((identity_dir(name) / LAUNCH_MODE_FILE).read_text("utf-8")).get("headless"))
    except (OSError, ValueError):
        return os.environ.get("ZLS_HEADLESS") == "1"


def identity_by_email(value: str) -> str:
    """身份名或邮箱 → 身份名（母号的身份名就是邮箱，改过名的按邮箱找）"""
    want = str(value or "").strip().lower()
    if not want:
        raise ValueError("要给身份名或邮箱")
    for item in list_identities():
        if want in (item["name"].lower(), str(item.get("email") or "").lower()):
            return item["name"]
    raise LookupError(f"没有身份「{value}」")


def takeover_status(name: str) -> dict:
    name = identity_by_email(name)
    state = dict(_takeovers.get(name) or {"state": "", "message": ""})
    running = identity_status(name)["status"] == "running"
    state.update(name=name, running=running, headless=bool(running and launched_headless(name)))
    return state


def takeover(name: str) -> dict:
    """人工介入（见上面的说明）。马上返回；实际的关 / 开在后台线程里做"""
    name = identity_by_email(name)
    load_meta(name)
    _ensure_unlocked(name)
    if _remote(name):
        raise RuntimeError(f"身份「{name}」在成员机上，这台电脑打不开它的浏览器")
    with _lock:
        if (_takeovers.get(name) or {}).get("state") == "running":
            return {"ok": True, "name": name, "message": _takeovers[name].get("message") or "正在打开"}
        _takeovers[name] = {"state": "running", "message": "正在准备", "at": time.time()}
    try:
        (identity_dir(name) / TAKEOVER_FILE).write_text(json.dumps({"at": time.time()}), "utf-8")
    except OSError:
        pass
    threading.Thread(target=_takeover, args=(name,), daemon=True, name=f"takeover-{name}").start()
    return {"ok": True, "name": name, "message": "正在把浏览器以有界面的方式打开"}


def _takeover(name: str) -> None:
    def say(message: str, state: str = "running") -> None:
        _takeovers[name] = {"state": state, "message": message, "at": time.time()}
        print(f"人工介入 {name}：{message}", flush=True)

    try:
        if identity_status(name)["status"] == "running":
            if not launched_headless(name):
                try:
                    from desktop_mover import move_browser_to_desktop
                    move_browser_to_desktop(None, str(profile_dir(name)), log=lambda m: None, timeout=5)
                except Exception as e:  # noqa: BLE001 - 拉不过来不算失败：窗口本来就在，任务栏里点得到
                    say(f"浏览器本来就是有界面开着的（窗口没拉到当前桌面：{type(e).__name__}，到任务栏里点它）", "done")
                    return
                say("浏览器本来就是有界面开着的，窗口已经拉到当前桌面", "done")
                return
            status = task_status(name) or {}
            if status.get("state") in ACTIVE_STATES:
                say("无头浏览器里正有脚本在跑：先取消它")
                signal_task(name, "cancel")
            say("正在关掉无头浏览器")
            deadline, asked = time.monotonic() + TAKEOVER_CLOSE_WAIT, False
            while identity_status(name)["status"] == "running":
                if not asked:
                    try:
                        close_identity(name)
                        asked = True
                    except RuntimeError:
                        pass          # 脚本还没停下来，关闭命令排不进去：等一下再试
                if time.monotonic() > deadline:
                    if not _kill_orphan_browsers(name):
                        raise RuntimeError(f"{TAKEOVER_CLOSE_WAIT} 秒了无头浏览器还没关掉，强制关也没成；先点「停止」再试")
                    break
                time.sleep(0.5)
            time.sleep(1)             # 让 Firefox 把会话文件写完、放开配置目录
        say("正在以有界面的方式打开浏览器（先检查代理和出口，要几秒）")
        open_identity(name, confirm_no_proxy=True, headless=False)
        say("浏览器已经以有界面的方式打开，上次的页面会恢复出来。可以直接在窗口里操作；"
            "处理完再点「开始」或「继续这一队」，流程就在这个窗口里接着跑", "done")
    except NeedsConfirm as e:
        say(f"没有打开：{e}（出口不在支持地区时不替你确认，先换代理）", "failed")
    except Exception as e:  # noqa: BLE001
        say(f"没有打开：{type(e).__name__}: {str(e)[:300]}", "failed")


def run_script(names: list, script: str, params: dict = None) -> list[dict]:
    """对多个身份执行同一个脚本：已打开的直接在它的浏览器里执行；没打开的按打开规则先打开，
    没配代理或出口不在支持地区的需要人工确认，就不自动打开，提示先手动打开"""
    if not names:
        raise ValueError("先勾选要执行脚本的身份")
    job = prepare_job(script, params)
    if job.get("backend"):
        module = load_script(script)
        def backend_one(raw):
            try:
                name = validate_name(raw)
                load_meta(name)
                if is_locked(name):
                    return {"name": name, "ok": False, "locked": True, "message": "已锁定，未执行"}
                return run_backend_job(name, job, module)
            except (ValueError, LookupError, RuntimeError, OSError) as e:
                return {"name": str(raw), "ok": False, "message": str(e)}
        with ThreadPoolExecutor(max_workers=8) as pool:
            return list(pool.map(backend_one, names))

    def one(name: str) -> dict:
        try:
            name = validate_name(name)
            load_meta(name)
            if is_locked(name):
                return {"name": name, "ok": False, "locked": True, "message": "已锁定，未执行"}
            running = identity_status(name)["status"] == "running"
            if not running and not job["auto_open"]:
                return {"name": name, "ok": True, "skipped": True, "message": "没打开，跳过"}
            task_id = queue_job(name, job, running)
        except (ValueError, LookupError, RuntimeError) as e:
            return {"name": name, "ok": False, "message": str(e)}
        if running:
            return {"name": name, "ok": True, "message": "已发送到打开着的浏览器"}
        try:
            _open_for_task(name, task_id)
        except Exception as e:
            return {"name": name, "ok": False, "message": str(e)}
        return {"name": name, "ok": True, "message": "正在打开浏览器，打开后执行"}

    # 每个身份打开前要查一次出口，并行查
    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(one, names))


def check_member_proxy(pid: str) -> dict:
    """代理管理里点「检测」：连一下这条代理看出口（和流程取用前测的是同一个办法），结果记到这条代理上"""
    import member_proxies
    import network
    from claude_regions import supported_region
    from identity_store import saved_proxy

    line = member_proxies.raw(pid)
    result = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "ok": False, "ip": "", "region": "", "why": ""}
    try:
        info = network.lookup_exit(saved_proxy(line))
        result.update(ip=info.get("ip") or "", region=info.get("region") or "")
        if supported_region(info.get("region")):
            result["ok"] = True
        else:
            result["why"] = f"出口在 {info.get('region') or '认不出的地区'}，不在支持地区"
    except Exception as e:
        result["why"] = "连不上（" + (str(e).splitlines()[0][:60] if str(e) else type(e).__name__) + "）"
    member_proxies.set_check(pid, result)
    return result


def _default_member_proxies() -> str:
    import member_proxies
    return "\n".join(member_proxies.pool())


# 脚本参数里写 "default_from": "<名字>" 的，弹框打开时用这里对应的函数算初始值
PARAM_DEFAULT_SOURCES = {
    "member_proxies": _default_member_proxies,     # 订阅流程的成员代理池里还没用完的（一行一条，带账号密码，只在本机面板里显示）
}


def _options_unfinished_teams() -> list:
    """开team车中断的队伍（下拉选项 [[值, 显示文字], …]）。每次现读 scripts/domain_fill.py 算，只读不改"""
    import importlib.util
    from task_runner import SCRIPTS_DIR

    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    spec = importlib.util.spec_from_file_location("_domain_fill_options", SCRIPTS_DIR / "domain_fill.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return [[t["value"], t["text"]] for t in module.unfinished_teams()]


def payment_ready(premium: int, standard: int) -> dict:
    """母号自动付款要的东西齐不齐（账单地址、一张能付这笔钱的卡）：现读 scripts/team_stage.py 算，只读、不占卡。
    返回 {"ready", "problems": [缺什么…], "price": 这些席位每月多少美元}"""
    import importlib.util
    from task_runner import SCRIPTS_DIR

    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    spec = importlib.util.spec_from_file_location("_team_stage_ready", SCRIPTS_DIR / "team_stage.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    plan = {"premium": max(0, int(premium)), "standard": max(0, int(standard))}
    problems = module.payment_problems(plan)
    if plan["premium"] + plan["standard"] < 2:
        problems.insert(0, "席位加起来至少要 2 个")
    # price：这一队两笔付款（先订阅 2 个标准席位、再升级到这些席位）合计大约多少，见 team_stage.pay_budget
    return {"ready": not problems, "problems": problems, "price": module.pay_budget(plan)}


def _options_suphive_pools() -> list:
    """suphive 上架能选的池子（平台的接入通道，下拉选项 [[connection_id, 名字], …]）：弹框打开时现向平台拉（只读）。
    平台没配、连不上时这一项算不出来，弹框里只剩「默认」"""
    return [[str(cid), f"{cid} · {name}"] for cid, name in platforms.get("suphive").pools()]


PARAM_OPTION_SOURCES = {
    "unfinished_teams": _options_unfinished_teams,
    "suphive_pools": _options_suphive_pools,
}


def script_defaults(script: str) -> dict:
    """脚本弹框里要动态带出来的初始值 {"values": {参数名: 值}}：只看脚本 PARAMS 里声明了 default_from 的参数，不执行脚本。
    某一项算不出来就跳过（弹框里那一项留空）"""
    from task_runner import SCRIPTS_DIR, script_info

    path = SCRIPTS_DIR / f"{script}.py"
    if not re.fullmatch(r"[A-Za-z0-9_]+", script or "") or not path.is_file():
        raise ValueError(f"没有这个脚本：{script}")
    values, options = {}, {}
    for p in script_info(path)["params"]:
        more = PARAM_OPTION_SOURCES.get(str(p.get("options_from") or ""))
        if more is not None:
            # 下拉框的动态选项（接在脚本里写死的那几项后面）
            try:
                options[p["name"]] = more()
            except Exception as e:
                print(f"脚本 {script} 的参数 {p['name']} 选项没算出来：{e!r}", flush=True)
        source = PARAM_DEFAULT_SOURCES.get(str(p.get("default_from") or ""))
        if source is None:
            continue
        try:
            values[p["name"]] = source()
        except Exception as e:
            print(f"脚本 {script} 的参数 {p['name']} 初始值没算出来：{e}", flush=True)
    return {"values": values, "options": options}


def launcher_dead(name: str) -> bool:
    """面板给这个身份起的启动器进程是不是已经退出了（没起过的不算）。给全局脚本的 ctx.wait_task 用。
    在成员机上的：启动器崩了由成员机自己判任务失败；这里只在那台成员机不在线时算「没了」，
    好让 wait_task 马上重开一次、重开时报「成员机不在线」，不干等到超时"""
    node = _remote(name)
    if node:
        return not HUB.online(node)
    proc = _procs.get(name)
    return proc is not None and proc.poll() is not None


def nodes_view() -> dict:
    """成员机页要显示的：本机和各台成员机的名额、开着几个、在不在线；分给各台的身份"""
    if HUB is None:
        return {"enabled": False}
    view = HUB.view()
    by_node = {}
    for name, node in sorted(HUB.where.items()):
        by_node.setdefault(node, []).append({"name": name, "running": HUB.running(name)})
    return {"enabled": True, **view, "identities": by_node}


def nodes_action(body: dict) -> dict:
    """成员机页上的操作：add（新增一台，回令牌）、set（名额 / 停用 / 备注）、token（换令牌）、remove、
    local_slots（本机名额）、assign（把某个身份固定到某台电脑，node 空 = 本机）"""
    if HUB is None:
        raise RuntimeError("成员机功能没开")
    action = str(body.get("action") or "")
    node = str(body.get("node") or "").strip()
    if action == "add":
        return {"ok": True, **HUB.add_node(node, int(body.get("slots") or 5), body.get("note") or "")}
    if action == "set":
        HUB.set_node(node, slots=body.get("slots"), enabled=body.get("enabled"), note=body.get("note"))
        return {"ok": True}
    if action == "token":
        return {"ok": True, "name": node, "token": HUB.new_token(node)}
    if action == "remove":
        if HUB.assigned(node):
            raise RuntimeError(f"成员机 {node} 上还分着 {len(HUB.assigned(node))} 个身份，先把它们挪走")
        HUB.remove_node(node)
        return {"ok": True}
    if action == "local_slots":
        HUB.set_local_slots(int(body.get("slots") or 0))
        return {"ok": True}
    if action == "assign":
        name = validate_name(body.get("name", ""))
        load_meta(name)
        HUB.assign(name, node)
        return {"ok": True}
    raise ValueError(f"不认识的操作：{action}")


def reopen_for_task(name: str, task_id: str) -> None:
    """启动器刚起来就退出了、任务还排着：重新打开一次浏览器，让它接着做这个任务"""
    _open_for_task(validate_name(name), task_id, confirm_no_proxy=True)


def run_script_on(name: str, script: str, params: dict = None, confirm_no_proxy: bool = False) -> dict:
    """给全局脚本用（ctx.run_script）：让一个身份的浏览器执行脚本，没开就先打开。马上返回任务 id，不等它跑完。
    和面板上勾选执行同一套规则：锁定的不执行；没配代理的要调用方明确 confirm_no_proxy；
    出口不在支持地区的不替用户确认，直接报错"""
    name = validate_name(name)
    load_meta(name)
    _ensure_unlocked(name)
    job = prepare_job(script, params)
    running = identity_status(name)["status"] == "running"
    task_id = queue_job(name, job, running)
    if not running:
        # ZLS_HEADLESS=1：全局脚本（登录/SSO/拉成员/上架）一律无头跑。有头时窗口初始化在
        # 某些机器/远程会话上会卡满 60 秒（2026-12-09 实测：同一份指纹无头 1.1s、有头三次全超时）。
        headless = os.environ.get("ZLS_HEADLESS") == "1"
        _open_for_task(name, task_id, confirm_no_proxy=confirm_no_proxy, headless=headless)
    return {"task_id": task_id, "opened": not running}


# ============ Cookie（「账号」弹框里的 Cookie 按钮） ============

COOKIE_WAIT = 30   # 浏览器开着时等写入脚本跑完的秒数，超时就让用户去看「脚本任务」列


def _local_profile_only(name: str, what: str) -> None:
    """要直接读写浏览器数据（profile）的功能：身份在成员机上的话这台没有它的浏览器数据，第 1 阶段先不支持"""
    node = _remote(name)
    if node:
        raise RuntimeError(f"「{name}」在成员机 {node} 上，它的浏览器数据在那台电脑，{what}暂不支持")


def cookie_view(name: str, domain: str) -> dict:
    """加载：读 cookies.sqlite 的副本，浏览器开不开都行（只读，锁定的也允许看）"""
    name = validate_name(name)
    load_meta(name)
    _local_profile_only(name, "加载 Cookie")
    domain = cookie_store.normalize_domain(domain)
    if not domain:
        raise ValueError("先填域名")
    cookies = cookie_store.read_cookies(profile_dir(name), domain)
    return {"domain": domain, "running": identity_status(name)["status"] == "running",
            "has_db": (profile_dir(name) / cookie_store.DB_NAME).is_file(),
            "cookies": cookies, "header": cookie_store.header_string(cookies)}


def write_cookies(name: str, domain: str, text: str, clear: bool = False) -> dict:
    """写入：没开浏览器直接写库（写前备份）；开着就交给浏览器里的 _cookies 脚本，等它跑完"""
    name = validate_name(name)
    load_meta(name)
    _ensure_unlocked(name)
    _local_profile_only(name, "写入 Cookie")
    domain = cookie_store.normalize_domain(domain)
    if clear and not domain:
        raise ValueError("要先清空就得填域名")
    cookies = cookie_store.parse(text, domain)
    what = cookie_store.summarize(cookies)
    with _lock:   # 打开浏览器的最后一步（起启动器进程）也在这把锁里，写库期间不会被打开
        running = identity_status(name)["status"] == "running"
        if not running:
            r = cookie_store.write_db(profile_dir(name), cookies, domain if clear else "")
            msg = f"已写入 {r['written']} 个 cookie（{what}）" + (f"，先清掉了原有的 {r['cleared']} 个" if clear else "")
            return {"ok": True, "mode": "file", "message": msg + "，下次打开浏览器生效"}
    # 浏览器开着：cookie 写进身份目录的临时文件，脚本读完就删（不放进任务参数，免得值留在 task.json 里）
    import_file = identity_dir(name) / "cookie_import.json"
    now = time.time()
    payload = {"cookies": [cookie_store.to_playwright(c, now) for c in cookies], "clear": domain if clear else ""}
    tmp = import_file.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), "utf-8")
    os.replace(tmp, import_file)
    try:
        task_id = queue_job(name, prepare_job("_cookies"), True)
    except Exception:
        import_file.unlink(missing_ok=True)
        raise
    partitioned = sum(1 for c in cookies if c.get("partitioned"))
    note = f"（{partitioned} 个分区 cookie 在运行中的浏览器里只能按普通 cookie 写）" if partitioned else ""
    deadline = time.monotonic() + COOKIE_WAIT
    while time.monotonic() < deadline:
        st = task_status(name) or {}
        if st.get("id") != task_id:
            break
        if st.get("state") == "done":
            return {"ok": True, "mode": "browser", "message": f"已写进运行中的浏览器，立即生效：{st.get('message', '')}{note}"}
        if st.get("state") in ("failed", "cancelled"):
            import_file.unlink(missing_ok=True)
            raise RuntimeError(f"写入失败：{st.get('message', '')}")
        time.sleep(0.3)
    return {"ok": True, "mode": "browser", "pending": True,
            "message": f"已发给运行中的浏览器（{what}），{COOKIE_WAIT} 秒内没跑完，结果看「脚本任务」列{note}"}


# ============ 生成随机身份/邮箱/代理的工具（自动注册、面板「随机生成」共用） ============


def _fill_proxy_template(tpl: str) -> str:
    """新身份代理：凭据里的 g 固定 US、sid 随机，as.miyaip.online 换成 179.253.232.20；兼容 {rand}/{country}。"""
    return random_proxy(tpl)


def _taken(items) -> set:
    """已占用的名字和邮箱（小写），新邮箱两样都不能撞"""
    return {v.lower() for i in items for v in (i["name"], i.get("email")) if v}


DOMAIN_MAX_ACCOUNTS = 9   # 同一个域名最多注册几个号，满了就换下一个域名


class DomainsFull(RuntimeError):
    """所有域名都已注册满 DOMAIN_MAX_ACCOUNTS 个"""


def _domain_counts(items) -> Counter:
    """每个域名下已有几个身份（邮箱以 email 字段为准，没有就看身份名）。
    自动注册失败的号会被删掉，所以这就是「已注册 + 正在注册」的数量。"""
    c = Counter()
    for i in items:
        e = (i.get("email") or i["name"] or "").lower()
        if "@" in e:
            c[e.rsplit("@", 1)[1]] += 1
    return c


def _pick_domain(counts: Counter) -> str:
    """随机取一个没满 DOMAIN_MAX_ACCOUNTS 个的域名；全满就抛 DomainsFull"""
    avail = {d.lower() for d in domains() if counts[d.lower()] < DOMAIN_MAX_ACCOUNTS}
    if not avail:
        raise DomainsFull(f"所有域名都已注册满 {DOMAIN_MAX_ACCOUNTS} 个，请在 config/domains.txt 里加新域名")
    for _ in range(2 * len(domains())):   # 不放回池子最多转两圈一定能抽到没满的
        d = random_domain()
        if d.lower() in avail:
            return d
        print(f"[panel] 域名 {d} 已有 {counts[d.lower()]} 个号（上限 {DOMAIN_MAX_ACCOUNTS}），跳过")
    return random.choice(sorted(avail))


def _unique_email(existing: set, counts: Counter = None) -> str:
    """不和已有身份重名的随机邮箱（= 身份名），existing 是 _taken() 给的小写集合，取到的会加进去。
    给了 counts（_domain_counts() 的结果）就跳过已满 DOMAIN_MAX_ACCOUNTS 个的域名，取到的域名计数 +1"""
    def gen():
        return random_email() if counts is None else f"{random_username()}@{_pick_domain(counts)}"
    for _ in range(50):
        name = gen()
        if name.lower() not in existing:
            break
    else:
        local, domain = gen().split("@", 1)
        name = f"{local}{random.randint(1000, 9999)}@{domain}"
    existing.add(name.lower())
    if counts is not None:
        counts[name.rsplit("@", 1)[1].lower()] += 1
    return name


def default_proxy_template() -> str:
    """给前端弹框预填的默认代理模板：拿最近一个带 sid 的身份代理，sid 换成 {rand}、去掉 http:// 前缀。
    不把密码写进代码，直接复用已有身份的代理。"""
    for item in reversed(list_identities()):   # 按创建时间升序，倒着取最近的
        p = item.get("proxy") or ""
        if _has_sid(p):
            p = _SID_RE.sub(r"\1{rand}", p)
            return re.sub(r"^[a-z0-9]+://", "", p)
    return ""


PROXY_TEMPLATES_FILE = HERE / "config" / "proxy_templates.json"


def proxy_templates() -> list:
    """自动注册弹框的模板下拉：config/proxy_templates.json（[{name, template}]，含密码、不进 git），
    再补一条「最近身份」推导的模板（和文件里重复就不补）"""
    items = []
    try:
        for t in json.loads(PROXY_TEMPLATES_FILE.read_text(encoding="utf-8-sig")):
            if isinstance(t, dict) and str(t.get("template") or "").strip():
                items.append({"name": str(t.get("name") or t["template"]), "template": t["template"].strip()})
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        print(f"[panel] 读 {PROXY_TEMPLATES_FILE.name} 失败：{e}")
    derived = default_proxy_template()
    if derived and all(t["template"] != derived for t in items):
        items.append({"name": "最近身份的代理", "template": derived})
    return items


def random_identity(proxy_template: str) -> dict:
    """面板「随机生成」：身份名 = 随机用户名@随机域名（不重名），代理按模板换随机 sid。
    模板为空时，拿最近建的、带 sid 的身份代理当模板"""
    items = list_identities()
    name = _unique_email(_taken(items), _domain_counts(items))
    tpl = (proxy_template or "").strip()
    if not tpl:
        for item in reversed(items):   # list_identities 按创建时间升序
            if _has_sid(item.get("proxy")):
                tpl = item["proxy"]
                break
    proxy = _fill_proxy_template(tpl) if tpl else ""
    if proxy:
        normalize_proxy(proxy)   # 模板格式不对就直接报错，不等到新建时
    return {"name": name, "proxy": proxy}


# ================= 自动注册（开关式） =================
# 开关打开后，按配置的并发数持续：生成随机邮箱 → 建身份(固定指纹) → 在它的持久化浏览器里跑纯注册脚本。
# 注册成功就保留身份（指纹 + sessionKey 都在 profile 里，再打开即登录态）；失败就删掉这个身份，不留垃圾号。
# 关掉开关后不再补新号，等在跑的收尾完就停。

AUTOREG_SCRIPT = "claude_register"
MAX_AUTOREG_THREADS = 10
_autoreg_lock = threading.Lock()
_autoreg = None

MAX_BATCH_CONCURRENCY = 10
_batch_lock = threading.Lock()
_batch = None


class AutoRegister:
    def __init__(self, threads, proxy_template, headless=False, desktop=0, hc_nocaptcha=False):
        self.threads = threads
        self.proxy_template = proxy_template
        self.hc_nocaptcha = hc_nocaptcha           # 弹框里勾了「hCaptcha 走打码平台」（默认不勾 = 浏览器里出码）
        self.headless = headless                   # 始终有头：无头会改变 canvas/dpr 指纹，和以后有头打开用号对不上
        self.desktop = desktop                     # 把窗口挪到第几个虚拟桌面（0/1=当前桌面不挪，2=桌面2…）
        self.started = time.time()
        self.on = True                             # 开关
        self.existing = _taken(list_identities())  # 查重（名字=邮箱）
        self.active = {}          # name -> 'register' / 'closing' / 'closing_fail'
        self.opening = {}
        self.task_ids = {}
        self.started_at = {}      # name -> 该任务当前阶段的开始时刻（monotonic），给看门狗算墙钟
        self.max_seconds = {}     # name -> 注册阶段的看门狗时限（注册脚本的 MAX_SECONDS，含页面加载后闲置的 2 分钟）
        self.result = {}          # name -> 注册脚本最终状态
        self.done, self.failed = [], []            # 成功保留的 / 失败删掉的（不含 IP 失败）
        self.ip_failed = []       # 打开前就因代理/出口 IP 失败的（见 _is_ip_failure），也删号，单独计数
        self.captcha_failed = []  # 浏览器内出码弹了选图题、按设定判失败的（见 CAPTCHA_FAIL_MARK），也删号，单独计数
        self.stopped = False      # 关掉且在跑的都收尾完

    def status(self):
        return {"on": self.on, "threads": self.threads, "headless": self.headless, "desktop": self.desktop,
                "hc_nocaptcha": self.hc_nocaptcha, "running": len(self.active), "done": len(self.done), "failed": len(self.failed),
                "ip_failed": len(self.ip_failed), "captcha_failed": len(self.captcha_failed), "stopped": self.stopped}


def start_autoreg(threads: int, proxy_template: str, headless: bool = True, desktop: int = 0,
                  hc_nocaptcha: bool = False) -> dict:
    global _autoreg
    threads = max(1, min(int(threads), MAX_AUTOREG_THREADS))
    prepare_job(AUTOREG_SCRIPT)   # 先校验注册脚本存在
    with _autoreg_lock:
        if _autoreg and not _autoreg.stopped:   # 已在跑：更新线程数并确保开着
            _autoreg.threads = threads
            if proxy_template.strip():
                _autoreg.proxy_template = proxy_template
            _autoreg.desktop = desktop
            _autoreg.hc_nocaptcha = hc_nocaptcha
            _autoreg.on = True
            return _autoreg.status()
        _autoreg = AutoRegister(threads, proxy_template, headless, desktop, hc_nocaptcha)
        threading.Thread(target=_run_autoreg, args=(_autoreg,), daemon=True, name="autoreg").start()
        return _autoreg.status()


def stop_autoreg() -> dict:
    with _autoreg_lock:
        if _autoreg:
            _autoreg.on = False
            for name, phase in list(_autoreg.active.items()):
                if phase == "opening":
                    signal_task(name, "cancel", expected_id=_autoreg.task_ids.get(name))
            return _autoreg.status()
    return {"on": False, "stopped": True, "running": 0, "done": 0, "failed": 0, "ip_failed": 0, "captcha_failed": 0}


def autoreg_status() -> dict:
    return _autoreg.status() if _autoreg else None


def _autoreg_delete(name: str) -> None:
    """失败的身份删掉（连指纹一起）。浏览器已关才删得掉。"""
    try:
        with _lock:
            delete_identity(name)
        threading.Thread(target=purge_deleted, daemon=True, name="purge").start()
    except Exception:
        pass


REGISTER_FAIL_LOG = HERE / "logs" / "register_failures.log"
_fail_log_lock = threading.Lock()


def _log_register_failure(name: str, reg: dict) -> None:
    """失败的号删掉前，把它的注册步骤日志追加到 logs/register_failures.log，方便事后看卡在哪一步。"""
    try:
        REGISTER_FAIL_LOG.parent.mkdir(parents=True, exist_ok=True)
        lines = [f"===== {time.strftime('%Y-%m-%d %H:%M:%S')}  {name} ====="]
        lines.append(f"message: {(reg or {}).get('message', '')}")
        for entry in (reg or {}).get("log", []):
            lines.append(f"  {entry}")
        with _fail_log_lock, open(REGISTER_FAIL_LOG, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n\n")
    except Exception:
        pass


def _run_autoreg(job: "AutoRegister"):
    pool = ThreadPoolExecutor(max_workers=MAX_AUTOREG_THREADS, thread_name_prefix="autoreg-open")
    try:
        _autoreg_loop(job, pool)
    finally:
        job.on = False
        pool.shutdown(wait=False, cancel_futures=True)
        job.stopped = True


def _autoreg_loop(job, pool):
    while job.on or job.active:
        # 开着才补新号：生成邮箱 → 建身份 → 打开 → 跑注册脚本
        # 每轮按现有身份重新统计各域名的号数（失败删掉的号会自动让出名额），同一域名满 DOMAIN_MAX_ACCOUNTS 个就跳过
        counts = _domain_counts(list_identities()) if job.on and len(job.active) < job.threads else None
        while job.on and len(job.active) < job.threads:
            try:
                name = _unique_email(job.existing, counts)
                create_identity(name, _fill_proxy_template(job.proxy_template))
                set_group(name, auto_group_today())   # 自动注册的进「自动注册 当天日期」分组，每天一个
            except DomainsFull as e:
                job.failed.append(f"({e}，自动注册已停止)")
                job.on = False   # 没域名可用，不再补新号，等在跑的收尾
                break
            except Exception as e:
                job.failed.append(f"(建号失败：{e})")
                break  # 建号持续失败时仍要巡检已启动的任务，不能在补号循环里忙等。
            try:
                prepared = prepare_job(AUTOREG_SCRIPT, {"hc_nocaptcha": job.hc_nocaptcha})
                job.max_seconds[name] = prepared.get("max_seconds") or TASK_MAX_SECONDS
                task_id = queue_job(name, prepared, False)
                job.task_ids[name] = task_id
                job.active[name] = "opening"
                job.started_at[name] = time.monotonic()
                job.opening[name] = pool.submit(_open_for_task, name, task_id, confirm_no_proxy=True,
                                                confirm_not_us=False, headless=job.headless,
                                                desktop=job.desktop, cancelled=lambda: not job.on)
            except Exception as e:
                fail_queued_task(name, f"没有打开：{e}")
                _log_register_failure(name, {"message": f"没有打开：{e}", "log": []})
                _autoreg_delete(name)   # 建了但没打开，删掉
                job.failed.append(name)
                job.active.pop(name, None)
                job.started_at.pop(name, None)
        # 看在跑的进展
        for name, phase in list(job.active.items()):
            if phase == "opening":
                future = job.opening[name]
                if not future.done():
                    if not job.on or time.monotonic() - job.started_at[name] > OPEN_CHECK_MAX_SECONDS:
                        signal_task(name, "cancel", expected_id=job.task_ids.get(name))
                    continue
                del job.opening[name]
                try:
                    future.result()
                except Exception as e:
                    job.result[name] = task_status(name) or {"message": str(e) or "启动已取消"}
                    _autoreg_settle(job, name, False, ip_failure=_is_ip_failure(e))
                    continue
                job.active[name] = phase = "register"
                job.started_at[name] = time.monotonic()
            # 看门狗：墙钟超限还没结束就强杀进程树兜底（防 page.evaluate 卡在 CDP 层无限挂），
            # taskkill /F 返回时进程已终止、文件句柄已释放，随即直接收尾（不能只 continue——否则每轮
            # 重杀、永远到不了 settle，名字出不了 active）。register 阶段判失败并删号；closing 阶段
            # 注册其实已成/已定，关浏览器卡住就按原结果收尾。
            started = job.started_at.get(name, 0)
            # 注册阶段用注册脚本的 MAX_SECONDS（含页面加载后闲置的 2 分钟），关浏览器阶段仍用默认值
            limit = job.max_seconds.get(name, TASK_MAX_SECONDS) if phase == "register" else TASK_MAX_SECONDS
            if started and time.monotonic() - started > limit:
                _kill_proc_tree(name)
                if phase == "register":
                    fail_queued_task(name, "启动或执行超时", expected_id=job.task_ids.get(name))
                    write_status(name, {**(task_status(name) or {}), "state": "failed",
                                        "message": f"超过 {limit // 60} 分钟未完成，看门狗强制终止（疑似卡死）",
                                        "updated": time.time()})
                    job.result[name] = task_status(name) or {"state": "failed"}
                    _autoreg_settle(job, name, False)
                else:
                    _autoreg_settle(job, name, phase == "closing")
                continue
            state = (task_status(name) or {}).get("state")
            running = identity_status(name)["status"] == "running"
            if phase == "register":
                # claude_register 不会停在 waiting，这里只认 done/failed/cancelled 或浏览器没了
                if state in ("done", "failed", "cancelled") or not running:
                    job.result[name] = task_status(name) or {"state": state}
                    success = state == "done"
                    if running:
                        queue_job(name, prepare_job("close_browser"), True)
                        job.active[name] = "closing" if success else "closing_fail"
                        job.started_at[name] = time.monotonic()   # 关浏览器另算一段墙钟
                    else:
                        _autoreg_settle(job, name, success)
            elif phase in ("closing", "closing_fail"):
                if not running:
                    _autoreg_settle(job, name, phase == "closing")
        time.sleep(1.5)
    job.stopped = True


# 注册脚本浏览器内出码弹题时的报错：「浏览器里没出 verify 的码（弹了选图题），按设定直接判失败」（claude_register._fallback）
CAPTCHA_FAIL_MARK = "（弹了选图题"   # 不带右括号：也认「（弹了选图题，F5 刷新后 120s 内没出码）」


def _autoreg_settle(job: "AutoRegister", name: str, success: bool, ip_failure: bool = False) -> None:
    if success:
        reg = job.result.get(name) or {}
        if reg:   # 把注册结果写回卡片（日志用现在的：关浏览器那几行是追加在后面的）
            write_status(name, {**reg, "message": (reg.get("message", "") + "（已自动关闭浏览器）"),
                                "log": (task_status(name) or {}).get("log") or reg.get("log") or []})
        # 把注册状态写进备注，列表里一眼能看到
        try:
            set_note(name, f"✅ 自动注册成功 · {time.strftime('%Y-%m-%d %H:%M')}")
        except Exception:
            pass
        job.done.append(name)
    else:
        reg = job.result.get(name) or {}
        _log_register_failure(name, reg)   # 删之前留下步骤日志
        _autoreg_delete(name)   # 失败即删
        if ip_failure:
            job.ip_failed.append(name)
        elif CAPTCHA_FAIL_MARK in (reg.get("message") or ""):
            job.captcha_failed.append(name)
        else:
            job.failed.append(name)
    del job.active[name]
    job.started_at.pop(name, None)
    job.task_ids.pop(name, None)
    job.result.pop(name, None)


# ============ 批量执行脚本（限制并发：同时只开/跑 N 个，跑完关掉本批开的、再开下一个）============


class BatchRun:
    """对一批身份执行同一个脚本，限制并发数。没打开的自动打开，跑完把【本批打开的】关掉释放内存
    （脚本写了 KEEP_OPEN = True 的不关，比如加入 team）；用户自己开着的不关。
    关浏览器本身也是一个任务、会覆盖卡片上的结果，所以关完把脚本的结果和日志写回去。"""

    def __init__(self, names, script, params, concurrency, targets=None):
        self.job = prepare_job(script, params)      # 先校验脚本+参数
        self.backend_module = load_script(script) if self.job.get("backend") else None
        self.targets = targets or {}                # 管理员脚本：管理员 -> 操作对象列表（见 admin_plan）
        self.title = self.job["title"]
        self.queue = list(names)
        self.total = len(names)
        self.concurrency = max(1, min(int(concurrency), MAX_BATCH_CONCURRENCY))
        self.active = {}        # name -> 'running' | 'closing'
        self.opening = {}       # name -> 启动检查的 Future；由调度线程统一收结果
        self.task_ids = {}
        self.started_at = {}    # name -> 当前阶段开始时刻（monotonic），给看门狗算墙钟
        self.opened = set()     # 本批自动打开的（跑完要关）
        self.result = {}        # name -> 脚本跑完时的 task 状态（关完浏览器写回卡片）
        self.done = []          # [{name, ok, message}]
        self.on = True
        self.stopped = False
        self.stop_reason = ""   # 脚本要求停掉这一批时的原因（task 状态带 stop_batch）

    def status(self):
        return {"on": self.on, "title": self.title, "total": self.total,
                "concurrency": self.concurrency, "queued": len(self.queue),
                "running": len(self.active),
                "done": sum(1 for d in self.done if d["ok"]),
                "failed": sum(1 for d in self.done if not d["ok"]),
                "stopped": self.stopped, "stop_reason": self.stop_reason}


def admin_plan(names) -> tuple[dict, str]:
    """管理员脚本：勾选的身份按分组换成该组的管理员执行，每个管理员只跑一次，勾选的组员（不含管理员自己）
    作为操作对象。返回 ({管理员: [{"name", "email"}, …]}, 跳过的说明)。没分组、组里没设管理员的跳过。"""
    admins = group_admins()
    plan, skipped = {}, Counter()
    for raw in names:
        try:
            name = validate_name(raw)
            load_meta(name)
        except (ValueError, LookupError):
            skipped["身份不存在"] += 1
            continue
        group = get_group(name)
        admin = admins.get(group) if group else None
        if not admin:
            skipped[f"「{group}」组没设管理员" if group else "没分组"] += 1
            continue
        targets = plan.setdefault(admin, [])
        if name == admin:
            continue
        if is_locked(name):
            skipped["已锁定"] += 1
            continue
        targets.append({"name": name, "email": get_email(name) or name})
    note = "、".join(f"{why} {n} 个" for why, n in skipped.items())
    if not plan:
        raise ValueError(f"勾选的身份都找不到管理员（{note}），先在分组列点 👑 给分组设管理员")
    return plan, (f"跳过：{note}" if note else "")


JOIN_SCRIPT = "claude_join_team"


def check_join_seats(names, concurrency=1, unassign=True) -> None:
    """「加入 team」开跑前查席位（10-30 用户要求）：勾选的身份按分组管理员分 team，每个 team 用管理员的登录态
    直接查一次（refresh_seats）。标准 + 高级都没有空位，或者席位不够，就整批不执行，抛 NoSeats 说明；
    没分组 / 组没设管理员 / 查不到的也不执行（查不了就没法保证有席位）。
    席位够不够（10-31 用户："我是1线程 是可以执行的 线程大于1才阻止"）：勾了「加入后改成无席位」（默认）的，
    每个号加入后马上把席位让出来，同一时刻最多占「同时在加入的个数」= min(并发, 要加入的个数) 个；
    没勾的加入后一直占着，要加入的个数（已经在 team 里的、锁定的不算）都得有空位"""
    teams, problems = {}, []
    for raw in names:
        try:
            name = validate_name(raw)
            load_meta(name)
        except (ValueError, LookupError):
            continue   # 身份不存在：批量里照常记失败
        if is_locked(name):
            continue   # 批量里会跳过
        try:
            teams.setdefault(_admin_of(name), []).append(name)
        except RuntimeError as e:
            problems.append(f"{get_email(name) or name}：{e}")
    if problems:
        raise NoSeats(f"有 {len(problems)} 个身份查不了席位：\n" + "\n".join(problems[:5])
                      + (f"\n…还有 {len(problems) - 5} 个" if len(problems) > 5 else ""))
    for admin, members in teams.items():
        group = get_group(members[0]) or "?"
        try:
            snap = refresh_seats(admin)
        except RuntimeError as e:
            raise NoSeats(f"「{group}」组查不了席位：{e}") from None
        joined = snap.get("members") or {}
        need = [n for n in members if (get_email(n) or n).lower() not in joined and n.lower() not in joined]
        if not need:
            continue   # 都已经在 team 里了
        free, detail = claude_web.free_seats(snap)
        if free is None:
            continue
        if free == 0:
            raise NoSeats(f"「{group}」组的 team 没有空闲席位（{detail}），不执行加入")
        if unassign:
            at_once = min(max(1, int(concurrency)), len(need))
            if at_once > free:
                raise NoSeats(f"「{group}」组并发 {at_once} 个同时加入，team 只有 {free} 个空闲席位（{detail}），不执行加入；"
                              f"并发改成 {free} 或更少（加入后会改成无席位、让出席位，一个个加不用那么多空位），或先腾出席位")
        elif len(need) > free:
            raise NoSeats(f"「{group}」组要加入 {len(need)} 个，team 只有 {free} 个空闲席位（{detail}），不执行加入；"
                          f"没勾「加入后改成无席位」，加入的号会一直占着席位。少勾一些，或先腾出席位")


def start_batch(names, script, params, concurrency) -> dict:
    global _batch
    names = [n for n in names if n]
    if not names:
        raise ValueError("先勾选要执行的身份")
    if script == JOIN_SCRIPT:   # 要几秒（每个 team 直接查一次），放在锁外；并发按 BatchRun 一样封顶
        conc = max(1, min(int(concurrency), MAX_BATCH_CONCURRENCY))
        check_join_seats(names, conc, bool((params or {}).get("unassign", True)))
    with _batch_lock:
        if _batch and not _batch.stopped:
            raise RuntimeError("已有一批在执行，先停止或等它结束")
        targets, note = {}, ""
        if prepare_job(script, params).get("admin"):
            targets, note = admin_plan(names)
            names = list(targets)
        _batch = BatchRun(names, script, params, concurrency, targets)
        threading.Thread(target=_run_batch, args=(_batch,), daemon=True, name="batch").start()
        return {**_batch.status(), "note": note}


def stop_batch() -> dict:
    """点「停止」：排队的不再执行（批量线程自己清），正在跑的也发取消（10-30 用户："点击停止 无法停止 还是在继续执行"，
    原来只停排队的，在跑的要等它跑完）。脚本在下一个停顿点（等待、出码轮询）退出，之后照常关浏览器收尾。
    脚本自己要求停批（stop_batch）时不走这里，在跑的照常跑完"""
    with _batch_lock:
        if _batch:
            _batch.on = False
            for name, phase in list(_batch.active.items()):
                if phase in ("opening", "running", "backend"):   # backend = 后端脚本，原来漏了，停止对它不起作用
                    try:
                        signal_task(name, "cancel", expected_id=_batch.task_ids.get(name))
                    except OSError:
                        pass
            return _batch.status()
    return {"on": False, "stopped": True}


def batch_status():
    return _batch.status() if _batch else None


def _drop_queue(job: "BatchRun", why: str) -> None:
    """停了以后排队的记成没执行、清空（只在批量线程里调，免得和补新的 pop 撞上），状态条上不再显示排队"""
    for n in job.queue:
        job.done.append({"name": n, "ok": False, "message": f"没执行：{why}"})
    job.queue.clear()


def _run_batch(job: "BatchRun"):
    if job.job.get("backend"):
        return _run_backend_batch(job)
    pool = ThreadPoolExecutor(max_workers=MAX_BATCH_CONCURRENCY, thread_name_prefix="batch-open")
    try:
        while (job.on and job.queue) or job.active:
            if not job.on and job.queue:
                _drop_queue(job, "批量已停止")
            # 补新：开到并发上限（停止后不再补，但已在跑的要收尾）
            while job.on and job.queue and len(job.active) < job.concurrency:
                name = job.queue.pop(0)
                task_id = None
                try:
                    name = validate_name(name)
                    load_meta(name)
                    if is_locked(name):
                        job.done.append({"name": name, "ok": False, "message": "已锁定，跳过"})
                        continue
                    running = identity_status(name)["status"] == "running"
                    one = job.job
                    if not running and not one.get("auto_open", True):
                        job.done.append({"name": name, "ok": True, "message": "没打开，跳过"})
                        continue
                    if name in job.targets:   # 管理员脚本：操作对象跟着参数走（已开着的老启动器也能读到）
                        one = {**one, "params": {**one.get("params", {}), "_targets": job.targets[name]}}
                    task_id = queue_job(name, one, running)
                    job.task_ids[name] = task_id
                    job.started_at[name] = time.monotonic()
                    if not running:
                        job.active[name] = "opening"
                        job.opening[name] = pool.submit(_open_for_task, name, task_id, cancelled=lambda: not job.on)
                    else:
                        job.active[name] = "running"
                    if not job.on:
                        signal_task(name, "cancel", expected_id=task_id)
                except (NeedsConfirm, ExitLookupFailed, RuntimeError, ValueError, LookupError, OSError) as e:
                    if task_id:
                        fail_queued_task(name, f"没有执行：{e}", expected_id=task_id)
                    job.active.pop(name, None)
                    job.started_at.pop(name, None)
                    job.done.append({"name": name, "ok": False, "message": str(e)})
            # 轮询在跑的
            for name in list(job.active):
                phase = job.active[name]
                if phase == "opening":
                    future = job.opening[name]
                    if not future.done():
                        if not job.on or time.monotonic() - job.started_at[name] > OPEN_CHECK_MAX_SECONDS:
                            signal_task(name, "cancel", expected_id=job.task_ids.get(name))
                        continue
                    del job.opening[name]
                    try:
                        if future.result():
                            job.opened.add(name)
                    except Exception as e:
                        job.done.append({"name": name, "ok": False, "message": str(e) or "启动已取消"})
                        del job.active[name]
                        job.started_at.pop(name, None)
                        continue
                    job.active[name] = phase = "running"
                    job.started_at[name] = time.monotonic()
                # 看门狗：墙钟超限就强杀进程树兜底（防脚本卡在 CDP 层无限挂），杀完直接收尾
                # （不能只 continue，否则每轮重杀、出不了 active）。强杀也会关掉这个浏览器，无需再发关闭脚本。
                # 脚本写了 MAX_SECONDS 的（比如 aka 上架要长时间重试）跑脚本这段用它，关浏览器那段仍用默认值
                started = job.started_at.get(name, 0)
                limit = (job.job.get("max_seconds") or TASK_MAX_SECONDS) if phase == "running" else TASK_MAX_SECONDS
                if started and time.monotonic() - started > limit:
                    _kill_proc_tree(name)
                    if phase == "running":
                        fail_queued_task(name, "启动或执行超时", expected_id=job.task_ids.get(name))
                        write_status(name, {**(task_status(name) or {}), "state": "failed",
                                            "message": f"超过 {limit // 60} 分钟未完成，看门狗强制终止（疑似卡死）",
                                            "updated": time.time()})
                        job.done.append({"name": name, "ok": False,
                                         "message": f"超过 {limit // 60} 分钟未完成，看门狗强制终止（疑似卡死）"})
                    else:   # 关浏览器卡住被强杀：脚本结果照样写回
                        _batch_restore(job, name)
                    del job.active[name]
                    job.started_at.pop(name, None)
                    continue
                running = identity_status(name)["status"] == "running"
                state = (task_status(name) or {}).get("state")
                if phase == "running":
                    if state in ("done", "failed", "cancelled") or not running:
                        ok = state == "done"
                        msg = (task_status(name) or {}).get("message", "") or ("浏览器中途关闭" if not running else state)
                        job.done.append({"name": name, "ok": ok, "message": msg})
                        # 脚本要求停掉这一批（比如 aka 出口 IP 容量满了、要换 IP）：排队的不再打开、不再执行
                        # 在跑的不打断，让它们跑完
                        if (task_status(name) or {}).get("stop_batch") and job.on:
                            job.on = False
                            job.stop_reason = f"{get_email(name) or name}：{msg}"   # 弹框里看得出是哪个号碰到的
                            print(f"批量「{job.title}」停止：{name} 的脚本要求停掉这一批（{msg[:120]}），"
                                  f"排队的 {len(job.queue)} 个不再执行", flush=True)
                            _drop_queue(job, msg)
                        # 本批开的关掉释放内存；脚本要求不关的（KEEP_OPEN）和用户自己开着的不关
                        # CLOSE_AFTER 的脚本启动器自己会关，面板不再另发关浏览器（免得重复关、消息里注明两次）
                        if running and name in job.opened and not job.job.get("keep_open") \
                                and not job.job.get("close_after"):
                            try:
                                job.result[name] = task_status(name) or {}
                                queue_job(name, prepare_job("close_browser"), True)
                                job.active[name] = "closing"
                                job.started_at[name] = time.monotonic()   # 关浏览器另算一段墙钟
                            except Exception:
                                del job.active[name]
                                job.started_at.pop(name, None)
                        else:
                            del job.active[name]
                            job.started_at.pop(name, None)
                elif phase == "closing":
                    if not running:
                        _batch_restore(job, name)
                        del job.active[name]
                        job.started_at.pop(name, None)
            for name in list(job.task_ids):
                if name not in job.active:
                    job.task_ids.pop(name, None)
            time.sleep(0.2)
    finally:
        job.on = False
        pool.shutdown(wait=False, cancel_futures=True)
        if job.queue:   # 停的时候已经没有在跑的，循环直接退出了
            _drop_queue(job, "批量已停止")
        job.stopped = True


def _run_backend_batch(job: "BatchRun"):
    """批量执行纯接口脚本：不创建浏览器进程，不做出口检查。"""
    pool = ThreadPoolExecutor(max_workers=job.concurrency, thread_name_prefix="batch-backend")
    futures = {}
    try:
        while (job.on and job.queue) or futures:
            if not job.on and job.queue:
                _drop_queue(job, "批量已停止")
            while job.on and job.queue and len(futures) < job.concurrency:
                raw = job.queue.pop(0)
                try:
                    name = validate_name(raw)
                    load_meta(name)
                    if is_locked(name):
                        job.done.append({"name": name, "ok": False, "message": "已锁定，跳过"})
                        continue
                    future = pool.submit(run_backend_job, name, job.job, job.backend_module)
                    futures[name] = future
                    job.active[name] = "backend"
                except (RuntimeError, ValueError, LookupError, OSError) as e:
                    job.done.append({"name": str(raw), "ok": False, "message": str(e)})
            for name, future in list(futures.items()):
                if not future.done():
                    continue
                try:
                    result = future.result()
                except Exception as e:
                    result = {"name": name, "ok": False, "message": str(e) or type(e).__name__}
                job.done.append(result)
                if result.get("stop_batch") and job.on:
                    job.on = False
                    job.stop_reason = f"{get_email(name) or name}：{result.get('message', '')}"
                    _drop_queue(job, result.get("message") or "脚本要求停止")
                futures.pop(name, None)
                job.active.pop(name, None)
            time.sleep(0.1)
    finally:
        job.on = False
        pool.shutdown(wait=False, cancel_futures=True)
        if job.queue:
            _drop_queue(job, "批量已停止")
        job.stopped = True


def _batch_restore(job: "BatchRun", name: str) -> None:
    """关浏览器的任务把卡片上的结果顶掉了：写回脚本跑完时的状态（同自动注册）。
    日志用现在的：脚本日志后面追加了关浏览器那几行。"""
    res = job.result.pop(name, None)
    if res:
        try:
            write_status(name, {**res, "message": (res.get("message", "") + "（已自动关闭浏览器）"),
                                "log": (task_status(name) or {}).get("log") or res.get("log") or []})
        except Exception:
            pass
    # 关浏览器的命令排上了、浏览器却先自己退出了（没执行到）：写回结果后 id 对不上，命令文件成了残留，
    # 留着会挡住这个号以后的任务和手动打开（11-16 eprice / kjackson）
    try:
        if identity_status(name)["status"] != "running":
            drop_stale_command(name)
    except Exception:
        pass


MAX_DELETE = 500


def delete_identities(names: list) -> list[dict]:
    """批量删除身份。锁定的、浏览器开着（含正在启动）的、自动注册还在用的、有脚本排队的都跳过，各自给出原因"""
    if not names:
        raise ValueError("先勾选要删除的身份")
    job = _autoreg
    # 自动注册正在用的身份（已建、还开着/在跑的）不能删；没建出来的还不存在，不用管
    in_use = {n.lower() for n in set(job.active)} if job and not job.stopped else set()
    if _batch and not _batch.stopped:   # 批量执行正在用的也不能删
        in_use |= {n.lower() for n in set(_batch.active)}
    results = []
    for raw in names:
        try:
            name = validate_name(raw)
            load_meta(name)
            if is_locked(name):
                raise RuntimeError("已锁定，不能删除")
            if name.lower() in in_use:
                raise RuntimeError("自动注册还在用它，等它结束再删")
            if (task_status(name) or {}).get("state") == "queued":
                raise RuntimeError("有脚本在排队，先取消")
            with _lock:   # 和打开浏览器互斥，免得刚检查完就被打开
                if identity_status(name)["status"] == "running":
                    raise RuntimeError("浏览器开着，先关闭再删")
                delete_identity(name)
                _procs.pop(name, None)
            results.append({"name": name, "ok": True})
        except (ValueError, LookupError, RuntimeError, OSError) as e:
            results.append({"name": str(raw), "ok": False, "message": str(e)})
    # 真正删文件放后台（profile 里文件多，删几十个身份要一会儿）
    if any(r["ok"] for r in results):
        threading.Thread(target=purge_deleted, daemon=True, name="purge").start()
    return results


# ================= 身份列表：缓存 + 增量 =================
# 身份上千个时，面板每 2 秒全量拉一次列表（2.5MB、2~3 秒）会把页面拖得很卡。现在：
# - task.json 也按身份目录的修改时间缓存（list_identities 已经按它缓存了其它文件）；
# - /api/identities/delta 只回上次之后变过的身份；有增删时才附完整名单；任务日志不随列表下发，
#   展开某一行时再用 /api/task/log 取（日志占了列表一大半体积）。

_TASK_CACHE = {}   # 身份名 -> (目录修改时间, task)


def cached_task(item: dict):
    name, mtime = item["name"], item.get("dir_mtime")
    hit = _TASK_CACHE.get(name)
    if hit and mtime is not None and hit[0] == mtime:
        return hit[1]
    task = task_status(name)
    _TASK_CACHE[name] = (mtime, task)
    return task


def identity_view(item: dict, with_log: bool = True) -> dict:
    status = identity_status(item["name"], cached=not with_log)
    task = cached_task(item)
    # 浏览器已经不在了，还显示"运行中/等待中"的任务是被中断的
    if task and status["status"] != "running" and task.get("state") in ("running", "waiting"):
        task = {**task, "state": "failed", "message": "浏览器已关闭，任务中断"}
    if task and not with_log:
        task = {k: v for k, v in task.items() if k != "log"}
        task["log_n"] = len((cached_task(item) or {}).get("log") or [])
    return {**item, "proxy_display": mask_proxy(item["proxy"]), "task": task, "platforms": platform_status(item),
            "seat": seat_status(item), "usage": usage_status(item), **status}


_DELTA_EPOCH = f"{os.getpid()}-{int(time.time())}"   # 面板每次启动不同，页面据此知道要全量重拉
_delta_lock = threading.Lock()
_delta = {"ver": 0, "members_ver": 0, "names": [], "sig": {}, "vers": {}, "views": {}}


def identities_delta(since: int, epoch: str) -> dict:
    """返回 since 之后变过的身份。sig = (身份数据, 浏览器状态)：身份数据里带目录修改时间，目录里任何文件变了、
    缓存到期重读出了不同内容（手动原地改的文件）、或浏览器开关了，都算变。"""
    if epoch != _DELTA_EPOCH:
        since = 0   # 页面拿的是上一次面板的版本号，全量给
    items = list_identities()
    names = [i["name"] for i in items]
    with _delta_lock:
        st = _delta
        for item in items:
            name = item["name"]
            status = identity_status(name, cached=True)
            sig = (item, status["status"], status.get("detail"), platform_status(item), seat_status(item),
                   usage_status(item))
            if st["sig"].get(name) != sig:
                st["ver"] += 1
                st["sig"][name], st["vers"][name] = sig, st["ver"]
                st["views"][name] = identity_view(item, with_log=False)
        if names != st["names"]:
            keep = set(names)
            for name in [n for n in st["sig"] if n not in keep]:
                for k in ("sig", "vers", "views"):
                    st[k].pop(name, None)
                _TASK_CACHE.pop(name, None)
            st["ver"] += 1
            st["members_ver"], st["names"] = st["ver"], names
        return {
            "epoch": _DELTA_EPOCH,
            "ver": st["ver"],
            "names": names if st["members_ver"] > since else None,   # 按创建时间从早到晚
            "items": [st["views"][n] for n in names if st["vers"].get(n, 0) > since],
        }


# ================= team 席位（每行的「套餐」按钮） =================
# team 的席位状态存在分组管理员（👑）目录的 team_seats.json。列表每行按邮箱从"自己分组的管理员"的快照里查出席位，
# 显示在「套餐」按钮上；点按钮弹出席位面板。
# - 查：10-30 用户同意"查席位也直接走接口"——用管理员的登录态不开浏览器直接查（claude_direct，refresh_seats），
#   打开席位面板时查一次，后台每 SEAT_EVERY 秒也查一遍各管理员的 team（新加入的号不用手动点就能显示席位、查用量）。
# - 改：点某种席位 = /api/seats 给管理员排席位脚本 scripts/claude_team_seat.py，在它的浏览器里改（不用勾选 → 选脚本 → 执行）。

SEAT_SCRIPT = "claude_team_seat"
SEAT_EVERY = 600
# 11-12 用户选的：管理员快照超过这么久没成功更新（管理员失效 / 一直查不到），就不再拿它判断成员有没有席位，
# 列表显示"席位数据过期"，后台也不再按它去查成员用量（不然被踢、失效的成员会一直被当成有席位查下去）
SEAT_STALE = 3600
_seat_cache = {"at": -1.0, "admins": {}, "seats": {}}
_seat_files = {}    # 管理员 -> (team_seats.json 修改时间, 内容)
_seat_locks = {}    # 管理员 -> 锁：同一个 team 同时只查一次
_seat_errors = {}   # 管理员 -> (时间, 原因, 失效记录 / None)：上次直接查失败；失效记录见 _dead_mark

# 登录失效（session）/ 没登录（no_login）不会自己好：记下当时的登录态，后台不再自动查这个号，
# 直到它重新登录（sessionKey 变了）或者在面板上手动查（11-12 用户选的）。网络、CF、其它错误照常重试
_DEAD_KINDS = ("session", "no_login")


def _dead_mark(name: str, err):
    """查失败后：是登录失效 / 没登录就返回 {mtime, key}（cookie 库修改时间、sessionKey 摘要），否则 None"""
    if getattr(err, "kind", None) not in _DEAD_KINDS:
        return None
    try:   # 先取修改时间再读 sessionKey：中间要是重新登录了，下次修改时间对不上会重读
        return {"mtime": claude_direct.login_stamp(name), "key": claude_direct.session_digest(name)}
    except Exception:
        return None


def _still_dead(name: str, mark) -> bool:
    """失效记录还成立（没重新登录过）。cookie 库没改过直接算成立；改过就读 sessionKey 比，没变顺手更新修改时间"""
    if not mark:
        return False
    try:
        stamp = claude_direct.login_stamp(name)
        if stamp == mark.get("mtime"):
            return True
        if claude_direct.session_digest(name) == mark.get("key"):
            mark["mtime"] = stamp
            return True
    except Exception:
        pass
    return False


def _seat_ctx():
    """(分组 -> 管理员, 管理员 -> 席位快照)。列表每 2 秒对上千个身份都要查，一秒内复用同一份"""
    now = time.monotonic()
    if now - _seat_cache["at"] > 1.0:
        admins, seats = group_admins(), {}
        for admin in set(admins.values()):
            try:
                mtime = (identity_dir(admin) / SEATS_FILE).stat().st_mtime_ns
            except (OSError, ValueError):
                continue
            hit = _seat_files.get(admin)
            if not hit or hit[0] != mtime:
                hit = _seat_files[admin] = (mtime, load_team_seats(admin))
            if hit[1]:
                seats[admin] = hit[1]
        _seat_cache.update(at=now, admins=admins, seats=seats)
    return _seat_cache["admins"], _seat_cache["seats"]


def seat_status(item: dict):
    """这个身份在自己 team 里的席位：{tier, role}；快照里没有它 = {absent: True}；没分组 / 组没管理员 / 还没查过 = None。
    快照超过 SEAT_STALE 没成功更新的，再带上 stale: True 和快照时间 updated"""
    admins, seats = _seat_ctx()
    snap = seats.get(admins.get(item.get("group") or ""))
    if not snap:
        return None
    updated = snap.get("updated") or 0
    extra = {"stale": True, "updated": updated} if time.time() - updated >= SEAT_STALE else {}
    members = snap.get("members") or {}
    for key in (item.get("email"), item["name"]):
        m = members.get((key or "").lower())
        if m:
            return {"tier": m.get("tier"), "role": m.get("role"), **extra}
    return {"absent": True, **extra}


def seat_info(name: str) -> dict:
    """席位面板要的：这个身份所在 team 的席位快照（不带成员名单）、它自己的席位、管理员浏览器上的任务进度"""
    name = validate_name(name)
    load_meta(name)
    group = get_group(name)
    admin = group_admins().get(group) if group else None
    out = {"name": name, "group": group, "admin": admin}
    if admin:
        snap = load_team_seats(admin)
        if snap:
            members = snap.pop("members", None) or {}
            out["member"] = members.get((get_email(name) or name).lower()) or members.get(name.lower())
        out["snapshot"] = snap
        task = task_status(admin) or {}
        out["task"] = {k: task.get(k) for k in ("id", "script", "title", "state", "message")}
        out["admin_running"] = identity_status(admin)["status"] == "running"
    return out


def _admin_of(name: str) -> str:
    """身份所在分组的管理员，没有就报错（说清楚怎么设）"""
    group = get_group(name)
    if not group:
        raise RuntimeError("没分组，找不到管理员：先移进分组，再给分组设管理员（分组列点 👑）")
    admin = group_admins().get(group)
    if not admin:
        raise RuntimeError(f"「{group}」组还没设管理员：在分组列点 👑 设置")
    return admin


def refresh_seats(admin: str) -> dict:
    """不开浏览器，用管理员的登录态直接查 team 席位（经代理约 5 秒），存进它的 team_seats.json（和席位脚本存的同一份）。
    只读，锁定的管理员也查。失败抛 RuntimeError，原因记进 _seat_errors"""
    asked = time.time()
    with _seat_locks.setdefault(admin, threading.Lock()):
        snap = load_team_seats(admin) or {}
        if snap.get("updated", 0) >= asked:   # 等锁的时候别的请求（后台轮询 / 另一个弹框）刚查完，直接用
            return snap
        try:
            get = claude_direct.getter(admin)
            # org 和席位脚本一样：账号配置里的 org_uuid，其次上次查到的，再不行从它的组织里挑 team
            org = load_account(admin).get("org_uuid") or snap.get("org") or claude_web.team_org(get)
            if not org:
                raise RuntimeError("定不了是哪个 team（管理员账号配置里没有 org_uuid，它的组织里也挑不出唯一一个 team）")
            snap, _ = claude_web.team_seat_state(get, org)
        except RuntimeError as e:   # 含 claude_direct.DirectError
            _seat_errors[admin] = (time.time(), f"直接查管理员 {admin} 的 team 失败：{e}", _dead_mark(admin, e))
            raise RuntimeError(_seat_errors[admin][1]) from None
        _seat_errors.pop(admin, None)
        save_team_seats(admin, snap)
        return snap


def seat_query(name: str) -> dict:
    """席位面板打开 / 点刷新：直接走接口查这个身份所在 team 的席位，返回和 seat_info 一样的东西"""
    name = validate_name(name)
    load_meta(name)
    refresh_seats(_admin_of(name))
    return seat_info(name)


def seat_run(name: str, tier: str) -> dict:
    """在身份所在分组的管理员浏览器里执行席位脚本：tier 空 = 只查状态（直接查失败时的退路），否则把这个身份改成这种席位。
    管理员没开会自动打开（开了不关）。返回任务 id，席位面板拿它等结果"""
    name = validate_name(name)
    load_meta(name)
    tier = str(tier or "").strip()
    if tier and is_locked(name):
        raise RuntimeError("这个号已锁定，先解锁再改席位")
    admin = _admin_of(name)
    if is_locked(admin):
        raise RuntimeError(f"管理员 {admin} 已锁定，先解锁")
    job = prepare_job(SEAT_SCRIPT)
    # 席位名直接用接口里的（面板按钮传的），不走下拉框选项的校验
    job["params"] = {**job.get("params", {}), "tier": tier,
                     "_targets": [{"name": name, "email": get_email(name) or name}]}
    running = identity_status(admin)["status"] == "running"
    task_id = queue_job(admin, job, running)
    if not running:
        try:
            _open_for_task(admin, task_id)
        except Exception as e:
            raise RuntimeError(f"管理员 {admin} 的浏览器没能自动打开：{e}，先手动打开它") from None
    return {"ok": True, "admin": admin, "task_id": task_id, "opening": not running}


# ================= claude.ai 用量（有席位的号，不开浏览器直接查） =================
# 10-30 用户要求"有套餐的显示使用额度，直接用接口查、不开浏览器、不要 CF 和打码"：claude_direct 用号自己的登录态
# （profile 里的 cookie）和代理，伪装 Firefox 直接 GET /api/organizations/{org}/usage（只能查自己，所以每个号各查一次）。
# 后台每分钟查一遍分组名包含「操作台」且有席位的号，并发 30（席位来自分组管理员的快照，见 seat_status），结果记在内存、
# 存一份到 config/claude_usage.json（重启后先显示上次的），显示在「5h 用量」列；点那一格马上重查。其它分组不自动轮询。

# 2026-12-01 用户定：「面板展示的用量 5h·周 从ccmax获取数据 并且把从本地获取的逻辑都屏蔽掉 都走3方平台获取」。
# 所以上面这套本地直接查 claude.ai 的做法屏蔽掉（USAGE_LOCAL = False）：后台不再逐个号去查、点那一格也不查、
# 以前存的 claude_usage.json 不读不显示。「用量 5h·周」列改用外部平台（ccmax）拉回来的数据，见下面 platform_usage。
# 代码留着没删，改回 True 就是原来的做法。席位（「套餐」列）不是用量，仍然用管理员的登录态直接查，不受这个开关影响。
USAGE_LOCAL = False
USAGE_EVERY = 60
USAGE_CONCURRENCY = 30
USAGE_POLL_GROUP_SUBSTR = "操作台"   # 后台自动轮询只覆盖分组名包含这个子串的身份（操作台、操作台1、操作台33 等）
USAGE_FILE = HERE / "config" / "claude_usage.json"
_usage = {}            # 身份名 -> {at, five, week, scoped, extra, error, error_kind, error_at}
_usage_busy = set()    # 正在查的
_usage_lock = threading.Lock()


def _load_usage() -> None:
    try:
        data = json.loads(USAGE_FILE.read_text("utf-8"))
        if isinstance(data, dict):
            _usage.update(data)
    except (OSError, ValueError):
        pass


def _save_usage() -> None:
    tmp = USAGE_FILE.with_suffix(".tmp")
    try:
        with _usage_lock:
            tmp.write_text(json.dumps(_usage, ensure_ascii=False), "utf-8")
        os.replace(tmp, USAGE_FILE)
    except OSError as e:
        print(f"存用量缓存失败：{e}", flush=True)


def _has_seat(item: dict) -> bool:
    """管理员快照里有席位（高级 / 标准）。快照过期的不算——管理员查不到了，不知道现在还有没有"""
    s = seat_status(item)
    return bool(s and not s.get("stale") and s.get("tier") and s["tier"] != "unassigned")


def _usage_poll_group(group) -> bool:
    """后台自动轮询是否覆盖这个分组：分组名包含「操作台」。无分组或其它组名不轮询。"""
    return USAGE_POLL_GROUP_SUBSTR in (group or "")


def _usage_fields(d: dict) -> dict:
    """/usage 的返回 → 面板要的：5 小时、7 天（百分比 0~100 + 重置时间）、按模型单独算的周额度、超额付费开没开"""
    def win(w):
        return {"pct": w.get("utilization"), "reset": w.get("resets_at")} if isinstance(w, dict) else None
    scoped = [{"name": ((l.get("scope") or {}).get("model") or {}).get("display_name") or "按模型",
               "pct": l.get("percent"), "reset": l.get("resets_at")}
              for l in d.get("limits") or [] if isinstance(l, dict) and l.get("kind") == "weekly_scoped"]
    for key, label in (("seven_day_opus", "Opus"), ("seven_day_sonnet", "Sonnet")):
        if win(d.get(key)) and all(s["name"] != label for s in scoped):
            scoped.append({"name": label, **win(d[key])})
    return {"five": win(d.get("five_hour")), "week": win(d.get("seven_day")), "scoped": scoped,
            "extra": bool((d.get("extra_usage") or {}).get("is_enabled"))}


def query_usage(name: str) -> dict:
    """直接走接口查一个号的用量（两三秒），记进 _usage 并返回。失败保留上次的数字、记下原因"""
    name = validate_name(name)
    with _usage_lock:
        if name in _usage_busy:
            raise RuntimeError("正在查，稍等")
        _usage_busy.add(name)
    try:
        item = {"name": name, "email": get_email(name), "group": get_group(name)}
        admins, seats = _seat_ctx()
        snap = seats.get(admins.get(item["group"] or "")) or {}
        org = load_account(name).get("org_uuid") or snap.get("org") or claude_direct.org_of(name)
        try:
            if not org:
                raise claude_direct.DirectError("http", "不知道是哪个 team（账号配置里没有 org_uuid）")
            entry = {"at": time.time(), **_usage_fields(claude_direct.get(name, f"/api/organizations/{org}/usage"))}
        except claude_direct.DirectError as e:
            prev = {k: v for k, v in (_usage.get(name) or {}).items() if not k.startswith("error") and k != "dead"}
            entry = {**prev, "error": str(e), "error_kind": e.kind, "error_at": time.time()}
            dead = _dead_mark(name, e)
            if dead:
                entry["dead"] = dead
        with _usage_lock:
            _usage[name] = entry
        return entry
    finally:
        with _usage_lock:
            _usage_busy.discard(name)


def _five_reset(entry: dict) -> float:
    """5 小时额度的重置时间（时间戳），没有是 0"""
    try:
        return datetime.fromisoformat(((entry or {}).get("five") or {}).get("reset") or "").timestamp()
    except ValueError:
        return 0


def _usage_due(name: str, now: float) -> bool:
    """该查了：离上次查（成功或失败）满 USAGE_EVERY 秒；或者 5 小时额度在上次查之后重置了（过 20 秒再查，
    不然列表上倒计时显示「已重置」、百分比还是重置前的，最多要等 1 分钟）"""
    e = _usage.get(name) or {}
    last = max(e.get("at", 0), e.get("error_at", 0))
    return now - last >= USAGE_EVERY or last < _five_reset(e) <= now - 20


def usage_status(item: dict):
    """列表里显示的用量：现在有席位（高级 / 标准）的号。
    没席位的不再自动查；保留上次 5 小时窗口，到点显示已重置，不把旧百分比当成新额度。
    登录失效 / 没登录的只给 dead: True（失效记录本身不发给页面）；席位快照过期的带 seat_stale。
    USAGE_LOCAL 关着时（现在）：不看本地查的，直接用外部平台记的用量（platform_usage）"""
    if not USAGE_LOCAL:
        return platform_usage(item)
    entry = _usage.get(item["name"])
    if not entry:
        return None
    if entry.get("dead"):
        entry = {**{k: v for k, v in entry.items() if k != "dead"}, "dead": True}
    if _has_seat(item):
        return entry
    reset = _five_reset(entry)
    if not reset and not entry.get("dead"):
        return None
    s = seat_status(item) or {}
    return {**entry, "no_seat": True, "seat_stale": bool(s.get("stale")), "reset_elapsed": bool(reset) and reset <= time.time()}


def _run_usage_poller() -> None:
    """后台直接走接口查：只轮询分组名包含「操作台」的身份。先刷新这些组管理员的 team 席位（每 SEAT_EVERY 秒），再查其中有席位的号的用量。手动点用量格仍可查任意号。
    USAGE_LOCAL 关着时（现在）只做前一半（席位），不查任何号的用量"""
    if USAGE_LOCAL:
        _load_usage()
    pool = ThreadPoolExecutor(max_workers=USAGE_CONCURRENCY)
    while True:
        try:
            now = time.time()
            admins, seats = _seat_ctx()
            poll_admins = {admin for group, admin in admins.items() if _usage_poll_group(group)}
            # 管理员登录失效 / 没登录的不再自动查（重新登录或面板上手动刷新才查），快照过了 SEAT_STALE 就算过期
            stale = [a for a in poll_admins
                     if now - max((seats.get(a) or {}).get("updated", 0), (_seat_errors.get(a) or (0,))[0]) >= SEAT_EVERY
                     and not _still_dead(a, (_seat_errors.get(a) or (0, "", None))[2])]
            if stale:
                list(pool.map(lambda a: _quiet(refresh_seats, a), stale))
            # 成员同理：失效的跳过，手动点那一格还能查；其它分组不进入自动队列
            due = [i["name"] for i in list_identities()
                   if _usage_poll_group(i.get("group"))
                   and _has_seat(i) and i["name"] not in _usage_busy and _usage_due(i["name"], now)
                   and not _still_dead(i["name"], (_usage.get(i["name"]) or {}).get("dead"))] if USAGE_LOCAL else []
            if due:
                list(pool.map(lambda n: _quiet(query_usage, n), due))
                _save_usage()
        except Exception as e:   # 兜底：轮询线程不能死
            print(f"后台查席位 / 用量出错：{e!r}", flush=True)
        time.sleep(15)


def _quiet(fn, *args):
    try:
        return fn(*args)
    except Exception as e:
        print(f"{fn.__name__} {args[0] if args else ''} 失败：{e}", flush=True)


# ================= 外部平台状态 =================
# 号上架到的外部平台（platforms/，第一个是 ccmax.club，配置在 secrets.ini 的 [platform.<名>]）：
# 后台线程按各平台 poll_seconds 拉一次平台上全部号的状态，存在内存里；列表按邮箱（不分大小写）对上身份，
# 显示在「平台状态」列，状态变了的行走增量接口推给页面。平台连不上、登录失败只记在概况里（页面顶上显示），
# 不影响面板别的功能。上架、重新登录是脚本（scripts/ccmax_onboard.py、ccmax_relogin.py），手动执行。

_PLATFORMS = {}       # 名 -> Platform 实例（启动时按 secrets.ini 建，改配置要重启面板）
_plat_status = {}     # 名 -> {小写邮箱: [状态 dict]}
_plat_by_email = {}   # 各平台合并后的 {小写邮箱: [状态 dict]}；更新时整个换掉，读的时候不用加锁
_plat_summary = {}    # 名 -> 概况（页面顶上那一行）
_plat_wake = threading.Event()   # 页面点「刷新」时叫醒轮询线程


def platform_status(item: dict) -> list:
    """这个身份在各平台上的状态（按邮箱和目录名对），没上架的平台不出现"""
    out, seen = [], set()
    for key in {k.lower() for k in (item.get("email"), item["name"]) if k}:
        for s in _plat_by_email.get(key, ()):
            if (s["platform"], s["account_id"]) not in seen:
                seen.add((s["platform"], s["account_id"]))
                out.append(s)
    return sorted(out, key=lambda s: (s["platform"], s["account_id"]))


def platform_usage(item: dict):
    """这个身份在外部平台上记的用量 → 「用量 5h·周」列要的样子：
    {"five": {"pct", "reset"(ISO)}, "week": {…}, "scoped": [...], "platform": 平台名, "account": 平台账号 ID}。
    现在只有 ccmax 这一类平台给用量（platforms.ccmax.Ccmax._usage）。没上架、平台没给的返回 None。
    同一个号有几条记录时：先挑没归档、状态正常的，再挑配置节叫 ccmax 的（S1）。
    平台上是异常 / 已停用 / 已归档的不显示——平台早就不调度它了，数字停在出事那会儿（10-30 用户定的口径）。
    不带「什么时候拉的」：那个每分钟都变，带上的话每一行每分钟都要重推给页面；页面从平台概况里看拉取时间"""
    best = None
    for s in platform_status(item):
        if not s.get("usage"):
            continue
        rank = (bool(s.get("archived")), s.get("level") != "ok", s["platform"] != "ccmax", s["platform"], str(s["account_id"]))
        if best is None or rank < best[0]:
            best = (rank, s)
    if best is None or best[1].get("archived") or best[1].get("level") in ("bad", "off"):
        return None
    s = best[1]
    u = s["usage"]
    iso = lambda ts: datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds") if ts else ""
    win = lambda w: {"pct": w.get("pct"), "reset": iso(w.get("reset"))} if w else None
    return {"five": win(u.get("five")), "week": win(u.get("week")),
            "scoped": [{"name": x.get("name"), "pct": x.get("pct"), "reset": iso(x.get("reset"))} for x in u.get("scoped") or []],
            "platform": s["platform"], "account": str(s["account_id"])}


def _poll_platform(p) -> None:
    global _plat_by_email
    old = _plat_summary.get(p.name) or {}
    now = time.strftime("%H:%M:%S")
    try:
        accounts = p.list_accounts()
    except Exception as e:
        msg = str(e)[:200] or type(e).__name__
        if msg != old.get("error"):
            print(f"平台「{p.name}」拉状态失败：{msg}", flush=True)
        _plat_summary[p.name] = {**old, "name": p.name, "label": p.label, "error": msg, "checked_at": now}
        return
    by = {}
    for acc in accounts:
        d = acc.to_dict()
        for e in acc.emails:
            by.setdefault(e, []).append(d)
    _plat_status[p.name] = by
    merged = {}
    for m in _plat_status.values():
        for e, lst in m.items():
            merged.setdefault(e, []).extend(lst)
    _plat_by_email = merged
    mine = {v.lower() for i in list_identities() for v in (i["name"], i.get("email")) if v}
    levels = platforms.base.LEVELS
    counts = Counter((a.label, a.level) for a in accounts)
    _plat_summary[p.name] = {
        "name": p.name, "label": p.label, "error": "", "total": len(accounts),
        # [[文字, 颜色等级, 个数], …]，按 正常 → 黄 → 红 → 灰 排
        "counts": sorted(([lab, lev, n] for (lab, lev), n in counts.items()),
                         key=lambda x: (levels.index(x[1]) if x[1] in levels else 9, -x[2])),
        "not_in_panel": sum(1 for a in accounts if not any(e in mine for e in a.emails)),
        "updated_at": now, "checked_at": now,
    }


def _run_platform_poller() -> None:
    next_at = {}
    while True:
        force = _plat_wake.is_set()
        _plat_wake.clear()
        for name, p in _PLATFORMS.items():
            if force or time.monotonic() >= next_at.get(name, 0):
                try:
                    _poll_platform(p)
                except Exception as e:   # 兜底：轮询线程不能死
                    print(f"平台「{name}」轮询出错：{e!r}", flush=True)
                next_at[name] = time.monotonic() + p.poll_seconds
        _plat_wake.wait(max(1.0, min(next_at.values()) - time.monotonic()))


def platforms_view() -> list:
    return [_plat_summary.get(name) or {"name": name, "label": p.label, "pending": True}
            for name, p in _PLATFORMS.items()]


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if proxy_inventory.handle(self, HERE):
            return
        if not self._trusted():
            return
        url = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if self.path == "/":
            self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/api/identities":
            self._json(200, [identity_view(i) for i in list_identities()])
        elif url.path == "/api/identities/delta":
            try:
                since = int(q.get("since") or 0)
            except ValueError:
                since = 0
            self._json(200, identities_delta(since, q.get("epoch", "")))
        elif url.path == "/api/task/log":
            try:
                self._json(200, task_status(validate_name(q.get("name", ""))))
            except ValueError as e:
                self._json(400, {"error": str(e)})
        elif self.path == "/api/scripts":
            self._json(200, list_scripts())
        elif self.path == "/api/member_proxies":
            # 代理管理：成员代理池里每一条（密码打码）和使用记录
            import member_proxies
            self._json(200, member_proxies.public())
        elif self.path == "/api/cards/ledger":
            # 扣款总账：每一笔付款（哪张卡、哪个账号、多少钱）和按卡的汇总
            import card_store
            rows = card_store.ledger()
            self._json(200, {"rows": rows, "cards": card_store.ledger_summary(rows)})
        elif url.path == "/api/takeover":
            try:
                self._json(200, takeover_status(q.get("name") or ""))
            except LookupError as e:     # 这个母号还没有身份（还没注册）：不是出错，只是没有浏览器可开
                self._json(404, {"error": str(e)})
            except ValueError as e:
                self._json(400, {"error": str(e)})
        elif url.path == "/api/payment/ready":
            # 母号自动付款前的检查：账单地址填全没有、卡库里有没有能付这些席位的卡（套件的开队页面拿它提示缺什么）
            try:
                self._json(200, payment_ready(int(q.get("premium") or 0), int(q.get("standard") or 0)))
            except ValueError as e:
                self._json(400, {"error": str(e)})
        elif self.path == "/api/cards":
            # 卡号管理：列表里没有完整卡号和 CVC（card_store.public）。fallback = 卡号管理是空的时候付款页会用的那张
            # （config/secrets.ini 的 [team_billing]）的末 4 位，没有是空
            import card_store
            import secrets_store
            old = re.sub(r"\D", "", secrets_store.get("team_billing", "card_number") or "")
            self._json(200, {"cards": card_store.list_public(), "fallback": old[-4:]})
        elif url.path == "/api/task/global":
            # 全局脚本（GLOBAL = True，不用勾选身份）最近一次执行的状态和日志
            try:
                # 不带 script：正在跑的全局脚本（不带日志），首页的进度条每 2 秒问一次
                # instance：多实例脚本（团队轮换）的哪一份，普通脚本不带
                self._json(200, global_status(q["script"], q.get("instance", "")) if q.get("script") else global_running())
            except ValueError as e:
                self._json(400, {"error": str(e)})
        elif url.path == "/rotate":
            # 团队轮换的总览页（单独一个窗口）：列出所有在轮换的队伍，点某一队看详情和日志
            self._send(200, ROTATE_PAGE.read_bytes(), "text/html; charset=utf-8")
        elif url.path == "/nodes":
            # 成员机页（多机）：各台在不在线、开着几个、名额，新增成员机拿令牌
            self._send(200, NODES_PAGE.read_bytes(), "text/html; charset=utf-8")
        elif url.path == "/api/nodes":
            self._json(200, nodes_view())
        elif url.path == "/api/task/instances":
            # 多实例脚本的所有实例（在跑的和结束了还没清掉的），不带日志
            try:
                self._json(200, global_instances(q.get("script", "")))
            except ValueError as e:
                self._json(400, {"error": str(e)})
        elif url.path == "/api/flow/log":
            # 某个实例这次执行的完整运行日志（logs/domain_flow/ 下的文件），从 offset 字节往后读，给总览页跟着看
            try:
                self._json(200, flow_log_tail(q.get("script", ""), q.get("instance", ""), q.get("offset", "0")))
            except ValueError as e:
                self._json(400, {"error": str(e)})
        elif url.path == "/api/script/defaults":
            # 脚本弹框的动态初始值（比如订阅流程的「成员代理」带出还没用完的）
            try:
                self._json(200, script_defaults(q.get("script", "")))
            except ValueError as e:
                self._json(400, {"error": str(e)})
        elif self.path == "/api/autoreg/status":
            self._json(200, autoreg_status())
        elif self.path == "/api/task/batch/status":
            self._json(200, batch_status())
        elif self.path == "/api/defaults":
            self._json(200, {"proxy_template": default_proxy_template(), "proxy_templates": proxy_templates(),
                             "domains": len(domains()),
                             "desktops": desktop_count()})
        elif self.path == "/api/groups":
            self._json(200, list_groups())
        elif self.path == "/api/group/admins":
            self._json(200, group_admins())
        elif url.path == "/api/seats":
            try:
                self._json(200, seat_info(q.get("name", "")))
            except (ValueError, LookupError) as e:
                self._json(400, {"error": str(e)})
        elif self.path == "/api/platforms":
            self._json(200, platforms_view())
        elif url.path == "/api/cookies":
            try:
                self._json(200, cookie_view(q.get("name", ""), q.get("domain", "")))
            except LookupError as e:
                self._json(404, {"error": str(e)})
            except (ValueError, OSError, sqlite3.DatabaseError) as e:
                self._json(400, {"error": f"读取失败：{e}"})
        else:
            self._json(404, {"error": "不存在的地址"})

    def do_POST(self):
        if proxy_inventory.handle(self, HERE):
            return
        if not self._trusted():
            return
        # 只接受 JSON：别的网站发不了带这个头的跨域请求，防止被网页偷偷调用
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            return self._json(415, {"error": "只接受 application/json"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if self.path == "/api/identities":
                with _lock:
                    self._json(201, create_identity(body.get("name", ""), body.get("proxy")))
            elif self.path == "/api/proxy":
                with _lock:
                    name = validate_name(body.get("name", ""))
                    _ensure_unlocked(name)
                    self._json(200, set_proxy(name, body.get("proxy")))
            elif self.path == "/api/proxy/batch":
                with _lock:
                    self._json(200, batch_proxies(body.get("names"), body.get("text", ""), bool(body.get("apply"))))
            elif self.path == "/api/proxy/test":
                self._json(200, check_proxy(body.get("proxy", "")))
            elif self.path == "/api/random":
                self._json(200, random_identity(body.get("proxy", "")))
            elif self.path == "/api/open":
                open_identity(
                    body.get("name", ""),
                    confirm_no_proxy=bool(body.get("confirm_no_proxy")),
                    confirm_not_us=bool(body.get("confirm_not_us")),
                )
                self._json(200, {"ok": True})
            elif self.path == "/api/close":
                self._json(200, close_identity(body.get("name", "")))
            elif self.path == "/api/takeover":
                self._json(200, takeover(body.get("name", "")))
            elif self.path == "/api/account":
                with _lock:
                    name = validate_name(body.get("name", ""))
                    _ensure_unlocked(name)
                    save_account(name, body.get("data"))
                self._json(200, {"ok": True})
            elif self.path == "/api/note":
                # 备注只是给人看的标注，不碰账号本身，锁定的身份也允许改
                name = validate_name(body.get("name", ""))
                self._json(200, {"ok": True, "note": set_note(name, body.get("note"))})
            elif self.path == "/api/group":
                # 把一批身份移到某分组（分组只是标注，锁定的也允许）；空分组名 = 移出分组
                names = body.get("names") or []
                if not isinstance(names, list) or len(names) > MAX_DELETE:
                    raise ValueError("身份列表不对")
                group = body.get("group", "")
                for raw in names:
                    try:
                        set_group(validate_name(raw), group)
                    except (ValueError, LookupError):
                        pass
                self._json(200, {"ok": True, "groups": list_groups()})
            elif self.path == "/api/group/new":
                register_group(body.get("group", ""))
                self._json(200, {"ok": True, "groups": list_groups()})
            elif self.path == "/api/seats":
                # 每行「套餐」按钮：在分组管理员的浏览器里改这个号的席位（tier 空 = 用浏览器查，直接查失败时的退路）
                self._json(200, seat_run(body.get("name", ""), body.get("tier", "")))
            elif self.path == "/api/seats/query":
                # 席位面板打开 / 点刷新：用管理员的登录态直接走接口查，不开浏览器
                self._json(200, seat_query(body.get("name", "")))
            elif self.path == "/api/usage" and not USAGE_LOCAL:
                # 点「用量」那一格：用量现在取自外部平台，不再本地直接查。叫醒平台轮询线程马上拉一次
                #（拉完列表自己会更新），先把手头的数据回给页面
                name = validate_name(body.get("name", ""))
                _plat_wake.set()
                item = next((i for i in list_identities() if i["name"] == name), {"name": name})
                self._json(200, platform_usage(item) or {"error": "外部平台上没有这个号的用量（没上架，或者平台上是异常 / 停用 / 已归档）"})
            elif self.path == "/api/usage":
                # 点「5h 用量」那一格：马上直接走接口重查这个号的用量
                entry = query_usage(body.get("name", ""))
                _save_usage()
                self._json(200, entry)
            elif self.path == "/api/group/admin":
                # 设 / 取消分组管理员（只是标注谁来执行管理员脚本，锁定的也允许设）；name 空 = 取消这个组的
                with _lock:
                    self._json(200, {"ok": True, "admins": set_group_admin(body.get("group", ""), body.get("name", ""))})
            elif self.path == "/api/email":
                with _lock:
                    name = validate_name(body.get("name", ""))
                    _ensure_unlocked(name)
                    self._json(200, {"ok": True, "email": set_email(name, body.get("email"))})
            elif self.path == "/api/lock":
                with _lock:
                    self._json(200, toggle_lock(body.get("name", ""), bool(body.get("locked"))))
            elif self.path == "/api/task/run":
                names = body.get("names") or []
                if not isinstance(names, list) or len(names) > 100:
                    raise ValueError("身份列表不对")
                self._json(200, {"results": run_script(names, body.get("script", ""), body.get("params"))})
            elif self.path == "/api/member_proxies":
                # 代理管理：action = add（text 一行一条）/ toggle / note / move / delete / check（测出口）
                import member_proxies
                action, pid = body.get("action"), str(body.get("id") or "")
                extra = {}
                if action == "add":
                    extra["added"] = member_proxies.add(body.get("text") or "")
                elif action == "toggle":
                    member_proxies.set_enabled(pid, bool(body.get("enabled")))
                elif action == "note":
                    member_proxies.set_note(pid, body.get("note") or "")
                elif action == "move":
                    member_proxies.move(pid, int(body.get("step") or 0))
                elif action == "delete":
                    member_proxies.delete(pid)
                elif action == "check":
                    extra["check"] = check_member_proxy(pid)
                else:
                    raise ValueError("不认识的操作")
                self._json(200, {**member_proxies.public(), **extra})
            elif self.path == "/api/cards":
                # 卡号管理：action = add / update / delete / move。卡号、CVC 只进不出（列表里不带）
                import card_store
                action, card_id = body.get("action"), str(body.get("id") or "")
                if action == "add_many":
                    # 批量加卡：一行一张「卡号｜MM/YY｜CVC」（12-05 用户）。结果只回末 4 位和行号，不回卡号
                    result = card_store.add_many(body.get("text"), body.get("label"), body.get("balance"))
                    self._json(200, {"cards": card_store.list_public(), "result": result})
                    return
                if action == "add":
                    card_store.add(body)
                elif action == "update":
                    card_store.update(card_id, body)
                elif action == "delete":
                    if not card_store.delete(card_id):
                        raise ValueError("没有这张卡（可能已经删了）")
                elif action == "move":
                    card_store.move(card_id, int(body.get("step") or 0))
                else:
                    raise ValueError("不认识的操作")
                self._json(200, {"cards": card_store.list_public()})
            elif self.path == "/api/task/global":
                # 全局脚本：不用勾选身份，直接在面板进程里跑；cancel=true 是取消正在跑的
                # instance：多实例脚本（团队轮换）的哪一份；启动时不用带（实例名取自它声明的那个参数）
                instance = str(body.get("instance") or "")
                if body.get("cancel"):
                    self._json(200, {"ok": cancel_global_job(body.get("script", ""), instance)})
                elif body.get("forget"):
                    # 把已经结束的一份从总览里清掉（只删它的状态文件，运行日志文件还在）
                    self._json(200, {"ok": forget_global(body.get("script", ""), instance)})
                elif body.get("update"):
                    # 运行中改参数：只认脚本里标了 live 的
                    self._json(200, {"changed": update_global_params(body.get("script", ""), body.get("params"), instance)})
                else:
                    self._json(200, start_global_job(body.get("script", ""), body.get("params"),
                                                     services={"run_script": run_script_on, "launcher_dead": launcher_dead, "reopen": reopen_for_task,
                                                               **({"place": HUB.place} if HUB is not None else {})}))
            elif self.path == "/api/task/batch":
                # 批量执行（限制并发）：on=true 开始，on=false 停止
                if body.get("on"):
                    names = body.get("names") or []
                    if not isinstance(names, list) or len(names) > MAX_DELETE:
                        raise ValueError("身份列表不对")
                    try:
                        conc = int(body.get("concurrency", 3) or 3)
                    except (TypeError, ValueError):
                        conc = 3
                    self._json(200, start_batch(names, body.get("script", ""), body.get("params"), conc))
                else:
                    self._json(200, stop_batch())
            elif self.path == "/api/delete":
                names = body.get("names") or []
                if not isinstance(names, list) or len(names) > MAX_DELETE:
                    raise ValueError("身份列表不对")
                self._json(200, {"results": delete_identities(names)})
            elif self.path == "/api/autoreg":
                # 开关：on=true 开始/继续自动注册，on=false 停止
                if body.get("on"):
                    try:
                        desktop = int(body.get("desktop", 0) or 0)
                    except (TypeError, ValueError):
                        desktop = 0
                    self._json(200, start_autoreg(body.get("threads", 3), body.get("proxy", ""),
                                                  headless=bool(body.get("headless", False)),
                                                  desktop=desktop, hc_nocaptcha=bool(body.get("hc_nocaptcha", False))))
                else:
                    self._json(200, stop_autoreg())
            elif self.path == "/api/cookies":
                try:
                    self._json(200, write_cookies(body.get("name", ""), body.get("domain", ""),
                                                  body.get("text", ""), bool(body.get("clear"))))
                except (OSError, sqlite3.DatabaseError) as e:
                    self._json(409, {"error": f"写入失败：{e}"})
            elif self.path == "/api/platforms/refresh":
                _plat_wake.set()   # 叫醒轮询线程马上拉一次（拉完列表自己会更新）
                self._json(200, {"ok": True})
            elif self.path == "/api/nodes":
                self._json(200, nodes_action(body))
            elif self.path in ("/api/task/continue", "/api/task/cancel"):
                name = validate_name(body.get("name", ""))
                action = self.path.rsplit("/", 1)[1]
                if action == "continue":
                    _ensure_unlocked(name)   # 取消是止损动作，锁着也允许
                signal_task(name, action)
                self._json(200, {"ok": True})
            else:
                self._json(404, {"error": "不存在的地址"})
        except Locked as e:
            self._json(423, {"error": str(e), "code": "locked"})
        except NoSeats as e:
            self._json(409, {"error": str(e), "code": "no_seats"})
        except NeedsConfirm as e:
            self._json(428, {"error": str(e), "code": e.code, **e.extra})
        except ExitLookupFailed as e:
            self._json(502, {"error": str(e), "code": "exit_failed"})
        except LookupError as e:
            self._json(404, {"error": str(e)})
        except RuntimeError as e:
            self._json(409, {"error": str(e)})
        except ValueError as e:
            self._json(400, {"error": str(e)})

    @staticmethod
    def _identity_view(item: dict) -> dict:
        return identity_view(item)   # 逻辑挪到模块级 identity_view（带 task 缓存），这里留个名字兼容

    def _trusted(self) -> bool:
        """只认本机地址的 Host，防止 DNS 重绑定"""
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        if host in ("127.0.0.1", "localhost"):
            return True
        self._json(403, {"error": "forbidden"})
        return False

    def _json(self, code: int, data) -> None:
        self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        try:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionError, OSError):
            # 浏览器刷新/切走/取消 fetch 时会在响应写完前断开连接（WinError 10053/10054），
            # 往已关闭的 socket 写会抛错；这不是 bug，忽略即可，别把 traceback 刷进日志
            pass

    def log_message(self, *args):
        pass


def main():
    parser = argparse.ArgumentParser(description="Camoufox 身份面板")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-open", action="store_true", help="不自动打开面板网页")
    parser.add_argument("--node-port", type=int, default=0, help="成员机接口的端口（默认用 config/nodes.json 里的，没有就 8766）")
    args = parser.parse_args()

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    threading.Thread(target=purge_deleted, daemon=True, name="purge").start()   # 清掉上次没删完的
    # 成员机总管（多机，12-07）：别的电脑上的 node_worker.py 连它领成员任务。挂到 task_runner 上，
    # identity_store.is_running 等遇到在成员机上的身份就问它。端口起不来（被占用）只打一行，面板照常用、成员全在本机跑
    global HUB
    try:
        import node_hub
        import task_runner
        HUB = node_hub.NodeHub(HERE, local_running=lambda: sum(1 for p in list(_procs.values()) if p.poll() is None),
                               log=lambda m: print(m, flush=True))
        if args.node_port:
            HUB.conf["port"] = args.node_port
        HUB.start()
        task_runner.NODE_HOOK = HUB
    except Exception as e:
        HUB = None
        print(f"成员机接口没起来（成员全在本机跑）：{type(e).__name__}: {e}", flush=True)
    try:
        _PLATFORMS.update(platforms.configured())
    except Exception as e:
        print(f"读平台配置失败，不显示平台状态：{e}")
    if _PLATFORMS:
        threading.Thread(target=_run_platform_poller, daemon=True, name="platforms").start()
        print("平台状态：" + "、".join(f"{p.label}（每 {p.poll_seconds} 秒）" for p in _PLATFORMS.values()))
    threading.Thread(target=_run_usage_poller, daemon=True, name="usage").start()
    url = f"http://127.0.0.1:{args.port}"
    print(f"身份面板：{url}   按 Ctrl+C 退出")
    if not args.no_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
