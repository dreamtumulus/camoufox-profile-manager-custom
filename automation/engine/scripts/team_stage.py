"""分队执行：同一个 team，每一段单独跑，从任意一段接着来。

为什么要有它：开 team 是一条长链（登录 → 建队 → 订阅 → 配 SSO → 拉成员 → 上架 → 轮换），
实际用的时候经常是「母号已经注册好/已经订阅过，只想配 SSO 或只拉成员」。这个脚本把每一段拆开，
每段只读它需要的东西、只写它做完的结果（config/domain_flow.json 里这一队的记录），互不依赖：

    inspect  只看这一队现在到哪了（不开浏览器、不改东西）
    domain   只配域名解析（auth.<域名> → IdP；TXT 验证在 sso 段里做，要页面上的值）
    admin    母号：只跑指定的第 N~M 步（默认 1~11：登录 → 建队 → 付款页 → 订阅）
    sso      只配 SSO（phase=setup 只验证域名 + 设 SSO；all 全做；finish 只确认生效 + 开 JIT）
    members  只按邮箱列表拉成员（SSO 或邀请链接），多出来的当备用
    onboard  只给已经进队的成员上架（勾的平台各自授权一次）

参数里的 admin/domain/member_emails/平台勾选每次都要带（不依赖上一次运行）；队伍记录按域名存在
config/domain_flow.json，轮换和监控都读它。
"""

import re
import sys
import time
from pathlib import Path

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import claude_direct
from identity_store import create_identity, list_identities, load_account

TITLE = "分队执行（状态 / 域名 / 母号 / SSO / 拉成员 / 上架，各自独立）"
GLOBAL = True
INSTANCE_PARAM = "domain"
PARAMS = [
    {"name": "stage", "group": "做哪一段", "type": "select", "default": "inspect",
     "options": [["auto", "已付款：登录（没登录过才做）→ 配 SSO → 拉成员 →（勾了平台就上架）"],
                 ["login", "只登录（走接口 + 打码，不开界面点按钮）"],
                 ["link", "用邮箱里的 magic link 登录（先自己发一封，或等邮件）"],
                 ["inspect", "只看状态"], ["domain", "只配域名解析（auth）"],
                 ["admin", "母号：登录/建队/订阅（按步骤区间）"], ["sso", "只配 SSO"],
                 ["members", "只拉成员（按邮箱列表）"], ["onboard", "只上架"]]},
    {"name": "admin", "group": "做哪一段", "type": "text", "default": "",
     "label": "母号邮箱（这一段用哪个号）", "required": True},
    {"name": "domain", "group": "做哪一段", "type": "text", "default": "",
     "label": "队伍域名（留空 = 母号邮箱的域名）"},
    {"name": "member_emails", "group": "成员", "type": "textarea", "rows": 8, "default": "",
     "label": "成员邮箱列表（拉成员 / 上架时用，一行一个）"},
    {"name": "join_mode", "group": "成员", "type": "select", "default": "sso",
     "options": [["sso", "SSO 登录进队"], ["invite", "邀请链接"]],
     "hint": "SSO 要先有 SSO 段的结果（记录里 sso.ok），否则先跑 sso 段；邀请链接要有邀请链接"},
    {"name": "count", "group": "成员", "type": "int", "default": 0, "min": 0, "width": "half",
     "label": "这次让几个成员进队（0 = 席位数为准）"},
    {"name": "seats", "group": "母号", "type": "int", "default": 3, "min": 2, "width": "half"},
    {"name": "seats_standard", "group": "母号", "type": "int", "default": 0, "min": 0, "width": "half"},
    {"name": "start", "group": "母号", "type": "int", "default": 1, "min": 1, "width": "half",
     "label": "从第几步开始（1 登录页 … 6 建账号 … 9 建队 … 10 付款页 … 11 订阅）"},
    {"name": "stop", "group": "母号", "type": "int", "default": 11, "min": 0, "width": "half",
     "label": "做到第几步（0 = 到最后；默认 11 = 停在订阅）"},
    {"name": "phase", "group": "SSO", "type": "select", "default": "all",
     "options": [["all", "全做（验证域名 + 设 SSO + 测试 + 开 JIT）"], ["setup", "第一段：验证域名 + 设 SSO"], ["finish", "第二段：确认生效 + 开 JIT"]]},
    {"name": "ccmax_s1", "group": "上架", "per_account": "s1", "type": "bool", "default": False},
    {"name": "suphive", "group": "上架", "type": "bool", "default": False},
    {"name": "suphive_pool", "group": "上架", "type": "text", "default": "", "hidden": True},
    {"name": "ccgateways", "group": "上架", "type": "bool", "default": False},
    {"name": "distill5", "group": "上架", "type": "bool", "default": False},
    {"name": "dry_run", "group": "其它", "type": "bool", "default": False,
     "label": "只看（拉成员/上架段不开浏览器、不踢人）"},
    {"name": "proxy", "group": "母号", "type": "text", "default": "", "hidden": True},
    {"name": "wait", "group": "登录", "type": "int", "default": 600, "min": 60, "hidden": True,
     "label": "等 magic link 最多多少秒"},
    {"name": "assume_sso", "group": "成员", "type": "bool", "default": False,
     "label": "SSO 我自己配好了（不再检查记录里的 sso.ok，直接拉成员）"},
    {"name": "hc_nocaptcha", "group": "登录", "type": "bool", "default": False,
     "label": "hCaptcha 走打码平台（不勾 = 浏览器里自己出码，项目默认）"},
    {"name": "idp_password", "group": "成员", "type": "text", "default": "", "remember": True,
     "label": "IdP 默认密码（这一队所有成员通用）", "hint": "authentik 上每个成员账号都用这个密码；留空 = 用 secrets.ini 的 [authentik] default_password"},

]

PLATFORM_LABELS = {"ccmax_s1": "ccmax S1", "suphive": "suphive", "ccgateways": "ccgateways", "distill5": "D5"}


def clean_domain(value) -> str:
    return str(value or "").strip().lower().lstrip("@").rsplit("@", 1)[-1].rstrip(".")


def parse_emails(text) -> list:
    out, seen = [], set()
    for raw in re.split(r"[\s,;]+", str(text or "")):
        email = raw.strip().strip("<>()[]").lower()
        if not email or "@" not in email or email in seen:
            continue
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            continue
        seen.add(email)
        out.append(email)
    return out


def admin_name(ctx, domain: str) -> str:
    want = str(ctx.param("admin", "") or "").strip().lower()
    if not want:
        raise RuntimeError("这一段要先填母号邮箱")
    item = next((i for i in list_identities() if want in (i["name"].lower(), str(i.get("email") or "").lower())), None)
    if item is None:
        raise RuntimeError(f"没有母号身份 {want}（先做「自动注册母号」）")
    if domain and clean_domain(item.get("email") or item["name"]) != domain:
        raise RuntimeError(f"母号 {item['name']} 的域名不是 {domain}")
    return item["name"]


def _flow():
    import domain_fill

    return domain_fill


def load_entry(domain: str) -> dict:
    return _flow().load_record().get(domain) or {}


def teams_of(domain: str) -> list:
    return [t for t in load_entry(domain).get("teams") or [] if isinstance(t, dict)]


def save_team(domain: str, team: dict, teams: list | None = None) -> None:
    current = teams if teams is not None else teams_of(domain)
    if not any(t is team for t in current):
        current = [*current, team]
    _flow().save_record(domain, {"teams": current})


def ensure_admin_identity(ctx, email: str, proxy: str = "") -> str:
    """按邮箱拿到管理员身份；没有就照这个邮箱建一个（固定指纹、代理可空）。"""
    email = email.strip().lower()
    item = next((i for i in list_identities() if email in (i["name"].lower(), str(i.get("email") or "").lower())), None)
    if item is not None:
        if item.get("locked"):
            raise RuntimeError(f"母号身份「{item['name']}」已锁定")
        return item["name"]
    ctx.log(f"没有母号身份 {email}，按这个邮箱新建一个")
    proxy = proxy or None
    create_identity(email, proxy)
    item = next((i for i in list_identities() if email in (i["name"].lower(), str(i.get("email") or "").lower())), None)
    if item is None:
        raise RuntimeError(f"新建母号身份 {email} 之后找不到它")
    return item["name"]


def has_session(name: str) -> bool:
    """浏览器里有没有 claude.ai 的登录态（sessionKey）。"""
    try:
        cookies = claude_direct.claude_cookies(name)
    except Exception:  # noqa: BLE001 - 读不到就当没登录
        return False
    return any(str(key) == "sessionKey" and value for key, value in cookies.items())


def ensure_team(ctx, domain: str, admin: str) -> dict:
    """拿这一队的记录；没有就建一条（org 从母号的 cookie / 账号配置里认）。"""
    teams = teams_of(domain)
    team = teams[-1] if teams else None
    if team is None:
        team = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "admin": admin, "status": "external",
                "members": [], "member_status": {}, "seats": {"premium": int(ctx.param("seats", 3) or 3),
                                                             "standard": int(ctx.param("seats_standard", 0) or 0)}}
        ctx.log(f"这一队没有记录，新建一条（admin={admin}, domain={domain}）")
    if not team.get("org"):
        try:
            org = claude_direct.org_of(admin) or ""
        except Exception as e:  # noqa: BLE001
            org = ""
            ctx.log(f"读组织的 cookie 失败（不影响先做别的段）：{str(e)[:120]}")
        if org:
            team["org"] = org
            ctx.log(f"组织：{org}")
    save_team(domain, team, teams)
    return team


def stage_inspect(ctx) -> str:
    admin = str(ctx.param("admin", "") or "").strip().lower()
    domain = clean_domain(ctx.param("domain", "") or admin)
    if not domain:
        raise RuntimeError("给母号邮箱或队伍域名")
    teams = teams_of(domain)
    if not teams:
        return f"{domain}：还没有队伍记录。先跑「母号：登录/建队/订阅」段，或只配 SSO 后这里会有记录"
    team = teams[-1]
    joined = [m for m, s in (team.get("member_status") or {}).items() if (s or {}).get("state") == "joined"]
    onboarded = [m for m, s in (team.get("member_status") or {}).items() if (s or {}).get("onboarded")]
    return (f"{domain}：管理员 {team.get('admin')}；状态 {team.get('status') or '—'}；组织 {team.get('org') or '（没有）'}；"
            f"SSO {'已配好' if (team.get('sso') or {}).get('ok') else '没配'}；"
            f"成员记录 {len(team.get('members') or [])} 个，已进队 {len(joined)} 个，已上架 {len(onboarded)} 个；"
            f"备用 {len(team.get('spare_members') or [])} 个")


def stage_domain(ctx) -> str:
    import team_sso

    admin = str(ctx.param("admin", "") or "").strip().lower()
    domain = clean_domain(ctx.param("domain", "") or admin)
    if not domain or "." not in domain:
        raise RuntimeError("给队伍域名")
    name = admin_name(ctx, domain)
    ensure_team(ctx, domain, name)
    problem = team_sso.publish_auth(ctx, domain)
    url = f"https://auth.{domain}/"
    if problem:
        return f"{domain}：auth 解析没配上 —— {problem}（要人处理，别的段照常能跑）"
    return f"{domain}：auth 解析已通过接口确认（{url}）；TXT 验证在 SSO 段里做（要页面给的值）"


def stage_link(ctx) -> str:
    """用邮箱里的 magic link 登录：从取信接口拿最新一封 Claude 邮件里的链接，写 magic_link.txt，
    在母号的浏览器里打开（login_open_link）。

    这条路不需要点 claude.ai 的「Continue with email」，所以不会被 hCaptcha / 浮层挡住——
    适合先由人用自己的浏览器发一封登录邮件，再把链接交给自动化打开。
    """
    import mailbox
    from identity_store import identity_dir

    admin_email = str(ctx.param("admin", "") or "").strip().lower()
    if "@" not in admin_email:
        raise RuntimeError("要先填母号邮箱")
    domain = clean_domain(ctx.param("domain", "") or admin_email)
    name = ensure_admin_identity(ctx, admin_email, str(ctx.param("proxy", "") or ""))
    team = ensure_team(ctx, domain, name)
    try:
        latest_mail = mailbox.latest(admin_email)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"取信接口不通：{str(e)[:200]}") from e
    link = mailbox.magic_link(latest_mail) if latest_mail else None
    if link:
        ctx.log(f"邮箱里最新一封就是 magic link（{mailbox.mail_id(latest_mail)}），直接用它")
    else:
        before_id = mailbox.mail_id(latest_mail)
        ctx.log(f"等 {admin_email} 的新邮件（magic link）" + (f"，先读掉旧的 {before_id}" if before_id else ""))
        try:
            link = mailbox.wait_magic_link(admin_email, before_id, ctx.sleep, ctx.log, budget=int(ctx.param("wait", 600) or 600))
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"没等到 magic link：{str(e)[:200]}") from e
    path = identity_dir(name) / "magic_link.txt"
    path.write_text(link, "utf-8")
    ctx.log("拿到 magic link，写入 magic_link.txt，在母号浏览器里打开")
    task = ctx.run_script(name, "login_open_link", {"strict_org": False}, confirm_no_proxy=True)
    status = ctx.wait_task(name, task["task_id"], timeout=600)
    if str(status.get("state")) != "done":
        raise RuntimeError(f"magic link 登录没成：{status.get('message') or status.get('state')}")
    account = load_account(name)
    if account.get("team_org"):
        team["org"] = account["team_org"]
        save_team(domain, team)
    return f"{domain}：用 magic link 登录完成（{status.get('message')}）"


def stage_login(ctx) -> str:
    """只登录：走 claude_register 的接口路径（打码平台出 hCaptcha 码），不点界面上的按钮。

    界面上点「Continue with email」在有头/无头下都可能被 hCaptcha 的浮层挡住
    （2026-12-09 实测：click <cds-button> intercepts pointer events）；接口这条路是注册脚本一直在用的。
    """
    admin_email = str(ctx.param("admin", "") or "").strip().lower()
    if "@" not in admin_email:
        raise RuntimeError("要先填母号邮箱")
    domain = clean_domain(ctx.param("domain", "") or admin_email)
    name = ensure_admin_identity(ctx, admin_email, str(ctx.param("proxy", "") or ""))
    team = ensure_team(ctx, domain, name)
    ctx.log(f"登录段：{name}（接口 + 打码平台）")
    hc = bool(ctx.param("hc_nocaptcha", False))
    task = ctx.run_script(name, "claude_register", {"hc_nocaptcha": hc}, confirm_no_proxy=True)
    status = ctx.wait_task(name, task["task_id"], timeout=900)
    if str(status.get("state")) != "done":
        raise RuntimeError(f"登录没成：{status.get('message') or status.get('state')}")
    account = load_account(name)
    if account.get("team_org"):
        team["org"] = account["team_org"]
        save_team(domain, team)
    return f"{domain}：登录完成（{status.get('message')}）"


def stage_auto(ctx) -> str:
    """已付款的队：不建队、不订阅。按母号邮箱 →（没登录过就先登录）→ 配 SSO → 拉成员 → 上架。"""
    admin_email = str(ctx.param("admin", "") or "").strip().lower()
    if not admin_email or "@" not in admin_email:
        raise RuntimeError("要先填母号邮箱")
    domain = clean_domain(ctx.param("domain", "") or admin_email)
    proxy = str(ctx.param("proxy", "") or "").strip()
    name = ensure_admin_identity(ctx, admin_email, proxy)
    team = ensure_team(ctx, domain, name)
    team["admin"] = name
    team["status"] = "subscribed"          # 已经付过款，不再走订阅
    team["seats"] = {"premium": int(ctx.param("seats", 3) or 3), "standard": int(ctx.param("seats_standard", 0) or 0)}
    save_team(domain, team)
    ctx.log(f"已付款的队：{domain}，母号 {name}，席位 {'+'.join(str(v) for v in team['seats'].values())}，"
            f"成员 {len(parse_emails(ctx.param('member_emails', '')))} 个")
    if not has_session(name):
        ctx.log("母号还没登录过（没有 sessionKey）：走接口登录（打码平台出码）")
        stage_login(ctx)
        account = load_account(name)
        if account.get("team_org"):
            team["org"] = account["team_org"]
            save_team(domain, team)
    else:
        ctx.log("母号已经有登录态，跳过登录")
    if not (team.get("sso") or {}).get("ok"):
        stage_sso(ctx)
        team = ensure_team(ctx, domain, name)
    else:
        ctx.log("记录里 SSO 已经配好，跳过 SSO 段")
    if not team.get("org"):
        org = ""
        try:
            org = claude_direct.org_of(name) or ""
        except Exception:  # noqa: BLE001
            org = ""
        if org:
            team["org"] = org
            save_team(domain, team)
        else:
            raise RuntimeError("拿不到团队组织 ID（母号登录态或账号配置里没有）；先跑一次 SSO 段再来")
    stage_members(ctx)
    import team_members_join

    targets = team_members_join.onboard_targets(ctx)
    if targets:
        stage_onboard(ctx)
    return f"{domain}：已付款流程完成（SSO + 成员 + {'上架' if targets else '没勾上架'}）"


def stage_admin(ctx) -> str:
    admin = str(ctx.param("admin", "") or "").strip().lower()
    domain = clean_domain(ctx.param("domain", "") or admin)
    name = admin_name(ctx, domain)
    start = max(1, int(ctx.param("start", 1) or 1))
    stop = max(0, int(ctx.param("stop", 0) or 0))
    proxy = str(ctx.param("proxy", "") or "").strip()
    ctx.log(f"母号段：{name}，第 {start} ~ {stop or '最后'} 步"
            + ("（浏览器要已经开着、停在对应页面）" if start > 5 else ""))
    result = _flow().rerun_admin(ctx, name, proxy, start, stop)
    domain = domain or clean_domain(name)
    team = ensure_team(ctx, domain, name)
    account = load_account(name)
    if account.get("team_org"):
        team["org"] = account["team_org"]
    if account.get("team_invite_link"):
        team["invite_link"] = account["team_invite_link"]
        team["invite_expires"] = account.get("team_invite_expires")
    team["admin"] = name
    team["seats"] = {"premium": int(ctx.param("seats", 3) or 3), "standard": int(ctx.param("seats_standard", 0) or 0)}
    if stop >= 11 or account.get("team_invite_link"):
        team["status"] = "subscribed"
    save_team(domain, team)
    return f"{result}；队伍记录已更新（org={team.get('org') or '—'}，邀请链接{'有' if team.get('invite_link') else '没有'}）"


def stage_sso(ctx) -> str:
    import team_sso

    admin = str(ctx.param("admin", "") or "").strip().lower()
    domain = clean_domain(ctx.param("domain", "") or admin)
    name = admin_name(ctx, domain)
    phase = str(ctx.param("phase", "all") or "all")
    team = ensure_team(ctx, domain, name)
    ctx.log(f"SSO 段：{domain}，phase={phase}（在 {name} 的浏览器里做）")
    task = ctx.run_script(name, "team_sso", {"phase": phase, "jit": True, "dns_wait": 600,
                                             "idp_password": str(ctx.param("idp_password", "") or "")}, confirm_no_proxy=True)
    status = ctx.wait_task(name, task["task_id"], timeout=2400)
    if str(status.get("state")) != "done":
        raise RuntimeError(f"SSO 没做成：{status.get('message') or status.get('state')}")
    team["sso"] = {"ok": True, "at": time.strftime("%Y-%m-%d %H:%M:%S"), "phase": phase}
    save_team(domain, team)
    if not team.get("org"):
        org = claude_direct.org_of(name) or ""
        if org:
            team["org"] = org
            save_team(domain, team)
    return f"{domain}：SSO 段完成（{status.get('message')}）；记录里 sso.ok=true"


def stage_members(ctx) -> str:
    admin = str(ctx.param("admin", "") or "").strip().lower()
    domain = clean_domain(ctx.param("domain", "") or admin)
    name = admin_name(ctx, domain)
    team = ensure_team(ctx, domain, name)
    if not has_session(name):
        ctx.log("母号在本地还没登录：先走接口登录（打码平台出码），再拉成员")
        stage_login(ctx)
    if ctx.param("assume_sso", False):
        if not (team.get("sso") or {}).get("ok"):
            team["sso"] = {"ok": True, "source": "manual", "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        if team.get("status") not in {"subscribed", "done"}:
            team["status"] = "subscribed"
        save_team(domain, team)
        ctx.log("按「SSO 已自己配好」处理：不再检查记录，直接拉成员")
    emails = parse_emails(ctx.param("member_emails", ""))
    if not emails:
        raise RuntimeError("拉成员段要给成员邮箱列表")
    admin_email = str((next((i for i in list_identities() if i["name"] == name), {}) or {}).get("email") or name).lower()
    import team_members_join

    names = _flow().prepare_list_members(ctx, emails, admin_email)
    if not names:
        raise RuntimeError("列表里没有可用成员（都在跳过/锁定里）")
    seats = team_members_join.seat_total(team)
    want = int(ctx.param("count", 0) or 0) or seats or len(names)
    want = max(1, min(want, len(names)))
    team["members"] = names[:want]
    team["spare_members"] = names[want:]
    team["member_source"] = "list"
    team.setdefault("member_status", {})
    save_team(domain, team)
    ctx.log(f"成员段：列表 {len(names)} 个，这次让 {want} 个进队，备用 {len(team['spare_members'])} 个")
    join_mode = str(ctx.param("join_mode", "sso") or "sso")
    sso = join_mode == "sso"
    if sso and not (team.get("sso") or {}).get("ok"):
        raise RuntimeError("这一队记录里没有 SSO（先跑 SSO 段，或把成员方式切到邀请链接）")
    if not sso and not team.get("invite_link"):
        raise RuntimeError("这一队没有邀请链接（先跑母号段的订阅之后那几步，或改用 SSO）")
    if not (team.get("member_proxies") or team.get("member_proxy_at")):
        try:
            import team_member_proxy

            team_member_proxy.prepare_team(team, ctx.log, hosts=0)
        except Exception as e:  # noqa: BLE001 - 没有子域名接口也照样能登录
            ctx.log(f"成员的本地代理没写好（不影响进队）：{str(e)[:160]}")
    targets = team_members_join.onboard_targets(ctx)
    if targets:
        team_members_join.check_platforms(targets, ctx)
    out = _flow().RunLog(ctx, f"members_{domain}")
    summary = team_members_join.join_members(
        ctx, out, team, want, save=lambda: save_team(domain, team),
        more=lambda n: _flow().add_members(ctx, out, domain, team, n),
        proxy_tpl=str(ctx.param("proxy", "") or "").strip(),
        clear=True, parallel=True, onboard=targets, sso=sso,
    )
    save_team(domain, team)
    return f"{domain}：{summary}；完整日志 {out.path}"


def stage_onboard(ctx) -> str:
    admin = str(ctx.param("admin", "") or "").strip().lower()
    domain = clean_domain(ctx.param("domain", "") or admin)
    name = admin_name(ctx, domain)
    team = ensure_team(ctx, domain, name)
    import team_members_join

    targets = team_members_join.onboard_targets(ctx)
    if not targets:
        raise RuntimeError("上架段要至少勾一个平台")
    team_members_join.check_platforms(targets, ctx)
    emails = parse_emails(ctx.param("member_emails", ""))
    wanted = set(emails)
    status = team.get("member_status") or {}
    people = [m for m in team.get("members") or []
              if (not wanted or str((next((i for i in list_identities() if i["name"] == m), {}) or {}).get("email") or m).lower() in wanted)
              and (status.get(m) or {}).get("state") == "joined"]
    if not people:
        raise RuntimeError("没有已进队的成员可上架（先拉成员）")
    import team_member_proxy

    try:
        team_member_proxy.prepare_team(team, ctx.log, hosts=len(people) * team_members_join.host_slots(targets))
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"上架用的子域名没拿到：{str(e)[:200]}") from e
    save_team(domain, team)
    done = []
    for member in people:
        for section, label in targets:
            ctx.log(f"上架 {member} → {label}")
            task = ctx.run_script(member, "team_onboard", {
                "platform": section, "org": team.get("org") or "",
                "suphive_pool": str(ctx.param("suphive_pool", "") or ""),
                "click_first": True,
            }, confirm_no_proxy=True)
            result = ctx.wait_task(member, task["task_id"], timeout=900)
            if str(result.get("state")) == "done":
                status.setdefault(member, {})["onboarded"] = True
                done.append(f"{member}@{label}")
            else:
                ctx.log(f"{member} → {label} 没成：{result.get('message')}")
            save_team(domain, team)
    return f"{domain}：上架完成 {len(done)} 个" + (f"：{'、'.join(done)}" if done else "（没有成功的）")


def run(ctx):
    stage = str(ctx.param("stage", "inspect") or "inspect")
    if stage == "auto":
        return stage_auto(ctx)
    if stage == "login":
        return stage_login(ctx)
    if stage == "link":
        return stage_link(ctx)
    if stage == "inspect":
        return stage_inspect(ctx)
    if stage == "domain":
        return stage_domain(ctx)
    if stage == "admin":
        return stage_admin(ctx)
    if stage == "sso":
        return stage_sso(ctx)
    if stage == "members":
        return stage_members(ctx)
    if stage == "onboard":
        return stage_onboard(ctx)
    raise ValueError(f"不认识的一段：{stage}")
