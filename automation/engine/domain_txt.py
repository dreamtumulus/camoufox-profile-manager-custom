"""配置 SSO 要用的两样 DNS：给域名加 TXT 记录（验证域名用）、把 auth.<主域名> 解析到 IdP（scripts/team_sso.py 调）。

接口文档：docs/PROGRAM-API-CALLER-GUIDE-1.3.18-20261204.md 第 4 节（panel-domain-ops 1.3.18，2026-12-04 上线）。要点：
    POST …/domain-ops/api/txt/inspect   只读：这个主机名上已有的 TXT；带 value 时告诉你再调 set 会追加还是空操作
    POST …/domain-ops/api/txt/set       写入：追加一条 TXT；内容完全相同就是空操作。只追加，不覆盖、不删除旧的
        请求体只能有 domain / hostname（缺省或 "@" = 域名本身）/ value / idempotency_key，多一个字段就 400
        只能写我们 Cloudflare 账号里已经 active 的区域：没有这个区域 409 zone_missing，还没生效 409 domain_unavailable
    鉴权：请求头 X-Domain-Ops-Program-Token，和代理套子域名是同一份令牌（config/secrets.ini 的 [proxy_subdomain] token）
    没有删除接口；set 真的写 Cloudflare，不要拿它探路，先用 inspect

auth 解析（docs/PROGRAM-API-CALLER-GUIDE-1.3.19-20261204.md 第 4 节，panel-domain-ops 1.3.19；写这段时还没上线、18088 还没放行）：
    POST …/domain-ops/api/sso-auth/inspect   只读：auth.<主域名> 现在的状态，would_action = add_auth / update_ingress_only /
                                             noop_already_present / conflict
    POST …/domain-ops/api/sso-auth/set       写入：加橙云 CNAME + 隧道路由，指向哪里由服务端定。请求体只能有 domain / idempotency_key
        **只支持主域名**（区域的 apex）：子域名 400 subdomain_not_supported
        前置条件不满足（区域没 active、公开 NS / MX 没好）：409 preconditions_failed，error.failed_checks 里是缺的项——查询也会这样回
        auth 上已经有指向别处的记录：查询 200 且 would_action = conflict，写入 409 auth_conflict；不覆盖、不删除，要人处理
        ready 固定是 null：加完多久能访问服务端不管，调用方自己探测 https://auth.<主域名>/<Entity ID>
        **不登记 IdP 的登录白名单**（文档 4.5 第 3 步、第 5 节第 4 条）：那要 SSO / 服务器管理员另外做

本机直连接口，不走代理。TXT 正文、已有记录的全文、令牌都不进日志（文档第 7 节）。
"""

import requests

import team_proxy

TOKEN_HEADER = "X-Domain-Ops-Program-Token"
DEFAULT_BASE = "https://panel.amumu.website:18088/domain-ops/api"


class DomainTxtError(RuntimeError):
    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.code = code


def _base() -> str:
    """接口地址：和代理套子域名同一个入口（[proxy_subdomain] 里要是改过 url，跟着它走）"""
    url = (team_proxy.config().get("url") or "").rstrip("/")
    return url.rsplit("/proxy-subdomain", 1)[0] if url.endswith("/proxy-subdomain") else DEFAULT_BASE


def _post(path: str, body: dict) -> dict:
    token = "".join((team_proxy.config().get("token") or "").split())
    if not token:
        raise DomainTxtError(f"config/secrets.ini 的 [{team_proxy.SECTION}] 里还没填 token（程序令牌）", "no_token")
    try:
        r = requests.post(_base() + path, json=body, timeout=60, proxies={"http": None, "https": None},
                          headers={TOKEN_HEADER: token, "Accept": "application/json"})
    except requests.RequestException as e:
        raise DomainTxtError(f"加 TXT 的接口连不上：{type(e).__name__}", "network") from e
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.status_code == 401:
        raise DomainTxtError(f"域名接口 {path} 返回 401：令牌不对（检查 [proxy_subdomain] 的 token），或者这条路径入口还没放行",
                             "unauthorized")
    if r.status_code != 200 or not isinstance(data, dict) or data.get("ok") is not True:
        error = data.get("error") if isinstance(data, dict) else None
        code = str(error.get("code") or "") if isinstance(error, dict) else ""
        detail = f"{code}：{error.get('message')}" if isinstance(error, dict) else str(error or "")[:120]
        failed = error.get("failed_checks") if isinstance(error, dict) else None
        raise DomainTxtError(f"域名接口 {path} 返回 {r.status_code}（{detail or r.text[:80].strip()}）"
                             + (f"，缺：{'、'.join(map(str, failed))}" if failed else ""), code or str(r.status_code))
    return data


def inspect(domain: str, value: str = None, hostname: str = "@") -> dict:
    """只读。返回接口原样的结果（existing_txt 里可能有验证串，调用方别打进日志）。带 value 时看 already_present / would_action"""
    body = {"domain": domain, "hostname": hostname}
    if value:
        body["value"] = value
    return _post("/txt/inspect", body)


def ensure(domain: str, value: str, hostname: str = "@", key: str = None) -> str:
    """让这个主机名上有这条 TXT：已经有就不动，没有就追加一条。返回做了什么：
    "already"（本来就有，没调写入接口）/ "added"（新加的）/ "noop"（写入接口说已经有了）"""
    if inspect(domain, value, hostname).get("already_present") is True:
        return "already"
    body = {"domain": domain, "hostname": hostname, "value": value}
    if key:
        body["idempotency_key"] = "".join(c for c in key if 33 <= ord(c) <= 126)[:128]
    action = _post("/txt/set", body).get("action")
    return "added" if action == "add_txt" else "noop"


# ---------- auth.<主域名> 解析（1.3.19） ----------

AUTH_HARD = ("subdomain_not_supported", "auth_conflict", "sso_forbidden", "sso_protected", "zone_missing")   # 等也等不好的几种


def auth_inspect(domain: str) -> dict:
    """只读：auth.<主域名> 现在的状态。前置条件不满足、域名不在账号里时接口回 409，这里抛 DomainTxtError（code 是接口的错误码）"""
    return _post("/sso-auth/inspect", {"domain": domain})


def auth_ensure(domain: str, key: str = None) -> str:
    """让 auth.<主域名> 解析到 IdP：已经好了就不动，没有就加。返回做了什么：
    "already"（本来就好了，没调写入接口）/ "added"（新加了解析）/ "ingress"（解析本来就对，只补了隧道路由）/ "noop"。
    auth 上已有指向别处的记录时抛 DomainTxtError(code="auth_conflict")，不去调写入接口"""
    state = auth_inspect(domain)
    if state.get("present") is True or state.get("would_action") == "noop_already_present":
        return "already"
    if state.get("would_action") == "conflict":
        raise DomainTxtError(f"{state.get('auth_host') or 'auth.' + domain} 上已经有指向别处的记录，接口不覆盖，要人处理", "auth_conflict")
    body = {"domain": domain}
    if key:
        body["idempotency_key"] = "".join(c for c in key if 33 <= ord(c) <= 126)[:128]
    action = _post("/sso-auth/set", body).get("action")
    return {"add_auth": "added", "update_ingress_only": "ingress"}.get(action, "noop")
