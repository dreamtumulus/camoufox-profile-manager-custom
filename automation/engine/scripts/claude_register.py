"""claude.ai 纯注册（走接口，不点界面，不走邀请链接）。

hCaptcha 两种出码方式（执行时弹框里勾「hCaptcha 走打码平台」= nocaptcha，不勾 = browser；自动注册的弹框也有这个勾选项）：
  "browser"   在浏览器里跑官方 hCaptcha 自己出码（默认）。不花打码费，单号约 35s。
              第一次出码要下载组件，等足 claude_web.FIRST_WAIT（90 秒）；组件报错就换个新组件重出一次；
              弹了选图题（多见于 verify）、challenge-error（要出题但题没加载成功，重出 0/4）或重出还不行：
              直接判这个号失败（用户定的：自动注册不走打码，全程浏览器自己出码，不花钱兜底）。
              注意 verify 这步服务端近乎必弹题（实测 send key 3/3 过、verify key 3/3 弹题，弹后等 100s 也不下发），
              所以 browser 模式下自动注册成功率很低——这是用户明确选择的（省打码钱），要高成功率请用其他挽救流程。
  "nocaptcha" 全部交给打码平台（0.1 元/次，每号 2 次），send 的码和过 CF 并行解，单号约 25s。要速度时用。

流程：
  1) 轻量加载登录页过 Cloudflare；
  2) browser：打开真登录页、停住并取消拦截，在页面里加载 hCaptcha；nocaptcha：后台已经在解 send 的码；
  3) 带上和真前端一致的请求头，浏览器内 fetch 打 send_magic_link（utc_offset 取浏览器真实时区）；
  4) 开始出 verify 的码，同时轮询邮箱取 magic link 里的 nonce + 编码邮箱；
  5) 打 verify_magic_link → Set-Cookie 种下 sessionKey，拿到即成功；没拿到就换新码再试一次。
最后用 pushState 把地址改成 /new（会话恢复记住它），不再真的打开 /new 省流量。

过 CF、请求头、浏览器内 fetch、页面内出码、取信都在项目根目录的 claude_web.py（和 claude_join_team 共用）。
邮箱 = 账号配置里的 email（就是身份名）。
"""

import threading
import time

import claude_web
import nocaptcha
from claude_web import BASE, LOGIN_URL

# TITLE = "claude.ai 纯注册(接口)"
EMAIL_DOMAIN = "qzft1q.shop"   # 极老的身份没存邮箱时才用

# 执行时弹框（和自动注册的弹框）里的勾选项，默认不勾 = 浏览器里出码；勾上 = 这次全程走打码平台
PARAMS = [
    {"name": "hc_nocaptcha", "label": "hCaptcha 走打码平台（0.1 元/次，每号 2 次）；不勾 = 浏览器里出码，出不来判失败",
     "type": "bool", "default": False},
]

CAPTCHA = "browser"            # 没勾选项时的默认：浏览器里自己出码（省钱）；"nocaptcha" = 打码平台（快）
NOCAPTCHA_FALLBACK = False     # browser 模式下弹了选图题 / 超时没出码：False = 直接判失败（用户定的：自动注册不走打码）；True = 打码平台兜底

# hCaptcha token 大约 2 分钟过期；先解好的码放超过这个时间就重解一个
TOKEN_MAX_AGE = 100


class Solve:
    """打码平台：在后台线程解一个 hCaptcha，主线程该干嘛干嘛，要用时再取。
    用守护线程而不是线程池：任务被取消、浏览器被关时，没解完的码不拖住启动器进程退出。
    后台线程里不写日志（任务日志不是线程安全的），耗时在主线程取码时一起记。"""

    def __init__(self, sitekey, label):
        self.sitekey, self.label = sitekey, label
        self.token = self.err = self.done_at = None
        self.started = time.monotonic()
        self.th = threading.Thread(target=self._run, daemon=True, name=f"hcaptcha-{label}")
        self.th.start()

    def _run(self):
        try:
            self.token = nocaptcha.hcaptcha(self.sitekey, LOGIN_URL, enterprise=True)
        except Exception as e:
            self.err = e
        self.done_at = time.monotonic()

    def get(self, sleep, log):
        """等码解好（等的时候照样响应取消 / 浏览器关闭）；码太旧就重解一个。解码失败抛 RuntimeError"""
        waited = time.monotonic()
        while self.th.is_alive():
            sleep(0.5)
        if self.err:
            raise RuntimeError(str(self.err))
        age = time.monotonic() - self.done_at
        took, blocked = self.done_at - self.started, time.monotonic() - waited
        if age > TOKEN_MAX_AGE:
            log(f"打码平台的码({self.label})已经放了 {age:.0f}s，怕过期，重解一个")
            return Solve(self.sitekey, self.label).get(sleep, log)
        log(f"打码平台出码({self.label})（解码 {took:.0f}s，其中干等 {blocked:.0f}s）")
        return self.token


class Captcha:
    """按 CAPTCHA 模式出码。start() 开始出码不等，get() 取码。
    browser 模式：页面里出码；组件报错就重出一次，还没出来按 fallback 处理（True = 打码平台兜底，False = 判失败）。"""

    def __init__(self, page_captcha, sleep, log, fallback=False):
        self.pc, self.sleep, self.log = page_captcha, sleep, log
        self.fallback = fallback
        self.pending = None   # (sitekey, label, Solve 或 None)

    def start(self, sitekey, label):
        if self.pc:
            try:
                self.pc.start(sitekey, label)
                self.pending = (sitekey, label, None)
            except claude_web.CaptchaInitError as e:
                self.pc.stop()
                self.pending = (sitekey, label, self._fallback(sitekey, label, str(e)))
        else:
            self.pending = (sitekey, label, Solve(sitekey, label))

    def _fallback(self, sitekey, label, why):
        if not self.fallback:
            raise RuntimeError(f"浏览器里没出 {label} 的码（{why}），按设定直接判失败")
        self.sleep(0.01)
        claude_web.ensure_api_page(self.pc.page)
        self.log(f"浏览器没出 {label} 的码（{why}），改用打码平台兜底（0.1 元）")
        return Solve(sitekey, f"{label}-兜底")

    def get(self):
        sitekey, label, solve = self.pending
        if solve:
            return solve.get(self.sleep, self.log)
        try:
            token = self.pc.wait(max_age=TOKEN_MAX_AGE)
            if not token and self.pc.fail == "error":
                self.log(f"浏览器内出码({label})出错，换个新组件重出一次")
                self.pc.start(sitekey, f"{label}-重出")
                token = self.pc.wait(max_age=TOKEN_MAX_AGE)
            if token:
                return token
            why = claude_web.WHY.get(self.pc.fail, "没出码")
        except claude_web.CaptchaInitError as e:
            why = str(e)
        finally:
            self.pc.stop()
        return self._fallback(sitekey, label, why).get(self.sleep, self.log)


def send_magic_link(page, email, token, headers, log):
    """打 send_magic_link。【发包之后不管响应如何都不抛】：代理（miyaip）偶发会把响应在回程弄丢、或返回非 200，
    可服务端其实已经发了邮件（实测约 8% 的 send 丢响应，绝大多数后面照样注册成功）。
    发没发以邮箱实际收到为准，由 wait_magic_link 判定。"""
    body = {"utc_offset": claude_web.utc_offset(page), "email_address": email, "login_intent": None,
            "locale": "en-US", "return_to": None, "client_attestation": {"hcaptcha_token": token}, "source": "claude"}
    try:
        status, data = claude_web.post(page, BASE + "/api/auth/send_magic_link", body, headers)
    except Exception as e:
        log(f"send_magic_link 发包后没拿到响应（{e}）——邮件可能已发出，去查邮箱确认")
        return
    if status == 200 and data.get("sent"):
        log(f"send_magic_link -> 200 sent（utc_offset={body['utc_offset']}）")
    else:
        log(f"send_magic_link -> {status} {str(data)[:200]}——仍去查邮箱确认")


def verify_magic_link(page, nonce, enc, token, headers, log):
    """打 verify_magic_link。不在这里因响应判定成败：响应可能丢了但 cookie 已种上，成没成看有没有 sessionKey。
    出错时把响应内容记下来（以前只记 success=None，看不出为什么被拒）。"""
    body = {"credentials": {"method": "nonce", "nonce": nonce, "encoded_email_address": enc},
            "locale": "en-US", "client_attestation": {"hcaptcha_token": token}, "source": "claude"}
    try:
        # verify 比 send 慢、代理偶发只是慢而非挂死，超时放宽到 60s
        status, data = claude_web.post(page, BASE + "/api/auth/verify_magic_link", body, headers, timeout_ms=60000)
    except Exception as e:
        log(f"verify_magic_link 没拿到响应（{e}）——看 cookie 是否已种上 sessionKey")
        return
    if status == 200:
        log(f"verify_magic_link -> 200 success={data.get('success')}")
    else:
        log(f"verify_magic_link -> {status} {str(data)[:200]}")


def proxy_kb():
    """这个浏览器到目前为止经过代理的流量（KB），读本进程里的代理中转计数；没有就 None"""
    try:
        import relay
        return relay.traffic_kb()
    except Exception:
        return None


def register(ctx, page, email, captcha_mode=None, cf_url=None, what="注册", fallback=None):
    """走接口的 magic-link 登录（种 sessionKey）。注册和重新登录共用：
    captcha_mode 不给用模块默认 CAPTCHA；cf_url 给了就用它过 CF（重新登录传 reauth 链接先登出旧 sk）；
    fallback = browser 模式下浏览器没出码要不要交打码平台兜底，不给用 NOCAPTCHA_FALLBACK（自动注册不兜底）。"""
    log = ctx.log
    sleep = lambda s: ctx.sleep(s, s)
    t0 = time.monotonic()
    captcha_mode = captcha_mode or CAPTCHA
    fallback = NOCAPTCHA_FALLBACK if fallback is None else fallback
    cf_kw = {"url": cf_url} if cf_url else {}
    old_sk = next((c["value"] for c in page.context.cookies() if c["name"] == "sessionKey"), None) if cf_url else None

    if captcha_mode == "nocaptcha":
        # send 的码在后台解，同时过 Cloudflare（两件事中位都要十几秒）
        log("出码方式：打码平台。后台解 hcaptcha(send)，同时过 Cloudflare…")
        captcha = Captcha(None, sleep, log)
        captcha.start(nocaptcha.SITEKEY_SEND, "send")
        try:
            claude_web.pass_cloudflare(page, log, sleep=sleep, snap_name=email, **cf_kw)
        finally:
            claude_web.unblock(page)
    else:
        log("出码方式：浏览器里自己出码" + ("，出不来交打码平台兜底" if fallback else ""))
        pc = None
        try:
            claude_web.pass_cloudflare(page, log, sleep=sleep, snap_name=email, **cf_kw)
            # 重新登录保留 reauth 参数，不在第二次导航时退回普通 /login。
            nonce_csp = claude_web.prepare_captcha_page(page, log, url=cf_url or LOGIN_URL, sleep=sleep)
            pc = claude_web.PageCaptcha(page, nonce_csp, log, sleep)
            pc.load()
        except claude_web.CaptchaInitError as e:
            if pc is not None:
                pc.stop()
            if not fallback:
                raise
            sleep(0.01)
            claude_web.ensure_api_page(page)
            log(f"{e}——这个号改用打码平台")
            pc = None
        finally:
            claude_web.unblock(page)
        captcha = Captcha(pc, sleep, log, fallback)
        captcha.start(nocaptcha.SITEKEY_SEND, "send")
    try:
        headers = claude_web.client_headers(page)
        log("请求头：" + claude_web.describe_headers(headers))
        before = claude_web.mailbox_latest(email)
        before_id = before.get("id") if before else None

        send_magic_link(page, email, captcha.get(), headers, log)

        # verify 的码和等邮件并行。
        captcha.start(nocaptcha.SITEKEY_VERIFY, "verify")
        nonce, enc = claude_web.wait_magic_link(email, before_id, sleep, log)
        for attempt in (1, 2):
            verify_magic_link(page, nonce, enc, captcha.get(), headers, log)
            current_sk = next((c["value"] for c in page.context.cookies() if c["name"] == "sessionKey"), None)
            if current_sk and (not old_sk or current_sk != old_sk):
                break
            if attempt == 1:
                log("没拿到新的 sessionKey，换个新码再 verify 一次")
                captcha.start(nocaptcha.SITEKEY_VERIFY, "verify-重试")
        sk = next((c["value"] for c in page.context.cookies() if c["name"] == "sessionKey"), None)
        if not sk or (old_sk and sk == old_sk):
            raise RuntimeError("没拿到新的 sessionKey（verify 两次都没成：nonce 失效 / hcaptcha 被拒 / 响应丢失 / 仍是旧 sk）")

        claude_web.remember_url(page, "/new")
        kb = proxy_kb()
        log(f"✓ {what}成功（用时 {time.monotonic() - t0:.0f}s" + (f"，代理流量 {kb / 1024:.1f}MB" if kb else "") + "），拿到 sessionKey")
        return sk
    finally:
        if captcha.pc is not None:
            captcha.pc.stop()
        claude_web.unblock(page)


def run(ctx):
    email = ctx.get("email", None) or ctx.email or (ctx.name if "@" in ctx.name else f"{ctx.name}@{EMAIL_DOMAIN}")
    sk = register(ctx, ctx.page, email, captcha_mode="nocaptcha" if ctx.param("hc_nocaptcha") else None)
    return f"注册成功 {email}  sessionKey={sk[:14]}…{sk[-4:]}"
