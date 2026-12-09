"""给一队的成员准备代理。两件互不相干的事（2026-12-01 用户定之后拆开的）：

1. 本地代理：所有成员（含备用）身份里的代理写成这一队的源代理原样（不带子域名，11-30 用户定的）。纯本地，不调接口。
2. 上架用的子域名：外部平台不让两个号用同一条代理，所以同一条源代理把 IP 换成不同的子域名，一个上架的号一个。
   **只在要上架时才要，有几个席位要几个**（用户 12-01：「3个席位 你子域名伪装了4个代理 只需要3个就可以了 上架用的
   如果没勾选上架 那么就不需要取获取这个伪装代理」）。要来的先放在队伍记录的 subdomains_free 里，
   哪个成员上架就拿一个，记到 member_proxies[成员] 名下。

全局脚本（GLOBAL = True）：不用勾选身份，面板里选中直接点「执行」，在面板后端执行，不开浏览器。
订阅流程（domain_fill）订阅成功后会自动做这一步，成员加入时子域名不够也会自己补；这个脚本是单独补做 / 重做用的。

哪一队：按域名找 config/domain_flow.json 里这个域名最近一支「已订阅」的队伍。
接口、令牌的配置见 team_proxy.py（config/secrets.ini 的 [proxy_subdomain]）。
注意：要子域名是真的建 DNS 记录，没有删除接口。「只查看」时只读名额、列出成员，不建记录、不改代理。

以前的队伍（12-01 之前）是每个成员一个子域名、订阅后就全分好了：member_proxies 里已经有的照旧用，不受影响。
"""

import json
import os
import time
from pathlib import Path

import team_proxy
from identity_store import load_meta, mask_proxy, normalize_proxy

TITLE = ""   # 第二台测试包：只在下拉框里留开team车和团队轮换（开team车 / 轮换照样按名字调用它）
GLOBAL = True
PARAMS = [
    {"name": "domain", "label": "队伍的域名（例如 3v2tbm.sbs）；填这一队里谁的邮箱也行，自动取 @ 后面的域名", "type": "text", "default": "",
     "required": True, "domain_from_email": True},
    {"name": "subdomains", "label": "同时准备上架用的子域名：按席位数补齐，已经有的不重复要（会真的建 DNS 记录；不上架就不用勾）",
     "type": "bool", "default": False, "remember": False},
    {"name": "dry_run", "label": "只查看：只读名额、列出成员，不建子域名、不改代理", "type": "bool", "default": True},
]

RECORD = Path(__file__).resolve().parent.parent / "config" / "domain_flow.json"
OUT_STATES = ("skipped_captcha", "banned")     # 这些成员没加入过团队、以后也不会再用：名下的子域名可以让给别人


def load_record() -> dict:
    try:
        data = json.loads(RECORD.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_record(data: dict) -> None:
    tmp = RECORD.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    os.replace(tmp, RECORD)


def seat_count(team: dict) -> int:
    """这一队有几个席位（= 几个成员会加入、上架）；记录里没写就按成员数"""
    seats = team.get("seats")
    total = sum(int(v or 0) for v in seats.values()) if isinstance(seats, dict) else int(seats or 0)
    return total or len(team.get("members") or [])


def _state(team: dict, name: str) -> str:
    return ((team.get("member_status") or {}).get(name) or {}).get("state") or ""


def _owner(key: str) -> str:
    """member_proxies 的键是「成员」或「成员#k」（k = 这个成员的第 k+1 个子域名，同时上几个 S1 账号时用）"""
    return key.split("#", 1)[0]


def hosts_needed(team: dict, want: int, slots: int = 1) -> int:
    """要让 want 个成员都能上架，这一队还差几个子域名。已经有的 = 空着的 + 记在还用得上的成员名下的
    （被图片验证跳过、被封禁、已经不在这一队的成员名下的不算，那些会让出来）"""
    members = set(team.get("members") or [])
    # 每个成员要 slots 个（勾了几个 S1 账号就是几；12-01 S1 多账号）
    held = sum(1 for key, host in (team.get("member_proxies") or {}).items()
               if host and _owner(key) in members and _state(team, _owner(key)) not in OUT_STATES)
    return max(0, int(want) * max(1, int(slots or 1)) - held - len(team.get("subdomains_free") or []))


def add_hosts(team: dict, count: int, log) -> list:
    """向接口再要 count 个子域名，放进 team["subdomains_free"]。返回这次要到的。出错抛 team_proxy.ProxySubdomainError。
    幂等键带上「要完之后一共几个」：同一次请求断了重发不会多建一批，下次真的要更多时键又不一样"""
    count = int(count)
    if count <= 0:
        return []
    # 作废的（subdomains_dead：平台不认、换掉的，12-01 mz3by.sbs）也算进去，不然键和上次一样，接口会把旧的那批原样还回来
    total = (len(team.get("member_proxies") or {}) + len(team.get("subdomains_free") or [])
             + len(team.get("subdomains_dead") or []) + count)
    base = f"team-{team.get('org') or team.get('admin')}-hosts-{total}"
    key = "".join(c for c in base if 33 <= ord(c) <= 126)[:120]
    hosts = team_proxy.allocate_hosts(count, log, key, proxy=team.get("member_source_proxy"))
    team.setdefault("subdomains_free", []).extend(hosts)
    team["subdomains_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    team.pop("subdomain_error", None)
    return hosts


def host_for(team: dict, name: str, slot: int = 0) -> str:
    """这个成员上架用的子域名：分过就用原来的；没分过就从空着的里拿一个、记到它名下；
    没有空的，就拿一个用不上的成员（OUT_STATES、已经不在这一队）名下的；都没有返回 ''（调用方再去要）"""
    key = name if not slot else f"{name}#{int(slot)}"      # 第 2、3… 个 S1 账号用这个成员另外的子域名
    proxies = team.setdefault("member_proxies", {})
    if proxies.get(key):
        return proxies[key]
    free = team.setdefault("subdomains_free", [])
    if free:
        proxies[key] = free.pop(0)
        return proxies[key]
    members = set(team.get("members") or [])
    for other, host in list(proxies.items()):
        # 管理员不在 members 里，但它顶上之后名下也有子域名（团队轮换的「管理员顶上」）：不能当成没人用的拿走
        if (_owner(other) != name and _owner(other) != team.get("admin") and host
                and (_owner(other) not in members or _state(team, _owner(other)) in OUT_STATES)):
            proxies.pop(other)
            proxies[key] = host
            return host
    return ""


# 上架时平台说这条代理用不了的几种说法（ccmax：「代理不可用（HTTP 409）」；Citywind 一套：「没有可用的出口代理」；
# 还有各家的「代理已被占用」）。碰到就给这个人换一个新子域名再试（12-05 用户：「代理失败的换一个新子域名」）
PROXY_FAIL_MARKS = ("代理不可用", "HTTP 409", "没有可用的出口代理", "代理已被占用")


def proxy_failed(message) -> bool:
    return any(mark in str(message or "") for mark in PROXY_FAIL_MARKS)


def replace_host(team: dict, name: str, slot: int, log) -> str:
    """这个人名下的子域名平台不认了：作废（记进 team["subdomains_dead"]，以后不再用），向接口要一个新的记到它名下，返回新的。
    接口真的会写 DNS、没有删除，所以只在平台明确说代理用不了的时候调。要不到会抛 team_proxy.ProxySubdomainError"""
    key = name if not slot else f"{name}#{int(slot)}"
    old = team.setdefault("member_proxies", {}).pop(key, "")
    if old:
        team.setdefault("subdomains_dead", []).append(old)
    add_hosts(team, 1, log)
    new = host_for(team, name, slot)
    log(f"{name.split('@')[0]} 上架用的子域名换了：{old or '（没有）'} → {new}（旧的作废，不再用）")
    return new


def prepare_team(team: dict, log, hosts: int = 0) -> None:
    """订阅成功后给这一队做的准备：所有成员写本地代理；hosts > 0（勾了上架）再要 hosts 个上架用的子域名（已经够了就不要）。
    本地代理写不上会抛出来；子域名没要到只记一笔（team["subdomain_error"]）——成员照常加入，上架时还会再要一次"""
    members = list(team.get("members") or [])
    log(f"给 {len(members)} 个成员写本地代理：源代理 "
        f"{mask_proxy(normalize_proxy(team.get('member_source_proxy') or team_proxy.source_proxy()))}（原样，不带子域名）")
    team_proxy.write_local_proxy(members, log, proxy=team.get("member_source_proxy"))
    team["member_proxy_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    need = hosts_needed(team, hosts) if hosts > 0 else 0
    if not need:
        if hosts <= 0:
            log("没勾上架：不用子域名，没有调套子域名接口")
        return
    try:
        add_hosts(team, need, log)
    except team_proxy.ProxySubdomainError as e:
        team["subdomain_error"] = str(e)[:200]
        log(f"上架用的子域名没要到：{e}（成员照常加入；上架时会再要一次）")


def run(ctx):
    domain = str(ctx.param("domain") or "").strip().lower().rsplit("@", 1)[-1].strip()      # 填邮箱也行：取 @ 后面的域名
    record = load_record()
    teams = [t for t in (record.get(domain) or {}).get("teams") or [] if t.get("status") == "subscribed"]
    if not teams:
        raise RuntimeError(f"{domain} 没有已订阅的队伍（config/domain_flow.json 里找不到）")
    team = teams[-1]
    members = list(team.get("members") or [])
    seats = seat_count(team)
    proxies, free = team.get("member_proxies") or {}, team.get("subdomains_free") or []
    ctx.log(f"队伍：管理员 {team.get('admin')}，成员 {len(members)} 个，席位 {seats} 个，组织 {team.get('org')}；"
            f"上架用的子域名：已经记到成员名下 {len(proxies)} 个，空着 {len(free)} 个")
    for name in members:
        ctx.log(f"  {name} 现在的代理：{mask_proxy(load_meta(name).get('proxy')) or '（没配）'}"
                + (f"；上架用的子域名 {proxies[name]}" if name in proxies else ""))
    want_hosts = seats if ctx.param("subdomains", False) else 0
    need = hosts_needed(team, want_hosts) if want_hosts else 0
    if ctx.param("dry_run", True):
        text = f"只查看：{len(members)} 个成员的本地代理会写成这一队的源代理"
        if not want_hosts:
            return text + "；没勾「准备上架用的子域名」，不会调套子域名接口。没有改任何东西"
        if not need:
            return text + f"；上架用的子域名已经够 {seats} 个席位用，不用再要。没有改任何东西"
        info = team_proxy.quota(need, (team_proxy.config().get("root") or "auto"))
        return (text + f"；上架用的子域名还差 {need} 个，名额{'够' if info.get('fits') else '不够'}"
                f"（共剩 {info.get('total_remaining')} 个，每域上限 {info.get('per_domain_limit')}）"
                + (f"；{info.get('message')}" if info.get("message") else "") + "。没有建子域名，没有改代理")
    prepare_team(team, ctx.log, hosts=want_hosts)
    save_record(record)
    free = team.get("subdomains_free") or []
    return (f"{domain}：{len(members)} 个成员的本地代理已写成这一队的源代理"
            + (f"；上架用的子域名没要到：{team['subdomain_error']}" if team.get("subdomain_error")
               else f"；上架用的子域名现在空着 {len(free)} 个、已记到成员名下 {len(team.get('member_proxies') or {})} 个" if want_hosts
               else "；没勾上架用的子域名，没有调接口"))
