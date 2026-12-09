"""建好 Team 后的「What's your role at …?」这一屏：随机选一个职业，点「Continue」。

给域名流程调用的子脚本，不写 TITLE，所以不出现在面板下拉框里。接在 team_invite 后面（页面在 /onboarding/role）。
每次随机选（2026-11-30 用户定的）：页面上现有的职业按钮里随机挑一个，不选「Add your own」（那个要自己打字）。
选项是从页面上现读的，页面以后增减职业不用改脚本。

选职业之前可能多一屏「Choose seat types for your team」（2026-12-04 第一次遇到：只订了标准席位的队伍，
emartin@igs1yyhw.bond，2 个标准席位；地址还是 /create/team/invites?for=<组织>）：两个单选
「Keep Standard for all」（默认选中）/「Give some people Premium」，下面一个「Continue」。
订的是什么就保持什么：不改选项（选 Premium 是加钱升级席位），直接点「Continue」，然后才到选职业这一屏。
"""

import random
from urllib.parse import urlsplit

import human
import net_capture

AUTO_OPEN = False

URL_PART = "/onboarding/role"
CONTINUE = "Continue"
NOT_ROLES = {CONTINUE.lower(), "add your own", "back", "skip"}
SETTLE_SECONDS = 40
ARRIVE_SECONDS = 8      # 最多等这么久看页面到不到选职业这一屏
CLICK_TRIES = 3         # 点了职业页面没记上时，最多点几次
SEAT_TYPES = "Choose seat types for your team"
KEEP_STANDARD = "Keep Standard for all"


def pass_seat_types(ctx, page) -> bool:
    """页面是「Choose seat types for your team」那一屏就保持默认的「Keep Standard for all」点 Continue。做了返回 True"""
    try:
        if not page.get_by_text(SEAT_TYPES, exact=False).first.is_visible():
            return False
    except Exception:
        return False
    human.pause(ctx, "read")
    keep = page.get_by_role("radio", name=KEEP_STANDARD, exact=False).first
    try:
        if not keep.is_checked():      # 正常默认就选着它；万一不是，点回它（不选加钱的那一项）
            human.click(ctx, page.get_by_text(KEEP_STANDARD, exact=True).first)
    except Exception:
        pass
    human.click(ctx, page.get_by_role("button", name=CONTINUE, exact=True).first)
    ctx.log(f"多出一屏「{SEAT_TYPES}」：保持「{KEEP_STANDARD}」，已点「{CONTINUE}」")
    for _ in range(80):
        try:
            if not page.get_by_text(SEAT_TYPES, exact=False).first.is_visible():
                return True
        except Exception:
            return True
        ctx.sleep(0.4, 0.5)
    raise RuntimeError(f"点了「{CONTINUE}」30 多秒后页面还停在「{SEAT_TYPES}」这一屏")


def run(ctx):
    page = ctx.page
    # 已经做完引导的号以前选过职业，订阅后不会再有这一屏，页面直接回主界面：等几秒看它到不到，不到又已经在主界面就跳过
    # 地址可能先闪一下 /onboarding/role 又回到选席位类型那一屏（12-04），所以头几秒两样都看
    waited, seats_done = 0.0, False
    while waited < ARRIVE_SECONDS:
        if not seats_done and pass_seat_types(ctx, page):
            seats_done, waited = True, 0.0
            continue
        if URL_PART in page.url and waited >= 2.5:
            break
        ctx.sleep(0.4, 0.5)
        waited += 0.45
    if URL_PART not in page.url:
        if "claude.ai" in page.url and "/onboarding" not in page.url and "/create/team/" not in page.url:
            return f"没有选职业这一屏（这个号以前选过），页面已经在 {page.url.split('?')[0]}，跳过"
        raise RuntimeError(f"当前不在选职业这一屏：{page.url}")
    proceed = page.get_by_role("button", name=CONTINUE, exact=True)
    proceed.wait_for(state="visible", timeout=30_000)
    human.pause(ctx, "read")

    buttons = page.get_by_role("button")
    roles = []
    for i in range(buttons.count()):
        item = buttons.nth(i)
        try:
            label = " ".join(item.inner_text().split())
            if label and label.lower() not in NOT_ROLES and item.is_visible():
                roles.append((label, item))
        except Exception:
            pass
    if len(roles) < 2:
        raise RuntimeError(f"页面上没找到职业选项（只有 {[r[0] for r in roles]}）")
    cap = net_capture.attach(ctx.context, ctx.name)
    # 点了职业但页面没记上（按钮都还是没按下、Continue 一直是灰的）：再点一次，最多 CLICK_TRIES 次，每次重新随机挑。
    # 12-01 larry.bennett98@3ngca.motorcycles 出过：点了「Product designer」，页面上 11 个职业的 aria-pressed 全是 false，
    # 这一步干等 6 秒后报错，流程停在订阅之后（已经扣款）。多半是页面刚出来、按钮还没接上事件就点了
    label = ""
    for attempt in range(1, CLICK_TRIES + 1):
        label, choice = random.choice(roles)
        cap.mark(f"选职业 {label}")
        human.click(ctx, choice)
        ctx.log(f"随机选了职业「{label}」（共 {len(roles)} 个可选）" + (f"，第 {attempt} 次点" if attempt > 1 else ""))
        for _ in range(16):             # 选了之后 Continue 才能点
            if proceed.is_enabled():
                break
            ctx.sleep(0.2, 0.3)
        if proceed.is_enabled():
            break
        ctx.log(f"点了「{label}」但页面没记上（「{CONTINUE}」还是灰的），再点一次")
        ctx.sleep(0.8, 1.2)
    else:
        raise RuntimeError(f"点了 {CLICK_TRIES} 次职业，「{CONTINUE}」还是点不了（最后一次点的是「{label}」）")

    cap.mark(f"点 {CONTINUE}（职业）")
    since = cap.count
    human.click(ctx, proceed, before="think")
    ctx.log(f"已点「{CONTINUE}」，看后续请求…")
    waited, quiet = 0.0, 0
    while waited < SETTLE_SECONDS:
        before = cap.count
        ctx.sleep(0.25, 0.25)
        waited += 0.25
        cap.flush()
        quiet = quiet + 1 if cap.count == before else 0
        # 页面走了，并且保存职业的请求已经回来（或者连着 1 秒没有新请求）就算完。
        # 原来要等「连着 3 秒没有新请求」：下一屏加载时请求不断，这一等常常是十来秒
        answered = cap.find(lambda r: r["method"] == "PUT" and "/b2b_onboarding/role" in r["url"], since) is not None
        if URL_PART not in page.url and (answered or quiet >= 4):
            break
    start = cap.count - len(cap.records)
    writes = [r for i, r in enumerate(cap.records, start)
              if i >= since and r["method"] in ("POST", "PUT", "PATCH", "DELETE") and urlsplit(r["url"]).netloc == "claude.ai"
              and "/api/v2/rum" not in r["url"]]
    for r in writes:
        ctx.log(f"  {r['status']} {r['method']} {urlsplit(r['url']).path[:90]}  {(r.get('resp_body') or '')[:140]}")
    bad = [r for r in writes if r["status"] >= 400]
    if bad:
        raise RuntimeError(f"点「{CONTINUE}」后有请求失败：{bad[0]['status']} {bad[0]['method']} {urlsplit(bad[0]['url']).path}")
    if URL_PART in page.url:
        raise RuntimeError(f"点了「{CONTINUE}」{SETTLE_SECONDS} 秒后页面还停在选职业这一屏")
    return f"职业选了「{label}」，已点「{CONTINUE}」，当前页面 {page.url}"
