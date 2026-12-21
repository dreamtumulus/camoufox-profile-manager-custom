"""分队执行：同一个 team，每一段单独跑，从任意一段接着来。

为什么要有它：开 team 是一条长链（登录 → 建队 → 订阅 → 配 SSO → 拉成员 → 上架 → 轮换），
实际用的时候经常是「母号已经注册好/已经订阅过，只想配 SSO 或只拉成员」。这个脚本把每一段拆开，
每段只读它需要的东西、只写它做完的结果（config/domain_flow.json 里这一队的记录），互不依赖：

    inspect  只看这一队现在到哪了（不开浏览器、不改东西）
    domain   只配域名解析（auth.<域名> → IdP；TXT 验证在 sso 段里做，要页面上的值）
    admin    母号：只跑指定的第 N~M 步（默认 1~11：登录 → 建队 → 付款页 → 订阅）
    pay      母号建队 + 自动付款：查名下有没有团队 → 没有就建 Team、付款页填卡、订阅（真实扣款）
             → 存邀请链接、选职业、母号自己改成无席位 → 升级席位。已经有团队的不付款；付完款后面几步断了的接着做（不会重复扣款）。
             付款一律分两次（2026-12-09 用户定：「席位的支付要先开 2 个普通席位，再升级为两个高级席位。付款都是这个流程」）：
             付款页只订阅 2 个标准席位（OPEN_PLAN），订阅成功后在组织设置页把席位升级到这次填的目标数
             （team_seats_upgrade，按剩余天数补差价）。目标本来就是 2 个标准席位时不升级
    upgrade  只升级席位：母号在组织设置页把现在的标准席位全部换成高级席位（总数不变），按剩余天数补差价、真实扣款；
             已经全是高级席位的不付款。队伍记录里的席位跟着改（成员进队按它算）
    auto     全自动：登录（没登录才做）→ pay（没付款才付）→ 配 SSO → 拉成员 →（勾了平台就上架）
    sso      只配 SSO（phase=setup 只验证域名 + 设 SSO；all 全做；finish 只确认生效 + 开 JIT）
    members  拉成员（SSO 或邀请链接）：给了邮箱列表就按列表，没给就在队伍域名下自动生成「席位数 + 备用」个邮箱
             （生成一次就记在队伍记录的 member_list 里，以后接着做还是这一批）；SSO 进队前先在 authentik 上把成员账号建好
    add_members  增加成员：把名单补到 8 个（母号 + 8 个成员 = 原程序一个域名 9 个身份）。生成邮箱、建 SSO 用户、建身份，
             放进备用；不登录、不占席位。成员进队 / 团队轮换换席位时从备用里拿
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
from identity_store import create_identity, list_identities, load_account, save_account

TITLE = "分队执行（状态 / 域名 / 母号付款 / SSO / 拉成员 / 上架，各自独立）"
GLOBAL = True
INSTANCE_PARAM = "domain"
PARAMS = [
    {"name": "stage", "group": "做哪一段", "type": "select", "default": "inspect",
     "options": [["auto", "全自动：登录（没登录才做）→ 建队付款（没付款才付，真实扣款）→ 配 SSO → 拉成员 →（勾了平台就上架）"],
                 ["pay", "母号建队 + 自动付款（真实扣款；已经有团队的不付）"],
                 ["upgrade", "只升级席位：标准席位全部升成高级席位（真实扣款，补差价）"],
                 ["login", "只登录（走接口 + 打码，不开界面点按钮）"],
                 ["link", "用邮箱里的 magic link 登录（先自己发一封，或等邮件）"],
                 ["inspect", "只看状态"], ["domain", "只配域名解析（auth）"],
                 ["admin", "母号：登录/建队/订阅（按步骤区间）"], ["sso", "只配 SSO"],
                 ["members", "只拉成员（按邮箱列表）"],
                 ["add_members", "增加成员：把名单补到 8 个（生成邮箱 + 建 SSO 用户 + 建身份，放进备用；不登录、不占席位）"],
                 ["import", "添加已有队伍：母号已经付好款、配好 SSO——只登记母号 / 子号 / 替补（建身份 + SSO 用户），不登录、不扣款"],
                 ["onboard", "只上架"]]},
    {"name": "admin", "group": "做哪一段", "type": "text", "default": "",
     "label": "母号邮箱（这一段用哪个号）", "required": True},
    {"name": "domain", "group": "做哪一段", "type": "text", "default": "",
     "label": "队伍域名（留空 = 母号邮箱的域名）"},
    {"name": "member_emails", "group": "成员", "type": "textarea", "rows": 8, "default": "",
     "label": "成员邮箱列表（一行一个；留空 = 在队伍域名下自动生成）"},
    {"name": "join_mode", "group": "成员", "type": "select", "default": "sso",
     "options": [["sso", "SSO 登录进队"], ["invite", "邀请链接"]],
     "hint": "SSO 要先有 SSO 段的结果（记录里 sso.ok），否则先跑 sso 段；邀请链接要有邀请链接"},
    {"name": "count", "group": "成员", "type": "int", "default": 0, "min": 0, "width": "half",
     "label": "这次让几个成员进队（0 = 席位数为准）"},
    {"name": "spare", "group": "成员", "type": "int", "default": 1, "min": 0, "max": 10, "width": "half",
     "label": "自动生成成员时多备几个", "hint": "没给成员邮箱列表时用：生成 席位数 + 这个数 个邮箱，前面的进不去就换备用的"},
    {"name": "pool", "group": "成员", "type": "int", "default": 8, "min": 0, "max": 8, "width": "half",
     "label": "自动生成成员时一共备到几个（0 = 只按 席位数 + 多备的）",
     "hint": "默认 8：一个域名 9 个身份 = 母号 + 8 个成员，一次建齐（SSO 用户也一次建好），换席位时直接从备用里拿"},
    {"name": "add", "group": "成员", "type": "int", "default": 0, "min": 0, "max": 8, "width": "half",
     "label": "增加成员：加几个（0 = 补到 8 个）", "hint": "只有「增加成员」这一段用；给了成员邮箱列表就加列表里的"},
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
    {"name": "tmdapi", "group": "上架", "type": "bool", "default": False},
    {"name": "dry_run", "group": "其它", "type": "bool", "default": False,
     "label": "只看（付款段只查母号名下有没有团队、卡和账单地址齐不齐，不建队不扣款；拉成员/上架段不开浏览器、不踢人）"},
    {"name": "proxy", "group": "母号", "type": "text", "default": "", "hidden": True},
    # 勾了 = proxy 是用户指定的那一条（开队页从代理库里选的）：母号身份已经有了也换成它；不勾 = 只在新建身份时写进去
    {"name": "proxy_force", "group": "母号", "type": "bool", "default": False, "hidden": True},
    {"name": "member_proxy", "group": "成员", "type": "text", "default": "", "hidden": True},
    {"name": "wait", "group": "登录", "type": "int", "default": 600, "min": 60, "hidden": True,
     "label": "等 magic link 最多多少秒"},
    {"name": "pay_again", "group": "母号", "type": "bool", "default": False,
     "label": "记录里写着付过款、但号上查不到团队时也照样付款",
     "hint": "默认不勾：记录 / 扣款总账说付过款而号上没有团队组织（订阅被取消、退款，或者登录的不是同一个号）时停下不付，免得重复扣款"},
    {"name": "assume_sso", "group": "成员", "type": "bool", "default": False,
     "label": "SSO 我自己配好了（不再检查记录里的 sso.ok，直接拉成员）"},
    {"name": "hc_nocaptcha", "group": "登录", "type": "bool", "default": False,
     "label": "hCaptcha 走打码平台（不勾 = 浏览器里自己出码，项目默认）"},
    {"name": "spare_emails", "group": "成员", "type": "textarea", "default": "",
     "label": "替补邮箱（只有「添加已有队伍」用；一行一个，不占席位，换席位时从这里拿）"},
    {"name": "idp_password", "group": "成员", "type": "text", "default": "", "remember": True,
     "label": "IdP 默认密码（这一队所有成员通用）", "hint": "authentik 上每个成员账号都用这个密码；留空 = 用 secrets.ini 的 [authentik] default_password"},

]

PLATFORM_LABELS = {"ccmax_s1": "ccmax S1", "suphive": "suphive", "ccgateways": "ccgateways", "distill5": "D5", "tmdapi": "tmdapi"}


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
        if proxy and ctx.param("proxy_force", False):
            use_proxy(ctx, item["name"], proxy)
        return item["name"]
    ctx.log(f"没有母号身份 {email}，按这个邮箱新建一个")
    proxy = proxy or None
    create_identity(email, proxy)
    item = next((i for i in list_identities() if email in (i["name"].lower(), str(i.get("email") or "").lower())), None)
    if item is None:
        raise RuntimeError(f"新建母号身份 {email} 之后找不到它")
    return item["name"]


JUST_LOGGED = {}       # 身份名 → 刚登录成功的时间。浏览器要过一会儿才把 cookie 写进磁盘上的库，
LOGIN_GRACE = 600      # 这段时间内（秒）不去读库，直接认它登录着


def use_proxy(ctx, name: str, proxy: str) -> None:
    """用户指定了代理（开队页从代理库里选的那一条）：已经有的母号身份也换成它。浏览器正开着的不动它——
    开着的浏览器用的还是旧代理，换了记录反而对不上；说一声，关掉浏览器后再跑才会换"""
    from identity_store import is_running, load_meta, normalize_proxy, set_proxy

    want = normalize_proxy(proxy)
    try:
        now = normalize_proxy(load_meta(name).get("proxy"))
    except Exception:  # noqa: BLE001 - 旧记录里的代理格式读不懂：当成不一样，换掉
        now = None
    if not want or want == now:
        return
    if is_running(name):
        ctx.log(f"母号 {name} 的浏览器正开着，这次还用它原来的代理；要换成指定的代理，先关掉它的浏览器再跑")
        return
    set_proxy(name, want)
    ctx.log(f"母号 {name} 的代理换成了指定的那一条（{proxy_label(want)}）")


def proxy_label(proxy: str) -> str:
    """日志里怎么写一条代理：只写协议和主机端口，账号密码不进日志"""
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(proxy)
        return f"{parts.scheme}://{parts.hostname}:{parts.port}"
    except ValueError:
        return "格式读不懂"


def taken_over(name: str, since: float) -> bool:
    """since 之后用户有没有对这个身份点过「人工介入」（panel.takeover 写的 takeover.json）"""
    import json

    from identity_store import identity_dir

    try:
        return float(json.loads((identity_dir(name) / "takeover.json").read_text("utf-8")).get("at") or 0) >= since
    except (OSError, ValueError, TypeError):
        return False


def has_session(name: str) -> bool:
    """浏览器里有没有 claude.ai 的登录态（sessionKey）。
    2026-12-09 第一次真跑：注册刚成功、紧接着读 cookies.sqlite 还读不到 sessionKey（Firefox 还没落盘），
    被当成没登录又完整登录了一遍（多花两个打码、一封登录邮件、一分多钟）。所以刚登录成功的身份先认它登录着。"""
    if time.time() - JUST_LOGGED.get(name, 0) < LOGIN_GRACE:
        return True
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


# 成员邮箱放在队伍域名的一个随机子域名下（用户 2026-12-09：「admin@yangday.lol 作为母号的情况下，子号用
# amelia@ib.yangday.lol 这样的格式」「子号，建立随机子域名来进行邮箱生成」）。一队一个子域名，记在 team["member_subdomain"]；
# 本地部分只用名字。config/secrets.ini 的 [members] email_subdomain = off 可以退回「和母号同一个域名」。
SUB_TAKEN = {"mx", "ns", "ww", "cf", "ip", "id", "my", "no", "ok", "tv", "vp", "db", "fs", "qa"}     # 像系统用途的两个字母，不拿来当成员子域名
SUB_LETTERS = "abcdefghijklmnopqrstuvwxyz"


def member_subdomain_on(ctx=None, team=None) -> bool:
    """这一队的成员邮箱放不放在子域名下。[members] email_subdomain：
      auto（默认）—— 邀请链接进队的放子域名下；SSO 进队的放队伍域名下。平台的 SSO 只认验证过的那个域名：
                     2026-12-09 真跑，pv.yangday.lol 下的邮箱在登录页只有 google / magic_link，没有 SSO，进不了队
      on  —— 都放子域名下（子域名也在平台验证过才行）；off —— 都放队伍域名下"""
    import secrets_store

    mode = secrets_store.get("members", "email_subdomain", "auto").strip().lower()
    if mode in ("off", "0", "no", "false"):
        return False
    if mode in ("on", "1", "yes", "true", "always"):
        return True
    join = str((ctx.param("join_mode", "") if ctx is not None else "") or (team or {}).get("join_mode") or "sso")
    return join != "sso"


def under(email: str, domain: str) -> bool:
    """这个邮箱是不是在队伍域名或它的子域名下"""
    host = clean_domain(email)
    return host == domain or host.endswith("." + domain)


def member_domain(ctx, domain: str, team: dict) -> str:
    """这一队成员邮箱用的域名：ib.<队伍域名>（子域名第一次用时随机定下来、把它的收信记录加上）。关掉就是队伍域名本身"""
    if not member_subdomain_on(ctx, team):
        return domain
    sub = str(team.get("member_subdomain") or "").strip().lower()
    if not sub:
        import random

        sub = next(s for s in iter(lambda: "".join(random.choice(SUB_LETTERS) for _ in range(2)), None) if s not in SUB_TAKEN)
        team["member_subdomain"] = sub
        save_team(domain, team)
        ctx.log(f"成员邮箱用的子域名：{sub}.{domain}（随机定的，这一队以后都用它）")
    host = f"{sub}.{domain}"
    if not team.get("member_subdomain_mail"):
        try:
            import mail_routing

            said = fresh(mail_routing).ensure_subdomain(host, ctx.log)
            team["member_subdomain_mail"] = time.strftime("%Y-%m-%d %H:%M:%S")
            save_team(domain, team)
            if said:
                ctx.log(f"收信：{said}")
        except Exception as e:  # noqa: BLE001 - SSO 成员登录不靠收信，配不上只说明
            ctx.log(f"注意：{host} 的收信没配上（{str(e)[:160]}）：SSO 登录不受影响，这些邮箱暂时收不到信")
    return host


def member_names(need: int, taken: set, host: str) -> list:
    """need 个不重复的成员邮箱，本地部分是名字（amelia），名字用完了才在后面加数字"""
    import random
    from naming import FIRST_NAMES

    names = list(dict.fromkeys(FIRST_NAMES))
    random.shuffle(names)
    out = []
    for round_no in range(0, 20):
        for first in names:
            if len(out) >= need:
                return out
            email = f"{first}{round_no or ''}@{host}"
            if email not in taken:
                taken.add(email)
                out.append(email)
    return out


def member_emails_for(ctx, domain: str, team: dict) -> list:
    """这一队的成员邮箱。先看这次给的列表；没给就用记录里上次定下的那一批；都没有就在队伍域名下生成
    「席位数 + 备用」个（SSO + JIT 的队伍，成员是这个域名下的新邮箱：IdP 上建个账号、登录一次就进队，不用事先注册）。
    定下来的列表记在 team["member_list"]，中断后接着做用的还是同一批邮箱。"""
    given = parse_emails(ctx.param("member_emails", ""))
    if given:
        if given != team.get("member_list"):
            team["member_list"] = given
            save_team(domain, team)
        return given
    saved = [e for e in team.get("member_list") or [] if isinstance(e, str) and "@" in e]
    want_sub = member_subdomain_on(ctx, team)
    if saved and team.get("member_list_source") == "auto" \
            and all((clean_domain(e) == domain) == want_sub for e in saved) \
            and not any((s or {}).get("state") == "joined" for s in (team.get("member_status") or {}).values()):
        # 自动生成的名单和现在的规则对不上（该在子域名下的在队伍域名下，或者反过来）、还一个都没进队：重新生成。
        # 旧的那几个身份和 SSO 用户留着不删
        ctx.log(f"这一队自动生成的成员邮箱和现在的规则对不上（现在要放在{'子域名' if want_sub else '队伍域名 ' + domain}下，还没有人进队）："
                f"重新生成；旧的 {len(saved)} 个不再用：{'、'.join(saved)}")
        team["member_list_old"] = saved
        team["member_list"], team["members"], team["spare_members"] = [], [], []
        save_team(domain, team)
        saved = []
    if saved:
        return saved
    by_name = {i["name"]: str(i.get("email") or i["name"]).lower() for i in list_identities()}
    known = [by_name.get(m, m) for m in [*(team.get("members") or []), *(team.get("spare_members") or [])]]
    known = [e for e in known if "@" in e]
    if known:
        team["member_list"] = known
        save_team(domain, team)
        return known
    import team_members_join

    seats = team_members_join.seat_total(team)
    need = max(1, seats) + max(0, min(10, int(ctx.param("spare", 1) or 0)))
    # 一次把这一队的成员建齐（2026-12-09 用户：「每次换了席位等于要创建新的SSO用户，应该按照原有的程序，把8个席位全部先拉进去」）：
    # 原程序一个域名最多 9 个身份 = 母号 + 8 个成员。席位之外的都是备用，换席位时直接拿
    need = max(need, max(0, min(MEMBER_POOL, int(ctx.param("pool", MEMBER_POOL) or 0))))
    taken = set(by_name.values()) | {str(ctx.param("admin", "") or "").strip().lower()}
    host = member_domain(ctx, domain, team)
    made = member_names(need, taken, host)
    if len(made) < need:
        raise RuntimeError(f"在 {host} 下没凑够 {need} 个不重复的成员邮箱")
    team["member_list"] = made
    team["member_list_source"] = "auto"
    save_team(domain, team)
    ctx.log(f"没给成员邮箱：在 {host} 下生成了 {len(made)} 个（席位 {seats} + 备用 {need - seats}）：{'、'.join(made)}")
    return made


MEMBER_POOL = 8     # 一队名单上最多这么多个成员：原程序一个域名最多 9 个身份（domain_fill.DOMAIN_MAX）= 母号 + 8 个成员


def listed_members(team: dict) -> list:
    """这一队名单上所有的成员邮箱：进过队的、在队的、备用的都算（重新生成时换下来的那批 member_list_old 不算）"""
    by_name = {i["name"]: str(i.get("email") or i["name"]).lower() for i in list_identities()}
    out = [e for e in team.get("member_list") or [] if isinstance(e, str) and "@" in e]
    for member in [*(team.get("members") or []), *(team.get("spare_members") or [])]:
        email = by_name.get(member, member)
        if "@" in email and email not in out:
            out.append(email)
    return out


def stage_add_members(ctx) -> str:
    """增加成员（2026-12-09 用户：「先加一个增加team 成员」）：把这一队的名单补到 MEMBER_POOL 个（参数 add 给了就加那么多，
    给了邮箱列表就加列表里的）——生成邮箱、SSO 的队伍在 authentik 上建好账号、建好浏览器身份，放进备用。
    不开浏览器、不登录、不占席位：之后「成员进队」和团队轮换换人时直接从备用里拿，不用每换一个现建一个 SSO 用户。"""
    admin = str(ctx.param("admin", "") or "").strip().lower()
    domain = clean_domain(ctx.param("domain", "") or admin)
    name = admin_name(ctx, domain)
    team = ensure_team(ctx, domain, name)
    admin_email = admin_email_of(name)
    listed = listed_members(team)
    spare_now = len(team.get("spare_members") or [])
    room = MEMBER_POOL - len(listed)
    given = [e for e in parse_emails(ctx.param("member_emails", "")) if e not in listed and e not in (admin_email, admin)]
    try:
        add = max(0, int(ctx.param("add", 0) or 0))
    except (TypeError, ValueError):
        add = 0
    want = len(given) if given else (add or room)
    if room <= 0 or want <= 0:
        return (f"{domain}：名单上已经有 {len(listed)} 个成员（一个域名最多 {MEMBER_POOL} 个，母号另算），没有再加；"
                f"备用还有 {spare_now} 个")
    count = min(want, room)
    if count < want:
        ctx.log(f"要加 {want} 个，但名单上已经有 {len(listed)} 个、一个域名最多 {MEMBER_POOL} 个：只加 {count} 个")
    sso = str(team.get("join_mode") or ctx.param("join_mode", "sso") or "sso") == "sso"
    if given:
        new = given[:count]
    else:
        host = member_domain(ctx, domain, team)
        taken = ({str(i.get("email") or i["name"]).lower() for i in list_identities()} | set(listed) | {admin, admin_email}
                 | {e for e in team.get("member_list_old") or [] if isinstance(e, str)})
        new = member_names(count, taken, host)
        if len(new) < count:
            raise RuntimeError(f"在 {host} 下没凑够 {count} 个不重复的成员邮箱")
    if ctx.param("dry_run", False):
        return f"{domain}：只看——会加 {len(new)} 个成员：{'、'.join(new)}（名单 {len(listed)} → {len(listed) + len(new)} 个）；什么都没建"
    ctx.log(f"增加成员：名单上现在 {len(listed)} 个，加 {len(new)} 个：{'、'.join(new)}")
    if sso:
        ensure_idp_users(ctx, domain, new)        # 一个都没建成会抛出来：名单不动
    names = _flow().prepare_list_members(ctx, new, admin_email)
    by_name = {i["name"]: str(i.get("email") or i["name"]).lower() for i in list_identities()}
    ready = [by_name.get(n, n) for n in names]
    # 写回之前重新读一遍这一队：建用户、建身份这几秒里，正在跑的上号任务可能改过它（谁进队了、谁被踢了），
    # 拿开头读的那一份整个写回去会把那些改动冲掉。只把新加的人并进去
    with _flow().record_lock():
        teams = teams_of(domain)
        if teams and teams[-1].get("admin") == team.get("admin"):
            team = teams[-1]
        listed = listed_members(team)
        members = list(team.get("members") or [])
        spare = list(team.get("spare_members") or [])
        spare += [n for n in names if n not in members and n not in spare]
        team["member_list"] = listed + [e for e in ready if e not in listed]
        team["spare_members"] = spare
        team["member_source"] = "list"
        if sso:
            team["idp_users"] = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "count": len(team["member_list"])}
        save_team(domain, team, teams or None)
    return (f"{domain}：加了 {len(names)} 个成员（{'、'.join(names)}）" + ("，SSO 用户已建好" if sso else "")
            + f"；名单上现在 {len(team['member_list'])} 个，备用 {len(spare)} 个（还没登录、不占席位，进队 / 换席位时从这里拿）")


def stage_import(ctx) -> str:
    """添加已有队伍（2026-12-10 用户：「用我已经付款好，建立好SSO 的账号来进行上号。我只需要输入 母号邮箱 子号邮箱
    替补邮箱。席位可以是很多个」）：不付款、不配 SSO、不登录，只把这一队登记下来——母号和成员的浏览器身份建好，
    成员在 authentik 上的账号建好（已有的重设成这次的密码），子号排进成员、替补放进备用。之后在上号页选台子开始上号：
    子号用 SSO 登录进队、上到台子，用满了从替补里换。
    成员数不按「一个域名 8 个」卡：那个数是自动生成邮箱时的上限，这里的邮箱是用户自己给的。"""
    admin_email = str(ctx.param("admin", "") or "").strip().lower()
    if not admin_email or "@" not in admin_email:
        raise RuntimeError("要先填母号邮箱")
    domain = clean_domain(ctx.param("domain", "") or admin_email)
    members = [e for e in parse_emails(ctx.param("member_emails", "")) if e != admin_email]
    spares = [e for e in parse_emails(ctx.param("spare_emails", "")) if e != admin_email and e not in members]
    if not members:
        raise RuntimeError("至少填一个子号邮箱（要占席位、上到台子的那些）")
    outside = [e for e in members + spares if not under(e, domain)]
    try:
        seats = max(0, int(ctx.param("seats", 0) or 0))
    except (TypeError, ValueError):
        seats = 0
    password = str(ctx.param("idp_password", "") or "")
    if ctx.param("dry_run", False):
        return (f"{domain}（只看）：会登记母号 {admin_email}，子号 {len(members)} 个、替补 {len(spares)} 个"
                + (f"；{len(outside)} 个邮箱不在 {domain} 下，SSO 大概不认" if outside else "") + "；什么都没建")
    name = ensure_admin_identity(ctx, admin_email, str(ctx.param("proxy", "") or "").strip())
    ctx.log(f"添加已有队伍：{domain}，母号 {name}，子号 {len(members)} 个、替补 {len(spares)} 个")
    if outside:
        ctx.log(f"注意：{len(outside)} 个邮箱不在队伍域名 {domain} 下（{'、'.join(outside[:3])}…），SSO 只认这个域名的邮箱")
    # SSO 用户：这个域名的 SSO 在这里的 authentik 上就建 / 重设密码；不在（用户在别处配的）就跳过，登录时照填邮箱 + 密码
    idp_ok = False
    try:
        ensure_idp_users(ctx, domain, members + spares)
        idp_ok = True
    except Exception as e:  # noqa: BLE001 - SSO 不归这里的 authentik 管也能登记
        ctx.log(f"authentik 上的成员账号没建成（{str(e)[:160]}）：照样登记；这一队的 SSO 不在这里的 authentik 上的话，"
                f"成员账号要你那边已经建好，登录时用上面填的密码")
    names = _flow().prepare_list_members(ctx, members + spares, admin_email)
    by_name = {i["name"]: str(i.get("email") or i["name"]).lower() for i in list_identities()}
    by_email = {email: n for n, email in by_name.items()}
    if password:
        # 团队轮换里成员登录不带这个参数，login_sso 会从成员自己的账号配置里读
        for n in names:
            try:
                save_account(n, {**load_account(n), "idp_password": password})
            except Exception as e:  # noqa: BLE001
                ctx.log(f"  {n} 的 SSO 密码没记下来：{str(e)[:100]}")
    with _flow().record_lock():
        teams = teams_of(domain)
        team = teams[-1] if teams and teams[-1].get("admin") == name else None
        fresh = team is None
        if fresh:
            team = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "admin": name, "members": [], "member_status": {},
                    "seats": {"premium": seats or len(members), "standard": 0}, "imported_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        elif seats:
            team["seats"] = {"premium": seats, "standard": 0}
        team["status"] = "subscribed"
        team["join_mode"] = "sso"
        if not (team.get("sso") or {}).get("ok"):
            team["sso"] = {**(team.get("sso") or {}), "ok": True, "source": "imported"}      # 用户说已经配好了
        if not team.get("org"):
            # 只认母号账号配置里记过的团队组织；没有就空着，上号开始时核对成员会从母号的成员管理页读到。
            # 不拿 cookie 里的 lastActiveOrg：母号最后看的可能是它的个人组织
            org = str(load_account(name).get("team_org") or "")
            if org:
                team["org"] = org
        status = team.setdefault("member_status", {})
        mine, spare = list(team.get("members") or []), list(team.get("spare_members") or [])
        gone = lambda n: (status.get(n) or {}).get("state") in tm_out_states()
        for email in members:
            n = by_email.get(email)
            if n and n in names and n not in mine:
                if n in spare:
                    spare.remove(n)
                mine.append(n)
        for email in spares:
            n = by_email.get(email)
            if n and n in names and n not in mine and n not in spare and not gone(n):
                spare.append(n)
        listed = [e for e in team.get("member_list") or [] if isinstance(e, str)]
        team["members"], team["spare_members"] = mine, spare
        team["member_list"] = listed + [e for e in members + spares if e not in listed]
        team["member_source"], team["member_list_source"] = "list", "given"
        if idp_ok:
            team["idp_users"] = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "count": len(team["member_list"])}
        save_team(domain, team, teams)
    logged = has_session(name)
    skipped = len(members) + len(spares) - len(names)
    return (f"{domain}：已登记——母号 {name}，子号 {len(mine)} 个、替补 {len(spare)} 个"
            + (f"；{skipped} 个邮箱没建成身份（见日志）" if skipped else "")
            + ("；SSO 用户已在 authentik 上备好" if idp_ok else "；SSO 用户没在这里的 authentik 上建（见日志）")
            + ("；母号在本地已经登录" if logged else "；母号在本地还没登录：开始上号时会自动登录（要能收到这个域名的登录邮件），"
                                                  "收不到就先点「打开浏览器」手动登录一次")
            + "。接下来到上号页选台子开始上号")


def tm_out_states() -> tuple:
    try:
        import team_members_join
        return tuple(team_members_join.OUT_STATES)
    except Exception:  # noqa: BLE001
        return ("kicked", "left")


def ensure_idp_users(ctx, domain: str, emails: list) -> None:
    """SSO 进队前，在 authentik 上把这些成员的账号建好（已有的只是重设成默认密码、放进这个域名的组）。
    登录页填的是「邮箱 + 默认密码」，账号不存在就登不进去；以前流程里没有哪一步建它。"""
    import authentik

    password = str(ctx.param("idp_password", "") or "") or authentik.cfg("default_password")
    outside = [e for e in emails if not under(e, domain)]
    if outside:
        ctx.log(f"注意：{len(outside)} 个成员邮箱不在队伍域名 {domain} 下（{'、'.join(outside[:3])}…），"
                f"SSO 只认这个域名的邮箱，这几个大概进不去")
    made, kept, failed = 0, 0, []
    for email in emails:
        try:
            user = authentik.ensure_user(domain, email, password)
        except Exception as e:  # noqa: BLE001 - 一个建不出来不挡别的，最后一起报
            failed.append(f"{email}（{str(e)[:120]}）")
            continue
        made, kept = made + bool(user.get("created")), kept + (not user.get("created"))
    ctx.log(f"authentik 成员账号：新建 {made} 个，已有 {kept} 个" + (f"，没建成 {len(failed)} 个" if failed else ""))
    if failed and len(failed) == len(emails):
        raise RuntimeError(f"authentik 上一个成员账号都没建成：{failed[0]}")
    for line in failed:
        ctx.log(f"  没建成：{line}")


def admin_email_of(name: str) -> str:
    return str((next((i for i in list_identities() if i["name"] == name), {}) or {}).get("email") or name).lower()


def prepare_sso_users(ctx, domain: str, team: dict, name: str) -> int:
    """SSO 配好之后马上把这一队的 SSO 用户备好：成员邮箱定下来（没给就在队伍域名下自动生成「席位 + 备用」个），
    在 authentik 上逐个建账号、设成默认密码（参数 idp_password，没给用 [authentik] default_password）。
    用户 2026-12-09：「SSO 配置的时候，自动生成用户，生成邮箱，并且可以设置默认密码，才可以配置 SSO 用户」。
    成员进队那一段登录用的就是这一批邮箱 + 这个密码。返回建好的用户数"""
    emails = [e for e in member_emails_for(ctx, domain, team) if e != admin_email_of(name)]
    ensure_idp_users(ctx, domain, emails)
    team["idp_users"] = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "count": len(emails)}
    save_team(domain, team)
    return len(emails)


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


def fresh(module):
    """引擎进程里 import 过的模块会一直留着：文件换过（装了新版 / 热修）就重新加载，不然跑的还是旧代码。
    第一次见到（没有记过修改时间）也重载一次——分不清它是不是旧文件加载的"""
    import importlib
    from pathlib import Path

    try:
        stamp = Path(module.__file__).stat().st_mtime
    except (OSError, AttributeError, TypeError):
        return module
    if getattr(module, "_file_stamp", None) != stamp:
        module = importlib.reload(module)
        module._file_stamp = stamp
    return module


def ensure_mail(ctx, email: str) -> None:
    """登录 / 注册之前：母号邮箱的域名要收得到信。域名在 Cloudflare 上时用 token 自动把收信配好
    （兜底规则 → 收信 worker）；配不了就在这里停，不去发登录邮件。
    12-09 yangday.lat / yangday.lol：兜底规则是默认的「丢弃」；改好之后还是收不到，因为母号邮箱 info@ 自己有一条
    转发到 Gmail 的地址规则（排在兜底规则前面）。两种情况 mail_routing 都会查。"""
    import mail_routing

    mail_routing = fresh(mail_routing)
    try:
        text = mail_routing.ensure(email.strip().lower(), ctx.log)
    except mail_routing.MailRoutingError as e:
        raise RuntimeError(f"母号邮箱收不到信，没有去发登录邮件：{e}") from e
    if text:
        ctx.log(f"收信：{text}")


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
    # 浏览器里自己出码时 verify 那一步几乎必弹选图题（见 claude_register 的说明，12-09 母号两次都栽在这）。
    # 母号只有一个、登不上后面全做不了，所以配了打码平台的 token 就直接用它（每次登录 2 个码）；没配才让浏览器自己出
    import secrets_store

    hc = bool(ctx.param("hc_nocaptcha", False)) or bool(secrets_store.nocaptcha_token())
    ensure_mail(ctx, admin_email)
    ctx.log(f"登录段：{name}（走接口；hCaptcha {'交给打码平台' if hc else '由浏览器自己出码，没配打码平台的 token'}）")
    task = ctx.run_script(name, "claude_register", {"hc_nocaptcha": hc}, confirm_no_proxy=True)
    status = ctx.wait_task(name, task["task_id"], timeout=900)
    if str(status.get("state")) != "done":
        raise RuntimeError(f"登录没成：{status.get('message') or status.get('state')}")
    JUST_LOGGED[name] = time.time()
    account = load_account(name)
    if account.get("team_org"):
        team["org"] = account["team_org"]
    team.setdefault("registered_at", time.strftime("%Y-%m-%d %H:%M:%S"))   # 套件的进度里「注册母号」这一步看它
    save_team(domain, team)
    return f"{domain}：登录完成（{status.get('message')}）"


def relogin_admin(ctx, name: str) -> None:
    """母号在本地的登录掉了就重新登录（和登录段一样走接口 + 打码），登录着什么都不做。团队轮换启动时用：
    核对成员、踢人都在母号的浏览器里做，没登录的话第一步就过不去"""
    if has_session(name):
        return
    import secrets_store

    email = admin_email_of(name)
    hc = bool(secrets_store.nocaptcha_token())
    try:
        ensure_mail(ctx, email)
    except RuntimeError as e:
        raise RuntimeError(f"{e}。也可以在「浏览器配置」页打开 {name} 的浏览器，手动登录好（登录到团队那个组织），再点一次上号") from e
    ctx.log(f"母号 {name} 在本地没登录：先登录（走接口；hCaptcha {'交给打码平台' if hc else '由浏览器自己出码'}）")
    task = ctx.run_script(name, "claude_register", {"hc_nocaptcha": hc}, confirm_no_proxy=True)
    status = ctx.wait_task(name, task["task_id"], timeout=900)
    if str(status.get("state")) != "done":
        raise RuntimeError(f"母号登录没成：{status.get('message') or status.get('state')}。"
                           f"也可以在「浏览器配置」页打开 {name} 的浏览器，手动登录好（登录到团队那个组织），再点一次上号")
    JUST_LOGGED[name] = time.time()


def stage_auto(ctx) -> str:
    """全自动：按母号邮箱 →（没登录过就先登录）→ 建队付款（名下还没有团队才付）→ 配 SSO → 拉成员 → 上架。
    每一段做完都记在队伍记录里，哪一段断了再点一次从缺的那一段接着来。"""
    admin_email = str(ctx.param("admin", "") or "").strip().lower()
    if not admin_email or "@" not in admin_email:
        raise RuntimeError("要先填母号邮箱")
    domain = clean_domain(ctx.param("domain", "") or admin_email)
    proxy = str(ctx.param("proxy", "") or "").strip()
    name = ensure_admin_identity(ctx, admin_email, proxy)
    team = ensure_team(ctx, domain, name)
    team["admin"] = name
    save_team(domain, team)
    given = len(parse_emails(ctx.param("member_emails", "")))
    ctx.log(f"全自动：{domain}，母号 {name}，席位 {int(ctx.param('seats', 3) or 0)}+{int(ctx.param('seats_standard', 0) or 0)}，"
            f"成员 {f'按给的列表 {given} 个' if given else '没给列表，到拉成员那一段在这个域名下自动生成'}")
    # 登录、查名下有没有团队、没有就建队付款，都在付款段里（已经有团队的那里会跳过付款）
    ctx.log(stage_pay(ctx))
    team = ensure_team(ctx, domain, name)
    if ctx.param("dry_run", False):
        return f"{domain}：只查看，到付款段为止（SSO、成员、上架没有动）"
    if str(ctx.param("join_mode", "sso") or "sso") != "sso":
        ctx.log("成员走邀请链接：不配 SSO")
    elif not (team.get("sso") or {}).get("ok"):
        stage_sso(ctx)
        team = ensure_team(ctx, domain, name)
    else:
        ctx.log("记录里 SSO 已经配好，跳过 SSO 段")
    if not team.get("org"):
        raise RuntimeError("拿不到团队组织 ID（母号登录态或账号配置里没有）；先跑一次 SSO 段再来")
    stage_members(ctx)
    import team_members_join

    targets = team_members_join.onboard_targets(ctx)
    if targets:
        stage_onboard(ctx)
    return f"{domain}：全自动流程完成（付款 + SSO + 成员 + {'上架' if targets else '没勾上架'}）"


BILLING_FIELDS = (("name", "姓名"), ("country", "国家"), ("address_line1", "地址第一行"), ("city", "城市"),
                  ("state", "州"), ("postal_code", "邮编"))
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
PAID_STATES = {"subscribed", "done"}


OPEN_PLAN = {"premium": 0, "standard": 2}    # 付款页一律先开这么多（用户 2026-12-09 定），之后再升级到目标席位


def pay_plan(target: dict) -> tuple:
    """目标席位 → (付款页订阅的席位, 订阅后升级到的席位)。目标就是付款页开的那些时第二项是 None（不用升级）"""
    target = {"premium": int(target.get("premium") or 0), "standard": int(target.get("standard") or 0)}
    opening = dict(OPEN_PLAN)
    return opening, (None if target == opening else target)


def pay_budget(target: dict) -> int:
    """这一队付款用的那张卡一共要够付多少：订阅 2 个标准席位 + 升级补的差价都从同一张卡扣。当天升级时两笔加起来
    接近升级后的月费，所以按「开通的月费」和「目标的月费」里大的那个算（同 domain_fill 设了升级席位时的算法）"""
    flow = _flow()
    opening, _ = pay_plan(target)
    return max(flow.plan_price(opening), flow.plan_price(target))


def pay_text(target: dict) -> str:
    """这一队的付款说成一句话"""
    flow = _flow()
    opening, upgrade = pay_plan(target)
    if not upgrade:
        return f"订阅 {flow.seat_text(opening)}（${flow.plan_price(opening)}）"
    return (f"先订阅 {flow.seat_text(opening)}（${flow.plan_price(opening)}），再升级到 {flow.seat_text(upgrade)}"
            f"（补差价，两笔合计约 ${pay_budget(target)}）")


def payment_problems(plan: dict) -> list:
    """付款要的东西齐不齐：账单地址（secrets.ini 的 [team_billing]）、一张能付这笔钱的卡。返回缺什么（齐了是空列表）。
    plan 是目标席位：卡要够付「订阅 + 升级」两笔（pay_budget）。只读，不占卡。套件的设置页也照这个给提示"""
    import card_store
    import secrets_store

    flow = _flow()
    conf = secrets_store.sections("").get("team_billing") or {}
    problems = []
    missing = [label for key, label in BILLING_FIELDS if not conf.get(key)]
    if missing:
        problems.append(f"账单地址没填全（流程配置 →「母号付款」），缺：{'、'.join(missing)}")
    elif str(conf.get("country") or "").strip().upper() == "US" and not re.search(r"(?<!\d)\d{5}(?:-\d{4})?(?!\d)", conf["postal_code"]):
        problems.append(f"账单地址的邮编「{conf['postal_code']}」不是美国邮编（要 5 位数字，比如 90040）：流程配置 →「母号付款」里改")
    price = pay_budget(plan)
    if card_store.managed():
        if card_store.pick(price) is None:
            problems.append(f"卡库里没有能付 ${price} 的卡（{card_store.why_none(price)}）")
    elif not all(conf.get(key) for key in ("card_number", "card_exp", "card_cvc")):
        problems.append("卡库是空的（流程配置 →「母号付款」的卡库里加一张卡，一行「卡号｜MM/YY｜CVC」）")
    return problems


def pay_steps(upgrade: dict = None) -> list:
    """付款段在母号浏览器里做的步骤：入口检查 → 同意条款 → With my team → Team → 团队名 → 付款页填表
    → 订阅 → 存邀请链接 → 选职业 → 母号改成无席位 →（upgrade 给了目标数）升级席位。登录不在里面（stage_login 走接口）；
    后面这些就是开 team 车管理员的第 6 步往后，原样复用（domain_fill.ADMIN_STEPS / SUBSCRIBE_STEPS / UPGRADE_STEP）"""
    flow = _flow()
    entry = ("打开 claude.ai，查这个号名下有没有团队", "team_entry", {}, flow.OPEN_TIMEOUT)
    steps = [entry] + list(flow.ADMIN_STEPS[flow.LOGIN_STEPS:]) + list(flow.SUBSCRIBE_STEPS)
    if upgrade:
        title, script, _, timeout = flow.UPGRADE_STEP
        steps.append((title, script, {"premium": int(upgrade.get("premium") or 0),
                                      "standard": int(upgrade.get("standard") or 0)}, timeout))
    return steps


def stage_pay(ctx) -> str:
    """母号建队 + 自动付款。

    付款分两次：付款页订阅 OPEN_PLAN（2 个标准席位）→ 订阅之后升级到这次填的目标席位（见 pay_plan）。

    不重复扣款靠三道：① 先在母号浏览器里查名下组织，已经有团队组织的直接算付过；② 记录 / 扣款总账说付过款、
    号上却没有团队时停下（除非勾了 pay_again）；③ 订阅那一步成功的当下就把「已付款」写进队伍记录和总账，
    后面几步（邀请链接、选职业、改无席位、升级席位）断了再来时只接着做剩下的。升级那一步自己先读现在几个席位，
    已经是目标数就不付款（team_seats_upgrade）。"""
    import card_store
    import team_entry

    flow = _flow()
    admin_email = str(ctx.param("admin", "") or "").strip().lower()
    if "@" not in admin_email:
        raise RuntimeError("要先填母号邮箱")
    domain = clean_domain(ctx.param("domain", "") or admin_email)
    name = ensure_admin_identity(ctx, admin_email, str(ctx.param("proxy", "") or "").strip())
    team = ensure_team(ctx, domain, name)
    target = flow.seat_plan(ctx)               # 这次填的是最终的目标席位；加起来不到 2 个在这里就报出来
    plan, upgrade = pay_plan(target)           # 付款页订阅 plan（2 个标准席位），订阅之后升级到 upgrade（None = 不用升级）
    price = flow.plan_price(plan)
    dry_run = bool(ctx.param("dry_run", False))
    if not has_session(name):
        if dry_run:
            return f"{domain}（只查看）：母号 {name} 还没登录，真跑时会先登录，再查名下有没有团队"
        ctx.log("母号在本地还没登录：先登录")
        stage_login(ctx)
        team = ensure_team(ctx, domain, name)

    # 上次付过款、当时定了升级目标而还没升级成的：接着做时按当初的目标升级，不看这次填的（同 domain_fill.resume_team）
    earlier = team.get("pay") if isinstance(team.get("pay"), dict) else {}
    if earlier.get("paid") and team.get("status") in PAID_STATES:
        upgrade = dict(team["seats_upgrade_to"]) if isinstance(team.get("seats_upgrade_to"), dict) else None
    steps = pay_steps(upgrade)
    total = len(steps)
    bill_at = next(i for i, step in enumerate(steps, 1) if step[1] == "team_billing")
    pay_at = next(i for i, step in enumerate(steps, 1) if step[1] == "team_subscribe")
    out = flow.RunLog(ctx, f"pay_{domain}")
    # 付款段自己定的几个开关：母号不是「自动注册…」的老号、不换指纹；窗口留着给 SSO 段用；步骤里不带 SSO。
    # 付款页调席位读 seats / seats_standard（domain_fill.step_params）：这里换成付款页要开的那些
    pctx = flow._Params(flow._LogTo(ctx, out), rebuild_old=False, close=False, clear_data=False, join_mode="invite",
                        seats=plan["premium"], seats_standard=plan["standard"],
                        upgrade_premium=(upgrade or {}).get("premium", 0), upgrade_standard=(upgrade or {}).get("standard", 0))

    def fail(e, paid: bool) -> RuntimeError:
        return RuntimeError(f"{domain} 母号 {name} {e}；"
                            + ("已经付款，停在付款之后的步骤：再跑一次「母号付款」会从这一步接着做，不会重复扣款"
                               if paid else "没有扣款") + f"；完整日志 {out.path}")

    try:
        try:
            said = flow.run_step(pctx, out, name, 1, *steps[0], total)
        except flow.StepFailed as e:
            # 本地有登录态、claude.ai 却不认了（过期 / 被踢下线）：重新登录一次再查；只查看的不动
            if team_entry.LOGIN_MARK not in e.message or dry_run:
                raise
            out.log(f"母号 {name} 的登录态已经失效：重新登录一次再接着做")
            stage_login(ctx)
            team = ensure_team(ctx, domain, name)
            said = flow.run_step(pctx, out, name, 1, *steps[0], total)
    except flow.StepFailed as e:
        raise fail(e, False) from e

    if team_entry.TEAM_MARK in said:
        found = UUID_RE.search(said)
        org = found.group(0) if found else (team.get("org") or "")
        pay = team.get("pay") if isinstance(team.get("pay"), dict) else {}
        team.update(admin=name, org=org)
        resume_at = int(pay.get("stopped_at") or 0)
        if not (pay.get("paid") and resume_at):
            if team.get("status") not in PAID_STATES:
                team["status"] = "subscribed"
            save_team(domain, team)
            return f"{domain}：母号 {name} 名下已经有团队组织 {org}，不用付款"
        # 这一段上次付了款、后面几步没做完：直接打开断掉的那一屏接着做（同 domain_fill.resume_team 的做法）
        save_team(domain, team)
        index = min(max(resume_at, pay_at + 1), total)
        script = steps[index - 1][1]
        url = (f"https://claude.ai/create/team/invites?for={org}" if script == "team_invite"
               else "https://claude.ai/onboarding/role" if script == "onboarding_role"
               else "https://claude.ai/admin-settings/members")
        ctx.log(f"母号上次已经付款（${pay.get('amount', '?')}），付款之后的步骤没做完：从第 {index} 步「{steps[index - 1][0]}」接着做，不再付款")
        begin, card = index, None
        try:
            flow.run_step(pctx, out, name, index, "打开上次断掉的那一屏", "open_url", {"url": url}, flow.OPEN_TIMEOUT, total)
        except flow.StepFailed as e:
            raise fail(e, True) from e
    else:
        paid_before, _ = flow._paid_org(name)
        if (team.get("status") in PAID_STATES or paid_before) and not ctx.param("pay_again", False):
            raise RuntimeError(
                f"{domain}：{'扣款总账' if paid_before else '队伍记录'}里写着母号 {name} 付过款，但它名下现在没有团队组织"
                f"（订阅被取消或退款了，或者登录的不是同一个号）。为了不重复扣款先停下、没有付款；"
                f"确认要重新付款，就勾上「记录里写着付过款…也照样付款」再跑")
        problems = payment_problems(target)
        if problems:
            raise RuntimeError(f"{domain}：付款要的东西不齐，没有开始建队、没有扣款——{'；'.join(problems)}")
        if dry_run:
            return (f"{domain}（只查看）：母号 {name} 名下还没有团队；真跑会建 Team，{pay_text(target)}；"
                    f"账单地址和卡都齐了。这次没有动")
        begin = 2
        card, price = flow.pick_card(pctx, plan, pay_budget(target))
        ctx.log(f"母号 {name} 名下还没有团队：建 Team，{pay_text(target)}"
                + (f"，用卡 {card_store.describe(card)}" if card else "，用 [team_billing] 里的卡"))
        team.update(admin=name, seats=dict(plan))      # 记录里的席位跟着实际走：现在是付款页开的，升级成了再改成目标
        for key in ("pay", "seats_upgrade_to", "seats_opened", "seats_upgraded_at", "seats_upgrade_paid"):
            team.pop(key, None)
        if upgrade:
            team["seats_upgrade_to"] = dict(upgrade)
        save_team(domain, team)

    paying = {}

    def progress(n: int, said: str = "") -> None:
        if n == bill_at:
            m = re.search(r"末 4 位 (\d{4})", said or "")
            paying["last4"] = m.group(1) if m else (card_store.last4(card) if card else "")
        if n == pay_at:
            # 订阅成功 = 钱已经扣了：当下就记进总账和队伍记录（后面哪一步再出错，这一队也是「已付款」）
            m = re.search(r"paid ([\d.]+) USD", said or "")
            amount = float(m.group(1)) if m else float(price)
            found = UUID_RE.search(said or "")
            org = found.group(0) if found else ""
            card_store.record_payment({
                "last4": paying.get("last4") or (card_store.last4(card) if card else ""),
                "label": (card or {}).get("label") or "", "card_id": (card or {}).get("id") or "",
                "account": name, "domain": domain, "org": org, "seats": flow.seat_text(plan),
                "amount": amount, "status": "paid"})
            if card:
                try:
                    left = card_store.charge(card["id"], amount, f"{domain} {name}")
                    ctx.log(f"卡 {card_store.describe(card)} 记了一笔 ${amount:.2f}"
                            + (f"，余额还有 ${left['balance']:.2f}" if left.get("balance") is not None else ""))
                except Exception as err:  # noqa: BLE001 - 记账出错不影响流程
                    ctx.log(f"卡的余额没记上（{type(err).__name__}: {err}），到「卡库」里手动改一下")
                flow.release_card()
                team["card"] = {"id": card["id"], "last4": card_store.last4(card), "label": card.get("label") or ""}
            team.update(status="subscribed", org=org or team.get("org") or "",
                        pay={"paid": True, "at": time.strftime("%Y-%m-%d %H:%M:%S"), "amount": amount, "stopped_at": pay_at + 1})
            save_team(domain, team)
        elif n > pay_at and isinstance(team.get("pay"), dict):
            if steps[n - 1][1] == "team_seats_upgrade":
                # 升级席位做完了：补的差价记进总账、从订阅那张卡的余额里减掉；记录里的席位改成升级后的
                paid_card = team.get("card") or None
                flow.record_upgrade_payment(ctx, said, paid_card, name, domain, upgrade or {},
                                            (paid_card or {}).get("last4") or "")
                flow.apply_upgraded_seats(team, load_account(name), ctx.log)
            team["pay"]["stopped_at"] = n + 1 if n < total else 0
            save_team(domain, team)

    def paid() -> bool:
        return bool((team.get("pay") or {}).get("paid"))

    try:
        while True:
            try:
                flow.do_steps(pctx, out, name, steps, clear=False, start=begin, progress=progress)
                break
            except flow.StepFailed as e:
                # 卡被拒付（没有扣款）：这张卡关掉、换卡库里下一张能用的，从付款页那一步重填再订阅；没有别的卡了才算失败
                if not (card and e.script == "team_subscribe" and flow.CARD_DECLINED in e.message):
                    raise
                card_store.decline(card["id"], e.message)
                card_store.record_payment({"last4": card_store.last4(card), "label": card.get("label") or "",
                                           "card_id": card["id"], "account": name, "domain": domain,
                                           "seats": flow.seat_text(plan), "amount": 0, "status": "declined",
                                           "note": e.message[:160]})
                out.log(f"卡 {card_store.describe(card)} 被拒付（没有扣款），已在卡库里关掉：{e.message[:160]}")
                try:
                    card, price = flow.pick_card(pctx, plan, pay_budget(target))
                except RuntimeError as err:
                    raise flow.StepFailed(e.index, e.title, e.script, f"{e.message}；这张卡已经关掉，换不了别的卡：{err}") from e
                begin = bill_at
                out.log(f"换一张卡：{card_store.describe(card)}，从第 {begin} 步（付款页填表）重做")
    except flow.StepFailed as e:
        if card and e.script == "team_subscribe" and flow.CARD_RISK in e.message:
            # 付款时被拦（…_payment_flow_banned）：没有扣款；号按封号处理，卡也算被风控、关掉（12-03 定的规矩）
            card_store.decline(card["id"], e.message)
            card_store.record_payment({"last4": card_store.last4(card), "label": card.get("label") or "",
                                       "card_id": card["id"], "account": name, "domain": domain,
                                       "seats": flow.seat_text(plan), "amount": 0, "status": "declined", "note": e.message[:160]})
            out.log(f"卡 {card_store.describe(card)} {flow.CARD_RISK}（付款被拦、没有扣款），已在卡库里关掉")
        if not paid() and flow.is_banned(e.message):
            # 号被封 / 订阅时要做身份验证（KYC）：这个母号开不了队了，移到「GG」分组；没有扣款
            flow.move_banned(out, name, None, why=e.message)
        else:
            flow.diagnose(pctx, out, name, e.script)
        team["stopped_at"] = f"{e.index} {e.title}"
        save_team(domain, team)
        out.log(f"完整日志：{out.path}", quiet=True)
        raise fail(e, paid()) from e
    finally:
        flow.release_all()

    # 付款之后那几步把邀请链接、组织存进了母号的账号配置（team_invite），抄进这一队的记录
    account = load_account(name)
    team.update(org=account.get("team_org") or team.get("org") or "", status="subscribed", stopped_at="")
    if account.get("team_invite_link"):
        team.update(invite_link=account["team_invite_link"], invite_expires=account.get("team_invite_expires"))
    if isinstance(team.get("pay"), dict):
        team["pay"]["stopped_at"] = 0
    upgraded = bool(upgrade) and flow.apply_upgraded_seats(team, account, ctx.log)
    save_team(domain, team)
    if upgrade and not upgraded:
        # 升级那一步说做完了，母号的账号配置里却对不上目标数：不当成功，免得成员按没升级的席位进队
        raise RuntimeError(f"{domain}：母号 {name} 订阅已经付款，但席位没有确认升级到 {flow.seat_text(upgrade)}"
                           f"（账号配置里记的是 {account.get('team_seat_quantities') or '没有'}）；再跑一次「母号付款」会只做升级这一步，"
                           f"不会重复扣订阅的钱；完整日志 {out.path}")
    amount = (team.get("pay") or {}).get("amount")
    ctx.log(f"完整日志：{out.path}")
    return (f"{domain}：母号 {name} 已建 Team 并订阅 {flow.seat_text(plan)}"
            + (f"，实付 ${amount:.2f}" if isinstance(amount, (int, float)) else "")
            + (f"；席位已升级到 {flow.seat_text(upgrade)}" + (f"（补差价 {team['seats_upgrade_paid']}）" if team.get("seats_upgrade_paid") else "")
               if upgrade else "")
            + f"；组织 {team.get('org') or '—'}，邀请链接{'已保存' if team.get('invite_link') else '没拿到'}，母号已改成无席位；窗口留着")


def stage_upgrade(ctx) -> str:
    """只升级席位：把这一队现在的标准席位全部换成高级席位（总数不变）。真实扣款（按剩余天数补差价，从订阅那张卡扣）。
    已经全是高级席位的什么都不点、不付款。只看（dry_run）：打开改席位的对话框读出现在几个就取消。"""
    flow = _flow()
    admin_email = str(ctx.param("admin", "") or "").strip().lower()
    if "@" not in admin_email:
        raise RuntimeError("要先填母号邮箱")
    domain = clean_domain(ctx.param("domain", "") or admin_email)
    name = admin_name(ctx, domain)
    team = ensure_team(ctx, domain, name)
    dry_run = bool(ctx.param("dry_run", False))
    if not has_session(name):
        if dry_run:
            return f"{domain}（只查看）：母号 {name} 还没登录，真跑时会先登录再升级席位"
        ctx.log("母号在本地还没登录：先登录")
        stage_login(ctx)
        team = ensure_team(ctx, domain, name)
    out = flow.RunLog(ctx, f"upgrade_{domain}")
    pctx = flow._Params(flow._LogTo(ctx, out), rebuild_old=False, close=False, clear_data=False)
    # premium / standard 只是占位（带着它们 domain_fill.step_params 就不再往里填别的目标）；勾了 all_premium 脚本不看这两个数
    params = {"all_premium": True, "premium": 2, "standard": 0, "look_only": dry_run}
    try:
        said = flow.run_step(pctx, out, name, 1, "升级席位：标准席位全部升成高级席位" + ("（只看）" if dry_run else "（真实扣款）"),
                             "team_seats_upgrade", params, flow.STEP_TIMEOUT, 1)
    except flow.StepFailed as e:
        flow.diagnose(pctx, out, name, e.script)
        out.log(f"完整日志：{out.path}", quiet=True)
        raise RuntimeError(f"{domain} 母号 {name} {e}；报错里带「不重试」的可能已经点过确认购买：先到 claude.ai 的账单页看有没有扣款，"
                           f"再决定要不要重来；完整日志 {out.path}") from e
    finally:
        flow.release_all()
    if dry_run:
        return f"{domain}（只查看）：{said}"
    got = load_account(name).get("team_seat_quantities") or {}
    now = {"premium": int(got.get("premium") or 0), "standard": int(got.get("standard") or 0)}
    if sum(now.values()) < flow.MIN_SEATS:
        raise RuntimeError(f"{domain}：升级那一步说做完了，但母号 {name} 的账号配置里没有记下席位数，队伍记录没改；完整日志 {out.path}")
    paid_card = team.get("card") or None
    flow.record_upgrade_payment(ctx, said, paid_card, name, domain, now, (paid_card or {}).get("last4") or "")
    if team.get("seats") != now:
        team.setdefault("seats_opened", dict(team.get("seats") or {}))
        team["seats"] = now
        team["seats_upgraded_at"] = got.get("at") or time.strftime("%Y-%m-%d %H:%M:%S")
        if got.get("paid"):
            team["seats_upgrade_paid"] = got["paid"]
    team.pop("seats_upgrade_to", None)        # 手动升级过了：以现在的为准，付款段不再按当初的目标去改
    if got.get("org") and not team.get("org"):
        team["org"] = got["org"]
    save_team(domain, team)
    ctx.log(f"完整日志：{out.path}")
    return f"{domain}：母号 {name} {said}"


def stage_admin(ctx) -> str:
    admin = str(ctx.param("admin", "") or "").strip().lower()
    domain = clean_domain(ctx.param("domain", "") or admin)
    name = admin_name(ctx, domain)
    start = max(1, int(ctx.param("start", 1) or 1))
    stop = max(0, int(ctx.param("stop", 0) or 0))
    proxy = str(ctx.param("proxy", "") or "").strip()
    ctx.log(f"母号段：{name}，第 {start} ~ {stop or '最后'} 步"
            + ("（浏览器要已经开着、停在对应页面）" if start > 5 else ""))
    # 没另给代理就保持母号现在的代理：开 team 车的老规矩是「管理员默认清掉代理走本机网络」，分段执行里母号的代理
    # 是建身份时定下的，从第 1 步重跑不能把它清掉
    result = _flow().rerun_admin(_flow()._Params(ctx, admin_keep_proxy=not proxy), name, proxy, start, stop)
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
    users = prepare_sso_users(ctx, domain, team, name)
    return f"{domain}：SSO 段完成（{status.get('message')}）；SSO 用户 {users} 个已建好；记录里 sso.ok=true"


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
    emails = member_emails_for(ctx, domain, team)
    admin_email = admin_email_of(name)
    import team_members_join

    names = _flow().prepare_list_members(ctx, emails, admin_email)
    if not names:
        raise RuntimeError("列表里没有可用成员（都在跳过/锁定里）")
    seats = team_members_join.seat_total(team)
    want = int(ctx.param("count", 0) or 0) or seats or len(names)
    want = max(1, min(want, len(names)))
    current = [m for m in team.get("members") or [] if m in names]
    if current:
        # 这一队已经排过成员了：谁是成员、谁是备用照原样，名单里新加的排进备用。以前每次都按名单前几个重排，
        # 换过席位之后名单前几个是已经踢掉的，重排会把在队的人排成备用
        team["members"] = current
        team["spare_members"] = [n for n in names if n not in current]
    else:
        team["members"] = names[:want]
        team["spare_members"] = names[want:]
    team["member_source"] = "list"
    team.setdefault("member_status", {})
    save_team(domain, team)
    ctx.log(f"成员段：列表 {len(names)} 个，这次让 {want} 个进队，备用 {len(team['spare_members'])} 个")
    join_mode = str(ctx.param("join_mode", "sso") or "sso")
    sso = join_mode == "sso"
    team["join_mode"] = join_mode          # 套件的进度按它判断这一队要不要配 SSO
    save_team(domain, team)
    if sso and not (team.get("sso") or {}).get("ok"):
        raise RuntimeError("这一队记录里没有 SSO（先跑 SSO 段，或把成员方式切到邀请链接）")
    if not sso and not team.get("invite_link"):
        raise RuntimeError("这一队没有邀请链接（先跑母号段的订阅之后那几步，或改用 SSO）")
    if sso:
        ensure_idp_users(ctx, domain, [e for e in emails if e != admin_email])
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
        more=lambda n: add_spare(ctx, out, domain, team, n),
        # 成员的代理模板是单独的参数；这里以前传的是「母号代理」，结果每个成员都被换成母号那条代理
        proxy_tpl=str(ctx.param("member_proxy", "") or "").strip(),
        clear=True, parallel=True, onboard=targets, sso=sso,
    )
    save_team(domain, team)
    return f"{domain}：{summary}；完整日志 {out.path}"


def add_spare(ctx, out, domain: str, team: dict, count: int) -> list:
    """成员没进去、从备用里补人。这一队没配「源代理 + 子域名」那一套（[proxy_subdomain] 没填）时，补位那一步以前会
    因为写不了本地代理把整段拉成员判成失败——人已经补进名单了，只是没有源代理可写：照常接着做。"""
    before = list(team.get("members") or [])
    try:
        return _flow().add_members(ctx, out, domain, team, count)
    except Exception as e:  # noqa: BLE001
        if type(e).__name__ != "ProxySubdomainError":
            raise
        added = [m for m in team.get("members") or [] if m not in before]
        ctx.log(f"补位成员的本地代理没写（{str(e)[:120]}）：按成员自己现有的代理设置走，补了 {len(added)} 个")
        return added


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
    if stage == "pay":
        return stage_pay(ctx)
    if stage == "upgrade":
        return stage_upgrade(ctx)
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
    if stage == "add_members":
        return stage_add_members(ctx)
    if stage == "import":
        return stage_import(ctx)
    if stage == "onboard":
        return stage_onboard(ctx)
    raise ValueError(f"不认识的一段：{stage}")
