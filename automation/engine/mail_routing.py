"""母号域名的收信：用 Cloudflare token 把这个域名的 Email Routing 配好（兜底规则 → 收信 worker）。

为什么要有这一步（2026-12-09 实测）：yangday.lat / yangday.lol 转进 Cloudflare 后 Email Routing 是开着的、MX 也有，
但兜底规则（catch-all）是默认的「丢弃」，Claude 的登录邮件被直接丢掉——send_magic_link 回 200，取信接口一直 404，
注册停在「等邮箱收 magic link…」150 秒后失败。以前要到套件的「邮箱」页手动加域名才会配，流程里没有哪一步管它。

用户的要求（同一天）：「我只需要注册好域名，转移到 cf，系统根据我的 CF token 自行配置」。

做什么：
    1. 找到 zone（域名不在这个 Cloudflare 账号下 → 不管它，只提醒一句；zone 还没生效 → 报错说清楚）
    2. Email Routing 没开就开（会自动加 MX / SPF）
    3. 这个邮箱自己有没有单独的地址规则（地址规则排在兜底规则前面）：
       指到收信 worker → 好；转发到别的邮箱 → 默认不动它、报错说清楚（[mailbox] address_rules = worker 时改成指到 worker）
    4. 没有地址规则时看兜底规则：已经指到收信 worker → 不动；是「丢弃」或没启用 → 改成指到收信 worker；
       已经启用并指到别处（转发到某个邮箱 / 别的 worker）→ 不动它，报错让人自己决定

同一天第二次实测：兜底规则配好之后 info@yangday.lat 还是收不到——这两个域名上各有一条 info@<域名> → 转发到 Gmail 的
地址规则（开 Email Routing 的向导会让人先建一个地址），母号邮箱恰好就是 info@，登录邮件全去了 Gmail。
所以检查的是「这个邮箱」的信最后去哪，不只是域名的兜底规则。

配置（config/secrets.ini）：
    [cloudflare]
    token = ...            # 和 SSO 写 DNS 用的是同一个。需要的权限：Zone 读、DNS 编辑、Email Routing Rules 编辑、
                           # Zone Settings 编辑（开 Email Routing 时要）
    [mailbox]
    worker = zls-mailbox   # 可选；收信 worker 的名字。写 off = 不自动配收信
    address_rules = keep   # 可选；母号邮箱自己有转发规则时：keep（默认）= 不动、报错；worker = 改成指到收信 worker

没有 [cloudflare] token 时退回 ~/.cloudflare/env 里的 CLOUDFLARE_MAILBOX_TOKEN / CLOUDFLARE_API_TOKEN（套件「邮箱」页用的那个）。
"""

from pathlib import Path

import requests
import secrets_store

CF_API = "https://api.cloudflare.com/client/v4"
DEFAULT_WORKER = "zls-mailbox"
ENV_FILE = Path.home() / ".cloudflare" / "env"


class MailRoutingError(RuntimeError):
    pass


class _Denied(Exception):
    """这个 token 没有这个接口的权限（换一个 token 试，或者当成「不知道」）"""


def worker_name() -> str:
    return (secrets_store.get("mailbox", "worker") or "").strip() or DEFAULT_WORKER


def enabled() -> bool:
    return worker_name().lower() not in ("off", "0", "no", "false")


def takeover() -> bool:
    """母号邮箱自己的地址规则指到别处时，要不要改成指到收信 worker（默认不改：那是人特意配的转发）"""
    return (secrets_store.get("mailbox", "address_rules") or "").strip().lower() in ("worker", "takeover", "1", "on", "yes")


def tokens() -> list:
    out = [(secrets_store.get("cloudflare", "token") or "").strip()]
    try:
        env = dict(line.split("=", 1) for line in ENV_FILE.read_text("utf-8").splitlines()
                   if "=" in line and not line.lstrip().startswith("#"))
    except OSError:
        env = {}
    out += [(env.get(key) or "").strip() for key in ("CLOUDFLARE_MAILBOX_TOKEN", "CLOUDFLARE_API_TOKEN")]
    return list(dict.fromkeys(t for t in out if t))


def _cf(token: str, method: str, path: str, payload=None):
    try:
        response = requests.request(method, CF_API + path, json=payload, timeout=45,
                                    headers={"Authorization": "Bearer " + token},
                                    proxies={"http": None, "https": None})
    except requests.RequestException as e:
        raise MailRoutingError(f"Cloudflare 接口连不上：{type(e).__name__}") from e
    try:
        data = response.json()
    except ValueError:
        data = {}
    if response.status_code in (401, 403):
        raise _Denied(f"{method} {path} → {response.status_code}")
    if response.status_code >= 400 or data.get("success") is False:
        detail = "; ".join(f"{e.get('code')}: {e.get('message')}" for e in data.get("errors") or [])
        raise MailRoutingError(f"Cloudflare {method} {path.split('?')[0]} → {response.status_code} {detail or response.text[:160]}")
    return data.get("result")


def _zone(token: str, domain: str):
    """(zone, 是不是域名本身)。邮箱域名是子域名时往上找到它所在的 zone"""
    labels = domain.split(".")
    for i in range(0, max(1, len(labels) - 1)):
        name = ".".join(labels[i:])
        zones = _cf(token, "GET", f"/zones?name={name}") or []
        for zone in zones:
            if str(zone.get("name", "")).lower() == name:
                return zone, i == 0
    return None, False


def _catch_all_view(rule: dict) -> dict:
    actions = (rule or {}).get("actions") or []
    kind = str(actions[0].get("type") or "") if actions else ""
    value = actions[0].get("value") or [] if actions else []
    return {"enabled": bool((rule or {}).get("enabled")), "kind": kind,
            "target": str(value[0]) if value else ""}


def _address_rule(token: str, zone_id: str, email: str):
    """这个邮箱自己的地址规则（启用着的）。没有返回 None"""
    page = 1
    while page <= 20:
        rows = _cf(token, "GET", f"/zones/{zone_id}/email/routing/rules?per_page=50&page={page}") or []
        for rule in rows:
            if not rule.get("enabled"):
                continue
            for matcher in rule.get("matchers") or []:
                if matcher.get("type") == "literal" and str(matcher.get("value") or "").strip().lower() == email:
                    return rule
        if len(rows) < 50:
            break
        page += 1
    return None


def _where(rule: dict) -> str:
    """规则把信送到哪（给人看；邮箱只露域名）"""
    view = _catch_all_view(rule)
    if view["kind"] == "forward":
        targets = [str(v) for a in rule.get("actions") or [] for v in a.get("value") or []]
        return "转发到 " + "、".join(f"{t.split('@')[0][:2]}…@{t.split('@')[-1]}" for t in targets)
    return f"{view['kind']} {view['target']}".strip() or "没有动作"


def inspect(address: str) -> dict:
    """只读：这个邮箱（或域名）现在收不收得到信。给完整邮箱时连它自己的地址规则一起看。返回
    {state: ok | fixable | blocked | unknown, text: 给人看的一句话, zone, token}
    - ok       信会进收信 worker
    - fixable  没配好，但 ensure() 能自动配
    - blocked  自动配不了（zone 没生效 / 规则指到别处 / 邮箱在子域名上），text 里写了原因
    - unknown  查不了（没有 token / 域名不在这个账号下 / 没权限），不挡流程"""
    address = address.strip().lower().rstrip(".")
    email = address if "@" in address else ""
    domain = address.rsplit("@", 1)[-1]
    worker = worker_name()
    if not enabled():
        return {"state": "unknown", "text": "[mailbox] worker = off：不自动配收信"}
    candidates = tokens()
    if not candidates:
        return {"state": "unknown", "text": "没有 Cloudflare token，没法检查这个域名的收信（流程配置 →「SSO」里填）"}
    denied = ""
    for token in candidates:
        try:
            zone, exact = _zone(token, domain)
        except _Denied as e:
            denied = str(e)
            continue
        if not zone:
            continue
        if not exact:
            return {"state": "blocked", "text": f"母号邮箱在子域名 {domain} 上（zone 是 {zone.get('name')}）：子域名的收信不会自动配，"
                                                 f"换成 @{zone.get('name')} 的邮箱，或自己在 Cloudflare 上配"}
        if str(zone.get("status") or "") != "active":
            return {"state": "blocked", "text": f"{domain} 在 Cloudflare 上还没生效（状态 {zone.get('status') or '未知'}）："
                                                 f"到注册商把 NS 改成 Cloudflare 给的那两个，等它变成 active 再来"}
        zone_id = zone["id"]
        try:
            rule = _catch_all_view(_cf(token, "GET", f"/zones/{zone_id}/email/routing/rules/catch_all") or {})
        except _Denied as e:
            denied = str(e)
            continue
        except MailRoutingError:
            rule = {"enabled": False, "kind": "", "target": ""}   # Email Routing 从没开过时这条规则可能还不存在
        try:
            routing = bool((_cf(token, "GET", f"/zones/{zone_id}/email/routing") or {}).get("enabled"))
        except _Denied:
            routing = None          # 这个 token 看不了开关：按 MX 记录猜
            try:
                rows = _cf(token, "GET", f"/zones/{zone_id}/dns_records?type=MX&name={domain}") or []
                routing = any("mx.cloudflare.net" in str(r.get("content") or "") for r in rows) or None
            except (_Denied, MailRoutingError):
                pass
        base = {"zone": zone_id, "token": token, "routing": routing, "rule": rule}
        own = None
        if email:
            try:
                own = _address_rule(token, zone_id, email)
            except (_Denied, MailRoutingError):
                own = None
        if own is not None:
            view = _catch_all_view(own)
            if view["kind"] == "worker" and view["target"] == worker:
                if routing is False:
                    return {**base, "state": "fixable", "text": f"{email} 的地址规则指对了，但 Email Routing 没开"}
                return {**base, "state": "ok", "text": f"{email} 的收信已经配好（地址规则 → {worker}）"}
            if takeover():
                return {**base, "state": "fixable", "own": own,
                        "text": f"{email} 有一条单独的地址规则（{_where(own)}），登录邮件进不了取信接口"}
            return {**base, "state": "blocked", "own": own,
                    "text": f"{email} 在 Cloudflare 上有一条单独的地址规则（{_where(own)}），它排在兜底规则前面：登录邮件去了那里，"
                            f"进不了取信接口。换一个没有单独规则的前缀当母号邮箱（比如 admin@{domain}），"
                            f"或者让系统接管（config/secrets.ini 的 [mailbox] 里写 address_rules = worker，会把这条规则改成指到 {worker}）"}
        if rule["enabled"] and rule["kind"] == "worker" and rule["target"] == worker:
            if routing is False:
                return {**base, "state": "fixable", "text": f"{domain} 的兜底规则指对了，但 Email Routing 没开"}
            return {**base, "state": "ok", "text": f"{domain} 的收信已经配好（兜底规则 → {worker}）"}
        if rule["enabled"] and rule["kind"] not in ("", "drop"):
            where = f"{rule['kind']} {rule['target']}".strip()
            return {**base, "state": "blocked",
                    "text": f"{domain} 的兜底规则已经指到别处（{where}），没有动它：登录邮件不会进取信接口。"
                            f"要用这个域名注册，就到 Cloudflare → Email Routing 把兜底规则改成 worker {worker}"}
        now = "丢弃" if rule["kind"] == "drop" else "没设"
        return {**base, "state": "fixable",
                "text": f"{domain} 的兜底规则是「{now}」{'' if routing is not False else '，Email Routing 也没开'}：收不到登录邮件"}
    if denied:
        return {"state": "unknown", "text": f"Cloudflare token 权限不够，查不了 {domain} 的收信（{denied}）"}
    return {"state": "unknown", "text": f"{domain} 不在这个 Cloudflare 账号下（或 token 看不到它）：收信没法自动配，"
                                         f"确认这个域名的邮件能进取信接口"}


def ensure_subdomain(host: str, log=None) -> str:
    """让一个子域名（成员邮箱用的 ib.<队伍域名>）也收得到信：在它上面加 Email Routing 的 MX / SPF 记录。
    兜底规则是整个 zone 共用的，子域名的信一样进收信 worker。已经有了返回 ''，新加了返回一句说明；
    没有令牌 / 没开收信 / 令牌没权限 → MailRoutingError（调用方只记日志：SSO 成员登录不靠收信）"""
    host = host.strip().lower().rstrip(".")
    if not enabled():
        return ""
    last = "没有 Cloudflare 令牌"
    for token in tokens():
        try:
            zone, is_root = _zone(token, host)
            if not zone:
                last = f"Cloudflare 账号里没有 {host} 所在的 zone"
                continue
            if is_root:
                return ""
            state = _cf(token, "GET", f"/zones/{zone['id']}/email/routing/dns?subdomain={host}") or {}
            if isinstance(state, dict) and not state.get("errors"):
                return ""
            _cf(token, "POST", f"/zones/{zone['id']}/email/routing/dns", {"name": host})
            return f"子域名 {host} 的收信记录（MX / SPF）已加上"
        except _Denied as error:
            last = f"令牌没有改 Email Routing 的权限（{error}）"
        except MailRoutingError as error:
            last = str(error)
    raise MailRoutingError(f"子域名 {host} 的收信没配上：{last}")


def ensure(address: str, log=None) -> str:
    """让这个域名收得到信。配好 / 本来就好 → 返回一句说明；自动配不了 → MailRoutingError；查不了 → 只提醒一句，返回 ''"""
    log = log or (lambda _text: None)
    address = address.strip().lower().rstrip(".")
    domain = address.rsplit("@", 1)[-1]
    info = inspect(address)
    if info["state"] == "ok":
        return info["text"]
    if info["state"] == "unknown":
        log("收信：注意：" + info["text"])
        return ""
    if info["state"] == "blocked":
        raise MailRoutingError(info["text"])
    token, zone_id, worker = info["token"], info["zone"], worker_name()
    log(f"收信：{info['text']} → 自动配置")
    try:
        if info.get("routing") is False:
            try:
                _cf(token, "POST", f"/zones/{zone_id}/email/routing/enable", {})
            except MailRoutingError:
                _cf(token, "POST", f"/zones/{zone_id}/email/routing/dns", {})
            log(f"收信：已打开 {domain} 的 Email Routing（MX / SPF 由 Cloudflare 自己加，新记录生效要等一两分钟）")
        own = info.get("own")
        if own is not None:
            # 母号邮箱自己的地址规则（[mailbox] address_rules = worker 才会走到这里）：只改动作，匹配条件、名字、顺序不动
            log(f"收信：把 {address} 的地址规则从「{_where(own)}」改成指到 {worker}（原来的去向记在这一行，要改回去照它填）")
            _cf(token, "PUT", f"/zones/{zone_id}/email/routing/rules/{own['id']}", {
                "name": own.get("name") or address, "enabled": True, "priority": own.get("priority") or 0,
                "matchers": own.get("matchers"), "actions": [{"type": "worker", "value": [worker]}],
            })
            rule = _catch_all_view(_address_rule(token, zone_id, address) or {})
            if not (rule["kind"] == "worker" and rule["target"] == worker):
                raise MailRoutingError(f"{address} 的地址规则改完再读还是不对（{rule}）")
            return f"{address} 的收信已自动配好（地址规则 → {worker}）"
        _cf(token, "PUT", f"/zones/{zone_id}/email/routing/rules/catch_all", {
            "name": f"{worker} catch-all", "enabled": True,
            "matchers": [{"type": "all"}], "actions": [{"type": "worker", "value": [worker]}],
        })
        rule = _catch_all_view(_cf(token, "GET", f"/zones/{zone_id}/email/routing/rules/catch_all") or {})
    except _Denied as e:
        raise MailRoutingError(
            f"Cloudflare token 权限不够，配不了 {domain} 的收信（{e}）：token 要有 Email Routing Rules 编辑、"
            f"Zone Settings 编辑、DNS 编辑") from e
    if not (rule["enabled"] and rule["kind"] == "worker" and rule["target"] == worker):
        raise MailRoutingError(f"{domain} 的兜底规则改完再读还是不对（{rule}）")
    return f"{domain} 的收信已自动配好（兜底规则 → {worker}）"
