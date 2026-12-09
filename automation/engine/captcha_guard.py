"""hCaptcha 图片验证（选图题）的识别。遇到就不做了：这个账号和浏览器身份直接跳过（2026-11-30 用户定的）。

claude.ai 的登录流程里 hCaptcha 平时是隐形的（静默通过）；风险分高的时候会弹出选图题
（「Select everything that you could wash」这种），脚本不解图，原来就干等到超时。

识别办法：hCaptcha 的选图题是一个单独的 iframe（src 里带 frame=challenge），平时藏着（挪到屏幕外、不可见），
弹出来时在屏幕中间、几百像素见方。看它是不是真的显示在屏幕里。

用法：
    captcha_guard.check(page, "打开 magic link 后")      # 弹了就抛 ImageChallenge
    if captcha_guard.image_challenge(page): ...
流程脚本（domain_fill）按错误信息里的 MARK 认出这种失败，把身份标成「跳过·图片验证」、关掉窗口、换一个管理员。
"""

MARK = "出了图片验证"

CHALLENGE_JS = r"""() => {
    for (const frame of document.querySelectorAll("iframe[src*='hcaptcha'][src*='frame=challenge'], iframe[title*='hCaptcha challenge' i]")) {
        const r = frame.getBoundingClientRect();
        if (r.width < 250 || r.height < 250) continue;                       // 藏着的时候是 0 大小或很小
        if (r.bottom < 50 || r.top > innerHeight - 50 || r.right < 50 || r.left > innerWidth - 50) continue;   // 挪到屏幕外了
        let shown = true;
        for (let el = frame; el && el !== document.documentElement; el = el.parentElement) {
            const cs = getComputedStyle(el);
            if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) < 0.1) { shown = false; break; }
        }
        if (shown) return true;
    }
    return false;
}"""


TOKEN_JS = r"""() => {
    const out = [];
    for (const el of document.querySelectorAll("[data-hcaptcha-response], textarea[name='h-captcha-response'], textarea[name='g-recaptcha-response']")) {
        const v = el.getAttribute('data-hcaptcha-response') || el.value || '';
        out.push(v.length);
    }
    return out;
}"""


def state(page, context) -> str:
    """一句话说明 hCaptcha 现在的状态：选图题弹没弹、页面上有没有已经拿到的验证码（只报长度，不打印内容）、
    hcaptcha 存了哪些 cookie（只报名字）。只读，读不了的部分写「读不了」"""
    try:
        tokens = page.evaluate(TOKEN_JS)
        token = ("页面上还没有验证码" if not any(tokens) else f"页面上已经有验证码（{max(tokens)} 字）") if tokens else "页面上没有放验证码的地方"
    except Exception:
        token = "验证码读不了"
    try:
        names = sorted({c["name"] for c in context.cookies() if "hcaptcha" in c.get("domain", "")})
    except Exception:
        names = ["读不了"]
    return f"选图题{'弹着' if image_challenge(page) else '没有'}；{token}；hcaptcha 的 cookie：{'、'.join(names) or '没有'}"


class ImageChallenge(RuntimeError):
    """弹出了 hCaptcha 选图题"""


def image_challenge(page) -> bool:
    """页面上现在是不是弹着 hCaptcha 的选图题。页面正在跳转、读不了时算没有"""
    try:
        return bool(page.evaluate(CHALLENGE_JS))
    except Exception:
        return False


def _keep_screenshot(page) -> None:
    """跳过之前留一张截图当证据（logs/screens/captcha_<时间>.png，和运行日志按时间对）：窗口马上就关，事后没法再看。
    11-30 一队 8 个成员里 6 个被判成选图题，当时没留图，事后只能靠数据包推。截不了就算了，不影响跳过"""
    import time
    from pathlib import Path
    try:
        folder = Path(__file__).resolve().parent / "logs" / "screens"
        folder.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(folder / f"captcha_{time.strftime('%m%d_%H%M%S')}.png"), timeout=5000)
    except Exception:
        pass


def check(page, where: str = "") -> None:
    """弹着选图题就抛 ImageChallenge（信息里带 MARK，流程脚本靠它识别）"""
    if image_challenge(page):
        _keep_screenshot(page)
        raise ImageChallenge(f"{MARK}（hCaptcha 选图题{'，' + where if where else ''}），按设定跳过这个身份")
