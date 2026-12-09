"""不开浏览器，直接用身份的登录态请求 claude.ai 接口：面板查用量、查 team 席位；
写操作只有加入 team 后让管理员把新成员改成无席位（10-30 用户选的直连，见 scripts/claude_join_team.py）。

2026-10-30 实测：curl_cffi 伪装 Firefox 的 TLS 指纹，带 Firefox UA，走住宅代理或 vmess 出口直接请求 claude.ai/api/…，
Cloudflare 直接放行到源站，不用 cf_clearance、不用打码；伪装成 Chrome 会被 CF 挑战页拦下。
- 登录态：从身份 profile 的 cookies.sqlite 读 claude.ai 的 cookie（sessionKey 等）。先拷一份再读，浏览器开着也行，原文件不动。
- 代理：身份自己的代理（没设的走系统代理，和浏览器一样），和它的浏览器同一个出口；不受 no_proxy 环境变量影响。
- UA：身份指纹里的 UA，版本号换成实际运行的 Camoufox 版本（启动浏览器时 Camoufox 也是这么换的），和浏览器发的一致。
- 请求头：照真前端带第一方的 anthropic-* 头，三个 id 取自 cookie（格式见 claude_web.client_headers 的说明）；
  build / sha 要读页面才有，这里发前端读不到时的 "unknown"。
其它改东西的操作（改席位、踢人、改域名、注册、授权）仍然在浏览器里做（claude_web.fetch），要改成直连先问用户。
"""

import hashlib
import re
import shutil
import sqlite3
import tempfile
import time
import urllib.request
from pathlib import Path

from curl_cffi import requests as cffi

from identity_store import browser_proxy, load_fingerprint, load_meta, profile_dir
from relay import local_proxy

BASE = "https://claude.ai"
IMPERSONATE = "firefox"   # curl_cffi 支持的最新 Firefox 指纹
# 10-30 用户抓的 /usage 请求里的能力串（比 claude_web 里 10-26 抓的多了 plugin_inventory_v2，前端更新过）
CLIENT_CAPABILITIES = "mfa_sms_v1, mfa_email_v1, plugin_reach_v2, plugin_inventory_v2"
_ff_major = None


class DirectError(RuntimeError):
    """kind：no_login（没有 sessionKey）/ session（登录失效）/ cf（被 Cloudflare 拦）/ net（代理、网络）/ http（其它）"""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


def _firefox_major() -> str:
    global _ff_major
    if _ff_major is None:
        try:
            from camoufox.pkgman import installed_verstr
            _ff_major = installed_verstr().split(".", 1)[0]
        except Exception:
            _ff_major = ""
    return _ff_major


def user_agent(name: str) -> str:
    """和身份浏览器实际发的 UA 一致：指纹里的 UA，所有「1xx.0」版本号换成运行的 Camoufox 主版本"""
    ua = load_fingerprint(name)["navigator"]["userAgent"]
    major = _firefox_major()
    return re.sub(r"(?<!\d)(1[0-9]{2})(\.0)(?!\d)", rf"{major}\2", ua) if major else ua


def claude_cookies(name: str) -> dict:
    """身份浏览器里 claude.ai 的 cookie {名: 值}（同名取最近用过的）。拷一份数据库（含 -wal）到临时目录再读"""
    src = profile_dir(name) / "cookies.sqlite"
    if not src.is_file():
        return {}
    for attempt in range(3):   # 浏览器正好在写，拷到半截的 wal 读不出来：重拷
        with tempfile.TemporaryDirectory() as tmp:
            for suffix in ("", "-wal"):
                p = src.with_name(src.name + suffix)
                if p.is_file():
                    shutil.copyfile(p, Path(tmp) / p.name)
            try:
                con = sqlite3.connect(Path(tmp) / src.name)
                try:
                    rows = con.execute("SELECT name, value FROM moz_cookies WHERE host = 'claude.ai' OR host LIKE '%.claude.ai'"
                                       " ORDER BY lastAccessed").fetchall()
                finally:
                    con.close()
                return dict(rows)
            except sqlite3.DatabaseError:
                if attempt == 2:
                    raise
                time.sleep(0.3)
    return {}


def login_stamp(name: str) -> list:
    """cookie 库（含 -wal）的修改时间，只 stat 不读。没变 = 登录态肯定没变，用来便宜地判断要不要重新读 sessionKey"""
    src = profile_dir(name) / "cookies.sqlite"
    out = []
    for suffix in ("", "-wal"):
        try:
            out.append(src.with_name(src.name + suffix).stat().st_mtime_ns)
        except OSError:
            out.append(0)
    return out


def session_digest(name: str) -> str:
    """sessionKey 的摘要（不落原文），没有 sessionKey 是空串。重新登录后会变"""
    key = claude_cookies(name).get("sessionKey") or ""
    return hashlib.sha256(key.encode()).hexdigest()[:16] if key else ""


def client(name: str, timeout: float = 30):
    """请求函数 request(method, path, body=None) -> (status, data)，body 按 JSON 发。
    登录态、代理、请求头只读一次，连着请求几个接口用同一个（同一线程里用，不要跨线程共用）。
    data 是 JSON，不是 JSON 时是 {"_text": 前 300 字}。没登录 / 连不上 / 被 CF 拦 / 登录失效抛 DirectError，其它状态码照常返回。
    网络错误会重发，所以写操作只用在重发无害的地方（比如把席位设成某个值）"""
    cookies = claude_cookies(name)
    if not cookies.get("sessionKey"):
        raise DirectError("no_login", "这个号没登录 claude.ai（浏览器里没有 sessionKey）")
    # 和浏览器走同一个出口：身份的代理；没设代理的身份浏览器走系统代理（v2rayN），这里也取系统代理
    # 网关域名换成 IP，和浏览器一致（只有上架发给平台的用原地址）
    from identity_store import http_proxy

    proxy = http_proxy(browser_proxy(load_meta(name).get("proxy"))) or urllib.request.getproxies().get("https")
    proxy = local_proxy(proxy)   # https:// 代理经本地中转套 TLS
    proxies ={"http": proxy, "https": proxy} if proxy else None
    headers = {
        "User-Agent": user_agent(name),
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "content-type": "application/json",
        "anthropic-client-platform": "web_claude_ai",
        "anthropic-client-version": "1.0.0",
        "anthropic-client-build": "unknown",
        "anthropic-client-sha": "unknown",
        "anthropic-client-capabilities": CLIENT_CAPABILITIES,
        "Referer": f"{BASE}/chats",
    }
    for header, cookie in (("anthropic-device-id", "anthropic-device-id"), ("anthropic-anonymous-id", "ajs_anonymous_id"),
                           ("x-activity-session-id", "activitySessionId")):
        if cookies.get(cookie):
            headers[header] = cookies[cookie]
    # 连着查几个接口共用一条连接（经代理每次新建连接要两秒多）。
    # trust_env=False：不然 libcurl 会让 no_proxy 环境变量绕过传进去的代理，从本机直连出去
    # （10-30 测试时 NO_PROXY='*' 就这样直连，claude.ai 回 403 region_unavailable）
    session = cffi.Session(trust_env=False, impersonate=IMPERSONATE, headers=headers, cookies=cookies,
                           proxies=proxies, timeout=timeout)

    def request(method: str, path: str, body=None):
        # GET 之外浏览器 fetch 会带 Origin
        extra = {} if method == "GET" else {"headers": {"Origin": BASE}, "json": body}
        last = None
        for _ in range(3):   # miyaip 网关偶尔秒拒（CONNECT 404），重试
            try:
                r = session.request(method, BASE + path, **extra)
                break
            except Exception as e:
                last = e
                time.sleep(1)
        else:
            raise DirectError("net", f"连不上（代理或网络）：{str(last)[:120]}")
        if r.headers.get("cf-mitigated") or "text/html" in r.headers.get("content-type", ""):
            raise DirectError("cf", f"被 Cloudflare 拦了（HTTP {r.status_code}）")
        if r.status_code in (401, 403) and "session" in r.text:
            raise DirectError("session", "登录失效（sessionKey 不能用了，要重新登录）")
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, {"_text": r.text[:300]}

    return request


def getter(name: str, timeout: float = 30):
    """查询函数 get(path) -> (status, data)，和 claude_web.browser_get 一个用法（team_members 等都能用），其余同 client"""
    request = client(name, timeout)
    return lambda path: request("GET", path)


def get(name: str, path: str, timeout: float = 30):
    """用身份的登录态 GET claude.ai 接口，返回 JSON（只认 200）。失败抛 DirectError"""
    s, d = getter(name, timeout)(path)
    if s != 200 or (isinstance(d, dict) and "_text" in d):
        raise DirectError("http", f"HTTP {s}：{str(d)[:150]}")
    return d


def org_of(name: str, account: dict = None) -> str:
    """查用量用哪个组织：账号配置里 join 时存的 org_uuid，其次 cookie 里前端记的 lastActiveOrg"""
    org = (account or {}).get("org_uuid") or ""
    return org or claude_cookies(name).get("lastActiveOrg", "")
