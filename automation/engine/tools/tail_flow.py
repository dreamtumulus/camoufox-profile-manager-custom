"""命令行：跟「订阅流程」这类全局脚本的运行日志，把新出来的进度一行行打出来。

用法：
    uv run tools/tail_flow.py [--seconds 90] [--script domain_fill] [--reset]
每次调用接着上次打到的位置往下打（位置记在 logs/_tail_flow.pos），到时间或者全局脚本跑完就退出。
只打步骤行和几种要紧的明细（选图题、重新打开链接、点 Cloudflare 验证框、清浏览器数据、接口返回），
子脚本的逐行明细要看完整日志。--reset 从最新一份日志的开头重新打。
"""

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "logs" / "domain_flow"
POS = ROOT / "logs" / "_tail_flow.pos"
BASE = "http://127.0.0.1:8765"
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 本机面板，不走代理
KEEP = ("选图题", "重新打开链接", "已点验证框", "Cloudflare 验证已通过", "cookie 清掉", "verify_magic_link ->",
        "send_magic_link 返回", "join_via_link ->", "Stripe 确认", "升级接口", "missing_client_attestation", "账单",
        "邀请链接已保存（", "的席位：", "推广弹窗", "出口不在支持地区",
        # 上架那一步（team_onboard / oauth_click / platforms.ccmax）
        "上架到", "待登录账号", "同意页", "Authorize", "点界面授权", "打码平台", "授权接口", "授权请求", "回填", "code#state", "授权成功",
        "接入会话", "授权链接", "授权码", "后台部署", "套子域名接口", "子域名")


def job_state(script: str) -> str:
    try:
        return json.loads(_opener.open(f"{BASE}/api/task/global?script={script}", timeout=20).read()).get("state") or ""
    except Exception:
        return "?"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=90)
    ap.add_argument("--script", default="domain_fill")
    ap.add_argument("--reset", action="store_true")
    args = ap.parse_args()
    try:
        state = {} if args.reset else json.loads(POS.read_text("utf-8"))
    except (OSError, ValueError):
        state = {}
    deadline = time.monotonic() + args.seconds
    while True:
        files = sorted(LOGS.glob("*.log"), key=lambda f: f.stat().st_mtime)
        # 连续做几队时每队一份日志：先把上次那份剩下的打完，再按时间顺序接着打后面新出来的（原来直接跳到最新一份，
        # 上一队结尾那几行——上架结果、这一队的汇总——就漏了）
        names = [str(f) for f in files]
        todo = files[names.index(state["path"]):] if state.get("path") in names else files[-1:]
        for path in todo:
            if state.get("path") != str(path):
                state = {"path": str(path), "pos": 0}
                print(f"===== {path.name} =====", flush=True)
            with open(path, "rb") as f:
                f.seek(state["pos"])
                chunk = f.read()
            cut = chunk.rfind(b"\n") + 1          # 只处理完整的行
            for line in chunk[:cut].decode("utf-8", "replace").splitlines():
                detail = line.startswith("    | ") or line.startswith("    （")
                if not detail or any(k in line for k in KEEP):
                    print(line[:260], flush=True)
            state["pos"] += cut
            POS.write_text(json.dumps(state), "utf-8")
        running = job_state(args.script) in ("queued", "running", "waiting")
        if not running:
            print(f"=> 全局脚本 {args.script} 现在的状态：{job_state(args.script)}", flush=True)
            break
        if time.monotonic() > deadline:
            break
        time.sleep(2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
