"""查出口 IP，以及它所在的国家、时区、主流语言。面板的"检测"和打开身份前都用它。"""

import ipaddress
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional

import requests
from camoucore.geolocation import get_geolocation
from camoucore.locales import SELECTOR, normalize_locale

# 查出口 IP 用明文 HTTP：经住宅代理少一次 CONNECT + TLS 握手，实测 0.8s 对 2s；
# 留一个 HTTPS 给只放行 CONNECT 的代理，并行请求不会拖慢。
# 不能用国内的查询服务：不配代理时走 v2rayN，它的分流规则会让国内网站直连，查到的是本机真实 IP
IP_URLS = ("http://api.ipify.org", "http://checkip.amazonaws.com", "https://api.ipify.org")


def claude_reachable(proxy_url: Optional[str], timeout: float = 20.0, retries: int = 2, cancel_check=None):
    """测代理到 claude.ai 能不能连上，顺带拿出口：拿到任何 HTTP 响应就算通，连不上/超时/代理拒绝才算不通。

    请求的是 claude.ai 的 Cloudflare /cdn-cgi/trace，响应里有出口 ip 和国家（loc），一次请求同时测连通和查出口。
    用 curl_cffi 以 Firefox 的 TLS 指纹请求，免得 Cloudflare 对裸 Python TLS 直接断连造成好 IP 误判；
    但不分辨 CF 挑战/硬封（用户选的就是"只测能否连上"），403/503 这些都算连得上。
    返回 (ok: bool, 说明: str, 出口: dict|None)。出口格式同 lookup_exit；响应里没有 ip 时为 None。
    retries 是给网关偶发 NOTOK 的重试。
    """
    from curl_cffi import requests as cffi
    from relay import local_proxy
    from identity_store import http_proxy

    proxy_url = http_proxy(local_proxy(proxy_url))   # https:// 代理经本地中转套 TLS；socks5 → socks5h（远端解析）
    proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None
    last = ""
    for attempt in range(retries + 1):
        if attempt:
            time.sleep(1.0)   # 网关一阵一阵地断，立刻重试多半还在故障期里
        if cancel_check:
            cancel_check()
        try:
            r = cffi.get("https://claude.ai/cdn-cgi/trace", proxies=proxies, timeout=timeout,
                         impersonate="firefox", allow_redirects=False)
        except Exception as e:
            last = f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"[:120]
            continue
        if cancel_check:
            cancel_check()
        return True, f"HTTP {r.status_code}", _trace_exit(r.text if r.status_code == 200 else "")
    if cancel_check:
        cancel_check()
    return False, last, None


def _trace_exit(text: str) -> Optional[dict]:
    fields = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
    try:
        ipaddress.ip_address(fields.get("ip", ""))
    except ValueError:
        return None
    return _exit_info(fields["ip"], fields.get("loc"))


def lookup_exit(proxy_url: Optional[str]) -> dict:
    """返回 {ip, region, timezone}。proxy_url 为 None 时走本机网络（含系统代理），和不配代理的浏览器出口一致"""
    from relay import local_proxy
    proxy_url = local_proxy(proxy_url)
    proxies ={"http": proxy_url, "https": proxy_url} if proxy_url else None
    # 几个查询服务同时请求，取最先成功的：出口访问不了其中某个服务时不至于误报
    pool = ThreadPoolExecutor(len(IP_URLS))
    futures = [pool.submit(_exit_ip, ip_url, proxies) for ip_url in IP_URLS]
    errors = []
    try:
        for future in as_completed(futures):
            try:
                ip = future.result()
                break
            except (requests.RequestException, ValueError) as e:
                errors.append(e)
        else:
            raise ValueError(_explain_proxy_error(errors))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return _exit_info(ip)


def _exit_info(ip: str, fallback_region: Optional[str] = None) -> dict:
    """国家、时区按本地 geoip 库查（和浏览器指纹用的同一份）；库里没有时国家退回 Cloudflare 给的 loc"""
    try:
        geo = get_geolocation(ip)
    except Exception:
        # 库里查不到这个 IP 不影响代理本身可用
        region = (fallback_region or "").upper()
        return {"ip": ip, "region": region if len(region) == 2 and region != "XX" else None, "timezone": None}
    return {"ip": ip, "region": geo.locale.region, "timezone": geo.timezone}


def locale_preferences(locale: str) -> list[str]:
    """主语言后补基础语言，让 Camoufox 同步生成 navigator.languages 和 Accept-Language。"""
    language = locale.split("-", 1)[0]
    return [locale] if language == locale else [locale, language]


def main_locale(region: str) -> Optional[str]:
    """出口国家的主流语言：官方语言里使用人口最多的，例如 US→en-US、DE→de-DE、BE→nl-BE。

    Camoufox 自带的做法是按使用人口（含第二语言）每次随机抽，德国 IP 只有 37% 抽到德语，
    同一个身份前后语言还会变，所以改成固定取主流语言。数据用 Camoufox 自带的 CLDR territoryInfo。
    """
    territory = SELECTOR.root.find(f"territory[@type='{region}']")
    if territory is None:
        return None
    pops = [
        (p.get("type"), float(p.get("populationPercent") or 0), "official" in (p.get("officialStatus") or ""))
        for p in territory.findall("languagePopulation")
    ]
    if not pops:
        return None
    official = [p for p in pops if p[2]]
    language = max(official or pops, key=lambda p: p[1])[0].replace("_", "-")
    return normalize_locale(f"{language}-{region}").as_string


# 网关偶尔会一阵一阵地直接断开连接、秒拒（11-16 查实，同一代理多点几次「检测」又能成功），
# 只请求一次会把好代理误报成「账号或密码错误」。连接层的失败按这个间隔重试，合计约 6.5 秒；
# 回了 407（真的是账号密码错）或超时（再试也要等很久）不重试。
EXIT_RETRY_BACKOFF = (0.5, 1.0, 2.0, 3.0)
EXIT_RETRY_BUDGET = 20   # 一个查询服务连重试的总时长上限（秒）


def _exit_ip(ip_url: str, proxies: Optional[dict]) -> str:
    started = time.monotonic()
    for attempt in range(len(EXIT_RETRY_BACKOFF) + 1):
        try:
            resp = requests.get(ip_url, proxies=proxies, timeout=10)
            break
        except requests.Timeout:
            raise
        except requests.ConnectionError as e:
            if ("407" in str(e) or attempt == len(EXIT_RETRY_BACKOFF)
                    or time.monotonic() - started > EXIT_RETRY_BUDGET):
                raise
            time.sleep(EXIT_RETRY_BACKOFF[attempt])
    resp.raise_for_status()
    ip = resp.text.strip()
    ipaddress.ip_address(ip)  # 返回的不是 IP（比如被劫持成网页）就算失败
    return ip


def _explain_proxy_error(errors: list[Exception]) -> str:
    texts = [str(e) for e in errors]
    if any("407" in t for t in texts):
        return "代理账号或密码错误（407）"
    if any("Failed to establish a new connection" in t for t in texts):
        return "连不上代理服务器，检查地址、端口，或代理是否已过期"
    # 有的代理商认证失败不回 407，直接断开连接
    if any("RemoteDisconnected" in t or "Connection aborted" in t for t in texts):
        return "代理连续几次直接断开连接（已重试），多半是账号或密码错误、代理已过期，或网关正在大面积拒绝"
    if all(isinstance(e, requests.Timeout) for e in errors):
        return "连接代理超时"
    return f"代理不可用：{texts[-1][:200]}"
