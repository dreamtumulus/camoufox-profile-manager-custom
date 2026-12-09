"""Camoufox 冒烟测试：启动浏览器，打印页面看到的指纹和出口 IP。

用法：
    uv run main.py                                   # 不设代理
    uv run main.py --proxy http://127.0.0.1:10808    # 走代理
    （两种情况都开 geoip 和 pin_cpu_cores，时区/语言/地理位置/WebRTC 按出口 IP 自动对齐）
    uv run main.py --proxy http://user:pass@host:port --headful
"""

import argparse
import json
from urllib.parse import urlsplit

from camoufox.sync_api import Camoufox

# 在页面里读取常见指纹字段
PROBE = """() => {
  const gl = document.createElement('canvas').getContext('webgl');
  const dbg = gl && gl.getExtension('WEBGL_debug_renderer_info');
  return {
    userAgent: navigator.userAgent,
    platform: navigator.platform,
    hardwareConcurrency: navigator.hardwareConcurrency,
    languages: navigator.languages,
    webdriver: navigator.webdriver,
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    screen: [screen.width, screen.height],
    webglVendor: dbg ? gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL) : null,
    webglRenderer: dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : null,
  };
}"""


def parse_proxy(url: str) -> dict:
    """把 http://user:pass@host:port 拆成 Playwright 的代理格式"""
    parts = urlsplit(url)
    proxy = {"server": f"{parts.scheme}://{parts.hostname}:{parts.port}"}
    if parts.username:
        proxy["username"] = parts.username
        proxy["password"] = parts.password or ""
    return proxy


def main():
    parser = argparse.ArgumentParser(description="Camoufox 冒烟测试")
    parser.add_argument("--proxy", help="代理地址，如 http://127.0.0.1:10808")
    parser.add_argument("--headful", action="store_true", help="显示浏览器窗口")
    args = parser.parse_args()

    # geoip：按出口 IP 对齐时区/语言/地理位置/WebRTC；不设代理时按本机实际出口查
    # pin_cpu_cores：把浏览器绑到身份声明的核数上，页面测出来的核数和报的一致
    # os 固定 windows：和本机同系统，显卡与 canvas 像素一致，不需要 canvas 噪声
    options = {"headless": not args.headful, "geoip": True, "pin_cpu_cores": True, "os": "windows"}
    if args.proxy:
        from identity_store import browser_proxy
        options["proxy"] = parse_proxy(browser_proxy(args.proxy))

    with Camoufox(**options) as browser:
        page = browser.new_page()
        page.goto("https://api.ipify.org?format=json", timeout=60_000)
        ip = json.loads(page.inner_text("body"))["ip"]
        page.goto("https://example.com", timeout=60_000)
        result = {"exitIP": ip, **page.evaluate(PROBE)}
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
