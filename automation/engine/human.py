"""让脚本的操作不那么僵硬：点之前鼠标先移过去、落点不在正中心、动作之间有长短不一的停顿、打字有节奏。

启动器里 Camoufox 的 humanize 一直是开着的（launch_identity.browser_options），它管的是「鼠标从 A 到 B 走什么轨迹」；
但脚本如果直接 locator.click()，每次都点元素正中心、点完立刻做下一件事、页面再长也是瞬间跳过去，轨迹再像人也没用。
这里补的是脚本这一层（2026-11-30 用户：「我们目前太僵硬」）：

    human.click(ctx, locator)        滚到看得见 → 鼠标移到元素里一个随机点 → 停一下 → 按下、松开（按住的时间也随机）
    human.type(ctx, locator, text)   点进输入框 → 清空 → 一个字一个字敲，间隔长短不一，偶尔顿一下
    human.paste(ctx, locator, text)  点进输入框 → 全选删除 → 整段填入（逐字输入会丢字符的框用，比如 claude.ai 登录页的邮箱框）
    human.select(ctx, locator, value) 下拉框：鼠标先移过去再选
    human.pause(ctx, "read")         停顿：look 扫一眼 / read 读一屏 / think 想一下
    human.wander(ctx)                鼠标随手晃一下（等页面、读内容的时候）

元素在 iframe 里也能用：bounding_box() 给的就是整页坐标。
这些只改变鼠标 / 键盘 / 时间上的表现，不往页面注入任何东西。
"""

import random

# 2026-11-30 用户要求压缩执行时间：停顿整体缩到原来的六成左右（原来 tiny 0.12~0.35、look 0.5~1.2、read 1.2~2.8、think 0.8~2.0）。
# 仍然是随机的、仍然先移鼠标再点；一队里有上百次停顿，这里每项省零点几秒，合起来是几十秒
PAUSES = {
    "tiny": (0.08, 0.22),    # 两个连着的小动作之间
    "look": (0.3, 0.75),     # 扫一眼找到要点的东西
    "read": (0.7, 1.6),      # 新的一屏出来，读一下
    "think": (0.5, 1.2),     # 填完一项，想下一项
}


def pause(ctx, kind: str = "look") -> None:
    low, high = PAUSES.get(kind, PAUSES["look"])
    ctx.sleep(low, high)


def _page(locator):
    return locator.page


def _viewport(page) -> tuple:
    try:
        size = page.evaluate("() => [window.innerWidth, window.innerHeight]")
        return int(size[0]), int(size[1])
    except Exception:
        return 1280, 720


def scroll_to(ctx, locator) -> None:
    """元素不在屏幕里就用滚轮一段一段滚过去（不是瞬间跳过去），滚到它大致在屏幕中间偏上"""
    page = _page(locator)
    for _ in range(14):
        box = locator.bounding_box()
        if box is None:
            return
        _, height = _viewport(page)
        center = box["y"] + box["height"] / 2
        if 90 <= center <= height - 110:
            return
        delta = center - height * random.uniform(0.38, 0.55)
        step = max(-520, min(520, delta)) * random.uniform(0.75, 1.0)
        if abs(step) < 30:
            return
        page.mouse.wheel(0, step)
        ctx.sleep(0.12, 0.3)
    try:
        locator.scroll_into_view_if_needed(timeout=3000)   # 滚轮没滚到位（比如嵌套的滚动区）就交给浏览器
    except Exception:
        pass


def _point_in(box: dict) -> tuple:
    """元素里的一个随机点：偏中间，不贴边，也不是正中心"""
    fx = min(0.82, max(0.18, random.gauss(0.5, 0.14)))
    fy = min(0.78, max(0.22, random.gauss(0.5, 0.14)))
    return box["width"] * fx, box["height"] * fy


def move_to(ctx, locator):
    """鼠标移到元素里一个随机点（轨迹由 Camoufox 的 humanize 走）。返回（元素内的相对坐标, 元素位置）；元素没有位置返回 None"""
    scroll_to(ctx, locator)
    box = locator.bounding_box()
    if box is None:
        return None
    ox, oy = _point_in(box)
    _page(locator).mouse.move(box["x"] + ox, box["y"] + oy)
    return (ox, oy), box


def click(ctx, locator, before: str = "look") -> None:
    """像人一样点：先看一眼，鼠标移过去，停一下再按；按住的时间也随机。
    元素被别的东西挡住之类的情况，退回 Playwright 自己的点击（它会等元素可点）"""
    locator.wait_for(state="visible", timeout=30_000)
    if before:
        pause(ctx, before)
    moved = move_to(ctx, locator)
    if moved is None:
        locator.click()
        return
    (ox, oy), _ = moved
    pause(ctx, "tiny")
    try:
        locator.click(position={"x": ox, "y": oy}, delay=random.randint(45, 130), timeout=5000)
    except Exception:
        # 点不动多半是被什么挡住了：如果是 claude.ai 的推广弹窗，先关掉它再点（它会在页面加载完几秒后才弹出来）
        try:
            close_spotlight(ctx)
        except Exception:
            pass
        locator.click(delay=random.randint(45, 130))


def _type_chars(ctx, locator, text: str) -> None:
    """一个字一个字敲：大多数间隔 45~130 毫秒，空格和标点后面略长，偶尔顿一下（11-30 提速，原来 60~190 毫秒）"""
    for i, ch in enumerate(str(text)):
        locator.press_sequentially(ch)
        gap = random.uniform(0.045, 0.13)
        if ch in " ,.-@/":
            gap += random.uniform(0.04, 0.15)
        if i and random.random() < 0.05:
            gap += random.uniform(0.2, 0.5)
        ctx.sleep(gap, gap)


def _clear(ctx, locator) -> None:
    """把输入框清空：全选、删除，按键直接发给这个输入框（它在 iframe 里时，发给整页键盘的全选不一定落在它身上——
    11-30 在已经填过的 Stripe 表单上重填，姓名变成了 adminadmin）。清完还有内容就用 fill("") 兜底"""
    locator.press("Control+a")
    ctx.sleep(0.08, 0.2)
    locator.press("Delete")
    pause(ctx, "tiny")
    try:
        if locator.input_value():
            locator.fill("")
    except Exception:
        pass


def type(ctx, locator, text: str, clear: bool = True) -> None:
    """点进输入框，清空后逐字敲"""
    click(ctx, locator)
    if clear:
        try:
            has = bool(locator.input_value())
        except Exception:
            has = True
        if has:
            _clear(ctx, locator)
    _type_chars(ctx, locator, text)


def paste(ctx, locator, text: str) -> None:
    """点进输入框，全选删除后整段填入（像粘贴）。逐字输入会丢字符的框用它"""
    click(ctx, locator)
    _clear(ctx, locator)
    _page(locator).keyboard.insert_text(str(text))


def select(ctx, locator, value: str) -> None:
    """下拉框：看一眼、鼠标移过去，再选"""
    locator.wait_for(state="visible", timeout=30_000)
    pause(ctx, "look")
    move_to(ctx, locator)
    pause(ctx, "tiny")
    locator.select_option(value=value)


def wander(ctx, times: int = 1) -> None:
    """鼠标在页面中间一带随手晃几下（等页面、读内容时）"""
    try:
        for _ in range(times):
            width, height = _viewport(ctx.page)
            ctx.page.mouse.move(width * random.uniform(0.25, 0.75), height * random.uniform(0.25, 0.7))
            ctx.sleep(0.15, 0.4)
    except Exception:
        pass   # 晃鼠标只是装样子，出错不能连累正事


SPOTLIGHT = "[role=dialog][data-testid=spotlight-modal]"


def close_spotlight(ctx, log=None) -> bool:
    """关掉盖在页面中间的推广弹窗（claude.ai 的「spotlight」，比如 Admin message「@Claude where your team already works」）。
    它一弹出来，后面的按钮全被挡住点不了（11-30 管理员改无席位那一步就卡在这：点左下角个人中心等到超时）。
    只认这一种弹窗，别的对话框不碰。先点它右上角的 Close，点不掉再按 Esc。关了返回 True，本来就没有返回 False"""
    page = ctx.page
    closed = False
    for _ in range(3):
        try:
            box = page.locator(SPOTLIGHT).first
            if not box.is_visible():
                break
            title = (box.locator("h1, h2, h3").first.inner_text(timeout=2000) or "").strip()[:60]
        except Exception:
            break
        # 先按 Esc（一下就关）；没关掉再触发右上角的关闭按钮。不用「像人一样点」那一套去点关闭按钮：
        # 11-30 实测弹窗刚弹出来时那个按钮点不动，点击一直重试，白等了 30 多秒
        page.keyboard.press("Escape")
        gone = False
        for _ in range(6):
            ctx.sleep(0.25, 0.35)
            try:
                if not box.is_visible():
                    gone = True
                    break
            except Exception:
                gone = True
                break
        if not gone:
            try:
                box.locator("[data-testid=dialog-close], button[aria-label=Close]").first.evaluate("el => el.click()")
            except Exception:
                pass
            ctx.sleep(0.5, 0.8)
        closed = True
        if log:
            log(f"关掉了挡在页面上的推广弹窗「{title}」（{'按 Esc' if gone else '点关闭按钮'}）")
    return closed
