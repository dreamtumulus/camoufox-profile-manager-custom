"""成员机程序（多机，12-07 用户定：「这台电脑当管理员机和运行面板 其他机器都从这台电脑取任务」）。

在别的 Windows 电脑上跑：主动连面板那台电脑，领分给这台的成员任务，在本机开浏览器执行，把进度和结果同步回去。
成员机不用开端口；面板那边的接口只认令牌。

装法（每台成员机一次）：
  1. 把项目目录拷过来（至少要 node_worker.py、node_sync.py、start_node.bat；其余代码第一次连上会从面板同步过来）。
  2. 装环境：uv sync，再 uv run python -m camoufox fetch 装浏览器（和面板那台同一个版本）。
  3. 面板「成员机」页面加一台，拿到令牌。在这台上执行一次：
        start_node.bat --server http://面板那台的局域网IP:8766 --name pc2 --token 令牌
     参数会存进 node.json，以后直接双击 start_node.bat。
  4. 面板那台要给成员机端口（默认 8766）开 Windows 防火墙入站规则。

它做的事（每 0.5~2 秒一轮）：
  - 和面板同步一次（规则见 node_sync.py）：报这台开着哪些浏览器、哪些身份的浏览器打开过；分给这台的身份的任务文件、
    账号配置、交接文件两边对齐。浏览器那边的代码（task_runner、各脚本）照旧读写本机文件，完全不知道自己在成员机上。
  - 面板要开浏览器（身份目录里出现 node_launch.json）：在本机起 launch_identity.py，和面板在本机开浏览器一样；
    要清缓存（node_wipe.json）、强杀（node_kill.json）照办。命令摆着却没有浏览器在接（面板以为它开着、其实刚关了）也自己起一个。
  - 身份在面板那边重建了（指纹变了）：先关掉它的浏览器，再删掉本机的旧浏览器数据。
  - 每分钟、每次开浏览器前对一次代码；node_worker.py / node_sync.py 自己有更新就退出（返回码 3），start_node.bat 会重新拉起。
  - 平台登录信息每次开浏览器前现拉，只放进启动器的环境变量（NODE_SECRETS），不写盘；卡号面板根本不给。
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import node_sync

CONF = ROOT / "node.json"
STATE = ROOT / ".node"
BASE_FILE = STATE / "base.json"
BASE_DIR = STATE / "base"                # 合并 account.json / identity.json 时要用的「上次对齐时的内容」
LOG_FILE = ROOT / "logs" / "node_worker.log"
CODE_EVERY = 60                          # 隔多久对一次代码
RESTART_CODE = 3                         # 自己的代码更新了：退出，start_node.bat 看到这个返回码就重新拉起
SELF_FILES = ("node_worker.py", "node_sync.py")
CODE_PATTERNS = ("*.py", "scripts/*.py", "platforms/*.py", "pyproject.toml", "uv.lock", "tools/VirtualDesktop.exe")   # 同 node_hub
PRUNE_DIRS = ("scripts", "platforms")    # 面板上删掉的脚本，这两个目录里也删
ORPHAN_LAUNCH = 6                        # 命令摆着、没有浏览器接这么多秒，自己起一个
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_print_lock = threading.Lock()


def log(message: str) -> None:
    line = f"{time.strftime('%m-%d %H:%M:%S')} {message}"
    with _print_lock:
        print(line, flush=True)
        try:
            LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            with LOG_FILE.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass


def identity_dir(name: str) -> Path:
    return ROOT / "identities" / name


def profile_dir(name: str) -> Path:
    return identity_dir(name) / "profile"


def browser_running(name: str) -> bool:
    """Firefox 开着时独占 profile/parent.lock（和 identity_store.is_running 一样的判断）"""
    lock = profile_dir(name) / "parent.lock"
    if not lock.exists():
        return False
    try:
        with open(lock, "rb"):
            return False
    except PermissionError:
        return True
    except OSError:
        return False


@contextmanager
def task_lock(name: str):
    """和 task_runner.task_lock 是同一把锁（身份目录里 task.lock 的第 1 个字节）：启动器写任务状态和这里同步写文件不会撞上"""
    folder = identity_dir(name)
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / "task.lock", "a+b") as handle:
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
                    raise TimeoutError("身份的任务锁一直被占着")
                time.sleep(0.01)
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_UN)


def _json(data):
    try:
        return json.loads(data.decode("utf-8")) if data is not None else None
    except (UnicodeDecodeError, ValueError):
        return None


class Worker:
    def __init__(self, server: str, name: str, token: str, headless: bool = False):
        import requests
        self.headless = headless                  # 这台上的浏览器一律无头（--headless；成员机没人看着时用）
        self.requests = requests
        self.server, self.name = server.rstrip("/"), name
        self.http = requests.Session()
        self.http.trust_env = False               # 局域网直连面板，不走系统代理（v2rayN 之类）
        self.http.headers["Authorization"] = f"Bearer {token}"
        self.base = self._load_base()
        self.assigned = set()
        self.procs = {}                           # 身份 -> 本程序起的启动器进程
        self.orphans = {}                         # 身份 -> 第一次看到「有命令没人接」的时刻
        self.failed = {}                          # 身份 -> 上次开浏览器失败的原因（报给面板显示；再开一次就清掉）
        self.version = ""
        self.restart = False
        self.last_code = 0.0
        self.mine = {f: node_sync.digest(node_sync.read(ROOT, f)) for f in SELF_FILES}

    # ---------- 和面板说话 ----------

    def _call(self, method: str, path: str, body=None, timeout: float = 30):
        resp = self.http.request(method, self.server + path, json=body, timeout=timeout)
        if resp.status_code == 401:
            raise SystemExit(f"面板不认这台成员机的令牌：{resp.text[:200]}（到面板「成员机」页面看看名字和令牌）")
        if resp.status_code != 200:
            raise RuntimeError(f"面板回 {resp.status_code}：{resp.text[:200]}")
        return resp.json()

    def hello(self) -> dict:
        said = self._call("POST", "/node/hello", self._status())
        log(f"连上面板 {self.server}：这台叫 {said.get('node')}，名额 {said.get('slots')}")
        return said

    def _status(self) -> dict:
        names = sorted(self.assigned | set(self.procs))
        running = [n for n in names if browser_running(n)]
        return {"running": running, "launchers": [n for n, p in self.procs.items() if p.poll() is None],
                "opened": [n for n in names if (profile_dir(n) / "cookies.sqlite").exists()],
                "failed": {n: why for n, why in self.failed.items() if n in self.assigned and n not in running},
                "version": self.version, "python": sys.version.split()[0], "host": os.environ.get("COMPUTERNAME", "")}

    # ---------- 代码 ----------

    def sync_code(self, first: bool = False) -> None:
        manifest = self._call("GET", "/node/code")["files"]
        need = [rel for rel, h in manifest.items() if node_sync.digest(node_sync.read(ROOT, rel)) != h]
        if need:
            got = self._call("POST", "/node/code/files", {"paths": need}, timeout=120)["files"]
            for rel, data in got.items():
                node_sync.write(ROOT, rel, node_sync.unpack(data))
            log(f"代码更新了 {len(got)} 个文件" + ("：" + "、".join(sorted(got)[:8]) + ("…" if len(got) > 8 else "") if got else ""))
        for folder in PRUNE_DIRS:
            for path in (ROOT / folder).glob("*.py"):
                rel = path.relative_to(ROOT).as_posix()
                if rel not in manifest:
                    path.unlink(missing_ok=True)
                    log(f"面板上已经没有 {rel}，这里也删了")
        self.version = node_sync.digest(json.dumps(manifest, sort_keys=True).encode("utf-8"))
        self.last_code = time.monotonic()
        changed = [f for f in SELF_FILES if node_sync.digest(node_sync.read(ROOT, f)) != self.mine[f]]
        if changed:
            log(f"成员机程序自己更新了（{'、'.join(changed)}），重启一下")
            self.restart = True

    def secrets(self) -> dict:
        return self._call("GET", "/node/secrets")

    # ---------- 文件同步 ----------

    def _load_base(self) -> dict:
        try:
            data = json.loads(BASE_FILE.read_text("utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_base(self) -> None:
        node_sync.write(ROOT, BASE_FILE.relative_to(ROOT).as_posix(), json.dumps(self.base).encode("utf-8"))

    def _base_content(self, rel: str):
        return node_sync.read(BASE_DIR, rel) if rel.rsplit("/", 1)[-1] in node_sync.MERGE_JSON else None

    def _set_base(self, rel: str, h, data=None) -> None:
        if h is None:
            self.base.pop(rel, None)
        else:
            self.base[rel] = h
        if rel.rsplit("/", 1)[-1] in node_sync.MERGE_JSON:
            node_sync.write(BASE_DIR, rel, data if h is not None else None)

    def sync_round(self) -> dict:
        names = set(self.assigned)
        paths = set()
        for name in names:
            paths.update(node_sync.identity_paths(ROOT, name))
        for rel in list(self.base):
            if node_sync.owner(rel, names):
                paths.add(rel)
            else:
                self._set_base(rel, None)          # 这个身份不归这台了：不再同步它
        files, sent = {}, {}
        for rel in paths:
            data = node_sync.read(ROOT, rel)
            h, b = node_sync.digest(data), self.base.get(rel)
            if h is None and b is None:
                continue
            entry = {"h": h, "b": b}
            if h != b:
                entry["data"] = node_sync.pack(data)
                sent[rel] = data
            files[rel] = entry
        outbox = {}
        for path in sorted((ROOT / node_sync.OUTBOX_DIR).glob("*.json"))[:100]:
            data = _json(node_sync.read(ROOT, f"{node_sync.OUTBOX_DIR}/{path.name}"))
            if data is not None:
                outbox[path.name] = data
        resp = self._call("POST", "/node/sync", {**self._status(), "files": files, "outbox": outbox})
        new = set(resp.get("assigned") or [])
        for rel, h in (resp.get("ack") or {}).items():
            self._set_base(rel, h, sent.get(rel) if rel in sent else node_sync.read(ROOT, rel))
        for rel, item in (resp.get("put") or {}).items():
            self._apply(rel, item, files.get(rel, {}).get("h"), new, conflict=False)
        for rel, item in (resp.get("conflict") or {}).items():
            self._apply(rel, item, files.get(rel, {}).get("h"), new, conflict=True)
        for key in resp.get("outbox_ack") or []:
            (ROOT / node_sync.OUTBOX_DIR / key).unlink(missing_ok=True)
        gained, lost = new - self.assigned, self.assigned - new
        if gained:
            log("分给这台的身份多了：" + "、".join(sorted(gained)))
        if lost:
            log("这些身份不归这台了：" + "、".join(sorted(lost)))
            for name in lost:
                if name in self.procs and self.procs[name].poll() is None:
                    self.kill(name, "身份挪到别的电脑了")
        self.assigned = new
        self._save_base()
        return resp

    def _apply(self, rel: str, item: dict, reported, names, conflict: bool) -> None:
        """面板发来的一个文件：写下它；这期间本机又改了（或者面板说两边都改了）就按 node_sync.resolve 合并"""
        theirs = node_sync.unpack(item.get("data"))
        name = node_sync.owner(rel, names)
        guard = task_lock(name) if rel.startswith("identities/") and name else _null()
        with guard:
            mine = node_sync.read(ROOT, rel)
            if conflict or node_sync.digest(mine) != reported:
                result = node_sync.resolve(rel, self._base_content(rel), mine, theirs)
            else:
                result = theirs
            if rel.endswith("/fingerprint.json") and name and self.base.get(rel) and item.get("h") != self.base.get(rel):
                self.wipe(name, "面板那边重建了这个身份（指纹变了）")
            node_sync.write(ROOT, rel, result)
            self._set_base(rel, item.get("h"), theirs)

    # ---------- 开浏览器 / 清缓存 / 强杀 ----------

    def handle_requests(self) -> None:
        for name in sorted(self.assigned):
            for leaf in node_sync.REQUESTS:
                rel = f"identities/{name}/{leaf}"
                req = _json(node_sync.read(ROOT, rel))
                if req is None:
                    continue
                if leaf == "node_wipe.json":
                    if browser_running(name):
                        continue                    # 浏览器还开着删不了，下一轮再看
                    shutil.rmtree(profile_dir(name) / "cache2", ignore_errors=True)
                    log(f"{name}：清了磁盘缓存")
                elif leaf == "node_kill.json":
                    self.kill(name, "面板要求强杀")
                elif leaf == "node_launch.json":
                    if not self.launch(name, req):
                        continue
                node_sync.write(ROOT, rel, None)

    def launch(self, name: str, req: dict) -> bool:
        """在本机起这个身份的浏览器（和面板 _open_identity 起启动器一样的参数）。还不能起（身份文件没到齐）返回 False"""
        alive = name in self.procs and self.procs[name].poll() is None
        if alive or browser_running(name):
            return True                             # 已经开着：任务命令它自己会去取
        d = identity_dir(name)
        if not (d / "identity.json").is_file() or not (d / "fingerprint.json").is_file():
            return False
        if time.monotonic() - self.last_code > 10:
            self.sync_code()
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "NODE_MODE": "1",
               "NODE_SECRETS": json.dumps(self.secrets(), ensure_ascii=False),
               "PANEL_HEADLESS": "1" if req.get("headless") or self.headless else "0", "PANEL_DESKTOP": str(req.get("desktop") or 0),
               "PANEL_TASK_ID": str(req.get("task_id") or ""), "PANEL_TASK_LAUNCH": "1" if req.get("task_id") else "0",
               "PANEL_SPAWNED_AT": str(time.time())}
        env.pop("PANEL_EXIT_INFO", None)
        if req.get("exit_info"):
            env["PANEL_EXIT_INFO"] = json.dumps(req["exit_info"], ensure_ascii=False)
        (d / "profile").mkdir(parents=True, exist_ok=True)
        self.failed.pop(name, None)
        with open(d / "launch.log", "a", encoding="utf-8") as fh:
            fh.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} 成员机 {self.name} 打开浏览器 =====\n")
            fh.flush()
            from spawn import launcher_command
            self.procs[name] = subprocess.Popen(launcher_command(name), cwd=ROOT,
                                                stdout=fh, stderr=subprocess.STDOUT, env=env, creationflags=CREATE_NO_WINDOW)
        log(f"{name}：开浏览器（任务 {str(req.get('task_id') or '无')[:8]}）")
        return True

    def check_orphans(self) -> None:
        """命令摆着、却没有浏览器在接（面板以为开着，其实刚关了）：等 ORPHAN_LAUNCH 秒还这样就自己起一个"""
        now = time.monotonic()
        for name in sorted(self.assigned):
            command = identity_dir(name) / "command.json"
            alive = name in self.procs and self.procs[name].poll() is None
            if not command.exists() or alive or browser_running(name):
                self.orphans.pop(name, None)
                continue
            since = self.orphans.setdefault(name, now)
            if now - since >= ORPHAN_LAUNCH:
                self.orphans.pop(name, None)
                job = _json(node_sync.read(ROOT, f"identities/{name}/command.json")) or {}
                log(f"{name}：有任务命令却没有浏览器在接，自己开一个")
                self.launch(name, {"task_id": job.get("id") or ""})

    def check_launchers(self) -> None:
        """启动器退出了：返回码不是 0（没正常启动 / 崩了）就记下原因报给面板（面板那一行显示「启动失败」和原因，
        12-07：没带任务开浏览器时失败了面板原来只显示「没开着」，自测干等了 3 分钟）；
        任务还停在排队 / 执行中（启动器崩了，没来得及写结果）就判失败，带上 launch.log 最后几行"""
        for name, proc in list(self.procs.items()):
            code = proc.poll()
            if code is None:
                continue
            self.procs.pop(name, None)
            if code != 0 and not browser_running(name):
                why = self._failure(name, code)
                self.failed[name] = why
                log(f"{name}：浏览器没启动起来：{why}")
            rel = f"identities/{name}/task.json"
            try:
                with task_lock(name):
                    status = _json(node_sync.read(ROOT, rel)) or {}
                    if status.get("state") not in node_sync.ACTIVE_STATES or browser_running(name):
                        continue
                    tail = []
                    try:
                        tail = (identity_dir(name) / "launch.log").read_text("utf-8", errors="replace").strip().splitlines()[-3:]
                    except OSError:
                        pass
                    message = f"成员机 {self.name} 上的浏览器进程退出了（返回码 {code}）" + (f"：{' / '.join(tail)}"[:240] if tail else "")
                    status.update(state="failed", message=message, updated=time.time(),
                                  log=(list(status.get("log") or []) + [f"{time.strftime('%H:%M:%S')} {message}"])[-200:])
                    node_sync.write(ROOT, rel, json.dumps(status, ensure_ascii=False).encode("utf-8"))
                    log(f"{name}：{message}")
            except Exception as e:
                log(f"{name}：判任务失败时出错：{type(e).__name__}: {e}")

    def _failure(self, name: str, code) -> str:
        """启动器为什么退出：launch.log 里这次启动之后最像原因的那一行（报错行优先），带上返回码"""
        try:
            text = (identity_dir(name) / "launch.log").read_text("utf-8", errors="replace")
        except OSError:
            return f"浏览器进程退出了（返回码 {code}），没有日志"
        raw = [l.rstrip() for l in text.split("=====")[-1].splitlines() if l.strip()]
        # 进程退出时 Playwright 收尾打的几行（任务没等到、连接关了）不是原因，跳过
        noise = ("Task was destroyed", "Future exception", "task: <Task", "future: <Future", "TargetClosedError")
        # Python 的报错：「Traceback …」之后第一行不缩进的就是异常本身（比如 camoufox.exceptions.NonFirefoxFingerprint: …，
        # 名字里不一定带 Error）
        found = []
        for i, line in enumerate(raw):
            if line.startswith("Traceback"):
                after = next((l for l in raw[i + 1:] if not l[:1].isspace()), "")
                if after and not any(n in after for n in noise):
                    found.append(after.strip())
        if not found:
            found = [l.strip() for l in raw if ("Error" in l or "错误" in l or "失败" in l or "Exception" in l)
                     and not any(n in l for n in noise)] or [l.strip() for l in raw[-1:]]
        return (f"返回码 {code}：" + (found[-1] if found else "没有输出"))[:300]

    def kill(self, name: str, why: str) -> None:
        proc = self.procs.pop(name, None)
        if proc is not None and proc.poll() is None:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, creationflags=CREATE_NO_WINDOW)
        if browser_running(name):
            for pid in self._browser_pids(name):
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, creationflags=CREATE_NO_WINDOW)
        log(f"{name}：强杀浏览器（{why}）")

    def _browser_pids(self, name: str) -> list:
        """按命令行里的 -profile 路径找这个身份的 camoufox.exe（和 panel._identity_processes 一样的办法）"""
        query = ("Get-CimInstance Win32_Process -Filter \"Name='camoufox.exe'\" | Select-Object ProcessId,CommandLine "
                 "| ConvertTo-Json -Compress")
        try:
            out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", query], capture_output=True,
                                 timeout=20, creationflags=CREATE_NO_WINDOW).stdout.decode("utf-8", "replace").strip()
            rows = json.loads(out) if out else []
        except (OSError, subprocess.TimeoutExpired, ValueError):
            return []
        rows = rows if isinstance(rows, list) else [rows]
        profile = str(profile_dir(name)).lower()
        return [r["ProcessId"] for r in rows if profile in str(r.get("CommandLine") or "").lower()]

    def wipe(self, name: str, why: str) -> None:
        """删掉本机这个身份的浏览器数据（开着就先强杀）"""
        if browser_running(name) or (name in self.procs and self.procs[name].poll() is None):
            self.kill(name, why)
            for _ in range(20):
                if not browser_running(name):
                    break
                time.sleep(0.5)
        shutil.rmtree(profile_dir(name), ignore_errors=True)
        log(f"{name}：删了本机的旧浏览器数据（{why}）")

    # ---------- 主循环 ----------

    def busy(self, resp: dict) -> bool:
        if resp.get("hurry") or any(p.poll() is None for p in self.procs.values()):
            return True
        for name in self.assigned:
            d = identity_dir(name)
            if (d / "command.json").exists() or any((d / leaf).exists() for leaf in node_sync.REQUESTS):
                return True
            status = _json(node_sync.read(ROOT, f"identities/{name}/task.json")) or {}
            if status.get("state") in node_sync.ACTIVE_STATES:
                return True
        return False

    def run(self) -> int:
        self.sync_code(first=True)
        if self.restart:
            return RESTART_CODE
        self.hello()
        wait = 2.0
        while True:
            try:
                resp = self.sync_round()
                self.handle_requests()
                self.check_orphans()
                self.check_launchers()
                if time.monotonic() - self.last_code > CODE_EVERY:
                    self.sync_code()
                if self.restart:
                    return RESTART_CODE
                wait = 2.0
                time.sleep(resp.get("busy", 0.5) if self.busy(resp) else resp.get("idle", 2.0))
            except self.requests.RequestException as e:
                log(f"连不上面板（{type(e).__name__}），{wait:.0f} 秒后再试")
                time.sleep(wait)
                wait = min(wait * 2, 15)
            except SystemExit:
                raise
            except Exception as e:
                log(f"这一轮出错：{type(e).__name__}: {e}\n{traceback.format_exc()[-800:]}")
                time.sleep(2)


@contextmanager
def _null():
    yield


def main() -> int:
    parser = argparse.ArgumentParser(description="成员机程序：从面板拉成员任务、在本机开浏览器执行")
    parser.add_argument("--server", help="面板那台的成员机接口，例如 http://面板那台的局域网IP:8766")
    parser.add_argument("--name", help="这台成员机在面板上的名字")
    parser.add_argument("--token", help="面板「成员机」页面给的令牌")
    parser.add_argument("--headless", action="store_true", default=None, help="这台上的浏览器一律无头（不弹窗口）")
    args = parser.parse_args()
    try:
        conf = json.loads(CONF.read_text("utf-8"))
    except (OSError, ValueError):
        conf = {}
    for key in ("server", "name", "token", "headless"):
        if getattr(args, key):
            conf[key] = getattr(args, key)
    missing = [k for k in ("server", "name", "token") if not conf.get(k)]
    if missing:
        print("缺参数：" + "、".join(missing) + "。第一次运行要带 --server --name --token（之后会存进 node.json）")
        return 2
    node_sync.write(ROOT, "node.json", json.dumps(conf, ensure_ascii=False, indent=1).encode("utf-8"))
    log(f"成员机 {conf['name']} 启动，面板 {conf['server']}，目录 {ROOT}" + ("，浏览器一律无头" if conf.get("headless") else ""))
    return Worker(conf["server"], conf["name"], conf["token"], headless=bool(conf.get("headless"))).run()


if __name__ == "__main__":
    sys.exit(main())
