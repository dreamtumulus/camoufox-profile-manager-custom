"""命令行：给某个身份换一条代理（模板随机 sessID）并把浏览器里的旧数据清干净，用来换出口重测。

用法：
    uv run tools/fresh_proxy.py <身份> <代理模板>
做的事（2026-11-30 用户要求换代理时「记得清理缓存」）：
    1) 浏览器开着就先关掉；
    2) 身份的代理换成按模板生成的（随机 sessID / sid）；
    3) 删掉磁盘上的 HTTP 缓存（profile/cache2，浏览器关着才删得了；只删不看内容）；
    4) 打开浏览器执行 clear_site_data：清全部 cookie 和 claude.ai 的本地存储。
出口不在支持地区（面板不让开）会换一个 sessID 再来，最多 4 次。指纹不动。
"""

import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import step  # noqa: E402
from claude_regions import random_proxy  # noqa: E402
from identity_store import is_running, mask_proxy, profile_dir, set_proxy  # noqa: E402


def main():
    name, template = sys.argv[1], sys.argv[2]
    if is_running(name):
        step.run(name, "close_browser", {}, limit=60)
        for _ in range(40):
            if not is_running(name):
                break
            time.sleep(0.5)
    print("浏览器已关" if not is_running(name) else "浏览器没关掉，后面删缓存可能删不干净", flush=True)
    for attempt in range(1, 5):
        meta = set_proxy(name, random_proxy(template))
        print(f"代理 → {mask_proxy(meta.get('proxy'))}", flush=True)
        cache = profile_dir(name) / "cache2"
        if cache.exists():
            shutil.rmtree(cache, ignore_errors=True)
        print("磁盘上的 HTTP 缓存：" + ("还有残留（文件被占用）" if cache.exists() and any(cache.iterdir()) else "已删"), flush=True)
        try:
            status = step.run(name, "clear_site_data", {}, limit=180)   # 它自己会把日志打出来
        except SystemExit as e:                                         # 面板没让执行（比如出口不在支持地区）
            status = {"state": "refused", "message": str(e)}
        message = str(status.get("message") or status.get("state"))
        if status.get("state") == "done":
            print(f"=> 清理完成：{message}", flush=True)
            return 0
        print(f"=> 第 {attempt} 次没成：{message[:200]}", flush=True)
        if "不在 Claude 支持地区" not in message:
            return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
