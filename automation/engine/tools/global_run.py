"""命令行：执行一个全局脚本（GLOBAL = True，不用勾选身份），实时打印它的日志直到结束。

走的是面板的接口（/api/task/global），和在面板上选中脚本点「执行」一样。

用法：
    uv run tools/global_run.py <脚本名> [参数 JSON] [--limit 秒]
    uv run tools/global_run.py domain_fill '{"dry_run": true}'
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8765"
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 本机面板，不走代理


def api(path, body=None):
    req = urllib.request.Request(BASE + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"} if body is not None else {})
    try:
        return json.loads(_opener.open(req, timeout=60).read())
    except urllib.error.HTTPError as e:
        return {"_status": e.code, **json.loads(e.read() or b"{}")}


def main():
    ap = argparse.ArgumentParser(description="执行全局脚本并跟日志")
    ap.add_argument("script")
    ap.add_argument("params", nargs="?", default="{}")
    ap.add_argument("--limit", type=int, default=1500)
    args = ap.parse_args()
    started = api("/api/task/global", {"script": args.script, "params": json.loads(args.params)})
    if started.get("_status"):
        raise SystemExit(f"启动失败：{started.get('error') or started}")
    job, shown, status = started.get("id"), None, started
    # 多实例脚本（团队轮换：一个队伍一份）要带上是哪一份，不然读到的不是刚启动的这个
    which = f"&instance={urllib.request.quote(started['instance'])}" if started.get("instance") else ""
    deadline = time.monotonic() + args.limit
    while time.monotonic() < deadline:
        latest = api(f"/api/task/global?script={args.script}{which}")
        if not latest:               # 状态文件正被替换的那一瞬间读不到：不当成结束，下一轮再读
            time.sleep(0.3)
            continue
        status = latest
        log = status.get("log") or []
        if shown is None:
            shown = max((i for i, line in enumerate(log) if line.startswith("——")), default=0)
        for line in log[shown:]:
            print(line, flush=True)
        shown = len(log)
        if status.get("id") != job or status.get("state") != "running":
            break
        time.sleep(1)
    print(f"=> {status.get('state')} | {status.get('message')}")
    sys.exit(0 if status.get("state") == "done" else 1)


if __name__ == "__main__":
    main()
