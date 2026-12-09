"""管理员登录 Claude Console（platform.claude.com）买 API 额度：开team车里 SSO 配好之后的一段（12-05 用户：「把这个对接到我们的开team脚本
在SSO配置成功后」）。流程和页面是 12-05 和用户在 amanda_walker@978xax.monster 上一起走的，记录在 docs/console-credits.md。

给「开team车」（domain_fill）调用的子脚本，不写 TITLE，所以不出现在面板下拉框里。在管理员的浏览器里执行（团队要已经配好 SSO）。

步骤（都按数据包判断结果）：
  1. 打开 https://platform.claude.com/ ，填管理员邮箱。页面查登录方式 GET /api/auth/login_methods?…&source=console，
     团队配了 SSO（methods 里有 sso）主按钮就变成「Continue with SSO」。没有 sso 不往下做（报出来）。
  2. 点「Continue with SSO」：POST /api/auth/send_magic_link（login_intent=sso）→ 给出 sso_url，同一个标签页跳到 IdP。
     IdP 还留着配 SSO 时测试登录的状态就直接回来；要填邮箱就填管理员邮箱（白名单，填了就登录）。
     回到 Console：POST /api/enterprise_auth/sso_callback?source=console → success。
  3. 引导页 /onboarding：名字填 admin（用户定的）、勾同意条款（[data-testid=terms-checkbox]）、Continue → PUT /api/account。
     注意改的是账号本身的名字，claude.ai 管理后台里管理员的名字也会跟着变。
  4. /create「How will you use the Claude API?」点 Individual → POST /api/accounts/<账号>/organizations/create 建个人组织。
  4b. 已经过了引导的（12-06 nramos@kn6i0c.lifestyle：选完 Individual，Console 前端自己把 has_finished_console_onboarding
     设成 true、跳到 /dashboard，没经过 /create/credits；前端代码里是 A/B 实验组 test1，这一组建完组织直接跳过买额度页，
     再打开 /create/credits 也会被跳走）：Dashboard 余额卡片上点「Add funds」（[data-testid=add-funds-button]），
     弹出买额度的框。框里和 /create/credits 是同一套表单（用户：「这个和前面引导页进入的购买窗口一致」），按钮文字是
     「Buy $20 of credits」、data-testid 一样；卡那一栏叫「Credit card」、默认折叠。下面第 5、6 步照做，只是限定在框里。
  5. /create/credits 买额度页：金额（默认 $20 选中）、关掉 Auto-reload（默认开着，开着的话余额低了会从卡上反复自动扣；
     参数 auto_reload 勾了才留着）、填账单地址和卡（console_credits.fill_billing：地址 [team_billing]，卡 [console_billing] 写死那张）。
     点之前核对页面算价接口（POST /api/billing/<组织>/commercial_pricing）最后一次的金额就是要买的数。
  6. 点「Buy credits」（[data-testid=final-continue-button]）：
       POST /api/stripe/<组织>/intent → Stripe 绑卡确认（只验证、不扣钱）→ POST /api/organizations/<组织>/prepaid/credits {"amount": 美分}
     返回 payment_status：
       requires_idv（12-05 两次演练都是这个）= 要先做身份验证（Persona），**没扣款**。身份验证不做（用户定）。
         和演练时一样存长链接（12-05 用户：「和演练时一致 存长链接」「第一次点击start后关闭第二次点击才会有长连接」）：
         弹框里点「Start」打开的是一次性短链接，等它加载完关掉；再点一次「Start」，打开的才是
         inquiry.withpersona.com/verify?inquiry-id=…&session-token=…，把它存进管理员账号配置 console_idv_link，
         然后关掉标签页；Persona 页面上什么都不点。这一步记成「要身份验证、没扣款」；
       有 credit_grant_id / charged_minor_units = 买成了（还没有成功的样本，见到后再核对）；
       别的（要 3DS、要卡验证、认不出）一律不重试，写明「可能没扣款，去 Console 账单页核对」。
结果写进管理员账号配置 console_topup（status = bought / idv / card_check / skipped / failed，at、amount、org、message），
开team车从那里读。已经买成过的（status = bought）不会再买第二次。参数 no_buy（测试用）：走到核对完价格就停，不点购买、不记结果。
卡号只在配置里，日志只写末 4 位；这一步失败时不截图（页面上有卡号）。
"""

import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import captcha_guard
import cf_guard
import console_credits
import human
import net_capture
from identity_store import load_account, save_account

AUTO_OPEN = True
KEEP_OPEN = True
MAX_SECONDS = 600
PARAMS = [
    {"name": "amount", "label": "买多少额度（美元）", "type": "select", "default": "20",
     "options": [["5", "$5"], ["20", "$20（页面默认）"], ["100", "$100"]]},
    {"name": "auto_reload", "label": "保留自动充值（Auto-reload，余额低了从卡上自动扣）；不勾 = 买之前关掉", "type": "bool", "default": False},
    {"name": "full_name", "label": "Console 引导页填的名字（改的是账号本身的名字）", "type": "text", "default": "admin"},
    {"name": "no_buy", "label": "只填表、核对价格，不点购买（测试用）", "type": "bool", "default": False},
]

HOST = "platform.claude.com"
HOME = f"https://{HOST}/"
EMAIL_BOX = "#email"
SSO_BUTTON = re.compile(r"^\s*Continue with SSO\s*$")
NAME_BOX = "input[placeholder='Claude Shannon']"
TERMS = "[data-testid=terms-checkbox]"
BUY = "[data-testid=final-continue-button]"
ADD_FUNDS = "[data-testid=add-funds-button]"    # Dashboard 余额卡片上的「Add funds」（顶栏那个同名按钮只是跳到账单页）
DASHBOARD = f"https://{HOST}/dashboard"
IDV_MARK = "要身份验证"          # 报错里带这几个字 = 付款前被要求做身份验证（Persona），没扣款
OPEN_WAIT = 60
STEP_WAIT = 40
BUY_WAIT = 120
SETTLE = 2.5                    # 页面地址停住这么久不变才算到了这一屏


def _json(rec) -> dict:
    try:
        data = json.loads((rec or {}).get("resp_body") or "{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def _on_console(rec) -> bool:
    return urlsplit(rec["url"]).netloc == HOST


def _path(page) -> str:
    try:
        parts = urlsplit(page.url)
        return parts.path if parts.netloc == HOST else f"//{parts.netloc}{parts.path}"
    except Exception:
        return ""


def _visible(locator) -> bool:
    try:
        return locator.is_visible()
    except Exception:
        return False


def _text(page) -> str:
    try:
        return " ".join((page.inner_text("body", timeout=3000) or "").split())
    except Exception:
        return ""


def _mask(text: str) -> str:
    return re.sub(r"[A-Za-z0-9_\-]{32,}", "…", str(text or ""))


def _save(name: str, **fields) -> None:
    account = load_account(name)
    account["console_topup"] = {**(account.get("console_topup") or {}), **fields, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    save_account(name, account)


def where(page) -> str:
    """Console 现在在哪一屏：login / onboarding / create / credits / busy（还在跳转、登录回调）/ other（已经过了引导）"""
    path = _path(page)
    if path.startswith("//"):
        return "busy"                               # 在 IdP、WorkOS 等别的网站上
    if _visible(page.locator(EMAIL_BOX).first):
        return "login"
    if path.startswith("/onboarding"):
        return "onboarding"
    if path.rstrip("/") == "/create":
        return "create"
    if path.startswith("/create/credits"):
        return "credits"
    if path in ("", "/", "/login", "/sso-callback", "/magic-link") or path.startswith("/org-discovery"):
        return "busy"
    return "other"


def settle(ctx, page, limit: float = OPEN_WAIT) -> str:
    """等页面停在某一屏（同一屏连着 SETTLE 秒不变）再返回它是哪一屏；被 Cloudflare 挡着会去点验证框"""
    seen = {"state": "", "since": 0.0}

    def ready() -> bool:
        # 这里不查选图题：wait_until 会把 ready 里抛的错当成「还没好」吞掉。选图题在登录、点按钮那几处查
        now = where(page)
        if now != seen["state"]:
            seen.update(state=now, since=time.monotonic())
            return False
        return now != "busy" and time.monotonic() - seen["since"] >= SETTLE

    if not cf_guard.wait_until(ctx, ready, timeout=limit, reload=lambda: page.goto(HOME, timeout=45_000, wait_until="commit")):
        raise RuntimeError(f"{limit:.0f} 秒了 Console 页面还没停在哪一屏，当前 {page.url.split('?')[0]}：{_text(page)[:160]!r}")
    return seen["state"]


def login(ctx, page, cap, email: str) -> None:
    """登录页：填邮箱 → 点「Continue with SSO」→ IdP（要填就填管理员邮箱）→ 回到 Console，按 sso_callback 的结果确认"""
    start = cap.count
    box = page.locator(EMAIL_BOX).first
    human.pause(ctx, "read")
    human.paste(ctx, box, email)
    ctx.sleep(0.3, 0.6)
    if box.input_value() != email:
        raise RuntimeError(f"Console 登录页的邮箱没填对：框里是「{box.input_value()}」")
    methods_rec = cap.wait_for(ctx, lambda r: _on_console(r) and "/api/auth/login_methods" in r["url"], timeout=15, since=start)
    methods = _json(methods_rec).get("methods") if methods_rec else None
    button = page.get_by_role("button", name=SSO_BUTTON).first
    deadline = time.monotonic() + 15
    while not _visible(button):
        if time.monotonic() > deadline:
            raise RuntimeError("Console 登录页上没有「Continue with SSO」"
                               + (f"（这个邮箱能用的登录方式是 {methods}，没有 sso = 团队的 SSO 没配好）" if methods is not None else ""))
        ctx.sleep(0.4, 0.5)
    is_send = lambda r: _on_console(r) and "/api/auth/send_magic_link" in r["url"] and r["method"] == "POST"
    is_back = lambda r: (_on_console(r) and "/api/enterprise_auth/sso_callback" in r["url"] and r["method"] == "POST"
                         and (r["status"] >= 400 or '"success"' in (r.get("resp_body") or "")))
    cap.mark(f"Console：点 Continue with SSO（{email}）")
    since = cap.count
    human.click(ctx, button)
    ctx.log("Console 登录页点了「Continue with SSO」")
    sent = cap.wait_for(ctx, is_send, timeout=60, since=since, check=lambda: captcha_guard.check(page, "Console 点 Continue with SSO 后"))
    if sent is not None and (sent["status"] != 200 or not _json(sent).get("sso_url")):
        raise RuntimeError(f"Console 发起 SSO 登录失败：{sent['status']} {_mask(sent.get('resp_body'))[:200]}")
    # 跳到 IdP：配 SSO 时测试登录留下了登录状态的话直接回来；要填邮箱就填（白名单邮箱，填了就登录）
    idp_box, typed, deadline = page.locator("input[type=email]").first, False, time.monotonic() + 120
    back = None
    while back is None:
        back = cap.find(is_back, since)
        if back is not None:
            break
        host = urlsplit(page.url).netloc
        if not typed and host and host not in (HOST, "api.workos.com", "sso.claude.com") and _visible(idp_box):
            human.pause(ctx, "read")
            human.type(ctx, idp_box, email)
            human.click(ctx, page.locator("button[type=submit]").first)
            ctx.log(f"IdP 登录页（{host}）填了 {email}，点了登录")
            typed = True
        if host == HOST:
            captcha_guard.check(page, "Console SSO 登录回来后")
        if time.monotonic() > deadline:
            raise RuntimeError(f"120 秒没等到 Console 的 SSO 登录结果，当前 {page.url.split('?')[0]}：{_text(page)[:120]!r}")
        ctx.sleep(0.4, 0.5)
    data = _json(back)
    if back["status"] != 200 or data.get("success") is not True:
        raise RuntimeError(f"Console 的 SSO 登录没成功：{back['status']} {_mask(back.get('resp_body'))[:200]}")
    if data.get("account_banned") is True:
        raise RuntimeError("Console 的 SSO 登录返回 account_banned=true（账号被封禁）")
    got = str((data.get("account") or {}).get("email_address") or "").lower()
    if got and got != email.lower():
        raise RuntimeError(f"Console 登录进去的是 {got}，不是 {email}")
    ctx.log("Console 用 SSO 登录成功" + ("" if typed else "（IdP 没让填邮箱，直接回来了）"))


def onboarding(ctx, page, cap, full_name: str) -> None:
    """引导页：填名字、勾同意条款、Continue，按 PUT /api/account 确认"""
    box = page.locator(NAME_BOX).first
    box.wait_for(state="visible", timeout=20_000)
    human.pause(ctx, "read")
    if box.input_value() != full_name:
        human.type(ctx, box, full_name)
    terms = page.locator(TERMS).first
    if terms.get_attribute("aria-checked") != "true":
        human.click(ctx, terms)
        ctx.sleep(0.3, 0.5)
    if terms.get_attribute("aria-checked") != "true":
        raise RuntimeError("Console 引导页的同意条款没勾上")
    button = page.get_by_role("button", name="Continue", exact=True).first
    deadline = time.monotonic() + 10
    while not button.is_enabled():
        if time.monotonic() > deadline:
            raise RuntimeError("Console 引导页填了名字、勾了条款，「Continue」还是灰的")
        ctx.sleep(0.3, 0.4)
    cap.mark("Console：引导页 Continue")
    since = cap.count
    human.click(ctx, button)
    rec = cap.wait_for(ctx, lambda r: _on_console(r) and r["method"] == "PUT" and urlsplit(r["url"]).path == "/api/account",
                       timeout=STEP_WAIT, since=since)
    if rec is None or rec["status"] >= 300:
        raise RuntimeError(f"Console 引导页点了 Continue，没看到保存名字成功（{rec and rec['status']}）")
    ctx.log(f"Console 引导页：名字填了 {full_name}、勾了同意条款、点了 Continue")


def choose_individual(ctx, page, cap) -> str:
    """「How will you use the Claude API?」点 Individual，按建组织的请求确认。返回新组织的 ID"""
    name = re.compile(r"^\s*Individual\b")
    target = page.get_by_role("button", name=name).or_(page.get_by_role("link", name=name)).first
    deadline = time.monotonic() + 20
    while not _visible(target):
        if time.monotonic() > deadline:
            raise RuntimeError(f"Console 的「How will you use the Claude API?」页上没找到「Individual」：{_text(page)[:200]!r}")
        ctx.sleep(0.4, 0.5)
    cap.mark("Console：选 Individual")
    since = cap.count
    human.pause(ctx, "read")
    human.click(ctx, target)
    rec = cap.wait_for(ctx, lambda r: _on_console(r) and r["method"] == "POST" and r["url"].split("?")[0].endswith("/organizations/create"),
                       timeout=STEP_WAIT, since=since, check=lambda: captcha_guard.check(page, "Console 选 Individual 后"))
    if rec is None or rec["status"] != 200 or not _json(rec).get("uuid"):
        raise RuntimeError(f"Console 选了 Individual，没看到建组织成功：{rec and rec['status']} {_mask((rec or {}).get('resp_body'))[:160]}")
    org = _json(rec)["uuid"]
    ctx.log(f"Console 选了 Individual，建了个人组织 {org[:8]}…（{_json(rec).get('name')}）")
    return org


def open_add_funds(ctx, page, cap):
    """已经过了引导的号（停在 /dashboard 等页面）：回到 Dashboard，点余额卡片上的「Add funds」，等买额度的框弹出来。
    返回这个框（后面选金额、关 Auto-reload 都限定在框里）"""
    if urlsplit(page.url).path.rstrip("/") != "/dashboard":
        page.goto(DASHBOARD, timeout=60_000, wait_until="commit")
    button = page.locator(ADD_FUNDS).first
    deadline = time.monotonic() + OPEN_WAIT
    while not (_visible(button) and button.is_enabled()):
        if time.monotonic() > deadline:
            raise RuntimeError(f"Console Dashboard 上 {OPEN_WAIT} 秒没等到能点的「Add funds」，当前 {page.url.split('?')[0]}："
                               f"{_text(page)[:200]!r}")
        ctx.sleep(0.4, 0.5)
    cap.mark("Console：Dashboard 点 Add funds")
    human.pause(ctx, "read")
    human.click(ctx, button)
    dialog = page.get_by_role("dialog").filter(has=page.locator(BUY)).last
    try:
        dialog.locator(BUY).first.wait_for(state="visible", timeout=30_000)
    except Exception:
        raise RuntimeError(f"Console Dashboard 点了「Add funds」，30 秒没弹出买额度的框：{_text(page)[:200]!r}") from None
    ctx.log("Console Dashboard 点了「Add funds」，弹出了买额度的框")
    return dialog


def org_of(page, cap) -> str:
    """买额度页属于哪个组织：页面请求地址里的 /organizations/<组织>/ 或 /billing/<组织>/"""
    for rec in reversed(list(cap.records)):
        if "url" in rec and _on_console(rec):
            found = re.search(r"/(?:organizations|billing)/([0-9a-f]{8}-[0-9a-f-]{27})/", rec["url"])
            if found:
                return found.group(1)
    return ""


def pick_amount(ctx, root, dollars: int) -> None:
    """选金额：页面默认选中 $20；要别的就点对应那个（按钮带 aria-pressed）。root = 页面或买额度的框"""
    option = root.locator("button[aria-pressed]").filter(has_text=re.compile(rf"^\s*\${dollars}(?:\.00)?(?!\d)")).first
    if not _visible(option):
        raise RuntimeError(f"买额度页上没找到 ${dollars} 这个金额选项")
    if option.get_attribute("aria-pressed") != "true":
        human.click(ctx, option)
        ctx.sleep(0.5, 0.8)
    if option.get_attribute("aria-pressed") != "true":
        raise RuntimeError(f"买额度页上 ${dollars} 没选上")


def turn_off_auto_reload(ctx, root) -> str:
    """关掉 Auto-reload（默认开着）。找不到开关、关不掉都报错（不能带着自动反复扣款去买）。root = 页面或买额度的框"""
    switch = root.get_by_role("switch", name=re.compile(r"Auto-reload", re.I)).first
    if not _visible(switch):
        raise RuntimeError("买额度页上没找到 Auto-reload 开关，不敢买（开着的话余额低了会从卡上反复自动扣）")
    if switch.get_attribute("aria-checked") == "true":
        human.click(ctx, switch)
        ctx.sleep(0.4, 0.6)
    if switch.get_attribute("aria-checked") == "true":
        raise RuntimeError("买额度页上的 Auto-reload 关不掉，不敢买")
    return "Auto-reload 已关"


def last_price(cap, since: int) -> dict:
    """页面最后一次算价（commercial_pricing）的结果；没有返回 {}"""
    hit = {}
    for i, rec in enumerate(cap.records, cap.count - len(cap.records)):
        if i >= since and "url" in rec and _on_console(rec) and rec["method"] == "POST" and "/commercial_pricing" in rec["url"]:
            hit = _json(rec)
    return hit


def buy(ctx, page, cap, name: str, cents: int, org: str) -> str:
    """点「Buy credits」，按数据包看结果。返回一句结果；没买成抛 RuntimeError（身份验证的带 IDV_MARK）"""
    button = page.locator(BUY).first
    deadline = time.monotonic() + 15
    while not button.is_enabled():
        if time.monotonic() > deadline:
            raise RuntimeError("「Buy credits」一直是灰的（地址或卡没填好？）")
        ctx.sleep(0.4, 0.5)
    cap.mark(f"Console：点 Buy credits（${cents / 100:.0f}）")
    since = cap.count
    human.pause(ctx, "look")
    human.click(ctx, button)
    ctx.log(f"点了「Buy credits」（${cents / 100:.0f}），等付款接口返回…")
    is_intent = lambda r: _on_console(r) and r["method"] == "POST" and re.search(r"/api/stripe/[^/]+/intent$", r["url"].split("?")[0])
    is_confirm = lambda r: urlsplit(r["url"]).netloc == "api.stripe.com" and "/confirm" in r["url"]
    is_buy = lambda r: _on_console(r) and r["method"] == "POST" and r["url"].split("?")[0].endswith("/prepaid/credits")
    deadline = time.monotonic() + BUY_WAIT
    while True:
        intent = cap.find(is_intent, since)
        if intent is not None and (intent["status"] >= 400 or _json(intent).get("idvRequirement")):
            data = _json(intent)
            if data.get("idvRequirement"):
                return idv(ctx, page, cap, name, data["idvRequirement"], cents, org, "绑卡之前")
            raise RuntimeError(f"Console 建付款意图失败：{intent['status']} {_mask(intent.get('resp_body'))[:200]}；没扣款")
        confirm = cap.find(is_confirm, since)
        if confirm is not None:
            data = _json(confirm)
            error = data.get("error") or data.get("last_setup_error") or {}
            if confirm["status"] >= 400 or error:
                raise RuntimeError(f"卡没通过 Stripe 验证：{error.get('code') or confirm['status']}"
                                   f"{'/' + error['decline_code'] if error.get('decline_code') else ''} {error.get('message') or ''}；没扣款")
        rec = cap.find(is_buy, since)
        if rec is not None:
            break
        captcha_guard.check(page, "Console 点 Buy credits 后")
        if time.monotonic() > deadline:
            raise RuntimeError(f"点了 Buy credits {BUY_WAIT} 秒没等到买额度的请求（可能没扣款），当前 {page.url.split('?')[0]}："
                               f"{_text(page)[:160]!r}")
        ctx.sleep(0.4, 0.5)
    data = _json(rec)
    status = str(data.get("payment_status") or "")
    ctx.log(f"买额度接口 -> {rec['status']} payment_status={status or '（空）'}"
            f"，charged_minor_units={data.get('charged_minor_units')}，credit_grant_id={'有' if data.get('credit_grant_id') else '空'}")
    if rec["status"] >= 400:
        raise RuntimeError(f"买额度接口返回 {rec['status']}：{_mask(rec.get('resp_body'))[:200]}；应该没扣款，去 Console 账单页核对")
    if data.get("idvRequirement") or status == "requires_idv":
        return idv(ctx, page, cap, name, data.get("idvRequirement") or {}, cents, org, "付款时")
    if data.get("credit_grant_id") or data.get("charged_minor_units"):
        charged = data.get("charged_minor_units")
        _save(name, status="bought", amount=cents / 100, org=org, charged=charged, payment_status=status,
              message=f"已买 ${cents / 100:.0f} 额度")
        return (f"Console 已买 ${cents / 100:.0f} 额度"
                + (f"（扣款 {int(charged) / 100:.2f} {str(data.get('payment_currency') or 'USD').upper()}）" if charged else "")
                + f"，组织 {org}")
    if data.get("cardCheckRequirement"):
        _save(name, status="card_check", amount=cents / 100, org=org, payment_status=status, message="要卡验证，没扣款")
        raise RuntimeError(f"买额度时要先做卡验证（cardCheckRequirement），脚本不处理；没扣款")
    _save(name, status="failed", amount=cents / 100, org=org, payment_status=status, message="结果认不出")
    raise RuntimeError(f"买额度的结果认不出（payment_status={status or '空'}"
                       + ("，要 3DS 等额外验证" if data.get("payment_intent_client_secret") else "")
                       + "）：没有重试；可能没扣款，去 Console 账单页核对")


LONG_WAIT = 40       # 点「Start」后等 Persona 标签页的地址变成长链接


def is_long_link(url: str) -> bool:
    """Persona 的长链接：inquiry.withpersona.com/verify?inquiry-id=…&session-token=…（能直接打开这次验证）"""
    query = parse_qs(urlsplit(url or "").query)
    return "withpersona.com" in urlsplit(url or "").netloc and bool(query.get("inquiry-id")) and bool(query.get("session-token"))


FIRST_TAB_WAIT = 6   # 第一次点「Start」打开的 Persona 页面，等它加载完（一次性的 code 换掉）再关


def _close(tab) -> None:
    try:
        if tab is not None and not tab.is_closed():
            tab.close()
    except Exception:
        pass


def _open_persona(ctx, start, what: str):
    """点「Start」，返回新开的 Persona 标签页；没开出来抛错"""
    human.pause(ctx, "look")
    with ctx.context.expect_page(timeout=30_000) as opened:
        human.click(ctx, start)
    tab = opened.value
    ctx.log(f"{what}：Persona 在新标签页打开了")
    return tab


def persona_long_link(ctx, page, cap) -> tuple:
    """和 12-05 演练时一样拿长链接（用户：「和演练时一致 存长链接」「第一次点击start后关闭第二次点击才会有长连接」）：
    第一次点「Quick identity check」弹框里的「Start」，新标签页打开的是短链接（withpersona.com/verify?code=…，一次性的），
    等它加载完就关掉；再点一次「Start」，Console 先请求 GET /api/organizations/<组织>/kyc_status?refresh_session=true，
    返回里的 vendor_inquiry_url 就是长链接（withpersona.com/verify?inquiry-id=…&session-token=…），新标签页打开它、
    跳到 inquiry.withpersona.com/verify?inquiry-id=…&session-token=…。存标签页上的那个（和演练时存的一样），
    标签页上读不到就用接口返回的那个。拿到就关掉标签页。Persona 页面上什么都不点（不点 Begin verifying，不上传证件、不拍照）。
    返回 (长链接, 拿不到时的原因)"""
    start = page.get_by_role("button", name="Start", exact=True).first
    deadline = time.monotonic() + 20
    while not _visible(start):
        if time.monotonic() > deadline:
            return "", f"20 秒没看到「Quick identity check」弹框里的「Start」：{_text(page)[:120]!r}"
        ctx.sleep(0.4, 0.5)
    human.pause(ctx, "read")
    first = second = None
    try:
        # 第一次：短链接，加载完就关
        first = _open_persona(ctx, start, "第一次点「Start」")
        deadline = time.monotonic() + FIRST_TAB_WAIT + 20
        while "inquiry.withpersona.com" not in first.url and time.monotonic() < deadline:
            ctx.sleep(0.4, 0.5)
        ctx.sleep(FIRST_TAB_WAIT, FIRST_TAB_WAIT + 1)
        if is_long_link(first.url):          # 万一第一次就是长链接
            return first.url, ""
        _close(first)
        ctx.log("关掉了第一次打开的 Persona 标签页（短链接），再点一次「Start」拿长链接")
        ctx.sleep(1.5, 2.5)
        # 第二次：Console 先刷新会话拿长链接，再打开它
        while not _visible(start):
            if time.monotonic() > deadline + 15:
                return "", "关掉第一个 Persona 标签页后，弹框里的「Start」没再出现"
            ctx.sleep(0.4, 0.5)
        since = cap.count
        second = _open_persona(ctx, start, "第二次点「Start」")
        is_refresh = lambda r: (_on_console(r) and "/kyc_status" in r["url"] and "refresh_session=true" in r["url"]
                                and is_long_link(_json(r).get("vendor_inquiry_url") or ""))
        deadline = time.monotonic() + LONG_WAIT
        while time.monotonic() < deadline:
            if is_long_link(second.url):
                return second.url, ""
            ctx.sleep(0.4, 0.5)
        rec = cap.find(is_refresh, since)
        if rec is not None:
            return _json(rec)["vendor_inquiry_url"], ""
        return "", f"第二次点「Start」后 {LONG_WAIT} 秒还没拿到长链接（标签页在 {second.url.split('?')[0]}，也没看到 refresh_session 的返回）"
    except Exception as e:
        if type(e).__name__ == "TaskCancelled":
            raise
        return "", f"点「Start」后没等到 Persona 标签页（{type(e).__name__}）"
    finally:
        _close(first)
        _close(second)               # 演练时也是拿到链接就关掉；关掉不会取消这次验证，Console 那边弹框还在


def idv(ctx, page, cap, name: str, requirement: dict, cents: int, org: str, when: str) -> str:
    """要做身份验证（Persona）：不做（用户定）。长链接存进账号配置 console_idv_link（和演练时一致），抛带 IDV_MARK 的错（没扣款）"""
    inquiry = str(requirement.get("vendor_inquiry_id") or "")
    long_link, why = persona_long_link(ctx, page, cap)
    account = load_account(name)
    if long_link:
        account["console_idv_link"] = long_link
        account["console_idv_link_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        save_account(name, account)
        query = parse_qs(urlsplit(long_link).query)
        token = query["session-token"][0]
        saved = (f"长链接已存进账号配置 console_idv_link（inquiry-id {query['inquiry-id'][0]}，"
                 f"session-token {token[:10]}…{token[-6:]}，共 {len(token)} 位）")
    else:
        saved = f"长链接没拿到：{why}；账号配置里的 console_idv_link 没动"
    ctx.log(saved)
    _save(name, status="idv", amount=cents / 100, org=org, inquiry=inquiry, idv_link_saved=bool(long_link),
          message=f"{when}{IDV_MARK}，没扣款")
    raise RuntimeError(f"Console 买额度{when}{IDV_MARK}（Persona，验证编号 {inquiry or '没给'}），没扣款；身份验证不做；{saved}")


def run(ctx):
    email = (ctx.email or "").strip()
    if "@" not in email:
        raise ValueError(f"身份「{ctx.name}」没有邮箱")
    before = load_account(ctx.name).get("console_topup") or {}
    if before.get("status") == "bought":
        return f"Console 以前已经买过额度了（{before.get('at')}，${before.get('amount')}），不再买"
    try:
        dollars = int(str(ctx.param("amount", "20") or "20"))
    except ValueError:
        dollars = 20
    if dollars not in (5, 20, 100):
        raise ValueError(f"买额度的金额只能是 5 / 20 / 100 美元，现在是 {dollars}")
    cents, keep_reload = dollars * 100, bool(ctx.param("auto_reload", False))
    full_name = str(ctx.param("full_name", "admin") or "admin").strip() or "admin"
    no_buy = bool(ctx.param("no_buy", False))
    page = ctx.page
    cap = net_capture.attach(ctx.context, ctx.name)
    cap.mark("Console 买 API 额度")
    page.goto(HOME, timeout=60_000, wait_until="commit")
    org, did, root = "", [], page
    for _ in range(6):
        state = settle(ctx, page)
        if state == "login":
            login(ctx, page, cap, email)
            did.append("SSO 登录")
        elif state == "onboarding":
            onboarding(ctx, page, cap, full_name)
            did.append(f"引导页填名字 {full_name}")
        elif state == "create":
            org = choose_individual(ctx, page, cap)
            did.append("选 Individual 建个人组织")
        elif state == "credits":
            break
        else:
            # 已经过了引导（/dashboard 等）：从 Dashboard 的「Add funds」进买额度的框（见开头 4b）
            ctx.log(f"Console 停在 {_path(page)}（已经过了引导），从 Dashboard 的「Add funds」进买额度")
            root = open_add_funds(ctx, page, cap)
            did.append("Dashboard 点 Add funds")
            break
    else:
        raise RuntimeError(f"Console 引导走了好几屏还没到买额度那一页，当前 {page.url.split('?')[0]}")

    # 买额度页 / 买额度的框
    page.locator(BUY).first.wait_for(state="visible", timeout=30_000)
    org = org or org_of(page, cap)
    since = cap.count
    human.pause(ctx, "read")
    pick_amount(ctx, root, dollars)
    reload_note = "Auto-reload 按设置留着" if keep_reload else turn_off_auto_reload(ctx, root)
    last4 = console_credits.fill_billing(ctx, page)
    ctx.sleep(1.5, 2.0)                          # 地址填完页面会再算一次价
    price = last_price(cap, since) or last_price(cap, 0)
    if int(price.get("price") or 0) != cents:
        raise RuntimeError(f"页面算价的金额是 {price.get('price')} 美分，不是要买的 {cents}，不点 Buy credits")
    tax = price.get("taxAmount")
    ctx.log(f"买额度页：${dollars}、{reload_note}、卡末 4 位 {last4}；页面算价 {cents / 100:.2f} + 税 {tax}")
    if no_buy:
        return (f"Console（测试，没点购买）：表填好了，${dollars}、{reload_note}、卡末 4 位 {last4}、页面算价 {cents / 100:.2f} + 税 {tax}"
                f"，组织 {org or '没认出'}" + (f"；这次做了：{'、'.join(did)}" if did else ""))
    result = buy(ctx, page, cap, ctx.name, cents, org)
    return result + (f"；这次做了：{'、'.join(did)}" if did else "") + f"；{reload_note}"
