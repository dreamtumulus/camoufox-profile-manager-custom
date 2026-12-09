"""脚本框架：scripts/ 目录下每个 .py 文件是一个脚本，面板下拉框里选中后在身份的浏览器里执行。

脚本写法（详见 scripts/example.py）：
    TITLE = "链接授权"        # 下拉框里显示的名字。不写（或空字符串）就不在面板显示，代码里按文件名照样能调
    AUTO_OPEN = False         # 可选：身份没打开时跳过，不自动打开（默认 True）
    KEEP_OPEN = True          # 可选：批量执行时自动打开的浏览器跑完不关（默认 False：跑完关掉释放内存）
    CLOSE_AFTER = True        # 可选：不管单个还是批量、浏览器是不是自己开的，跑完（成功/失败/取消）都关掉浏览器
    GLOBAL = True             # 可选：全局脚本。和身份无关，不用勾选身份就能执行，在面板进程里跑；
                              # ctx 只有 param / log / sleep（没有 page、account），日志在执行后的弹框里看
    ADMIN = True              # 可选：管理员脚本。勾选的身份按分组换成该组的管理员执行（每组一次），
                              # 勾选的组员作为操作对象：ctx.param("_targets") = [{"name": 身份名, "email": 邮箱}, …]
    PARAMS = [               # 可选：执行前面板会弹框让你填这些参数
        {"name": "url", "label": "授权链接", "type": "text", "default": ""},
        {"name": "times", "label": "次数", "type": "int", "default": 1},
    ]
    def run(ctx):             # ctx 是下面的 TaskContext
        ctx.page.goto(ctx.param("url"))   # 取执行时填的参数
        return "完成说明"      # 显示在面板上
    抛出的异常带 stop_batch = True 属性时：这个身份判失败，批量执行时面板停掉这一批（排队的不再执行）。

面板把要执行的脚本写进 identities/<名称>/command.json，身份的启动器每 0.5 秒看一次，取到就执行，
进度写进 task.json 给面板显示；continue、cancel 两个空文件分别表示"继续"和"取消"。
"""

import ast
import importlib.util
import json
import os
import random
import re
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path
from contextlib import contextmanager

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from identity_store import get_email, identity_dir, is_locked, load_account, totp_code

PROJECT_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = PROJECT_DIR / "scripts"
_VENV_DIR = PROJECT_DIR / ".venv"
_SCRIPT_NAME = re.compile(r"^[A-Za-z0-9_-]+$")
ACTIVE_STATES = ("queued", "running", "waiting")
# 面板进程里的成员机总管（node_hub.NodeHub）。挂在这里是因为本模块不会被 _drop_project_modules 重新加载，
# identity_store 每次脚本执行都会重新加载，挂在它上面会丢。浏览器启动器进程、成员机上一直是 None
NODE_HOOK = None
LOG_KEEP = 200   # 卡片上的任务日志：新任务接在旧日志后面追加（不覆盖），只留最近这么多行
_MISSING = object()
_identity_locks = {}
_identity_locks_guard = threading.Lock()


def _patch_humanize_sleep() -> None:
    """camoufox 0.5.10b2 模拟鼠标移动时，等待时间是「预定时刻 − 现在」算出来的，机器忙的时候会算成负数，
    直接交给 time.sleep 就报 ValueError: sleep length must be non-negative，整个点击失败。
    12-01 lucascarter@hilx8yq.yachts（点 Join team）、12-02 info@art-go-notes.org（选 Team）各撞上一次，流程都因此停了。
    这里把它的 sleep 包一层：负数按 0 算。包升级后要是自己修了，这层也不碍事"""
    try:
        from camoufox import _humanize_playwright as hp
    except Exception:
        return
    for cls in list(vars(hp).values()):
        orig = getattr(cls, "__dict__", {}).get("sleep") if isinstance(cls, type) else None
        if orig is None or getattr(orig, "_clamped", False):
            continue

        def sleep(self, ms, _orig=orig):
            return _orig(self, ms if ms > 0 else 0)
        sleep._clamped = True
        cls.sleep = sleep


_patch_humanize_sleep()


class TaskCancelled(Exception):
    pass


class BrowserClosed(Exception):
    pass


class TaskBusy(RuntimeError):
    pass


def _pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        return bool(kernel.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))) and code.value == 259
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


@contextmanager
def task_lock(name):
    """面板线程与浏览器进程共用的短临界区；进程退出时 OS 自动释放文件锁。"""
    with _identity_locks_guard:
        local = _identity_locks.setdefault(name, threading.Lock())
    with local:
        path = identity_dir(name) / "task.lock"
        with open(path, "a+b") as handle:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            end = time.monotonic() + 5
            while True:
                try:
                    handle.seek(0)
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() >= end:
                        raise RuntimeError("任务状态正忙，请稍后重试")
                    time.sleep(0.01)
            try:
                yield
            finally:
                handle.seek(0)
                if os.name == "nt":
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle, fcntl.LOCK_UN)


def _files(name: str) -> dict:
    d = identity_dir(name)
    return {"command": d / "command.json", "status": d / "task.json", "continue": d / "continue", "cancel": d / "cancel"}


def _write(path: Path, data) -> None:
    # 先写临时文件再原子替换。Windows 上面板/监控同时在读 task.json 时，os.replace 偶尔会被
    # 拒绝（WinError 5），重试几次即可，避免把已成功的任务误报成失败。
    tmp = path.with_suffix(f".{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        for _ in range(20):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                time.sleep(0.05)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _script_path(script: str) -> Path:
    path = SCRIPTS_DIR / f"{script}.py"
    if not _SCRIPT_NAME.match(script or "") or not path.is_file():
        raise ValueError(f"没有这个脚本：{script}")
    return path


def script_info(path: Path) -> dict:
    """从源码里读 TITLE / AUTO_OPEN / KEEP_OPEN / BACKEND / MAX_SECONDS / PARAMS，不执行脚本；写错了也不影响列表。
    TITLE 同时是面板显示开关（10-30 用户要求）：没写或是空字符串的 listed = False，不出现在下拉框里。
    AUTO_OPEN = False 的脚本只对已经打开的身份执行（比如关闭浏览器），没打开的跳过。
    KEEP_OPEN = True 的脚本批量执行时，自动打开的浏览器跑完不关。
    KEEP_PAGES = True 的脚本开始前不关多余的窗口 / 标签页（默认只留做任务的那一个），比如写 Cookie。
    （关多余标签页这件事只在浏览器打开后 30 秒内做，见 SINGLE_TAB_SECONDS。）
    MAX_SECONDS 是批量执行时看门狗的时限（不写用面板默认的 6 分钟），要长时间重试的脚本用。
    ADMIN = True 的是管理员脚本，面板改在各组管理员的浏览器里执行。
    BACKEND = True 的脚本直接在面板后端执行，不启动或依赖身份浏览器。
    GLOBAL = True 的是全局脚本：和某个身份无关，面板里不用勾选身份就能执行（见 start_global_job）。
    PARAMS 是执行前要填的参数列表。PARAMS_FROM 可让包装脚本复用同目录另一个脚本的参数声明。"""
    info = {"name": path.stem, "title": path.stem, "listed": False, "auto_open": True, "keep_open": False,
            "admin": False, "backend": False, "global": False, "max_seconds": 0, "params": []}
    try:
        text = path.read_text("utf-8")
    except (OSError, ValueError):
        return info
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        # 写了 TITLE 的照样列出来，让人看到它坏了
        return {**info, "title": f"{path.stem}（有语法错误）", "listed": bool(re.search(r"^TITLE\s*=", text, re.M))}
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        names = {t.id for t in node.targets if isinstance(t, ast.Name)}
        const = node.value.value if isinstance(node.value, ast.Constant) else None
        if "TITLE" in names and isinstance(const, str) and const.strip():
            info["title"] = const
            info["listed"] = True
        if "AUTO_OPEN" in names and isinstance(const, bool):
            info["auto_open"] = const
        if "KEEP_OPEN" in names and isinstance(const, bool):
            info["keep_open"] = const
        if "ADMIN" in names and isinstance(const, bool):
            info["admin"] = const
        if "BACKEND" in names and isinstance(const, bool):
            info["backend"] = const
        if "GLOBAL" in names and isinstance(const, bool):
            info["global"] = const
        if "INSTANCE_PARAM" in names and isinstance(const, str) and const.strip():
            info["instance_param"] = const.strip()     # 全局脚本按这个参数的值开多份（见 start_global_job）
        if "CLOSE_AFTER" in names and isinstance(const, bool):
            info["close_after"] = const
        if "KEEP_PAGES" in names and isinstance(const, bool):
            info["keep_pages"] = const
        if "MAX_SECONDS" in names and isinstance(const, int) and not isinstance(const, bool) and const > 0:
            info["max_seconds"] = const
        if "PARAMS" in names:
            try:
                params = ast.literal_eval(node.value)
                if isinstance(params, (list, tuple)):
                    info["params"] = [p for p in params if isinstance(p, dict) and p.get("name")]
            except (ValueError, SyntaxError):
                pass
        if "PARAMS_FROM" in names and isinstance(const, str) and _SCRIPT_NAME.match(const):
            source = path.with_name(const + ".py")
            if source != path and source.is_file():
                info["params"] = script_info(source)["params"]
    # 带 "per_account" 的参数是模板：按配置里的平台账号展开成几个（现在只有「上架到 ccmax S1」，每个 S1 账号一个勾选框）
    if any(p.get("per_account") for p in info["params"]):
        try:
            import onboard_accounts
            info["params"] = onboard_accounts.expand_params(info["params"])
        except Exception as e:
            print(f"展开平台账号参数出错（{path.name}）：{e!r}", flush=True)
    return info


def list_scripts() -> list[dict]:
    """面板下拉框里的脚本：下划线开头的不算，没写 TITLE 的也不显示"""
    infos = (script_info(path) for path in sorted(SCRIPTS_DIR.glob("*.py"))
             if not path.name.startswith("_") and _SCRIPT_NAME.match(path.stem))
    return [info for info in infos if info["listed"]]


def _drop_project_modules():
    """把本项目自己的模块从 import 缓存里清掉，让每次执行都读到最新磁盘代码。
    scripts/ 里的顶层脚本每次都重新 exec，但它们 import 的共享模块（claude_web / claude_register / nocaptcha 等）
    会被 sys.modules 缓存，不清就一直跑旧代码（改了得重启启动器才生效）。
    只清本项目目录下的、且不是第三方库(.venv)、不是 task_runner 自身、不是一次性 script_* 模块。"""
    proj, venv = str(PROJECT_DIR), str(_VENV_DIR)
    for name, mod in list(sys.modules.items()):
        # 这些模块持有在运行的线程、代理中转和启动器状态，不能重新创建第二份。
        if name in ("task_runner", "__main__", "relay", "identity_store", "launch_identity", "desktop_mover") or name.startswith("script_"):
            continue
        f = getattr(mod, "__file__", None)
        if f and f.startswith(proj) and not f.startswith(venv):
            del sys.modules[name]


def load_script(script: str):
    """每次执行都重新加载，改了脚本（含它 import 的共享模块）不用重开浏览器"""
    _drop_project_modules()
    # 脚本之间互相 import（domain_fill / team_members_join / team_stage …）要能找到 scripts/：
    # 面板在别处也会加这一条，但引擎单独跑（不经过面板的入口）时没有，这里补上。
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    path = _script_path(script)
    spec = importlib.util.spec_from_file_location(f"script_{script}_{uuid.uuid4().hex}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if not callable(getattr(module, "run", None)):
        raise ValueError(f"脚本 {script}.py 里没有 run(ctx) 函数")
    return module


# ---------- 面板这一侧 ----------

def prepare_job(script: str, params: dict = None) -> dict:
    info = script_info(_script_path(script))
    job = {"script": script, "title": info["title"], "auto_open": info["auto_open"]}
    if info["keep_open"]:
        job["keep_open"] = True
    if info.get("close_after"):
        job["close_after"] = True
    if info.get("keep_pages"):
        job["keep_pages"] = True
    if info["admin"]:
        job["admin"] = True
    if info["backend"]:
        job["backend"] = True
    if info["max_seconds"]:
        job["max_seconds"] = info["max_seconds"]
    # 按脚本声明的 PARAMS 规整参数（int 的转成整数），没声明就不带
    clean = {}
    for p in info["params"]:
        raw = (params or {}).get(p["name"], p.get("default", ""))
        if p.get("type") == "int":
            try:
                raw = int(raw)
            except (TypeError, ValueError):
                raw = int(p.get("default", 0) or 0)
        elif p.get("type") == "bool":
            raw = raw if isinstance(raw, bool) else str(raw).strip().lower() in ("1", "true", "on", "yes")
        elif p.get("type") in ("select", "radio"):
            # 下拉 / 单选框：options 是 [[值, 显示文字], …]，不在里面的值退回默认值
            # 写了 options_from 的下拉，选项是弹框打开时面板现算的（比如中断的队伍），这里没法核对，原样收下、由脚本自己核对
            if not p.get("options_from") and str(raw) not in {str(o[0]) for o in p.get("options") or [] if isinstance(o, (list, tuple)) and o}:
                raw = p.get("default", "")
        clean[p["name"]] = raw
    if clean:
        job["params"] = clean
    return job


class BackendTaskContext:
    """纯接口脚本的上下文：提供身份配置、参数和日志，不提供浏览器页面。"""

    def __init__(self, name, params, report, job_id):
        self.name = name
        self.account = load_account(name)
        self.email = get_email(name)
        self._params = params or {}
        self._report = report
        self._job_id = job_id

    @property
    def page(self):
        raise RuntimeError("这个脚本在面板后端执行，不能使用浏览器页面")

    def get(self, key, default=_MISSING):
        if key in self.account:
            return self.account[key]
        if default is _MISSING:
            raise ValueError(f"「{self.name}」的账号配置里没有「{key}」，先在面板上点「账号」添加")
        return default

    def param(self, key, default=None):
        return self._params.get(key, default)

    def log(self, message):
        if task_cancelled(self.name, self._job_id):
            raise TaskCancelled()
        self._report("running", str(message))

    def sleep(self, low=0.8, high=None):
        end = time.monotonic() + random.uniform(low, high or low * 2)
        while (left := end - time.monotonic()) > 0:
            if task_cancelled(self.name, self._job_id):
                raise TaskCancelled()
            time.sleep(min(left, 0.2))


def run_backend_job(name: str, job: dict, module=None) -> dict:
    """直接在面板进程执行 BACKEND 脚本，并写入与浏览器脚本一致的任务状态。"""
    name = str(name)
    with task_lock(name):
        files = _files(name)
        previous = task_status(name) or {}
        if files["command"].exists() or previous.get("state") in ACTIVE_STATES:
            raise RuntimeError(f"身份「{name}」还有脚本没跑完")
        for flag in ("continue", "cancel"):
            files[flag].unlink(missing_ok=True)
        job_id = uuid.uuid4().hex
        log = list(previous.get("log") or []) + [f"—— {time.strftime('%m-%d %H:%M:%S')}「{job['title']}」——"]
        _write(files["status"], {"id": job_id, "script": job["script"], "title": job["title"],
                                  "state": "running", "message": "面板后端执行中", "log": log[-LOG_KEEP:],
                                  "queued_at": time.time(), "updated": time.time()})

    def report(state, message):
        with task_lock(name):
            current = task_status(name) or {}
            if current.get("id") != job_id or current.get("state") == "cancelled":
                raise TaskCancelled()
            lines = list(current.get("log") or []) + [f"{time.strftime('%H:%M:%S')} {message}"]
            _write(_files(name)["status"], {**current, "state": state, "message": str(message),
                                               "log": lines[-LOG_KEEP:], "updated": time.time()})

    try:
        module = module or load_script(job["script"])
        ctx = BackendTaskContext(name, job.get("params"), report, job_id)
        result = module.run(ctx)
        message = str(result or "完成")
        report("done", message)
        return {"name": name, "ok": True, "message": message}
    except TaskCancelled:
        current = task_status(name) or {}
        lines = list(current.get("log") or []) + [f"{time.strftime('%H:%M:%S')} 已取消"]
        write_status(name, {**current, "state": "cancelled", "message": "已取消", "log": lines[-LOG_KEEP:],
                            "updated": time.time()}, job_id)
        return {"name": name, "ok": False, "message": "已取消"}
    except Exception as e:
        message = str(e) or type(e).__name__
        current = task_status(name) or {}
        lines = list(current.get("log") or []) + [f"{time.strftime('%H:%M:%S')} 失败：{message}"]
        write_status(name, {**current, "state": "failed", "message": message, "log": lines[-LOG_KEEP:],
                            "updated": time.time(), "stop_batch": bool(getattr(e, "stop_batch", False))}, job_id)
        return {"name": name, "ok": False, "message": message,
                "stop_batch": bool(getattr(e, "stop_batch", False))}
    finally:
        # 收掉给这个任务的取消标记（跑完才点的取消也会留下），免得残留
        with task_lock(name):
            if _cancel_requested(name, job_id):
                _files(name)["cancel"].unlink(missing_ok=True)


# ---------- 全局脚本（GLOBAL = True）：不用勾选身份，直接在面板进程里跑 ----------
# 和某一个身份无关的操作（比如按域名补身份）。状态和日志不挂在任何身份上，
# 存 logs/global_tasks/<脚本名>.json，面板点「执行」后弹框里看；同一个脚本同时只跑一份。
# 例外（2026-12-05，团队轮换）：脚本写了 INSTANCE_PARAM = "<参数名>" 的，按那个参数的值开多份——每次启动一份，
# 可以多次启动，同一个值同时只跑一份（用户：「启动时只能启动一个 但是可以多次启动」）。这种脚本的每一份叫一个「实例」，
# 状态存 logs/global_tasks/<脚本名>@<实例>.json；下面这些函数里的 instance 就是那个参数的值，普通脚本不用管它。

GLOBAL_DIR = PROJECT_DIR / "logs" / "global_tasks"
_global_lock = threading.Lock()
_global_running = {}   # 任务的键（脚本名，或者 脚本名@实例）-> 取消用的 threading.Event
_INSTANCE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")


def _global_key(script: str, instance: str = "") -> str:
    """一份全局任务的键：普通脚本就是脚本名；多实例的是 脚本名@实例（实例名只能是字母数字和 . _ -，防止拼出别的路径）"""
    _script_path(script)   # 顺带校验脚本名
    instance = str(instance or "").strip().lower()
    if not instance:
        return script
    if not _INSTANCE_NAME.match(instance):
        raise ValueError(f"实例名不对：{instance[:60]}")
    return f"{script}@{instance}"


class GlobalTaskContext:
    """全局脚本的上下文：只有参数和日志，没有身份、没有浏览器页面。"""

    name = ""
    email = None

    def __init__(self, params, report, cancel, services=None):
        self.account = {}
        self._params = params or {}
        self._report = report
        self._cancel = cancel
        self._services = services or {}
        self._progress, self._progress_lock, self._on_progress = {}, threading.Lock(), None

    def progress(self, **fields) -> dict:
        """进度（面板拿它画进度条，12-01 用户要的）：把 fields 合并进去（值是 None 的删掉），返回合并后的一份。
        不传参数就是只读。字段由脚本自己定，面板认的有 pct（0~100）、teams/team、domain、stage、seat/seats、step/steps、label"""
        with self._progress_lock:
            for key, value in fields.items():
                if value is None:
                    self._progress.pop(key, None)
                else:
                    self._progress[key] = value
            snap = dict(self._progress)
        if fields and self._on_progress:
            self._on_progress(snap)
        return snap

    @property
    def page(self):
        raise RuntimeError("全局脚本在面板后端执行，不绑定身份，不能使用浏览器页面；要操作页面用 ctx.run_script 交给身份的浏览器")

    def run_script(self, name, script, params=None, confirm_no_proxy=False) -> dict:
        """让某个身份的浏览器执行 scripts/ 里的脚本（没开会先打开），马上返回 {"task_id", "opened"}；
        等它跑完用 ctx.wait_task。锁定的身份、没配代理又没传 confirm_no_proxy、出口不在支持地区的会抛异常"""
        run = self._services.get("run_script")
        if run is None:
            raise RuntimeError("这个环境不能给身份下发脚本（面板没提供 run_script）")
        if self._cancel.is_set():
            raise TaskCancelled()
        return run(name, script, params, confirm_no_proxy=confirm_no_proxy)

    def place(self, name) -> str:
        """多机：给这个成员挑一台电脑跑（本机或某台成员机，见 node_hub.place），返回挑中的电脑名（本机是空字符串）。
        面板没开成员机功能就什么都不做、返回空字符串（照旧在本机跑）。只给成员用，管理员不要调"""
        place = self._services.get("place")
        if place is None:
            return ""
        if self._cancel.is_set():
            raise TaskCancelled()
        return place(name, cancelled=self._cancel.is_set, log=lambda m: self._report("running", str(m)))

    def wait_task(self, name, task_id, timeout=300) -> dict:
        """等 ctx.run_script 下发的任务跑完，返回它最后的状态（state 是 done / failed / cancelled）。
        期间把那个身份的进度转到这里的日志；超时抛异常；这边被取消时把那个任务也取消掉"""
        deadline, seen, other_since = time.monotonic() + timeout, None, None
        revive = {}
        while True:
            status = task_status(name) or {}
            if status.get("id") != task_id:
                # task.json 正被替换的那一瞬间可能读不到或读到半截（Windows 上常见），不能读岔一次就判「被顶掉」：
                # 连着 3 秒都不是这个任务才算（11-30 实测：任务明明跑成功了，却在它收尾写状态时被误判）
                other_since = time.monotonic() if other_since is None else other_since
                if time.monotonic() - other_since > 3:
                    raise RuntimeError(f"「{name}」的任务被别的任务顶掉了")
                time.sleep(0.3)
                continue
            other_since = None
            message = status.get("message")
            if message and message != seen:
                seen = message
                self._report("running", f"  [{name}] {message}")
            if status.get("state") not in ACTIVE_STATES:
                return status
            if self._cancel.is_set():
                signal_task(name, "cancel", expected_id=task_id)
                raise TaskCancelled()
            self.revive_launcher(name, task_id, status, revive)
            if time.monotonic() > deadline:
                raise RuntimeError(f"等「{name}」的任务超过 {timeout} 秒还没结束（{message or status.get('state')}）")
            time.sleep(0.5)

    def revive_launcher(self, name, task_id, status: dict, memo: dict) -> None:
        """任务还排着没人接、而这个身份的启动器进程已经没了：马上重新打开一次，再没了就报错，不干等到超时。
        12-01 出过：nmorris@jr1h4c.bond 的启动器刚起来就崩了（系统日志里 python.exe 0xc0000005），什么都没输出，
        流程在「等待浏览器就绪」上白等了 5 分钟才换下一个成员。memo 是调用方给的一个空字典，记这次等待里处理到哪了"""
        dead = self._services.get("launcher_dead")
        if dead is None or status.get("state") != "queued":
            memo.pop("since", None)
            return
        if not dead(name):
            memo.pop("since", None)
            return
        memo.setdefault("since", time.monotonic())
        if time.monotonic() - memo["since"] < 4:          # 连着 4 秒都是「没了」才算，免得正好撞上它在启动
            return
        if memo.get("reopened"):
            raise RuntimeError(f"「{name}」的浏览器启动进程连着两次刚启动就退出了，没打开")
        memo["reopened"] = True
        memo.pop("since", None)
        self._report("running", f"  [{name}] 浏览器启动进程刚启动就退出了，重新打开一次")
        self._services["reopen"](name, task_id)

    def get(self, key, default=_MISSING):
        if default is _MISSING:
            raise ValueError(f"全局脚本不绑定身份，没有账号配置「{key}」")
        return default

    def param(self, key, default=None):
        return self._params.get(key, default)

    def log(self, message):
        if self._cancel.is_set():
            raise TaskCancelled()
        self._report("running", str(message))

    def sleep(self, low=0.8, high=None):
        end = time.monotonic() + random.uniform(low, high or low * 2)
        while (left := end - time.monotonic()) > 0:
            if self._cancel.is_set():
                raise TaskCancelled()
            time.sleep(min(left, 0.2))


def _global_file(script: str, instance: str = "") -> Path:
    return GLOBAL_DIR / f"{_global_key(script, instance)}.json"


def global_status(script: str, instance: str = ""):
    """全局脚本最近一次执行的状态（没跑过返回 None）。面板重启会打断正在跑的，读到时改判失败"""
    try:
        status = json.loads(_global_file(script, instance).read_text("utf-8"))
    except (OSError, ValueError):
        return None
    if status.get("state") == "running" and _global_key(script, instance) not in _global_running:
        status = {**status, "state": "failed", "message": "面板重启过，任务中断", "interrupted": True}
    return status


def global_instances(script: str) -> list:
    """多实例脚本的所有实例（在跑的和已经结束的）的状态，不带日志，新启动的在前。给总览页用"""
    _script_path(script)
    out = []
    for path in GLOBAL_DIR.glob(f"{script}@*.json"):
        instance = path.stem.split("@", 1)[1]
        try:
            status = global_status(script, instance)
        except ValueError:
            continue
        if status:
            out.append({k: v for k, v in status.items() if k != "log"})
    return sorted(out, key=lambda s: -(s.get("started_at") or 0))


def forget_global(script: str, instance: str) -> bool:
    """把一个已经结束的实例从列表里清掉（删它的状态文件）。还在跑的不能清；清了返回 True"""
    key = _global_key(script, instance)
    if "@" not in key:
        raise ValueError("只有多实例脚本的实例可以清掉")
    with _global_lock:
        if key in _global_running:
            raise RuntimeError("这一份还在执行，先取消")
        path = _global_file(script, instance)
        if not path.exists():
            return False
        path.unlink()
        return True


_global_live = {}      # 脚本名 -> {"params": 正在用的参数字典, "report": 写日志的函数}，运行中改参数用


def update_global_params(script: str, changes: dict, instance: str = "") -> list:
    """运行中改参数（12-01 用户：「运行中可以修改配置吗？我现在需要把成员同时运行打开」）。
    只能改脚本 PARAMS 里写了 "live": True 的那些——脚本每一轮（订阅流程是每一队）都重新读、中途变了不会把这一轮做乱的；
    别的参数（席位数、上架到哪）改了会前后对不上，不让改。脚本下一次读这个参数时生效。返回改动的说明（没改动是空列表）"""
    info = script_info(_script_path(script))
    live = {p["name"]: p for p in info.get("params") or [] if p.get("live")}
    key = _global_key(script, instance)
    with _global_lock:
        job = _global_live.get(key) if key in _global_running else None
    if job is None:
        raise RuntimeError("这个脚本现在没在执行")
    done = []
    for key, value in (changes or {}).items():
        spec = live.get(key)
        if spec is None:
            continue
        kind = spec.get("type")
        if kind == "bool":
            value = bool(value)
        elif kind == "int":
            value = int(value)
            if spec.get("min") is not None:
                value = max(int(spec["min"]), value)
        else:
            value = str(value)
        old = job["params"].get(key, spec.get("default"))
        if old == value:
            continue
        job["params"][key] = value
        show = lambda v: ("勾上" if v else "不勾") if kind == "bool" else str(v)
        done.append(f"{spec.get('label') or key}：{show(old)} → {show(value)}")
    if done:
        job["report"]("running", "运行中改了参数（" + "；".join(done) + "），脚本下一次读到时生效")
    return done


def global_running() -> list:
    """正在跑的全局脚本的状态（不带日志），给面板首页的进度条用"""
    with _global_lock:
        names = list(_global_running)
    out = []
    for name in names:
        status = global_status(*name.split("@", 1))      # 键是 脚本名 或者 脚本名@实例
        if status and status.get("state") == "running":
            out.append({k: v for k, v in status.items() if k not in ("log", "params")})
    return out


def start_global_job(script: str, params: dict = None, services: dict = None) -> dict:
    """在后台线程里执行全局脚本，马上返回；进度用 global_status 看。
    services 是面板提供给脚本的能力（现在有 run_script：对某个身份下发浏览器脚本），脚本里经 ctx 调用"""
    info = script_info(_script_path(script))
    if not info.get("global"):
        raise ValueError(f"脚本 {script}.py 没有写 GLOBAL = True，要勾选身份执行")
    job = prepare_job(script, params)
    # 多实例脚本：这一份的实例名 = 它声明的那个参数的值（比如团队轮换的域名），同一个值同时只跑一份
    instance = ""
    if info.get("instance_param"):
        # 填的是邮箱（成员 / 管理员的邮箱）也行：取 @ 后面的域名（12-05 用户：「队伍的域名 参数支持邮箱 自动获取域名」）
        instance = str((job.get("params") or {}).get(info["instance_param"]) or "").strip().lower().rsplit("@", 1)[-1].strip()
        if not instance:
            raise ValueError(f"「{info['title']}」要先填「{info['instance_param']}」")
        job["params"][info["instance_param"]] = instance     # 参数也换成规整后的：脚本里、总览页上看到的都是域名
    key = _global_key(script, instance)
    module = load_script(script)
    path = _global_file(script, instance)
    with _global_lock:
        if key in _global_running:
            raise RuntimeError(f"「{info['title']}」" + (f"（{instance}）" if instance else "") + "还在执行，等它跑完或先取消")
        old = (global_status(script, instance) or {}).get("log") or []
        cancel = threading.Event()
        _global_running[key] = cancel
        log = (list(old) + [f"—— {time.strftime('%m-%d %H:%M:%S')}「{info['title']}」——"])[-LOG_KEEP:]
        status = {"id": uuid.uuid4().hex, "script": script, "title": info["title"], "state": "running",
                  "message": "开始执行", "log": log, "params": job.get("params", {}),
                  "started_at": time.time(), "updated": time.time()}
        if instance:
            status["instance"] = instance
        try:
            GLOBAL_DIR.mkdir(parents=True, exist_ok=True)
            _write(path, status)
        except BaseException:
            _global_running.pop(key, None)
            raise

    write_lock = threading.Lock()     # 几个成员同时做时，几条线程会同时报进度、写日志

    def report(state, message):
        with write_lock:
            status["log"] = (status["log"] + [f"{time.strftime('%H:%M:%S')} {message}"])[-LOG_KEEP:]
            status.update(state=state, message=str(message), updated=time.time())
            if state != "running":
                status["ended_at"] = time.time()
            _write(path, status)

    def on_progress(snap):
        with write_lock:
            status.update(progress=snap, updated=time.time())
            _write(path, status)

    def work():
        try:
            try:
                live_params = job.get("params")
                if not isinstance(live_params, dict):
                    live_params = job["params"] = {}
                status["params"] = live_params         # 同一个字典：运行中改了，状态文件里也跟着是新的
                ctx = GlobalTaskContext(live_params, report, cancel, services)
                ctx._on_progress = on_progress
                with _global_lock:
                    _global_live[key] = {"params": live_params, "report": report}
                result = module.run(ctx)
                report("done", str(result or "完成"))
            except TaskCancelled:
                report("cancelled", "已取消")
            except Exception as e:
                print(traceback.format_exc(), flush=True)
                report("failed", (str(e) or type(e).__name__)[:300])
        finally:
            with _global_lock:
                _global_running.pop(key, None)
                _global_live.pop(key, None)

    threading.Thread(target=work, daemon=True, name=f"global-{key}").start()
    return dict(status)


def cancel_global_job(script: str, instance: str = "") -> bool:
    """请求取消：脚本下一次 ctx.log / ctx.sleep 时停下。没在跑返回 False"""
    key = _global_key(script, instance)
    with _global_lock:
        cancel = _global_running.get(key)
    if cancel:
        cancel.set()
    return bool(cancel)


def _stale_command(files: dict, status) -> bool:
    """command.json 是不是没人会执行的残留：task.json 记的不是它（id 对不上），或者它的任务已经结束。
    11-16 见到：批量跑完排了「关闭浏览器」，浏览器紧接着自己退出、没执行到；批量收尾把脚本结果写回 task.json
    （id 变回脚本的），命令文件留下来。之后这个号排任务一直报"还有脚本没跑完"，手动打开也被启动器当成
    "任务已取消"直接退出。只在浏览器没开着时用（开着的浏览器会自己消费命令）"""
    if not files["command"].exists():
        return False
    try:
        cmd_id = json.loads(files["command"].read_text("utf-8") or "{}").get("id")
    except (OSError, ValueError):
        cmd_id = None
    status = status or {}
    return not (cmd_id and cmd_id == status.get("id") and status.get("state") in ACTIVE_STATES)


def drop_stale_command(name: str) -> bool:
    """浏览器没开着时清掉残留的 command.json（见 _stale_command），清了返回 True"""
    with task_lock(name):
        files = _files(name)
        if not _stale_command(files, task_status(name)):
            return False
        files["command"].unlink(missing_ok=True)
        return True


def queue_job(name: str, job: dict, browser_running: bool) -> str:
    """排队给这个身份；浏览器开着的话 0.5 秒内就会开始执行，没开的等它启动后执行。
    浏览器没开着时，残留的进行中状态是上次中断留下的，直接覆盖；残留的命令文件（没人会执行）也清掉"""
    with task_lock(name):
        files = _files(name)
        previous = task_status(name)
        if not browser_running and not _pid_alive((previous or {}).get("runner_pid")) \
                and _stale_command(files, previous):
            files["command"].unlink(missing_ok=True)
        active = (previous or {}).get("state") in ACTIVE_STATES
        if files["command"].exists() or (active and (browser_running or _pid_alive((previous or {}).get("runner_pid")))):
            raise TaskBusy(f"身份「{name}」还有脚本没跑完")
        for flag in ("continue", "cancel"):
            files[flag].unlink(missing_ok=True)
        job = {**job, "id": uuid.uuid4().hex, "queued_at": time.time()}
        log = list((previous or {}).get("log") or []) + [f"—— {time.strftime('%m-%d %H:%M:%S')}「{job['title']}」——"]
        # 状态先写、命令最后发布；消费者与生产者共用锁，不会把 running 覆盖回 queued。
        _write(files["status"], {**job, "state": "queued", "message": "等待浏览器执行", "log": log[-LOG_KEEP:],
                                 "updated": time.time()})
        try:
            _write(files["command"], job)
        except BaseException:
            if previous is not None:
                _write(files["status"], previous)
            else:
                files["status"].unlink(missing_ok=True)
            raise
        return job["id"]


def has_queued_job(name: str) -> bool:
    """有排队等执行的脚本（浏览器是被任务带起来的）"""
    return _files(name)["command"].exists()


def _old_log(name: str) -> list:
    return list((task_status(name) or {}).get("log") or [])


def task_status(name: str):
    try:
        return json.loads(_files(name)["status"].read_text("utf-8"))
    except (OSError, ValueError):
        return None


def write_status(name: str, status: dict, expected_id=None) -> bool:
    """直接覆盖某身份的任务状态（批量注册关浏览器后，用它把注册结果写回卡片）"""
    with task_lock(name):
        if expected_id and (task_status(name) or {}).get("id") != expected_id:
            return False
        _write(_files(name)["status"], status)
        return True


def signal_task(name: str, flag: str, expected_id=None) -> None:
    """flag 为 continue 或 cancel；还没开始执行的直接取消"""
    if flag not in ("continue", "cancel"):
        raise ValueError("不支持的任务信号")
    with task_lock(name):
        files = _files(name)
        status = task_status(name) or {}
        if expected_id and status.get("id") != expected_id:
            return
        if status.get("state") not in ACTIVE_STATES:
            return
        _write(files[flag], {"id": status.get("id")})
        if flag == "cancel" and files["command"].exists():
            files["command"].unlink(missing_ok=True)
            _write(files["status"], {**status, "state": "cancelled", "message": "已取消", "updated": time.time()})


def fail_queued_task(name: str, reason: str, expected_id=None) -> None:
    """浏览器没能启动时，把排队中的脚本标成失败。原因也追加进日志，不然展开日志只看到一行任务标题、像是卡住了"""
    with task_lock(name):
        files = _files(name)
        status = task_status(name) or {}
        if expected_id and status.get("id") != expected_id:
            return
        if files["command"].exists():
            files["command"].unlink(missing_ok=True)
            log = list(status.get("log") or []) + [f"{time.strftime('%H:%M:%S')} {reason}"]
            _write(files["status"], {**status, "state": "failed", "message": reason, "log": log[-LOG_KEEP:],
                                     "updated": time.time()})


def _cancel_requested(name, job_id) -> bool:
    """面板点「取消」写的 cancel 标记是不是给这个任务的。浏览器脚本在 _check_control 里读它；
    后端脚本没有浏览器进程，原来只看 task.json 的状态、不读这个标记，导致后端任务点取消没反应"""
    flag = _files(name)["cancel"]
    if not flag.exists():
        return False
    try:
        target = json.loads(flag.read_text("utf-8") or "{}").get("id")
    except (OSError, ValueError):
        target = None
    return target is None or target == job_id


def task_cancelled(name, job_id):
    if not job_id:
        return False
    status = task_status(name) or {}
    return (status.get("id") != job_id or status.get("state") in ("cancelled", "failed")
            or _cancel_requested(name, job_id))


def task_stage(name, message, seconds=None, expected_id=None):
    """启动期间补进度和分段计时，不覆盖浏览器已经写入的执行状态。"""
    with task_lock(name):
        status = task_status(name) or {}
        if status.get("state") != "queued" or (expected_id and status.get("id") != expected_id):
            return
        text = message + (f"（{seconds:.2f}s）" if seconds is not None else "")
        log = list(status.get("log") or []) + [f"{time.strftime('%H:%M:%S')} {text}"]
        timings = dict(status.get("timings") or {})
        if seconds is not None:
            timings[message] = round(seconds, 3)
        _write(_files(name)["status"], {**status, "message": text, "log": log[-LOG_KEEP:],
                                      "timings": timings, "updated": time.time()})


# ---------- 浏览器（启动器）这一侧 ----------

class TaskContext:
    """传给脚本 run(ctx) 的参数"""

    def __init__(self, runner: "TaskRunner", report, params: dict = None):
        self.name = runner.name
        self.context = runner.context
        # 每次执行时重新读，面板上改了账号配置/邮箱马上生效
        self.account = load_account(runner.name)
        self.email = get_email(runner.name)   # 身份的邮箱（账号配置 email 为准，面板列表第一列显示的就是它）
        self._params = params or {}
        self._runner = runner
        self._report = report

    @property
    def page(self):
        """做任务的那个页面（脚本开始时只留了它，见 TaskRunner._keep_only_task_page）；它被关了就退回最近打开的那个"""
        tp = getattr(self._runner, "task_page", None)
        try:
            if tp is not None and not tp.is_closed():
                return tp
        except Exception:
            pass
        pages = self.context.pages
        return pages[-1] if pages else self.context.new_page()

    def get(self, key: str, default=_MISSING):
        """取账号配置里的值；没有这个键又没给默认值就报错，提示去面板填"""
        if key in self.account:
            return self.account[key]
        if default is _MISSING:
            raise ValueError(f"「{self.name}」的账号配置里没有「{key}」，先在面板上点「账号」添加")
        return default

    def param(self, key: str, default=None):
        """取执行时填的脚本参数（面板弹框里填的）"""
        return self._params.get(key, default)

    def log(self, message: str) -> None:
        self._report("running", message)

    def sleep(self, low: float = 0.8, high: float = None) -> None:
        """随机停顿，模仿真人节奏；期间能响应取消和浏览器关闭"""
        end = time.monotonic() + random.uniform(low, high or low * 2)
        while (left := end - time.monotonic()) > 0:
            self._runner.tick(min(left, 0.5))

    def wait_for_user(self, message: str) -> None:
        """暂停，等你在浏览器里手动处理完、在面板点「继续」"""
        self._report("waiting", message)
        flag = self._runner.files["continue"]
        while not flag.exists():
            self._runner.tick(0.5)
        flag.unlink(missing_ok=True)
        self._report("running", "继续执行")

    def type(self, locator, text: str) -> None:
        """点一下输入框，清空后逐字输入，字之间随机间隔。
        注意：有些页面（如 claude.ai 登录框）逐字输入会丢字符，这种用 ctx.paste"""
        locator.click()
        locator.fill("")
        locator.press_sequentially(str(text), delay=random.randint(60, 160))

    def paste(self, locator, text: str) -> None:
        """像粘贴一样整段填入：聚焦→全选清空→一次性写入，触发 input 事件，不会丢字符"""
        locator.click()
        kb = locator.page.keyboard
        kb.press("Control+a")
        kb.press("Delete")
        kb.insert_text(str(text))

    def totp(self, key: str = "totp_secret") -> str:
        """用账号配置里的 2FA 密钥算当前的动态验证码"""
        return totp_code(str(self.get(key)))


# 「只留一个标签页」只在浏览器打开后的这段时间里管（2026-12-03 用户定：「这个限制应该在打开浏览器30秒内生效才对」）。
# 这条限制本来是为了收拾启动时多出来的东西：Playwright 自带的空白页、上次会话恢复出来的重复标签页。
# 一直管着的话，页面自己新开的标签页也会被关掉——claude.ai 管理后台点域名「Verify」是新开一个标签页去 WorkOS 的配置页，
# 一开就被关了，SSO 根本配不了。过了这段时间：脚本开始前不再关别的标签页，脚本跑的时候新开的也不关
SINGLE_TAB_SECONDS = 30


class TaskRunner:
    """启动器里用：盯着 command.json，取到脚本就在当前浏览器里执行"""

    def __init__(self, name: str, context):
        self.name = name
        self.context = context
        self.files = _files(name)
        self.closed = False
        self.task_page = None   # 正在跑的脚本用的那个页面（只保留它，见 _keep_only_task_page）
        self._stray = []        # 脚本跑的时候新开出来的页面，等 tick 时关掉
        # 启动后这个时刻之前冒出来的页面，是晚到的「上次会话恢复的标签页」（见 expect_restored）
        self.startup_until = 0.0
        self._late = []
        # 启动器是浏览器一起来就建这个对象的，所以从这里起算就是「打开浏览器后 SINGLE_TAB_SECONDS 秒」
        self.single_tab_until = time.monotonic() + SINGLE_TAB_SECONDS
        self._last_page = None  # 上一个脚本用的页面：过了限制期、有好几个标签页时，下一个脚本接着用它
        context.on("close", lambda _: setattr(self, "closed", True))
        # 事件回调里不能直接调同步接口关页面，先记下来，在 tick / 脚本结束时关
        context.on("page", self._on_page)

    def _on_page(self, page) -> None:
        # 事件回调里不能直接调同步接口关页面，先记下来，在 tick / serve 里处理
        if self.task_page is not None:
            if self._single_tab():      # 过了限制期，脚本跑的时候新开的标签页（页面自己开的、人手开的）留着
                self._stray.append(page)
        elif time.monotonic() < self.startup_until:
            self._late.append(page)

    def _single_tab(self) -> bool:
        """现在还在不在「只留一个标签页」的限制期里（浏览器打开后 SINGLE_TAB_SECONDS 秒）"""
        return time.monotonic() < self.single_tab_until

    def expect_restored(self, seconds: float = SINGLE_TAB_SECONDS) -> None:
        """启动器在浏览器起来后调：这次启动有上次的会话要恢复。
        Playwright 启动时自带一个 about:blank 标签页；恢复的标签页经常晚几秒才冒出来（带任务启动时更明显），
        启动器整理标签页的时候它还没到，结果窗口里就留着两个标签页（11-30 用户报「每次打开都有两个标签页」）。
        所以启动后这段时间里盯着：恢复的标签页一到，就把那个没用过的空白页关掉；
        如果这时已经有脚本在用空白页干活，晚到的那个由 _close_strays 关掉。两种情况都只剩一个标签页"""
        self.startup_until = time.monotonic() + seconds

    def _settle_startup(self) -> None:
        """空闲时处理晚到的恢复标签页：留它，关掉多出来的空白页"""
        if not self._late:
            return
        late, self._late = self._late, []
        try:
            arrived = [p for p in late if not p.is_closed()]
            if not arrived:
                return
            pages = list(self.context.pages)
            blanks = [p for p in pages if p not in arrived and p.url == "about:blank"]
            if len(blanks) >= len(pages):        # 不能把页面关光
                return
            for p in blanks:
                p.close()
            if blanks:
                print(f"上次会话的标签页恢复出来了，关掉启动时多开的 {len(blanks)} 个空白标签页", flush=True)
                return
            # 没有空白页可关：启动时那个空白页已经被脚本拿去打开过网址了（任务很短，恢复的标签页在它跑完之后才到）。
            # 这时留正在用的那个，关掉晚到的，否则还是两个标签页
            others = [p for p in pages if p not in arrived]
            if others:
                for p in arrived:
                    p.close()
                print(f"上次会话的标签页恢复得晚（{len(arrived)} 个），当前标签页已经在用，关掉晚到的", flush=True)
        except Exception as e:
            print(f"整理晚到的恢复标签页失败（忽略）：{e}", flush=True)

    def serve(self) -> None:
        """一直跑到浏览器被关掉"""
        while not self.closed:
            self.poll()  # 刚启动或刚完成任务时，立即取指令，不先固定等待半秒。
            if self.closed:
                break
            self._settle_startup()
            self._flush_capture()   # 空闲时（人在窗口里手动操作）抓到的请求也及时写进文件
            try:
                self.context.wait_for_event("close", timeout=200)
                break
            except PlaywrightTimeoutError:
                pass
        self.closed = True

    def _check_control(self):
        with task_lock(self.name):
            current = task_status(self.name) or {}
            if getattr(self, "_job_id", None) and current.get("id") != self._job_id:
                raise TaskCancelled()
            flag = self.files["cancel"]
            if flag.exists():
                try:
                    target = json.loads(flag.read_text("utf-8") or "{}").get("id")
                except (OSError, ValueError):
                    target = None  # 兼容旧面板留下的空取消标记。
                if target is None or target == getattr(self, "_job_id", None):
                    flag.unlink(missing_ok=True)
                    raise TaskCancelled()
        if self.closed:
            raise BrowserClosed()

    def tick(self, seconds: float) -> None:
        """等一小会儿，同时处理浏览器事件；被取消或浏览器关了就抛异常"""
        self._check_control()
        self._close_strays()
        self._flush_capture()
        try:
            self.context.wait_for_event("close", timeout=max(seconds, 0.05) * 1000)
            self.closed = True
            raise BrowserClosed()
        except PlaywrightTimeoutError:
            pass

    def _flush_capture(self) -> None:
        """挂了被动抓包监听（net_capture.attach，状态在 context._net_capture 上）就把攒下的响应写进文件。
        这里不 import net_capture：脚本每次执行都会重新加载它，直接用挂在 context 上的那个对象"""
        cap = getattr(self.context, "_net_capture", None)
        if cap is not None:
            try:
                cap.flush()
            except Exception:
                pass

    def _keep_only_task_page(self, report) -> None:
        """脚本开始前只留一个页面做任务，其它窗口 / 标签全关掉（11-17 用户要求「只保留做任务那个子窗口」）。
        浏览器会恢复上次会话，多出来的窗口不关会一直存进会话、越积越多。
        留哪个：最后一个不是 about:blank 的（和原来 ctx.page 取最后一个页面一致，只是跳过空白页），都是空白就留最后一个。
        只在浏览器打开后 SINGLE_TAB_SECONDS 秒内这么做（12-03 用户定）；过了就只挑一个页面做任务，别的不动"""
        self._stray = []
        try:
            if self._single_tab():
                self._tidy_pages(report)
            else:
                self._pick_page(report)
        except Exception as e:   # 关窗口只是收拾，出错不能连累任务本身
            self.task_page = None
            print(f"整理窗口失败（忽略，照常执行）：{e}", flush=True)

    def _tidy_pages(self, report) -> None:
        pages = list(self.context.pages)
        if not pages:
            self.task_page = self.context.new_page()
            return
        real = [p for p in pages if p.url != "about:blank"]
        self.task_page = (real or pages)[-1]
        drop = [p for p in pages if p is not self.task_page]
        for p in drop:
            try:
                p.close()
            except Exception as e:
                print(f"关多余窗口失败（忽略）：{e}", flush=True)
        if drop:
            report("running", f"关掉 {len(drop)} 个多余的窗口/标签，只留做任务的这一个")

    def _pick_page(self, report) -> None:
        """过了限制期：不关任何标签页，只定下这个脚本在哪个页面上做。
        上一个脚本用的那个还开着就接着用它——流程是一步一个脚本，中途页面自己新开了标签页，后面的步骤也还在原来那页上做；
        它没了（或者这是第一个脚本）就用最后一个不是空白的"""
        pages = list(self.context.pages)
        if not pages:
            self.task_page = self.context.new_page()
            return
        last = self._last_page
        if last is not None and last in pages and not last.is_closed():
            self.task_page = last
        else:
            real = [p for p in pages if p.url != "about:blank"]
            self.task_page = (real or pages)[-1]
        if len(pages) > 1:
            report("running", f"现在开着 {len(pages)} 个标签页，在这一个上做：{self.task_page.url[:70]}"
                              f"（浏览器打开 {SINGLE_TAB_SECONDS} 秒后不再关别的标签页）")

    def _close_strays(self) -> None:
        """限制期内脚本跑的时候新开出来的窗口（晚到的恢复标签页、网页弹窗）：任务页还在就关掉。
        过了限制期新开的不会记进 _stray（见 _on_page），这里也就不关"""
        try:
            if not self._stray or self.task_page is None or self.task_page.is_closed():
                self._stray = []
                return
        except Exception:
            self._stray = []
            return
        strays, self._stray = self._stray, []
        for p in strays:
            try:
                if p is not self.task_page and not p.is_closed():
                    print(f"任务进行中新开了窗口（{p.url[:80]}），关掉", flush=True)
                    p.close()
            except Exception as e:
                print(f"关多余窗口失败（忽略）：{e}", flush=True)

    def poll(self) -> None:
        command = self.files["command"]
        if not command.exists():
            return
        with task_lock(self.name):
            try:
                job = json.loads(command.read_text("utf-8"))
            except (OSError, ValueError):
                return
            command.unlink(missing_ok=True)
            # 不清 cancel：取走命令后刚到达的取消必须由 run/tick 处理。
            self._job_id = job.get("id")
            current = task_status(self.name) or {}
            if current.get("id") != self._job_id or current.get("state") == "cancelled":
                return
            _write(self.files["status"], {**current, "runner_pid": os.getpid()})
        # 面板已经拦了锁定的身份；这里再兜一道，锁定后才取到的指令也不执行
        if is_locked(self.name):
            write_status(self.name, {**job, "state": "failed", "message": "身份已锁定，未执行",
                                    "log": _old_log(self.name), "updated": time.time()}, expected_id=job.get("id"))
            return
        self.run(job)

    def run(self, job: dict) -> None:
        log = _old_log(self.name)   # 排队时已经接上了旧日志和分隔行，接着往后追加

        def report(state: str, message: str, **extra) -> None:
            log.append(f"{time.strftime('%H:%M:%S')} {message}")
            del log[:-LOG_KEEP]
            current = task_status(self.name) or {}
            write_status(self.name, {**job, "state": state, "message": message, "log": log, "updated": time.time(),
                                     "runner_pid": os.getpid(), "started_at": current.get("started_at"),
                                     "timings": current.get("timings", {}), **extra}, expected_id=job.get("id"))
            print(f"[脚本 {job['title']}] {message}", flush=True)

        self._job_id = job.get("id")
        try:
            self._check_control()
            report("running", "开始执行", started_at=time.time())
            queued = job.get("queued_at")
            if queued:
                report("running", f"下发到开始执行：{max(0, time.time() - queued):.2f}s")
            started = time.monotonic()
            module = load_script(job["script"])
            self._check_control()
            report("running", f"加载脚本：{time.monotonic() - started:.2f}s")
            if job.get("keep_pages"):
                self.task_page, self._stray = None, []   # KEEP_PAGES 脚本（如写 Cookie）不动用户开着的标签页
            else:
                self._keep_only_task_page(report)
            result = module.run(TaskContext(self, report, job.get("params")))
            report("done", str(result) if result else "完成")
        except TaskCancelled:
            report("cancelled", "已取消")
        except BrowserClosed:
            report("failed", "浏览器被关掉了")
        except Exception as e:
            if self.closed or "has been closed" in str(e):
                report("failed", "浏览器被关掉了")
            elif getattr(e, "stop_batch", False):
                # 脚本判定这一批后面的也不用跑了（比如 aka 出口 IP 容量满了，批量共用同一个代理）：
                # 状态里带 stop_batch，面板的批量执行看到就停，排队的不再执行
                report("failed", str(e)[:300], stop_batch=True)
            else:
                print(traceback.format_exc(), flush=True)
                report("failed", f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"[:300])
        finally:
            if not self.closed:
                self._close_strays()   # 脚本最后一段新开的窗口（没再经过 tick）也关掉
            self._last_page = self.task_page or self._last_page
            self.task_page, self._stray = None, []   # 空闲时用户自己开的窗口不管
            if job.get("close_after") and not self.closed:
                self._close_after()

    def _close_after(self) -> None:
        """CLOSE_AFTER 脚本跑完（成功、失败、取消都算）关掉浏览器，同「关闭浏览器」脚本：正常退出，下次打开恢复标签页。
        结果已经写好，这里只在消息后面注明一句"""
        try:
            current = task_status(self.name) or {}
            if current.get("id") == getattr(self, "_job_id", None):
                write_status(self.name, {**current, "message": f"{current.get('message', '')}（已自动关闭浏览器）",
                                         "updated": time.time()}, expected_id=self._job_id)
        except Exception:
            pass
        print("脚本要求跑完关闭浏览器（CLOSE_AFTER），正在关闭", flush=True)
        try:
            self.context.close()
        except Exception as e:
            print(f"关闭浏览器失败（忽略）：{e}", flush=True)
        self.closed = True
