"""建 Team 的付款页：点「Subscribe」订阅（真实扣款），按数据包判断结果。

给域名流程调用的子脚本，不写 TITLE，所以不出现在面板下拉框里。接在 team_billing（席位、姓名地址、卡都填好）后面。
**会真实扣款**（3 个高级席位月付是 $375）：只有流程参数里明确打开「订阅」才会走到这一步。

点了之后依次发生（2026-11-30 抓包）：
    POST claude.ai …/personal/upgrade_to_team/setup_intent     → 200，拿到 Stripe 的 setupIntentId
    POST api.stripe.com/v1/setup_intents/<id>/confirm           → 200，status = succeeded（卡验证通过）
    PUT  claude.ai …/personal/upgrade_to_team                   → 200（升级成 Team；这一步扣款）
         （刚建的新号当管理员时，这两个 claude.ai 接口是 …/subscription/cw/setup_intent 和 PUT …/subscription/cw）
    页面跳到 /create/team/pending/<组织> → /create/team/invites?for=<组织>
    GET  claude.ai/api/stripe/<组织>/invoices                    → invoices[0].status = paid
判成功：PUT upgrade_to_team 返回 200，并且页面离开了付款页。
建付款意图（setup_intent）那一步返回 4xx：立刻判失败（没有扣款）。其中「banned organization」= 这个号的组织被封，
报错里带「账号被封禁」，流程会把这个号移到 GG 分组、换一个管理员。
升级接口返回 idvRequirement（要做身份验证 KYC，页面上是「Quick identity check」，2026-12-01 第一次遇到）：
按封号处理（用户定：「这种KYC的情况当封号处理 换号继续」），报错里同样带「账号被封禁」；这时订阅没有建成、没有扣款。
判失败：Stripe 确认报错（卡被拒等）、要 3DS 等额外验证、升级接口报错或要求卡校验、超时。
"""

import json
import re
from urllib.parse import urlsplit

import captcha_guard
import human
import net_capture

CARD_DECLINED = "卡被拒付"      # 报错里带这几个字 = 是卡的问题、没有扣款；domain_fill 认它来换卡（那边写的是同样的字）
CARD_RISK = "卡风控"            # 付款时被拦（…_payment_flow_banned）：号被封，同时这张卡也算被风控，流程会把卡关掉（domain_fill 写的是同样的字）
DECLINED_TEXT = re.compile(r"(Your card (?:has been|was) declined[^\n]*|card[^\n]{0,60}(?:declined|insufficient funds|expired)[^\n]*|"
                           r"(?:payment|transaction)[^\n]{0,40}(?:failed|declined)[^\n]*)", re.I)   # 页面上「卡被拒」的提示
AUTO_OPEN = False

BUTTON = "Subscribe"
URL_PART = "/create/team/billing"
WAIT_SECONDS = 150


def _json(rec) -> dict:
    try:
        data = json.loads(rec.get("resp_body") or "{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def run(ctx):
    page = ctx.page
    if URL_PART not in page.url:
        raise RuntimeError(f"当前不在付款页：{page.url}")
    text = page.evaluate("() => document.body.innerText")
    due = re.search(r"Total due today\s*(\$[\d,.]+)", text)
    cap = net_capture.attach(ctx.context, ctx.name)
    cap.mark(f"点 {BUTTON}（应付 {due.group(1) if due else '?'}）")
    since = cap.count
    button = page.get_by_role("button", name=BUTTON, exact=True)
    human.click(ctx, button, before="think")
    ctx.log(f"已点「{BUTTON}」（页面上的今日应付 {due.group(1) if due else '没读到'}），等订阅结果…")

    is_confirm = lambda r: "api.stripe.com" in r["url"] and "/setup_intents/" in r["url"] and r["url"].split("?")[0].endswith("/confirm")
    # 升级接口有两种（11-30 两种都见过）：老号（已有个人组织）走 …/personal/upgrade_to_team，
    # 刚建的新号走 …/subscription/cw（它的建意图接口也相应是 …/subscription/cw/setup_intent）。只认第一种时，
    # 新号当管理员订阅成功了也等不到结果，白等 150 秒后判失败（paul44@dw36.site，实际已扣款）
    is_upgrade = lambda r: (urlsplit(r["url"]).netloc == "claude.ai" and r["method"] == "PUT"
                            and r["url"].split("?")[0].endswith(("/upgrade_to_team", "/subscription/cw")))
    is_intent = lambda r: (urlsplit(r["url"]).netloc == "claude.ai" and r["method"] == "POST"
                           and r["url"].split("?")[0].endswith("/setup_intent"))
    is_invoices = lambda r: urlsplit(r["url"]).netloc == "claude.ai" and "/api/stripe/" in r["url"] and "/invoices" in r["url"]
    told, waited = set(), 0.0
    while True:
        confirm, upgrade = cap.find(is_confirm, since), cap.find(is_upgrade, since)
        intent = cap.find(is_intent, since)
        if intent and intent["status"] >= 400:
            # 第一步（建付款意图）就被拒了：后面不会再有 Stripe 确认和升级请求，别干等。没有扣款。
            # 组织被封的号报的是「Cannot set up a payment method for a banned organization」，带上封禁标记让流程换号
            body = (intent.get("resp_body") or "")[:240]
            banned = "banned organization" in body.lower()
            raise RuntimeError(("账号被封禁：" if banned else "") + f"订阅被拒，建付款意图的接口返回 {intent['status']} {body}；没有扣款")
        if confirm and "confirm" not in told:
            told.add("confirm")
            data = _json(confirm)
            error = data.get("error") or data.get("last_setup_error") or {}
            ctx.log(f"Stripe 确认：{confirm['status']} status={data.get('status')}"
                    + (f" 错误 {error.get('code')}/{error.get('decline_code')}：{error.get('message')}" if error else ""))
            if confirm["status"] >= 400 or error:
                raise RuntimeError(f"{CARD_DECLINED}：卡没通过 Stripe 确认：{error.get('code') or confirm['status']}"
                                   f"{'/' + error['decline_code'] if error.get('decline_code') else ''} {error.get('message') or ''}".strip())
            action = (data.get("next_action") or {}).get("type")
            if action or data.get("status") not in (None, "succeeded"):
                raise RuntimeError(f"Stripe 要额外验证（{action or data.get('status')}，比如 3DS），脚本不处理，停在这里")
        if upgrade and "upgrade" not in told:
            told.add("upgrade")
            data = _json(upgrade)
            ctx.log(f"升级接口：{upgrade['status']} {(upgrade.get('resp_body') or '')[:200]}")
            if upgrade["status"] >= 400:
                body = upgrade.get("resp_body") or ""
                text = body[:200]
                try:
                    said = str(((data.get("error") or {}).get("message")) or "")
                except AttributeError:
                    said = ""
                # 卡的问题（余额 / 额度不够、发卡方拒绝、卡号不对…）：带上「卡被拒付」，流程会关掉这张卡、换下一张再付。
                # 12-01 实际见到的：400 "Your card's balance, credit limit, or transaction amount limit was exceeded.
                # Contact your card issuer."（这时 Stripe 确认是 succeeded——那只是把卡存下来，真扣钱是升级这一步；没有扣款）
                if re.search(r"card|declin|insufficient|credit limit|issuer", said or text, re.I):
                    raise RuntimeError(f"{CARD_DECLINED}：{said or text}（升级接口 {upgrade['status']}，没有扣款）")
                # 账号在付款这一步被风控封掉：403 permission_error，error_code = in_place_payment_flow_banned，
                # 紧接着别的接口就 401「Credential is invalid」（登录态被作废）。Stripe 那边只是把卡存下来，没有扣款。
                # 2026-12-02 14:21 lucasbarnes530@uh8e0r.lol 第一次遇到。按封号处理：流程会把它移到 GG、换一个管理员
                if "_banned" in body[:2000]:
                    # 错误码跟着接口走：老号原地升级是 in_place_payment_flow_banned，新号直接建 Team 订阅
                    # （PUT …/subscription/cw）是 raven_payment_flow_banned（12-03 matthew13@so27s9.bond 第一次见）
                    code = re.search(r'"error_code"\s*:\s*"([^"]+)"', body[:2000])
                    # 12-03 用户定：这个错误码算卡风控，遇到直接把卡关掉（报错里带 CARD_RISK，流程认它来关卡）
                    raise RuntimeError(f"账号被封禁（{CARD_RISK}，付款时被拦：升级接口 {upgrade['status']} "
                                       f"{code.group(1) if code else 'payment_flow_banned'}，没有扣款）")
                raise RuntimeError(f"升级成 Team 失败：{upgrade['status']} {text}")
            idv = data.get("idvRequirement")
            if idv:
                # 要做身份验证（KYC：第三方 withpersona.com 的证件核验，页面上是「Quick identity check」）。
                # 2026-12-01 第一次遇到（新建的空身份当管理员），用户定：「这种KYC的情况当封号处理 换号继续」。
                # 带上封禁标记，流程会把这个号移到 GG 分组、换一个管理员。这时只做了绑卡确认（setup_intent），
                # 订阅没有建成、没有扣款。验证链接不写进报错
                kind = idv.get("check_kind") if isinstance(idv, dict) else ""
                raise RuntimeError(f"账号被封禁（要做身份验证 KYC，按封号处理）：升级接口返回 idvRequirement"
                                   f"（{kind or '身份验证'}），订阅没有建成、没有扣款")
            needs = {k: data.get(k) for k in ("cardCheckRequirement",) if data.get(k)}
            if needs or data.get("client_secret") or data.get("clientSecret"):
                raise RuntimeError(f"升级接口要求额外校验（{needs or '还要一次支付确认'}），脚本不处理，停在这里")
        if upgrade and URL_PART not in page.url:
            break
        if not upgrade and confirm and "/create/team/invites" in page.url:
            # 兜底：没认出升级接口，但卡确认过了、页面也到了邀请成员那一屏——订阅已经成了（账单下面还会再核一遍）
            ctx.log("没在数据包里认出升级接口，但页面已经到了邀请成员这一屏，按订阅成功处理")
            break
        # 卡被拒有时接口都是 200、页面也不跳，只在 Subscribe 上面多一行红字「Your card has been declined.」
        # （12-02 在 Pro 的结账页见到，同一套 Stripe 表单）：读页面上的字来认，带上「卡被拒付」让流程关卡、换卡
        if waited > 3 and int(waited * 2) % 3 == 0:
            try:
                said = DECLINED_TEXT.search(page.evaluate("() => document.body.innerText"))
            except Exception:
                said = None
            if said:
                raise RuntimeError(f"{CARD_DECLINED}：{said.group(1).strip()[:160]}（页面上的提示，没有扣款）")
        captcha_guard.check(page, "点 Subscribe 后")
        if waited > WAIT_SECONDS:
            raise RuntimeError(f"{WAIT_SECONDS} 秒了订阅还没结果（Stripe 确认{'有' if confirm else '没有'}、升级接口{'有' if upgrade else '没有'}），当前页面 {page.url}")
        ctx.sleep(0.5, 0.6)
        waited += 0.55

    # 跳走之后页面会查账单：读一下是不是已付
    invoice = cap.wait_for(ctx, is_invoices, timeout=25, since=since)
    paid = ""
    if invoice:
        first = (_json(invoice).get("invoices") or [{}])[0]
        if first:
            paid = f"，账单 {first.get('status')} {first.get('total', 0) / 100:.2f} {str(first.get('currency') or '').upper()}"
    # 等它从过渡页（/create/team/pending/…）跳到邀请成员那一屏；等不到也不算失败（下一步自己还会等）
    waited = 0.0
    while "/create/team/invites" not in page.url and waited < 45:
        ctx.sleep(0.5, 0.6)
        waited += 0.55
    ctx.sleep(0.3, 0.5)
    org = re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", page.url)
    return f"订阅成功{paid}；组织 {org.group(0) if org else '?'}；当前页面 {page.url}"
