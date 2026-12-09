"""查看某个身份浏览器里指定域名下的 cookie。

读 identities/<身份>/profile/cookies.sqlite：先把库（含 -wal）拷到临时目录再读，浏览器开着也能用，原文件不动。
域名匹配本身和所有子域：claude.ai 会列出 claude.ai、.claude.ai、xxx.claude.ai 上的 cookie。
注意：会话 cookie（没设过期时间的）Firefox 只放在内存里，不写进 cookies.sqlite，所以这里看不到。

用法：
    uv run tools/show_cookies.py <身份名> <域名>               # 表格，值太长截断
    uv run tools/show_cookies.py <身份名> https://claude.ai/new  # 也可以直接贴网址
    uv run tools/show_cookies.py <身份名> claude.ai --full       # 值不截断
    uv run tools/show_cookies.py <身份名> claude.ai --mask       # 值打码（只露前 4 位和后 2 位），截图/贴聊天用
    uv run tools/show_cookies.py <身份名> claude.ai --json       # 输出 JSON
    uv run tools/show_cookies.py <身份名> claude.ai --header     # 输出成 Cookie 请求头：a=1; b=2
    uv run tools/show_cookies.py <身份名> claude.ai -n sessionKey  # 只看名字含 sessionKey 的
    uv run tools/show_cookies.py --profile D:\\某个\\profile claude.ai  # 直接指定 Firefox 配置目录
"""

import argparse
import json
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
IDENTITIES = ROOT / "identities"
SAMESITE = {0: "None", 1: "Lax", 2: "Strict", 256: "Unset"}
COLUMNS = ("host", "name", "value", "path", "expiry", "secure", "httpOnly", "sameSite", "lastAccessed", "partition")


def normalize_domain(text: str) -> str:
    """claude.ai / .claude.ai / https://claude.ai/new / CLAUDE.AI:443 都变成 claude.ai"""
    text = text.strip()
    host = urlsplit(text if "://" in text else "//" + text).hostname or text
    return host.strip(".").lower()


def _fmt_time(value, unit: str) -> str:
    """Firefox 的 expiry 旧版是秒、新版（schema 14 起）是毫秒；lastAccessed / creationTime 是微秒"""
    if not value:
        return ""
    if unit == "us":
        sec = value / 1_000_000
    else:
        sec = value / 1000 if value > 10**11 else value
    try:
        return datetime.fromtimestamp(sec).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return str(value)


def read_cookies(cookie_db: Path, domain: str) -> list[dict]:
    """拷一份库再读，浏览器正好在写、拷到半截读不出来就重拷，最多 3 次"""
    for attempt in range(3):
        with tempfile.TemporaryDirectory() as tmp:
            for suffix in ("", "-wal"):
                p = cookie_db.with_name(cookie_db.name + suffix)
                if p.is_file():
                    shutil.copyfile(p, Path(tmp) / p.name)
            try:
                con = sqlite3.connect(Path(tmp) / cookie_db.name)
                con.row_factory = sqlite3.Row
                # 本域 + 子域 + 父域上的点域名 cookie（.example.com 的 cookie 访问 www.example.com 也会带上）
                labels = domain.split(".")
                parents = tuple("." + ".".join(labels[i:]) for i in range(1, len(labels) - 1))
                extra = f" OR lower(host) IN ({', '.join('?' * len(parents))})" if parents else ""
                try:
                    rows = con.execute(
                        "SELECT * FROM moz_cookies WHERE lower(host) IN (?, ?) OR lower(host) LIKE ?" + extra
                        + " ORDER BY host, name, path",
                        (domain, "." + domain, "%." + domain) + parents).fetchall()
                finally:
                    con.close()
                return [_to_item(dict(r)) for r in rows]
            except sqlite3.DatabaseError:
                if attempt == 2:
                    raise
                time.sleep(0.3)
    return []


def _to_item(r: dict) -> dict:
    return {
        "host": r.get("host", ""),
        "name": r.get("name", ""),
        "value": r.get("value", ""),
        "path": r.get("path", ""),
        "expiry": _fmt_time(r.get("expiry"), "s_or_ms"),
        "secure": bool(r.get("isSecure")),
        "httpOnly": bool(r.get("isHttpOnly")),
        "sameSite": SAMESITE.get(r.get("sameSite"), str(r.get("sameSite", ""))),
        "lastAccessed": _fmt_time(r.get("lastAccessed"), "us"),
        "created": _fmt_time(r.get("creationTime"), "us"),
        # 容器 / 分区 cookie（第三方 iframe 里设的）会带 originAttributes，比如 ^partitionKey=...
        "partition": r.get("originAttributes", "") or "",
    }


def mask(value: str) -> str:
    return value[:4] + "*" * 6 + value[-2:] if len(value) > 8 else "*" * len(value)


def print_table(items: list[dict], width: int | None) -> None:
    def cell(item, col):
        v = item[col]
        if isinstance(v, bool):
            v = "✓" if v else ""
        v = str(v)
        if width and col == "value" and len(v) > width:
            v = v[:width - 3] + "..."
        return v

    cols = [c for c in COLUMNS if c != "partition" or any(i["partition"] for i in items)]
    rows = [[cell(i, c) for c in cols] for i in items]
    widths = [max(len(c), *(len(r[k]) for r in rows)) for k, c in enumerate(cols)]
    print("  ".join(c.ljust(w) for c, w in zip(cols, widths)))
    print("  ".join("-" * w for w in widths))
    for r in rows:
        print("  ".join(v.ljust(w) for v, w in zip(r, widths)))


def main():
    ap = argparse.ArgumentParser(description="查看身份浏览器里指定域名下的 cookie")
    ap.add_argument("identity", nargs="?", help="身份名（identities 下的目录名）")
    ap.add_argument("domain", help="域名或网址，含子域")
    ap.add_argument("--profile", help="直接指定 Firefox 配置目录（给了就不用身份名）")
    ap.add_argument("-n", "--name", help="只看名字包含这个字符串的 cookie（不分大小写）")
    ap.add_argument("--full", action="store_true", help="值不截断")
    ap.add_argument("--mask", action="store_true", help="值打码，只露前 4 位和后 2 位")
    out = ap.add_mutually_exclusive_group()
    out.add_argument("--json", action="store_true", help="输出 JSON")
    out.add_argument("--header", action="store_true", help="输出成 Cookie 请求头")
    args = ap.parse_args()

    if args.profile:
        profile = Path(args.profile)
        label = str(profile)
    elif args.identity:
        if any(ch in args.identity for ch in "/\\") or args.identity in (".", ".."):
            sys.exit("身份名不能带路径，要指定目录请用 --profile")
        profile = IDENTITIES / args.identity / "profile"
        label = args.identity
    else:
        sys.exit("要给身份名，或者用 --profile 指定配置目录")

    cookie_db = profile / "cookies.sqlite"
    if not cookie_db.is_file():
        sys.exit(f"找不到 {cookie_db}（身份名写错了，或者这个身份还没打开过浏览器）")

    domain = normalize_domain(args.domain)
    items = read_cookies(cookie_db, domain)
    if args.name:
        items = [i for i in items if args.name.lower() in i["name"].lower()]
    if args.mask:
        for i in items:
            i["value"] = mask(i["value"])

    if args.json:
        print(json.dumps(items, ensure_ascii=False, indent=2))
    elif args.header:
        # 同名的按最近使用排在后面，后面的覆盖前面的，和 claude_direct 取法一致
        merged = {}
        for i in sorted(items, key=lambda i: i["lastAccessed"]):
            merged[i["name"]] = i["value"]
        print("; ".join(f"{k}={v}" for k, v in merged.items()))
    else:
        print(f"身份: {label}  域名: {domain}（含子域）  共 {len(items)} 个 cookie\n")
        if items:
            print_table(items, None if args.full else 60)


if __name__ == "__main__":
    main()
