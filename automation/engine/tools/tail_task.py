"""命令行：盯某个身份正在跑的脚本，把新出来的日志一行行打印出来，跑完（或到时间）退出。

用法：
    uv run tools/tail_task.py <身份> [--seconds 60] [--from-mark 脚本名]
每次调用从「这个脚本最近一次开始」那一行往后打；--skip N 跳过前 N 行（上次已经看过的）。
"""

import argparse
import json
import sys
import time
import urllib.parse
import urllib.request

BASE = "http://127.0.0.1:8765"
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 本机面板，不走代理
NOISE = ("跳转诊断", "请求头：", "启动器", "检测代理", "等待浏览器", "整理启动", "下发到开始执行", "加载脚本：")


def status(name):
    return json.loads(_opener.open(f"{BASE}/api/task/log?name={urllib.parse.quote(name)}", timeout=30).read())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("name")
    ap.add_argument("--seconds", type=int, default=60)
    ap.add_argument("--skip", type=int, default=0)
    args = ap.parse_args()
    shown, deadline = args.skip, time.monotonic() + args.seconds
    while True:
        st = status(args.name)
        log = st.get("log") or []
        start = max((i for i, line in enumerate(log) if line.startswith("——")), default=0)
        lines = [line for line in log[start:] if not any(n in line for n in NOISE)]
        for line in lines[shown:]:
            print(line[:240], flush=True)
        shown = max(shown, len(lines))
        if st.get("state") not in ("queued", "running", "waiting"):
            print(f"=> {st.get('state')} | {str(st.get('message') or '')[:300]}", flush=True)
            break
        if time.monotonic() > deadline:
            print(f"…还在跑（已打印 {shown} 行）", flush=True)
            break
        time.sleep(2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
