"""升级席位：管理员在组织设置页把 Team 的席位改成目标数量（最终的高级几个、标准几个），按页面上的确认购买。会真实扣款。

给「开team车」调用的子脚本，不写 TITLE，所以不出现在面板下拉框里。在管理员的浏览器里执行（要已登录、已订阅 Team）。
开team车有两个设置：开通席位（付款页订阅的数量）和升级席位（订阅后再改成的最终数量），两个都是目标数，
比如开通 1 高级 1 标准、升级 2 高级 0 标准（2026-12-05 用户定：「开通席位和升级席位 两个设置 设置的参数是最终的目标席位」）。

2026-12-05 和用户在 michelle.t@n3wwut.living 上一起走的（数据包在 logs/capture_michelle.t_n3wwut.living.jsonl）：
  1. 组织设置页 https://claude.ai/admin-settings/organization，「Team overview」里「Total seats」下面点「Manage」
     → 弹「Seat usage breakdown」（每种席位总数 / 已占 / 空着），底部「Add or change seats」
  2. 点「Add or change seats」→ 弹「Add or change seats」：每种席位一行（Standard 一行、Premium 一行），
     行里是「−」输入框「+」（按钮没有文字，aria-label = Decrease / Increase），右边是每月费用变化；底部「Cancel」「Next」。
     打开时页面拉 GET …/purchasable_seat_allocations（各种席位现在几个，min 0，没有上限）。
     每点一下 +/− 页面调一次 POST …/subscription/preview_seat_purchase?seat_journey_id=…
       请求 {"item_allocations": {"team_plan_standard_seat": 0, "team_plan_tier_1_seat": 2}} → 今天要付多少、按比例明细
  3. 点「Next」→ GET …/check_3ds_required（{"requires_3ds_verification": false}）→ 弹「Confirm changes」：
     Standard: 1 → 0、Premium: 1 → 2，New monthly total，按剩余天数的抵扣 / 补差，Total due today，付款方式（订阅时那张卡），
     一个必须勾的框「Confirm your purchase of additional user seats and acknowledge that Anthropic may invoice you」，
     按钮「Back」「Confirm & purchase」
  4. 勾上、点「Confirm & purchase」→ POST …/subscription/purchase_seats?seat_journey_id=…
       请求 {"item_allocations": {…目标数量…}, "client_attestation": {"hcaptcha_token": …}}（hCaptcha 是页面自己静默出的）
       返回 200 {"client_secret": null, "downgrade_scheduled_for": null, "entity": "us", "picked_member_account_uuids": null}
     随后页面重新拉 purchasable_seat_allocations / members_limit，数量已经是目标数；弹框回到「Seat usage breakdown」。
  那次：1 高级 1 标准 → 2 高级 0 标准，今天实付 $99.95（−$24.99 + $124.94），以后每月 $250 + 税。
  减少的席位那次是马上生效、当场抵扣的（页面数据里 reduction_behavior 写的是 scheduled_at_period_end，但确认页直接抵了）。

判成功：purchase_seats 返回 200、client_secret 是空的，并且随后页面拉到的数量就是目标数（返回里写了 downgrade_scheduled_for
的按「到期才减」算成功）。结果写进管理员身份的账号配置 team_seat_quantities（开team车从这里抄进队伍记录，成员加入按它算席位）。
可以重复执行：数量已经是目标数就什么都不点，直接算成功（不会重复扣款）。
不处理的情况（报错停下，不乱点）：要 3DS 验证、确认页显示的数量和目标对不上、返回 client_secret（要额外的支付确认）、弹了选图题。
"""

import json
import re
import time
from urllib.parse import urlsplit

import captcha_guard
import human
import net_capture
from identity_store import load_account, save_account

AUTO_OPEN = True
KEEP_OPEN = True
PARAMS = [
    {"name": "premium", "label": "升级后高级席位一共几个（目标数）", "type": "int", "default": 2, "min": 0},
    {"name": "standard", "label": "升级后标准席位一共几个（目标数）", "type": "int", "default": 0, "min": 0},
    {"name": "look_only", "label": "只看：打开改席位的对话框读出现在几个，然后点 Cancel，不改、不付款", "type": "bool", "default": False},
    # 2026-12-09 用户：「加一个按钮，升级席位。这个操作只是把普通席位升级为高级席位」——目标不用填，读出现在几个之后
    # 把标准席位全部换成高级席位（总数不变）；上面两个目标数这时不看
    {"name": "all_premium", "label": "把现在的标准席位全部升级成高级席位（总数不变；勾了就不看上面两个目标数）", "type": "bool", "default": False},
]

ORG_URL = "https://claude.ai/admin-settings/organization"
# 报错里带这几个字 = 不要重试（domain_fill.NO_RETRY_MARK，同一串字）：点了「Confirm & purchase」之后出的错（可能已经扣了钱），
# 以及要 3DS、确认页数量对不上这种重来也一样的。点确认之前出的错（对话框没弹出来、按钮没出现…）开team车会重跑这一步：
# 重跑时先读现在几个，已经是目标数就不付款，所以不会重复扣（12-05 用户：「把可以重试的步骤 都做好健壮性」）
NO_RETRY_MARK = "（不重试）"
MIN_SEATS = 2              # Team 方案最少 2 个席位（同 domain_fill.MIN_SEATS）
MAX_CLICKS = 60            # 点 +/− 最多这么多下（防止页面不动时一直点）
KINDS = (("standard", "Standard"), ("premium", "Premium"))
LABEL = {"standard": "标准", "premium": "高级"}
ROWS_JS = r"""(dlg) => {
    // 对话框里每个输入框属于哪一行：往上找，找到「只含 Standard 或只含 Premium」的那一层
    const out = [];
    for (const input of dlg.querySelectorAll('input')) {
        const r = input.getBoundingClientRect();
        if (r.width < 2 || r.height < 2) continue;
        let kind = '';
        for (let el = input.parentElement; el && el !== dlg; el = el.parentElement) {
            const t = el.innerText || '', s = /Standard/.test(t), p = /Premium/.test(t);
            if (s && p) break;
            if (s || p) { kind = s ? 'standard' : 'premium'; break; }
        }
        out.push({kind, value: input.value});
    }
    return out;
}"""


def _json(rec) -> dict:
    try:
        data = json.loads(rec.get("resp_body") or "{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def _api(part: str, method: str = "GET"):
    """匹配 claude.ai 上地址含 part 的接口请求"""
    return lambda r: (urlsplit(r["url"]).netloc == "claude.ai" and r["method"] == method and part in urlsplit(r["url"]).path)


def _last(cap, match, since: int):
    """抓包里第 since 条之后最后一条 match 为真的记录；没有返回 None"""
    cap.flush()
    hit = None
    for i, rec in enumerate(cap.records, cap.count - len(cap.records)):
        if i >= since and "url" in rec and match(rec):
            hit = rec
    return hit


def _visible(locator) -> bool:
    try:
        return locator.is_visible()
    except Exception:
        return False


def _wait(ctx, ok, seconds: float, what: str, page=None) -> None:
    deadline = time.monotonic() + seconds
    while not ok():
        if page is not None:
            captcha_guard.check(page, what)
        if time.monotonic() > deadline:
            raise RuntimeError(f"{seconds:.0f} 秒了还没等到：{what}")
        ctx.sleep(0.3, 0.4)


def _text(locator) -> str:
    try:
        return " ".join((locator.inner_text(timeout=3000) or "").split())
    except Exception:
        return ""


def _money(text: str, label: str) -> str:
    m = re.search(re.escape(label) + r"\s*(-?\$[\d,]+\.\d{2})", text)
    return m.group(1) if m else ""


def rows(dialog) -> dict:
    """改席位对话框里两行现在的数：{kind: (第几行, 现在的数)}。认不出两行就报错"""
    found = dialog.evaluate(ROWS_JS)
    out = {}
    for index, row in enumerate(found):
        if row["kind"] and row["kind"] not in out:
            out[row["kind"]] = (index, int(row["value"] or 0) if str(row["value"] or "0").isdigit() else -1)
    if set(out) != {"standard", "premium"}:
        raise RuntimeError(f"改席位对话框里认不出标准 / 高级两行（看到的：{found}）")
    return out


def run(ctx):
    all_premium = bool(ctx.param("all_premium", False))
    want = {"premium": int(ctx.param("premium", 2) or 0), "standard": int(ctx.param("standard", 0) or 0)}
    if not all_premium and (min(want.values()) < 0 or sum(want.values()) < MIN_SEATS):
        raise ValueError(f"目标席位不对：高级 {want['premium']} + 标准 {want['standard']}（Team 方案最少 {MIN_SEATS} 个）")
    page = ctx.page
    cap = net_capture.attach(ctx.context, ctx.name)
    cap.mark("升级席位：标准席位全部换成高级席位" if all_premium else f"升级席位到 高级 {want['premium']} + 标准 {want['standard']}")
    start = cap.count

    adjust = page.locator("[role=dialog]").filter(has_text="Adjusted seats").first
    breakdown = page.locator("[role=dialog]").filter(has_text="Seat usage breakdown").first
    if not _visible(adjust):
        if not _visible(breakdown):
            if page.url.split("?")[0].rstrip("/") != ORG_URL:
                page.goto(ORG_URL, timeout=60_000, wait_until="domcontentloaded")
            if "/login" in urlsplit(page.url).path:
                raise RuntimeError("管理员的登录已经失效（打开组织设置页被带到了登录页）")
            manage = page.get_by_role("button", name="Manage", exact=True).first
            manage.wait_for(state="visible", timeout=40_000)
            human.pause(ctx, "read")
            human.close_spotlight(ctx, ctx.log)
            human.click(ctx, manage)
            breakdown.wait_for(state="visible", timeout=20_000)
            ctx.log(f"已点「Total seats」下面的「Manage」：{_text(breakdown)[:160]}")
        human.pause(ctx, "look")
        human.click(ctx, breakdown.get_by_role("button", name="Add or change seats", exact=True).first)
        adjust.wait_for(state="visible", timeout=20_000)
    human.pause(ctx, "read")

    now = rows(adjust)
    before = {kind: value for kind, (_, value) in now.items()}
    if all_premium:
        want = {"premium": before["premium"] + before["standard"], "standard": 0}
        if sum(want.values()) < MIN_SEATS:
            raise RuntimeError(f"页面上读到的席位是高级 {before['premium']} 个、标准 {before['standard']} 个，不到 {MIN_SEATS} 个，没有动{NO_RETRY_MARK}")
    ctx.log(f"现在：高级 {before['premium']} 个、标准 {before['standard']} 个；目标：高级 {want['premium']} 个、标准 {want['standard']} 个")
    if ctx.param("look_only", False):
        human.click(ctx, adjust.get_by_role("button", name="Cancel", exact=True).first)
        _close(ctx, page, breakdown)
        return (f"只看：现在高级 {before['premium']} 个、标准 {before['standard']} 个（行：{now}）；"
                f"目标高级 {want['premium']}、标准 {want['standard']}；已点 Cancel，没有改、没有付款")
    if before == want:
        human.click(ctx, adjust.get_by_role("button", name="Cancel", exact=True).first)
        result = "本来就是目标数，没有改、没有付款"
        _save(ctx, want, before, "", "")
        _close(ctx, page, breakdown)
        return f"席位{result}（高级 {want['premium']} + 标准 {want['standard']}）"

    # 点 +/−：每一下都看着输入框里的数变了再点下一下
    since = cap.count
    for kind, label in KINDS:
        index, value = now[kind]
        clicks = 0
        while value != want[kind]:
            if clicks >= MAX_CLICKS:
                raise RuntimeError(f"{LABEL[kind]}席位点了 {MAX_CLICKS} 下还没到目标（现在 {value}）")
            name = "Increase" if value < want[kind] else "Decrease"
            button = adjust.locator(f"button[aria-label={name}]").nth(index)
            if not button.is_enabled():
                raise RuntimeError(f"{LABEL[kind]}席位的「{'+' if name == 'Increase' else '−'}」点不了（现在 {value}，目标 {want[kind]}）")
            human.click(ctx, button, before="tiny")
            clicks += 1
            old = value
            _wait(ctx, lambda: rows(adjust)[kind][1] != old, 8, f"{LABEL[kind]}席位的数字变化")
            value = rows(adjust)[kind][1]
        if clicks:
            ctx.log(f"{LABEL[kind]}席位：{before[kind]} → {value}（点了 {clicks} 下）")

    # 等页面按最后的数量算完一次价（Next 要等它）
    previewed = lambda: _last(cap, _api("/subscription/preview_seat_purchase", "POST"), since)
    _wait(ctx, lambda: (lambda r: r is not None and r.get("status") == 200)(previewed()), 20, "页面按新的席位数算价")
    preview = _json(previewed())
    human.pause(ctx, "read")
    next_button = adjust.get_by_role("button", name="Next", exact=True).first
    _wait(ctx, lambda: next_button.is_enabled(), 15, "「Next」能点")
    cap.mark("点 Next")
    since = cap.count
    human.click(ctx, next_button)

    confirm = page.locator("[role=dialog]").filter(has_text="Confirm changes").first
    confirm.wait_for(state="visible", timeout=30_000)
    three_ds = cap.wait_for(ctx, _api("/check_3ds_required"), timeout=10, since=since)
    if three_ds is not None and _json(three_ds).get("requires_3ds_verification"):
        raise RuntimeError("确认页之前查到这张卡要 3DS 验证，脚本不处理，没有付款（确认框还开着）" + NO_RETRY_MARK)
    text = _text(confirm)
    due, monthly = _money(text, "Total due today"), _money(text, "New monthly total")
    # 确认页上列出的数量要和目标一致（只列有变化的那几种）
    for kind, label in KINDS:
        m = re.search(label + r":\s*(\d+)\s*→\s*(\d+)", text)
        if m and int(m.group(2)) != want[kind]:
            raise RuntimeError(f"确认页上 {label} 是 {m.group(1)} → {m.group(2)}，和目标 {want[kind]} 对不上，没有付款{NO_RETRY_MARK}")
    ctx.log(f"确认页：今天实付 {due or '（没读到）'}，以后每月 {monthly or '（没读到）'}（页面算价返回的是 "
            f"{preview.get('total_in_minor_units', 0) / 100:.2f} {str(preview.get('currency') or '').upper()}）")

    box = confirm.get_by_role("checkbox").first
    if _visible(box) and not box.is_checked():
        human.pause(ctx, "read")
        human.click(ctx, box)
        _wait(ctx, lambda: box.is_checked(), 8, "勾上「Confirm your purchase…」")
    buy = confirm.get_by_role("button", name=re.compile(r"^\s*Confirm")).first
    _wait(ctx, lambda: buy.is_enabled(), 10, f"「{_text(buy) or 'Confirm & purchase'}」能点")
    human.pause(ctx, "look")
    cap.mark("点 Confirm & purchase（真实扣款）")
    since = cap.count
    try:
        return _purchase(ctx, page, cap, buy, since, want, before, due, monthly, breakdown)
    except Exception as e:
        if type(e).__name__ == "TaskCancelled" or NO_RETRY_MARK in str(e):
            raise
        # 点了确认购买之后出的错一律不重试：可能已经扣了钱（重跑虽然会先看数量，但别冒这个险）
        raise RuntimeError(f"{e}{NO_RETRY_MARK}") from e


def _purchase(ctx, page, cap, buy, since, want, before, due, monthly, breakdown) -> str:
    """点「Confirm & purchase」，等付款请求的结果、核对数量、存结果。返回整句结果"""
    human.click(ctx, buy)
    ctx.log(f"已点「{_text(buy) or 'Confirm & purchase'}」，等 purchase_seats 返回…")
    rec = cap.wait_for(ctx, _api("/subscription/purchase_seats", "POST"), timeout=90, since=since,
                       check=lambda: captcha_guard.check(page, "点 Confirm & purchase 后"))
    if rec is None:
        raise RuntimeError(f"90 秒内没等到 purchase_seats（可能卡在验证码），不知道有没有付款——去账单页看一眼；当前 {page.url}")
    body = (rec.get("resp_body") or "")[:300]
    ctx.log(f"purchase_seats -> {rec['status']} {body}")
    if rec["status"] != 200:
        raise RuntimeError(f"升级席位失败：{rec['status']} {body}")
    data = _json(rec)
    if data.get("client_secret"):
        raise RuntimeError("purchase_seats 返回了 client_secret（要额外的支付确认，比如 3DS），脚本不处理；去账单页看有没有付款")
    org = (re.search(r"/organizations/([0-9a-f-]{36})/", rec["url"]) or [None, ""])[1]
    scheduled = data.get("downgrade_scheduled_for")

    # 随后页面重新拉的席位数应该就是目标数
    def quantities():
        r = _last(cap, lambda x: _api("/purchasable_seat_allocations")(x) and x.get("status") == 200, since)
        if r is None:
            return None
        got = {}
        for item in _json(r).get("allocations") or []:
            tier = str(item.get("seat_tier") or "")
            got["standard" if "standard" in tier else "premium"] = int(item.get("current_quantity") or 0)
        return got
    try:
        _wait(ctx, lambda: quantities() is not None, 20, "页面重新拉席位数")
        got = quantities()
    except RuntimeError:
        got = None
    if got is not None and got != want and not scheduled:
        raise RuntimeError(f"付款请求成功了，但页面上的席位是 高级 {got.get('premium')} + 标准 {got.get('standard')}，和目标对不上")
    _save(ctx, want, before, due, org)
    _close(ctx, page, breakdown)
    return (f"席位已升级：高级 {before['premium']}→{want['premium']}、标准 {before['standard']}→{want['standard']}；"
            f"今天实付 {due or '（没读到）'}，以后每月 {monthly or '（没读到）'}"
            + (f"；减少的席位到 {scheduled} 才生效" if scheduled else "") + (f"；组织 {org}" if org else ""))


def _save(ctx, want: dict, before: dict, due: str, org: str) -> None:
    account = load_account(ctx.name)
    account["team_seat_quantities"] = {"premium": want["premium"], "standard": want["standard"],
                                       "before": dict(before), "paid": due, "org": org or account.get("team_org") or "",
                                       "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    save_account(ctx.name, account)


def _close(ctx, page, breakdown) -> None:
    """收起弹框（回到组织设置页本身），后面的步骤（配置 SSO）要在这个页面上点"""
    for _ in range(3):
        if not _visible(page.locator("[role=dialog]").first):
            return
        try:
            page.keyboard.press("Escape")
        except Exception:
            return
        ctx.sleep(0.4, 0.6)
