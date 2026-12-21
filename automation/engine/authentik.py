"""authentik 作为 Claude Team 的 SAML IdP：租户、账号、DNS、登录页。

替代原来的 domain-ops 服务（panel.amumu.website:18088）：
- 域名验证的 TXT、auth.<域名> 的 A 记录：直接用 Cloudflare API（[cloudflare] token）
- SAML provider / application / group：调 authentik REST API（[authentik] base/token）
- 成员登录：authentik 的登录页（邮箱 + 密码，密码是每个队一个默认密码）

配置（config/secrets.ini）：
    [authentik]
    base = https://auth.yangday.shop     # 任何一个租户的入口都行（同一个 authentik）
    token = ...                          # API token（akadmin 创建的 INTENT_API token）
    server_ip = 47.237.123.92            # auth.<域名> 的 A 记录指向
    default_password = ...               # 成员默认密码（队里没单独设时用）

    [cloudflare]
    token = ...                          # DNS:Edit + Zone:Read

租户映射缓存在 config/authentik_tenants.json：{domain: {provider_pk, slug, group_pk}}。
"""

import json
import re
import threading
import time
from pathlib import Path

import requests

import secrets_store

HERE = Path(__file__).resolve().parent
CACHE = HERE / "config" / "authentik_tenants.json"
CF_API = "https://api.cloudflare.com/client/v4"
TEMPLATE = "Claude (fenjue.us)"
AUTHORIZATION_FLOW = "6bbafb8b-b3bf-4163-997b-f406abbd117e"
INVALIDATION_FLOW = "25d7a233-7ef4-4aef-8d4f-322de96eb1c2"
DROP_KEYS = ("pk", "verbose_name", "verbose_name_plural", "component", "meta_model_name",
             "assigned_application_name", "assigned_application_slug", "application",
             "outpost_set", "url", "name_id_field")

_lock = threading.Lock()


class AuthentikError(RuntimeError):
    pass


def cfg(key: str, default: str = "") -> str:
    return secrets_store.get("authentik", key, default).strip()


def base_url() -> str:
    return (cfg("base") or "").rstrip("/")


def api(method: str, path: str, payload=None, timeout: float = 60):
    base, token = base_url(), cfg("token")
    if not base or not token:
        raise AuthentikError("config/secrets.ini 的 [authentik] 里还没填 base / token")
    url = base + "/api/v3" + path
    try:
        response = requests.request(method, url, json=payload, timeout=timeout,
                                    headers={"Authorization": "Bearer " + token,
                                             "Accept": "application/json"})
    except requests.RequestException as error:
        raise AuthentikError(f"authentik 连不上（{base}）：{error}") from error
    if response.status_code >= 400:
        raise AuthentikError(f"{method} {path} → {response.status_code} {response.text[:300]}")
    if not response.content:
        return {}
    try:
        return response.json()
    except ValueError:
        return {}


def _cf(path: str, method: str = "GET", payload=None):
    token = secrets_store.get("cloudflare", "token").strip()
    if not token:
        raise AuthentikError("config/secrets.ini 的 [cloudflare] 里还没填 token（写 TXT / A 记录用）")
    url = CF_API + path
    response = requests.request(method, url, json=payload, timeout=45,
                                headers={"Authorization": "Bearer " + token})
    data = response.json() if response.content else {}
    if response.status_code >= 400 or data.get("success") is False:
        detail = "; ".join(f"{e.get('code')}: {e.get('message')}" for e in data.get("errors") or [])
        raise AuthentikError(f"Cloudflare {method} {path} → {response.status_code} {detail or response.text[:200]}")
    return data.get("result")


def cf_zone(domain: str) -> str:
    zones = _cf(f"/zones?name={domain}")
    if not zones:
        raise AuthentikError(f"Cloudflare 账号里没有 zone「{domain}」")
    return zones[0]["id"]


def ensure_auth_dns(domain: str) -> str:
    """auth.<域名> → server_ip（橙云）。已经指对就不动。"""
    ip = cfg("server_ip") or "47.237.123.92"
    name = f"auth.{domain}"
    zone = cf_zone(domain)
    rows = _cf(f"/zones/{zone}/dns_records?name={name}") or []
    for row in rows:
        if row.get("type") == "A" and row.get("content") == ip:
            if not row.get("proxied"):
                _cf(f"/zones/{zone}/dns_records/{row['id']}", "PATCH", {"proxied": True})
            return f"{name} 已经指向 {ip}（橙云）"
    if rows:
        row = rows[0]
        _cf(f"/zones/{zone}/dns_records/{row['id']}", "PATCH",
            {"type": "A", "content": ip, "proxied": True})
        return f"{name} 改成了 A {ip}（橙云）"
    _cf(f"/zones/{zone}/dns_records", "POST",
        {"type": "A", "name": name, "content": ip, "proxied": True, "ttl": 1})
    return f"{name} 新建 A {ip}（橙云）"


def ensure_auth_ssl(domain: str) -> str:
    """auth.<域名> 是橙云回源到 authentik 那台机器的 443。zone 的 SSL 模式是 off / flexible 时 Cloudflare 用 HTTP 回源，
    那边只会把它跳回 HTTPS（死循环），改成 full。已经是 full / strict 返回 ''；读不到、改不了抛 AuthentikError。"""
    zone = cf_zone(domain)
    mode = str((_cf(f"/zones/{zone}/settings/ssl") or {}).get("value") or "")
    if mode in ("full", "strict"):
        return ""
    _cf(f"/zones/{zone}/settings/ssl", "PATCH", {"value": "full"})
    return f"{domain} 的 SSL 模式原来是 {mode or '?'}，改成了 full（Cloudflare 要用 HTTPS 回源到 authentik）"


# Cloudflare 回源失败的状态码 → 这对 auth.<域名> 意味着什么（写进日志和报错，免得只看到一个数字）
ORIGIN_HINTS = {
    525: "Cloudflare 回源握手失败：authentik 那台服务器还没有这个域名的证书。服务器的 Caddy 开了按需签证书的话，"
         "第一次访问要等十几秒；一直是 525 说明服务器没开（Caddyfile 里的 on_demand_tls 和 https:// 兜底块）",
    526: "authentik 那台服务器给的证书 Cloudflare 不认（zone 的 SSL 模式是 strict，证书却不是公网可信的）",
    521: "authentik 那台服务器拒绝连接（Caddy 没在跑，或者 443 没开）",
    522: "连 authentik 那台服务器超时（server_ip 不对，或者防火墙挡了 Cloudflare）",
    523: "Cloudflare 找不到 authentik 那台服务器（server_ip 不对）",
    530: "Cloudflare 还解析不了这个域名（解析刚加上，过一会儿再试）",
}


def origin_problem(domain: str, timeout: float = 25) -> str:
    """访问一次 https://auth.<域名>/：能回源返回 ''，不能返回一句原因。
    authentik 那台机器的 Caddy 是第一次访问时才给新域名签证书，所以这一下也是在催它签。"""
    host = f"auth.{domain}"
    try:
        code = requests.get(f"https://{host}/", timeout=timeout, allow_redirects=False).status_code
    except requests.RequestException as error:
        return f"{host} 连不上（{type(error).__name__}）"
    if code in ORIGIN_HINTS:
        return f"{host} → HTTP {code}（{ORIGIN_HINTS[code]}）"
    return "" if code < 500 else f"{host} → HTTP {code}"


def publish_txt(domain: str, value: str) -> str:
    """域名根上加一条 TXT（只追加，不删别的）。已经同值就跳过。"""
    zone = cf_zone(domain)
    rows = _cf(f"/zones/{zone}/dns_records?name={domain}&type=TXT") or []
    for row in rows:
        if str(row.get("content") or "").strip('"') == value:
            return "already"
    _cf(f"/zones/{zone}/dns_records", "POST",
        {"type": "TXT", "name": domain, "content": value, "ttl": 60})
    return "added"


# --------------------------------------------------------------------------- 租户


def _mapping() -> dict:
    try:
        return json.loads(CACHE.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def _save(domain: str, data: dict) -> None:
    with _lock:
        current = _mapping()
        current[domain] = {**current.get(domain, {}), **data}
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE.with_suffix(".tmp")
        tmp.write_text(json.dumps(current, ensure_ascii=False, indent=1), "utf-8")
        tmp.replace(CACHE)


def find_provider(domain: str):
    data = api("GET", "/providers/saml/?page_size=200")
    for provider in data.get("results") or []:
        if str(provider.get("issuer") or "").lower() == domain.lower():
            return provider
    return None


def ensure_tenant(domain: str, entity_id: str, acs_url: str) -> dict:
    """按 Claude 给的 Entity ID / ACS URL 建好（或更新）这个域名的 SAML provider + application + group。"""
    domain = domain.lower()
    slug = "claude-" + domain.replace(".", "-")
    app_name = f"Claude ({domain})"
    known = tenant(domain)
    provider = None
    if known.get("provider_pk"):
        try:
            provider = api("GET", f"/providers/saml/{known['provider_pk']}/")
        except AuthentikError:
            provider = None
    if provider is None:
        provider = find_provider(domain)
    if provider is None:
        providers = api("GET", "/providers/saml/?page_size=200").get("results") or []
        template = next((p for p in providers if p.get("name") == TEMPLATE), None) or (providers[0] if providers else None)
        if template is None:
            raise AuthentikError("authentik 里没有任何 SAML provider 可以当模板")
        body = {k: v for k, v in template.items() if k not in DROP_KEYS}
        body.update({
            "name": app_name, "acs_url": acs_url, "audience": entity_id, "issuer": domain,
            "sp_binding": "post", "sign_assertion": True, "sign_response": False,
            "authorization_flow": template.get("authorization_flow") or AUTHORIZATION_FLOW,
            "invalidation_flow": template.get("invalidation_flow") or INVALIDATION_FLOW,
            "authentication_flow": None, "slo_url": None, "logout_method": None,
            "verification_kp": None, "default_relay_state": "",
        })
        provider = api("POST", "/providers/saml/", body)
    else:
        api("PATCH", f"/providers/saml/{provider['pk']}/",
            {"acs_url": acs_url, "audience": entity_id, "issuer": domain})
    pk = provider["pk"]

    app_body = {
        "name": app_name, "slug": slug, "provider": pk,
        "meta_launch_url": f"https://claude.ai/login?sso_domain={domain}",
        "meta_description": "", "policy_engine_mode": "any", "open_in_new_tab": False,
    }
    # 列表接口在共享 authentik 上被租户/策略过滤过（只回一个应用），所以直接按 slug 取
    existing = None
    try:
        existing = api("GET", f"/core/applications/{slug}/")
    except AuthentikError as error:
        if "→ 404" not in str(error):
            raise
    if existing:
        app = api("PATCH", f"/core/applications/{slug}/", app_body)
    else:
        try:
            app = api("POST", "/core/applications/", app_body)
        except AuthentikError as error:
            if "already exists" not in str(error):
                raise
            existing = api("GET", f"/core/applications/{slug}/")
            app = api("PATCH", f"/core/applications/{existing['slug']}/", app_body)

    group_name = f"{domain}-user"
    group = None
    if known.get("group_pk"):
        try:
            group = api("GET", f"/core/groups/{known['group_pk']}/")
        except AuthentikError:
            group = None
    if group is None:
        groups = api("GET", f"/core/groups/?name={group_name}").get("results") or []
        group = groups[0] if groups else api("POST", "/core/groups/", {"name": group_name, "is_superuser": False, "attributes": {}})

    bindings = api("GET", f"/policies/bindings/?target={app['pk']}&page_size=50").get("results") or []
    if not any(b.get("group") == group["pk"] for b in bindings):
        api("POST", "/policies/bindings/", {
            "target": app["pk"], "group": group["pk"], "order": 0, "enabled": True,
            "timeout": 30, "negate": False, "failure_result": False, "policy": None, "user": None,
        })
    result = {"provider_pk": pk, "slug": slug, "group_pk": group["pk"], "acs_url": acs_url,
              "audience": entity_id, "updated": time.strftime("%Y-%m-%d %H:%M:%S")}
    _save(domain, result)
    return result


def tenant(domain: str) -> dict:
    domain = domain.lower()
    data = _mapping().get(domain) or {}
    if data.get("provider_pk"):
        return data
    provider = find_provider(domain)
    if provider:
        data = {"provider_pk": provider["pk"], "slug": "claude-" + domain.replace(".", "-")}
        _save(domain, data)
    return data


def metadata_url(domain: str) -> str:
    data = tenant(domain)
    pk = data.get("provider_pk")
    if not pk:
        raise AuthentikError(f"{domain} 还没有 authentik 租户（先跑一次 SSO 段里的「配置 SSO」）")
    return f"https://auth.{domain}/api/v3/providers/saml/{pk}/metadata/?download"


# --------------------------------------------------------------------------- 账号


def _username_for(email: str) -> str:
    local = email.split("@", 1)[0].lower()
    return re.sub(r"[^a-z0-9._-]", "", local) or "user"


def ensure_user(domain: str, email: str, password: str = "") -> dict:
    """建/更新一个 IdP 账号并设密码、加进这个域名的组。返回 {username, password, created}。"""
    email = email.strip().lower()
    password = password or cfg("default_password")
    if not password:
        raise AuthentikError("没有默认密码：给 [authentik] default_password 或参数里的 idp_password")
    data = tenant(domain)
    group_pk = data.get("group_pk")
    if not group_pk:
        groups = api("GET", f"/core/groups/?name={domain}-user").get("results") or []
        if not groups:
            raise AuthentikError(f"authentik 里没有 {domain}-user 组（先配置 SSO 租户）")
        group_pk = groups[0]["pk"]
    users = api("GET", f"/core/users/?email={email}").get("results") or []
    user = users[0] if users else None
    created = False
    if user is None:
        username = _username_for(email)
        taken = api("GET", f"/core/users/?username={username}").get("results") or []
        if taken:
            username = f"{username}{int(time.time()) % 10000}"
        user = api("POST", "/core/users/", {
            "username": username, "name": username, "email": email, "type": "internal",
            "path": "users", "groups": [group_pk], "is_active": True,
        })
        created = True
    else:
        groups = [g.get("pk") for g in user.get("groups_obj") or []]
        if group_pk not in groups:
            api("PATCH", f"/core/users/{user['pk']}/", {"groups": groups + [group_pk]})
    api("POST", f"/core/users/{user['pk']}/set_password/", {"password": password})
    return {"username": user["username"], "password": password, "created": created, "pk": user["pk"]}


# --------------------------------------------------------------------------- 登录页

FIND_JS = r"""
(sel) => {
  const walk = (root) => {
    const hit = root.querySelector(sel);
    if (hit) return hit;
    for (const el of root.querySelectorAll('*')) {
      if (el.shadowRoot) { const found = walk(el.shadowRoot); if (found) return found; }
    }
    return null;
  };
  return walk(document);
}
"""

FILL_JS = r"""
([sel, value]) => {
  const walk = (root) => {
    const hit = root.querySelector(sel);
    if (hit) return hit;
    for (const el of root.querySelectorAll('*')) {
      if (el.shadowRoot) { const found = walk(el.shadowRoot); if (found) return found; }
    }
    return null;
  };
  const input = walk(document);
  if (!input) return false;
  const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
  setter.call(input, value);
  input.dispatchEvent(new Event('input', {bubbles: true}));
  input.dispatchEvent(new Event('change', {bubbles: true}));
  input.focus();
  return true;
}
"""

CLICK_JS = r"""
() => {
  const walk = (root) => {
    const hit = root.querySelector('button[type=submit], [type=submit]');
    if (hit) return hit;
    for (const el of root.querySelectorAll('*')) {
      if (el.shadowRoot) { const found = walk(el.shadowRoot); if (found) return found; }
    }
    return null;
  };
  const btn = walk(document);
  if (!btn) return false;
  btn.click();
  return true;
}
"""


def _present(page, sel: str) -> bool:
    try:
        return bool(page.evaluate(FIND_JS, sel))
    except Exception:
        return False


def _fill(page, sel: str, value: str) -> bool:
    try:
        return bool(page.evaluate(FILL_JS, [sel, value]))
    except Exception:
        return False


def _submit(page) -> bool:
    try:
        return bool(page.evaluate(CLICK_JS))
    except Exception:
        return False


def login(page, email: str, password: str = "", log=None, timeout: float = 90) -> str:
    """在 authentik 登录页填邮箱（→ 下一步）再填密码。返回 "ok" / "no-password"。

    页面在 ak-flow-executor 的 shadow DOM 里，用 JS 穿进去；普通 locator 也兜底试一次。
    """
    say = log or (lambda message: None)
    deadline = time.monotonic() + timeout
    if not _wait_field(page, ("input[name=uidField]", "input[type=email]"), deadline):
        raise AuthentikError("authentik 登录页上没找到邮箱输入框")
    value = email
    if not _type_locator(page, ("input[name=uidField]", "input[type=email]"), value) and not _fill(page, "input[name=uidField]", value) and not _fill(page, "input[type=email]", value):
        raise AuthentikError("authentik 登录页的邮箱框填不进去")
    say(f"authentik 登录页填了 {email}")
    time.sleep(0.4)
    if not _enter_locator(page, ("input[name=uidField]", "input[type=email]")) and not _submit(page):
        raise AuthentikError("authentik 登录页没有可点的提交按钮")
    if not password:
        return "no-password"
    if not _wait_field(page, ("input[name=password]", "input[type=password]"), deadline):
        # 有些流程会把邮箱和密码放在同一屏
        if not _present(page, "input[type=password]"):
            raise AuthentikError("authentik 登录页没有出现密码框（这个账号可能不用密码？）")
    if not _type_locator(page, ("input[name=password]", "input[type=password]"), password) and not _fill(page, "input[name=password]", password):
        raise AuthentikError("authentik 登录页的密码框填不进去")
    say("authentik 登录页填了密码")
    time.sleep(0.4)
    if not _enter_locator(page, ("input[name=password]", "input[type=password]")) and not _submit(page):
        raise AuthentikError("authentik 登录页密码这一步没有可点的提交按钮")
    return "ok"


def _type_locator(page, selectors, value: str) -> bool:
    """优先用 Playwright 的 locator（会穿过 open shadow DOM），用键盘输入 + 回车提交。"""
    for sel in selectors:
        try:
            locator = page.locator(sel).first
            if locator.count() and locator.is_visible():
                locator.click()
                locator.fill(value)
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _enter_locator(page, selectors) -> bool:
    for sel in selectors:
        try:
            locator = page.locator(sel).first
            if locator.count() and locator.is_visible():
                locator.press("Enter")
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _wait_field(page, selectors, deadline: float) -> bool:
    while time.monotonic() < deadline:
        for sel in selectors:
            if _present(page, sel):
                return True
        time.sleep(0.4)
    return False
