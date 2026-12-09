"""成员代理池：一行一条，一支队伍用一条，用了就没了；没用完的存着，下次接着用（2026-11-30 用户定）。

订阅流程（scripts/domain_fill.py）的「成员代理」文本框里填的代理先存进这里，每做一队取第一条当这一队成员的源代理
（拿去套子域名、写进成员身份）。以前是配置文件里只有一条，每做一队要手改一次。

文件（都在 config/ 下，带账号密码，不进 git）：
    member_proxies.txt        还没用的，一行一条，原样保存（host:port:user:pass 或 scheme://user:pass@host:port 都行）。
                              可以直接用记事本改：加几行、删几行都行。
    member_proxies_used.txt   用掉的和不能用的，只追加：时间 <Tab> 用了 / 不能用 <Tab> 哪个域名或者原因 <Tab> 代理原文
判断是不是同一条：按整理后的写法比（normalize_proxy），所以同一条代理换个写法也认得出来。
已经用掉的再填进来不会再加（免得把文本框里的旧内容又提交一次，一条代理用到两支队伍上）；标成「不能用」的可以再填。

代理管理（2026-12-01 用户：「把代理管理像卡一样弄出来管理」）：面板上的「代理管理」能看池里每一条、开关、备注、
调顺序、检测出口、删除，下面是使用记录（哪条给了哪个域名的队、哪条不能用和原因）。
    member_proxies_meta.json  每条代理附带的东西：{编号: {enabled 开着没, note 备注, check 上次检测的结果}}
关着的代理留在池文件里，但流程不会取、订阅流程弹框的「成员代理」文本框里也不显示（pool() 只给开着的）；
文本框提交回来整份替换池子时，关着的那些原样留着。**密码不回给页面**：页面拿到的是 public() 那一份（密码打码），
编号是整理后写法的摘要，页面用编号指哪一条。
"""

import hashlib
import json
import os
import threading
import time
from pathlib import Path

from identity_store import mask_proxy, normalize_proxy

ROOT = Path(__file__).resolve().parent
POOL = ROOT / "config" / "member_proxies.txt"
USED = ROOT / "config" / "member_proxies_used.txt"
META = ROOT / "config" / "member_proxies_meta.json"
TAKEN, BAD = "用了", "不能用"
_lock = threading.RLock()


def _key(line: str) -> str:
    """用来比较「是不是同一条」的写法；格式不对抛 ValueError"""
    url = normalize_proxy(line)
    if not url:
        raise ValueError("空的")
    return url.lower()


def _read(path: Path) -> list:
    try:
        return [line.strip() for line in path.read_text("utf-8").splitlines() if line.strip()]
    except OSError:
        return []


def _write_pool(lines: list) -> None:
    POOL.parent.mkdir(parents=True, exist_ok=True)
    tmp = POOL.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text("".join(line + "\n" for line in lines), "utf-8")
    os.replace(tmp, POOL)
    # 已经不在池里的代理，附带的开关 / 备注 / 检测结果也清掉
    meta, keep = _meta(), set()
    for line in lines:
        try:
            keep.add(proxy_id(line))
        except ValueError:
            pass
    if any(k not in keep for k in meta):
        _save_meta({k: v for k, v in meta.items() if k in keep})


def all_lines() -> list:
    """池文件里所有的代理（原文，开着的和关着的都算），按先后顺序。文件里手写错的行（格式不对）不算"""
    out = []
    for line in _read(POOL):
        try:
            _key(line)
        except ValueError:
            continue
        out.append(line)
    return out


def pool() -> list:
    """还没用、开着的代理（原文），按先后顺序：流程取的、弹框文本框里显示的都是这个。在「代理管理」里关掉的不在里面"""
    meta = _meta()
    return [line for line in all_lines() if (meta.get(proxy_id(line)) or {}).get("enabled", True)]


def proxy_id(line: str) -> str:
    """页面上用来指「哪一条」的编号：整理后写法的摘要（页面拿不到密码，不能直接传代理原文）"""
    return hashlib.sha1(_key(line).encode("utf-8")).hexdigest()[:12]


def _meta() -> dict:
    try:
        data = json.loads(META.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_meta(meta: dict) -> None:
    META.parent.mkdir(parents=True, exist_ok=True)
    tmp = META.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=1), "utf-8")
    os.replace(tmp, META)


def _find(pid: str) -> str:
    """编号对应的那一行（原文）；没有抛 ValueError"""
    line = next((x for x in all_lines() if proxy_id(x) == pid), None)
    if line is None:
        raise ValueError("池里没有这条代理（可能已经被用掉或者删了）")
    return line


def public() -> dict:
    """给「代理管理」页面看的：池里每一条（密码打码）+ 使用记录。不带代理原文"""
    with _lock:
        meta = _meta()
        items = []
        for line in all_lines():
            pid, url = proxy_id(line), normalize_proxy(line)
            m = meta.get(pid) or {}
            items.append({"id": pid, "shown": mask_proxy(url), "enabled": bool(m.get("enabled", True)),
                          "note": m.get("note") or "", "check": m.get("check") or None})
        history = []
        for row in _read(USED):
            parts = row.split("\t")
            if len(parts) < 4:
                continue
            try:
                shown = mask_proxy(normalize_proxy(parts[3]))
            except ValueError:
                shown = "（格式不对）"
            history.append({"at": parts[0], "kind": parts[1], "note": parts[2], "shown": shown})
        return {"pool": items, "history": history}


def set_enabled(pid: str, enabled: bool) -> None:
    with _lock:
        _find(pid)
        meta = _meta()
        meta.setdefault(pid, {})["enabled"] = bool(enabled)
        _save_meta(meta)


def set_note(pid: str, note: str) -> None:
    with _lock:
        _find(pid)
        meta = _meta()
        meta.setdefault(pid, {})["note"] = str(note or "").strip()[:60]
        _save_meta(meta)


def set_check(pid: str, result: dict) -> None:
    """记下这一条上次检测出口的结果：{at, ok, ip, region, why}"""
    with _lock:
        meta = _meta()
        meta.setdefault(pid, {})["check"] = result
        _save_meta(meta)


def move(pid: str, step: int) -> None:
    """往前（-1）/ 往后（+1）挪一位。流程从上往下取，排前面的先用"""
    with _lock:
        lines = all_lines()
        i = next((k for k, x in enumerate(lines) if proxy_id(x) == pid), None)
        if i is None:
            raise ValueError("池里没有这条代理（可能已经被用掉或者删了）")
        j = max(0, min(len(lines) - 1, i + int(step)))
        lines.insert(j, lines.pop(i))
        _write_pool(lines)


def delete(pid: str) -> None:
    """从池里删掉这一条（不记进用过的名单，以后还能再加进来）"""
    with _lock:
        line = _find(pid)
        _write_pool([x for x in all_lines() if proxy_id(x) != pid])
        meta = _meta()
        if meta.pop(pid, None) is not None:
            _save_meta(meta)


def raw(pid: str) -> str:
    """编号对应的代理原文（带密码，只给后端检测出口用，别回给页面）"""
    with _lock:
        return _find(pid)


def _history(kind: str) -> set:
    keys = set()
    for row in _read(USED):
        parts = row.split("\t")
        if len(parts) >= 4 and parts[1] == kind:
            try:
                keys.add(_key(parts[3]))
            except ValueError:
                pass
    return keys


def add(text: str) -> dict:
    """把文本框里填的（一行一条）加进池子。返回 {"added": 新加了几条, "duplicate": 池里已经有的几条,
    "used": 以前用掉过、没再加的几条, "bad": [格式不对的行（只留前 30 个字）]}"""
    result = {"added": 0, "duplicate": 0, "used": 0, "bad": []}
    lines = all_lines()
    have = {_key(line) for line in lines}
    taken = _history(TAKEN)
    for raw in str(text or "").replace("\r", "\n").split("\n"):
        line = raw.strip()
        if not line:
            continue
        try:
            key = _key(line)
        except ValueError:
            result["bad"].append(line[:30])
            continue
        if key in have:
            result["duplicate"] += 1
        elif key in taken:
            result["used"] += 1
        else:
            lines.append(line)
            have.add(key)
            result["added"] += 1
    if result["added"]:
        _write_pool(lines)
    return result


def replace(text: str) -> dict:
    """把池子换成文本框里现在的内容（弹框里显示的就是池子，用户在上面增删之后提交回来）。
    以前用掉过的不收、格式不对的不收、重复的只留一条。返回 {"total": 换完一共几条, "added": 新加几条,
    "removed": 去掉几条, "used": 以前用掉过没收的几条, "bad": [格式不对的行（前 30 个字）]}。
    文本框里有内容但一条能用的都没有（全是格式不对的）时不动池子，免得一次手误把池子清空"""
    result = {"total": 0, "added": 0, "removed": 0, "used": 0, "bad": []}
    old = pool()                       # 文本框里显示的只有开着的；关着的不在里面，下面原样留着
    off = [line for line in all_lines() if line not in old]
    off_keys = {_key(line) for line in off}
    old_keys = {_key(line) for line in old}
    taken = _history(TAKEN)
    lines, have, typed = [], set(), 0
    for raw in str(text or "").replace("\r", "\n").split("\n"):
        line = raw.strip()
        if not line:
            continue
        typed += 1
        try:
            key = _key(line)
        except ValueError:
            result["bad"].append(line[:30])
            continue
        if key in have or key in off_keys:
            continue
        if key in taken:
            result["used"] += 1
            continue
        have.add(key)
        lines.append(line)
    if typed and not lines:
        result["total"] = len(old)
        return result
    result.update(total=len(lines), added=len(have - old_keys), removed=len(old_keys - have))
    if have != old_keys or [_key(line) for line in lines] != [_key(line) for line in old]:
        _write_pool(lines + off)
    return result


def peek() -> str:
    """池里第一条（不取走）；空的返回 ''"""
    lines = pool()
    return lines[0] if lines else ""


def _remove(proxy: str, kind: str, note: str) -> None:
    key = _key(proxy)
    release(proxy)                     # 从池里拿走了（用掉 / 判成不能用）：占用的记号一起去掉
    _write_pool([line for line in all_lines() if _key(line) != key])
    meta = _meta()
    if meta.pop(proxy_id(proxy), None) is not None:
        _save_meta(meta)
    USED.parent.mkdir(parents=True, exist_ok=True)
    with USED.open("a", encoding="utf-8") as fh:
        fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{kind}\t{str(note).replace(chr(9), ' ')[:80]}\t{proxy}\n")


# ---- 占用：开team车和开pro车同时在跑时，别挑到同一条代理 ----
# 开team车挑中一条代理后要到订阅成功才从池里取走（中间有两三分钟）；这段时间开pro车要是也来挑，会挑到同一条，
# 结果一支 team 和几个 Pro 号共用一个出口——team 要求整队一个 IP、而且不和别人共用（12-02 用户确认）。
# 两个脚本在面板里是各自一份模块，互相看不到对方内存里的记号，所以记在文件里：谁挑中了先占上，取走或者放弃时放开；
# 占着超过 HOLD_TTL 没动静的（任务被杀掉了）自动作废
HELD = ROOT / "config" / "member_proxies_held.json"
HOLD_TTL = 40 * 60


def _held() -> dict:
    try:
        data = json.loads(HELD.read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    now = time.time()
    return {k: v for k, v in data.items() if isinstance(v, dict) and now - float(v.get("at") or 0) < HOLD_TTL} \
        if isinstance(data, dict) else {}


def _save_held(data: dict) -> None:
    HELD.parent.mkdir(parents=True, exist_ok=True)
    tmp = HELD.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
    os.replace(tmp, HELD)


def held_by_other(proxy: str, owner: str) -> bool:
    """这条代理是不是被别的任务占着（owner 是自己的记号）"""
    with _lock:
        entry = _held().get(_key(proxy))
    return bool(entry) and entry.get("by") != owner


def hold(proxy: str, owner: str) -> None:
    with _lock:
        data = _held()
        data[_key(proxy)] = {"by": owner, "at": time.time()}
        _save_held(data)


def release(proxy: str) -> None:
    with _lock:
        data = _held()
        if data.pop(_key(proxy), None) is not None:
            _save_held(data)


def take(proxy: str, domain: str) -> None:
    """这一条给 domain 这支队伍用掉了：从池里删掉，记进用过的名单"""
    _remove(proxy, TAKEN, domain)


def drop(proxy: str, why: str) -> None:
    """这一条不能用（连不上、出口不在支持地区）：从池里删掉，记下原因。以后再填进来还会收"""
    _remove(proxy, BAD, why)
