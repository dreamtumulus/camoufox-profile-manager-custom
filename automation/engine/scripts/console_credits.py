"""Claude Console（platform.claude.com）买 API 额度那一页（/create/credits），或 Dashboard「Add funds」弹出的买额度框
（同一套表单，12-06）：填账单地址和卡。现在只填，不点「Buy credits」。

给「开team车」用的子脚本（管理员配置完之后的新流程，12-05 和用户在 amanda_walker@978xax.monster 上一起走的），不写 TITLE，
所以不出现在面板下拉框里。在管理员的浏览器里执行，页面要已经在 Console 买额度这一页。

前面几步（12-05 一起走的，后面再写成脚本）：
  打开 platform.claude.com → 填管理员邮箱 → 配了 SSO 的团队会多出「Continue with SSO」→ 点它，IdP 自动登录回来
  （POST /api/enterprise_auth/sso_callback）→ 引导页填名字 admin、勾同意条款、Continue（PUT /api/account）
  →「How will you use the Claude API?」选 Individual（建个人组织）→ 到这一页。

这一页（「Buy usage credits to get started」）：金额 $5 / $20（默认选中）/ $100 / Other；「Billing address」「Payment details」
两栏是折叠的，点开后是两个 Stripe 的 iframe，里面的输入框和 claude.ai 订阅 Team 的付款页是同一套（#billingAddress-…、
#payment-…），所以直接用 team_billing 里的填法。Auto-reload（自动充值）开关默认是开着的。底部「Buy credits」「Skip for now」。

地址：和订阅 Team 时一样，config/secrets.ini 的 [team_billing]（name、country、address_line1、city、state、postal_code）。
卡：固定用 config/secrets.ini 的 [console_billing] 那一张（card_number / card_exp / card_cvc；12-05 用户：「卡信息写死」）。
卡号只放在配置里，不写进脚本、不进日志（日志只写末 4 位）。

12-05 在 michelle.t@n3wwut.living 上手动买过一次 $20：付款接口回 payment_status = requires_idv，跳到 Persona 身份验证页，没扣成。
"""

import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import human
import net_capture
import secrets_store
import team_billing

AUTO_OPEN = False
URL_PART = "/create/credits"
ADDRESS_NEED = ("name", "country", "address_line1", "city", "state", "postal_code")
CARD_NEED = ("card_number", "card_exp", "card_cvc")


def _section(page, names: tuple):
    """那一栏的标题按钮（点它展开 / 折叠）；没有返回 None"""
    for name in names:
        button = page.get_by_role("button", name=re.compile(r"^\s*" + re.escape(name)))
        try:
            if button.count():
                return button.first
        except Exception:
            pass
    return None


def _frame(ctx, page, selector: str, sections: tuple):
    """Stripe 那一栏的 iframe；还折叠着就点开那一栏再找。
    /create/credits 页上两栏折叠时 iframe 还没建出来；Dashboard「Add funds」弹框里（12-06）iframe 先建好了，
    但「Credit card」那栏 aria-expanded=false，也要先点开"""
    button = _section(page, sections)
    frame = team_billing._frame_with(page, selector)
    if button is not None and (frame is None or button.get_attribute("aria-expanded") == "false"):
        human.click(ctx, button)
        for _ in range(30):
            ctx.sleep(0.3, 0.4)
            frame = team_billing._frame_with(page, selector)
            if frame is not None and button.get_attribute("aria-expanded") != "false":
                break
    if frame is None:
        raise RuntimeError(f"点开「{sections[0]}」后没找到 Stripe 的输入框（{selector}）")
    frame.locator(selector).wait_for(state="visible", timeout=20_000)
    return frame


def run(ctx):
    page = ctx.page
    if URL_PART not in page.url:
        raise RuntimeError(f"当前不在 Console 买额度那一页：{page.url}")
    last4 = fill_billing(ctx, page)
    return f"Console 买额度页：已填好账单地址和卡（末 4 位 {last4}）；没点 Buy credits"


def card_last4() -> str:
    """[console_billing] 那张卡的末 4 位（日志里只写这个）；没配返回 ''"""
    card = secrets_store.sections("").get("console_billing") or {}
    return re.sub(r"\D", "", card.get("card_number") or "")[-4:]


def fill_billing(ctx, page) -> str:
    """在买额度页上填账单地址和卡（不点 Buy credits），返回卡的末 4 位。console_topup（开team车里买额度那一步）也用它"""
    conf_all = secrets_store.sections("")
    conf = dict(conf_all.get("team_billing") or {})
    card = conf_all.get("console_billing") or {}
    missing = [f"[team_billing] {k}" for k in ADDRESS_NEED if not conf.get(k)] + \
              [f"[console_billing] {k}" for k in CARD_NEED if not card.get(k)]
    if missing:
        raise RuntimeError(f"config/secrets.ini 缺：{'、'.join(missing)}")
    conf.update({k: card[k] for k in CARD_NEED})
    cap = net_capture.attach(ctx.context, ctx.name)
    cap.mark("Console 买额度：填账单地址和卡")
    human.pause(ctx, "read")
    address = _frame(ctx, page, team_billing.ADDRESS_PROBE, ("Billing address",))
    team_billing.fill_address(ctx, address, conf)
    ctx.log(f"已填账单地址：{conf['name']}，{conf['address_line1']}, {conf['city']}, {conf['state']} {conf['postal_code']}")
    payment = _frame(ctx, page, team_billing.CARD_PROBE, ("Payment details", "Credit card"))
    team_billing.fill_card(ctx, payment, conf)
    last4 = re.sub(r"\D", "", conf["card_number"])[-4:]
    ctx.log(f"已填卡（末 4 位 {last4}）")
    return last4
