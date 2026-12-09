"""登录页第 4 步：在这个身份的浏览器里打开 magic link 登录，按数据包判断结果。

给域名流程调用的子脚本，不写 TITLE，所以不出现在面板下拉框里。接在 login_resend_link 后面：
链接从身份目录的 magic_link.txt 读（上一步存的），用完就删（一次性的）。
打开链接后页面会过一遍 hCaptcha（一般静默通过），再请求 /api/auth/verify_magic_link；成功后种下 sessionKey。
"""

import re

import captcha_guard
import cf_guard
import net_capture
from identity_store import identity_dir

AUTO_OPEN = False
# 参数要在这里声明，面板才会把它传进来（没声明的参数会被丢掉）
PARAMS = [
    {"name": "strict_org", "label": "名下有被封的组织也算账号被封（要用这个号建 Team 时打开：组织被封付不了款）",
     "type": "bool", "default": False},
    {"name": "keep_link", "label": "弹选图题放弃时把 magic link 留着不删（实验脚本换浏览器重开同一条链接用）",
     "type": "bool", "default": False},
]

VERIFY_API = "/api/auth/verify_magic_link"
# 账号被封禁（2026-11-30 bwilson@mgsdft.shop：「Your account is on hold」）。登录本身是成功的，但：
#   - 验证接口的返回里带 "account_banned": true；
#   - 页面不去 /onboarding 或 /new，而是跳到 /restricted；随后请求 /api/account/standing，里面有 banned_at（封禁时间）。
# 两个信号有一个就算。报出去的错里带 BANNED_MARK，流程脚本靠它认出来：这个号移到 GG 分组、换号
# 另一种：账号本身没被封（account_banned=false，登录后正常进主界面），但名下有一个组织被封了——验证接口返回的组织信息里
# "api_disabled_reason": "trust_and_safety"（正常是 null）。2026-11-30 logan.coleman83@0g3sc7l2g.homes：以前建过的 Team
# 组织被封，用它建 Team 走到订阅时接口报「Cannot set up a payment method for a banned organization」。
# 当管理员（参数 strict_org）时登录后就按被封处理；当成员时只在日志里提一句，照常往下做。
BANNED_MARK = "账号被封禁"
BANNED_URL = "/restricted"
STANDING_API = "/api/account/standing"
WAIT_VERIFY = 120
# 弹了 hCaptcha 选图题：等 REOPEN_WAIT 秒，重新打开链接让页面再出一次码，只试 REOPEN_TRIES 次，还弹才按「跳过这个身份」报出去。
# 借鉴自动注册脚本的做法（弹题就刷新页面重出码，11-30 实测刷新后有 3 秒就静默出码的）。和它不同的是：
# 重出之后又弹题不干等 2 分钟——选图题弹着是等不出码的，直接再来一次
REOPEN_TRIES = 1     # 11-30 用户定：只重开一次（原来 2 次）
REOPEN_WAIT = 5      # 看到选图题之后等这么多秒再重新打开链接（11-30 用户定：间隔 5 秒；原来只等 1~2 秒）


def _session_cookie(ctx) -> bool:
    """有没有还没过期的 sessionKey。过期的不算：浏览器不会把它发出去，但 cookies() 照样列出来——
    11-30 lily32 / stephanie.mitchell@dw36.site 的 sessionKey 是 10-27 注册时留下的、11-24 就过期了，
    只看「有没有」就把没登录的当成了登录成功"""
    import time
    now = time.time()
    return any(c.get("name") == "sessionKey" and c.get("value") and not (0 < (c.get("expires") or -1) < now)
               for c in ctx.context.cookies("https://claude.ai"))


def run(ctx):
    path = identity_dir(ctx.name) / "magic_link.txt"
    try:
        link = path.read_text("utf-8").strip()
    except OSError:
        raise RuntimeError("没有 magic_link.txt，先执行取 magic link 那一步") from None
    if not link.startswith("https://claude.ai/magic-link#"):
        raise RuntimeError("magic_link.txt 里不是 claude.ai 的 magic link")

    cap = net_capture.attach(ctx.context, ctx.name)
    cap.mark("打开 magic link")
    since = cap.count
    page = ctx.page

    def open_link():
        # 页面打开后会把地址里 # 后面那段抹掉；这时再打开同一条链接只是改了 #，页面不会重新加载、什么都不做。
        # 所以已经在 magic link 页面上时，先去空白页再打开
        if "/magic-link" in page.url:
            page.goto("about:blank", timeout=15_000)
        try:
            page.goto(link, timeout=60_000)
        except Exception as e:
            # 页面刚打开自己又跳了一次（重新加载 / 改地址），我们这次打开就会被报「被打断」，其实页面照常在走：
            # 12-01 olivia30@ucr1r.cfd 这里报 NS_BINDING_ABORTED 整条流程停了，数据包里 3 秒后验证接口照样返回 200。
            # 所以被打断不算错，接着等验证接口；真没动静的话下面等不到会报超时
            # 另外：goto 等 load 事件 60 秒没等到（代理慢、个别静态资源挂住）也不当失败——页面/验证接口
            # 往往已经跑完了，继续等 verify_magic_link（2026-12-09 实测 magic link 打开超时但验证不走）。
            text = str(e)
            if "Timeout" in type(e).__name__ or "Timeout" in text:
                ctx.log(f"打开链接 60 秒没等到 load 事件（代理慢），不算错，接着等验证接口")
                return
            if not any(k in text for k in ("NS_BINDING_ABORTED", "interrupted by another navigation", "frame was detached")):
                raise
            ctx.log(f"打开链接时页面自己又跳了一次（{text.splitlines()[0][:80]}），不算错，接着等验证接口")

    is_verify = lambda r: VERIFY_API in r["url"] and r["method"] == "POST"
    seen = {"captcha": 0}

    def settled():
        if cap.find(is_verify, since) is not None:
            return True
        # 弹了 hCaptcha 选图题（连着两次都看到才算，免得把一闪而过的当真）：不等了，下面按「跳过这个身份」报出去
        seen["captcha"] = seen["captcha"] + 1 if captcha_guard.image_challenge(page) else 0
        return seen["captcha"] >= 2

    rec = None
    for attempt in range(REOPEN_TRIES + 1):
        if attempt:
            # 验证接口还没调过，链接没用掉，可以再打开
            ctx.log(f"弹了选图题（{captcha_guard.state(page, ctx.context)}）：等 {REOPEN_WAIT} 秒后重新打开链接再出一次码"
                    f"（第 {attempt}/{REOPEN_TRIES} 次）")
            ctx.sleep(REOPEN_WAIT, REOPEN_WAIT)
            cap.mark(f"重新打开 magic link（第 {attempt} 次）")
        open_link()
        if not attempt:
            ctx.log(f"已打开 magic link，等 {VERIFY_API} 返回…")
        seen["captcha"] = 0
        # 等验证接口返回；这期间如果被 Cloudflare 挡着、要点验证框，cf_guard 会去点
        cf_guard.wait_until(ctx, settled, timeout=WAIT_VERIFY, reload=open_link)
        rec = cap.find(is_verify, since)
        if rec is not None or seen["captcha"] < 2:
            break
    if rec is None and seen["captcha"] >= 2:
        ctx.log(f"重新打开 {REOPEN_TRIES} 次后还是弹选图题：{captcha_guard.state(page, ctx.context)}")
        if not ctx.param("keep_link", False):      # 实验脚本要拿同一条链接换个浏览器再开，传 keep_link 留着
            path.unlink(missing_ok=True)
        captcha_guard.check(page, "打开 magic link 后")
        raise RuntimeError(f"{captcha_guard.MARK}（hCaptcha 选图题，打开 magic link 后），按设定跳过这个身份")
    if rec is None:
        raise RuntimeError(f"{WAIT_VERIFY} 秒内没等到 {VERIFY_API}（可能卡在验证码），当前页面 {page.url}")
    body = rec.get("resp_body") or ""
    ctx.log(f"{VERIFY_API} -> {rec['status']} {body[:300]}")
    path.unlink(missing_ok=True)   # 链接已经交出去了，不管成没成都不能再用
    if rec["status"] != 200:
        raise RuntimeError(f"magic link 验证失败：{rec['status']} {body[:200]}")

    for _ in range(20):            # 响应到了，cookie 和跳转可能还要一小会儿
        if _session_cookie(ctx):
            break
        ctx.sleep(0.5, 0.6)
    logged_in = _session_cookie(ctx)
    for _ in range(15):            # 等登录后的跳转落定：地址离开 magic-link 就算（最多 3 秒；原来固定等 2~3 秒）
        if "/magic-link" not in page.url:
            break
        ctx.sleep(0.2, 0.2)
    ctx.sleep(0.3, 0.5)
    cap.flush()
    flagged = bool(re.search(r'"account_banned"\s*:\s*true', body))
    if flagged or BANNED_URL in page.url:
        standing = cap.wait_for(ctx, lambda r: STANDING_API in r["url"], timeout=4, since=since)
        when = re.search(r'"banned_at"\s*:\s*"([^"]+)"', (standing or {}).get("resp_body") or "")
        raise RuntimeError(f"{BANNED_MARK}：登录后页面在 {page.url.split('#')[0]}，验证接口 account_banned={'true' if flagged else '没带'}"
                           + (f"，封禁时间 {when.group(1)[:19]}Z" if when else "") + "；这个号不能用，换号")
    if not logged_in:
        raise RuntimeError(f"{VERIFY_API} 返回 200，但没有种下 sessionKey，当前页面 {page.url}")
    reasons = sorted(set(re.findall(r'"api_disabled_reason"\s*:\s*"([^"]+)"', body)))
    if reasons:
        if ctx.param("strict_org", False):
            raise RuntimeError(f"{BANNED_MARK}：账号本身能登录，但名下有组织被封（api_disabled_reason={'、'.join(reasons)}），"
                               f"用它建 Team 付不了款；换号")
        ctx.log(f"注意：这个号名下有组织被封（api_disabled_reason={'、'.join(reasons)}），账号本身没被封，照常往下做")
    return f"登录成功（已有 sessionKey），当前页面 {page.url}"
