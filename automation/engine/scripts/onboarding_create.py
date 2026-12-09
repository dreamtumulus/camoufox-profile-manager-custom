"""引导页第 1 步：勾选「同意条款并确认已满 18 岁」，点「Create account」。

给域名流程调用的子脚本，不写 TITLE，所以不出现在面板下拉框里。接在 login_open_link 后面（页面在 /onboarding）。
按数据包判断：记下点击之后 claude.ai 的写请求（POST / PUT / PATCH）和它们的状态码，有 4xx / 5xx 就算失败。

已经同意过条款的号（以前做过这一步，或者自动注册时做过）登录后不会有这一屏，直接是
「How are you planning to use Claude?」——那就什么都不点，算这一步已经做过（11-30 实测 carol.barnes74 重走时卡在这儿）。
"""

from urllib.parse import urlsplit

import human
import net_capture

AUTO_OPEN = False

BUTTON = "Create account"
SETTLE_SECONDS = 20   # 点完最多等这么久，让请求和页面切换落定
NEXT_SCREEN = "[data-testid=onboarding-use-team], [data-testid=onboarding-use-personal]"   # 下一屏的两张卡片
SCREEN_WAIT = 40      # 等「建账号」这一屏或下一屏出现的秒数


TEAM_NAME_URL = "https://claude.ai/create/team/name"
TEAM_PART = "/create/team/"
NOT_APP = ("/login", "/magic-link", "/restricted", "/logout")     # 这些页面说明没登录上或者号有问题，不能当成「已做完引导」


def run(ctx):
    page = ctx.page
    if TEAM_PART in page.url:
        return f"已经在建 Team 的页面（{page.url.split('?')[0]}），没有「同意条款」这一屏，跳过"
    if "/onboarding" not in page.url:
        # 已经做完引导的号（以前用界面注册、一路点到聊天页的那批）：登录后直接在主界面，没有同意条款 / With my team / Team
        # 这几屏。建 Team 的页面可以直接打开（2026-11-30 logan.coleman83@0g3sc7l2g.homes 实测），后面从「团队名」那一步接着做
        if "claude.ai" not in page.url or any(part in page.url for part in NOT_APP):
            raise RuntimeError(f"当前不在引导页：{page.url}")
        was = page.url.split("?")[0]
        cap = net_capture.attach(ctx.context, ctx.name)
        cap.mark("已做完引导的号：直接打开建 Team 的页面")
        page.goto(TEAM_NAME_URL, timeout=45_000, wait_until="commit")
        proceed = page.get_by_role("button", name="Continue", exact=True)
        waited = 0.0
        while not (TEAM_PART in page.url and proceed.is_visible()):
            if waited > 30:
                raise RuntimeError(f"这个号已经做完引导（登录后在 {was}），但建 Team 的页面没打开：{page.url}")
            ctx.sleep(0.4, 0.5)
            waited += 0.45
        return f"这个号已经做完引导（登录后在 {was}），没有「同意条款」这一屏：直接打开了建 Team 的页面 {page.url.split('?')[0]}"
    button = page.get_by_role("button", name=BUTTON, exact=True)
    # 等两种情况之一：「Create account」出来（新号），或者直接是下一屏的卡片（已经同意过条款的号）
    waited = 0.0
    while True:
        if button.is_visible():
            break
        if page.locator(NEXT_SCREEN).first.is_visible():
            return "这个号已经同意过条款，没有「Create account」这一屏，页面直接在「How are you planning to use Claude?」，跳过"
        if waited > SCREEN_WAIT:
            raise RuntimeError(f"{SCREEN_WAIT} 秒了既没有「{BUTTON}」也没有下一屏的卡片，当前页面 {page.url} 标题「{page.title()}」")
        ctx.sleep(0.5, 0.6)
        waited += 0.55
    # 真正的 <input type=checkbox> 被缩成 1 像素藏起来了，点不到；看得见的是 label 里那个 role=checkbox 的方框
    box = page.locator("label[data-testid=onboarding-consent-terms] [role=checkbox]").first
    if not box.count():
        box = page.get_by_role("checkbox").first
    checked = lambda: box.get_attribute("aria-checked") == "true"
    cap = net_capture.attach(ctx.context, ctx.name)

    cap.mark("勾选同意条款")
    human.pause(ctx, "read")        # 读一下条款那行字
    if not checked():
        human.click(ctx, box)
        ctx.sleep(0.3, 0.6)
    if not checked():
        raise RuntimeError("同意条款的勾选框没勾上")
    ctx.log("已勾选同意条款")

    cap.mark(f"点 {BUTTON}")
    since = cap.count
    human.click(ctx, button, before="think")
    ctx.log(f"已点「{BUTTON}」，看后续请求…")

    # 等到按钮消失（页面进了下一屏）或超时
    waited = 0.0
    while waited < SETTLE_SECONDS:
        ctx.sleep(0.25, 0.25)
        waited += 0.25
        try:
            if not button.is_visible():
                break
        except Exception:
            break
    ctx.sleep(0.5, 0.7)
    cap.flush()

    start = cap.count - len(cap.records)
    writes = [r for i, r in enumerate(cap.records, start)
              if i >= since and r["method"] in ("POST", "PUT", "PATCH", "DELETE") and urlsplit(r["url"]).netloc == "claude.ai"]
    for r in writes:
        ctx.log(f"  {r['status']} {r['method']} {urlsplit(r['url']).path[:90]}  {(r.get('resp_body') or '')[:120]}")
    bad = [r for r in writes if r["status"] >= 400]
    if bad:
        raise RuntimeError(f"点「{BUTTON}」后有请求失败：{bad[0]['status']} {urlsplit(bad[0]['url']).path} {(bad[0].get('resp_body') or '')[:200]}")
    try:
        still = button.is_visible()
    except Exception:
        still = False
    if still:
        raise RuntimeError(f"点了「{BUTTON}」{SETTLE_SECONDS} 秒后页面还停在这一屏（{len(writes)} 个写请求）")
    return f"已同意条款并点「{BUTTON}」，{len(writes)} 个写请求都成功，当前页面 {page.url}"
