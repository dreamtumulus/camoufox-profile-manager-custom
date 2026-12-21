"""成员加入团队之后，把这个号上架到外部平台（订阅流程里的「上架到 ccmax S1」勾选项）。

给流程调用的子脚本，不写 TITLE，所以不出现在面板下拉框里。在成员自己的浏览器里执行（要已登录 claude.ai、已加入团队）。

ccmax S1（www.ccmax.club，控制台名 S1，配置节 [platform.ccmax]）现在只让供应商用「oa授权2」（2026-11-30 抓包
docs/ccmax系列auth2上架.har，说明见 docs/platforms/ccmax.md 第 9 节）：
    建一个「待登录」账号（带代理、分组、并发、权重）→ 平台给 Claude Code 的授权链接 → 在这个浏览器里授权出 code#state
    → 把回调地址回填给平台。都在 platforms/ccmax.py 的 oa授权2 那条路里（auth_mode = nerita）。
已经在平台上的号（按邮箱查得到）不会重复上架。

suphive（suphive.dev，配置节 [platform.suphive]，2026-12-01 接进来，勾选项「上架到 suphive」）走的是它的接入会话
（platforms/suphive.py，按 2026-11-30 两份抓包 docs/suphive最新.har、docs/suphive上架成功流程.har）：
    建会话 → 一张表单（HTTP 代理、账号名 = 身份邮箱；RPM、RPS 不设置，交空字符串——12-01 用户定：
    「RPM 15、RPS 1 这个不设置 rpm_limit:"" rps_limit:""」）→ 平台给授权链接 → 在这个浏览器里授权出 code#state
    → 回填，平台回「后台部署中」就算完成，不等部署结果（约 40 秒后账号出现在平台上）。
代理、授权的做法和 ccmax 一样；同一个成员在两个平台上用的是同一条子域名代理（「不能重复」是各平台自己查的）。

tmdapi（tmdapi.com/vendor-portal，配置节 [platform.tmdapi]，2026-12-09 接进来，勾选项「上架到 tmdapi」，platforms/tmdapi.py）：
    建上号会话（带代理）→ 平台给授权链接 → 在这个浏览器里授权出 code#state → 回填 → 等平台换凭证、校验、建号、检测完。
    代理默认和别的平台一样用这个成员的子域名代理；secrets.ini 里 proxy_source = library / pool 时改用平台的 IP 库 / IP 池。

授权怎么做（2026-11-30 用户定：「直接url打开点击操作 出图片再走打码」）：在这个浏览器里打开授权链接、点「Authorize」，
和人手动授权一样（oauth_click.py）；弹了 hCaptcha 选图题、或者页面点不了，才改成打码平台出码 + 直接发授权请求（0.1 元/次）。

上架用的代理（2026-11-30 / 12-01 用户定）：**平台那边是 Linux，用源代理本身（用户名里是 os_linux）**；
平台不让两个号用同一条代理（会报「代理已被占用」），所以把 IP 换成这个成员的子域名——同一条源代理，每个号的写法不一样。
子域名只给上架用：勾了上架才向接口要，有几个席位要几个，哪个成员上架就拿一个、记在队伍记录的 member_proxies 里
（scripts/team_member_proxy.py 的 add_hosts / host_for，12-01 用户定）。
os_linux / os_windows 这里不做任何替换（用户 12-01：「你不需要做过多的处理」）：换成 os_windows 只发生在把代理存进身份、
给本地浏览器用的时候（identity_store.saved_proxy）；套子域名接口那边会自己把 os_windows 换回 os_linux。
这里拿的是队伍记录里的源代理原文（成员代理池里填的那一行），原样用，只换 IP。
（抓包里填的是 …_os_windows@子域名，那是用户当时填错了，不要照它。）
代理带账号密码，不走脚本参数（参数会原样存进任务文件）：流程先写到这个身份目录的 platform_proxy.txt，这里读完就删；
没有这个文件（单独补跑）就从队伍记录 config/domain_flow.json 里找这个成员的子域名自己拼。
"""

import json
from pathlib import Path

import platforms
import team_proxy
from identity_store import identity_dir, load_account, mask_proxy, normalize_proxy

AUTO_OPEN = True
PARAMS = [
    {"name": "platform", "label": "上架到哪个平台（config/secrets.ini 里 [platform.<名>] 的名字）", "type": "text", "default": "ccmax"},
    # 下面三项照 2026-11-30 抓包里用户在平台上选的：分组只有 distill_normal（creation-options 的 scope.groups），并发 20，权重 10
    {"name": "groups", "label": "分组（逗号分隔）", "type": "text", "default": "distill_normal"},
    {"name": "concurrency", "label": "平台上的并发", "type": "int", "default": 20, "min": 1},
    {"name": "weight", "label": "平台上的权重", "type": "int", "default": 10, "min": 1},
    # 要声明出来才传得进来（任务框架只带 PARAMS 里声明过的参数）
    {"name": "org", "label": "给哪个组织授权（组织 ID；不填 = 按账号配置里的团队来）", "type": "text", "default": ""},
    {"name": "click_first", "label": "授权：打开授权链接点「Authorize」（和手动一样），弹选图题再走打码平台（0.1 元/次）；"
                                    "不勾 = 不点界面，直接走打码平台", "type": "bool", "default": True},
    # 还没登录的 SSO 成员：先拿授权链接在这个窗口打开，被带到登录页就地 SSO 登录，登录完直接回到同意页授权
    # （12-05 用户：「我们先获取授权链接在成员窗口打开 然后会跳登录 然后SSO登陆后直接到授权页面了 这样路径最优」；oauth_click.sso_login_here）
    {"name": "sso_login", "label": "还没登录：打开授权链接被带到登录页时，就地用 SSO 登录再授权", "type": "bool", "default": False},
    # 就地 SSO 登录时，点「Continue with SSO」之前等这个闸放行（团队轮换腾席位用，12-07；login_sso 读同名参数，见 sso_gate.py）
    {"name": "sso_gate", "label": "（内部）就地 SSO 登录点 SSO 之前等放行的闸", "type": "text", "default": "", "hidden": True},
    # suphive 上架到哪个池子（平台的 connection_id；12-06 用户：「每次上架时选」）。空 = secrets.ini 里指定的，没指定就是平台上第一个
    {"name": "suphive_pool", "label": "suphive 上架到哪个池子（connection_id；不填 = 默认）", "type": "text", "default": ""},
]


def extra_params(ctx, platform: str) -> dict:
    """调用方（开team车 / 成员加入 / 团队轮换 / 开pro车）弹框里选的、要带给这个子脚本的平台专属参数"""
    if platform == "suphive":
        return {"suphive_pool": str(ctx.param("suphive_pool", "") or "").strip()}
    return {}

PROXY_FILE = "platform_proxy.txt"
RECORD = Path(__file__).resolve().parent.parent / "config" / "domain_flow.json"
# 「先拿授权链接再登录」那条路（sso_login）交代理用的文件：老号登录前要重建浏览器，身份目录整个删掉重建，放在身份目录里会丢，
# 所以放这里。由调用方（team_members_join）写、用完由它删（这里不删：登录弹题换指纹重来时还要再读一次）
HANDOFF_DIR = Path(__file__).resolve().parent.parent / "logs" / "platform_proxy"


def handoff_path(name: str) -> Path:
    return HANDOFF_DIR / ("".join(c if c.isalnum() or c in "._@-" else "_" for c in name) + ".txt")


def platform_proxy(source: str, host: str) -> str:
    """交给平台的代理：源代理原样，写成 http://用户:密码@IP:端口，再把 IP 换成这个成员的子域名（别的都不动）"""
    url = normalize_proxy(source)
    if not url:
        raise RuntimeError("没有这一队的成员源代理，拼不出上架用的代理")
    # 上架用的代理要是 Linux 的（用户 11-30 定）。12-01 上午出过事：成员代理池里填进来的一批本身就写成了 os_windows，
    # 这里是本地拼的（没有用套子域名接口返回的那一行，接口的自动替换管不到），结果 12 个号带着 os_windows 上了 S1。
    # 所以拼的时候统一换成 os_linux，池里填哪种写法都一样
    url = url.replace("os_windows", "os_linux")
    return team_proxy.with_host(url, host)


CITYWIND_KINDS = ("citywind", "ccmax2", "f2", "distill5", "ccgateways")     # 同一套后台的几个平台类型（同 onboard_all.CW_TYPES）


def platform_opts(ctx, kind: str, proxy: str) -> dict:
    """交给 platforms.onboard 的上架参数，按平台类型（Platform.TYPE）来"""
    if kind == "suphive":
        # RPM / RPS 不设置（12-01 用户定），表单里交空字符串；池子按调用方选的（空 = 默认）
        return {"proxy": proxy, "rpm_limit": "", "rps_limit": "", "connection_id": str(ctx.param("suphive_pool", "") or "").strip()}
    if kind == "tmdapi":
        # 只要代理（用不用它由 secrets.ini 的 proxy_source 定，见 platforms/tmdapi.py）；名称平台用授权出来的邮箱
        return {"proxy": proxy}
    if kind in CITYWIND_KINDS:
        # Citywind 那一套后台（ccgateways，12-05 接进来）：只要代理。平台会把这条代理加进它的出口代理（顺带测通不通），
        # 再用它授权；分组、策略模板、CC 伪装模板都是平台默认的，platforms/citywind.py 自己取
        return {"proxy": proxy}
    # ccmax 这一类：oa授权2
    return {"auth_mode": "nerita", "proxy": proxy, "groups": ctx.param("groups", "distill_normal"),
            "concurrency": ctx.param("concurrency", 20), "weight": ctx.param("weight", 10)}


def _from_record(name: str) -> str:
    """从队伍记录里找这个成员的子域名，拼出它的代理；找不到返回 ''"""
    try:
        data = json.loads(RECORD.read_text("utf-8"))
    except (OSError, ValueError):
        return ""
    for entry in data.values():
        for team in reversed((entry or {}).get("teams") or []):
            host = (team.get("member_proxies") or {}).get(name)
            if host and team.get("status") == "subscribed":
                return platform_proxy(team.get("member_source_proxy") or team_proxy.source_proxy(), host)
    return ""


def run(ctx):
    name = str(ctx.param("platform") or "ccmax").strip()
    path = identity_dir(ctx.name) / PROXY_FILE
    try:
        proxy = path.read_text("utf-8").strip()
    except OSError:
        proxy = ""
    finally:
        path.unlink(missing_ok=True)
    if not proxy:
        try:
            proxy = handoff_path(ctx.name).read_text("utf-8").strip()
        except OSError:
            proxy = ""
    proxy = proxy or _from_record(ctx.name)
    if not proxy and getattr(platforms.get(name), "NEEDS_FLOW_PROXY", True):
        raise RuntimeError("没有这个成员的子域名代理（流程没交过来，队伍记录里也找不到），没法上架")
    ctx.log(f"上架到 {name} 用的代理：{mask_proxy(proxy)}" if proxy else f"上架到 {name}：流程没有交代理，由平台那边取")
    # 给哪个组织授权：刚加入的那个团队（team_join 记在账号配置的 team_org 里）。账号配置里没写 org_uuid 时用它，
    # 免得号名下有别的团队组织时挑错
    account = getattr(ctx, "account", None)
    # 调用方直接指定了组织（参数 org）：就给它授权，不看账号配置。团队轮换里管理员自己上架时用——管理员名下除了团队
    # 还有个人组织，账号配置里也没有 team_org（那是成员加入时才写的）
    want_org = str(ctx.param("org") or "").strip()
    if want_org and isinstance(account, dict):
        account["org_uuid"] = want_org
    elif isinstance(account, dict) and not account.get("org_uuid"):
        team_org = load_account(ctx.name).get("team_org")
        if team_org:
            account["org_uuid"] = team_org
    opts = platform_opts(ctx, platforms.get(name).TYPE, proxy)
    # 授权方式交给 platforms.base.Platform.authorize 认：click = 先点界面，走不通再打码。
    # 就地 SSO 登录要在页面上做，所以 sso_login 时一定是 click
    login_here = bool(ctx.param("sso_login", False))
    click = bool(ctx.param("click_first", True)) or login_here
    if click:
        ctx.oauth_code_mode = "click"
    if login_here:
        ctx.sso_login = True
    try:
        return platforms.onboard(ctx, name, opts)
    finally:
        for attr in ("oauth_code_mode", "sso_login"):
            try:
                delattr(ctx, attr)
            except AttributeError:
                pass
