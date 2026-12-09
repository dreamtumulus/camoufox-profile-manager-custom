"""身份浏览器 cookie 的读写（面板「账号 → Cookie」弹框用）。

读：拷一份 profile/cookies.sqlite（含 -wal）到临时目录再读，浏览器开着也行，原文件不动。
    会话 cookie（没设过期时间的）Firefox 只放内存、不进这个库，所以读不到。
写：浏览器没开时直接写 cookies.sqlite（写前用 sqlite 备份接口存一份 cookies.sqlite.panel-bak，只留最近一次）；
    浏览器开着时 Firefox 自己占着这个库、内存里还有一份，直接写会被它覆盖，所以由面板交给浏览器里的
    scripts/_cookies.py 用 Playwright 写（见 panel.write_cookies）。

写入接受几种格式（parse 自动识别）：
  - JSON 数组 / 单个对象：Playwright（expires 秒）、Cookie-Editor / EditThisCookie 导出（expirationDate、hostOnly、
    sameSite=no_restriction/lax/strict/unspecified）、Playwright storage_state（{"cookies": [...]}）、本面板「加载」出来的
  - Netscape cookies.txt（一行 7 列，tab 分隔）
  - 请求头格式：name=value; name2=value2（可带 "Cookie:" 前缀），域名用弹框里填的、写成 .域名（含子域）
没给过期时间的一律按 1 年后过期写成持久 cookie（库里不存会话 cookie）。

Camoufox v158 的库是 schema 17：expiry 毫秒，lastAccessed / creationTime / updateTime 微秒；
sameSite 0=None 1=Lax 2=Strict；schemeMap 位标记 1=http 2=https；唯一键 (name, host, path, originAttributes)。
"""

import json
import re
import shutil
import sqlite3
import tempfile
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

DB_NAME = "cookies.sqlite"
BACKUP_NAME = "cookies.sqlite.panel-bak"
DEFAULT_TTL = 365 * 86400          # 没给过期时间的 cookie 存多久
MAX_COOKIES = 1000
SAMESITE_DB = {"None": 0, "Lax": 1, "Strict": 2}
SAMESITE_NAME = {0: "None", 1: "Lax", 2: "Strict"}
_DOMAIN_RE = re.compile(r"^[a-z0-9.-]+$")
_BAD_NAME = re.compile(r"[\s;=,\x00-\x1f\x7f]")


class CookieError(ValueError):
    pass


# ---------------- 域名 ----------------

def normalize_domain(text: str) -> str:
    """claude.ai / .claude.ai / https://claude.ai/new / CLAUDE.AI:443 都变成 claude.ai；空串返回空串"""
    text = (text or "").strip()
    if not text:
        return ""
    host = urlsplit(text if "://" in text else "//" + text).hostname or ""
    host = host.strip(".").lower()
    if not host or not _DOMAIN_RE.match(host) or ".." in host:
        raise CookieError(f"域名不对：{text}")
    return host


def _domain_where(domain: str):
    """本域 + 所有子域（清空用，不碰父域）"""
    return "lower(host) IN (?, ?) OR lower(host) LIKE ?", (domain, "." + domain, "%." + domain)


def _view_where(domain: str):
    """加载用：本域 + 子域 + 父域上的点域名 cookie（.example.com 的 cookie 访问 www.example.com 也会带上）"""
    labels = domain.split(".")
    parents = ["." + ".".join(labels[i:]) for i in range(1, len(labels) - 1)]
    where, args = _domain_where(domain)
    if parents:
        where += f" OR lower(host) IN ({', '.join('?' * len(parents))})"
        args += tuple(parents)
    return where, args


def _in_domain(host: str, domain: str) -> bool:
    host = host.lower().lstrip(".")
    return host == domain or host.endswith("." + domain)


# ---------------- 读 ----------------

def _expiry_seconds(raw, in_ms: bool):
    if not raw:
        return -1
    return int(raw // 1000) if in_ms else int(raw)


def _ms_schema(con) -> bool:
    """expiry 是不是毫秒：有数据就按数值大小判断，没数据按 schema 版本（v16 起改成毫秒）"""
    row = con.execute("SELECT max(expiry) FROM moz_cookies").fetchone()
    if row and row[0]:
        return row[0] > 10**11
    return con.execute("PRAGMA user_version").fetchone()[0] >= 16


def read_cookies(profile: Path, domain: str) -> list[dict]:
    """profile 里这个域名（含子域）的 cookie，导出成 Playwright 风格的字典（能原样贴回去写入）"""
    domain = normalize_domain(domain)
    src = Path(profile) / DB_NAME
    if not domain or not src.is_file():
        return []
    for attempt in range(3):   # 浏览器正好在写，拷到半截的 wal 读不出来：重拷
        with tempfile.TemporaryDirectory() as tmp:
            for suffix in ("", "-wal"):
                p = src.with_name(src.name + suffix)
                if p.is_file():
                    shutil.copyfile(p, Path(tmp) / p.name)
            try:
                con = sqlite3.connect(Path(tmp) / src.name)
                con.row_factory = sqlite3.Row
                try:
                    where, args = _view_where(domain)
                    in_ms = _ms_schema(con)
                    rows = [dict(r) for r in con.execute(
                        f"SELECT * FROM moz_cookies WHERE {where} ORDER BY host, name, path", args)]
                finally:
                    con.close()
                return [_export(r, in_ms) for r in rows]
            except sqlite3.DatabaseError:
                if attempt == 2:
                    raise
                time.sleep(0.3)
    return []


def _export(r: dict, in_ms: bool) -> dict:
    out = {
        "name": r.get("name") or "",
        "value": r.get("value") or "",
        "domain": r.get("host") or "",
        "path": r.get("path") or "/",
        "expires": _expiry_seconds(r.get("expiry"), in_ms),
        "httpOnly": bool(r.get("isHttpOnly")),
        "secure": bool(r.get("isSecure")),
        "sameSite": SAMESITE_NAME.get(r.get("sameSite"), "None"),
    }
    # 分区 cookie（比如 cf_clearance 的 ^partitionKey=(https,claude.ai)）原样带上，贴回去写库时还原
    if r.get("originAttributes"):
        out["originAttributes"] = r["originAttributes"]
    if r.get("isPartitionedAttributeSet"):
        out["partitioned"] = True
    return out


def header_string(cookies: list[dict]) -> str:
    return "; ".join(f"{c['name']}={c['value']}" for c in cookies)


# ---------------- 解析要写入的内容 ----------------

def _parse_expires(item: dict):
    """返回秒级时间戳；None = 没给（写的时候按默认 1 年）"""
    if item.get("session") is True:
        return None
    for key in ("expires", "expirationDate", "expiry", "expiresAt"):
        if key not in item or item[key] in (None, ""):
            continue
        raw = item[key]
        if isinstance(raw, str):
            s = raw.strip()
            try:
                raw = float(s)
            except ValueError:
                for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
                    try:
                        return datetime.strptime(s[:19], fmt).timestamp()
                    except ValueError:
                        pass
                try:
                    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
                except ValueError:
                    raise CookieError(f"过期时间看不懂：{s}")
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise CookieError(f"过期时间看不懂：{raw!r}")
        if raw <= 0:
            return None          # Playwright 的 -1 = 会话 cookie
        return raw / 1000 if raw > 10**11 else float(raw)
    return None


def _parse_samesite(raw) -> str:
    s = str(raw or "").strip().lower()
    if s in ("lax",):
        return "Lax"
    if s in ("strict",):
        return "Strict"
    if s in ("none", "no_restriction"):
        return "None"
    return ""   # unspecified / 没给


def _cookie(name, value, host, path="/", expires=None, http_only=False, secure=True, same_site="",
            origin="", partitioned=False) -> dict:
    name = str(name or "").strip()
    if not name or _BAD_NAME.search(name):
        raise CookieError(f"cookie 名字不对：{name!r}")
    value = "" if value is None else str(value)
    if ";" in value or "\n" in value or "\r" in value:
        raise CookieError(f"cookie「{name}」的值里不能有分号或换行")
    host = str(host or "").strip().lower()
    dot = host.startswith(".")
    try:
        bare = normalize_domain(host)
    except CookieError:
        raise CookieError(f"cookie「{name}」的域名不对：{host!r}")
    if not bare:
        raise CookieError(f"cookie「{name}」没有域名，先在上面填域名")
    path = str(path or "/").strip() or "/"
    if not path.startswith("/"):
        path = "/" + path
    return {"name": name, "value": value, "domain": ("." if dot else "") + bare, "path": path,
            "expires": expires, "httpOnly": bool(http_only), "secure": bool(secure),
            "sameSite": same_site, "originAttributes": str(origin or ""),
            "partitioned": bool(partitioned) or "partitionKey=" in str(origin or "")}


def _from_json_item(item, domain: str) -> dict:
    if not isinstance(item, dict):
        raise CookieError("JSON 里每一项都要是对象")
    host = item.get("domain") or item.get("host") or ""
    if not host:
        if not domain:
            raise CookieError(f"cookie「{item.get('name')}」没有 domain，先在上面填域名")
        host = "." + domain
    host = str(host).strip()
    # EditThisCookie / Cookie-Editor：hostOnly=true 是只给这个主机，false 是含子域
    if item.get("hostOnly") is True:
        host = host.lstrip(".")
    elif item.get("hostOnly") is False and not host.startswith("."):
        host = "." + host
    if "url" in item and not item.get("domain"):
        host = urlsplit(str(item["url"])).hostname or host
    return _cookie(
        item.get("name"), item.get("value", ""), host, item.get("path") or "/",
        _parse_expires(item),
        item.get("httpOnly", item.get("isHttpOnly", False)),
        item.get("secure", item.get("isSecure", True)),
        _parse_samesite(item.get("sameSite")),
        item.get("originAttributes") or item.get("partition") or "",
        item.get("partitioned", False),
    )


def _from_netscape(lines, domain: str) -> list[dict]:
    out = []
    for raw in lines:
        line = raw.rstrip("\r\n")
        http_only = False
        if line.startswith("#HttpOnly_"):
            http_only, line = True, line[len("#HttpOnly_"):]
        elif not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            raise CookieError(f"cookies.txt 这一行不是 7 列：{line[:60]}")
        host, sub, path, secure, expiry, name, value = parts[:7]
        host = host.strip()
        if sub.strip().upper() == "TRUE" and not host.startswith("."):
            host = "." + host
        exp = float(expiry) if expiry.strip() not in ("", "0") else None
        out.append(_cookie(name, value, host, path, exp, http_only, secure.strip().upper() == "TRUE"))
    return out


def _from_header(text: str, domain: str) -> list[dict]:
    if not domain:
        raise CookieError("name=value 这种格式不带域名，先在上面填域名")
    out = []
    for line in text.splitlines():
        line = line.strip()
        if line.lower().startswith("cookie:"):
            line = line[7:]
        for part in line.split(";"):
            part = part.strip()
            if not part:
                continue
            if "=" not in part:
                raise CookieError(f"这一段没有等号：{part[:40]}")
            name, value = part.split("=", 1)
            out.append(_cookie(name.strip(), value.strip(), "." + domain))
    return out


def parse(text: str, domain: str = "") -> list[dict]:
    """把粘贴的内容解析成 cookie 列表（格式见文件开头）。domain 是弹框里填的域名，只在内容里没带域名时用"""
    text = (text or "").strip()
    if not text:
        raise CookieError("没有要写入的内容")
    domain = normalize_domain(domain)
    if text[0] in "[{":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise CookieError(f"JSON 格式不对：{e}")
        if isinstance(data, dict):
            data = data["cookies"] if isinstance(data.get("cookies"), list) else [data]
        if not isinstance(data, list):
            raise CookieError("JSON 要是 cookie 数组或单个 cookie 对象")
        cookies = [_from_json_item(i, domain) for i in data]
    elif "\t" in text:
        cookies = _from_netscape(text.splitlines(), domain)
    else:
        cookies = _from_header(text, domain)
    if not cookies:
        raise CookieError("没解析出 cookie")
    if len(cookies) > MAX_COOKIES:
        raise CookieError(f"一次最多写 {MAX_COOKIES} 个")
    return cookies


def summarize(cookies: list[dict]) -> str:
    by = {}
    for c in cookies:
        by[c["domain"]] = by.get(c["domain"], 0) + 1
    return "、".join(f"{d} {n} 个" for d, n in sorted(by.items()))


# ---------------- 写 ----------------

def _final_expires(c: dict, now: float) -> int:
    return int(c["expires"]) if c.get("expires") else int(now + DEFAULT_TTL)


def to_playwright(c: dict, now: float = None) -> dict:
    """给 context.add_cookies 用。分区属性 Playwright 设不了，按普通 cookie 写"""
    now = now or time.time()
    out = {"name": c["name"], "value": c["value"], "domain": c["domain"], "path": c["path"],
           "expires": _final_expires(c, now), "httpOnly": c["httpOnly"], "secure": c["secure"]}
    if c.get("sameSite"):
        out["sameSite"] = c["sameSite"]
    return out


def write_db(profile: Path, cookies: list[dict], clear_domain: str = "") -> dict:
    """浏览器没开时直接写 cookies.sqlite。clear_domain 不空就先删掉这个域名（含子域）原有的 cookie。
    调用方要保证浏览器没在运行（panel 里在 _lock 下检查并写）"""
    db = Path(profile) / DB_NAME
    if not db.is_file():
        raise CookieError("这个身份还没有 cookie 库（没打开过浏览器），先打开一次再写")
    clear_domain = normalize_domain(clear_domain)
    con = sqlite3.connect(db, timeout=5)
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(moz_cookies)")}
        need = {"name", "value", "host", "path", "expiry", "originAttributes"}
        if not need <= cols:
            raise CookieError(f"cookie 库结构不认识（缺 {', '.join(sorted(need - cols))}），没有写")
        in_ms = _ms_schema(con)
        # 写前备份（sqlite 在线备份，连 wal 里的内容一起，得到一个完整的单文件）
        bak = sqlite3.connect(db.with_name(BACKUP_NAME))
        try:
            con.backup(bak)
        finally:
            bak.close()
        now = time.time()
        now_us = int(now * 1_000_000)
        cleared = 0
        with con:
            if clear_domain:
                where, args = _domain_where(clear_domain)
                cleared = con.execute(f"DELETE FROM moz_cookies WHERE {where}", args).rowcount
            for c in cookies:
                exp = _final_expires(c, now)
                row = {
                    "originAttributes": c.get("originAttributes") or "",
                    "name": c["name"], "value": c["value"], "host": c["domain"], "path": c["path"],
                    "expiry": exp * 1000 if in_ms else exp,
                    "lastAccessed": now_us, "creationTime": now_us, "updateTime": now_us,
                    "isSecure": int(c["secure"]), "isHttpOnly": int(c["httpOnly"]),
                    "inBrowserElement": 0,
                    "sameSite": SAMESITE_DB.get(c.get("sameSite") or "None", 0),
                    "schemeMap": 2 if c["secure"] else 3,
                    "isPartitionedAttributeSet": int(bool(c.get("partitioned"))),
                }
                row = {k: v for k, v in row.items() if k in cols}
                keys = list(row)
                update = [k for k in keys if k not in ("name", "host", "path", "originAttributes", "creationTime")]
                con.execute(
                    f"INSERT INTO moz_cookies ({', '.join(keys)}) VALUES ({', '.join('?' * len(keys))})"
                    f" ON CONFLICT(name, host, path, originAttributes) DO UPDATE SET "
                    + ", ".join(f"{k} = excluded.{k}" for k in update),
                    [row[k] for k in keys])
    finally:
        con.close()
    return {"written": len(cookies), "cleared": cleared}
