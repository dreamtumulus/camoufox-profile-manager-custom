"""逐个代理测「打开 claude.ai 登录页会不会被 Cloudflare 拦」，汇总成表。

每个代理：挑一个测试用的管理员身份（轮流）→ 把它的代理换成这个 → 清掉旧的 cf_clearance → 打开登录页
（域名流程的第 1 步，等到邮箱输入框出现）→ 关窗口。不选域名、不建身份、不改备注。全部测完把这些身份的代理改回原样。
走的是面板接口（/api/task/global 执行 domain_fill 的「指定管理员」模式）。

用法：
    uv run tools/cf_sweep.py <代理列表文件> <身份1,身份2,…> [--limit N]
    uv run tools/cf_sweep.py <代理列表文件> --fresh [--limit N]

--fresh（推荐）：每个代理新建一个全新的临时身份（cftest…@cf-test.invalid，全新指纹、空的浏览器资料）来测，
测完就删。这才是「新身份第一次用这个出口」的真实情况。
不加 --fresh、反复用同一批身份的问题（11-30 踩到）：浏览器资料里留着 Cloudflare 的 cookie，
而且脚本里「清 cookie」对 cf_clearance / __cf_bm 实际清不掉（日志里写着"没清掉的"），
结果通过过一次验证的身份换了出口也直接放行，看起来像「没被拦」，其实是旧凭证在起作用。
代理列表一行一个，host:port:user:pass 或 http://user:pass@host:port 都行。
结果写到 logs/cf_sweep_<时间>.json，屏幕上打印汇总表（不打印代理的账号密码）。
"""

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8765"
ROOT = Path(__file__).resolve().parent.parent
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 本机面板，不走代理


def api(path, body=None):
    req = urllib.request.Request(BASE + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"} if body is not None else {})
    try:
        return json.loads(_opener.open(req, timeout=120).read())
    except urllib.error.HTTPError as e:
        return {"_status": e.code, **json.loads(e.read() or b"{}")}


def host_of(proxy: str) -> str:
    """只留 host:port，用来显示"""
    m = re.search(r"@([^:/@]+:\d+)", proxy)
    if m:
        return m.group(1)
    parts = proxy.replace("http://", "").split(":")
    return ":".join(parts[:2])


def run_fresh(n: int, proxy: str) -> dict:
    """新建一个临时身份（代理直接配成要测的）→ 测 → 删掉"""
    name = f"cftest{n:02d}{time.strftime('%H%M%S')}@cf-test.invalid"
    made = api("/api/identities", {"name": name, "proxy": proxy})
    if made.get("_status"):
        return {"ok": False, "message": f"临时身份没建成：{made.get('error')}", "seconds": 0, "admin": name}
    try:
        result = run_one(name, "", clear_cf=False)
    finally:
        deleted = None
        for _ in range(20):                         # 浏览器刚关，文件可能还占着，等一下再删
            time.sleep(1.5)
            r = api("/api/delete", {"names": [name]})
            deleted = (r.get("results") or [{}])[0]
            if deleted.get("ok"):
                break
        if not (deleted or {}).get("ok"):
            print(f"  临时身份 {name} 没删掉：{(deleted or {}).get('message')}", flush=True)
    return {**result, "admin": name}


def run_one(admin: str, proxy: str, clear_cf: bool = True) -> dict:
    started = time.monotonic()
    first = api("/api/task/global", {"script": "domain_fill", "params": {
        "admin": admin, "proxy": proxy, "start": 1, "stop": 1, "clear_cf": clear_cf, "close": True}})
    if first.get("_status"):
        return {"ok": False, "message": f"启动失败：{first.get('error')}", "seconds": 0}
    job, status = first.get("id"), first
    while time.monotonic() - started < 420:
        time.sleep(1)
        status = api("/api/task/global?script=domain_fill") or {}
        if status.get("id") != job or status.get("state") != "running":
            break
    message = str(status.get("message") or "")
    result = {"ok": status.get("state") == "done", "message": message, "seconds": round(time.monotonic() - started, 1)}
    m = re.search(r"完整日志 (\S+\.log)", message)
    text = ""
    if m:
        try:
            text = Path(m.group(1)).read_text("utf-8")
        except OSError:
            pass
    result["run_log"] = m.group(1) if m else ""
    result["blocked"] = "先被 Cloudflare 拦了一下" in text
    clicks = re.findall(r"已点验证框（第 (\d+) 次", text)
    result["clicks"] = int(clicks[-1]) if clicks else 0
    result["reloaded"] = "重新打开一次" in text
    opened = re.search(r"已打开：.*?（([\d.]+)s，抓到 \d+ 条请求，页面返回 (\[[^\]]*\]|\?)", text)
    result["page_seconds"] = float(opened.group(1)) if opened else None
    result["statuses"] = opened.group(2) if opened else ""
    exit_line = re.search(r"出口 (\S+) (\S+)", text)
    result["cf_clearance"] = "cf_clearance 有" in text
    check = re.search(r"\| \d\d:\d\d:\d\d (换了 .*|.*连不上.*|.*出口 IP.*)", text)
    result["note"] = check.group(1)[:120] if check and not result["ok"] else ""
    return result


def main():
    ap = argparse.ArgumentParser(description="逐个代理测登录页会不会被 Cloudflare 拦")
    ap.add_argument("proxies")
    ap.add_argument("admins", nargs="?", default="")
    ap.add_argument("--fresh", action="store_true", help="每个代理新建一个全新的临时身份来测，测完删掉")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    proxies = [line.strip() for line in Path(args.proxies).read_text("utf-8").splitlines() if line.strip() and not line.startswith("#")]
    if args.limit:
        proxies = proxies[:args.limit]
    admins = [a.strip() for a in args.admins.split(",") if a.strip()]
    if not args.fresh and not admins:
        raise SystemExit("给出测试用的身份，或者加 --fresh")
    original = {}
    if not args.fresh:
        known = {i["name"]: i for i in api("/api/identities")}
        missing = [a for a in admins if a not in known]
        if missing:
            raise SystemExit(f"没有这些身份：{missing}")
        original = {a: known[a].get("proxy") for a in admins}

    rows = []
    out = ROOT / "logs" / f"cf_sweep_{time.strftime('%Y%m%d-%H%M%S')}.json"
    try:
        for n, proxy in enumerate(proxies, 1):
            if args.fresh:
                row = {"n": n, "proxy": host_of(proxy), **run_fresh(n, proxy)}
            else:
                admin = admins[(n - 1) % len(admins)]
                row = {"n": n, "proxy": host_of(proxy), "admin": admin, **run_one(admin, proxy)}
            rows.append(row)
            verdict = ("要点验证框 x%d" % row["clicks"] if row["clicks"] else "被拦后自动放行" if row["blocked"] else "没被拦") if row["ok"] else "失败"
            print(f"[{n}/{len(proxies)}] {row['proxy']:<24} {verdict:<12} 页面 {row['page_seconds']}s 返回 {row['statuses']} "
                  f"{'重开过 ' if row['reloaded'] else ''}{'' if row['ok'] else row['message'][:150]}", flush=True)
            out.write_text(json.dumps(rows, ensure_ascii=False, indent=1), "utf-8")
            time.sleep(2)
    finally:
        for admin, proxy in original.items():       # 把测试身份的代理改回原样
            r = api("/api/proxy", {"name": admin, "proxy": proxy or ""})
            print(f"恢复 {admin} 的代理：{'成功' if not r.get('_status') else r.get('error')}", flush=True)
    ok = [r for r in rows if r["ok"]]
    print(f"\n共 {len(rows)} 个代理：打开成功 {len(ok)}，失败 {len(rows) - len(ok)}；"
          f"没被拦 {sum(1 for r in ok if not r['blocked'])}，被拦后自动放行 {sum(1 for r in ok if r['blocked'] and not r['clicks'])}，"
          f"要点验证框 {sum(1 for r in ok if r['clicks'])}，重开过页面 {sum(1 for r in rows if r['reloaded'])}")
    print(f"明细：{out}")
    sys.exit(0)


if __name__ == "__main__":
    main()
