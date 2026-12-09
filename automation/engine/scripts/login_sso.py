"""成员用 SSO 登录：登录页点「Continue with SSO」→ 跳到 IdP 页填邮箱点登录 → 回 claude.ai，按数据包确认登录成功、已经进了团队。

给「开team车」/「成员加入团队」调用的子脚本，不写 TITLE，所以不出现在面板下拉框里。接在 login_email（填邮箱）后面，
页面在 claude.ai/login、邮箱已经填好。团队配了 SSO、开了 JIT 时成员就这样进团队，不用 magic link，也不用邀请链接
（2026-12-04 用户定：「设置SSO就不需要邀请链接了」；12-05：「把成员sso接上」）。

数据包（12-05 00:34 margaret.coleman@22xzeb.lat，团队已配 SSO、JIT 开着；12-04 16:40 justin_martinez@yyn959hk.site 也走过一遍）：
    填完邮箱        GET  /api/auth/login_methods?email=…          → {"methods": ["sso", "google", "magic_link"]}
                    有 sso 时主按钮从「Continue with email」变成「Continue with SSO」
    点 Continue with SSO
                    POST /api/auth/send_magic_link  请求里 login_intent = "sso"（也带一个 hCaptcha 码，所以这一步也可能弹选图题）
                                                    → {"sent": false, "sso_url": "https://api.workos.com/sso/authorize?…"}
    同一个标签页跳走  api.workos.com → sso.claude.com → auth.<域名>/login?next=…   （IdP 的登录页）
    IdP 页填邮箱点登录（IdP 那边是白名单，输入邮箱自动登录，不要密码）
                    POST auth.<域名>/api/sso-email-login            → {"ok": true, "redirect": …}
                    → sso.claude.com/sso/saml/acs/… → claude.ai/sso-callback?code=…&state=…
    回到 claude.ai  POST /api/enterprise_auth/sso_callback  发两次：第一次只回 attestation_resume，第二次才是结果
                    → {"success": true, "account_banned": false, "account": {"memberships": [{"organization": {"uuid": "<团队>",
                       "capabilities": ["chat", "raven"]}, "role": "user", "seat_tier": "team_tier_1"}]}}
                    JIT 开着：这一下就已经在团队里、席位也分好了（membership 的 created_at 就是这一刻）。
                    团队席位已经占满时（12-04 16:44 justin_martinez 那次：JIT 开着，2 个席位都有人了）：登录照样成功，
                    但 memberships 里只有个人组织，连「无席位」的成员都不是，团队人数也没变。JIT 没开应该也是这个样子。
                    这种按失败报出来，报错里带 NO_TEAM_MARK，流程看到就不再让后面的成员登录（再登也进不去）。
    随后页面到 /onboarding（推荐装桌面应用 / 同意条款那一屏）。到这里成员的准备工作就完成了，不再往下点；
    接着上架（OAuth 授权）在这个状态下能直接做（12-05 00:40 实际做过）。
结果写进这个身份的账号配置：team_org / team_seat / team_joined_at / team_join_via = "sso"（和 team_join 写的是同一批字段，
流程脚本从这里读席位）。
"""

import json
import re
import time
from urllib.parse import urlsplit

import captcha_guard
import human
import net_capture
from identity_store import load_account, save_account

AUTO_OPEN = False
PARAMS = [
    {"name": "org", "label": "要进的团队的组织 ID（留空 = 取账号名下能用 Claude Code 的那个团队组织）", "type": "text", "default": ""},
    # 团队轮换用（12-07）：点「Continue with SSO」之前先在这个闸前停下，等管理员踢掉用满的成员、腾出席位再点（见 sso_gate.py）
    {"name": "sso_gate", "label": "（内部）点 SSO 之前等放行的闸", "type": "text", "default": "", "hidden": True},
]

BUTTON = re.compile(r"^\s*Continue with SSO\s*$")
METHODS_API = "/api/auth/login_methods"
SEND_API = "/api/auth/send_magic_link"
CALLBACK_API = "/api/enterprise_auth/sso_callback"
EMAIL_INPUT = "input[type=email]"
IDP_SUBMIT = "button[type=submit]"
CLAUDE_HOSTS = ("claude.ai", "api.workos.com", "sso.claude.com", "claude.com")
NO_TEAM_MARK = "没进团队"           # 登录成功但不在团队里（席位满了 / JIT 没开）：流程脚本靠这几个字认
ORG_BANNED_MARK = "团队组织被封"        # 登录结果里团队组织的 api_disabled_reason 不是空：流程脚本看到就退出
AFTER_CAPTCHA_MARK = "登录后弹了选图题"   # IdP 登录完回到 claude.ai 才弹的选图题：流程脚本看到就跳过这个号、换下一个成员（12-05 晚用户改的）
BANNED_MARK = "账号被封禁"          # 同 login_open_link.BANNED_MARK：流程脚本靠这几个字认出来，移到 GG 分组、换下一个
RETRY_CODE = "missing_client_attestation"
BUTTON_WAIT = 30     # 填完邮箱到按钮变成「Continue with SSO」
SEND_WAIT = 90       # 点了之后等发起登录的接口返回（中间要出 hCaptcha 码）
IDP_WAIT = 60        # 跳到 IdP 登录页
BACK_WAIT = 120      # IdP 点了登录到 claude.ai 给出登录结果
NO_SEAT = ("", "null", "none", "unassigned")


def _json(rec) -> dict:
    try:
        data = json.loads(rec.get("resp_body") or "{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def _is_claude(rec) -> bool:
    return urlsplit(rec["url"]).netloc == "claude.ai"


def _host(page) -> str:
    try:
        return urlsplit(page.url).netloc
    except Exception:
        return ""


def _text(page) -> str:
    try:
        return " ".join((page.inner_text("body", timeout=3000) or "").split())
    except Exception:
        return ""


def team_membership(account: dict, org: str = "") -> dict:
    """登录结果里这个号在团队里的那条 membership：给了 org 就找它，没给找能用 Claude Code 的团队组织（capabilities 含 raven）。
    没有返回 {}"""
    for item in account.get("memberships") or []:
        info = item.get("organization") or {}
        if (org and info.get("uuid") == org) or (not org and "raven" in (info.get("capabilities") or [])):
            return item
    return {}


def start_sso(ctx, page, cap, email: str) -> None:
    """点「Continue with SSO」，等发起登录的接口给出 SSO 地址。接口说 hCaptcha 码没被认：刷新登录页重新填邮箱再来一次"""
    button = page.get_by_role("button", name=BUTTON).first
    is_send = lambda r: _is_claude(r) and SEND_API in r["url"] and r["method"] == "POST"
    for attempt in (1, 2):
        deadline = time.monotonic() + BUTTON_WAIT
        while True:
            try:
                if button.is_visible():
                    break
            except Exception:
                pass
            captcha_guard.check(page, "登录页")
            if time.monotonic() > deadline:
                methods = cap.find(lambda r: _is_claude(r) and METHODS_API in r["url"], max(0, cap.count - 200))
                seen = _json(methods).get("methods") if methods else None
                raise RuntimeError(f"{BUTTON_WAIT} 秒了登录页上没有「Continue with SSO」"
                                   + (f"；这个邮箱能用的登录方式是 {seen}（里面没有 sso = 这个域名的团队还没配好 SSO）" if seen is not None
                                      else "（没看到查登录方式的请求）") + f"，当前 {page.url}")
            ctx.sleep(0.4, 0.5)
        gate = str(ctx.param("sso_gate") or "").strip()
        if gate and attempt == 1:
            # 团队轮换：按钮已经出来了，点之前等管理员把用满的成员踢掉、腾出席位（12-07 用户：「到登录页面点击SSO前 才踢人」）
            import sso_gate
            sso_gate.wait(ctx, gate)
            if not button.is_visible():
                raise RuntimeError(f"等放行的时候登录页变了，「Continue with SSO」不见了，当前 {page.url}")
        human.pause(ctx, "look")
        cap.mark(f"点 Continue with SSO（{email}）" + ("（刷新后）" if attempt > 1 else ""))
        since = cap.count
        human.click(ctx, button)
        ctx.log(f"已点「Continue with SSO」，等 {SEND_API} 返回…")
        rec = cap.wait_for(ctx, is_send, timeout=SEND_WAIT, since=since,
                           check=lambda: captcha_guard.check(page, "点 Continue with SSO 后"))
        if rec is None:
            if _host(page) != "claude.ai":
                return            # 接口那条没记到，但页面已经跳走去登录了
            raise RuntimeError(f"{SEND_WAIT} 秒内没等到 {SEND_API}（可能卡在验证码），当前 {page.url}")
        body = rec.get("resp_body") or ""
        if rec["status"] == 400 and RETRY_CODE in body and attempt == 1:
            ctx.log(f"接口说 {RETRY_CODE}（hCaptcha 没出码）：刷新登录页再来一次")
            ctx.sleep(1.5, 2.5)
            page.reload(timeout=60_000, wait_until="domcontentloaded")
            box = page.locator(EMAIL_INPUT).first
            box.wait_for(state="visible", timeout=45_000)
            human.pause(ctx, "read")
            human.paste(ctx, box, email)
            ctx.sleep(0.3, 0.6)
            continue
        if rec["status"] != 200:
            raise RuntimeError(f"发起 SSO 登录失败：{rec['status']} {body[:200]}")
        if not _json(rec).get("sso_url"):
            raise RuntimeError(f"发起登录的接口没给 SSO 地址（这个域名没配 SSO？）：{re.sub(r'[A-Za-z0-9_-]{40,}', '…', body)[:200]}")
        ctx.log(f"{SEND_API} -> 200，给了 SSO 地址，页面去 IdP 登录")
        return


def idp_login(ctx, page, email: str) -> str:
    """在 IdP 的登录页填邮箱、点登录。返回 IdP 的主机名"""
    box = page.locator(EMAIL_INPUT).first
    deadline = time.monotonic() + IDP_WAIT
    while True:
        host = _host(page)
        try:
            if host and host not in CLAUDE_HOSTS and box.is_visible():
                break
        except Exception:
            pass
        if host == "claude.ai" and "/sso-callback" in page.url:
            return ""             # IdP 那边还留着登录状态，没让填邮箱就直接回来了
        if time.monotonic() > deadline:
            raise RuntimeError(f"{IDP_WAIT} 秒了没到 IdP 的登录页，当前 {page.url.split('?')[0]}：{_text(page)[:160]!r}")
        ctx.sleep(0.4, 0.5)
    domain = email.rsplit("@", 1)[-1].lower()
    if not host.lower().endswith(domain):
        ctx.log(f"注意：IdP 登录页的地址 {host} 不在这个邮箱的域名 {domain} 下")
    human.pause(ctx, "read")
    try:
        import authentik

        password = str(ctx.param("idp_password") or "") or str(load_account(ctx.name).get("idp_password") or "") \
            or authentik.cfg("default_password")
        authentik.login(page, email, password, log=ctx.log, timeout=150)
        ctx.log(f"IdP 登录页（{host}，authentik）填了 {email} + 密码")
    except Exception as e:  # noqa: BLE001 - 老的白名单 IdP：只填邮箱
        ctx.log(f"按 authentik 填登录页失败（{str(e)[:120]}），退回老写法：只填邮箱")
        human.paste(ctx, box, email)
        human.click(ctx, page.locator(IDP_SUBMIT).first)
        ctx.log(f"IdP 登录页（{host}）填了 {email}，点了登录")
    return host


def run(ctx):
    email = (ctx.email or "").strip()
    if not email or "@" not in email:
        raise ValueError(f"身份「{ctx.name}」没有邮箱")
    page = ctx.page
    if "claude.ai/login" not in page.url:
        raise RuntimeError(f"当前不在登录页：{page.url}")
    typed = page.locator(EMAIL_INPUT).first.input_value() if page.locator(EMAIL_INPUT).count() else ""
    if typed != email:
        raise RuntimeError(f"登录页的邮箱框里是「{typed}」，不是 {email}，先执行填邮箱")
    want_org = str(ctx.param("org") or "").strip()
    cap = net_capture.attach(ctx.context, ctx.name)
    start = cap.count
    started = time.monotonic()

    start_sso(ctx, page, cap, email)
    idp = idp_login(ctx, page, email)

    # 回到 claude.ai：等登录结果（sso_callback 发两次，带 success 的那次才是结果）
    is_result = lambda r: (_is_claude(r) and CALLBACK_API in r["url"] and r["method"] == "POST"
                           and (r["status"] >= 400 or '"success"' in (r.get("resp_body") or "")))
    clicked = time.monotonic()
    rec = None
    while rec is None:
        rec = cap.find(is_result, start)
        if rec is not None:
            break
        if _host(page) == "claude.ai" and captcha_guard.image_challenge(page):
            # IdP 那边已经登录完了才弹的选图题：报错里不带 captcha_guard.MARK（不走「老号换指纹重来」），
            # 带 AFTER_CAPTCHA_MARK：流程把这个号标成跳过、换下一个成员（12-05 晚用户：「有可用的成员就换下一个成员」）
            captcha_guard._keep_screenshot(page)
            raise RuntimeError(f"SSO {AFTER_CAPTCHA_MARK}（IdP 已经登录完，回到 claude.ai 后弹的；"
                               f"{captcha_guard.state(page, ctx.context)}）")
        waited = time.monotonic() - clicked
        if idp and _host(page) == idp and waited > 45:
            raise RuntimeError(f"在 IdP 登录页点了登录 45 秒还没跳走（这个邮箱不在 IdP 的白名单里？）：{_text(page)[:160]!r}")
        if waited > BACK_WAIT:
            raise RuntimeError(f"{BACK_WAIT} 秒内没等到 {CALLBACK_API} 的结果，当前 {page.url.split('?')[0]}：{_text(page)[:120]!r}")
        ctx.sleep(0.4, 0.5)
    data = _json(rec)
    if rec["status"] != 200 or data.get("success") is not True:
        raise RuntimeError(f"SSO 登录没成功：{rec['status']} {re.sub(r'[A-Za-z0-9_-]{40,}', '…', rec.get('resp_body') or '')[:200]}")
    if data.get("account_banned") is True:
        raise RuntimeError(f"{BANNED_MARK}：SSO 登录成功，但接口返回 account_banned=true")
    account_info = data.get("account") or {}
    got = str(account_info.get("email_address") or "").lower()
    if got and got != email.lower():
        raise RuntimeError(f"SSO 登录进去的是 {got}，不是 {email}")
    orgs = [(m.get("organization") or {}) for m in account_info.get("memberships") or []]
    mine = team_membership(account_info, want_org)
    if not mine:
        names = "、".join(f"{o.get('name')}（{'团队' if 'raven' in (o.get('capabilities') or []) else '个人'}）" for o in orgs) or "一个也没有"
        raise RuntimeError(f"SSO 登录成功，但这个号{NO_TEAM_MARK}" + (f" {want_org[:8]}…" if want_org else "")
                           + f"：名下的组织只有 {names}（团队席位已经占满，或者管理员那边 JIT 没开）")
    org = str((mine.get("organization") or {}).get("uuid") or "")
    seat = str(mine.get("seat_tier") or "")
    disabled = (mine.get("organization") or {}).get("api_disabled_reason")
    if disabled:
        # 团队这个组织被封了（正常是 null；11-30 见过管理员名下被封的组织是 "trust_and_safety"）：进来也用不了，
        # 流程看到这几个字就退出（12-05 用户：「组织封禁…那么就可以退出了」）。不带 BANNED_MARK：被封的是组织，不是这个号
        raise RuntimeError(f"SSO 登录成功，但{ORG_BANNED_MARK}（api_disabled_reason = {disabled}，组织 {org[:8]}…）")
    ctx.log(f"{CALLBACK_API} -> 200 success，已在团队「{(mine.get('organization') or {}).get('name')}」里"
            f"（角色 {mine.get('role')}，席位 {seat or '没有'}"
            + ("，账号是这次登录新建的" if data.get("created") else "") + "）")

    # 等页面从回调页跳走（正常到 /onboarding）；被带到 /restricted = 账号被封
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and "/sso-callback" in page.url:
        ctx.sleep(0.3, 0.4)
    if "/restricted" in page.url:
        raise RuntimeError(f"{BANNED_MARK}：SSO 登录后页面在 {page.url.split('?')[0]}")
    if "sessionKey" not in {c.get("name") for c in ctx.context.cookies()}:
        raise RuntimeError(f"SSO 登录的接口成功了，但浏览器里没有 sessionKey，当前 {page.url.split('?')[0]}")

    account = load_account(ctx.name)
    account.update(team_org=org, team_seat=seat or "unassigned", team_joined_at=time.strftime("%Y-%m-%d %H:%M:%S"),
                   team_join_via="sso")
    save_account(ctx.name, account)
    has_seat = seat.lower() not in NO_SEAT
    return (f"SSO 登录成功，已在团队里，" + (f"分到席位 {seat}" if has_seat else "但没分到席位（席位可能满了）")
            + f"；组织 {org}；用时 {time.monotonic() - started:.0f}s；当前页面 {page.url.split('?')[0]}")
