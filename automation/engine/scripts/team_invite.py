"""订阅后的「Invite members to your team」这一屏：把邀请链接保存下来，然后点「Continue without inviting」。

给域名流程调用的子脚本，不写 TITLE，所以不出现在面板下拉框里。接在 team_subscribe 后面（页面在 /create/team/invites）。

邀请链接（成员后面加入要用，2026-11-30 用户要求保存）：
    页面一打开就会自己请求 /api/organizations/<组织>/invite_link 生成一条（数据包里 {"enabled": true, "url": "https://claude.ai/join/org#…"}）。
    从数据包里取；数据包里没有（比如监听是后挂的）就在页面里再读一次这个接口。只读，不新建、不重置。
    存到管理员身份的账号配置里（面板「账号」能看到）：team_invite_link / team_org / team_invite_expires，
    域名流程再把它抄进 config/domain_flow.json 这一队的记录。
"""

import json
import re
from urllib.parse import urlsplit

import human
import net_capture
from identity_store import load_account, save_account

AUTO_OPEN = False

URL_PART = "/create/team/invites"
# 这一屏有两种版式（2026-11-30 都见过）：老的按钮叫「Continue without inviting」；新的上面多了「Share a link / Invite by email」
# 两个标签，按钮只叫「Continue」。两种都认，点哪个看页面上有哪个
BUTTONS = re.compile(r"^(Continue without inviting|Continue)$")
ORG_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
LINK_RE = re.compile(r"^https://claude\.ai/join/\S+$")
SETTLE_SECONDS = 40
ARRIVE_SECONDS = 40   #等页面从订阅后的过渡页跳到邀请成员这一屏


def _is_invite(rec) -> bool:
    return urlsplit(rec["url"]).netloc == "claude.ai" and rec["url"].split("?")[0].endswith("/invite_link") and rec["status"] == 200


def find_link(ctx, cap, org: str) -> dict:
    """邀请链接信息 {url, expires_at, …}。先看数据包（取最近一条带链接的），没有就在页面里读一次接口"""
    start = cap.count - len(cap.records)
    for rec in reversed(list(cap.records)):
        if _is_invite(rec) and org in rec["url"]:
            try:
                data = json.loads(rec.get("resp_body") or "{}")
            except ValueError:
                continue
            if data.get("enabled") and data.get("url"):
                return {**data, "_from": "数据包"}
    data = ctx.page.evaluate("""async (org) => {
        const r = await fetch(`/api/organizations/${org}/invite_link`, {credentials: 'include'});
        return r.ok ? await r.json() : {error: r.status};
    }""", org)
    if isinstance(data, dict) and data.get("enabled") and data.get("url"):
        return {**data, "_from": "页面里读接口"}
    raise RuntimeError(f"没拿到邀请链接（数据包里没有，接口返回 {str(data)[:160]}）")


def run(ctx):
    page = ctx.page
    # 订阅刚成功时页面先停在过渡页（/create/team/pending/…），过几秒才跳到邀请成员这一屏：等它跳过来
    # （11-30 第一次整条连跑：订阅那一步一结束就来检查，页面还没跳，当场判失败）
    # 过渡页有时会卡死（只有「Welcome to <团队名>」那个画面，没有任何请求；在这个窗口里再打开别的地址也超时，
    # 12-03 lisa_thompson37@pgy4iy.christmas 实测）：这里等 ARRIVE_SECONDS 秒就报错，报错里带着过渡页的地址，
    # 流程（domain_fill.do_steps）认得它，会重启浏览器、直接打开邀请成员这一屏再做这一步
    waited = 0.0
    while URL_PART not in page.url:
        if waited > ARRIVE_SECONDS:
            raise RuntimeError(f"{ARRIVE_SECONDS} 秒了页面还没到邀请成员这一屏：{page.url}")
        ctx.sleep(0.5, 0.6)
        waited += 0.55
    org = ORG_RE.search(page.url)
    if not org:
        raise RuntimeError(f"地址里没有组织 ID：{page.url}")
    org = org.group(0)
    cap = net_capture.attach(ctx.context, ctx.name)
    button = page.get_by_role("button", name=BUTTONS).first
    button.wait_for(state="visible", timeout=30_000)
    label = " ".join((button.inner_text() or "").split()) or "Continue"
    human.pause(ctx, "read")

    # 1) 保存邀请链接
    info = find_link(ctx, cap, org)
    link = str(info["url"])
    if not LINK_RE.match(link):
        raise RuntimeError(f"邀请链接的样子不对：{link[:80]}")
    account = load_account(ctx.name)
    account.update(team_org=org, team_invite_link=link, team_invite_expires=info.get("expires_at") or "")
    save_account(ctx.name, account)
    saved = load_account(ctx.name).get("team_invite_link")
    if saved != link:
        raise RuntimeError("邀请链接没存进账号配置")
    ctx.log(f"邀请链接已保存（来自{info['_from']}）：{link}（到期 {info.get('expires_at') or '?'}）")

    # 2) 点 Continue without inviting，看后续的数据包
    cap.mark(f"点 {label}")
    since = cap.count
    human.click(ctx, button, before="think")
    ctx.log(f"已点「{label}」，看后续请求…")
    waited, quiet = 0.0, 0
    while waited < SETTLE_SECONDS:
        before = cap.count
        ctx.sleep(0.25, 0.25)
        waited += 0.25
        cap.flush()
        quiet = quiet + 1 if cap.count == before else 0
        # 页面走了，并且保存「可被发现」设置的请求已经回来（或者连着 1 秒没有新请求）就算完。
        # 原来要等「连着 3 秒没有新请求」：下一屏加载时请求不断，这一等常常是十来秒
        answered = cap.find(lambda r: r["method"] == "PUT" and "/discoverability" in r["url"], since) is not None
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
        raise RuntimeError(f"点「{label}」后有请求失败：{bad[0]['status']} {bad[0]['method']} {urlsplit(bad[0]['url']).path}")
    if URL_PART in page.url:
        raise RuntimeError(f"点了「{label}」{SETTLE_SECONDS} 秒后页面还停在邀请成员这一屏")
    return f"邀请链接已保存 {link}；已点「{label}」，当前页面 {page.url}"
