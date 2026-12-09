"""身份存储：每个身份一个目录，固定指纹 + 独立代理 + Firefox 配置目录（cookie、登录状态都在里面）。

identities/<名称>/identity.json      名称、创建时间、代理、语言（首次打开时按出口国家确定）、邮箱（account.json 的镜像）
identities/<名称>/account.json       账号配置，任意 JSON 对象，脚本里按键名取值（可在面板编辑，也可直接改文件）。
                                     第一个键 email 是这个身份的邮箱，以这里为准；面板列表第一列显示的就是它
identities/<名称>/fingerprint.json   创建时生成的指纹，之后每次启动都用它，保证是同一台"机器"
identities/<名称>/profile/           Firefox 用户数据目录
identities/<名称>/locked             锁定标记：文件存在 = 已锁定，面板拒绝对它做任何操作。
                                     单独一个文件而不写进 identity.json，免得和启动器改写 identity.json 互相覆盖
identities/<名称>/note.txt           备注（纯文本，一行），面板列表里随时改；同样单独一个文件，锁定的也能改
"""

import base64
import binascii
import hashlib
import hmac
import json
import os
import random
import re
import shutil
import struct
import sys
import threading
import time
from pathlib import Path
from typing import Optional
from urllib.parse import quote, unquote, urlsplit

from camoufox.fingerprints import generate_fingerprint
from camoufox.utils import get_screen_cons

from naming import random_domain

ROOT = Path(__file__).resolve().parent / "identities"
# 和本机同系统：WebGL 报本机显卡，canvas 不需要加噪声
OS = "windows"
FINGERPRINT_MAX_RETRIES = 12
PROXY_SCHEMES = ("http", "https", "socks5")
# 给浏览器设代理时把这些网关域名换成 IP（见 browser_proxy）
BROWSER_PROXY_HOSTS = {"gw.arjfr.org": "179.253.232.20"}
# 这些网关连接时一律套 TLS（http:// 改成 https://，由本地中转和网关握手）。11-16 查实的根因：
# 明文 CONNECT 里的域名（accounts.google.com 等）被国内防火墙看到会回 RST，而且之后约 1~2 分钟内
# 本机到「网关 IP:同一端口」的所有连接都被 RST（连坐），claude.ai、hCaptcha 跟着失败；
# 换端口不受影响，从日本服务器测完全正常，套 TLS 后不再出现。所有端口都实测支持 TLS。
TLS_PROXY_HOSTS = {"179.253.232.20", "gw.arjfr.org"}

_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}

# 面板 API 和自动注册可以在不同线程里同时建号。建号过程串行化，
# 使“查已有指纹 -> 生成 -> 预留 -> 写入”成为一个原子流程。
_identity_create_lock = threading.Lock()
_fingerprint_cache_root: Optional[Path] = None
_fingerprint_digest_counts: dict[str, int] = {}
_fingerprint_by_name: dict[str, str] = {}


def _fingerprint_digest(fingerprint: dict) -> str:
    """计算与 fingerprint.json 正式写入格式相同的摘要。"""
    payload = json.dumps(fingerprint, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _fingerprint_file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fingerprint_index_path() -> Path:
    return ROOT.parent / "config" / "fingerprint_index.json"


def _save_fingerprint_index() -> None:
    by_hash: dict[str, list[str]] = {}
    for name, digest in _fingerprint_by_name.items():
        by_hash.setdefault(digest, []).append(name)
    path = _fingerprint_index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_json(
        path,
        {
            "version": 1,
            "algorithm": "sha256",
            "source": "identities/<name>/fingerprint.json raw bytes",
            "index_path": str(path),
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "identity_dirs_scanned": len(_fingerprint_by_name),
            "fingerprint_count": len(_fingerprint_by_name),
            "unique_hash_count": len(by_hash),
            "missing_fingerprint": [],
            "by_name": _fingerprint_by_name,
            "by_hash": by_hash,
        },
        indent=2,
    )


def _load_fingerprint_digest_counts() -> dict[str, int]:
    """加载索引，并只重读索引写入后新增或改动的真实指纹文件。"""
    global _fingerprint_cache_root, _fingerprint_digest_counts, _fingerprint_by_name
    root = ROOT.resolve()
    if _fingerprint_cache_root == root:
        return _fingerprint_digest_counts

    index_path = _fingerprint_index_path()
    indexed: dict[str, str] = {}
    index_mtime_ns = -1
    try:
        saved = json.loads(index_path.read_text("utf-8"))
        if saved.get("algorithm") == "sha256" and isinstance(saved.get("by_name"), dict):
            indexed = {
                str(name): str(digest)
                for name, digest in saved["by_name"].items()
                if isinstance(name, str) and isinstance(digest, str)
            }
            index_mtime_ns = index_path.stat().st_mtime_ns
    except (OSError, ValueError, TypeError):
        pass

    counts: dict[str, int] = {}
    by_name: dict[str, str] = {}
    if ROOT.is_dir():
        for directory in ROOT.iterdir():
            if not directory.is_dir() or directory.name.startswith(".deleting-"):
                continue
            path = directory / "fingerprint.json"
            try:
                stat = path.stat()
                digest = indexed.get(directory.name)
                if digest is None or stat.st_mtime_ns > index_mtime_ns:
                    digest = _fingerprint_file_digest(path)
            except OSError:
                continue
            by_name[directory.name] = digest
            counts[digest] = counts.get(digest, 0) + 1

    _fingerprint_cache_root = root
    _fingerprint_digest_counts = counts
    _fingerprint_by_name = by_name
    try:
        _save_fingerprint_index()
    except OSError:
        pass  # 索引不可写时仍可用本次从真实文件得到的内存索引。
    return counts


def _reserve_unique_fingerprint() -> tuple[dict, str]:
    """生成并预留一个全局未使用的 fpgen 指纹。"""
    counts = _load_fingerprint_digest_counts()
    for _ in range(FINGERPRINT_MAX_RETRIES):
        fingerprint = generate_fingerprint(os=OS, screen=get_screen_cons(headless=False))
        digest = _fingerprint_digest(fingerprint)
        if counts.get(digest, 0):
            continue
        counts[digest] = 1
        return fingerprint, digest
    raise RuntimeError(
        f"连续生成 {FINGERPRINT_MAX_RETRIES} 次仍没有得到未使用的设备指纹，请重试"
    )


def _release_fingerprint_reservation(digest: str) -> None:
    count = _fingerprint_digest_counts.get(digest, 0)
    if count <= 1:
        _fingerprint_digest_counts.pop(digest, None)
    else:
        _fingerprint_digest_counts[digest] = count - 1


def validate_name(name: str) -> str:
    """名称直接用作文件夹名，按 Windows 的规则校验"""
    name = (name or "").strip()
    if not name:
        raise ValueError("名称不能为空")
    if len(name) > 50:
        raise ValueError("名称不能超过 50 个字符")
    if _INVALID_CHARS.search(name):
        raise ValueError('名称不能包含 \\ / : * ? " < > | 这些字符')
    if name.endswith(".") or name.split(".")[0].upper() in _RESERVED:
        raise ValueError("这个名称不能用作 Windows 文件夹名")
    return name


def normalize_proxy(text: Optional[str]) -> Optional[str]:
    """把用户输入的代理整理成 scheme://user:pass@host:port，空输入返回 None。

    支持：http://host:port、socks5://user:pass@host:port、host:port、user:pass@host:port、
    host:port:user:pass（代理商常见格式）；不写协议时默认 http
    """
    text = (text or "").strip()
    if not text:
        return None
    if "://" not in text and "@" in text:
        text = f"http://{text}"
    elif "://" not in text:
        parts = text.split(":", 3)
        if len(parts) == 2:
            text = f"http://{text}"
        elif len(parts) == 4:
            host, port, user, password = parts
            text = f"http://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}"
        else:
            raise ValueError("代理格式不对，例如 http://user:pass@1.2.3.4:8080 或 1.2.3.4:8080:user:pass")
    parts = urlsplit(text)
    if parts.scheme.lower() not in PROXY_SCHEMES:
        raise ValueError(f"只支持 {' / '.join(PROXY_SCHEMES)} 代理")
    try:
        port = parts.port
    except ValueError:
        port = None
    if not parts.hostname or not port:
        raise ValueError("代理缺少主机或端口，例如 http://1.2.3.4:8080")
    auth = ""
    if parts.username:
        auth = f"{quote(unquote(parts.username), safe='')}:{quote(unquote(parts.password or ''), safe='')}@"
    return f"{parts.scheme.lower()}://{auth}{parts.hostname}:{port}"


# 保存身份代理时做的关键字替换（11-27 用户要求：代理里的 os_linux 一律存成 os_windows）
PROXY_SAVE_REPLACE = {"os_linux": "os_windows"}


def saved_proxy(text: Optional[str]) -> Optional[str]:
    """要存进 identity.json 的代理：规范化 + 关键字替换。新建身份和改代理都走这里。"""
    url = normalize_proxy(text)
    if url:
        for old, new in PROXY_SAVE_REPLACE.items():
            url = url.replace(old, new)
    return url


def proxy_options(url: str) -> dict:
    """规范化后的代理地址 -> Playwright 的代理参数"""
    parts = urlsplit(url)
    proxy = {"server": f"{parts.scheme}://{parts.hostname}:{parts.port}"}
    if parts.username:
        proxy["username"] = unquote(parts.username)
        proxy["password"] = unquote(parts.password or "")
    return proxy


def browser_proxy(url: Optional[str]) -> Optional[str]:
    """实际连接用的代理：BROWSER_PROXY_HOSTS 里的网关域名换成 IP（11-08 用户要求"除了上架用到的 其他都走IP"）。
    浏览器、打开前的检测、面板「检测代理」、claude_direct 查用量都用它；
    身份里保存的还是原地址，上架脚本发给平台的也是原地址。"""
    if not url:
        return url
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme == "http" and host in TLS_PROXY_HOSTS:
        parts = parts._replace(scheme="https")   # 遮住 CONNECT 里的域名，见 TLS_PROXY_HOSTS
    ip = BROWSER_PROXY_HOSTS.get(host)
    if ip:
        auth, _, _ = parts.netloc.rpartition("@")
        parts = parts._replace(netloc=f"{auth}@{ip}:{parts.port}" if auth else f"{ip}:{parts.port}")
    return parts.geturl()


def http_proxy(url: Optional[str]) -> Optional[str]:
    """给 curl_cffi / requests 用的代理：socks5 改成 socks5h，让代理端解析域名。

    本机 DNS 解析 claude.ai 可能被污染（解析到不可达的地址，握手被断），浏览器那条走 Firefox 的
    socks_remote_dns，这里这条（打开前的连通检查、查出口、直接查用量）必须自己声明远端解析。
    """
    if not url:
        return url
    parts = urlsplit(url)
    if parts.scheme == "socks5":
        return parts._replace(scheme="socks5h").geturl()
    return url


def mask_proxy(url: Optional[str]) -> Optional[str]:
    """显示用：隐藏密码"""
    if not url:
        return None
    parts = urlsplit(url)
    auth = f"{unquote(parts.username)}:***@" if parts.username else ""
    return f"{parts.scheme}://{auth}{parts.hostname}:{parts.port}"


# 身份专属颜色：浏览器工具栏标签和面板卡片用同一个，方便对应；都能配白字
COLORS = ("#e5484d", "#f76b15", "#30a46c", "#0090ff", "#8e4ec6", "#d6409f", "#12a594", "#3e63dd", "#b8860b", "#8d6e63")


def identity_color(name: str) -> str:
    """按名字固定分配，同一个身份每次都是同一个颜色"""
    return COLORS[hashlib.md5(name.encode("utf-8")).digest()[0] % len(COLORS)]


def identity_dir(name: str) -> Path:
    return ROOT / validate_name(name)


def profile_dir(name: str) -> Path:
    return identity_dir(name) / "profile"


def _write_json(path: Path, data, indent=None) -> None:
    _write_text(path, json.dumps(data, ensure_ascii=False, indent=indent))


def _write_text(path: Path, text: str) -> None:
    # 先写临时文件再替换，写到一半中断也不会留下坏文件。
    # 临时文件名带进程和线程号：面板和启动器可能同时写同一个 identity.json。
    # 面板每 2 秒在读这些文件，Windows 上替换偶尔会被拒（WinError 5），重试几次
    tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(text, "utf-8")
    for _ in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.05)
    os.replace(tmp, path)


def load_meta(name: str) -> dict:
    path = identity_dir(name) / "identity.json"
    if not path.is_file():
        raise LookupError(f"身份「{name}」不存在")
    return json.loads(path.read_text("utf-8"))


# 身份上千个时，每次列表都把每个身份的几个文件全读一遍要 2~3 秒（面板每 2 秒刷新一次）。
# 所以按"身份目录的修改时间"缓存：这个目录里的文件都是原子替换 / 新建 / 删除写的，任何一次写都会让目录的
# 修改时间变。原地改写文件内容不会（比如用编辑器手动改 account.json），所以每条缓存再设个 2~5 分钟的有效期，
# 到期重读；有效期随机，免得上千条同时到期、某一次刷新集中重读全部。
_ITEM_CACHE = {}       # 目录名 -> (目录修改时间, 到期时刻, item)
_ITEM_CACHE_TTL = (120, 300)
_ITEM_LOCK = threading.Lock()   # 面板多线程同时列身份时，别一边遍历缓存一边被别的线程改


def _read_item(d: Path, mtime: int) -> Optional[dict]:
    meta = d / "identity.json"
    if not meta.is_file():
        return None   # 还没建完的半成品，列表不认
    data = json.loads(meta.read_text("utf-8"))
    account = load_account(d.name)
    return {
        "name": data["name"],
        "created_at": data["created_at"],
        "proxy": data.get("proxy"),
        "email": _pick_email(account, data),
        "locale": data.get("locale"),
        "account": account,
        "note": _read_note(d),
        "group": _read_group(d),
        "group_at": _group_at(d),
        "color": identity_color(data["name"]),
        "locked": (d / LOCK_FILE).is_file(),
        "node": data.get("node") or "",   # 在哪台成员机上（空 = 本机；多机，见 node_hub.py）
        "dir_mtime": mtime,   # 面板用来判断这个身份有没有变过
    }


def list_identities() -> list[dict]:
    if not ROOT.exists():
        return []
    with _ITEM_LOCK:
        items, seen, now = [], set(), time.monotonic()
        for d in ROOT.iterdir():
            if d.name.startswith(_DELETING):
                continue   # 正在删除的
            try:
                mtime = d.stat().st_mtime_ns
            except OSError:
                continue   # 刚好被删
            cached = _ITEM_CACHE.get(d.name)
            if cached and cached[0] == mtime and now < cached[1]:
                item = cached[2]
            else:
                try:
                    item = _read_item(d, mtime)
                except (OSError, ValueError):
                    item = None   # 正被写到一半，下一轮再读
                if item is None:
                    _ITEM_CACHE.pop(d.name, None)
                    continue
                _ITEM_CACHE[d.name] = (mtime, now + random.uniform(*_ITEM_CACHE_TTL), item)
            seen.add(d.name)
            items.append(dict(item))   # 浅拷贝：调用方改了也不会污染缓存
        for name in [n for n in _ITEM_CACHE if n not in seen]:
            _ITEM_CACHE.pop(name, None)
    return sorted(items, key=lambda i: i["created_at"])


# ---------- 备注 ----------

NOTE_FILE = "note.txt"
MAX_NOTE = 500


def _read_note(d: Path) -> str:
    try:
        return (d / NOTE_FILE).read_text("utf-8").strip()
    except OSError:
        return ""


def set_note(name: str, note) -> str:
    """改备注：换行压成空格、去掉首尾空白；空 = 删掉备注。返回存下的内容"""
    load_meta(name)  # 确认身份存在
    note = " ".join(str(note or "").split())
    if len(note) > MAX_NOTE:
        raise ValueError(f"备注最多 {MAX_NOTE} 个字")
    path = identity_dir(name) / NOTE_FILE
    if note:
        _write_text(path, note)
    else:
        path.unlink(missing_ok=True)
    return note


# ---------- 分组 ----------
# 每个身份一个 group.txt（一行，分组名）；相同值 = 同一分组。空 = 未分组。
# 另有一个分组名清单文件 groups.txt，用来记住"新建的空分组"和显示顺序（身份上有的值会并进来）。

GROUP_FILE = "group.txt"
MAX_GROUP = 50
AUTO_GROUP = "自动注册"
GROUPS_REGISTRY = ROOT.parent / "groups.txt"


def auto_group_today() -> str:
    """自动注册当天的分组名：每天一个，如「自动注册 2026-10-27」，这样每天的号进不同分组。"""
    return f"{AUTO_GROUP} {time.strftime('%Y-%m-%d')}"


def _read_group(d: Path) -> str:
    try:
        return (d / GROUP_FILE).read_text("utf-8").strip()
    except OSError:
        return ""


def _group_at(d: Path) -> int:
    """移进当前分组的时间（group.txt 的修改时间，秒）；面板按每组最新一次移入的时间倒序排分组。未分组 = 0"""
    try:
        return int((d / GROUP_FILE).stat().st_mtime)
    except OSError:
        return 0


def _clean_group(group) -> str:
    group = " ".join(str(group or "").split())
    if len(group) > MAX_GROUP:
        raise ValueError(f"分组名最多 {MAX_GROUP} 个字")
    return group


def register_group(group: str) -> None:
    """把分组名记进清单（去重、保序），这样没有成员的空分组也能显示。"""
    group = _clean_group(group)
    if not group:
        return
    groups = list_group_registry()
    if group not in groups:
        groups.append(group)
        _write_text(GROUPS_REGISTRY, "\n".join(groups))


def list_group_registry() -> list[str]:
    try:
        return [g.strip() for g in GROUPS_REGISTRY.read_text("utf-8").splitlines() if g.strip()]
    except OSError:
        return []


def list_groups() -> list[str]:
    """所有分组名：清单 ∪ 身份上实际出现的值，清单顺序在前。"""
    out = list_group_registry()
    for item in list_identities():
        g = item.get("group")
        if g and g not in out:
            out.append(g)
    return out


def set_group(name: str, group) -> str:
    """把身份移到某分组：空 = 移出分组（删 group.txt）。新分组名会进清单。返回存下的值。"""
    load_meta(name)  # 确认身份存在
    group = _clean_group(group)
    path = identity_dir(name) / GROUP_FILE
    if group:
        if _read_group(path.parent) != group:   # 本来就在这个组的不重写，免得"移入时间"被刷新
            _write_text(path, group)
        register_group(group)
    else:
        path.unlink(missing_ok=True)
    return group


def get_group(name: str) -> str:
    return _read_group(identity_dir(name))


# ---------- 分组管理员 ----------
# 每个分组可以指定一个管理员身份（一般是 team 的母号）。脚本写了 ADMIN = True 的是"管理员脚本"（踢人、改域名）：
# 对组里的普通号执行时，面板改在这个组的管理员浏览器里执行，勾选的组员作为操作对象传进去（见 panel.admin_plan）。
# 存在 groups.txt 旁边的 group_admins.json：{分组名: 身份目录名}。管理员移出分组或被删了就不算数（读的时候核对）。

GROUP_ADMINS = ROOT.parent / "group_admins.json"


def _load_group_admins() -> dict:
    try:
        data = json.loads(GROUP_ADMINS.read_text("utf-8"))
        return {str(g): str(n) for g, n in data.items()} if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def group_admins() -> dict:
    """{分组名: 管理员身份名}，只含仍然有效的（身份还在、还在这个组里）"""
    out = {}
    for group, name in _load_group_admins().items():
        try:
            if (identity_dir(name) / "identity.json").is_file() and get_group(name) == group:
                out[group] = name
        except ValueError:
            pass
    return out


def set_group_admin(group, name: str) -> dict:
    """把身份设为它所在分组的管理员（一组一个，设新的替换旧的）；name 空 = 取消这个组的管理员。返回最新的 group_admins()"""
    group = _clean_group(group)
    if not group:
        raise ValueError("没分组的身份不能设管理员，先移进分组")
    admins = _load_group_admins()
    if name:
        load_meta(name)
        if get_group(name) != group:
            raise ValueError(f"「{name}」不在「{group}」组里")
        admins[group] = validate_name(name)
    else:
        admins.pop(group, None)
    _write_text(GROUP_ADMINS, json.dumps(admins, ensure_ascii=False, indent=1))
    return group_admins()


# ---------- team 席位快照 ----------
# 席位脚本（scripts/claude_team_seat.py）每次在管理员浏览器里执行，都把 team 的席位状态存到管理员身份目录的
# team_seats.json：{updated, org, tiers, quantities, counts, total, members: {小写邮箱: {tier, role}}, …}。
# 面板每行「套餐」按钮的文字、点开的席位面板都读它。

SEATS_FILE = "team_seats.json"


def save_team_seats(name: str, data: dict) -> None:
    _write_text(identity_dir(name) / SEATS_FILE, json.dumps(data, ensure_ascii=False))


def load_team_seats(name: str) -> Optional[dict]:
    try:
        data = json.loads((identity_dir(name) / SEATS_FILE).read_text("utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


# ---------- 邮箱 ----------
# 身份的邮箱存在 account.json 的 email（第一个键），identity.json 的 email 是同步的镜像（老代码按它读）。
# 新身份的目录名就是建号时的邮箱；之后改邮箱目录名不变，目录名只当内部 ID 用。

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s.]+$")


def normalize_email(email) -> str:
    email = str(email or "").strip()
    if not email:
        raise ValueError("邮箱不能为空")
    if len(email) > 254 or not _EMAIL_RE.match(email):
        raise ValueError(f"邮箱格式不对：{email}（例如 john.smith@example.com）")
    return email


def _pick_email(account: dict, meta: dict) -> Optional[str]:
    return str(account.get("email") or meta.get("email") or "") or None


def get_email(name: str) -> Optional[str]:
    """身份的邮箱：账号配置里的为准，没有就用 identity.json 里的"""
    return _pick_email(load_account(name), load_meta(name))


def _owner_of(value: str, exclude: Optional[str] = None) -> Optional[str]:
    """哪个身份（除了 exclude）的名字或邮箱是 value（不分大小写），没有返回 None。用来查重"""
    low = value.lower()
    for item in list_identities():
        if item["name"] != exclude and low in (item["name"].lower(), (item["email"] or "").lower()):
            return item["name"]
    return None


LOCK_FILE = "locked"


def is_locked(name: str) -> bool:
    return (identity_dir(name) / LOCK_FILE).is_file()


def set_locked(name: str, locked: bool) -> None:
    """锁定/解锁：建或删 locked 标记文件（文件里记下锁定时间，方便查看）"""
    load_meta(name)  # 确认身份存在
    flag = identity_dir(name) / LOCK_FILE
    if locked:
        flag.write_text(time.strftime("%Y-%m-%d %H:%M:%S"), "utf-8")
    else:
        flag.unlink(missing_ok=True)


def create_identity(name: str, proxy: Optional[str] = None) -> dict:
    with _identity_create_lock:
        return _create_identity(name, proxy)


def _create_identity(name: str, proxy: Optional[str] = None) -> dict:
    """身份名就是邮箱：名字里没有 @ 的，自动补一个随机域名（从域名文件取）。"""
    name = validate_name(name)
    if "@" not in name:
        name = validate_name(f"{name}@{random_domain()}")
    proxy = saved_proxy(proxy)
    # 不能和已有身份的名字或邮箱重（Windows 文件夹名不区分大小写，邮箱也按不分大小写比）
    owner = _owner_of(name)
    if owner:
        raise ValueError(f"身份「{name}」已存在" if owner.lower() == name.lower() else f"「{name}」已是身份「{owner}」的邮箱")
    email = name   # 邮箱就是身份名：存进 account.json 的 email（以它为准），identity.json 也存一份
    # 和 Camoufox 内部一样按 os 和本机屏幕尺寸生成，但不允许两个身份共用同一份指纹。
    fingerprint, fingerprint_digest = _reserve_unique_fingerprint()
    d = identity_dir(name)
    try:
        (d / "profile").mkdir(parents=True, exist_ok=True)
        _write_json(d / "fingerprint.json", fingerprint)
        _write_json(d / "account.json", {"email": email}, indent=2)
        # identity.json 最后写：列表只认有它的目录，避免出现半成品身份
        meta = {"name": name, "created_at": time.strftime("%Y-%m-%d %H:%M:%S"), "proxy": proxy, "email": email}
        _write_json(d / "identity.json", meta)
        _fingerprint_by_name[name] = fingerprint_digest
        try:
            _save_fingerprint_index()
        except OSError:
            pass  # 索引只是加速层；本进程的内存预留仍然有效，下次会按文件补扫。
        return meta
    except BaseException:
        # fingerprint.json 已经落盘时保留预留，避免同一进程后续又创建出相同指纹。
        if not (d / "fingerprint.json").is_file():
            _release_fingerprint_reservation(fingerprint_digest)
        raise


# 删除时先把目录改名成这个前缀（列表不显示），再慢慢删文件；删到一半失败留下的残骸，下次再清
_DELETING = ".deleting-"


def delete_identity(name: str) -> None:
    """删除身份：整个目录（指纹、Cookie 和登录状态、账号配置、任务记录）一起删，不能恢复。锁定的不能删。

    这里只做改名，真正删文件调 purge_deleted()（文件多时比较慢，可以放后台线程）。
    """
    load_meta(name)  # 确认身份存在
    if is_locked(name):
        raise RuntimeError(f"身份「{name}」已锁定，不能删除")
    d = identity_dir(name)
    tomb = ROOT / f"{_DELETING}{time.time_ns()}-{d.name}"
    # 改名是"删除"真正生效的一步。浏览器还开着（profile 里有文件被占用）时改名会失败，什么都不会动；
    # 面板每 2 秒在读 identity.json / task.json，偶尔撞上也会失败，重试几次
    for i in range(10):
        try:
            d.rename(tomb)
            return
        except PermissionError:
            if i == 9:
                raise RuntimeError(f"「{name}」的文件正被占用（浏览器可能还没完全退出），稍后再删") from None
            time.sleep(0.1)


def purge_deleted() -> None:
    """把改了名待删的目录真正删掉；删不掉的（文件还被占用）留着下次再删"""
    if ROOT.exists():
        for d in ROOT.glob(_DELETING + "*"):
            shutil.rmtree(d, ignore_errors=True)


def set_proxy(name: str, proxy: Optional[str]) -> dict:
    meta = load_meta(name)
    meta["proxy"] = saved_proxy(proxy)
    _write_json(identity_dir(name) / "identity.json", meta)
    return meta


def totp_code(secret: str, period: int = 30, digits: int = 6) -> str:
    """2FA 动态验证码（RFC 6238，Google Authenticator 那种），secret 是 Base32 密钥"""
    key = re.sub(r"\s+", "", secret or "").upper()
    try:
        raw = base64.b32decode(key + "=" * (-len(key) % 8))
    except (binascii.Error, ValueError):
        raise ValueError("2FA 密钥格式不对，应该是一串 Base32 字母数字（A-Z、2-7）") from None
    digest = hmac.new(raw, struct.pack(">Q", int(time.time()) // period), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 10**digits
    return str(code).zfill(digits)


def load_account(name: str) -> dict:
    """身份的账号配置（account.json），键随便定，脚本里用 ctx.get("键名") 取"""
    path = identity_dir(name) / "account.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text("utf-8"))
    except ValueError:
        return {}  # 手动改坏了，面板上重新保存一次就好
    return data if isinstance(data, dict) else {}


def save_account(name: str, data) -> dict:
    """保存整份账号配置。email 没填就沿用原来的邮箱；改了就和「改邮箱」一样校验、查重、同步"""
    meta = load_meta(name)  # 确认身份存在
    if not isinstance(data, dict):
        raise ValueError("账号配置要是一个 JSON 对象，例如 {\"email\": \"a@b.com\", \"password\": \"...\"}")
    if data.get("totp_secret"):
        totp_code(str(data["totp_secret"]))  # 先校验一次 2FA 密钥格式
    return _store_account(name, meta, data, data.get("email"))


def set_email(name: str, email) -> str:
    """只改邮箱，账号配置里的其它键不动。返回整理后的邮箱"""
    meta = load_meta(name)
    return _store_account(name, meta, load_account(name), normalize_email(email))["email"]


def _store_account(name: str, meta: dict, data: dict, email) -> dict:
    current = _pick_email(load_account(name), meta)
    if email in (None, ""):
        email = current   # 账号配置里删掉了 email：保留原来的，邮箱不能丢
    else:
        email = normalize_email(email)
        if email.lower() != (current or "").lower():
            owner = _owner_of(email, exclude=name)
            if owner:
                raise ValueError(f"邮箱 {email} 已被身份「{owner}」使用")
    out = {k: v for k, v in data.items() if k != "email"}
    if email:
        out = {"email": email, **out}   # email 固定放第一个键
    _write_json(identity_dir(name) / "account.json", out, indent=2)
    if email and meta.get("email") != email:
        meta["email"] = email
        _write_json(identity_dir(name) / "identity.json", meta)
    return out


def set_locale(name: str, locale: str, region: str) -> dict:
    """记下身份的语言和选定它时的出口国家；国家不变就一直用这个语言"""
    meta = load_meta(name)
    meta["locale"] = locale
    meta["locale_region"] = region
    _write_json(identity_dir(name) / "identity.json", meta)
    return meta


def set_identity_salt(name: str, salt: int) -> dict:
    """记下身份的 Camoufox 指纹盐（字体、语音、显卡、媒体设备、噪声种子都由它派生），之后启动一直用它"""
    meta = load_meta(name)
    meta["identity_salt"] = int(salt)
    _write_json(identity_dir(name) / "identity.json", meta)
    return meta


def set_window_size(name: str, size) -> dict:
    """记下身份第一次打开时定下的窗口：{"mode": "maximized", "size": [宽, 高]}（最大化）或 [宽, 高]，之后每次打开都用它"""
    meta = load_meta(name)
    meta["window_size"] = size if isinstance(size, dict) else [int(v) for v in size]
    _write_json(identity_dir(name) / "identity.json", meta)
    return meta


def load_fingerprint(name: str) -> dict:
    return json.loads((identity_dir(name) / "fingerprint.json").read_text("utf-8"))


def set_node(name: str, node: str) -> dict:
    """记下身份在哪台成员机上（空 = 本机）。只由面板的成员机总管（node_hub）调"""
    meta = load_meta(name)
    if node:
        meta["node"] = str(node)
    else:
        meta.pop("node", None)
    _write_json(identity_dir(name) / "identity.json", meta)
    return meta


def _node_hook():
    """面板进程里的成员机总管（node_hub.NodeHub，面板启动时挂在 task_runner.NODE_HOOK 上；task_runner 不会被重新加载，
    这个模块会）。浏览器启动器进程、成员机上都没有，返回 None = 一切按本机处理"""
    runner = sys.modules.get("task_runner")
    return getattr(runner, "NODE_HOOK", None) if runner is not None else None


def remote_node(name: str) -> str:
    """身份在别的电脑上就返回那台成员机的名字，在本机返回空字符串"""
    hook = _node_hook()
    return hook.node_of(name) if hook is not None else ""


def has_profile(name: str) -> bool:
    """这个身份的浏览器打开过（profile 里有 cookies.sqlite）。在成员机上的问成员机"""
    hook = _node_hook()
    if hook is not None and hook.is_remote(name):
        return hook.opened(name)
    return (profile_dir(name) / "cookies.sqlite").exists()


def clear_disk_cache(name: str) -> None:
    """删掉浏览器的磁盘缓存（profile/cache2），浏览器要关着。在成员机上的交给成员机（它在浏览器关着时删）"""
    hook = _node_hook()
    if hook is not None and hook.is_remote(name):
        hook.clear_cache(name)
        return
    cache = profile_dir(name) / "cache2"
    if cache.exists() and not is_running(name):
        shutil.rmtree(cache, ignore_errors=True)


def is_running(name: str) -> bool:
    """Firefox 运行时独占 profile/parent.lock，退出时自动删除。在成员机上的身份问成员机（它每轮同步报一次开着哪些）"""
    hook = _node_hook()
    if hook is not None and hook.is_remote(name):
        return hook.running(name)
    lock = profile_dir(name) / "parent.lock"
    if not lock.exists():
        return False
    try:
        with open(lock, "rb"):
            return False
    except PermissionError:
        return True
