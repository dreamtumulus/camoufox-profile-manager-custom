"""面板这边的「成员机总管」（多机，12-07 用户定：「这台电脑当管理员机和运行面板 其他机器都从这台电脑取任务」）。

这台电脑跑面板、当管理员机，也算一台成员机（「本机」）；别的 Windows 电脑跑 node_worker.py 当成员机，主动连过来：
  - 每 0.5~2 秒同步一次：报心跳（开着哪些浏览器、哪些身份的浏览器打开过），对齐分给它的身份的那几个文件（规则见 node_sync.py）；
  - 拉代码（成员机不用自己更新代码，这边改了它下一轮就用上）、拉平台登录信息（只放内存；卡号、地址、子域名接口一律不给）。
只有成员（开team车 / 团队轮换里的成员）会被派出去：team_members_join 在每个成员开始前调 ctx.place(成员) 给它挑一台电脑。
管理员、自动注册、开pro车、面板上手动开的身份都留在本机。
身份在哪台电脑记在 identity.json 的 node（空 = 本机）；挑过就固定，那台掉线了下次再挑。

成员机用的端口（默认 8766）只认令牌、只能做上面这几件事；面板网页还是只在本机 127.0.0.1 上能打开。
配置在 config/nodes.json（带令牌，不进 git）：{"host", "port", "local_slots", "nodes": {名字: {"token", "slots", "enabled", "note"}}}
"""

import configparser
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import identity_store
import node_sync
from task_runner import ACTIVE_STATES, task_lock, task_status, write_status

DEFAULT_PORT = 8766
DEFAULT_SLOTS = 5          # 每台默认同时开几个浏览器（12-07 用户：「每台开多少面板可控制 默认5个」）
OFFLINE_AFTER = 15         # 这么多秒没同步 = 不在线
FAIL_AFTER = 60            # 掉线这么多秒，分给它的身份手上没结束的任务按失败处理（12-07 定）
PLACE_WAIT = 180           # 挑电脑时都满了，最多等这么久
RESERVE_SECONDS = 120      # 刚挑给某台的身份，还没在那台开起来之前先占着名额
INTERVAL_BUSY, INTERVAL_IDLE = 0.5, 2.0
CODE_PATTERNS = ("*.py", "scripts/*.py", "platforms/*.py", "pyproject.toml", "uv.lock",
                 "tools/VirtualDesktop.exe")      # 挪窗口到别的虚拟桌面用的小工具（desktop_mover），成员机上也要
SECRET_SECTIONS = ("nocaptcha", "mailbox")      # 加上 platform.* 这些节下发给成员机；别的（team_billing、console_billing、proxy_subdomain…）不给
MAX_BODY = 32 << 20
LOCAL = ""                 # 本机在各处都用空字符串表示，界面上显示「本机」


def label(node: str) -> str:
    return node or "本机"


class NodeHub:
    def __init__(self, root: Path, local_running=None, log=print):
        self.root = Path(root)
        self.conf_path = self.root / "config" / "nodes.json"
        self.lock = threading.RLock()
        self.conf = self._load()
        self.state = {}          # 成员机 -> {seen, ip, version, running, launchers, opened, since}
        self.where = {}          # 身份 -> 成员机（只记在别的电脑上的；本机的不记）
        self.reserved = {}       # 身份 -> (成员机, 到期时刻)
        self.failed_ids = set()  # 掉线判失败过的任务 id（只判一次）
        self.started = time.time()
        self.local_running = local_running or (lambda: 0)
        self.log = log
        self.server = None
        self.rescan()

    # ---------- 配置 ----------

    def _load(self) -> dict:
        try:
            conf = json.loads(self.conf_path.read_text("utf-8"))
        except (OSError, ValueError):
            conf = {}
        conf.setdefault("host", "0.0.0.0")
        conf.setdefault("port", DEFAULT_PORT)
        conf.setdefault("local_slots", DEFAULT_SLOTS)
        conf.setdefault("nodes", {})
        return conf

    def _save(self) -> None:
        node_sync.write(self.root, "config/nodes.json", json.dumps(self.conf, ensure_ascii=False, indent=1).encode("utf-8"))

    def add_node(self, name: str, slots: int = DEFAULT_SLOTS, note: str = "") -> dict:
        name = str(name or "").strip()
        if not name or not name.replace("-", "").replace("_", "").isalnum() or len(name) > 30:
            raise ValueError("成员机名字只能用字母、数字、- 和 _，最长 30 个字")
        with self.lock:
            if name in self.conf["nodes"]:
                raise ValueError(f"已经有叫 {name} 的成员机了")
            token = secrets.token_urlsafe(24)
            self.conf["nodes"][name] = {"token": token, "slots": max(0, int(slots)), "enabled": True, "note": str(note or "")[:100]}
            self._save()
        return {"name": name, "token": token}

    def set_node(self, name: str, slots=None, enabled=None, note=None) -> None:
        with self.lock:
            conf = self.conf["nodes"].get(name)
            if conf is None:
                raise LookupError(f"没有叫 {name} 的成员机")
            if slots is not None:
                conf["slots"] = max(0, int(slots))
            if enabled is not None:
                conf["enabled"] = bool(enabled)
            if note is not None:
                conf["note"] = str(note)[:100]
            self._save()

    def new_token(self, name: str) -> str:
        with self.lock:
            conf = self.conf["nodes"].get(name)
            if conf is None:
                raise LookupError(f"没有叫 {name} 的成员机")
            conf["token"] = secrets.token_urlsafe(24)
            self._save()
            return conf["token"]

    def remove_node(self, name: str) -> None:
        with self.lock:
            if self.conf["nodes"].pop(name, None) is None:
                raise LookupError(f"没有叫 {name} 的成员机")
            self.state.pop(name, None)
            self._save()

    def set_local_slots(self, slots: int) -> None:
        with self.lock:
            self.conf["local_slots"] = max(0, int(slots))
            self._save()

    # ---------- 身份在哪台电脑 ----------

    def rescan(self) -> None:
        """从各身份的 identity.json 重读「在哪台电脑」（启动时、每分钟一次，顺带清掉已删除的身份）"""
        where = {}
        for item in identity_store.list_identities():
            if item.get("node"):
                where[item["name"]] = item["node"]
        with self.lock:
            self.where = where

    def node_of(self, name: str) -> str:
        return self.where.get(name, LOCAL)

    def is_remote(self, name: str) -> bool:
        return bool(self.where.get(name))

    def assigned(self, node: str) -> list:
        with self.lock:
            return sorted(n for n, w in self.where.items() if w == node)

    def assign(self, name: str, node: str) -> None:
        """把身份固定到某台电脑（LOCAL = 本机）。它的浏览器开着的话先关掉再挪（别的电脑上没有它的浏览器数据）"""
        name = identity_store.validate_name(name)
        if node and node not in self.conf["nodes"]:
            raise LookupError(f"没有叫 {node} 的成员机")
        if identity_store.is_running(name) and self.node_of(name) != node:
            raise RuntimeError(f"「{name}」的浏览器还开着（在{label(self.node_of(name))}），先关掉再换电脑")
        identity_store.set_node(name, node)
        with self.lock:
            if node:
                self.where[name] = node
            else:
                self.where.pop(name, None)

    def online(self, node: str) -> bool:
        if node == LOCAL:
            return True
        st = self.state.get(node)
        return bool(st) and time.time() - st["seen"] < OFFLINE_AFTER

    def enabled(self, node: str) -> bool:
        return node == LOCAL or bool((self.conf["nodes"].get(node) or {}).get("enabled"))

    def _remote_state(self, name: str) -> dict:
        node = self.where.get(name)
        if not node or not self.online(node):
            return {}
        return self.state.get(node) or {}

    def running(self, name: str) -> bool:
        return name in (self._remote_state(name).get("running") or ())

    def launcher_alive(self, name: str) -> bool:
        return name in (self._remote_state(name).get("launchers") or ())

    def launch_failure(self, name: str) -> str:
        """这个身份上次在成员机上开浏览器失败的原因（成员机报的）；没失败、或者已经开起来了返回空字符串"""
        state = self._remote_state(name)
        if name in (state.get("running") or ()):
            return ""
        return str((state.get("failed") or {}).get(name) or "")

    def opened(self, name: str) -> bool:
        """这个身份的浏览器在它那台电脑上打开过（profile 里有 cookies.sqlite）。成员机不在线时按「打开过」算（宁可多清一次）"""
        node = self.where.get(name)
        if node and not self.online(node):
            return True
        return name in (self._remote_state(name).get("opened") or ())

    # ---------- 给成员挑电脑 ----------

    def _used(self, node: str) -> int:
        now = time.monotonic()
        with self.lock:
            for name, (where, until) in list(self.reserved.items()):
                if until < now or (where and name in (self.state.get(where) or {}).get("running", ())):
                    self.reserved.pop(name, None)
            held = sum(1 for where, _ in self.reserved.values() if where == node)
        if node == LOCAL:
            return self.local_running() + held
        st = self.state.get(node) or {}
        return len(st.get("running") or ()) + held

    def slots(self, node: str) -> int:
        if node == LOCAL:
            return int(self.conf.get("local_slots", DEFAULT_SLOTS))
        return int((self.conf["nodes"].get(node) or {}).get("slots", DEFAULT_SLOTS))

    def free(self) -> list:
        """[(电脑, 空着几个名额)]，本机在前"""
        out = [(LOCAL, self.slots(LOCAL) - self._used(LOCAL))]
        for node in sorted(self.conf["nodes"]):
            if self.enabled(node) and self.online(node):
                out.append((node, self.slots(node) - self._used(node)))
        return out

    def place(self, name: str, cancelled=None, wait: float = PLACE_WAIT, log=None) -> str:
        """给成员挑一台电脑：已经固定在一台在线的电脑上就不动；没有（或那台掉线了）就挑空名额最多的（一样多先本机）。
        都满了等着（最多 wait 秒，cancelled() 为真就不等了）。返回挑中的电脑（LOCAL = 本机）"""
        name = identity_store.validate_name(name)
        current = self.node_of(name)
        if current and self.online(current) and self.enabled(current):
            return current
        if not any(conf.get("enabled") for conf in self.conf["nodes"].values()):
            # 一台成员机都没配（或都停用了）：和以前一样全在本机跑，本机也不限名额
            if current:
                self.assign(name, LOCAL)
            return LOCAL
        deadline, said = time.monotonic() + wait, False
        while True:
            best = max(self.free(), key=lambda x: x[1])
            if best[1] > 0:
                break
            if cancelled is not None and cancelled():
                raise RuntimeError("取消了")
            if time.monotonic() > deadline:
                raise RuntimeError(f"所有电脑的名额都满了（等了 {wait:.0f} 秒）：" +
                                   "、".join(f"{label(n)} 空 {max(0, f)}" for n, f in self.free()))
            if log and not said:
                log("所有电脑的名额都满了，等空出名额：" + "、".join(f"{label(n)} 空 {max(0, f)}" for n, f in self.free()))
                said = True
            time.sleep(2)
        node = best[0]
        if node != current:
            self.assign(name, node)
        with self.lock:
            self.reserved[name] = (node, time.monotonic() + RESERVE_SECONDS)
        return node

    # ---------- 给成员机发请求（写进身份目录，下一轮同步过去） ----------

    def _request(self, name: str, kind: str, data: dict) -> None:
        body = json.dumps({**data, "at": time.time()}, ensure_ascii=False).encode("utf-8")
        node_sync.write(self.root, f"identities/{name}/node_{kind}.json", body)

    def request_launch(self, name: str, exit_info=None, headless: bool = False, desktop: int = 0, task_id: str = "") -> None:
        node = self.node_of(name)
        if not self.online(node):
            raise RuntimeError(f"「{name}」在成员机 {node} 上，那台现在不在线（{self._seen_text(node)}）")
        self._request(name, "launch", {"exit_info": exit_info, "headless": bool(headless), "desktop": int(desktop or 0),
                                       "task_id": task_id or ""})

    def request_kill(self, name: str) -> None:
        self._request(name, "kill", {})

    def clear_cache(self, name: str) -> None:
        """清这个身份的磁盘缓存（profile/cache2）：成员机在浏览器关着的时候删"""
        self._request(name, "wipe", {"what": "cache"})

    def _seen_text(self, node: str) -> str:
        st = self.state.get(node)
        return f"{time.time() - st['seen']:.0f} 秒前同步过" if st else "面板这次启动后还没连上来过"

    # ---------- 成员机发来的请求 ----------

    def auth(self, token: str) -> str:
        for node, conf in self.conf["nodes"].items():
            if token and secrets.compare_digest(str(conf.get("token") or ""), token):
                if not conf.get("enabled"):
                    raise PermissionError(f"成员机 {node} 被停用了")
                return node
        raise PermissionError("令牌不对")

    def hello(self, node: str, body: dict, ip: str) -> dict:
        self._touch(node, body, ip)
        self.log(f"成员机 {node} 连上来了（{ip}，代码 {str(body.get('version') or '?')[:12]}）")
        return {"ok": True, "node": node, "slots": self.slots(node), "busy": INTERVAL_BUSY, "idle": INTERVAL_IDLE,
                "time": time.time()}

    def _touch(self, node: str, body: dict, ip: str) -> None:
        with self.lock:
            st = self.state.setdefault(node, {"since": time.time()})
            was_offline = time.time() - st.get("seen", 0) >= OFFLINE_AFTER
            st.update(seen=time.time(), ip=ip, version=str(body.get("version") or ""),
                      running=set(body.get("running") or ()), launchers=set(body.get("launchers") or ()),
                      opened=set(body.get("opened") or ()), python=str(body.get("python") or ""),
                      failed=dict(body.get("failed") or {}))
            if was_offline:
                st["since"] = time.time()

    def sync(self, node: str, body: dict, ip: str) -> dict:
        """一轮同步（规则见 node_sync.py 开头）。只处理分给这台的身份的那几个文件"""
        self._touch(node, body, ip)
        names = self.assigned(node)
        mine = set(names)
        files = body.get("files") or {}
        paths = set()
        for name in names:
            paths.update(node_sync.identity_paths(self.root, name))
        paths.update(rel for rel in files if node_sync.owner(rel, mine))
        put, ack, conflict = {}, {}, {}
        for rel in sorted(paths):
            name = node_sync.owner(rel, mine)
            if name is None:
                continue
            entry = files.get(rel) or {}
            local, base = entry.get("h"), entry.get("b")
            guard = self._lock_for(rel, name)
            if guard is None:
                continue                              # 拿不到锁（身份正在重建 / 面板正忙）：这个文件下一轮再对
            with guard:
                data = node_sync.read(self.root, rel)
                have = node_sync.digest(data)
                gone = rel.startswith("identities/") and not (self.root / "identities" / name / "identity.json").is_file()
                if local != base:                     # 成员机改了
                    if have == local:
                        ack[rel] = local              # 两边改成一样的了
                    elif have == base and not gone:
                        new = node_sync.unpack(entry.get("data")) if local is not None else None
                        if local is not None and node_sync.digest(new) != local:
                            continue                  # 内容和它报的哈希对不上（传坏了），这一轮不认
                        node_sync.write(self.root, rel, new)
                        ack[rel] = local
                    else:                             # 两边都改了（或者这边身份正在重建）：把这边的发回去，成员机合并
                        conflict[rel] = {"h": have, "data": node_sync.pack(data)}
                elif have != base:                    # 只有面板改了
                    put[rel] = {"h": have, "data": node_sync.pack(data)}
        done = self._outbox(node, body.get("outbox") or {})
        busy = any(rel.endswith(("command.json", "node_launch.json", "node_kill.json", "node_wipe.json")) for rel in put)
        return {"assigned": names, "put": put, "ack": ack, "conflict": conflict, "outbox_ack": done,
                "slots": self.slots(node), "busy": INTERVAL_BUSY, "idle": INTERVAL_IDLE, "hurry": busy, "time": time.time()}

    def _lock_for(self, rel: str, name: str):
        """身份目录里的文件和面板 / 启动器用同一把锁（task_runner.task_lock），免得同步写进去的时候面板正在排任务。
        返回已经拿到的锁（用 with 释放）；拿不到返回 None。不在身份目录里的文件不用锁"""
        if not rel.startswith("identities/"):
            return _NoLock()
        if not (self.root / "identities" / name).is_dir():
            return _NoLock()
        lock = task_lock(name)
        try:
            lock.__enter__()
        except (OSError, RuntimeError):
            return None
        return _Held(lock)

    def _outbox(self, node: str, items: dict) -> list:
        done = []
        for key, item in list(items.items())[:200]:
            try:
                kind, data = item.get("kind"), item.get("data") or {}
                if kind == "remember_account":
                    from platforms.base import remember_account
                    remember_account(str(data["platform"]), data["account_id"], str(data["email"]))
                else:
                    self.log(f"成员机 {node} 交来不认识的事：{kind}")
            except Exception as e:
                self.log(f"成员机 {node} 交来的事没办成（{key}）：{type(e).__name__}: {e}")
            done.append(key)
        return done

    def code_manifest(self) -> dict:
        out = {}
        for pattern in CODE_PATTERNS:
            for path in self.root.glob(pattern):
                rel = path.relative_to(self.root).as_posix()
                if path.is_file() and not path.name.startswith("test_"):
                    out[rel] = node_sync.digest(path.read_bytes())
        return out

    def code_files(self, paths) -> dict:
        allowed = self.code_manifest()
        return {rel: node_sync.pack((self.root / rel).read_bytes()) for rel in (paths or [])[:500] if rel in allowed}

    def secrets_bundle(self) -> dict:
        """下发给成员机的配置：平台账号（登录拿 token 用）、打码密钥、取信接口；平台 token 和「平台账号 ID → 邮箱」记录。
        卡号、地址、子域名接口不给（成员不付款，子域名由面板这边要）"""
        cp = configparser.ConfigParser()
        try:
            cp.read(self.root / "config" / "secrets.ini", encoding="utf-8")
        except (OSError, configparser.Error):
            pass
        # 原样（raw）给：成员机那边还会再按 ini 的规则解析一次，值里的 %% 不能在这边先变成 %
        ini = {s: {k: cp.get(s, k, raw=True) for k in cp[s]} for s in cp.sections()
               if s in SECRET_SECTIONS or s.startswith("platform.")}
        out = {"ini": ini}
        for key, file in (("tokens", "platform_tokens.json"), ("accounts", "platform_accounts.json")):
            try:
                out[key] = json.loads((self.root / "config" / file).read_text("utf-8"))
            except (OSError, ValueError):
                out[key] = {}
        return out

    # ---------- 掉线的成员机：手上的任务判失败 ----------

    def check_offline(self) -> None:
        now = time.time()
        for node in list(self.conf["nodes"]):
            if self.online(node):
                continue
            st = self.state.get(node)
            gone = now - (st["seen"] if st else self.started)
            if gone < FAIL_AFTER:
                continue
            for name in self.assigned(node):
                try:
                    with task_lock(name):
                        status = task_status(name) or {}
                        if status.get("state") not in ACTIVE_STATES or status.get("id") in self.failed_ids:
                            continue
                        # 掉线前才排上的也算：排队时刻离现在不到 FAIL_AFTER 的再等等（成员机可能正在重连）
                        if now - float(status.get("queued_at") or 0) < FAIL_AFTER:
                            continue
                        self.failed_ids.add(status.get("id"))
                        message = f"成员机 {node} 掉线 {gone:.0f} 秒（{self._seen_text(node)}），任务按失败处理"
                        log = list(status.get("log") or []) + [f"{time.strftime('%H:%M:%S')} {message}"]
                        write_status(name, {**status, "state": "failed", "message": message, "log": log[-200:],
                                            "updated": time.time()}, expected_id=status.get("id"))
                        self.log(f"{name}：{message}")
                except Exception as e:
                    self.log(f"判 {name} 的任务失败时出错：{type(e).__name__}: {e}")

    def _housekeeping(self) -> None:
        tick = 0
        while True:
            time.sleep(5)
            tick += 1
            try:
                self.check_offline()
                if tick % 12 == 0:
                    self.rescan()
            except Exception as e:
                self.log(f"成员机巡检出错：{type(e).__name__}: {e}")

    # ---------- 给面板网页看 ----------

    def view(self) -> dict:
        now = time.time()
        nodes = []
        for name, conf in sorted(self.conf["nodes"].items()):
            st = self.state.get(name) or {}
            nodes.append({"name": name, "online": self.online(name), "enabled": bool(conf.get("enabled")),
                          "slots": int(conf.get("slots", DEFAULT_SLOTS)), "note": conf.get("note", ""),
                          "running": sorted(st.get("running") or ()), "ip": st.get("ip", ""),
                          "seen_ago": round(now - st["seen"], 1) if st.get("seen") else None,
                          "version": st.get("version", ""), "assigned": len(self.assigned(name)),
                          "token_tail": str(conf.get("token") or "")[-4:]})
        return {"local": {"slots": self.slots(LOCAL), "running": self.local_running()},
                "nodes": nodes, "listen": f"{self.conf['host']}:{self.conf['port']}", "free": self.free(),
                "address": self.address()}

    def address(self) -> str:
        """成员机连这台面板用的地址：接口只听本机（127.0.0.1）就是本机地址；听所有网卡就用这台的局域网 IP（192.168 / 10. / 172.16~31 开头、
        不是 TUN 之类的虚拟网卡优先 192.168）"""
        host, port = str(self.conf["host"]), int(self.conf["port"])
        if host not in ("0.0.0.0", "", "::"):
            return f"http://{host}:{port}"
        import ipaddress
        import socket
        found = []
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                ip = info[4][0]
                if ipaddress.ip_address(ip).is_private and not ip.startswith(("127.", "169.254.")) and ip not in found:
                    found.append(ip)
        except OSError:
            pass
        found.sort(key=lambda ip: (not ip.startswith("192.168."), not ip.startswith("10."), ip))
        return f"http://{found[0] if found else '本机局域网IP'}:{port}"

    # ---------- 启动 ----------

    def start(self) -> None:
        hub = self

        class Handler(BaseHTTPRequestHandler):
            def _json(self, code: int, data) -> None:
                body = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _node(self) -> str:
                auth = self.headers.get("Authorization") or ""
                return hub.auth(auth[7:].strip() if auth.startswith("Bearer ") else "")

            def _body(self) -> dict:
                size = int(self.headers.get("Content-Length") or 0)
                if size > MAX_BODY:
                    raise ValueError("请求太大")
                return json.loads(self.rfile.read(size) or b"{}") if size else {}

            def _route(self, method: str) -> None:
                try:
                    node = self._node()
                    ip = self.client_address[0]
                    if method == "POST" and self.path == "/node/hello":
                        self._json(200, hub.hello(node, self._body(), ip))
                    elif method == "POST" and self.path == "/node/sync":
                        self._json(200, hub.sync(node, self._body(), ip))
                    elif method == "GET" and self.path == "/node/code":
                        self._json(200, {"files": hub.code_manifest()})
                    elif method == "POST" and self.path == "/node/code/files":
                        self._json(200, {"files": hub.code_files(self._body().get("paths"))})
                    elif method == "GET" and self.path == "/node/secrets":
                        self._json(200, hub.secrets_bundle())
                    else:
                        self._json(404, {"error": "不存在的地址"})
                except PermissionError as e:
                    self._json(401, {"error": str(e)})
                except (ValueError, LookupError) as e:
                    self._json(400, {"error": str(e)})
                except Exception as e:
                    hub.log(f"成员机接口出错：{type(e).__name__}: {e}")
                    self._json(500, {"error": f"{type(e).__name__}: {e}"})

            def do_GET(self):
                self._route("GET")

            def do_POST(self):
                self._route("POST")

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer((self.conf["host"], int(self.conf["port"])), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True, name="node-hub").start()
        threading.Thread(target=self._housekeeping, daemon=True, name="node-housekeeping").start()
        self.log(f"成员机接口：{self.conf['host']}:{self.conf['port']}（{len(self.conf['nodes'])} 台成员机，本机名额 {self.slots(LOCAL)}）")


class _NoLock:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Held:
    """已经拿到的 task_lock：with 退出时放掉"""

    def __init__(self, lock):
        self.lock = lock

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return self.lock.__exit__(*exc)
