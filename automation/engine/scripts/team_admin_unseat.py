"""管理员把自己的席位改成「无席位」：左下角个人中心 → Organization settings → Members → 自己那一行的 Seat type 选「No seat assigned」。

给域名流程调用的子脚本，不写 TITLE，所以不出现在面板下拉框里。接在 onboarding_role 后面（页面在 claude.ai/new 主界面）。
怎么到 Members 页面：直接打开它的地址（11-30 用户同意，为了省时间）；打不开才走上面那条点击路径。
为什么要改（2026-11-30 用户定的）：管理员不占席位，3 个高级席位都留给成员。改完管理员自己「No access to Claude」，
但仍是 Primary owner，管理后台照常能用。

页面上的元素（2026-11-30 看的）：
    左下角个人中心           button[data-testid=user-menu-button]（文字是头像 + 邮箱，每个号不一样，所以按 testid 找）
    菜单里的组织管理         role=menuitem「Organization settings」→ /admin-settings/organization
    左侧导航                 link「Members」→ /admin-settings/members
    自己那一行的席位下拉     button[role=combobox][aria-label="Seat type for <邮箱>"]，旁边隐藏 input 的值是 team_tier_1 / unassigned
    下拉选项                 role=option「No seat assigned」/「Premium seat」
按数据包判断：PUT /api/organizations/<组织>/members/<成员> 请求体 {"seat_tier": "unassigned"}，返回 200。没有确认弹框。
"""

import json
from urllib.parse import urlsplit

import human
import net_capture

AUTO_OPEN = False
# 要声明出来才传得进来：任务框架只带脚本 PARAMS 里声明过的参数，没声明的会被丢掉
# （12-05 第一次真跑管理员顶上就栽在这：seat=premium 没传进来，脚本按默认的「改成无席位」做了，回了一句「不用改」）
PARAMS = [
    {"name": "seat", "label": "改成什么：unassigned = 无席位（默认），premium = 把席位改回来", "type": "text", "default": "unassigned"},
]

MEMBERS_URL = "/admin-settings/members"
ORG_URL = "/admin-settings/organization"
OPTION = "No seat assigned"
WANT_TIER = "unassigned"


def _wait(ctx, ok, seconds: float, what: str) -> None:
    waited = 0.0
    while not ok():
        if waited > seconds:
            raise RuntimeError(f"{seconds:.0f} 秒了还没等到：{what}（当前页面 {ctx.page.url}）")
        ctx.sleep(0.3, 0.4)
        waited += 0.35


def seat_label(trigger) -> str:
    """席位下拉上现在显示的是什么（Premium / Unassigned …）。
    读里面那个带 title 的 span：按钮的文字后面还跟着一个图标字符，直接比文字会对不上"""
    try:
        title = trigger.locator("[title]").first.get_attribute("title", timeout=3000)
        if title:
            return title.strip()
    except Exception:
        pass
    return "".join(ch for ch in trigger.inner_text() if ch.isascii()).strip()


MEMBERS_PAGE = "https://claude.ai/admin-settings/members"
DIRECT_WAIT = 20     # 直接打开 Members 页面后，这么多秒内要看到席位下拉，不然改走点击路径


def open_direct(ctx, cap, trigger) -> bool:
    """直接打开 Members 页面的地址（2026-11-30 用户同意，省掉「个人中心 → Organization settings → Members」三次点击，约 10 秒）。
    看到自己那一行的席位下拉才算到了；没到返回 False，由调用方改走点击路径"""
    page = ctx.page
    cap.mark("直接打开 Members 页面")
    try:
        page.goto(MEMBERS_PAGE, timeout=45_000, wait_until="commit")
    except Exception as e:
        ctx.log(f"直接打开 Members 页面没成（{type(e).__name__}），改走点击路径")
        return False
    waited = 0.0
    while waited < DIRECT_WAIT:
        try:
            if trigger.is_visible():
                return True
        except Exception:
            pass
        ctx.sleep(0.3, 0.4)
        waited += 0.35
    ctx.log(f"直接打开后 {DIRECT_WAIT} 秒没看到席位下拉（当前 {page.url}），改走点击路径")
    return False


def open_members(ctx, cap) -> None:
    """点击路径（直接打开不成时的退路）：从主界面走到 Members 页面；已经在管理后台里就少走几步"""
    page = ctx.page
    if MEMBERS_URL in page.url:
        return
    if "/admin-settings/" not in page.url:
        # 主界面可能弹着推广弹窗（Admin message…），不关掉左下角点不了。它在页面加载完几秒后才弹出来：
        # 最多等 3 秒看它出不出现，出现了马上关；没出现就继续（之后点不动时 human.click 还会再关一次）。
        # 原来等 6 秒：11-30 有一队根本没弹，白等了 6 秒
        for _ in range(6):
            if human.close_spotlight(ctx, ctx.log):
                break
            ctx.sleep(0.45, 0.55)
        cap.mark("点左下角个人中心")
        human.click(ctx, page.locator("[data-testid=user-menu-button]").first)
        item = page.get_by_role("menuitem", name="Organization settings").first
        item.wait_for(state="visible", timeout=15_000)
        cap.mark("点 Organization settings")
        human.click(ctx, item)
        _wait(ctx, lambda: "/admin-settings/" in page.url, 30, "进入组织管理页面")
        human.pause(ctx, "read")
    link = page.get_by_role("link", name="Members", exact=True).first
    link.wait_for(state="visible", timeout=30_000)
    cap.mark("点 Members")
    human.click(ctx, link)
    _wait(ctx, lambda: MEMBERS_URL in page.url, 30, "进入 Members 页面")


TOOK_MARK = "席位已改回来"          # take_seat 成功时返回的话以它们开头：调用方（team_rotate）认这两个标记，别的话一律当没改成
HAS_MARK = "本来就有席位"
SEAT_OPTION = "Premium seat"     # 改回来时优先选它（11-30 看到的选项就两个：No seat assigned / Premium seat）


def take_seat(ctx, cap, trigger, email: str, current: str) -> str:
    """把自己的席位从无席位改回有席位（脚本参数 seat=premium）。2026-12-05 用户定：团队轮换里域名身份到 9 个上限、
    没人可换时，「管理员自己本身也可以上 把席位改回来 上架」。和改成无席位是同一个下拉、同一个请求，只是选项反过来：
    优先选「Premium seat」，没有这一项就选第一个不是「No seat assigned」的。
    只在团队有空席位时调（调用方保证）。没有空席位时页面可能弹加购席位的确认框——那会花钱，这里**不点任何确认框**：
    40 秒内没等到改席位的请求就报错，由人来看。
    **12-05 写的时候只按改成无席位的那套元素反过来写，改回来这条路没用真号跑过。**"""
    page = ctx.page
    if current.lower() != "unassigned":
        return f"{HAS_MARK}：{email} 的席位本来就是 {current}，不用改"
    cap.mark(f"点开 {email} 的席位下拉（现在是 {current}）")
    human.click(ctx, trigger)
    option = page.get_by_role("option", name=SEAT_OPTION).first
    try:
        option.wait_for(state="visible", timeout=8_000)
        name = SEAT_OPTION
    except Exception:
        names = [t.strip() for t in page.get_by_role("option").all_inner_texts()]
        name = next((t for t in names if t and t.lower() != OPTION.lower()), "")
        if not name:
            raise RuntimeError(f"席位下拉里没有可选的席位（看到的选项：{names}）")
        option = page.get_by_role("option", name=name).first
    cap.mark(f"选 {name}")
    since = cap.count
    human.click(ctx, option)
    ctx.log(f"{email} 的席位：{current} → 已选「{name}」，等接口返回…")
    is_update = lambda r: (urlsplit(r["url"]).netloc == "claude.ai" and r["method"] == "PUT"
                           and "/members/" in urlsplit(r["url"]).path and "seat_tier" in (r.get("post") or ""))
    rec = cap.wait_for(ctx, is_update, timeout=40, since=since)
    if rec is None:
        raise RuntimeError(f"40 秒内没等到改席位的请求（可能弹了确认框，比如要加购席位——没有点），当前页面 {page.url}")
    ctx.log(f"  {rec['status']} PUT {urlsplit(rec['url']).path[:90]}  请求体 {(rec.get('post') or '')[:80]}")
    if rec["status"] != 200:
        raise RuntimeError(f"改席位失败：{rec['status']} {(rec.get('resp_body') or '')[:200]}")
    try:
        sent = json.loads(rec.get("post") or "{}").get("seat_tier")
    except ValueError:
        sent = None
    if not sent or sent == WANT_TIER:
        raise RuntimeError(f"发出去的席位不对：{sent}")
    # 改没改成按数据包认（12-05 用户：「改可能会失败 应该看数据包 是否改成功」）：请求 200 之外，返回里的席位也要对。
    # 返回里带了 seat_tier 就必须等于发出去的；没带这一项（返回不是这个样子）就记一笔，只按 200 认
    try:
        body = json.loads(rec.get("resp_body") or "{}")
    except ValueError:
        body = {}
    got = body.get("seat_tier") if isinstance(body, dict) else None
    if got is None and isinstance(body, dict):
        got = next((v.get("seat_tier") for v in body.values() if isinstance(v, dict) and v.get("seat_tier") is not None), None)
    if got is not None and got != sent:
        raise RuntimeError(f"改席位的请求返回 200，但返回里的席位是 {got}，不是发出去的 {sent}：没改成")
    if got is None:
        ctx.log(f"  改席位的返回里没有 seat_tier 这一项（返回开头：{(rec.get('resp_body') or '')[:120]}），只按 200 认")
    _wait(ctx, lambda: seat_label(trigger).lower() != "unassigned", 20, "页面上的席位不再是 Unassigned")
    ctx.sleep(0.3, 0.5)
    return f"{TOOK_MARK}：{email}（{current} → {seat_label(trigger)}，席位 {sent}），当前页面 {page.url}"


def run(ctx):
    email = (ctx.email or "").strip()
    if not email:
        raise ValueError(f"身份「{ctx.name}」没有邮箱")
    page = ctx.page
    cap = net_capture.attach(ctx.context, ctx.name)
    trigger = page.locator(f'[role=combobox][aria-label="Seat type for {email}"]').first
    if not (MEMBERS_URL in page.url and trigger.is_visible()) and not open_direct(ctx, cap, trigger):
        # 点击路径要从主界面（有左下角个人中心的页面）开始：直接打开没成、页面停在别处时先回主界面
        if "/admin-settings/" not in page.url and not page.locator("[data-testid=user-menu-button]").first.is_visible():
            page.goto("https://claude.ai/new", timeout=45_000, wait_until="commit")
        open_members(ctx, cap)
    trigger.wait_for(state="visible", timeout=30_000)
    human.pause(ctx, "read")
    human.close_spotlight(ctx, ctx.log)
    if trigger.get_attribute("aria-expanded") == "true":
        page.keyboard.press("Escape")        # 上次留下的下拉还开着，先收掉
        ctx.sleep(0.3, 0.5)
    current = seat_label(trigger)
    # seat=premium：反过来，把席位从无席位改回来（团队轮换里域名身份到上限、没人可换时，管理员自己顶上，见 take_seat）
    if str(ctx.param("seat") or "unassigned").strip().lower() != "unassigned":
        return take_seat(ctx, cap, trigger, email, current)
    if current.lower() == "unassigned":
        return f"{email} 的席位本来就是 Unassigned（无席位），不用改"

    cap.mark(f"点开 {email} 的席位下拉（现在是 {current}）")
    human.click(ctx, trigger)
    option = page.get_by_role("option", name=OPTION).first
    option.wait_for(state="visible", timeout=15_000)
    cap.mark(f"选 {OPTION}")
    since = cap.count
    human.click(ctx, option)
    ctx.log(f"{email} 的席位：{current} → 已选「{OPTION}」，等接口返回…")

    is_update = lambda r: (urlsplit(r["url"]).netloc == "claude.ai" and r["method"] == "PUT"
                           and "/members/" in urlsplit(r["url"]).path and "seat_tier" in (r.get("post") or ""))
    rec = cap.wait_for(ctx, is_update, timeout=40, since=since)
    if rec is None:
        raise RuntimeError(f"40 秒内没等到改席位的请求（可能弹了确认框），当前页面 {page.url}")
    ctx.log(f"  {rec['status']} PUT {urlsplit(rec['url']).path[:90]}  请求体 {(rec.get('post') or '')[:80]}")
    if rec["status"] != 200:
        raise RuntimeError(f"改席位失败：{rec['status']} {(rec.get('resp_body') or '')[:200]}")
    try:
        sent = json.loads(rec.get("post") or "{}").get("seat_tier")
    except ValueError:
        sent = None
    if sent != WANT_TIER:
        raise RuntimeError(f"发出去的席位不是 {WANT_TIER}，而是 {sent}")
    _wait(ctx, lambda: seat_label(trigger).lower() == "unassigned", 20, "页面上的席位变成 Unassigned")
    ctx.sleep(0.3, 0.5)
    return f"{email} 的席位已改成无席位（{current} → Unassigned），当前页面 {page.url}"
