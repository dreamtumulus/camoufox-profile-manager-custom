"""登录页第 2 步：点「Continue with email」，按数据包判断结果（等 send_magic_link 接口返回）。

给域名流程调用的子脚本，不写 TITLE，所以不出现在面板下拉框里。接在 login_email（填邮箱）后面。
点完页面会先过一遍 hCaptcha（一般静默通过），再请求 /api/auth/send_magic_link 发登录邮件。
"""

import json

import captcha_guard
import human
import mailbox
import net_capture

AUTO_OPEN = False

BUTTON = "Continue with email"
SEND_API = "/api/auth/send_magic_link"
WAIT_SECONDS = 90   # hCaptcha 出码偶尔要十几秒
# 发信接口偶尔返回 400 missing_client_attestation（请求里带的 hCaptcha 码没被认；11-30 betty_hughes18@dw36.site 遇到，
# 加入团队的接口也出过同样的错，再点一次就过了）。
# 12-01 用户定：「hcp加载失败 提示不能验证浏览器 这种情况刷新再来一次」——当天 rebecca.henderson74@x51kajo.forum
# 原地再点了 2 次都还是这个错（页面上是「Couldn’t verify your browser」，hCaptcha 没出码）。所以改成：
# 刷新登录页、重新填邮箱、再点一次，只重来这么多次
RETRY_CODE = "missing_client_attestation"
SEND_RETRIES = 1
EMAIL_INPUT = "input[type=email]"
# 点了按钮页面完全没反应（既没去出 hCaptcha 的码，也没发信；11-30 实验里 2 个新身份遇到，干等 90 秒后失败）：
# 等这么多秒还一个相关请求都没有，就再点一次，最多补点这么多次
DEAD_CLICK = 20
RECLICKS = 2


def run(ctx):
    page = ctx.page
    if "claude.ai/login" not in page.url:
        raise RuntimeError(f"当前不在登录页：{page.url}")
    box = page.locator("input[type=email]").first
    typed = box.input_value() if box.count() else ""
    if not typed:
        raise RuntimeError("邮箱输入框是空的，先执行填邮箱")
    # 取信接口是「读过即没」的：发信之前先读一次，把可能留着的旧邮件清掉，后面拿到的一定是这次发的
    try:
        stale = mailbox.latest(typed)
        if stale is not None:
            ctx.log(f"邮箱里有一封旧邮件（{mailbox.mail_id(stale)}），已读掉")
    except mailbox.MailboxError as e:
        raise RuntimeError(f"取信接口不通，先不发信：{e}") from e
    cap = net_capture.attach(ctx.context, ctx.name)
    cap.mark(f"点 {BUTTON}（{typed}）")
    since = cap.count
    button = page.get_by_role("button", name=BUTTON, exact=True)
    for attempt in range(SEND_RETRIES + 1):
        since = cap.count
        button.wait_for(state="visible", timeout=15_000)
        human.click(ctx, button)
        ctx.log(f"已点「{BUTTON}」，等 {SEND_API} 返回…")

        is_send = lambda r: SEND_API in r["url"] and r["method"] == "POST"
        reacted = lambda r: is_send(r) or "hcaptcha.com" in r["url"]
        check = lambda: captcha_guard.check(page, "点 Continue with email 后")
        rec, waited = None, 0
        for reclick in range(RECLICKS + 1):
            rec = cap.wait_for(ctx, is_send, timeout=DEAD_CLICK, since=since, check=check)
            waited += DEAD_CLICK
            if rec is not None or cap.find(reacted, since) is not None or reclick == RECLICKS:
                break
            ctx.log(f"点了 {DEAD_CLICK} 秒页面没有任何反应（没出码也没发信），再点一次（第 {reclick + 1}/{RECLICKS} 次）")
            cap.mark(f"补点 {BUTTON}（第 {reclick + 1} 次）")
            human.click(ctx, button)
        if rec is None:
            rec = cap.wait_for(ctx, is_send, timeout=max(10, WAIT_SECONDS - waited), since=since, check=check)
        if rec is None:
            seen = sorted({r["url"].split("?")[0] for r in list(cap.records)[-(cap.count - since):]} if cap.count > since else [])
            raise RuntimeError(f"{WAIT_SECONDS} 秒内没等到 {SEND_API}（可能卡在验证码）。这期间的请求：{'；'.join(seen)[:400] or '没有'}")
        body = (rec.get("resp_body") or "")[:300]
        ctx.log(f"{SEND_API} -> {rec['status']} {body}")
        if rec["status"] == 400 and RETRY_CODE in body and attempt < SEND_RETRIES:
            ctx.log(f"接口说 {RETRY_CODE}（hCaptcha 没出码，页面提示不能验证浏览器）：刷新登录页再来一次（第 {attempt + 1}/{SEND_RETRIES} 次）")
            ctx.sleep(1.5, 2.5)
            cap.mark("刷新登录页重来")
            page.reload(timeout=60_000, wait_until="domcontentloaded")
            box = page.locator(EMAIL_INPUT).first
            box.wait_for(state="visible", timeout=45_000)
            human.pause(ctx, "read")
            human.paste(ctx, box, typed)      # 刷新后邮箱框空了，重新填（和 login_email 一样整段填入）
            ctx.sleep(0.3, 0.6)
            if box.input_value() != typed:
                raise RuntimeError(f"刷新后邮箱没填对：框里是「{box.input_value()}」，应该是「{typed}」")
            cap.mark(f"再点 {BUTTON}（刷新后）")
            continue
        break
    if rec["status"] != 200:
        raise RuntimeError(f"发登录邮件失败：{rec['status']} {body}")
    try:
        sent = json.loads(rec.get("resp_body") or "{}").get("sent")
    except ValueError:
        sent = None
    ctx.sleep(0.3, 0.5)   # 等页面切到「去邮箱查收」那一屏（下一步是取邮件，本来就要等）
    return f"已点「{BUTTON}」，{SEND_API} 返回 200" + (f"（sent={sent}）" if sent is not None else "") + f"，当前页面 {page.url}"
