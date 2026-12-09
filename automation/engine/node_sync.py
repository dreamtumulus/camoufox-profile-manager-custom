"""多机（成员机拉任务）的文件同步规则：面板（node_hub.py）和成员机（node_worker.py）共用。只有纯函数和读写小文件，不碰网络。

为什么要同步文件（12-07 读代码时发现）：成员任务和面板之间不只是「下任务、报进度」，还靠身份目录里和 logs/ 下的小文件传东西：
  command.json / task.json / cancel / continue     下任务、报进度、取消、继续（task_runner 的文件协议）
  account.json / identity.json                       脚本往账号配置里写结果（login_sso 写进没进团队），启动器记指纹盐、窗口尺寸
  platform_proxy.txt、logs/platform_proxy/<身份>.txt 上架用的代理交接（team_members_join 写、team_onboard 读）
  logs/sso_gate/<闸>.ready / .go / .stop             团队轮换的 SSO 点击闸门（scripts/sso_gate.py）
浏览器那边的代码完全照旧读写本机文件；成员机程序把这些文件和面板上的同一份对齐。profile（浏览器数据）不同步，只在成员机本地。

对齐办法（成员机发起，每 0.5~2 秒一次）：成员机报上每个文件「现在的哈希」和「上次两边对齐时的哈希（base）」，改过的带上内容。
面板按三方比较：只有成员机改了 → 面板照写；只有面板改了 → 发给成员机照写；两边都改了 → 面板把自己的内容发回去，
成员机用 resolve() 合并后写下，下一轮再当成「成员机改了」传上去。
路径一律是相对项目根目录、用 / 分隔的字符串。
"""

import base64
import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Optional

# 身份目录里要同步的文件。node_launch / node_kill / node_wipe 是面板发给成员机的「开浏览器 / 强杀 / 清缓存」请求，成员机办完就删
IDENTITY_FILES = ("identity.json", "fingerprint.json", "account.json", "task.json", "command.json", "cancel", "continue",
                  "locked", "note.txt", "group.txt", "team_seats.json", "platform_proxy.txt", "magic_link.txt",
                  "node_launch.json", "node_kill.json", "node_wipe.json")
REQUESTS = ("node_wipe.json", "node_kill.json", "node_launch.json")     # 成员机按这个顺序办：先清缓存、再强杀、最后开
MERGE_JSON = ("account.json", "identity.json")       # 两边都改了时按键合并（各自改的键都留下）
HANDOFF_DIR = "logs/platform_proxy"                   # 同 scripts/team_onboard.HANDOFF_DIR
GATE_DIR = "logs/sso_gate"                            # 同 scripts/sso_gate.GATE_DIR
OUTBOX_DIR = "logs/node_outbox"                       # 成员机上要交给面板办的事（比如平台账号 ID → 邮箱），只往面板传
ACTIVE_STATES = ("queued", "running", "waiting")      # 同 task_runner.ACTIVE_STATES
_SAFE = re.compile(r"[^A-Za-z0-9._@-]")
_NAME_OK = re.compile(r"^[^/\\:*?\"<>|\x00-\x1f]{1,200}$")


def digest(data: Optional[bytes]) -> Optional[str]:
    """文件内容的指纹；文件不存在是 None"""
    return None if data is None else hashlib.sha1(data).hexdigest()[:24]


def safe_name(name: str) -> str:
    """身份名里只留文件名能用的字符（和 sso_gate.token、team_onboard.handoff_path 的规则一致）"""
    return _SAFE.sub("_", name)


def pack(data: Optional[bytes]) -> Optional[str]:
    return None if data is None else base64.b64encode(data).decode("ascii")


def unpack(text: Optional[str]) -> Optional[bytes]:
    return None if text is None else base64.b64decode(text)


def read(root: Path, rel: str) -> Optional[bytes]:
    try:
        return (root / rel).read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return None
    except PermissionError:
        time.sleep(0.05)          # Windows 上正被别人原子替换，等一下再读一次
        try:
            return (root / rel).read_bytes()
        except OSError:
            return None


def write(root: Path, rel: str, data: Optional[bytes]) -> None:
    """写文件（先写临时文件再原子替换）；data 是 None 就删掉"""
    path = root / rel
    if data is None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.sync")
    tmp.write_bytes(data)
    for _ in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.05)
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def identity_paths(root: Path, name: str) -> list:
    """这个身份要同步的路径（不管现在存不存在）：身份目录里的那几个文件 + 上架代理交接文件 + 名字里带它的 SSO 闸文件"""
    paths = [f"identities/{name}/{f}" for f in IDENTITY_FILES]
    safe = safe_name(name)
    paths.append(f"{HANDOFF_DIR}/{safe}.txt")
    gate = root / GATE_DIR
    if gate.is_dir():
        paths.extend(f"{GATE_DIR}/{p.name}" for p in gate.iterdir() if safe in p.name and p.is_file()
                     and not p.name.endswith(".sync"))
    return paths


def owner(rel: str, names) -> Optional[str]:
    """这条路径属于 names 里的哪个身份（只认 identity_paths 那几种）；不属于任何一个、或者路径不对，返回 None。
    面板用它挡住成员机乱写：成员机只能动分给它的身份的这几个文件"""
    if not isinstance(rel, str) or ".." in rel or "\\" in rel or rel.startswith("/") or ":" in rel:
        return None
    parts = rel.split("/")
    if len(parts) == 3 and parts[0] == "identities" and parts[2] in IDENTITY_FILES:
        return parts[1] if parts[1] in names else None
    if len(parts) == 3 and "/".join(parts[:2]) == HANDOFF_DIR:
        return next((n for n in names if parts[2] == f"{safe_name(n)}.txt"), None)
    if len(parts) == 3 and "/".join(parts[:2]) == GATE_DIR and _NAME_OK.match(parts[2]):
        return next((n for n in names if safe_name(n) in parts[2]), None)
    return None


def _json(data: Optional[bytes]):
    if data is None:
        return None
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None


def _resolve_task(local: Optional[bytes], server: Optional[bytes]) -> Optional[bytes]:
    """task.json 两边都改了：
      不是同一个任务 → 排队时间（queued_at）晚的那个（新排的任务不能被旧任务的收尾覆盖）；
      同一个任务、一边已经结束一边还在跑 → 结束的那个（面板判了失败 / 取消，或者成员机已经跑完）；
      都在跑或都结束了 → updated 晚的那个"""
    lo, so = _json(local), _json(server)
    if not isinstance(lo, dict) or not isinstance(so, dict):
        return server
    if lo.get("id") != so.get("id"):
        return local if (lo.get("queued_at") or 0) > (so.get("queued_at") or 0) else server
    la, sa = lo.get("state") in ACTIVE_STATES, so.get("state") in ACTIVE_STATES
    if la != sa:
        return server if la else local
    return local if (lo.get("updated") or 0) > (so.get("updated") or 0) else server


_MISSING = object()


def _merge_dict(rel: str, base: Optional[bytes], local: Optional[bytes], server: Optional[bytes]) -> Optional[bytes]:
    """account.json / identity.json 两边都改了：以面板的为底，成员机这边改过的键（和 base 比）用成员机的。
    面板删了整个文件（重建身份）就听面板的"""
    so, lo, bo = _json(server), _json(local), _json(base)
    if not isinstance(so, dict) or not isinstance(lo, dict):
        return server
    bo = bo if isinstance(bo, dict) else {}
    out = dict(so)
    for key in set(bo) | set(lo):
        if lo.get(key, _MISSING) != bo.get(key, _MISSING):
            if key in lo:
                out[key] = lo[key]
            else:
                out.pop(key, None)
    if out == so:
        return server
    indent = 2 if rel.endswith("account.json") else None      # 和 identity_store 写这两个文件的格式一致
    return json.dumps(out, ensure_ascii=False, indent=indent).encode("utf-8")


def resolve(rel: str, base: Optional[bytes], local: Optional[bytes], server: Optional[bytes]) -> Optional[bytes]:
    """两边都改了同一个文件，留哪个（返回要写下的内容，None = 删掉）。没有特别规则的一律听面板的
    （command.json / cancel / continue / node_*：成员机这边是「用掉了删掉」，面板那边是「又发了一个新的」，当然要新的）"""
    leaf = rel.rsplit("/", 1)[-1]
    if leaf == "task.json":
        return _resolve_task(local, server)
    if leaf in MERGE_JSON and rel.startswith("identities/"):
        return _merge_dict(rel, base, local, server)
    return server


def outbox(root: Path, kind: str, data: dict) -> Path:
    """成员机上要交给面板办的一件事（比如上架成功后记「平台账号 ID → 邮箱」）：写一个小文件，成员机程序下一轮带给面板，
    面板办完回执，成员机再删。不在成员机上（面板本机）不要调这个，直接办"""
    folder = root / OUTBOX_DIR
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{time.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:10]}.json"
    write(root, f"{OUTBOX_DIR}/{path.name}", json.dumps({"kind": kind, "data": data, "at": time.time()},
                                                         ensure_ascii=False).encode("utf-8"))
    return path


def node_mode() -> bool:
    """这个进程是不是成员机上的浏览器启动器（成员机程序起启动器时带 NODE_MODE=1）"""
    return os.environ.get("NODE_MODE") == "1"


def node_secrets() -> dict:
    """成员机启动器从环境变量拿到的、面板下发的配置（只在内存里，不落盘）：
    {"ini": {节名: {键: 值}}, "tokens": platform_tokens.json 的内容, "accounts": platform_accounts.json 的内容}"""
    raw = os.environ.get("NODE_SECRETS") or ""
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}
