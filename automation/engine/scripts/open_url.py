"""在身份的浏览器里打开指定网址（没开浏览器会先打开）。给别的脚本调用，不写 TITLE，所以不出现在面板下拉框里。

和「打开网站」（open.py）的区别：网址由参数 url 给，不看账号配置里的 home_url。

顺序（2026-11-30 用户定的）：窗口打开后先挂上被动抓包监听，再打开网址，这样页面的第一个请求也记得到。
监听挂上后一直有效到浏览器关闭，记在 logs/capture_<身份>.jsonl（见 net_capture.py）。
"""

import time

import cf_guard
import net_capture

AUTO_OPEN = True
KEEP_OPEN = True   # 打开后留着窗口，后面的流程接着用
PARAMS = [
    {"name": "url", "label": "网址", "type": "text", "default": "https://claude.ai/login?reauth=1&from=logout"},
    {"name": "ready", "label": "等这个元素出现才算打开（CSS 选择器；留空 = 登录页等邮箱输入框，别的页面不等）", "type": "text", "default": ""},
    {"name": "clear_cf", "label": "打开前先清掉 Cloudflare 的放行凭证（cf_clearance），测这个出口会不会被拦时用", "type": "bool", "default": False},
]

READY_TIMEOUT = 120   # 等页面真正可用的秒数（含过 Cloudflare 验证的时间）
LOGIN_READY = "input[type=email]"


def run(ctx):
    url = str(ctx.param("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"网址不对：{url or '（空）'}")
    cap = net_capture.attach(ctx.context, ctx.name)   # 先挂监听
    cap.mark(f"打开 {url}")
    ctx.log(f"抓包监听已挂上 → {cap.path.name}")
    start = cap.count
    page = ctx.page
    if ctx.param("clear_cf", False):
        # 测「这个出口会不会被 Cloudflare 拦」时用：把 Cloudflare 留下的 cookie 全清掉，接近新身份第一次来的样子。
        # 只清 cf_clearance 不够（11-30）：__cf_bm、_cfuvid 这些识别 cookie 还在的话，反复通过过验证的身份
        # 换了出口也常常直接放行，测不出东西。登录用的 sessionKey 等不动。
        names = sorted({c.get("name") for c in ctx.context.cookies()
                        if c.get("name") in ("cf_clearance", "__cf_bm", "_cfuvid") or (c.get("name") or "").startswith("cf_")})
        cleared = []
        for cookie_name in names:
            try:
                ctx.context.clear_cookies(name=cookie_name)
                cleared.append(cookie_name)
            except TypeError:
                ctx.log("这个版本的 Playwright 不能按名字清 cookie，没清")
                break
        left = sorted({c.get("name") for c in ctx.context.cookies() if c.get("name") in names})
        ctx.log(f"已清掉 Cloudflare 的 cookie：{'、'.join(cleared) or '（本来就没有）'}" + (f"；没清掉的：{'、'.join(left)}" if left else ""))
    opened_at = time.monotonic()

    def go() -> bool:
        """打开网址，服务器开始回应就算数（不等整页资源都加载完）。
        11-30 实测：代理网关偶尔有个别连接 30 秒不回应，等整页加载完的话一个资源卡住就整步超时 60 秒失败，
        其实页面早就可以用了。页面可不可用由下面等「ready 元素」那一段判断。没打开返回 False"""
        try:
            page.goto(url, timeout=45_000, wait_until="commit")
            return True
        except Exception as e:
            ctx.log(f"网址没打开（{type(e).__name__}: {str(e).splitlines()[0][:80]}）")
            return False

    if not go():                                      # 再打开网址；没打开就再试一次
        ctx.sleep(1.5, 2.5)
        if not go():
            raise RuntimeError(f"连着两次都没打开 {url}（代理没回应？），当前 {page.url}")
    ready = str(ctx.param("ready") or "").strip() or (LOGIN_READY if "claude.ai/login" in url else "")
    state = {"blocked": False}
    if ready:
        def is_ready():
            if not state["blocked"] and cap.find(lambda r: r["type"] == "document" and r["status"] in (403, 429, 503), since=start):
                state["blocked"] = True
                ctx.log("页面先被 Cloudflare 拦了一下（返回 403/429/503），等它放行；要点验证框的话会去点…")
            return page.locator(ready).first.is_visible()

        # 等页面真正可用；等的时候 Cloudflare 要人点验证框就去点，60 秒还没过重新打开一次（cf_guard）
        if not cf_guard.wait_until(ctx, is_ready, timeout=READY_TIMEOUT, reload=go):
            raise RuntimeError(f"{READY_TIMEOUT} 秒了页面还没准备好（没等到 {ready}），"
                               + ("一直被 Cloudflare 拦着，" if state["blocked"] or cf_guard.challenge_title(page) else "")
                               + f"当前 {page.url} 标题「{page.title()}」")
    blocked = state["blocked"]
    ctx.sleep(0.3, 0.5)                               # 等页面加载后紧跟着的接口请求也进来（只影响日志里记到几条）
    cap.flush()
    docs = [r["status"] for i, r in enumerate(cap.records, cap.count - len(cap.records)) if i >= start and r["type"] == "document"
            and "claude.ai" in r["url"]]
    took = time.monotonic() - opened_at
    clearance = any(c.get("name") == "cf_clearance" for c in ctx.context.cookies())
    ctx.log(f"已打开：{page.title()}（{took:.1f}s，抓到 {cap.count - start} 条请求，页面返回 {docs or '?'}"
            + ("，过了一次 Cloudflare 验证" if blocked else "，没被 Cloudflare 拦")
            + f"，cf_clearance {'有' if clearance else '没有'}）")
    return f"打开了 {page.url}" + ("（过了一次 Cloudflare 验证）" if blocked else "")
