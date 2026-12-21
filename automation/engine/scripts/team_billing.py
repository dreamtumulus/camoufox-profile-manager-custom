"""建 Team 的付款页（/create/team/billing）：等加载完 → 刷新 1 次 → 选月付 → 调席位 → 填姓名、账单地址、卡。不点「Subscribe」。

席位（2026-11-30 用户定：3 个高级席位，在填表前选好）：点「Adjust seats」展开两行——Standard seats / Premium seats，
每行一个减号、一个数字框、一个加号。用加减号一下一下点到目标数（先加后减：总数不能低于 2，先减会被卡住）。
目标数：流程开始时设置的高级 / 标准席位数经参数 premium / standard 传进来；单独执行、没传时用
config/secrets.ini 的 [team_billing] 里的 seats_premium（默认 3）、seats_standard（默认 0）。

给域名流程调用的子脚本，不写 TITLE，所以不出现在面板下拉框里。接在「团队名 → Continue」后面。
姓名、账单地址从 config/secrets.ini 的 [team_billing] 读（name / country / address_line1 / address_line2 / city / state /
postal_code）。卡（2026-12-01 起）从卡号管理里取（card_store，面板上的「卡号管理」）：参数 card 给了卡的编号就用那张
（订阅流程挑好了传进来的），没给就自动取第一张能用的；卡号管理里一张卡都没有时，照旧用 [team_billing] 里的
card_number / card_exp / card_cvc。卡的三项没填齐时只填姓名地址，不碰卡的输入框。
卡的信息不进日志（只打印末 4 位）。

地址：在 Address 框里敲门牌街道，等 Stripe 弹出地址联想，点对得上的那一条，城市 / 州 / 邮编由它自动带出；
联想里没有对得上的、或者点了却没带出来的，逐项手填。不管哪条路，填完都和配置逐项核对，不对的补填。

页面结构（2026-11-30 看的）：计费周期是页面自己的两个单选；姓名地址、卡分别在两个 Stripe 的 iframe 里，
输入框 id 是 billingAddress-*Input 和 payment-*Input。
"""

import random
import re

import card_store
import human
import net_capture
import secrets_store

AUTO_OPEN = False
PARAMS = [
    {"name": "reload", "label": "进页面加载完后先刷新 1 次", "type": "bool", "default": True},
    {"name": "premium", "label": "开通几个高级席位（-1 = 没指定）", "type": "int", "default": -1, "min": -1},
    {"name": "standard", "label": "开通几个标准席位（-1 = 没指定）", "type": "int", "default": -1, "min": -1},
    {"name": "card", "label": "用卡号管理里的哪张卡（卡的编号，不是卡号；留空 = 自动取第一张能用的）", "type": "text", "default": ""},
]

SECTION = "team_billing"
URL_PART = "/create/team/billing"
ADDRESS_PROBE = "#billingAddress-nameInput"
CARD_PROBE = "#payment-numberInput"
LOAD_TIMEOUT = 60
SUGGEST_WAIT = 4   # 敲完地址等联想下拉出来的秒数
AUTOFILL_WAIT = 3  # 点了联想项后，等城市 / 邮编被自动带出来的秒数
MAPS_WAIT = 5     # 敲地址之前，等地址联想的库加载的秒数


def _frame_with(page, selector: str):
    """页面里含有这个元素的那个 frame（Stripe 的 iframe 名字每次都变，只能按内容找）；没有返回 None"""
    for frame in page.frames:
        try:
            if frame.locator(selector).count():
                return frame
        except Exception:
            pass
    return None


def wait_loaded(ctx):
    """等付款页加载完：Subscribe 按钮出来、两个 Stripe 表单都渲染好。返回（地址 frame, 卡 frame）"""
    page = ctx.page
    page.get_by_role("button", name="Subscribe", exact=True).wait_for(state="visible", timeout=LOAD_TIMEOUT * 1000)
    waited = 0.0
    while True:
        address, card = _frame_with(page, ADDRESS_PROBE), _frame_with(page, CARD_PROBE)
        if address and card:
            try:
                if address.locator(ADDRESS_PROBE).is_visible() and card.locator(CARD_PROBE).is_visible():
                    return address, card
            except Exception:
                pass
        if waited > LOAD_TIMEOUT:
            raise RuntimeError(f"{LOAD_TIMEOUT} 秒了付款表单还没加载出来")
        ctx.sleep(0.5, 0.6)
        waited += 0.55


RELOAD_TRIES = 3
ABORTED = ("NS_BINDING_ABORTED", "interrupted by another navigation", "frame was detached", "NS_ERROR_NET", "Timeout")
PRICING_FAILED = re.compile(r"couldn.t load pricing", re.I)


def pricing_failed(page) -> bool:
    """页面上是不是写着「We couldn't load pricing. Check your connection and try again.」（价格接口没连上）"""
    try:
        return bool(PRICING_FAILED.search(page.evaluate("() => document.body.innerText") or ""))
    except Exception:
        return False


def reload_loaded(ctx, reload: bool = True):
    """（刷新 1 次 →）等付款表单加载好，返回（地址 frame, 卡 frame）。网络抖一下不算错，自己再来：
    刷新被打断 / 超时 → 再刷新；页面写着价格没加载出来 → 点 Retry，还不行再刷新。一共试 RELOAD_TRIES 轮。
    2026-12-02 14:09 lucasbarnes530@uh8e0r.lol（管理员走代理）：刷新时代理卡了 20 秒，Page.reload 报
    NS_BINDING_ABORTED，页面停在「We couldn't load pricing」，原来这样就整条流程停了。"""
    page = ctx.page
    last = ""
    for attempt in range(1, RELOAD_TRIES + 1):
        if reload or attempt > 1:
            try:
                page.reload(timeout=60_000)
            except Exception as exc:
                last = str(exc).splitlines()[0]
                if not any(k in last for k in ABORTED):
                    raise
                ctx.log(f"刷新被打断了（{last[:80]}），第 {attempt}/{RELOAD_TRIES} 次；等页面自己加载…")
                ctx.sleep(2.0, 3.0)
        try:
            frames = wait_loaded(ctx)
        except Exception as exc:
            last = str(exc).splitlines()[0]
            ctx.log(f"付款表单没加载出来（{last[:80]}），第 {attempt}/{RELOAD_TRIES} 次，再刷新")
            continue
        for _ in range(3):
            if not pricing_failed(page):
                return frames
            retry = page.get_by_role("button", name="Retry", exact=True)
            if not retry.count():
                break
            ctx.log("页面说价格没加载出来（网络问题），点 Retry")
            human.click(ctx, retry.first)
            ctx.sleep(3.0, 4.0)
        if not pricing_failed(page):
            return wait_loaded(ctx)
        last = "页面一直是 We couldn't load pricing"
        ctx.log(f"点了 Retry 价格还是没出来，第 {attempt}/{RELOAD_TRIES} 次，再刷新")
    raise RuntimeError(f"付款页刷新了 {RELOAD_TRIES} 轮都没加载好（{last}）：这个窗口的网络（代理）不通，没有填表")


def choose_monthly(ctx) -> None:
    page = ctx.page
    card = page.locator("label, [role=radio]").filter(has_text=re.compile(r"^\s*Monthly")).first
    radio = page.locator("input[type=radio]").first       # 第一个单选是 Monthly，第二个是 Annually
    if not radio.is_checked():
        human.click(ctx, card)
        ctx.sleep(0.5, 0.8)
    if not radio.is_checked():
        raise RuntimeError("月付没选上")


SEAT_KINDS = (("premium", "高级"), ("standard", "标准"))
SEAT_DEFAULTS = {"premium": 3, "standard": 0}


def seat_targets(conf: dict) -> dict:
    """配置里要的席位数 {"premium": n, "standard": n}；没写用默认值（3 个高级、0 个标准）"""
    out = {}
    for kind, label in SEAT_KINDS:
        raw_value = str(conf.get(f"seats_{kind}", "") or "").strip()
        if raw_value and not raw_value.isdigit():
            raise RuntimeError(f"[{SECTION}] 里 seats_{kind} 要写数字，现在是「{raw_value}」")
        out[kind] = int(raw_value) if raw_value else SEAT_DEFAULTS[kind]
    if sum(out.values()) < 2:
        raise RuntimeError(f"席位总数不能少于 2（Team 方案的下限），现在配的是 {out}")
    return out


def set_seats(ctx, want: dict) -> str:
    """把两种席位调到目标数，返回页面上的小计文字。调不到（按钮点不动）就报错"""
    page = ctx.page
    group = {kind: page.locator(f"[data-testid=team-create-seats-{kind}]").first for kind, _ in SEAT_KINDS}
    if not group["premium"].is_visible():
        human.click(ctx, page.get_by_role("button", name="Adjust seats", exact=True))
        group["premium"].wait_for(state="visible", timeout=15_000)
        ctx.sleep(0.4, 0.8)

    def now(kind: str) -> int:
        return int(re.sub(r"\D", "", group[kind].locator("input").first.input_value()) or 0)

    names = dict(SEAT_KINDS)
    before = {kind: now(kind) for kind in want}
    # 先处理要加的，再处理要减的：总数有下限 2，先减会被卡住
    for kind in sorted(want, key=lambda k: want[k] - before[k], reverse=True):
        for _ in range(80):
            current = now(kind)
            if current == want[kind]:
                break
            which = "plus" if current < want[kind] else "minus"
            # 12-02 下午页面改版：加减号没有 data-testid 了，变成 aria-label="Increase" / "Decrease"，
            # 点不了时是 aria-disabled="true"（原来是 disabled）。两种写法都认
            label = "Increase" if which == "plus" else "Decrease"
            button = group[kind].locator(f"[data-testid=team-create-seats-{which}], button[aria-label={label}]").first
            if button.get_attribute("aria-disabled", timeout=10_000) == "true" or button.is_disabled():
                raise RuntimeError(f"{names[kind]}席位现在是 {current} 个，要调到 {want[kind]} 个，但{'加' if which == 'plus' else '减'}号点不了")
            human.click(ctx, button, before="tiny")
            for _ in range(15):          # 等数字变过来再点下一下
                if now(kind) != current:
                    break
                ctx.sleep(0.1, 0.15)
        else:
            raise RuntimeError(f"{names[kind]}席位点了很多下还没到 {want[kind]} 个（现在 {now(kind)}）")
    got = {kind: now(kind) for kind in want}
    if got != want:
        raise RuntimeError(f"席位没调对：要 {want}，现在 {got}")
    # 等价格重新算出来再读：每点一下加减号页面都要向服务器问一次价，最后一次的结果回来之前页面上还是上一步的金额。
    # 12-01 出过：固定等 0.7~1 秒就读，读到的是「高级 3 + 标准 2」那一步的 $425，其实随后就变成了 $375
    #（实际扣的是 $375，只是日志里写错了）。所以改成等金额连着三次读到都一样（约 1 秒没再变），最多等 6 秒
    def read() -> str:
        text = page.evaluate("() => document.body.innerText")
        money = re.search(r"Total due today\s*(\$[\d,.]+)", text) or re.search(r"Subtotal\s*(\$[\d,.]+)", text)
        return money.group(1) if money else ""

    ctx.sleep(0.5, 0.7)
    last, same = read(), 1
    for _ in range(16):
        if same >= 3:
            break
        ctx.sleep(0.33, 0.4)
        current = read()
        last, same = current, (same + 1 if current == last else 1)
    return last or "（没读到金额）"


def _type(ctx, box, text: str) -> None:
    """Stripe 的输入框要一个字一个字敲（它按键盘事件做格式化和校验）"""
    box.wait_for(state="visible", timeout=15_000)
    # 12-02 提速：点进去、有字先清掉，然后每个字隔 30~60 毫秒敲（原来用 human.type，每个字 45~130 毫秒还带随机停顿，
    # 光卡号那 23 位就要七八秒）。敲完各处照旧会核对填的对不对
    human.click(ctx, box)
    try:
        if box.input_value():
            box.press("Control+A")
            box.press("Delete")
    except Exception:
        pass
    box.press_sequentially(str(text), delay=random.randint(30, 60))
    ctx.sleep(0.08, 0.15)


def select_state(ctx, select, want: str) -> None:
    """选州：配置里写缩写（CA）或全名（California）都行，按下拉框里实际的选项去对"""
    options = select.evaluate("e => [...e.options].map(o => [o.value, o.text.trim()])")
    low = want.strip().lower()
    hit = next((o for o in options if low in (o[0].lower(), o[1].lower())), None)
    if hit is None:
        shown = "、".join(f"{v}={t}" for v, t in options[:8])
        raise RuntimeError(f"州下拉框里没有「{want}」（前几个选项：{shown}）")
    if select.input_value() == hit[0]:
        return                               # 地址联想已经选好了
    human.select(ctx, select, hit[0])
    ctx.sleep(0.4, 0.7)
    if select.input_value() != hit[0]:       # 直接选没生效时，像人一样聚焦后敲名字、回车
        select.focus()
        select.press_sequentially(hit[1], delay=80)
        select.press("Enter")
        ctx.sleep(0.4, 0.7)
    if select.input_value() != hit[0]:
        raise RuntimeError(f"州没选上（要选 {hit[1]}，现在是 {select.input_value()!r}）")


def wait_autocomplete_ready(ctx) -> None:
    """等 Stripe 把 Google 地址联想的库加载好（页面里会多一个 GoogleMaps.html 的 iframe）。
    11-30 实测：刷新后它比表单晚好几秒才到，走代理更慢；在它之前敲地址不会弹联想。等不到也不报错，照常往下走"""
    waited = 0.0
    while waited < MAPS_WAIT:
        if any("GoogleMaps" in (f.url or "") for f in ctx.page.frames):
            ctx.sleep(0.6, 0.8)      # iframe 出来后库本身还要一点时间初始化
            return
        ctx.sleep(0.5, 0.5)
        waited += 0.5
    ctx.log(f"{MAPS_WAIT} 秒了地址联想的库还没加载，先填着看")


def pick_suggestion(ctx, conf: dict, line1=None) -> bool:
    """地址框敲完会弹出地址联想（在另一个 Stripe iframe 里）。点和配置对得上的那一条，
    城市 / 州 / 邮编就由它自动填好（11-30 用户提示的做法）。没有对得上的返回 False，由调用方手填。
    12-01 出过一次卡住：下拉框开着、对得上的那一条也在，鼠标点它一直点不动，这一步干等了 100 秒（平时全程 34 秒）。
    所以鼠标只试 4 秒，点不动就改用键盘：在地址框里按方向键移到那一条、回车选中（给了 line1 才能用键盘）"""
    page = ctx.page
    want = [conf["address_line1"].lower(), conf["city"].lower(), conf["state"].lower()]
    waited = 0.0
    while waited < SUGGEST_WAIT:
        frame = _frame_with(page, "li[role=option].p-DropdownItem")
        if frame is not None:
            options = frame.locator("li[role=option].p-DropdownItem")
            for i in range(options.count()):
                item = options.nth(i)
                try:
                    text = " ".join(item.inner_text().lower().replace(",", " ").split())
                    # 联想项形如「201 Spectrum Center Drive Irvine, CA, USA」：门牌街道、城市、州缩写都要对上
                    if item.is_visible() and text.startswith(want[0]) and want[1] in text and f" {want[2]} " in f" {text} ":
                        try:
                            human.move_to(ctx, item)
                            item.click(timeout=2500)
                        except Exception as e:
                            if line1 is None:
                                raise
                            ctx.log(f"地址联想那一条鼠标点不动（{type(e).__name__}），改用键盘选第 {i + 1} 条")
                            for _ in range(i + 1):
                                line1.press("ArrowDown")
                                ctx.sleep(0.15, 0.25)
                            line1.press("Enter")
                        return True
                except Exception:
                    pass
        ctx.sleep(0.4, 0.5)
        waited += 0.45
    return False


def fill_address(ctx, frame, conf: dict) -> None:
    name = frame.locator("#billingAddress-nameInput")
    line1 = frame.locator("#billingAddress-addressLine1Input")
    line2 = frame.locator("#billingAddress-addressLine2Input")
    city = frame.locator("#billingAddress-localityInput")
    state = frame.locator("#billingAddress-administrativeAreaInput")
    postal = frame.locator("#billingAddress-postalCodeInput")

    _type(ctx, name, conf["name"])
    country = frame.locator("#billingAddress-countryInput")
    if country.input_value() != conf["country"]:
        country.select_option(conf["country"])
        ctx.sleep(0.5, 0.8)

    # 地址不用联想，自己一项一项填（12-02 用户：「又卡在地址这里 team也有一样的问题 优化它 不选择 自己填」）。
    # 原来是敲完门牌等 Google 的地址联想弹出来、点对得上的那条：联想的库加载慢、下拉偶尔点不动，卡过好几次，
    # 光等它就要十来秒。现在敲完门牌把弹出来的下拉收掉，城市、州、邮编直接填
    # 12-02 用户又定：「地址还是先选择 卡住在再填写」——先试联想（点对得上的那条，城市 / 州 / 邮编自动带出，最快），
    # 但每一环都只等几秒：联想的库 MAPS_WAIT 秒没加载、下拉 SUGGEST_WAIT 秒没弹出对得上的、点完 AUTOFILL_WAIT 秒没带出来，
    # 就不等了，把下拉收掉，下面逐项自己填。最坏多花十来秒，不会再卡住
    wait_autocomplete_ready(ctx)
    _type(ctx, line1, conf["address_line1"])
    if pick_suggestion(ctx, conf, line1):
        filled, waited = False, 0.0
        while waited < AUTOFILL_WAIT:
            ctx.sleep(0.25, 0.3)
            waited += 0.28
            if city.input_value().strip() and postal.input_value().strip():
                filled = True
                break
        ctx.log(f"已点地址联想，自动带出：{city.input_value()} | {state.input_value()} | {postal.input_value()}" if filled
                else f"点了地址联想，但 {AUTOFILL_WAIT} 秒内城市 / 邮编没带出来，改成逐项自己填")
    else:
        ctx.log("地址联想没弹出对得上的一项，逐项自己填")
    for _ in range(2):
        if line1.get_attribute("aria-expanded") == "true":
            line1.press("Escape")
        ctx.sleep(0.2, 0.3)

    # 联想带出来的和配置核对一遍，不一样或没带出来的补填
    if line1.input_value().strip().lower() != conf["address_line1"].strip().lower():
        _type(ctx, line1, conf["address_line1"])
        line1.press("Escape")        # 重敲会再弹一次联想，这回直接收掉
        ctx.sleep(0.4, 0.7)
    city.wait_for(state="visible", timeout=15_000)
    if conf.get("address_line2") and line2.input_value().strip() != conf["address_line2"].strip():
        _type(ctx, line2, conf["address_line2"])
    if city.input_value().strip().lower() != conf["city"].strip().lower():
        _type(ctx, city, conf["city"])
    state.wait_for(state="visible", timeout=15_000)
    select_state(ctx, state, conf["state"])
    if not postal.input_value().strip().startswith(conf["postal_code"].strip()):   # 联想可能带出 92618-1234 这种 9 位的
        _type(ctx, postal, conf["postal_code"])
    if line1.get_attribute("aria-expanded") == "true":      # 填别的框时下拉又冒出来的话收掉，免得挡住后面的卡号框
        line1.press("Escape")

    got = {"name": name.input_value(), "address_line1": line1.input_value(), "city": city.input_value()}
    wrong = {k: v for k, v in got.items() if v.strip().lower() != conf[k].strip().lower()}
    if not postal.input_value().strip().startswith(conf["postal_code"].strip()):
        wrong["postal_code"] = postal.input_value()
    if wrong:
        raise RuntimeError(f"账单地址没填对：{wrong}")


def fill_card(ctx, frame, conf: dict) -> None:
    number = re.sub(r"\D", "", conf["card_number"])
    exp = re.sub(r"\D", "", conf["card_exp"])
    if len(exp) == 6:                # MM/YYYY → MMYY
        exp = exp[:2] + exp[4:]
    if not (12 <= len(number) <= 19) or len(exp) != 4 or not conf["card_cvc"].isdigit():
        raise RuntimeError("[team_billing] 里卡的格式不对：card_number 要 12~19 位数字，card_exp 要 MM/YY，card_cvc 要数字")
    # 卡号用鼠标点进去敲；有效期、安全码不再各用鼠标点一次（每次移鼠标加停顿要两三秒，12-02 用户：
    # 「输入卡号 到 日期 到 验证码 延迟比较高」），直接把焦点落到框上接着敲——和人填完卡号顺手往下敲一样
    _type(ctx, frame.locator("#payment-numberInput"), number)
    for selector, text in (("#payment-expiryInput", exp), ("#payment-cvcInput", conf["card_cvc"])):
        box = frame.locator(selector)
        box.wait_for(state="visible", timeout=15_000)
        box.focus()
        if box.input_value():
            box.press("Control+A")
            box.press("Delete")
        box.press_sequentially(str(text), delay=random.randint(30, 60))
        ctx.sleep(0.08, 0.15)
    for selector, digits in (("#payment-expiryInput", exp), ("#payment-cvcInput", conf["card_cvc"])):
        got = re.sub(r"\D", "", frame.locator(selector).input_value())
        if got != digits:
            raise RuntimeError(f"卡的{'有效期' if 'expiry' in selector else '安全码'}没填对：框里是 {len(got)} 位，应该是 {len(digits)} 位")
    typed = re.sub(r"\D", "", frame.locator("#payment-numberInput").input_value())
    if typed != number:
        raise RuntimeError(f"卡号没填对：框里是 {len(typed)} 位，应该是 {len(number)} 位")


US_ZIP = re.compile(r"(?<!\d)\d{5}(?:-\d{4})?(?!\d)")


def clean_postal(country: str, postal: str) -> str:
    """美国地址的邮编只留 ZIP 本身：配置里常被连着州缩写一起填（「CA 90040」），Stripe 不认，Subscribe 一直是灰的
    （2026-12-09 第一次真跑就卡在这，第 7 步等 30 秒超时）。别的国家原样返回；美国但找不出 5 位 ZIP 就报错"""
    postal = str(postal or "").strip()
    if str(country or "").strip().upper() != "US":
        return postal
    found = US_ZIP.search(postal)
    if not found:
        raise RuntimeError(f"账单地址的邮编「{postal}」不是美国邮编（要 5 位数字，比如 90040）：到流程配置 →「母号付款」改")
    return found.group(0)


def form_problems(ctx, address, card) -> list:
    """Stripe 两个表单里被标成不合格的项（aria-invalid）和框下面的提示。空 = 都认了"""
    out = []
    for frame in (address, card):
        if frame is None:
            continue
        try:
            out += frame.evaluate("""() => {
                const rows = [];
                for (const el of document.querySelectorAll('input, select')) {
                    if (el.getAttribute('aria-invalid') !== 'true') continue;
                    const label = (el.getAttribute('aria-label') || el.getAttribute('autocomplete') || el.id || el.name || '').trim();
                    const hint = document.getElementById((el.getAttribute('aria-describedby') || '').split(' ')[0] || '');
                    rows.push(label + (hint && hint.innerText ? '（' + hint.innerText.trim() + '）' : ''));
                }
                for (const el of document.querySelectorAll('.p-FieldError, [role=alert]')) {
                    const text = (el.innerText || '').trim();
                    if (text && !rows.some(r => r.includes(text))) rows.push(text);
                }
                return rows;
            }""")
        except Exception:  # noqa: BLE001 - 读不到不算错
            continue
    return list(dict.fromkeys(str(x)[:120] for x in out if x))


def check_ready(ctx, address, card) -> None:
    """填完之后 Subscribe 要变成能点的。还是灰的 = Stripe 不认表单里的某一项：在这里说清楚是哪项，
    不要留到下一步去点一个点不动的按钮（那边只会报「click element is not enabled」）"""
    button = ctx.page.get_by_role("button", name="Subscribe", exact=True)
    card.locator("#payment-cvcInput").press("Tab")       # 焦点离开最后一个框，Stripe 才校验它
    waited = 0.0
    while waited < 8:
        try:
            if button.is_enabled():
                return
        except Exception:  # noqa: BLE001
            pass
        ctx.sleep(0.4, 0.5)
        waited += 0.45
    problems = form_problems(ctx, address, card)
    raise RuntimeError("付款表单填完了，但 Subscribe 还是灰的，没有扣款。"
                       + (f"Stripe 不认这几项：{'；'.join(problems)}" if problems
                          else "表单里没有标红的项（可能是卡号 / 地址被 Stripe 判成不完整）")
                       + "。到流程配置 →「母号付款」核对账单地址和卡")


def run(ctx):
    page = ctx.page
    if URL_PART not in page.url:
        raise RuntimeError(f"当前不在付款页：{page.url}")
    conf = secrets_store.sections("")[SECTION] if SECTION in secrets_store.sections("") else {}
    need = ("name", "country", "address_line1", "city", "state", "postal_code")
    missing = [k for k in need if not conf.get(k)]
    if missing:
        raise RuntimeError(f"config/secrets.ini 的 [{SECTION}] 缺：{'、'.join(missing)}")
    conf = dict(conf)
    postal = clean_postal(conf["country"], conf["postal_code"])
    if postal != conf["postal_code"].strip():
        ctx.log(f"邮编「{conf['postal_code']}」里只有 {postal} 是邮编，按 {postal} 填")
        conf["postal_code"] = postal
    card_id = str(ctx.param("card", "") or "").strip()
    if card_id or card_store.managed():
        # 卡号管理里有卡：只用那里的卡，不再回头用 [team_billing] 里那张（免得关掉的卡又被用上）
        picked = card_store.get(card_id) if card_id else card_store.pick()
        if picked is None:
            raise RuntimeError(f"卡号管理里没有编号 {card_id} 的卡（可能刚被删了）" if card_id
                               else f"卡号管理里没有能用的卡：{card_store.why_none()}")
        conf.update(card_number=picked["number"], card_exp=picked["exp"], card_cvc=picked["cvc"])
        ctx.log(f"用卡号管理里的卡：{card_store.describe(picked)}")
    has_card = all(conf.get(k) for k in ("card_number", "card_exp", "card_cvc"))
    seats = seat_targets(conf)
    premium, standard = int(ctx.param("premium", -1)), int(ctx.param("standard", -1))
    if premium >= 0 or standard >= 0:    # 流程开始时设置了席位：两种各开几个都以它为准（没给的那种算 0）
        seats = {"premium": max(premium, 0), "standard": max(standard, 0)}
        if sum(seats.values()) < 2:
            raise RuntimeError(f"Team 方案最少 2 个席位，现在要开高级 {seats['premium']} 个 + 标准 {seats['standard']} 个")

    cap = net_capture.attach(ctx.context, ctx.name)
    wait_loaded(ctx)
    ctx.log("付款页加载完成")
    if ctx.param("reload", True):
        cap.mark("刷新付款页")
        ctx.sleep(0.5, 0.9)
    address, card = reload_loaded(ctx, bool(ctx.param("reload", True)))
    ctx.sleep(1.0, 1.5)              # Stripe 表单刚出来时还在初始化，稍等再动
    human.pause(ctx, "read")         # 看一眼价格和订单
    human.wander(ctx)

    cap.mark("选月付、调席位、填账单信息")
    choose_monthly(ctx)
    ctx.log("已选月付（Monthly）")
    total = set_seats(ctx, seats)        # 填表之前先把席位选好
    ctx.log(f"席位已调好：高级 {seats['premium']} 个、标准 {seats['standard']} 个；今日应付 {total}")
    fill_address(ctx, address, conf)
    ctx.log(f"已填姓名 {conf['name']}、地址 {conf['address_line1']}, {conf['city']}, {conf['state']} {conf['postal_code']}")
    if not has_card:
        return (f"已刷新、选月付、席位高级 {seats['premium']} 标准 {seats['standard']}（今日应付 {total}）、填好姓名和地址；"
                f"[{SECTION}] 里卡的信息还没填，卡没填，没点 Subscribe")
    cap.mark("填卡")
    fill_card(ctx, card, conf)
    last4 = re.sub(r"\D", "", conf["card_number"])[-4:]
    ctx.log(f"已填卡（末 4 位 {last4}）")
    check_ready(ctx, address, card)
    return (f"已刷新、选月付、席位高级 {seats['premium']} 标准 {seats['standard']}（今日应付 {total}）、"
            f"填好姓名、地址和卡（末 4 位 {last4}）；没点 Subscribe")
