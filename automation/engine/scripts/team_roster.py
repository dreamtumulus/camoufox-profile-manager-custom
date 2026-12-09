"""在管理员的浏览器里看团队现在有谁、席位占了几个：打开成员管理页（Members），从页面自己发的数据包里读。

给「成员SSO登录进团队」/「开team车」调用的子脚本，不写 TITLE，所以不出现在面板下拉框里。
为什么在浏览器里做（2026-12-05 用户定：「用方式A」）：原来是不开浏览器、拿管理员的登录态直接请求接口（claude_direct），
那种请求的 TLS 指纹、请求头都不是这个号的浏览器发的，又是付了款的管理员号，不稳妥。这里只是打开一个管理员平时就会看的页面。
管理员的窗口开着就直接在它上面做、做完留着；没开才打开（AUTO_OPEN），关不关由调用方定（team_members_join.live_members）。

成员管理页 https://claude.ai/admin-settings/members 打开时自己会发（12-05 susanhoward504@22xzeb.lat 的数据包）：
    GET /api/organizations/<组织>/members/counts                  {"total": 2, "by_seat_tier": {"team_tier_1": 1, "unassigned": 1}, "pending_invites_total": 0}
    GET /api/organizations/<组织>/members_limit                   {"seat_tier_quantities": {"team_standard": 0, "team_tier_1": 2}, "tiers_with_unlimited_seats": []}
    GET /api/organizations/<组织>/members/assignable_seat_tiers   {"assignable_seat_tiers": ["unassigned", "team_tier_1"], "default_new_member_tier": …}
    GET /api/organizations/<组织>/members_v2?offset=0&limit=…&types[]=member…   {"data": [{"type": "member", "member": {"account":
                                                                  {"email_address": …}, "role": "primary_owner" / "user", "seat_tier": …}}]}
    成员列表这一条页面有时是分几次、按角色筛着要的（见过 limit=100 一次要全，也见过 owner 一条、user 只要 1 个）。
    所以：把这次打开页面期间所有 members_v2 的返回合起来；合起来的人数比 counts.total 少，才在这个页面里补一次请求
    （浏览器自己发的 fetch，同源、同一个指纹，claude_web.team_members），日志里会写明。
结果按面板席位快照的格式存进管理员身份目录的 team_seats.json（identity_store.save_team_seats，面板「套餐」列也读它），
调用方从那里读。
"""

import json
import time
from urllib.parse import urlsplit

import claude_web
import net_capture
from identity_store import save_team_seats

AUTO_OPEN = True
KEEP_OPEN = True      # 打开的窗口这里不关：本来开着的要留着，自己打开的由调用方关
PARAMS = [
    {"name": "org", "label": "团队的组织 ID（留空 = 用页面请求里的那个）", "type": "text", "default": ""},
]

MEMBERS_PAGE = "https://claude.ai/admin-settings/members"
WAIT = 40          # 等页面把人数和席位数要回来
SETTLE = 2.5       # 人数回来后再等一会儿，让成员列表的请求也回来


def _json(rec) -> dict:
    try:
        data = json.loads(rec.get("resp_body") or "{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def _org_path(rec) -> tuple:
    """claude.ai 的 /api/organizations/<组织>/<其余> → (组织, 其余)；不是返回 ('', '')"""
    parts = urlsplit(rec["url"])
    if parts.netloc != "claude.ai" or rec.get("method") != "GET" or rec.get("status") != 200:
        return "", ""
    bits = parts.path.split("/")
    if len(bits) < 5 or bits[1:3] != ["api", "organizations"]:
        return "", ""
    return bits[3], "/".join(bits[4:])


def run(ctx):
    want_org = str(ctx.param("org") or "").strip()
    page = ctx.page
    cap = net_capture.attach(ctx.context, ctx.name)
    cap.mark("打开成员管理页，核对团队成员")
    since = cap.count
    if page.url.split("?")[0].rstrip("/") == MEMBERS_PAGE:
        page.reload(timeout=60_000, wait_until="commit")
    else:
        page.goto(MEMBERS_PAGE, timeout=60_000, wait_until="commit")

    def latest(tail: str) -> dict:
        hit = None
        for i, rec in enumerate(cap.records, cap.count - len(cap.records)):
            if i < since or "url" not in rec:
                continue
            org, rest = _org_path(rec)
            if rest == tail and (not want_org or org == want_org):
                hit = rec
        return hit

    deadline, got_at = time.monotonic() + WAIT, None
    while True:
        cap.flush()
        if "/login" in urlsplit(page.url).path:
            raise RuntimeError("管理员的登录已经失效（打开成员管理页被带到了登录页），核对不了团队成员")
        counts, limit = latest("members/counts"), latest("members_limit")
        if counts and limit:
            got_at = got_at or time.monotonic()
            if time.monotonic() - got_at >= SETTLE:
                break
        if time.monotonic() > deadline:
            raise RuntimeError(f"{WAIT} 秒了成员管理页还没把人数和席位数要回来（不是这个团队的管理员？），当前 {page.url.split('?')[0]}")
        ctx.sleep(0.4, 0.5)
    org = want_org or _org_path(counts)[0]
    counts_data, limit_data = _json(counts), _json(limit)
    tiers_data = _json(latest("members/assignable_seat_tiers") or {})

    # 页面自己要回来的成员列表：这次打开期间的都合起来
    members = {}
    for i, rec in enumerate(cap.records, cap.count - len(cap.records)):
        if i < since or "url" not in rec:
            continue
        rec_org, rest = _org_path(rec)
        if rec_org != org or rest != "members_v2":
            continue
        for row in _json(rec).get("data") or []:
            member = row.get("member") if row.get("type") == "member" else None
            email = (((member or {}).get("account") or {}).get("email_address") or "").lower()
            if email:
                members[email] = {"tier": member.get("seat_tier"), "role": member.get("role")}
    total = counts_data.get("total")
    how = "页面自己的请求"
    if isinstance(total, int) and len(members) < total:
        # 页面没把所有人都列出来（它按角色分着要、只要了前几个）：在这个页面里补要一次完整的
        ctx.log(f"页面自己只列出了 {len(members)}/{total} 个成员，在页面里补要一次完整的成员列表")
        full = claude_web.team_members(claude_web.browser_get(page, claude_web.client_headers(page)), org)
        members = {email: {"tier": m.get("seat_tier"), "role": m.get("role")} for email, m in full.items()}
        how = "页面里补要的列表"

    quantities = limit_data.get("seat_tier_quantities") or {}
    snap = {
        "updated": time.time(),
        "org": org,
        "tiers": tiers_data.get("assignable_seat_tiers") or (["unassigned"] + list(quantities)),
        "default_tier": tiers_data.get("default_new_member_tier"),
        "quantities": quantities,
        "unlimited": limit_data.get("tiers_with_unlimited_seats") or [],
        "members_limit": limit_data.get("members_limit"),
        "counts": counts_data.get("by_seat_tier") or {},
        "total": total,
        "pending": counts_data.get("pending_invites_total") or 0,
        "members": members,
    }
    save_team_seats(ctx.name, snap)
    free, text = claude_web.free_seats(snap)
    return (f"团队里现在 {total} 人（含管理员），成员名单 {len(members)} 个（{how}）；席位 {text or '查不出'}，"
            f"空着 {'不限' if free is None else free} 个；组织 {org}")
