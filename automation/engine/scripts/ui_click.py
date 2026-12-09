"""通用的一步：在当前页面点一个按钮 / 卡片 / 链接（按显示的文字找），然后按数据包汇报结果。

给域名流程调用的子脚本，不写 TITLE，所以不出现在面板下拉框里。只对已经打开的浏览器执行。
点完等页面落定，记下这期间 claude.ai 的写请求（POST / PUT / PATCH / DELETE）和状态码，有 4xx / 5xx 就算失败。

参数：
    text   要点的元素上显示的文字（开头匹配，比如「With my team」能匹配到带说明文字的整张卡片）
    role   元素类型：button（默认）/ link / checkbox / radio / tab / menuitem / option；填 text 表示不管类型、按文字找
           填 css 表示 text 里写的是 CSS 选择器（没有文字的图标按钮、要按 data-testid 找的元素用）
    exact  勾上 = 文字要完全一样
    wait   点完最多等几秒让请求和页面切换落定
"""

import re
from urllib.parse import urlsplit

import human
import net_capture

AUTO_OPEN = False
PARAMS = [
    {"name": "text", "label": "要点的元素上的文字", "type": "text", "default": "", "required": True},
    {"name": "role", "label": "元素类型（button / link / checkbox / radio / tab / menuitem / option / text）", "type": "text", "default": "button"},
    {"name": "exact", "label": "文字要完全一样", "type": "bool", "default": False},
    {"name": "wait", "label": "点完最多等几秒", "type": "int", "default": 15},
    {"name": "on_url", "label": "点之前页面地址里要有这段（留空不查）", "type": "text", "default": ""},
    {"name": "expect_url", "label": "点完页面地址里要有这段（留空不查）", "type": "text", "default": ""},
    {"name": "expect_text", "label": "点完页面上要出现的按钮文字（留空不查；地址不变、只是冒出下一组选项时用）", "type": "text", "default": ""},
    {"name": "skip_if_url", "label": "页面地址里已经有这段就不点了、直接算做完（留空不管）", "type": "text", "default": ""},
]

WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")


def find(page, text: str, role: str, exact: bool):
    if role == "css":            # text 填的是 CSS 选择器（比如 [data-testid=user-menu-button]），不按文字找
        return page.locator(text).first
    if role == "text":
        return page.get_by_text(text, exact=exact).first
    name = text if exact else re.compile(r"^\s*" + re.escape(text))
    return page.get_by_role(role, name=name, exact=exact if exact else None).first


def writes_since(cap, since: int) -> list:
    """since 之后发给 claude.ai 的写请求"""
    start = cap.count - len(cap.records)
    return [r for i, r in enumerate(cap.records, start)
            if i >= since and r["method"] in WRITE_METHODS and urlsplit(r["url"]).netloc == "claude.ai"]


HARMLESS_FAILS = ("only supports monthly billing", "discounted_yearly")   # 响应里有这些字的失败请求不算失败，见 click_and_report
TICK = 0.25      # 每隔这么久看一眼（原来 1 秒看一次，光是凑整就白等不少）


def click_and_report(ctx, text: str, role: str = "button", exact: bool = False, wait: int = 15, done=None) -> tuple[list, bool]:
    """点一下并等页面落定。返回（这期间的写请求, 被点的元素是否已经不在页面上）；有请求失败抛异常。
    done：一个函数，页面已经到了下一屏就返回真。给了就以它为准——它一为真，再等半秒把紧跟着的请求收进来就返回；
    没给才用老办法：数「连着几秒没有新请求」"""
    page = ctx.page
    target = find(page, text, role, exact)
    target.wait_for(state="visible", timeout=30_000)
    cap = net_capture.attach(ctx.context, ctx.name)
    cap.mark(f"点「{text}」")
    since = cap.count
    human.pause(ctx, "read")        # 新的一屏，先读一下再找要点的东西
    human.click(ctx, target)
    ctx.log(f"已点「{text}」，看后续请求…")

    gone, waited, quiet, reached = False, 0.0, 0.0, None
    while waited < wait:
        before = cap.count
        ctx.sleep(TICK, TICK)
        waited += TICK
        cap.flush()
        try:
            gone = not target.is_visible()
        except Exception:
            gone = True
        quiet = quiet + TICK if cap.count == before else 0.0
        if done is not None:
            try:
                ok = bool(done())
            except Exception:        # 页面正在跳转，读不了
                ok = False
            if ok:
                reached = waited if reached is None else reached
                if waited - reached >= 0.5:      # 到了下一屏，再等半秒收请求
                    break
            continue
        if gone and quiet >= 1.0:    # 元素没了、又连着 1 秒没有新请求，认为落定了
            break
        if quiet >= 3 and waited >= 4:   # 元素还在（只是选中了）：连着 3 秒没动静也算落定，不干等满
            break
    writes = writes_since(cap, since)
    for r in writes:
        ctx.log(f"  {r['status']} {r['method']} {urlsplit(r['url']).path[:90]}  {(r.get('resp_body') or '')[:140]}")
    bad = [r for r in writes if r["status"] >= 400]
    # 页面自己顺手发的、被拒了也不碍事的请求不算失败。现在只有一种：.org 域名被套用公益价（Nonprofit pricing）时，
    # 页面照例问一次年付价，服务器回 400「Nonprofit Teams pricing only supports monthly billing」——我们本来就只用月付
    # （12-02 info@art-go-notes.org：页面已经正常进了付款页，却因为这个 400 被判成失败）
    harmless = [r for r in bad if any(mark in (r.get("resp_body") or "") for mark in HARMLESS_FAILS)]
    for r in harmless:
        ctx.log(f"  （上面这个 {r['status']} 不碍事，不算失败：{urlsplit(r['url']).path[:60]}）")
    bad = [r for r in bad if r not in harmless]
    if bad:
        raise RuntimeError(f"点「{text}」后有请求失败：{bad[0]['status']} {bad[0]['method']} {urlsplit(bad[0]['url']).path} "
                           f"{(bad[0].get('resp_body') or '')[:200]}")
    return writes, gone


def run(ctx):
    text = str(ctx.param("text") or "").strip()
    if not text:
        raise ValueError("没给要点的文字")
    on_url, expect_url = str(ctx.param("on_url") or "").strip(), str(ctx.param("expect_url") or "").strip()
    skip_if_url = str(ctx.param("skip_if_url") or "").strip()
    if skip_if_url and skip_if_url in ctx.page.url:
        return f"页面已经在 …{skip_if_url}…（{ctx.page.url.split('?')[0]}），不用点「{text}」，跳过"
    if on_url and on_url not in ctx.page.url:
        raise RuntimeError(f"要点「{text}」，但当前页面不对：{ctx.page.url}（应该在 …{on_url}…）")
    expect_text = str(ctx.param("expect_text") or "").strip()
    done = None
    if expect_url:
        done = lambda: expect_url in ctx.page.url
    elif expect_text:
        done = lambda: find(ctx.page, expect_text, "button", False).is_visible()
    writes, gone = click_and_report(ctx, text, str(ctx.param("role") or "button").strip() or "button",
                                    bool(ctx.param("exact", False)), int(ctx.param("wait", 15) or 15), done)
    if expect_text and not expect_url and not done():
        raise RuntimeError(f"点了「{text}」，页面上没出现「{expect_text}」，现在是 {ctx.page.url}")
    if expect_url:
        for _ in range(20):          # 跳转可能比请求落定晚一点
            if expect_url in ctx.page.url:
                break
            ctx.sleep(0.5, 0.5)
        else:
            raise RuntimeError(f"点了「{text}」，页面没到 …{expect_url}…，现在是 {ctx.page.url}")
    return (f"已点「{text}」，{len(writes)} 个写请求" + ("都成功" if writes else "")
            + ("，页面已切换" if gone else "，这个元素还在页面上") + f"，当前页面 {ctx.page.url}")
