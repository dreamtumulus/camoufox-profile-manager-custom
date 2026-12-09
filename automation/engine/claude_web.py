"""claude.ai 网页接口公用工具：claude_register、claude_join_team、claude_authorize、各平台上架共用。

- pass_cloudflare：拦掉重资源、轻量加载页面拿 cf_clearance。CF 挑战自己的资源一律放行，交互式验证框会去点，
  导航失败隔 3 秒重试（连续 4 次放弃），新拿到 cf_clearance 却卡在挑战页 10 秒就重新打开，
  60 秒还没过就重新加载一次，95 秒放弃并把截图 + 页面结构存到 logs/cf_fail/。
- client_headers：和真前端一致的第一方请求头。build / sha 从当前页 <html data-git-hash data-build-timestamp> 现取
  （claude.ai 同时挂着好几个版本，不能写死）；device / anonymous / activity 三个 id 按前端的格式生成、写进 cookie
  持久化在 profile 里，以后正常打开这个号前端会沿用同一套 id。
- post：浏览器内 fetch 发 POST（真浏览器 TLS/HTTP2 指纹 + cookie + 代理），要求当前页和接口同源。
- utc_offset：和前端一样取 new Date().getTimezoneOffset()（身份时区跟出口 IP 走，不能写死 0）。
- mailbox_latest / wait_magic_link：从取信接口拿 magic link 里的 nonce。
- open_real_login + PageCaptcha：在页面里跑官方 hCaptcha 自己出码（不花打码费），见下面「浏览器里自己出码」。
- remember_url：用 history.pushState 改地址，让会话恢复记住它，不用真的再下载一个页面。
- oauth_authorize：把外部给的 Claude Code 授权链接换成 code#state（直接打授权接口，不点界面）。

为什么不让前端完整启动来带这些头：要多下载约 6.5MB、多花约 19 秒，miyaip 还按流量计费。
datadog / traceparent 追踪头不伪造：那是第三方监控 SDK 加的，开广告拦截的真实用户本来就没有；
凭空造追踪 id 却没有对应的监控会话，反而更不像真人。
"""

import json
import re
import time
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, quote, urlencode, urlsplit

import requests
from curl_cffi import requests as cffi
from playwright.sync_api import Error as PlaywrightError

import nocaptcha
from task_runner import BrowserClosed

BASE = "https://claude.ai"
LOGIN_URL = BASE + "/login"
MAILBOX_API = "http://47.251.121.206/api/v1/mailbox/{email}/latest"
MAGIC_RE = re.compile(r"https://claude\.ai/magic-link#([^\s)\"'<>]+)")

# 前端主 API 客户端发的能力串（2026-10-26 抓包，send/verify/join 都是这个）。
# 页面 HTML 里内联引导脚本发的是不带 plugin_reach_v2 的另一个值，那个只用于启动请求，别混用。
CLIENT_CAPABILITIES = "mfa_sms_v1, mfa_email_v1, plugin_reach_v2"

# 过 CF 只要页面文档 + CF 挑战；其余重资源、第三方一律拦掉（page.route 只管页面发的请求，
# 浏览器内 fetch 打的同源接口不在这些名单里，照常放行）
BLOCK_TYPE = {"image", "font", "media", "stylesheet"}
BLOCK_SUB = ("assets-proxy.anthropic.com", "hcaptcha.com", "intercom", "datadog", "statsig",
             "sentry", "stripe", "google", "nel.cloudflare.com", "assets.claude.ai", "a.claude.ai")
# CF 挑战自己的东西（含它的样式、图片）不能拦：拦了挑战会做不完或变慢
CF_ALLOW = ("challenges.cloudflare.com", "/cdn-cgi/")
CF_IFRAMES = ("iframe[src*='challenges.cloudflare.com']", "iframe[title*='Cloudflare' i]",
              "iframe[title*='challenge' i]", "iframe[title*='verify' i]", "iframe[title*='human' i]")

CF_BUDGET = 95        # 最多等这么久拿 cf_clearance（成功号 P99 约 60s）
CF_RELOAD_AFTER = 60  # 到这时还没过就重新加载一次（比旧的 60s 上限晚，原来能过的号不受影响）
# 导航失败（Firefox「Problem loading page」，代理/出口连接被重置）：原来干等到 60s 才重载、再失败又等到 95s。
# 11-09 失败日志 47 个里 11 个是这样，cookie 都是空的。改成隔几秒就重试，连续失败这么多次提前放弃。
NAV_RETRY_AFTER = 3
NAV_MAX_FAILS = 4
# 这次新拿到了 cf_clearance、页面却还停在挑战页这么久：重新打开一次，带着新 cookie 直接进真页面
# （11-09 快照：cookie 里已有 cf_clearance，标题仍是 "Just a moment..."，一直等到 95s 放弃）
CF_COOKIE_STUCK = 10
SNAP_DIR = Path(__file__).resolve().parent / "logs" / "cf_fail"
SNAP_KEEP = 100       # 快照只留最新的这么多份


# ---------- 拦截 ----------

# 前端重试跳转（11-20 跳转诊断查清）：我们拦了前端 JS，页面里的内嵌脚本发现 JS 没加载成功，过 3~4 秒就带
# ?attempt=N 重新加载页面。它会把复用的页面换掉（send 出码「页面跳走了」），还常被 CF 回 403 打回挑战页
# （60s 重载后卡 CF 的号都是这样）。这类导航回 204：浏览器收到 204 不换页面，当前页原样留着。
RETRY_PARAM = "attempt"
_blocked_pages, _guarded_pages = set(), set()   # 正在拦重试的页面（id）：拦重资源期间 / guard_retry 期间


def _is_retry_url(url):
    try:
        u = urlsplit(url)
        return f"{u.scheme}://{u.netloc}" == BASE and RETRY_PARAM in parse_qs(u.query, keep_blank_values=True)
    except Exception:
        return False


def _is_retry_navigation(request):
    """主框架里前端自己发起的 ?attempt 重试导航"""
    try:
        return (request.resource_type == "document" and request.frame.parent_frame is None
                and _is_retry_url(request.url))
    except Exception:
        return False


def _retry_intercepted(page):
    return id(page) in _blocked_pages or id(page) in _guarded_pages


def _route(r):
    try:
        u, rt = r.request.url, r.request.resource_type
        if _is_retry_navigation(r.request):
            r.fulfill(status=204, body="")
        elif any(a in u for a in CF_ALLOW):
            r.continue_()
        elif rt in BLOCK_TYPE or any(b in u for b in BLOCK_SUB):
            r.abort()
        else:
            r.continue_()
    except Exception:
        pass   # 页面关了 / 请求已经结束


def block(page):
    # CF 和真页面准备会连续调用；保持最多一份本模块的拦截。
    page.unroute("**/*", _route)
    page.route("**/*", _route)
    _blocked_pages.add(id(page))


def unblock(page):
    _blocked_pages.discard(id(page))
    try:
        page.unroute("**/*", _route)
    except Exception:
        pass


def _route_retry(r):
    try:
        if _is_retry_navigation(r.request):
            r.fulfill(status=204, body="")
        else:
            r.fallback()
    except Exception:
        pass


def guard_retry(page):
    """不拦重资源的时候也拦前端的 ?attempt 重试导航（注册全程用，和 unguard_retry 成对）。
    拦重资源期间由 _route 自己拦（block 每次重新注册，排在这个前面，它 continue_ 的请求不会再经过这里）。"""
    page.unroute(_is_retry_url, _route_retry)
    page.route(_is_retry_url, _route_retry)
    _guarded_pages.add(id(page))


def unguard_retry(page):
    _guarded_pages.discard(id(page))
    try:
        page.unroute(_is_retry_url, _route_retry)
    except Exception:
        pass


def cookie_names(page):
    return {c["name"] for c in page.context.cookies()}


def _cf_clearance(page):
    return next((c["value"] for c in page.context.cookies() if c["name"] == "cf_clearance"), None)


# ---------- 过 Cloudflare ----------

def _goto(page, url, timeout=60):
    try:
        page.goto(url, timeout=timeout * 1000, wait_until="commit")   # 提交即返回，不等 load
        return True
    except PlaywrightError:
        _check_page_open(page)
        return False


def _click_turnstile(page, coordinate):
    """有交互式验证框就点：先进 iframe 找勾选框；coordinate=True 时再按 iframe 左侧坐标点。点到返回 True"""
    for sel in CF_IFRAMES:
        frame = page.locator(sel)
        try:
            if not frame.count():
                continue
            cb = page.frame_locator(sel).get_by_role("checkbox")
            if cb.count():
                cb.first.click(timeout=3000)
                return True
            if coordinate:
                box = frame.first.bounding_box()
                if box and box["width"] > 0:
                    page.mouse.click(box["x"] + 30, box["y"] + box["height"] / 2)
                    return True
        except Exception:
            continue
    return False


# 没拿到 cf_clearance、但正常的 claude.ai 页面已经连续就绪这么久，也算过了 CF（只在 accept_ready=True 时）。
# 11-21 失败日志：60s 重载后 CF 直接回 200 真登录页、不发 cf_clearance，原来要干等到 95s 判失败。
READY_NO_COOKIE = 3


def pass_cloudflare(page, log, url=LOGIN_URL, sleep=None, snap_name="unknown", accept_ready=False):
    try:
        return _pass_cloudflare(page, log, url, sleep, snap_name, accept_ready)
    except BaseException:
        unblock(page)
        raise


def _pass_cloudflare(page, log, url=LOGIN_URL, sleep=None, snap_name="unknown", accept_ready=False):
    """拦重资源、加载 url，等到 cf_clearance。拿到后 window.stop() 停住页面，拦截保持开着
    （CF 过后会跳回真正的页面，SPA 一启动就要下几 MB 的 JS）。没过就存快照后抛 RuntimeError。
    sleep(秒) 用任务的 ctx.sleep，这样等待期间面板点「取消」或浏览器被关能马上响应。"""
    sleep = sleep or (lambda s: page.wait_for_timeout(s * 1000))
    block(page)
    log("加载页面过 Cloudflare（已拦重资源）…")
    t0 = time.monotonic()
    old_clearance = _cf_clearance(page)   # 之前就有的不算这次拿到的（重新登录时 profile 里可能有旧的）
    nav_fails, last_goto = 0, 0.0

    def goto():
        # 单次导航不超过剩余预算，免得代理挂住时一次 goto 就拖过 95s
        nonlocal nav_fails, last_goto
        ok = _goto(page, url, timeout=max(5, CF_BUDGET - (time.monotonic() - t0)))
        last_goto = time.monotonic() - t0
        nav_fails = 0 if ok else nav_fails + 1
        return ok

    committed = goto()
    reloaded, cookie_reloaded, stuck_since, last_click = False, False, None, 0.0
    ready_since = None   # 没有 cf_clearance 但页面已就绪的起始时刻
    while True:
        # 已有 cookie 不代表本次导航已完成，更不代表 reauth 已打开真页面。
        state = _page_state(page)
        clearance = _cf_clearance(page)
        if committed and clearance and _api_page_ready(state):
            break
        if accept_ready and committed and not clearance and _api_page_ready(state):
            ready_since = time.monotonic() if ready_since is None else ready_since
            if time.monotonic() - ready_since >= READY_NO_COOKIE:
                log("没拿到 cf_clearance，但已经打开正常的 claude.ai 页面，按已过 Cloudflare 处理")
                break
        else:
            ready_since = None
        el = time.monotonic() - t0
        if el > CF_BUDGET or nav_fails >= NAV_MAX_FAILS:
            if committed:
                reason = _page_problem(state, require_nonce=False)
            else:
                reason = "导航未成功提交" + (f"（连续 {nav_fails} 次）" if nav_fails > 1 else "")
            reason = f"CF/页面未就绪：{reason}"
            snap = snapshot(page, snap_name, reason)
            raise PagePreparationError(reason + (f"，快照 {snap}" if snap else ""))
        if not committed:
            # 停在浏览器错误页上，等多久都不会自己好
            if el - last_goto >= NAV_RETRY_AFTER:
                log(f"页面没打开（导航失败 {nav_fails} 次），重新打开（{el:.0f}s）")
                committed = goto()
            sleep(0.4)
            continue
        # 这次新拿到了 cf_clearance 却还在挑战页：挑战已经过了，只是没跳回去，重新打开一次
        if clearance and clearance != old_clearance and state.get("challenge"):
            stuck_since = el if stuck_since is None else stuck_since
            if not cookie_reloaded and el - stuck_since > CF_COOKIE_STUCK and el - last_goto > CF_COOKIE_STUCK:
                cookie_reloaded = True
                log(f"已拿到 cf_clearance 但还停在挑战页 {el - stuck_since:.0f}s，重新打开一次")
                committed = goto()
                continue
        elif not state.get("read_error"):
            stuck_since = None
        # 8s 后开始找交互式验证框（自动挑战一般 15s 内自己过）；20s 后才按坐标点
        if el > 8 and el - last_click > 6 and _click_turnstile(page, coordinate=el > 20):
            last_click = el
            log(f"已点 Cloudflare 验证框（{el:.0f}s）")
        # 刚重新打开过（导航重试或上面那次）就不紧接着再重载
        if not reloaded and el > CF_RELOAD_AFTER and el - last_goto > 15:
            reloaded = True
            log(f"{CF_RELOAD_AFTER}s 还没过 Cloudflare，重新加载一次")
            committed = goto()
        sleep(0.4)
    try:
        page.evaluate("window.stop()")
    except Exception:
        pass
    log(f"已过 Cloudflare（{time.monotonic() - t0:.0f}s）")


def snapshot(page, name, reason):
    """存一份失败现场：截图 + 页面结构。返回文件名前缀；失败返回 None"""
    try:
        SNAP_DIR.mkdir(parents=True, exist_ok=True)
        stem = time.strftime("%m%d-%H%M%S") + "_" + re.sub(r'[<>:"/\\|?*\s]', "_", name)[:60]
        info = {"reason": reason, "url": page.url, "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "frames": [f.url[:160] for f in page.frames],
                "cookies": sorted(n for n in cookie_names(page) if n not in ("sessionKey",))}
        try:
            info.update(page.evaluate("""() => ({
                title: document.title,
                cfIframes: [...document.querySelectorAll('iframe')].map(f => (f.src || '').slice(0, 120) + ' ' + (f.title || '')),
                text: (document.body ? document.body.innerText : '').replace(/\\s+/g, ' ').slice(0, 1500),
            })"""))
        except Exception as e:
            info["evaluate_error"] = type(e).__name__
        (SNAP_DIR / f"{stem}.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), "utf-8")
        try:
            page.screenshot(path=str(SNAP_DIR / f"{stem}.png"), timeout=10000)
        except Exception:
            pass
        # 只留最新的 SNAP_KEEP 份
        olds = sorted(SNAP_DIR.glob("*.json"))[:-SNAP_KEEP]
        for j in olds:
            j.unlink(missing_ok=True)
            j.with_suffix(".png").unlink(missing_ok=True)
        return f"logs/cf_fail/{stem}"
    except Exception:
        return None


# ---------- 和真前端一致的请求头 ----------

_IDS_JS = """() => {
    const get = n => {
        const c = document.cookie.split('; ').find(c => c.startsWith(n + '='));
        return c ? decodeURIComponent(c.slice(n.length + 1)) : '';
    };
    const year = '; path=/; max-age=31536000; SameSite=Lax; Secure';
    // 格式照抄真前端：device / activity 是裸 uuid，ajs_anonymous_id 是 claudeai.v1.<uuid>
    if (!get('anthropic-device-id')) document.cookie = 'anthropic-device-id=' + crypto.randomUUID() + year;
    if (!get('ajs_anonymous_id')) document.cookie = 'ajs_anonymous_id=claudeai.v1.' + crypto.randomUUID() + year;
    if (!get('activitySessionId')) document.cookie = 'activitySessionId=' + crypto.randomUUID() + '; path=/; SameSite=Lax; Secure';
    const d = document.documentElement.dataset;
    return {device: get('anthropic-device-id'), anon: get('ajs_anonymous_id').replace(/^"|"$/g, ''),
            activity: get('activitySessionId'), sha: d.gitHash || '', build: d.buildTimestamp || '', version: d.version || ''};
}"""

_HTML_META_JS = """async () => {
    const r = await fetch('/login', {credentials: 'include'});
    const d = new DOMParser().parseFromString(await r.text(), 'text/html').documentElement.dataset;
    return {sha: d.gitHash || '', build: d.buildTimestamp || '', version: d.version || ''};
}"""


def client_headers(page):
    """和真前端主 API 客户端一致的第一方请求头。当前页必须在 claude.ai 同源。"""
    info = page.evaluate(_IDS_JS)
    if not info["sha"]:
        # 当前文档被 window.stop() 截断、<html> 属性没解析到：再拉一次 /login 读（约 150KB）
        try:
            info.update(page.evaluate(_HTML_META_JS))
        except Exception:
            pass
    # 前端拿不到这些值时发的就是 "unknown"（见登录页内联脚本 dataset.gitHash ?? "unknown"）
    return {
        "Accept": "*/*",
        "Content-Type": "application/json",
        "anthropic-client-platform": "web_claude_ai",
        "anthropic-client-version": info["version"] or "unknown",
        "anthropic-client-build": info["build"] or "unknown",
        "anthropic-client-sha": info["sha"] or "unknown",
        "anthropic-client-capabilities": CLIENT_CAPABILITIES,
        "anthropic-device-id": info["device"],
        "anthropic-anonymous-id": info["anon"],
        "x-activity-session-id": info["activity"],
    }


def describe_headers(h):
    """日志用：只露 build 和 sha 前 8 位"""
    return f"build={h.get('anthropic-client-build')} sha={str(h.get('anthropic-client-sha'))[:8]}"


def utc_offset(page):
    """和前端一样：new Date().getTimezoneOffset()（美东夏令时是 240）。取不到返回 0"""
    try:
        return int(page.evaluate("new Date().getTimezoneOffset()"))
    except Exception:
        return 0


# ---------- 浏览器内 fetch ----------

# fetch 里 JS 不允许设的头（浏览器会自动带正确的），传了会被忽略/告警，先滤掉
_FETCH_FORBIDDEN = {"origin", "referer", "host", "content-length", "cookie", "connection"}


def fetch(page, method, url, headers, body=None, timeout_ms=30000):
    """浏览器内 fetch：走真·浏览器网络栈（真 TLS/HTTP2 指纹 + cookie + 代理），和手动操作一样。
    page.request 是 Playwright 驱动(Node)那边发的、TLS 指纹对不上，所以不用它。要求当前页和接口同源。
    body 为 None 时不带请求体（GET / DELETE）。返回 (status, data)：data 是解析好的 JSON（可能是列表），
    不是 JSON 时是 {"_text": 前 300 字}。

    AbortController 把 fetch（含读 body）限在 timeout_ms 内，到点当作没拿到响应抛 RuntimeError。
    （页面本身卡在 CDP 层时这个也盖不住，那种由面板 6 分钟看门狗强杀兜底）"""
    hd = {k: v for k, v in headers.items() if k.lower() not in _FETCH_FORBIDDEN}
    res = page.evaluate(
        """async ({method, url, body, headers, timeoutMs}) => {
            const ctrl = new AbortController();
            const timer = setTimeout(() => ctrl.abort(), timeoutMs);
            try {
                const r = await fetch(url, {method, headers, body: body == null ? undefined : JSON.stringify(body),
                                           credentials: 'include', signal: ctrl.signal});
                const text = await r.text();
                clearTimeout(timer);
                return {ok: true, status: r.status, ct: r.headers.get('content-type') || '', text};
            } catch (e) { clearTimeout(timer); return {ok: false, err: '' + e}; }
        }""",
        {"method": method, "url": url, "body": body, "headers": hd, "timeoutMs": timeout_ms},
    )
    if not res.get("ok"):
        raise RuntimeError(f"浏览器内请求失败：{res.get('err')}")
    txt = res.get("text") or ""
    if "json" in (res.get("ct") or ""):
        try:
            return res["status"], json.loads(txt)
        except Exception:
            pass
    return res["status"], {"_text": txt[:300]}


def post(page, url, body, headers, timeout_ms=30000):
    """浏览器内 fetch 发 POST（见 fetch）。data 不是 JSON 对象时是 {"_text": …}"""
    s, d = fetch(page, "POST", url, headers, body, timeout_ms)
    return s, (d if isinstance(d, dict) else {"_text": str(d)[:300]})


def ensure_ready(page, log, sleep, what, snap_name):
    """确认已登录；cf_clearance 没有、或当前页不在 claude.ai 同源（比如自动打开的浏览器还在恢复页面），
    就轻量加载一次 /new 补上，补完取消拦截。浏览器内 fetch 必须同源：跨源带 cookie 会被 CORS 拦。
    what 是报错里说的要做的事。返回 True = 刚过了 CF：那时页面是加载到一半被 window.stop() 停住的，不能拿来出码。"""
    names = cookie_names(page)
    if "sessionKey" not in names:
        raise RuntimeError(f"这个浏览器没登录（没有 sessionKey），先打开已登录的身份再{what}")
    if "cf_clearance" in names and page.url.startswith(BASE):
        return False
    log("补 Cloudflare 放行（拿 cf_clearance）…")
    try:
        pass_cloudflare(page, log, url=BASE + "/new", sleep=sleep, snap_name=snap_name)
    finally:
        unblock(page)
    return True


def remember_url(page, path):
    """用 history.pushState 把地址改成 path：关浏览器时会话恢复记住的就是它，下次打开直接到这个页面。
    不真的打开它，省一个页面文档的流量（原来 goto /new 要多下 100~300KB）。"""
    try:
        page.evaluate("(p) => history.pushState(null, '', p)", path)
    except Exception:
        pass


# ---------- 浏览器里自己出 hCaptcha 码（不花打码费） ----------
# 真前端就是这么拿码的：页面里加载官方 hCaptcha，隐形模式 execute，风险分低就静默出码，高了才弹选图题。
# 2026-10-28 实测 17 次出码 15 次静默通过；没过（弹题 / 超时）返回 None，由调用方决定要不要用打码平台兜底。
# 码是同一个浏览器、同一个 IP 出的，和后面的接口请求一致（打码平台的码是它们自己服务器出的）。
#
# 踩过的坑：
# 1) CSP：claude.ai 的 script-src 是 nonce + strict-dynamic，注入的脚本必须带页面的 nonce。而过 CF 后停住的
#    其实是 CF 中间页（CSP default-src 'none'，什么都加载不了），所以要先正常打开一次真登录页（open_real_login）。
# 2) Camoufox 的 page.evaluate 跑在隔离世界，看不到页面主世界的 window.hcaptcha，主世界也调不到隔离世界设的回调。
#    所以插带 nonce 的内联 <script>（天然在主世界执行）来驱动 hCaptcha，结果写到隐藏元素 #__hc 的 data-* 上，
#    隔离世界读 DOM 拿结果（DOM 两边共享）。
# 3) page.route 开着时浏览器完全不走缓存：hCaptcha 的指纹脚本 hsw.js（约 650KB）每出一次码就重下一遍。
#    所以打开真登录页后立刻停住页面、取消拦截，之后第二次出码就走缓存了。

HCAPTCHA_JS = "https://js.hcaptcha.com/1/api.js?render=explicit&onload=__hcOnload&recaptchacompat=off"

_RUN_MAIN_JS = """({code, nonce}) => {
    const s = document.createElement('script');
    s.nonce = nonce; s.textContent = code;
    (document.head || document.documentElement).appendChild(s);
    s.remove();
    return true;
}"""

_BOOT_CODE = """(() => {
    let o = document.getElementById('__hc');
    if (!o) { o = document.createElement('div'); o.id = '__hc'; o.hidden = true; document.documentElement.appendChild(o); }
    o.dataset.loaded = '';   // 清掉同一页面上次加载留下的结果（上次 script-error 不代表这次也失败）
    o.dataset.csp = '';
    if (window.hcaptcha) { o.dataset.loaded = 'loaded'; return; }
    const seq = String((Number(o.dataset.loadseq) || 0) + 1);
    o.dataset.loadseq = seq;
    const mine = () => o.dataset.loadseq === seq;
    const old = document.getElementById('__hc_loader');
    if (old) old.remove();
    if (window.__hcCspHandler) document.removeEventListener('securitypolicyviolation', window.__hcCspHandler);
    window.__hcCspHandler = e => {
        if (mine() && /hcaptcha|inline/.test(e.blockedURI || ''))
            o.dataset.csp = e.effectiveDirective + ': ' + (e.blockedURI || '').split('?')[0].slice(0, 160);
    };
    document.addEventListener('securitypolicyviolation', window.__hcCspHandler);
    window.__hcOnload = () => { if (mine()) o.dataset.loaded = 'loaded'; };
    const s = document.createElement('script');
    s.id = '__hc_loader';
    s.src = '%s'; s.async = true; s.nonce = document.currentScript.nonce;
    s.onerror = () => { if (mine()) o.dataset.loaded = 'script-error'; };
    document.head.appendChild(s);
})();"""

# 每次出码新建一个隐形组件（上一个先移除）；结果、出码时刻写到 #__hc 上。
# 每次出码编一个序号 seq：旧组件（被移除的、超时没等到的）的回调晚到时只记一笔 stale，不许改这次的状态——
# 不然旧组件晚到的码（可能是别的 sitekey，比如注册时 send 的码）、报错、弹题会被当成这次的结果。
_EXEC_CODE = """(() => {
    const o = document.getElementById('__hc');
    if (o.dataset.wid) { try { hcaptcha.remove(o.dataset.wid); } catch (e) {} }
    if (o.dataset.box) { const b = document.getElementById(o.dataset.box); if (b) b.remove(); }
    const seq = String((Number(o.dataset.seq) || 0) + 1);
    Object.assign(o.dataset, {seq, state: 'running', opened: '', token: '', err: '', ms: '', at: '', wid: '', box: ''});
    const mine = () => o.dataset.seq === seq;
    const late = () => { o.dataset.stale = String((Number(o.dataset.stale) || 0) + 1); };
    const t0 = Date.now();
    const box = document.createElement('div');
    box.id = '__hc_box_' + seq;
    o.dataset.box = box.id;
    (document.body || document.documentElement).appendChild(box);
    try {
        const id = hcaptcha.render(box, {sitekey: '%s', size: 'invisible',
            'open-callback': () => { mine() ? (o.dataset.opened = '1') : late(); }});   // 弹出了选图题
        o.dataset.wid = String(id);
        hcaptcha.execute(id, {async: true})
            .then(r => mine() ? Object.assign(o.dataset, {token: r.response, ms: String(Date.now() - t0), at: String(Date.now()), state: 'ok'}) : late())
            .catch(e => mine() ? Object.assign(o.dataset, {err: String(e), ms: String(Date.now() - t0), state: 'error'}) : late());
    } catch (e) { Object.assign(o.dataset, {err: 'render: ' + e, state: 'error'}); }
})();"""

# 不出了：移除当前组件（弹出来的选图题跟着关掉，不留在用户还开着的窗口上），序号加一让它晚到的回调作废
_STOP_CODE = """(() => {
    const o = document.getElementById('__hc');
    if (!o) return;
    if (o.dataset.wid) { try { hcaptcha.remove(o.dataset.wid); } catch (e) {} }
    if (o.dataset.box) { const b = document.getElementById(o.dataset.box); if (b) b.remove(); }
    if (window.__hcCspHandler) document.removeEventListener('securitypolicyviolation', window.__hcCspHandler);
    const loader = document.getElementById('__hc_loader');
    if (loader) loader.remove();
    o.dataset.loadseq = String((Number(o.dataset.loadseq) || 0) + 1);
    Object.assign(o.dataset, {seq: String((Number(o.dataset.seq) || 0) + 1), wid: '', box: '', state: 'stopped'});
})();"""

_READ_JS = """() => { const o = document.getElementById('__hc');
    return o ? Object.assign({age: o.dataset.at ? Date.now() - Number(o.dataset.at) : null}, o.dataset) : null; }"""

# 页面里第一次出码要先下载 hCaptcha 组件（newassets 约 1~1.7MB）走住宅代理，代理慢时要 40~60 秒，之后再出码 1~2 秒
# （10-29 实验：全新页面第一次 39.6s / 52.2s / 60.0s，第二次起 1.5s）。原来等 40 秒、超时就删组件重出，
# 把下了一半的进度扔掉，常常再超时一次。所以一次等足 90 秒，超时不重出（只有组件报错才重出）。
FIRST_WAIT = 90


class PagePreparationError(RuntimeError):
    """没有可用的同源业务页面；切换验证码提供方也不能修复它。"""


class CaptchaInitError(RuntimeError):
    """页面内验证码初始化失败，可在页面有效且配置允许时兜底。"""


class CaptchaNavigationError(CaptchaInitError):
    """初始化或取码期间文档发生变化，可重新准备页面一次。"""


def _check_page_open(page):
    if page.is_closed():
        raise BrowserClosed("浏览器页面已关闭")
    browser = page.context.browser
    if browser is not None and not browser.is_connected():
        raise BrowserClosed("浏览器已断开")


_PAGE_STATE_JS = """() => {
    const root = document.documentElement;
    const d = root ? root.dataset : {};
    const nonce = [...document.querySelectorAll('script[nonce]')].map(s => s.nonce).find(Boolean) || '';
    return {origin: location.origin, path: location.pathname, ready: document.readyState,
        body: !!document.body, nonce,
        app: !!(d.gitHash || d.buildTimestamp || document.querySelector('#__next, #__NEXT_DATA__, script[src*="/_next/"]')),
        challenge: !!document.querySelector('#challenge-running, #challenge-stage, #challenge-form')
            || /just a moment|attention required/i.test(document.title)};
}"""


def _page_state(page):
    _check_page_open(page)
    try:
        return page.evaluate(_PAGE_STATE_JS)
    except PlaywrightError as e:
        _check_page_open(page)
        return {"read_error": type(e).__name__}


def _api_page_ready(state):
    return (state.get("origin") == BASE and state.get("body") and state.get("app")
            and state.get("ready") in ("interactive", "complete") and not state.get("challenge"))


def _page_problem(state, require_nonce=True):
    if state.get("read_error"):
        return "页面执行环境正在变化（" + state["read_error"] + "）"
    if state.get("origin") != BASE:
        return "页面不在 claude.ai 同源"
    if state.get("challenge"):
        return "仍在 Cloudflare 挑战页"
    if not state.get("body"):
        return "页面缺少 body"
    if not state.get("app"):
        return "缺少业务页面标识（可能是错误页或页面结构已变化）"
    if state.get("ready") not in ("interactive", "complete"):
        return "页面文档尚未解析完成"
    if require_nonce and not state.get("nonce"):
        return "业务页面缺少 CSP nonce"
    return "业务页面已就绪"


def _page_settling(state):
    """页面正在跳转/加载中的暂时状态（执行环境在换、文档还没解析完、还没 body），等一会儿会自己好"""
    return bool(state.get("read_error") or not state.get("body")
                or state.get("ready") not in ("interactive", "complete"))


def ensure_api_page(page, sleep=None, wait=15):
    """打码平台兜底前确认页面可用，避免在挑战页或错误页上白花打码费用。
    出码期间页面自己跳转了（重新登录 reauth 登出后的跳转等），新文档还在加载，最多等 wait 秒让它落地；
    挑战页、错误页这类不会自己好的状态立刻判失败。"""
    sleep = sleep or (lambda s: page.wait_for_timeout(s * 1000))
    end = time.monotonic() + wait
    state = _page_state(page)
    while not _api_page_ready(state) and _page_settling(state) and time.monotonic() < end:
        sleep(0.25)
        state = _page_state(page)
    if not _api_page_ready(state):
        raise PagePreparationError(_page_problem(state, require_nonce=False))


# 过 CF 后主文档要这么久没有新的导航请求才算稳定。11-11 诊断：CF 挑战表单有时在「已过 CF」后约 2.7s
# 再 POST 一次 /login，把刚复用的页面换掉，正在下载的 hCaptcha api.js 随之被取消（NS_BINDING_ABORTED）。
SETTLE_QUIET = 4
SETTLE_MAX = 10


def _is_main_document(page, request):
    try:
        return request.resource_type == "document" and request.frame == page.main_frame
    except Exception:
        return False


def _main_document_request(page, request):
    """主框架换文档（页面要跳走了）。被拦成 204 的 ?attempt 重试不算：页面并没有换。"""
    return _is_main_document(page, request) and not (_retry_intercepted(page) and _is_retry_navigation(request))


def wait_document_settled(page, log, sleep=None, quiet=SETTLE_QUIET, budget=SETTLE_MAX):
    """过 CF 后等主文档稳定：quiet 秒内主框架没有新的文档请求、且页面就绪。拦截保持开着（由调用方撤销），
    中途换了新文档就在就绪后 window.stop()，和 open_real_login 一样不下前端 JS。返回是否稳定。"""
    sleep = sleep or (lambda s: page.wait_for_timeout(s * 1000))
    started = time.monotonic()
    last, navs = [started], [0]

    def on_request(request):
        if _main_document_request(page, request):
            last[0] = time.monotonic()
            navs[0] += 1

    page.on("request", on_request)
    try:
        while time.monotonic() - started < budget:
            sleep(0.25)
            if time.monotonic() - last[0] < quiet:
                continue
            state = _page_state(page)
            if _api_page_ready(state) and state.get("nonce"):
                if navs[0]:
                    try:
                        page.evaluate("window.stop()")
                    except PlaywrightError:
                        _check_page_open(page)
                        continue
                log(f"页面已稳定（等了 {time.monotonic() - started:.1f}s"
                    + (f"，期间又跳转了 {navs[0]} 次" if navs[0] else "") + "）")
                return True
            if not _page_settling(state):
                break   # 错误页、挑战页这类不会自己好，交给 open_real_login
    finally:
        page.remove_listener("request", on_request)
    log(f"页面 {time.monotonic() - started:.1f}s 内没稳定下来（跳转 {navs[0]} 次），重新打开")
    return False


def prepare_captcha_page(page, log, url=LOGIN_URL, sleep=None, quiet=SETTLE_QUIET, budget=SETTLE_MAX):
    """等 CF 后的文档稳定再复用；仅在文档不可用时重新导航，保留 reauth 参数。
    quiet / budget：多久没有新跳转才算稳定、最多等多久（自动注册放宽，见 claude_register.SETTLE_QUIET）。"""
    if sleep:
        sleep(0.01)
    if not wait_document_settled(page, log, sleep, quiet=quiet, budget=budget):
        return open_real_login(page, log, url=url, sleep=sleep)
    nonce = page_nonce(page)
    if nonce:
        unblock(page)
        log("复用当前 Claude 页面加载 hCaptcha（省去重复导航）")
        return nonce
    return open_real_login(page, log, url=url, sleep=sleep)


def open_real_login(page, log, url=LOGIN_URL, sleep=None):
    """最多准备两次真页面；文档就绪后才 stop，始终撤销本模块的资源拦截。"""
    sleep = sleep or (lambda s: page.wait_for_timeout(s * 1000))
    what = urlsplit(url).path
    started = time.monotonic()
    state = {}
    for attempt in (1, 2):
        sleep(0.01)  # 使用 ctx.sleep 时，同时检查取消和浏览器关闭。
        block(page)
        status, nav_error = None, None
        try:
            try:
                response = page.goto(url, timeout=20000, wait_until="commit")
                status = response.status if response else None
                if response is None:
                    nav_error = "没有导航响应"
            except PlaywrightError as e:
                _check_page_open(page)
                nav_error = type(e).__name__
            end = time.monotonic() + 12
            while time.monotonic() < end:
                state = _page_state(page)
                if nav_error is None and _api_page_ready(state) and state.get("nonce") and status < 400:
                    page.evaluate("window.stop()")
                    log(f"已打开{what}（{time.monotonic() - started:.1f}s）")
                    return state["nonce"]
                if status is not None and status >= 400 and not state.get("challenge"):
                    break
                sleep(0.25)
        finally:
            unblock(page)
        # 不输出 nonce、查询参数、cookie 或邀请链接。
        reason = _page_problem(state)
        log(f"页面准备 {attempt}/2：{reason}；HTTP={status or '未知'}；导航={nav_error or '已提交'}")
        if attempt == 1:
            sleep(0.5)
    if nav_error is None and _api_page_ready(state) and not state.get("nonce") and status < 400:
        raise CaptchaInitError("业务页面缺少 CSP nonce，无法初始化页面内 hCaptcha")
    snap = snapshot(page, "page-init", reason)
    raise PagePreparationError(f"打开{what}失败：{reason}；HTTP={status or '未知'}；导航={nav_error or '已提交'}"
                               + (f"，快照 {snap}" if snap else ""))


def page_nonce(page):
    """只从就绪的业务页面取 nonce；兼容 gitHash 缺失但仍有其它业务标识的页面。"""
    state = _page_state(page)
    return state.get("nonce", "") if _api_page_ready(state) else ""


class PageCaptcha:
    """在当前页（真登录页）里跑官方 hCaptcha 出码：load() 加载一次；start(sitekey) 开始出码、不等结果；
    wait() 拿码。弹了选图题、出错或超时都返回 None（弹题立刻返回，不干等），原因记在 fail 里。"""

    def __init__(self, page, nonce, log, sleep):
        self.page, self.nonce, self.log, self.sleep = page, nonce, log, sleep
        self.sitekey = self.label = None
        # 上次 wait() 没出码的原因："challenge" 弹了选图题 / "challenge-error" 要出题但题没加载成功 /
        # "error" 其它错误 / "timeout" 超时 / "navigated" 页面跳走了（#__hc 没了，这个页面不能再用）
        self.fail = None

    def _main(self, code):
        try:
            self.page.evaluate(_RUN_MAIN_JS, {"code": code, "nonce": self.nonce})
        except PlaywrightError as e:
            _check_page_open(self.page)
            raise CaptchaNavigationError("执行 hCaptcha 初始化时页面环境发生变化") from e

    def _read(self):
        """#__hc 上的状态；页面跳走了（元素没了）返回 None"""
        try:
            return self.page.evaluate(_READ_JS)
        except PlaywrightError as e:
            _check_page_open(self.page)
            raise CaptchaNavigationError("读取 hCaptcha 状态时页面环境发生变化") from e

    def stop(self):
        """不出了：移除组件，弹出来的选图题一起关掉。页面已经没了也不报错"""
        try:
            self._main(_STOP_CODE)
        except Exception:
            pass

    def load(self, budget=30):
        """脚本错误重试一次，共享总预算；仅记录验证码资源的失败，不记录凭据。"""
        t = time.monotonic()
        errors = []

        def captcha_resource(url):
            host = urlsplit(url).hostname or ""
            return host == "hcaptcha.com" or host.endswith(".hcaptcha.com")

        def failed(request):
            if captcha_resource(request.url):
                u = urlsplit(request.url)
                errors.append(f"网络 {u.hostname}{u.path[:100]}: {request.failure}")
                del errors[:-5]

        def response_received(response):
            if captcha_resource(response.url) and response.status >= 400:
                u = urlsplit(response.url)
                errors.append(f"HTTP {response.status} {u.hostname}{u.path[:100]}")
                del errors[:-5]

        navigated = []

        def document_request(request):
            # 主文档开始换了：老页面上的脚本请求会被取消，新导航慢时老页面一直不消失、#__hc 还在，
            # 原来要干等到 budget 超时（11-09 david.gutierrez）。看到就马上当页面跳转处理。
            if _main_document_request(self.page, request):
                navigated.append(1)

        self.page.on("requestfailed", failed)
        self.page.on("response", response_received)
        self.page.on("request", document_request)
        try:
            for attempt in (1, 2):
                self.sleep(0.01)
                self._main(_BOOT_CODE % HCAPTCHA_JS)
                while time.monotonic() - t < budget:
                    if navigated:
                        raise CaptchaNavigationError("加载 hCaptcha 时页面跳转（主文档发起了新的导航）")
                    state = self._read()
                    if state is None:
                        raise CaptchaNavigationError("加载 hCaptcha 时页面跳转，组件已不存在")
                    if state.get("loaded") == "loaded":
                        self.log(f"页面里的 hCaptcha 已加载（{time.monotonic() - t:.1f}s）")
                        return
                    if state.get("csp"):
                        raise CaptchaInitError("hCaptcha 被 CSP 拦截：" + state["csp"])
                    if state.get("loaded") == "script-error":
                        detail = "；".join(errors) or "脚本 error 事件（尚无网络/CSP详情）"
                        self.log(f"hCaptcha 脚本加载失败 {attempt}/2：{detail}")
                        if attempt == 2:
                            raise CaptchaInitError("页面里加载 hCaptcha 脚本失败：" + detail)
                        self.sleep(0.5)
                        break
                    self.sleep(0.3)
                else:
                    detail = "；".join(errors) or "未收到脚本加载完成回调"
                    raise CaptchaInitError(f"页面里的 hCaptcha {budget}s 没加载完：{detail}")
        finally:
            self.page.remove_listener("requestfailed", failed)
            self.page.remove_listener("response", response_received)
            self.page.remove_listener("request", document_request)

    def start(self, sitekey, label):
        self.sitekey, self.label = sitekey, label
        self._main(_EXEC_CODE % sitekey)

    def wait(self, budget=FIRST_WAIT, max_age=100):
        """等这次出码。静默出码返回 token；码放太久（hCaptcha 码 120s 过期）就自动重出一次。
        页面跳走了（#__hc 没了）立刻返回 None、fail = "navigated"，不白等到超时"""
        t = time.monotonic()
        self.fail = None
        while time.monotonic() - t < budget:
            st = self._read()
            if st is None:
                self.log(f"浏览器内出码({self.label})：页面跳走了，这个页面上的组件没了")
                self.fail = "navigated"
                return None
            if st.get("state") == "ok":
                if st.get("age") is not None and st["age"] > max_age * 1000:
                    self.log(f"浏览器内出的码({self.label})已经放了 {st['age'] // 1000}s，重出一个")
                    self.start(self.sitekey, self.label)
                    t = time.monotonic()
                    continue
                self.log(f"浏览器内出码({self.label})：静默通过（{int(st.get('ms') or 0) / 1000:.1f}s）")
                return st["token"]
            if st.get("opened"):
                self.log(f"浏览器内出码({self.label})：弹了选图题")
                self.fail = "challenge"
                return None
            if st.get("state") == "error":
                self.log(f"浏览器内出码({self.label})出错：{st.get('err', '')[:120]}")
                self.fail = "challenge-error" if st.get("err") == "challenge-error" else "error"
                return None
            self.sleep(0.5)
        self.log(f"浏览器内出码({self.label})：{budget}s 没出码")
        self.fail = "timeout"
        return None

    def poll(self, deadline, interval=3, stop_on_challenge=False):
        """到 deadline（monotonic）之前每 interval 秒查一次，出了码就返回 token。
        弹了选图题：stop_on_challenge=True 立刻返回 None、fail = "challenge"（交给调用方 F5 刷新）；
        False（刷新后用）不算失败、继续查。页面跳走 / 组件报错立刻返回 None（不会再出码了）；到点没出码 fail = "timeout"。"""
        self.fail = None
        started, challenged = time.monotonic(), False
        while True:
            st = self._read()
            if st is None:
                self.log(f"浏览器内出码({self.label})：页面跳走了，这个页面上的组件没了")
                self.fail = "navigated"
                return None
            if st.get("state") == "ok":
                self.log(f"浏览器内出码({self.label})：出码了（检查了 {time.monotonic() - started:.0f}s）")
                return st["token"]
            if st.get("state") == "error":
                self.log(f"浏览器内出码({self.label})出错：{st.get('err', '')[:120]}")
                self.fail = "challenge-error" if st.get("err") == "challenge-error" else "error"
                return None
            if st.get("opened") and stop_on_challenge:
                self.log(f"浏览器内出码({self.label})：弹了选图题（检查了 {time.monotonic() - started:.0f}s）")
                self.fail = "challenge"
                return None
            if st.get("opened") and not challenged:
                challenged = True
                self.log(f"浏览器内出码({self.label})：又弹了选图题，继续每 {interval}s 查一次")
            left = deadline - time.monotonic()
            if left <= 0:
                self.fail = "timeout"
                return None
            self.sleep(min(interval, left))


class NavTrace:
    """跳转诊断（11-20 用户要求查清「过 CF 后 12~22s 页面自己又跳一次」是谁发起的）：
    记下主框架的每次文档请求（时刻、方法、路径、查询参数名、从哪个请求重定向来、POST 表单字段名）和响应状态、
    前端控制台的报错/警告、被拦掉或失败的脚本。回调里只往列表里加（不直接写任务日志），最后 dump() 一次写出。
    不记查询参数的值、cookie、表单值（可能带 token）。"""

    MAX_LINES = 40

    def __init__(self, page):
        self.page, self.t0, self.lines = page, time.monotonic(), []
        self.console = self.scripts = 0
        self._handlers = {"request": self._request, "response": self._response,
                          "requestfailed": self._failed, "console": self._console}
        for ev, fn in self._handlers.items():
            page.on(ev, fn)

    def _add(self, text):
        if len(self.lines) < self.MAX_LINES:
            self.lines.append(f"{time.strftime('%H:%M:%S')} +{time.monotonic() - self.t0:.1f}s {text}")

    @staticmethod
    def _where(request):
        u = urlsplit(request.url)
        keys = sorted({k for k, _ in parse_qsl(u.query, keep_blank_values=True)})
        host = "" if f"{u.scheme}://{u.netloc}" == BASE else u.netloc
        return f"{request.method} {host}{u.path}" + (f"?[{','.join(keys)}]" if keys else "")

    def _request(self, request):
        try:
            if not _is_main_document(self.page, request):
                return
            text = "文档请求 " + self._where(request)
            if _is_retry_navigation(request):
                text += "（前端重试，已回 204 拦下）" if _retry_intercepted(self.page) else "（前端重试，没拦）"
            prev = request.redirected_from
            if prev is not None:
                text += f" ← 重定向自 {self._where(prev)}"
            if request.method == "POST":
                body = request.post_data or ""
                fields = sorted({k for k, _ in parse_qsl(body, keep_blank_values=True)})[:10]
                text += f" 表单字段[{','.join(fields)}]" if fields else f" 请求体 {len(body)} 字节"
            self._add(text)
        except Exception:
            pass

    def _response(self, response):
        try:
            if _is_main_document(self.page, response.request):
                loc = response.headers.get("location")
                self._add(f"文档响应 {response.status} {self._where(response.request)}"
                          + (f" → {urlsplit(loc).path}" if loc else ""))
        except Exception:
            pass

    def _failed(self, request):
        try:
            if _is_main_document(self.page, request):
                self._add(f"文档请求失败 {self._where(request)}：{request.failure}")
            elif request.resource_type == "script":
                self.scripts += 1
                if self.scripts <= 5:
                    self._add(f"脚本没加载 {self._where(request)}：{request.failure}")
        except Exception:
            pass

    # 每个号都有、没信息量的控制台噪音（11-20 第一批诊断里占满了 8 条名额）
    CONSOLE_NOISE = ("Permissions Policy: Skipping unsupported feature", "WebRTC: ICE failed")

    def _console(self, msg):
        try:
            if msg.type in ("error", "warning") and not any(n in msg.text for n in self.CONSOLE_NOISE):
                self.console += 1
                if self.console <= 8:
                    self._add(f"控制台{msg.type} " + " ".join(msg.text.split())[:200])
        except Exception:
            pass

    def dump(self, log):
        for ev, fn in self._handlers.items():
            try:
                self.page.remove_listener(ev, fn)
            except Exception:
                pass
        log(f"[跳转诊断] 共 {len(self.lines)} 条（没加载的脚本 {self.scripts} 个，控制台报错/警告 {self.console} 条）：")
        for line in self.lines:
            log("[跳转诊断] " + line)


def reload_page(page, log, sleep, timeout=90):
    """像按 F5 一样刷新当前页，等到页面 load 完成、业务页面就绪，返回新页面的 CSP nonce。
    完整刷新会下前端 JS（约 6MB），代理慢时要几十秒，所以超时给 90s。刷完不是可用的 claude.ai 页面就抛 PagePreparationError。"""
    sleep(0.01)
    unblock(page)
    started = time.monotonic()
    try:
        if _is_retry_url(page.url):
            # 地址里带着前端重试的 ?attempt（重试拦下之前就跳过去了）：原样 reload 会被拦成 204、页面不动，
            # 去掉这个参数再打开同一页
            u = urlsplit(page.url)
            query = urlencode([(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True) if k != RETRY_PARAM])
            page.goto(u._replace(query=query).geturl(), wait_until="load", timeout=timeout * 1000)
        else:
            page.reload(wait_until="load", timeout=timeout * 1000)
    except PlaywrightError as e:
        _check_page_open(page)
        raise PagePreparationError(f"刷新页面失败（{type(e).__name__}）") from e
    ensure_api_page(page, sleep)
    nonce = page_nonce(page)
    if not nonce:
        raise PagePreparationError("刷新后" + _page_problem(_page_state(page)))
    log(f"页面刷新完成（{time.monotonic() - started:.1f}s）")
    return nonce


WHY = {"challenge": "弹了选图题","challenge-error": "要出题但题没加载成功", "error": "出错",
       "timeout": "超时", "navigated": "页面跳走了"}


def page_token(page, log, sleep, sitekey, label, cf_passed):
    """在已登录号的 claude.ai 页面里出一个码（加入 team、授权共用），返回 (码, 没出码的原因)。
    当前页是完整的 claude.ai 真页面就直接用；刚过 CF 停住的半截页面（cf_passed）、CF 中间页等就轻量打开一次 /new
    （10-28 踩过：刚过 CF 0 秒就停住的 /new 有 nonce 但没 <body>，出码立刻 missing-captcha）。
    第一次等足 FIRST_WAIT；组件报错换新组件重出一次；页面跳走了（正在跑的前端自己跳转）就重新打开 /new 再来一次。
    最后没出码就把组件移掉，弹出来的选图题不留在窗口上（这些脚本跑完不关窗口）。
    验证码初始化失败返回原因供调用方按配置兜底；业务页面不可用仍抛异常。"""
    nonce = "" if cf_passed else page_nonce(page)
    for attempt in (1, 2):
        pc = None
        try:
            nonce = nonce or open_real_login(page, log, url=BASE + "/new", sleep=sleep)
            pc = PageCaptcha(page, nonce, log, sleep)
            pc.load()
            pc.start(sitekey, label)
            token = pc.wait()
            if not token and pc.fail == "error":
                log(f"浏览器内出码({label})出错，换个新组件重出一次")
                pc.start(sitekey, f"{label}-重出")
                token = pc.wait()
            if token:
                return token, None
            if pc.fail == "navigated":
                raise CaptchaNavigationError("出码期间页面跳转")
            why = WHY.get(pc.fail, "没出码")
        except CaptchaNavigationError as e:
            if attempt == 1:
                log(f"{e}，重新打开 /new 再出一次")
                nonce = ""
                continue
            why = str(e)
        except CaptchaInitError as e:
            why = str(e)
            log(f"浏览器内出码({label})初始化失败：{why}")
        finally:
            if pc is not None:
                pc.stop()
            unblock(page)
        sleep(0.01)  # 取消任务不进入外部打码兜底。
        ensure_api_page(page, sleep)
        return None, why


# ---------- OAuth 授权（给 Claude Code 等应用，claude_authorize 和各平台上架共用） ----------
# 抓包确认的接口（真前端就是这么发的）：
#   POST https://claude.ai/v1/oauth/{org}/authorize
#   body: response_type/client_id/organization_uuid/redirect_uri/scope/state/code_challenge/code_challenge_method
#         + client_attestation.hcaptcha_token（授权同意页的 hCaptcha，直接走打码平台）
#   关键：scope 要去掉 org:create_api_key（前端只发 user:* 那几个；带上 org:create_api_key 普通成员会 403）。
#   响应 200: {"redirect_uri": "https://platform.claude.com/oauth/code/callback?code=<CODE>&state=<STATE>"}

# 授权同意页的 hCaptcha（和注册/join 的 sitekey 都不同，抓包得到）
SITEKEY_AUTHORIZE = "91e2a8d8-760e-4422-a0b4-eed6fdc4b26e"


def raven_orgs(orgs):
    """/api/organizations 的返回里 Claude Code 能用的组织（capabilities 含 raven）。个人组织只有 ['chat']，团队组织带 raven"""
    if not isinstance(orgs, list):
        return []
    return [o for o in orgs if isinstance(o, dict) and "raven" in (o.get("capabilities") or [])]


def detect_team_org(page, log):
    """本地兜底：从登录态拉 /api/organizations，挑 Claude Code 能用的组织（见 raven_orgs）。
    多个或零个就返回空，让调用方报错。"""
    try:
        txt = page.evaluate("""async () => {
            const r = await fetch('/api/organizations', {credentials: 'include'});
            return await r.text();
        }""")
        orgs = json.loads(txt)
    except Exception as e:
        log(f"拉 /api/organizations 失败：{str(e)[:100]}")
        return ""
    raven = raven_orgs(orgs)
    if len(raven) == 1:
        log(f"本地挑到组织「{raven[0].get('name')}」（capabilities 含 raven）")
        return raven[0].get("uuid", "")
    brief = "，".join(f"{o.get('name')}={str(o.get('capabilities'))}" for o in orgs if isinstance(o, dict))
    log(f"本地没法唯一确定组织（带 raven 的有 {len(raven)} 个）：{brief}")
    return ""


TEAM_PAGE_SIZES = (100, 15)   # 成员列表一页拉多少：先试 100，接口不认就退回前端用的 15


# 下面几个 team 查询都传一个查询函数 get(path) -> (status, data)：脚本里用 browser_get（在浏览器里发），
# 面板不开浏览器时用 claude_direct.getter（伪装 Firefox 直连），两边共用同一套解析。

def browser_get(page, headers):
    """查询函数：在浏览器里 fetch GET（见 fetch）"""
    return lambda path: fetch(page, "GET", BASE + path, headers)


def team_org(get):
    """用登录态挑 team 组织（见 raven_orgs），不唯一返回空"""
    s, orgs = get("/api/organizations")
    raven = raven_orgs(orgs) if s == 200 else []
    return raven[0].get("uuid", "") if len(raven) == 1 else ""


def _team_json(get, path, what):
    s, d = get(path)
    if s != 200 or not isinstance(d, dict):
        hint = "（不是这个 team 的管理员？）" if s in (401, 403) else ""
        raise RuntimeError(f"拉不到{what}{hint}：{s} {str(d)[:200]}")
    return d


def team_members(get, org):
    """team 成员 {邮箱(小写): member}，翻页拉全（管理员才拉得到）。member 里有 account.uuid、role、seat_tier。
    GET /api/organizations/{org}/members_v2?offset=&limit=&types[]=member（抓包 2026-10-29「踢出队伍.har」）"""
    for size in TEAM_PAGE_SIZES:
        members, offset = {}, 0
        while True:
            s, d = get(f"/api/organizations/{org}/members_v2?offset={offset}&limit={size}&types%5B%5D=member")
            if s in (400, 422) and size != TEAM_PAGE_SIZES[-1]:
                break
            if s != 200 or not isinstance(d, dict) or not isinstance(d.get("data"), list):
                hint = "（不是这个 team 的管理员？）" if s in (401, 403) else ""
                raise RuntimeError(f"拉不到 team 成员列表{hint}：{s} {str(d)[:200]}")
            for row in d["data"]:
                m = row.get("member") or {}
                email = ((m.get("account") or {}).get("email_address") or "").lower()
                if email:
                    members[email] = m
            offset += len(d["data"])
            if not (d.get("pagination") or {}).get("has_more") or not d["data"]:
                return members
    raise RuntimeError("拉 team 成员列表失败")


def team_seat_state(get, org):
    """team 席位状态：(快照, 成员原始数据)。快照存进管理员目录的 team_seats.json，面板「套餐」列读它。
    接口和返回样例见 scripts/claude_team_seat.py 开头"""
    api = f"/api/organizations/{org}"
    tiers = _team_json(get, f"{api}/members/assignable_seat_tiers", "可选席位")
    limit = _team_json(get, f"{api}/members_limit", "席位数")
    counts = _team_json(get, f"{api}/members/counts", "席位人数")
    members = team_members(get, org)
    snap = {
        "updated": time.time(),
        "org": org,
        "tiers": tiers.get("assignable_seat_tiers") or [],
        "default_tier": tiers.get("default_new_member_tier"),
        "quantities": limit.get("seat_tier_quantities") or {},
        "unlimited": limit.get("tiers_with_unlimited_seats") or [],
        "members_limit": limit.get("members_limit"),
        "counts": counts.get("by_seat_tier") or {},
        "total": counts.get("total"),
        "pending": counts.get("pending_invites_total") or 0,
        "members": {e: {"tier": m.get("seat_tier"), "role": m.get("role")} for e, m in members.items()},
    }
    return snap, members


def seat_kind(tier) -> str:
    """接口里的席位名归类：premium / standard / unassigned / ""（认不出）。
    高级席位各 team 叫法不一样：team_bendep_nonprofit_premium、team_tier_1（11-16 见到，和 team_standard 并存）"""
    t = (tier or "").lower()
    if t == "unassigned":
        return "unassigned"
    if "premium" in t or re.search(r"tier_\d", t):
        return "premium"
    return "standard" if "standard" in t else ""


def seat_label(tier):
    return {"premium": "高级", "standard": "标准", "unassigned": "无席位"}.get(seat_kind(tier)) or tier


def free_seats(snap) -> tuple:
    """席位快照里标准 + 高级还空几个：(空位总数, 说明)。空位总数 None = 有不限量的席位；无席位（unassigned）不算。
    算法和面板席位弹框一样：总数 quantities - 已用 counts，unlimited 里的不限"""
    total, parts = 0, []
    for t in snap.get("tiers") or list(snap.get("quantities") or {}):
        if t == "unassigned":
            continue
        used = (snap.get("counts") or {}).get(t, 0)
        if t in (snap.get("unlimited") or []):
            total = None
            parts.append(f"{seat_label(t)} 已用 {used}（不限）")
            continue
        cap = (snap.get("quantities") or {}).get(t, 0)
        if total is not None:
            total += max(0, cap - used)
        parts.append(f"{seat_label(t)} {used}/{cap}")
    return total, "、".join(parts)


def _authorize_token(page, log, sleep, cf_passed, hc_nocaptcha=True):
    """出 authorize 的 hCaptcha 码。hc_nocaptcha（执行脚本时弹框里的勾选项，授权类脚本默认勾上）：
    True = 直接交打码平台（0.1 元/次，几乎必成）；False = 先在浏览器里出码，出不来再交打码平台兜底。
    enterprise=False：先走 universal，服务端若要企业版，nocaptcha 会在同一次调用里自动切换重试。"""
    if hc_nocaptcha:
        log("出 authorize 的 hCaptcha 码：直接走打码平台（0.1 元）")
        return nocaptcha.hcaptcha(SITEKEY_AUTHORIZE, BASE + "/", enterprise=False, sleep=sleep)
    token, why = page_token(page, log, sleep, SITEKEY_AUTHORIZE, "authorize", cf_passed)
    if token:
        return token
    log(f"浏览器没出 authorize 的码（{why}），改用打码平台兜底（0.1 元）")
    return nocaptcha.hcaptcha(SITEKEY_AUTHORIZE, BASE + "/", enterprise=False, sleep=sleep)


class SessionStale(RuntimeError):
    """claude.ai 会话太旧，授权要重新登录（10-30 一键上架碰到）：授权接口回 403 error_code=session_stale_relogin，
    或者预检 GET 回 session_stale_for_elevated_grant=true。重新登录（刷新 sk）之前这个号每次授权都会失败"""

    def __init__(self, detail=""):
        super().__init__("claude.ai 会话太旧，授权要求重新登录（session_stale_relogin），"
                         f"先跑「claude.ai 重新登录(刷新sk)」再上架{('：' + detail) if detail else ''}")


def oauth_authorize(page, log, sleep, url, org="", hc_nocaptcha=True):
    """在已登录、已加入组织的浏览器里，直接打授权接口，把外部给的授权链接
    （claude.com/cai/oauth/authorize?client_id=…&code_challenge=…&state=…）换成 code#state。
    PKCE 的 verifier 在外部（Claude Code / 上架平台）手里，token 交换也在那边做。
    org 不给就本地拉 /api/organizations 挑带 raven 的组织。hc_nocaptcha 见 _authorize_token。
    会话太旧要重新登录时抛 SessionStale（预检能看出来的话，不花打码费）。"""
    url = (url or "").strip()
    if "oauth/authorize" not in url or "client_id=" not in url:
        raise RuntimeError("授权链接不对：要 claude.com/cai/oauth/authorize?client_id=…&code_challenge=…&state=… 这种")
    q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}

    if "sessionKey" not in cookie_names(page):
        raise RuntimeError("这个浏览器没登录 claude.ai（没有 sessionKey），先登录")
    # 确认在 claude.ai 同源、有 cf_clearance（浏览器内 fetch 要求同源）
    cf_passed = False
    if "cf_clearance" not in cookie_names(page) or not page.url.startswith(BASE):
        log("补 Cloudflare 放行…")
        try:
            pass_cloudflare(page, log, url=BASE + "/new", sleep=sleep, snap_name="authorize")
        finally:
            unblock(page)
        cf_passed = True

    org = org or detect_team_org(page, log)
    if not org:
        raise RuntimeError("定不了给哪个组织授权：传 org，或先「加入 team」让账号 join")
    # scope 去掉 org:* （前端不发 org:create_api_key；带上普通成员会 403）
    scope = " ".join(s for s in q.get("scope", "").replace("+", " ").split() if not s.startswith("org:"))
    headers = client_headers(page)
    # 预检：前端授权页也先发这个 GET（抓包 10-28），带 scope 时回 session_stale_for_elevated_grant。
    # 会话太旧就别出码了；预检本身失败不拦，照常授权，403 那里还会再认一次
    try:
        s, d = fetch(page, "GET", f"{BASE}/v1/oauth/{org}/authorize?"
                     + urlencode({"client_id": q.get("client_id"), "scope": scope}), headers)
    except RuntimeError as e:
        s, d = 0, {"_text": str(e)}
    if s == 200 and isinstance(d, dict) and d.get("session_stale_for_elevated_grant"):
        raise SessionStale("预检 session_stale_for_elevated_grant=true")

    log(f"组织 org={org[:8]}…，开始出授权用的 hCaptcha 码")
    hc = _authorize_token(page, log, sleep, cf_passed, hc_nocaptcha)

    body = {
        "response_type": q.get("response_type", "code"),
        "client_id": q.get("client_id"),
        "organization_uuid": org,
        "redirect_uri": q.get("redirect_uri"),
        "scope": scope,
        "state": q.get("state"),
        "code_challenge": q.get("code_challenge"),
        "code_challenge_method": q.get("code_challenge_method", "S256"),
        "client_attestation": {"hcaptcha_token": hc},
    }
    s, d = post(page, f"{BASE}/v1/oauth/{org}/authorize", body, headers)
    if s != 200:
        if "session_stale_relogin" in str(d):
            raise SessionStale(f"授权接口返回 {s}")
        raise RuntimeError(f"授权接口返回 {s}：{str(d)[:200]}")
    cq = parse_qs(urlsplit(d.get("redirect_uri", "")).query)
    code = (cq.get("code") or [None])[0]
    state = (cq.get("state") or [None])[0]
    if not code:
        raise RuntimeError(f"授权成功但没解析出 code：{str(d)[:200]}")
    if q.get("state") and state and q["state"] != state:
        log(f"⚠ state 和请求里的不一致（请求 {q['state'][:8]}… 回来 {state[:8]}…）")
    log(f"✓ 授权成功，拿到 code：{code[:6]}…{code[-4:]} state={(state or '')[:6]}…")
    # Claude Code 的 code=true 流程要回传 code#state
    return f"{code}#{state}" if state else code


def oauth_authorize_sk(page, log, url, org="", identity_name=""):
    """用当前身份浏览器里的 sessionKey 直接向 Anthropic OAuth API 申请授权码。

    平台仍然生成并保管 PKCE verifier；这里沿用平台授权链接里的 challenge/state 等参数，
    只替换取得 code 的方式，不兑换 token。该路径不请求 hCaptcha，也不访问回调地址。
    """
    url = (url or "").strip()
    if "oauth/authorize" not in url or "client_id=" not in url:
        raise RuntimeError("授权链接不对：缺少 oauth/authorize 或 client_id")
    q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    required = ("client_id", "redirect_uri", "state", "code_challenge")
    missing = [key for key in required if not q.get(key)]
    if missing:
        raise RuntimeError(f"授权链接缺少参数：{', '.join(missing)}")
    if q.get("response_type", "code") != "code":
        raise RuntimeError("授权链接的 response_type 不是 code")
    if q.get("code_challenge_method", "S256") != "S256":
        raise RuntimeError("授权链接的 PKCE 不是 S256")

    cookies = {c["name"]: c["value"] for c in page.context.cookies()
               if c.get("name") and c.get("value")}
    sk = cookies.get("sessionKey")
    if not sk:
        raise RuntimeError("这个浏览器没登录 claude.ai（没有 sessionKey），先登录")
    org = org or detect_team_org(page, log)
    if not org:
        raise RuntimeError("定不了给哪个组织授权：传 org，或先「加入 team」让账号 join")

    # 保持原一键上架的 scope 处理：普通成员不能申请 org:* 权限。
    scope = " ".join(s for s in q.get("scope", "").replace("+", " ").split()
                     if not s.startswith("org:"))
    body = {
        "response_type": "code",
        "client_id": q["client_id"],
        "organization_uuid": org,
        "redirect_uri": q["redirect_uri"],
        "scope": scope,
        "state": q["state"],
        "code_challenge": q["code_challenge"],
        "code_challenge_method": "S256",
    }
    headers = {
        "Authorization": f"Bearer {sk}",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Anthropic-Version": "2023-06-01",
        "User-Agent": "claude-cli/2.1.300 (external, cli)",
        "X-App": "cli",
        "Anthropic-Dangerous-Direct-Browser-Access": "true",
    }

    # 和身份浏览器走同一出口；没有身份代理时跟随系统 HTTPS 代理。
    proxy = None
    if identity_name:
        from identity_store import browser_proxy, load_meta
        proxy = browser_proxy(load_meta(identity_name).get("proxy"))
    proxy = proxy or urllib.request.getproxies().get("https")
    from relay import local_proxy
    proxy = local_proxy(proxy)   # https:// 代理经本地中转套 TLS
    proxies = {"http": proxy, "https": proxy} if proxy else None
    log(f"组织 org={org[:8]}…，用 SK 直接申请 OAuth 授权码（不打码）")
    try:
        session = cffi.Session(trust_env=False, impersonate="firefox", headers=headers,
                               proxies=proxies, timeout=20)
        response = session.post(f"https://api.anthropic.com/v1/oauth/{org}/authorize", json=body)
    except Exception as e:
        raise RuntimeError(f"SK 授权请求失败（代理或网络）：{str(e)[:120]}") from e
    try:
        data = response.json()
    except ValueError:
        data = {}
    if response.status_code != 200:
        detail = str(data or response.text[:200])
        if response.status_code == 403 and ("session_stale" in detail or "not fresh enough" in detail):
            raise SessionStale(f"SK 授权接口返回 {response.status_code}")
        if response.status_code in (401, 403):
            raise RuntimeError(f"SK 无效、失效或无授权权限（HTTP {response.status_code}）")
        raise RuntimeError(f"SK 授权接口返回 HTTP {response.status_code}：{detail[:160]}")

    redirect_uri = data.get("redirect_uri") if isinstance(data, dict) else ""
    cq = parse_qs(urlsplit(redirect_uri or "").query)
    code = (cq.get("code") or [None])[0]
    state = (cq.get("state") or [None])[0]
    if not code:
        raise RuntimeError("SK 授权成功，但响应里没有 code")
    if not state or state != q["state"]:
        raise RuntimeError("SK 授权响应的 state 缺失或不一致，已拒绝向平台提交 code")
    log("✓ SK 直取 OAuth 授权码成功")
    return f"{code}#{state}"


# ---------- 邮箱 ----------

def mailbox_latest(email):
    """最新一封邮件，没有返回 None。2026-11-30 用户要求改用最新的取信接口（mailbox.py：panel.amumu.website:18088，
    带 wait 参数免鉴权、读过即没）；原来的 47.251.121.206（MAILBOX_API）不再用。接口出错当没有邮件"""
    import mailbox as new_mailbox   # 项目根目录的 mailbox.py（不是标准库那个）
    try:
        return new_mailbox.latest(email, wait=0)
    except new_mailbox.MailboxError:
        return None


def wait_magic_link(email, before_id, sleep, log, budget=150):
    """轮询邮箱拿比 before_id 新的邮件，从 magic link 的 #fragment 拆出 (nonce, 编码邮箱)。走最新的取信接口"""
    import mailbox as new_mailbox
    try:
        link = new_mailbox.wait_magic_link(email, before_id, sleep, log, budget)
    except new_mailbox.MailboxError as e:
        raise RuntimeError(f"{budget}s 内没收到 magic link") from e
    m = MAGIC_RE.search(link)
    if not m:
        raise RuntimeError("邮件里的 magic link 格式不对")
    nonce, _, enc = m.group(1).partition(":")   # <nonce>:<base64邮箱>
    return nonce, enc
