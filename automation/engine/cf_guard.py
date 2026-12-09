"""Cloudflare 验证的兼容处理：等页面的时候，如果被 Cloudflare 挡着、而且要人点一下验证框，就去点。

和 claude_web.pass_cloudflare 的区别：那个是注册脚本用的，会拦资源（page.route，会停用缓存）；
这里不拦任何东西，只在等待的间隙看一眼有没有验证框，做法（先进 iframe 找勾选框，找不到再按坐标点
iframe 左侧）是从它那儿借来的。

遇到过的情况（2026-11-30）：
- 住宅代理（proxy.arjfr.org）：先回 403，十几秒后 Cloudflare 自己放行，不用管。
- 静态代理（139.171.x.x 那批 25 个）：挑战页停在没勾的「Verify you are human」。

怎么点勾选框（11-30 排查了一圈）：
- 验证框在跨域 iframe 里，而且这个 iframe 放在封闭的 shadow DOM 里。脚本经自动化通道发的鼠标 / 键盘事件送不进去：
  位置点得再准也毫无反应（claude.ai 和公开演示页都试过十几次）；page.locator、page.frames 也都够不着它。
- Camoufox 的 disable_coop 能让这种点击生效（实测点 1 次 2~3 秒过），但用户明确不关 COOP（"我鼠标能正常点击"），
  而且 Camoufox 自己也提醒关了可能被高级 WAF 察觉。所以不走这条路。
- 现在的做法：真实鼠标能点，是因为它从操作系统进来、由浏览器自己分发到 iframe。于是从操作系统这层发鼠标消息
  （os_click.py，PostMessage 给浏览器窗口，不动用户的鼠标指针）。位置从 input[name=cf-turnstile-response] 的祖先容器算。
- 什么时候点（看画面，不靠猜时间）：每半秒截一下勾选框那一小块（widget_state）。是静止的空方框——连着两眼一模一样——
  就马上点；里面有绿色（在转圈 Verifying… 或已打勾）就不点，让它自己验证。画面看不了才退回「等 12 秒再点」。
  原来固定等 12 秒是因为分不清这两种，结果要点的白等 10 秒（用户：「空等了好几秒才点击」）。
- 兜底：点了两次还没过、而 cf_clearance 已经发下来了，就重新打开页面。

用法：
    ok = cf_guard.wait_until(ctx, lambda: page.locator("input[type=email]").first.is_visible(),
                             timeout=120, reload=lambda: page.goto(url))
"""

import random
import time

import os_click

# 只认明确是 Cloudflare 的 iframe：别的页面上也有带 verify / human 字样的 iframe（比如 Stripe 里的 hCaptcha），不能乱点
CF_IFRAMES = ("iframe[src*='challenges.cloudflare.com']", "iframe[title*='Cloudflare' i]")
CF_TITLES = ("just a moment", "attention required", "请稍候", "稍等片刻")

CLICK_AFTER = 8        # 等这么久还没过才开始找验证框（自动放行的一般十几秒内自己过）
# 挑战页上有验证框时，等这么久还没过才点。11-30 用全新身份实测：151.145.x.x 这批代理验证框一出来就自己在转圈
#（Verifying...），约 8 秒自动通过；原来 5 秒就点，正好点在它转圈的时候，是多余的一下
CLICK_AFTER_VISIBLE = 12
LOOK_NAMES = {"box": "空方框", "verifying": "转圈/打勾", "blank": "空白"}
CLICK_MIN = 1.5          # 看到静止的空方框也至少等这么久再点（刚画出来的头一两帧不算数）
VERIFYING_PATIENCE = 25  # 画面一直在转圈、这么久还没过，才点一下试试
CLICK_EVERY = 12       # 两次点击至少隔这么久（点完它要转几秒圈验证，太快再点会打断）
COORDINATE_AFTER = 20  # 这么久之后，iframe 里找不到勾选框就按坐标点
RELOAD_AFTER = 60      # 这么久还没过就重新打开一次
# 放行凭证（cf_clearance）已经有了、页面却还停在挑战页这么久：验证其实已经过了，只是没跳回去，重新打开一次。
# 11-30 用 25 个静态代理实测：21 个都是这样——挑战页上摆着没勾的「Verify you are human」，点它没反应，
# 一重新打开就直接进真页面。（claude_web.pass_cloudflare 里早有同样的经验：CF_COOKIE_STUCK）
STUCK_RELOAD_AFTER = 10
DESCRIBE_AFTER = 12    # 这么久还挂在挑战页上，就把现场记一笔、截张图（只记一次）


def challenge_title(page) -> bool:
    try:
        title = (page.title() or "").lower()
    except Exception:
        return False
    return any(t in title for t in CF_TITLES)


def _cf_iframe(page):
    """页面上看得见的 Cloudflare 验证 iframe（没有返回 None）"""
    for sel in CF_IFRAMES:
        try:
            frames = page.locator(sel)
            for i in range(frames.count()):
                frame = frames.nth(i)
                box = frame.bounding_box()
                if box and box["width"] > 40 and box["height"] > 20:
                    return sel, frame, box
        except Exception:
            continue
    return None


def has_clearance(page) -> bool:
    """claude.ai 这个站有没有 Cloudflare 的放行凭证（只看当前页面所在站点的，别的站的不算）"""
    try:
        return any(c.get("name") == "cf_clearance" for c in page.context.cookies(page.url))
    except Exception:
        return False


def challenge_frames(page) -> list:
    """页面里 Cloudflare 验证的 frame 和它们在页面上的位置。
    验证框的 iframe 放在一个封闭的 shadow DOM 里，page.locator 找不到它；但 page.frames 里有，
    再用 frame_element() 拿到它在页面上的位置"""
    found = []
    for frame in page.frames:
        if "challenges.cloudflare.com" not in (frame.url or ""):
            continue
        box = None
        try:
            box = frame.frame_element().bounding_box()
        except Exception:
            pass
        found.append((frame, box))
    return found


def describe(page) -> str:
    """卡在挑战页时的现场，一行字"""
    try:
        title = page.title()
    except Exception:
        title = "?"
    frames = challenge_frames(page)
    boxes = "；".join(
        (f"{int(b['x'])},{int(b['y'])} {int(b['width'])}x{int(b['height'])}" if b else "位置拿不到") for _, b in frames) or "没有"
    by_locator = _cf_iframe(page) is not None
    box = widget_box(page)
    where = f"{int(box['x'])},{int(box['y'])} {int(box['width'])}x{int(box['height'])}（{box.get('how')}）" if box else "没找到"
    return (f"标题「{title}」，cf_clearance {'有' if has_clearance(page) else '没有'}，"
            f"验证框 frame {len(frames)} 个（{boxes}），用选择器{'能' if by_locator else '找不到'}它，验证框容器 {where}")


def snapshot(ctx, tag: str = "cf"):
    """把卡住时的画面存一张图（挑战页上没有敏感内容），返回路径；存不了返回 None"""
    try:
        from pathlib import Path
        folder = Path(__file__).resolve().parent / "logs" / "screens"
        folder.mkdir(parents=True, exist_ok=True)
        safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in ctx.name)
        path = folder / f"{tag}_{safe}_{time.strftime('%H%M%S')}.png"
        ctx.page.screenshot(path=str(path), timeout=15_000)
        return path
    except Exception:
        return None


# 验证框（Verify you are human）外面那层容器在页面上的位置。
# 11-30 实测（139.171.x.x 这批静态代理）的挑战页结构：
#     div.main-content
#       h2 "Performing security verification" / p "This website uses a security service…"
#       div#随机id  501,304 896x68        ← 整行宽的容器，高度就是验证框的高度
#         div > div > div (896x68)        ← 最里面那层挂着封闭的 shadow DOM，验证框的 iframe 在里面
#         input[name=cf-turnstile-response] (0x0)
# iframe 在封闭 shadow DOM 里，page.locator 找不到、page.frames 里也没有，只能按容器的位置点：
# 验证框靠容器左边摆，勾选框在验证框左侧，离左边缘大约 0.3 个容器高度、上下居中。
# 做法：从藏着的 input[name=cf-turnstile-response] 往上找第一个高度像验证框（50~120）的祖先。
WIDGET_BOX_JS = r"""() => {
    for (const input of document.querySelectorAll("input[name='cf-turnstile-response'], input[name*='turnstile']")) {
        for (let el = input.parentElement; el && el !== document.body; el = el.parentElement) {
            const r = el.getBoundingClientRect();
            if (r.height >= 50 && r.height <= 120 && r.width >= 200)
                return {x: r.left, y: r.top, width: r.width, height: r.height, how: "input 的祖先"};
        }
    }
    return null;
}"""


OUTLINE_JS = r"""() => {
    const lines = [];
    const walk = (el, depth) => {
        if (depth > 9 || lines.length > 70) return;
        const r = el.getBoundingClientRect();
        const cls = typeof el.className === 'string' && el.className ? '.' + el.className.trim().split(/\\s+/).slice(0, 2).join('.') : '';
        const own = [...el.childNodes].filter(n => n.nodeType === 3).map(n => n.textContent.trim()).join(' ').slice(0, 30);
        lines.push('  '.repeat(depth) + el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') + cls
            + (el.getAttribute('name') ? '[name=' + el.getAttribute('name') + ']' : '')
            + ` ${Math.round(r.left)},${Math.round(r.top)} ${Math.round(r.width)}x${Math.round(r.height)}`
            + (el.shadowRoot ? ' (open shadow)' : '') + (own ? ' "' + own + '"' : ''));
        for (const c of el.children) if (!['SCRIPT', 'STYLE', 'LINK', 'META'].includes(c.tagName)) walk(c, depth + 1);
    };
    walk(document.body, 0);
    return lines.join('\\n');
}"""


def outline(page) -> str:
    """挑战页的结构（标签、id、位置大小），排查「验证框容器找不到」用"""
    try:
        return page.evaluate(OUTLINE_JS)
    except Exception as e:
        return f"（读不了：{type(e).__name__}）"


def widget_box(page):
    """挑战页上验证框的位置 {x, y, width, height, how}；不在挑战页或找不到返回 None"""
    if not challenge_title(page):
        return None       # 只在 Cloudflare 的挑战页上找：别的页面上大小相近的空块不是验证框
    try:
        return page.evaluate(WIDGET_BOX_JS)
    except Exception:
        return None


def _png_rows(data: bytes):
    """把 PNG 解成一行行像素（只认 8 位 RGB / RGBA、非隔行，Playwright 截图就是这种）。返回 (每像素字节数, 行列表)；认不了返回 None。
    项目里没装图像库，自己解：zlib 解压后按 PNG 的 5 种行过滤还原"""
    import struct
    import zlib
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    pos, idat, width, height, bpp = 8, b"", 0, 0, 0
    while pos + 8 <= len(data):
        size, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + size]
        pos += 12 + size
        if kind == b"IHDR":
            width, height, depth, color, _, _, interlace = struct.unpack(">IIBBBBB", body)
            if depth != 8 or interlace or color not in (2, 6):
                return None
            bpp = 4 if color == 6 else 3
        elif kind == b"IDAT":
            idat += body
        elif kind == b"IEND":
            break
    if not bpp:
        return None
    flat = zlib.decompress(idat)
    stride, rows, prev, i = width * bpp, [], bytearray(width * bpp), 0
    for _ in range(height):
        kind, line = flat[i], bytearray(flat[i + 1:i + 1 + stride])
        i += 1 + stride
        for x in range(stride):
            left = line[x - bpp] if x >= bpp else 0
            up = prev[x]
            if kind == 1:
                line[x] = (line[x] + left) & 255
            elif kind == 2:
                line[x] = (line[x] + up) & 255
            elif kind == 3:
                line[x] = (line[x] + (left + up) // 2) & 255
            elif kind == 4:
                up_left = prev[x - bpp] if x >= bpp else 0
                guess = left + up - up_left
                pa, pb, pc = abs(guess - left), abs(guess - up), abs(guess - up_left)
                line[x] = (line[x] + (left if pa <= pb and pa <= pc else up if pb <= pc else up_left)) & 255
        rows.append(line)
        prev = line
    return bpp, rows


def widget_state(ctx, box: dict):
    """看一眼验证框左边勾选框那一小块，判断它现在是什么样。返回 (状态, 画面指纹)：
        "box"        静止的空方框（Verify you are human），等人点
        "verifying"  有绿色的东西：在转圈（Verifying...）或者已经打勾
        "blank"      一片纯色：验证框还没画出来，或者正在切换
    截不了 / 解不了返回 (None, None)，调用方退回按时间等。
    为什么要看画面：验证框在跨域 iframe 里，脚本读不到它的内容，只能截图看。
    11-30 实测两种都有：151.145.x.x 多数一出来就自己转圈、约 8 秒自动过（不该点）；139.171.x.x 停在空方框（要点）"""
    try:
        height = box["height"]
        clip = {"x": box["x"] + height * 0.08, "y": box["y"] + height * 0.18, "width": height * 0.52, "height": height * 0.64}
        data = ctx.page.screenshot(clip=clip, timeout=5000)
        parsed = _png_rows(data)
    except Exception:
        return None, None
    if parsed is None:
        return None, None
    bpp, rows = parsed
    green, low, high = 0, 255, 0
    for line in rows:
        for x in range(0, len(line), bpp):
            r, g, b = line[x], line[x + 1], line[x + 2]
            if g > r + 40 and g > b + 40:
                green += 1
            lum = (r * 3 + g * 6 + b) // 10
            low, high = min(low, lum), max(high, lum)
    state = "verifying" if green >= 5 else "blank" if high - low < 40 else "box"
    return state, hash(bytes(b"".join(rows)))


def _click_at(ctx, x: float, y: float) -> str:
    """在页面坐标 (x, y) 上点一下，返回用的是哪种点法。
    优先发系统级鼠标消息（和真实鼠标同一条路，跨域 iframe 里的验证框只认这个）；
    发不了（找不到窗口、坐标换算不出来）才退回自动化通道的点击——那种对验证框多半没用，但总比不点强"""
    try:
        where = os_click.click(ctx, x, y)
        return f"系统鼠标消息，窗口内 ({where['cx']},{where['cy']})，缩放 {where['scale']}"
    except os_click.OsClickError as e:
        page = ctx.page
        page.mouse.move(x, y)
        ctx.sleep(0.25, 0.6)
        page.mouse.click(x, y, delay=random.randint(60, 140))
        return f"自动化通道的点击（系统级的发不了：{e}）"


def click_turnstile(ctx, coordinate: bool = False):
    """有要人点的验证框就点一下，返回点的方式（没点返回 None）：
    1) iframe 找得到、里面有勾选框：点勾选框；
    2) 挑战页上按容器位置点左侧的勾选框（iframe 在封闭 shadow DOM 里时只能这样）；
    3) coordinate=True 时，iframe 找得到但里面看不到勾选框：点 iframe 左侧"""
    page = ctx.page
    found = _cf_iframe(page)
    if found is not None:
        sel, frame, box = found
        try:
            checkbox = page.frame_locator(sel).get_by_role("checkbox")
            if checkbox.count():
                target = checkbox.first.bounding_box()
                if target:
                    how = _click_at(ctx, target["x"] + target["width"] * random.uniform(0.3, 0.7),
                                    target["y"] + target["height"] * random.uniform(0.3, 0.7))
                    return f"iframe 里的勾选框，{how}"
        except Exception:
            pass
    box = widget_box(page)
    if box:
        # 勾选框在容器左边：离左边缘约 0.3 个容器高度（页面缩放不同时验证框跟着变大变小），上下居中
        height = box["height"]
        how = _click_at(ctx, box["x"] + height * random.uniform(0.27, 0.40), box["y"] + height / 2 + random.uniform(-4, 4))
        return f"验证框容器左侧（{int(box['x'])},{int(box['y'])} {int(box['width'])}x{int(box['height'])}），{how}"
    if coordinate and found is not None:
        try:
            how = _click_at(ctx, found[2]["x"] + random.uniform(22, 34), found[2]["y"] + found[2]["height"] / 2 + random.uniform(-4, 4))
            return f"iframe 左侧，{how}"
        except Exception:
            pass
    return None


def wait_until(ctx, ready, timeout: float = 120, reload=None, log=None) -> bool:
    """一直等到 ready() 为真，返回 True；超时返回 False。等的时候顺带处理 Cloudflare：
    过了 CLICK_AFTER 秒还没好就找验证框点；过了 RELOAD_AFTER 秒还挂着挑战页就调 reload() 重新打开一次。
    ready 抛异常（页面正在跳转）当作还没好"""
    log = log or ctx.log
    started, last_click, clicks, reloaded, described = time.monotonic(), 0.0, 0, False, False
    stuck_since, stuck_reloaded = None, False
    still, still_print = 0, None      # 勾选框连着几次都是一模一样的「空方框」画面
    last_look, seen_states = "", []    # 验证框画面状态的变化过程
    while True:
        try:
            if ready():
                if clicks or stuck_reloaded or reloaded:
                    log(f"Cloudflare 验证已通过（{time.monotonic() - started:.0f}s，点了 {clicks} 次验证框"
                        + ("，凭证已有后重开过一次" if stuck_reloaded else "") + ("，60 秒后重开过一次" if reloaded else "") + "）")
                return True
        except Exception:
            pass
        elapsed = time.monotonic() - started
        if elapsed > timeout:
            return False
        if not described and elapsed > DESCRIBE_AFTER and (challenge_title(ctx.page) or challenge_frames(ctx.page)):
            described = True
            shot = snapshot(ctx)
            log(f"{elapsed:.0f}s 了还挂在 Cloudflare 上：{describe(ctx.page)}" + (f"；截图 {shot}" if shot else ""))
            if widget_box(ctx.page) is None and challenge_title(ctx.page):
                log("挑战页结构：\n" + outline(ctx.page))
        # 凭证已经有了却还在挑战页：等 STUCK_RELOAD_AFTER 秒就重新打开（只做一次；没用的话再走下面的点击和 60 秒重开）
        waiting_cookie_reload = False
        clickable = widget_box(ctx.page) is not None    # 挑战页上有验证框：先点（下面），比等着重开快
        if clickable and clicks < 2:
            pass
        elif reload and not stuck_reloaded and challenge_title(ctx.page) and has_clearance(ctx.page):
            # 没有验证框可点、或者点了两次还没过，而凭证已经有了：验证其实过了只是没跳回去，重新打开
            stuck_since = elapsed if stuck_since is None else stuck_since
            waiting_cookie_reload = True
            if elapsed - stuck_since >= STUCK_RELOAD_AFTER:
                stuck_reloaded = True
                log(f"已经有 cf_clearance 但还停在挑战页 {elapsed - stuck_since:.0f}s，重新打开一次（{elapsed:.0f}s）")
                try:
                    reload()
                except Exception as e:
                    log(f"重新打开没成功：{type(e).__name__}")
                ctx.sleep(0.5, 0.6)
                continue
        # 看画面决定点不点：勾选框是静止的空方框（连着两眼一模一样）就马上点；在转圈就让它自己验证，不点。
        # 画面看不了才按时间等（CLICK_AFTER_VISIBLE 秒）
        look = None
        if clickable and not waiting_cookie_reload:
            look, print_ = widget_state(ctx, widget_box(ctx.page))
            if look != last_look:        # 画面状态变了记一笔，事后能看出时间花在哪
                seen_states.append(f"{elapsed:.1f}s {LOOK_NAMES.get(look, '看不出')}")
                last_look = look
            if look == "box" and print_ == still_print:
                still += 1
            else:
                still, still_print = (1, print_) if look == "box" else (0, None)
        else:
            still, still_print = 0, None
        see_box = still >= 2 and elapsed >= CLICK_MIN
        wait_for = (CLICK_AFTER if not clickable else VERIFYING_PATIENCE if look == "verifying"
                    else CLICK_AFTER_VISIBLE)
        if (not waiting_cookie_reload and (see_box or elapsed > wait_for)
                and (not clicks or elapsed - last_click > CLICK_EVERY)):
            still, still_print = 0, None
            # 点之前、点之后各截一张图留作凭据（11-30 用户问「没看见框框，刚刚点击了吗」——光有日志不够）
            before = snapshot(ctx, "cfclick_before") if widget_box(ctx.page) or _cf_iframe(ctx.page) else None
            how = click_turnstile(ctx, coordinate=elapsed > COORDINATE_AFTER)
            if how:
                last_click, clicks = elapsed, clicks + 1
                ctx.sleep(0.7, 0.9)
                after = snapshot(ctx, "cfclick_after")
                if seen_states:
                    log("验证框画面的变化：" + " → ".join(seen_states))
                why = "看到是静止的空方框" if see_box else f"画面{'在转圈' if look == 'verifying' else '看不出状态'}，等够了时间"
                log(f"页面被 Cloudflare 挡着，已点验证框（第 {clicks} 次，{elapsed:.0f}s，{why}，点的是{how}）；"
                    f"点之前的截图 {before.name if before else '没截到'}，点之后 {after.name if after else '没截到'}")
        if reload and not reloaded and elapsed > RELOAD_AFTER and (challenge_title(ctx.page) or _cf_iframe(ctx.page)):
            reloaded = True
            log(f"{RELOAD_AFTER}s 了还没过 Cloudflare，重新打开一次")
            try:
                reload()
            except Exception as e:
                log(f"重新打开没成功：{type(e).__name__}")
        # 挑战页上有验证框时看得勤一点（空方框一出现就能更快点到），平时半秒一次
        if clickable:
            ctx.sleep(0.25, 0.3)
        else:
            ctx.sleep(0.5, 0.6)
