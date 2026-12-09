"""OAuth 授权的「点界面」做法：在已登录的浏览器里打开授权链接、点「Authorize」，和人手动授权一样。

2026-11-30 用户定的：「直接url打开点击操作 出图片再走打码」。上架（scripts/team_onboard.py）用它；
走不通（弹了 hCaptcha 选图题、同意页不是预期的样子）就抛 Fallback，由调用方（platforms.base.Platform.authorize）
改走 claude_web.oauth_authorize：打码平台出码 + 页面里直接发授权请求（0.1 元/次）。同一条授权链接两条路都能用
（没点成的时候 state / code_challenge 还没用掉）。

页面上实际发生的事（2026-11-30，用户在成员浏览器里手动授权了 34 次，都记在 logs/capture_<身份>.jsonl 里）：
    打开 claude.com/cai/oauth/authorize?…                307 → claude.ai/oauth/authorize?…
    页面自己查   GET  /v1/oauth/{组织}/authorize?client_id=…&scope=…   里面 session_stale_for_elevated_grant=true = 会话太旧
    点 Authorize 页面先出 hCaptcha 码（sitekey 91e2a8d8-…，平时静默通过），然后
                 POST /v1/oauth/{组织}/authorize   → 200 {"redirect_uri": "https://platform.claude.com/oauth/code/callback?code=…&state=…"}
    页面跳到     platform.claude.com/oauth/code/callback?code=…&state=…（显示授权码的那一页）
    34 次里 18 次弹了选图题（数据包里多出 hcaptcha 的 checkcaptcha，是人手解的）；没弹的从打开页面到授权请求 5~8 秒。
    要授权给哪个组织由页面自己定（那 34 次都是刚加入的团队），从页面查询请求的地址里读得到，点之前先核对。

同意页的按钮（当天前端脚本 c8a3f7551-*.js 里的文案，构建 d56131eb87）：主按钮「Authorize」（点了之后变成「Authorizing…」），
旁边是「Decline」（不能点）。Claude Code 有时是分步的界面：前几步的主按钮是「Continue」，最后一步才是「Authorize」。
窗口太小时页面不给点（「Authorize isn’t available in a window this small」）。别的界面（选组织、要重新登录、要升级套餐）
都不处理，交回去走打码那条路或者报错。
"""

import json
import re
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import captcha_guard
import cf_guard
import claude_web
import human
import net_capture

APPROVE = "Authorize"
STEP = "Continue"            # 分步界面里「下一步」的按钮
MAX_STEPS = 4
API = re.compile(r"^/v1/oauth/([0-9a-f-]{36})/authorize$")
CALLBACK = "/oauth/code/callback"

OPEN_WAIT = 60      # 打开授权链接到同意页出来（含过 Cloudflare）。几段等待加上改走打码，要压在流程一步 300 秒的限制里
BUTTON_WAIT = 40    # 同意页出来到「Authorize」能点
POST_WAIT = 60      # 点了之后等授权请求返回（不弹题的话几秒）
RECLICK_AFTER = 20  # 点了这么久没有任何动静就补点一次
STALE_KEY = "session_stale_for_elevated_grant"


class Fallback(RuntimeError):
    """点界面这条路走不通，但换成「打码平台出码 + 直接发授权请求」还能做"""


def _body(rec) -> dict:
    try:
        data = json.loads(rec.get("resp_body") or "{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def _api_org(rec) -> str:
    """这条记录是不是 claude.ai 的授权接口；是就返回地址里的组织 ID，不是返回 ''"""
    parts = urlsplit(rec["url"])
    found = API.match(parts.path) if parts.netloc == "claude.ai" else None
    return found.group(1) if found else ""


def _code_state(url: str) -> tuple:
    """从回调地址（…/oauth/code/callback?code=…&state=…）里取 (code, state)；没有返回 ('', '')"""
    query = parse_qs(urlsplit(url or "").query)
    return (query.get("code") or [""])[0], (query.get("state") or [""])[0]


def _buttons(page) -> str:
    """页面上现在看得见的按钮（文字），写进日志，同意页不是预期的样子时好知道它长什么样"""
    try:
        names = page.evaluate("""() => [...document.querySelectorAll('button, [role=button]')]
            .filter(b => { const r = b.getBoundingClientRect(); return r.width > 4 && r.height > 4; })
            .map(b => (b.innerText || b.getAttribute('aria-label') || '').trim().replace(/\\s+/g, ' ').slice(0, 30))
            .filter(Boolean).slice(0, 12)""")
        return "、".join(f"「{n}」" for n in names) or "没有按钮"
    except Exception:
        return "读不了"


def _visible(locator) -> bool:
    try:
        return locator.is_visible()
    except Exception:
        return False


class NoToken(Fallback):
    """授权请求被说没带验证码（hCaptcha 没出码）。刷新过一次还这样才真的交回去走打码"""


SSO_LOGIN_WAIT = 20     # 就地 SSO 登录完，等这么久看是不是直接回到了同意页；没回到就重新打开授权链接
NO_SEAT_MARK = "进了团队但没分到席位"


def sso_login_here(ctx) -> str:
    """授权链接把页面带到了登录页、调用方允许就地登录（ctx.sso_login；SSO 成员「先拿授权链接再登录」那条路，
    12-05 用户：「我们先获取授权链接在成员窗口打开 然后会跳登录 然后SSO登陆后直接到授权页面了 这样路径最优」）：
    填邮箱（login_email）→ SSO 登录（login_sso：按登录结果确认已经在团队里、读出席位，写进账号配置）。
    登录的各种失败（被封、没进团队、弹选图题…）原样抛出去，调用方按原来的规矩处理；进了团队但没分到席位抛 NO_SEAT_MARK，不往下授权"""
    import sys
    from pathlib import Path

    here = str(Path(__file__).resolve().parent / "scripts")
    if here not in sys.path:
        sys.path.insert(0, here)
    import login_email
    import login_sso
    from identity_store import load_account

    login_email.run(ctx)
    said = login_sso.run(ctx)
    ctx.log(f"就地 SSO 登录：{said}")
    seat = str(load_account(ctx.name).get("team_seat") or "").strip().lower()
    if seat in ("", "null", "none", "unassigned"):
        raise RuntimeError(f"SSO 登录成功，但{NO_SEAT_MARK}（席位已经分完了），不往下授权")
    return said


def authorize(ctx, url: str, org: str = "") -> str:
    """打开授权链接点「Authorize」，返回 code#state。hCaptcha 没出码（接口回 missing_client_attestation，页面提示
    不能验证浏览器）时把同意页重新打开、再点一次，只重来一次（12-01 用户定：「hCaptcha 遇到没出码的情况 刷新一次页面」）；
    还不行才交回去走打码"""
    try:
        return _authorize_once(ctx, url, org)
    except NoToken as e:
        ctx.log(f"{e}：重新打开同意页再点一次")
        ctx.sleep(1.5, 2.5)
        return _authorize_once(ctx, url, org)


def _authorize_once(ctx, url: str, org: str = "") -> str:
    """打开授权链接、点「Authorize」，返回 code#state。org 给了就核对页面要授权的是不是这个组织。
    弹选图题 / 同意页不对 / 点了没动静 → Fallback；会话太旧 → claude_web.SessionStale；接口明确拒绝 → RuntimeError"""
    url = (url or "").strip()
    if "oauth/authorize" not in url or "client_id=" not in url:
        raise RuntimeError("授权链接不对：要 claude.com/cai/oauth/authorize?client_id=…&code_challenge=…&state=… 这种")
    want_state = (parse_qs(urlsplit(url).query).get("state") or [""])[0]
    page = ctx.page
    login_here = bool(getattr(ctx, "sso_login", False))       # 允许被带到登录页时就地 SSO 登录（见 sso_login_here）
    if "sessionKey" not in claude_web.cookie_names(page) and not login_here:
        raise RuntimeError("这个浏览器没登录 claude.ai（没有 sessionKey），先登录")
    cap = net_capture.attach(ctx.context, ctx.name)
    cap.mark("打开授权链接（点界面授权）")
    start = cap.count

    def go():
        page.goto(url, timeout=45_000, wait_until="commit")

    try:
        go()
    except Exception as e:
        raise Fallback(f"授权链接没打开（{type(e).__name__}）") from None
    approve = page.get_by_role("button", name=APPROVE, exact=True).first
    step = page.get_by_role("button", name=STEP, exact=True).first
    on_login = lambda: urlsplit(page.url).path.startswith("/login")

    # 1) 等同意页出来；被 Cloudflare 挡着、要点验证框的话 cf_guard 会去点
    if not cf_guard.wait_until(ctx, lambda: on_login() or _visible(approve) or _visible(step), timeout=OPEN_WAIT, reload=go):
        raise Fallback(f"{OPEN_WAIT} 秒了同意页上没有「{APPROVE}」，地址 {page.url.split('?')[0]}，按钮：{_buttons(page)}")
    if on_login():
        if not login_here:
            raise RuntimeError("打开授权链接被带到了登录页：这个浏览器的登录已经失效，先重新登录")
        ctx.log("授权链接把页面带到了登录页：就地用 SSO 登录（登录完应该直接回到同意页）")
        sso_login_here(ctx)
        ctx.sso_login = False            # 登过了：这一步后面重开同意页、下一个平台都不用再登录
        start = cap.count
        ready = lambda: _visible(approve) or _visible(step)
        if cf_guard.wait_until(ctx, ready, timeout=SSO_LOGIN_WAIT, reload=None):
            ctx.log("SSO 登录完直接回到了同意页")
        else:
            ctx.log(f"SSO 登录完没回到同意页（现在在 {page.url.split('?')[0]}），重新打开授权链接")
            start = cap.count
            try:
                go()
            except Exception as e:
                raise Fallback(f"登录完重新打开授权链接没打开（{type(e).__name__}）") from None
            if not cf_guard.wait_until(ctx, ready, timeout=OPEN_WAIT, reload=go):
                raise Fallback(f"登录完 {OPEN_WAIT} 秒同意页上还没有「{APPROVE}」，地址 {page.url.split('?')[0]}，按钮：{_buttons(page)}")

    # 2) 页面自己查过一次：会话是不是太旧、要授权给哪个组织
    asked = cap.wait_for(ctx, lambda r: _api_org(r) and r["method"] == "GET" and "scope=" in r["url"], timeout=8, since=start) \
        or cap.find(lambda r: _api_org(r) and r["method"] == "GET", start)
    if asked is not None:
        if _body(asked).get(STALE_KEY) is True:
            raise claude_web.SessionStale(f"同意页的查询返回 {STALE_KEY}=true")
        page_org = _api_org(asked)
        if org and page_org != org:
            raise Fallback(f"同意页要授权的组织是 {page_org[:8]}…，不是刚加入的团队 {org[:8]}…")
        ctx.log(f"同意页已打开，要授权的组织 {page_org[:8]}…" + ("（就是刚加入的团队）" if org else ""))
    else:
        ctx.log("同意页已打开（没抓到页面的查询请求，组织等授权请求发出去再核对）")

    # 3) 分步界面先点「Continue」到最后一步，等「Authorize」能点
    deadline, steps = time.monotonic() + BUTTON_WAIT, 0
    while True:
        if _visible(approve):
            if approve.is_enabled():
                break
        elif _visible(step) and step.is_enabled() and steps < MAX_STEPS:
            steps += 1
            human.pause(ctx, "read")
            human.click(ctx, step)
            ctx.log(f"同意页是分步的，点了「{STEP}」（第 {steps} 步）")
            ctx.sleep(0.5, 0.9)
            continue
        if time.monotonic() > deadline:
            raise Fallback(f"{BUTTON_WAIT} 秒了「{APPROVE}」还点不了（窗口太小、或者页面要先选别的），按钮：{_buttons(page)}")
        ctx.sleep(0.3, 0.4)

    # 4) 点「Authorize」，等授权请求返回；等的时候看有没有弹选图题
    human.pause(ctx, "read")
    cap.mark(f"点 {APPROVE}")
    clicked = cap.count
    human.click(ctx, approve)
    ctx.log(f"已点「{APPROVE}」，等授权请求返回…")
    started, reclicked, challenge_seen = time.monotonic(), False, 0
    is_post = lambda r: _api_org(r) and r["method"] == "POST"
    rec = None
    while rec is None:
        rec = cap.find(is_post, clicked)
        if rec is not None:
            break
        if CALLBACK in page.url:                       # 已经跳到显示授权码的那一页了（授权请求那条没记到也不要紧）
            break
        # 连着两眼都弹着才算（题框刚画出来的一瞬间不算）
        challenge_seen = challenge_seen + 1 if captcha_guard.image_challenge(page) else 0
        if challenge_seen >= 2:
            captcha_guard._keep_screenshot(page)
            raise Fallback(f"点「{APPROVE}」后{captcha_guard.MARK}（{captcha_guard.state(page, ctx.context)}）")
        waited = time.monotonic() - started
        if waited > POST_WAIT:
            raise Fallback(f"点了「{APPROVE}」{POST_WAIT} 秒没等到授权请求，按钮：{_buttons(page)}")
        if not reclicked and waited > RECLICK_AFTER and _visible(approve) and approve.is_enabled():
            reclicked = True
            ctx.log(f"{RECLICK_AFTER} 秒了没有动静，「{APPROVE}」还在，补点一次")
            human.click(ctx, approve)
        ctx.sleep(0.3, 0.4)

    code = state = ""
    if rec is not None:
        text = rec.get("resp_body") or ""
        if rec["status"] != 200:
            ctx.log(f"授权请求返回 {rec['status']}：{text[:200]}")
            if "session_stale_relogin" in text:
                raise claude_web.SessionStale(f"授权接口返回 {rec['status']}")
            if "missing_client_attestation" in text:
                raise NoToken("授权请求被说没带验证码（missing_client_attestation）")
            raise RuntimeError(f"授权接口返回 {rec['status']}：{text[:200]}")
        used = _api_org(rec)
        if org and used != org:
            raise RuntimeError(f"授权到了别的组织（{used[:8]}…，要的是 {org[:8]}…），这个授权码不交给平台")
        code, state = _code_state(_body(rec).get("redirect_uri"))
    if not code:
        # 授权请求的返回内容没读到（页面紧跟着就跳走了）：从跳过去的地址里取
        for _ in range(40):
            code, state = _code_state(page.url if CALLBACK in page.url else "")
            if code:
                break
            ctx.sleep(0.25, 0.3)
    if not code:
        raise RuntimeError(f"授权请求成功了，但没取到授权码，当前地址 {page.url.split('?')[0]}")
    if want_state and state and state != want_state:
        ctx.log(f"⚠ state 和链接里的不一致（链接 {want_state[:8]}… 回来 {state[:8]}…）")
    ctx.log(f"✓ 点界面授权成功（{time.monotonic() - started:.0f}s，没花打码费），拿到 code：{code[:6]}…{code[-4:]}")
    return f"{code}#{state}" if state else code


def leave_consent_page(ctx, url: str, code_state: str) -> None:
    """走了打码那条路之后，窗口还停在同意页上（可能还弹着选图题）：跳到显示授权码的那一页，
    和点界面授权成功后停的地方一样，窗口留着的时候不会让人以为没授权。跳不过去就算了"""
    code, _, state = (code_state or "").partition("#")
    redirect = (parse_qs(urlsplit(url or "").query).get("redirect_uri") or [""])[0]
    if not code or not redirect.startswith("https://"):
        return
    query = urlencode([("code", code)] + ([("state", state)] if state else []))
    try:
        ctx.page.goto(f"{redirect}?{query}", timeout=30_000, wait_until="commit")
    except Exception:
        pass
