"""命令行：让某个已打开的身份浏览器执行一个脚本，等它跑完，打印这次的日志；可选再截一张图。

逐步调试域名流程时用，走的就是面板的接口（/api/task/run、/api/task/log），和在面板上勾选执行一样。

用法：
    uv run tools/step.py <身份> <脚本名> [参数 JSON] [--shot] [--limit 秒]
    uv run tools/step.py a@b.com ui_click '{"text": "With my team"}' --shot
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


def run(name: str, script: str, params: dict = None, limit: int = 300) -> dict:
    before = (api(f"/api/task/log?name={name}") or {}).get("id")
    result = api("/api/task/run", {"names": [name], "script": script, "params": params or {}})
    if result.get("_status"):
        raise SystemExit(f"下发失败：{result}")
    first = result["results"][0]
    if not first.get("ok") or first.get("skipped"):
        raise SystemExit(f"没有执行：{first.get('message')}")
    status = {}
    for _ in range(limit):
        time.sleep(1)
        status = api(f"/api/task/log?name={name}") or {}
        if status.get("id") != before and status.get("script") == script and status.get("state") not in ("queued", "running"):
            break
    log = status.get("log") or []
    start = max((i for i, line in enumerate(log) if line.startswith("——")), default=0)
    print("\n".join(line[:600] for line in log[start:]))
    print(f"=> {status.get('state')} | {status.get('message')}")
    return status


def main():
    ap = argparse.ArgumentParser(description="让已打开的身份浏览器执行一个脚本并打印日志")
    ap.add_argument("name")
    ap.add_argument("script")
    ap.add_argument("params", nargs="?", default="{}")
    ap.add_argument("--shot", action="store_true", help="跑完再执行 _screenshot 截一张图")
    ap.add_argument("--limit", type=int, default=300)
    args = ap.parse_args()
    status = run(args.name, args.script, json.loads(args.params), args.limit)
    if args.shot:
        time.sleep(1.5)
        run(args.name, "_screenshot", {}, 90)
    sys.exit(0 if status.get("state") == "done" else 1)


if __name__ == "__main__":
    main()
