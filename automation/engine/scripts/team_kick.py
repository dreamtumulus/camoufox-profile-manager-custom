"""在管理员的浏览器里把一个成员踢出团队：成员管理页（Members）那一行的「More actions」→「Remove from team」→ 确认框点「Remove」。

给「团队轮换」（team_rotate）调用的子脚本，不写 TITLE，所以不出现在面板下拉框里。
2026-12-05 和用户一起演练过一遍（管理员 susanhoward504@22xzeb.lat 踢 henry.r@22xzeb.lat，用户：「踢人走浏览器操作」）：
    成员管理页 https://claude.ai/admin-settings/members，每个成员一行（tr），行里能点的有：
        名字按钮、角色下拉（aria-label="Role for <邮箱>"）、席位下拉（"Seat type for <邮箱>"）、
        行尾只有图标的按钮 aria-label="More actions for <邮箱>"（aria-haspopup=menu）
    点「More actions」→ 弹出菜单（role=menu），两项：「Sign out everywhere」「Remove from team」
    点「Remove from team」→ 弹确认框（role=dialog），标题「Remove <姓名>」，正文里有「<姓名> (<邮箱>) will immediately lose
        access to this team.」还提示：这个人用 SSO 登录还能重新进来，除非在 IdP 那边也取消分配。按钮「Cancel」「Remove」。
        到这里还没有发任何请求。
    点「Remove」→ DELETE /api/organizations/<组织>/members/<成员的 account uuid>  → 200 {}
        随后页面自己重新要成员列表，那一行没了。
注意：被踢的人只要再用 SSO 登录就又进来了（JIT 开着）。「被踢的后面就不回来了」靠的是流程不再安排这个号登录
（team_members_join 里状态 kicked），不是 claude.ai 那边拦着。
管理员自己这一行不踢（这里直接拒绝）。成员本来就不在团队里：不算失败，照实返回。
"""

import re
from urllib.parse import urlsplit

import human
import net_capture

AUTO_OPEN = True
KEEP_OPEN = True
PARAMS = [
    {"name": "email", "label": "要踢出团队的成员邮箱", "type": "text", "default": "", "required": True},
    {"name": "org", "label": "团队的组织 ID（给了就核对请求发到的是不是这个组织）", "type": "text", "default": ""},
]

MEMBERS_PAGE = "https://claude.ai/admin-settings/members"
MENU_ITEM = "Remove from team"
CONFIRM = "Remove"
DELETE_PATH = re.compile(r"^/api/organizations/([0-9a-f-]{36})/members/([0-9a-f-]{36})$")
PAGE_WAIT = 40       # 等成员管理页把成员列出来
DELETE_WAIT = 40     # 点了确认之后等移除的请求返回


def _visible(locator) -> bool:
    try:
        return locator.is_visible()
    except Exception:
        return False


def run(ctx):
    email = str(ctx.param("email") or "").strip().lower()
    if not email or "@" not in email:
        raise ValueError("没给要踢的成员邮箱")
    if email == (ctx.email or ctx.name or "").strip().lower():
        raise RuntimeError(f"{email} 是管理员自己，不踢")
    want_org = str(ctx.param("org") or "").strip()
    page = ctx.page
    cap = net_capture.attach(ctx.context, ctx.name)
    cap.mark(f"踢出 {email}：打开成员管理页")
    since = cap.count
    if page.url.split("?")[0].rstrip("/") == MEMBERS_PAGE:
        page.reload(timeout=60_000, wait_until="commit")
    else:
        page.goto(MEMBERS_PAGE, timeout=60_000, wait_until="commit")

    more = page.locator(f'[aria-label="More actions for {email}"]').first
    is_counts = lambda r: (urlsplit(r["url"]).netloc == "claude.ai" and r["method"] == "GET" and r["status"] == 200
                           and urlsplit(r["url"]).path.endswith("/members/counts"))
    waited, listed_at = 0.0, None
    while not _visible(more):
        if "/login" in urlsplit(page.url).path:
            raise RuntimeError("管理员的登录已经失效（打开成员管理页被带到了登录页），踢不了")
        if listed_at is None and cap.find(is_counts, since) is not None:
            listed_at = waited
        if listed_at is not None and waited - listed_at > 8:
            # 页面的成员数据早就回来了，表格里还是没有这个人：不在团队里（用搜索框再确认一次）
            box = page.get_by_role("searchbox").first
            if _visible(box):
                human.type(ctx, box, email)
                ctx.sleep(2.0, 2.5)
                if _visible(more):
                    break
            return f"{email} 本来就不在团队里（成员管理页上没有这个人），没有踢"
        if waited > PAGE_WAIT:
            raise RuntimeError(f"{PAGE_WAIT} 秒了成员管理页还没把成员列出来，当前 {page.url.split('?')[0]}")
        ctx.sleep(0.4, 0.5)
        waited += 0.45

    human.pause(ctx, "read")
    cap.mark(f"点 {email} 那一行的 More actions")
    human.click(ctx, more)
    item = page.get_by_role("menuitem", name=MENU_ITEM, exact=True).first
    item.wait_for(state="visible", timeout=15_000)
    human.click(ctx, item)
    dialog = page.locator("[role=dialog], [role=alertdialog]").first
    dialog.wait_for(state="visible", timeout=15_000)
    text = " ".join((dialog.inner_text() or "").split())
    if email not in text.lower():
        # 确认框里写的不是这个人：不点确认，把框关掉
        page.keyboard.press("Escape")
        raise RuntimeError(f"确认框里没有 {email}，没有点确认：{text[:160]!r}")
    human.pause(ctx, "read")
    confirm = dialog.get_by_role("button", name=CONFIRM, exact=True).first
    confirm.wait_for(state="visible", timeout=10_000)
    cap.mark(f"确认移除 {email}")
    since = cap.count
    human.click(ctx, confirm)
    ctx.log(f"已点确认框里的「{CONFIRM}」，等移除的请求返回…")

    is_delete = lambda r: (urlsplit(r["url"]).netloc == "claude.ai" and r["method"] == "DELETE"
                           and DELETE_PATH.match(urlsplit(r["url"]).path))
    rec = cap.wait_for(ctx, is_delete, timeout=DELETE_WAIT, since=since)
    if rec is None:
        raise RuntimeError(f"点了「{CONFIRM}」{DELETE_WAIT} 秒没等到移除成员的请求，当前 {page.url.split('?')[0]}")
    org = DELETE_PATH.match(urlsplit(rec["url"]).path).group(1)
    ctx.log(f"  {rec['status']} DELETE /api/organizations/{org[:8]}…/members/…")
    if rec["status"] != 200:
        raise RuntimeError(f"移除成员失败：{rec['status']} {(rec.get('resp_body') or '')[:200]}")
    if want_org and org != want_org:
        raise RuntimeError(f"移除的请求发到了别的组织（{org[:8]}…，要的是 {want_org[:8]}…）")
    # 页面会自己重新要成员列表：等那一行消失
    for _ in range(40):
        if not _visible(more):
            break
        ctx.sleep(0.4, 0.5)
    gone = not _visible(more)
    return f"已把 {email} 踢出团队（移除请求 200" + ("，成员管理页上已经没有这一行" if gone else "，但页面上那一行还在") + f"）；组织 {org}"
