"""代理套子域名：拿一条代理，调接口给它的 IP 生成 N 个子域名——**只给上架用**（2026-12-01 用户定）。

为什么要子域名：外部平台不让两个号用同一条代理（「代理已被占用」），所以同一条源代理把 IP 换成不同的子域名，
每个上架的号一个写法。本地浏览器不用子域名：成员身份里的代理写原始的那条（11-30 用户定的）。
所以：
    - 要几个：这一队有几个席位（几个成员会加入并上架）就要几个，备用成员不要（12-01 用户：「3个席位…只需要3个就可以了」）；
    - 要不要：没勾上架就完全不调这个接口（「如果没勾选上架 那么就不需要取获取这个伪装代理」）；
    - 给谁：要来的子域名先放在队伍记录的 subdomains_free 里，哪个成员上架就拿一个，记到 member_proxies[成员] 名下
      （scripts/team_member_proxy.py 的 add_hosts / host_for）。

接口文档：docs/代理套子域名-对外API文档.md（panel-domain-ops 1.3.16）。要点：
    POST https://panel.amumu.website:18088/domain-ops/api/proxy-subdomain/allocate   写入接口，会真的建 DNS 记录
        请求体只能有 proxy / count（1~50）/ root / idempotency_key 四个字段
        返回 lines：N 行代理，格式和传进去的一样，只是 IP 换成了「子域名.主域名」；rows[i].hostname 是对应的主机名
    GET  …/quota?root=auto&count=N    只读，看名额够不够
    鉴权：请求头 X-Domain-Ops-Program-Token，令牌不进 URL、请求体、日志
    幂等键：同一个键（且 IP、数量、root 相同）24 小时内重复调用不会再建一批，只把原来那批原样返回。
        注意这 24 小时只是「这个键还认不认」的期限（文档第 7 节），**子域名本身建了就一直有效，没有期限**。
        所以要来的子域名要自己记下来（config/domain_flow.json），上架时用记下来的子域名在本地拼（with_host），不再去调接口
    没有删除接口：分配出去的子域名收不回来，所以不要拿 allocate 试错

配置（config/secrets.ini，不进 git）：
    [proxy_subdomain]
    token = <程序令牌>                 ← 用户自己填
    proxy = 139.171.245.220:15165:user:pass   没有成员代理池时用的那条源代理（现在每队的源代理从成员代理池里取，见 member_proxies.py）
    root = auto                        主域名，auto = 从域名池里自动分
    url = …                            可选，换接口地址时用

本机直连接口，不走代理。日志里只出现主机名和打过码的代理，不出现令牌和账密。
"""

import re

import requests

import secrets_store
from identity_store import mask_proxy, normalize_proxy, set_proxy

SECTION = "proxy_subdomain"
DEFAULT_URL = "https://panel.amumu.website:18088/domain-ops/api/proxy-subdomain"
TOKEN_HEADER = "X-Domain-Ops-Program-Token"
MAX_COUNT = 50


class ProxySubdomainError(RuntimeError):
    pass


def config() -> dict:
    return secrets_store.sections("").get(SECTION) or {}


def source_proxy() -> str:
    """配置里要套子域名的那条代理"""
    proxy = (config().get("proxy") or "").strip()
    if not proxy:
        raise ProxySubdomainError(f"config/secrets.ini 的 [{SECTION}] 里还没填 proxy（要套子域名的那条代理）")
    if "\n" in proxy or "\r" in proxy:
        raise ProxySubdomainError(f"[{SECTION}] 的 proxy 只能是一条代理，不能有换行")
    return proxy


def _call(method: str, path: str, **kwargs) -> dict:
    conf = config()
    token = "".join((conf.get("token") or "").split())
    if not token:
        raise ProxySubdomainError(f"config/secrets.ini 的 [{SECTION}] 里还没填 token（程序令牌）")
    url = (conf.get("url") or DEFAULT_URL).rstrip("/") + path
    try:
        r = requests.request(method, url, headers={TOKEN_HEADER: token}, timeout=90,
                             proxies={"http": None, "https": None}, **kwargs)
    except requests.RequestException as e:
        raise ProxySubdomainError(f"套子域名接口连不上：{type(e).__name__}") from e
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.status_code == 401:
        raise ProxySubdomainError("套子域名接口说令牌不对（401）：检查 [proxy_subdomain] 的 token")
    if r.status_code != 200 or not isinstance(data, dict) or data.get("ok") is not True:
        error = data.get("error") if isinstance(data, dict) else None
        if isinstance(error, dict):
            detail = f"{error.get('code')}：{error.get('message')}"
        else:
            detail = str(error or r.text[:120]).replace("\n", " ")
        raise ProxySubdomainError(f"套子域名接口返回 {r.status_code}（{detail}）")
    return data


def quota(count: int = None, root: str = "auto") -> dict:
    """只读：看名额。给了 count 时返回里的 fits 表示放不放得下"""
    params = {"root": root or "auto"}
    if count:
        params["count"] = int(count)
    return _call("GET", "/quota", params=params)


def allocate(proxy: str, count: int, root: str = "auto", key: str = None) -> dict:
    """写入：给这条代理的 IP 建 count 个子域名。返回接口原样的结果（lines 里有账密，调用方别打进日志）"""
    count = int(count)
    if not 1 <= count <= MAX_COUNT:
        raise ProxySubdomainError(f"一次只能要 1~{MAX_COUNT} 个子域名，现在要 {count} 个")
    body = {"proxy": proxy, "count": count, "root": root or "auto"}
    if key:
        body["idempotency_key"] = key
    data = _call("POST", "/allocate", json=body)
    lines, rows = data.get("lines") or [], data.get("rows") or []
    if len(lines) != count or len(rows) != count:
        raise ProxySubdomainError(f"套子域名接口返回的条数不对：要 {count} 条，给了 {len(lines)} 条")
    return data


IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")


def with_host(proxy: str, host: str) -> str:
    """把代理里的 IP 换成 host，其余原样（和接口返回 lines 的做法一样）。行里要正好有一个 IP"""
    found = set(IPV4.findall(proxy))
    if len(found) != 1:
        raise ProxySubdomainError(f"源代理里应该正好有一个 IP，现在找到 {len(found)} 个")
    return proxy.replace(found.pop(), host)


def allocate_hosts(count: int, log, key: str = None, proxy: str = None) -> list:
    """调一次 allocate，给源代理的 IP 建 count 个子域名，返回主机名列表（上架用，一个号一个）。
    真的写 DNS、没有删除：要几个就建几个，别多要。出错抛 ProxySubdomainError"""
    conf = config()
    proxy = proxy or source_proxy()      # 给了就用给的（这一队从成员代理池里取的那条），没给用配置里那条
    root = (conf.get("root") or "auto").strip() or "auto"
    log(f"向套子域名接口要 {count} 个子域名（上架用）：源代理 {mask_proxy(normalize_proxy(proxy))}，主域名 {root}"
        + (f"，幂等键 {key}" if key else ""))
    data = allocate(proxy, count, root, key)
    replay = any(row.get("idempotent_replay") for row in data["rows"])
    saved = data.get("saved") or {}
    hosts = [row.get("hostname") for row in data["rows"]]
    log(f"套子域名接口：IP {data.get('ip')} → {len(hosts)} 个子域名"
        + ("（幂等重放：还是之前那一批，没有新建）" if replay else "（新建）") + f"：{'、'.join(hosts)}"
        + ("" if saved.get("ok") else f"；注意：接口那边映射没存上（{saved.get('reason')}），DNS 已经写了"))
    return hosts


def write_local_proxy(members: list, log, proxy: str = None) -> None:
    """把原始的源代理（不带子域名）写进这些成员身份的代理：本地浏览器直接用原始代理（11-30 用户定的）。纯本地，不调接口。
    写进身份走 set_proxy：用户名里带 os_linux 的会在保存时换成 os_windows（保存规则，只在有这段字时才换）。
    proxy 没给用配置里那条"""
    proxy = proxy or source_proxy()
    for member in members:
        meta = set_proxy(member, proxy)
        log(f"  {member} 本地代理 → {mask_proxy(meta.get('proxy'))}")
