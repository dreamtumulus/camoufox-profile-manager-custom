"""母号付款之前的入口：打开 claude.ai，认出这个号现在是什么状态，再查它名下有没有团队组织。

给「分队执行」的母号付款段（team_stage.stage_pay）调用的子脚本，不写 TITLE，所以不出现在面板下拉框里。
浏览器没开会先打开（AUTO_OPEN），窗口留着给后面的步骤接着用。

为什么要有这一步（2026-12-09）：付款段可以从任何状态开始——刚用接口登录、浏览器还没打开过页面的母号，
以前做过引导的老号，已经订阅过的母号。后面的步骤（同意条款 → With my team → Team → 团队名 → 付款页）
都要求页面已经在对应的那一屏，所以先把页面带到 claude.ai、等它自己跳到该去的地方：
    /onboarding            新号，还没同意条款          → 后面从「同意条款建账号」做起
    /new 之类的主界面       已经做完引导的号            → 「同意条款」那一步会直接打开建 Team 的页面
    /create/team/…         上次建队做到一半            → 后面的步骤看到地址会跳过已经做过的
    /login、/magic-link    没登录（登录态失效）         → 报错（带 LOGIN_MARK），调用方重新登录一次再来
    /restricted            号被封                      → 报错（带「账号被封禁」）

最要紧的是查名下组织（/api/organizations，在页面里发、只读）：已经有团队组织（capabilities 含 raven）的号
**不能再走一遍建队付款**——那样会在同一个号上再订阅一队、再扣一次钱。查到就在结果里写上 TEAM_MARK 和组织 ID，
调用方看到它就跳过付款。组织查不出来（接口不通、返回的不是列表）时报错停下，不猜。
"""

import json
import time

import cf_guard
import net_capture

AUTO_OPEN = True
KEEP_OPEN = True

HOME = "https://claude.ai/"
TEAM_MARK = "已经是 Team"            # 结果里带这几个字 = 名下已有团队组织，后面紧跟「组织 <uuid>」
FRESH_MARK = "还没有 Team"
BANNED_MARK = "账号被封禁"           # 同 login_open_link.BANNED_MARK（domain_fill.is_banned 认它）
LOGIN_MARK = "母号没有登录"          # 报错里带这几个字 = 登录态没了，调用方重新登录一次再来
LOGGED_OUT = ("/login", "/magic-link", "/logout")
SETTLE_TIMEOUT = 120                # 等页面跳到该去的地方最多多久（含过 Cloudflare 验证的时间）
STABLE_SECONDS = 2.5                # 地址连着这么久没变才算跳完了
ORGS_TRIES = 3


def where(url: str) -> str:
    """按地址认页面：out（没登录）/ banned / onboarding / team_create / app / ''（还没跳完或不在 claude.ai）"""
    if "claude.ai" not in url:
        return ""
    path = "/" + url.split("claude.ai", 1)[1].lstrip("/").split("?")[0].split("#")[0]
    if "/restricted" in path:
        return "banned"
    if any(path.startswith(part) for part in LOGGED_OUT):
        return "out"
    if path.startswith("/onboarding"):
        return "onboarding"
    if path.startswith("/create/team/"):
        return "team_create"
    if path in ("/", ""):
        return ""                   # 根地址只是中转：登录了跳 /new 或 /onboarding，没登录跳 /login
    return "app"


def read_orgs(ctx):
    """名下的组织列表；读不出来抛 RuntimeError（不猜，免得重复付款）"""
    last = ""
    for attempt in range(1, ORGS_TRIES + 1):
        try:
            res = ctx.page.evaluate("""async () => {
                const ctrl = new AbortController();
                const timer = setTimeout(() => ctrl.abort(), 30000);
                try {
                    const r = await fetch('/api/organizations', {credentials: 'include', signal: ctrl.signal});
                    const text = await r.text();
                    clearTimeout(timer);
                    return {status: r.status, text};
                } catch (e) { clearTimeout(timer); return {status: 0, text: '' + e}; }
            }""")
        except Exception as e:      # 页面正在跳转，执行环境被换掉了
            res = {"status": 0, "text": str(e).splitlines()[0]}
        if res.get("status") == 200:
            try:
                orgs = json.loads(res.get("text") or "")
            except ValueError:
                orgs = None
            if isinstance(orgs, list):
                return [o for o in orgs if isinstance(o, dict)]
            last = f"返回的不是组织列表：{(res.get('text') or '')[:120]}"
        elif res.get("status") in (401, 403) and (res.get("text") or "").lstrip().startswith("{"):
            # 接口自己回的 401 / 403（JSON）= 登录态不认了；Cloudflare 拦的 403 是一页 HTML，走下面重试
            raise RuntimeError(f"{LOGIN_MARK}（查名下组织返回 {res['status']} {(res.get('text') or '')[:120]}）：先做登录这一段")
        else:
            last = f"{res.get('status')} {(res.get('text') or '')[:120]}"
        ctx.log(f"查名下组织没成（{last}），第 {attempt}/{ORGS_TRIES} 次")
        ctx.sleep(2.0, 3.0)
    raise RuntimeError(f"查不出这个号名下的组织（{last}）；不知道它是不是已经有团队，为了不重复付款先停下")


def run(ctx):
    cap = net_capture.attach(ctx.context, ctx.name)
    cap.mark("母号付款前：打开 claude.ai，认状态")
    page = ctx.page

    def go() -> bool:
        try:
            page.goto(HOME, timeout=45_000, wait_until="commit")
            return True
        except Exception as e:
            ctx.log(f"claude.ai 没打开（{type(e).__name__}: {str(e).splitlines()[0][:80]}）")
            return False

    # 不管页面现在在哪都重新打开一次根地址：浏览器刚启动时恢复出来的那一页可能没加载成功（地址对、内容是错误页），
    # 做到一半的建队页面也从头来（后面的步骤看地址，已经做过的会跳过）
    if not go():
        ctx.sleep(1.5, 2.5)
        if not go():
            raise RuntimeError(f"连着两次都没打开 {HOME}（代理没回应？），当前 {page.url}")

    seen = {"url": "", "since": time.monotonic()}

    def settled() -> bool:
        url = page.url
        if url != seen["url"]:
            seen.update(url=url, since=time.monotonic())
            return False
        if not where(url) or cf_guard.challenge_title(page):
            return False
        return time.monotonic() - seen["since"] >= STABLE_SECONDS

    # 等它跳完；等的时候 Cloudflare 要人点验证框就去点，一直不过就重新打开一次（cf_guard，和 open_url 一样）
    if not cf_guard.wait_until(ctx, settled, timeout=SETTLE_TIMEOUT, reload=go):
        raise RuntimeError(f"{SETTLE_TIMEOUT} 秒了页面还没跳到该去的地方"
                           + ("（一直被 Cloudflare 拦着）" if cf_guard.challenge_title(page) else "")
                           + f"，当前 {page.url} 标题「{page.title()}」")
    state, url = where(page.url), page.url.split("?")[0]
    if state == "banned":
        raise RuntimeError(f"{BANNED_MARK}：登录后被带到 {url}")
    if state == "out":
        raise RuntimeError(f"{LOGIN_MARK}（页面在 {url}）：先做登录这一段")

    orgs = read_orgs(ctx)
    brief = "、".join(f"{o.get('name') or '?'}{o.get('capabilities') or []}" for o in orgs) or "一个也没有"
    teams = [o for o in orgs if "raven" in (o.get("capabilities") or [])]
    ctx.log(f"名下组织 {len(orgs)} 个：{brief}")
    if teams:
        org = teams[0]
        return (f"{TEAM_MARK}：组织 {org.get('uuid')}（{org.get('name') or '?'}），不用再建队、不用付款；"
                f"当前页面 {url}")
    kind = {"onboarding": "引导页（新号）", "team_create": "建 Team 的页面", "app": "主界面（已经做完引导）"}[state]
    return f"{FRESH_MARK}（名下组织：{brief}）；页面在{kind} {url}"
