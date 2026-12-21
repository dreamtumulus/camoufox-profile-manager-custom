"""成员加入团队：一队里的成员登录 → 直接跳邀请链接 → 点 Join team，直到席位占满。

全局脚本（GLOBAL = True）：不用勾选身份，面板里选中直接点「执行」。域名流程（domain_fill）在管理员做完、
成员代理配好之后会自动做这一步；这个脚本是单独补做 / 接着做用的（比如上次做到一半）。

哪一队：按域名找 config/domain_flow.json 里这个域名最近一支「已订阅」的队伍。

每个成员的步骤（MEMBER_STEPS，2026-11-30 用户定：前面和管理员一样，登录成功后直接跳邀请链接）：
    （第 0 步：老号先重建浏览器换指纹，不是老号的清浏览器数据；都可以用参数关掉）
    打开登录页（先挂抓包监听）→ 填邮箱 → Continue with email → 取 magic link → 打开链接登录
    → 打开邀请链接 → 点 Join team（team_join：按数据包确认 approved，读出分到的席位）
    到这里这个成员的准备工作就完成了：备注改成「成员·已加入」，窗口留着不关（11-30 用户定；原来是关掉的）。
    勾了上架时：上架（授权）成功后就把这个成员的窗口关掉（12-01 用户定：「授权成功后 就关闭窗口」）；上架没成的窗口留着。
    被跳过的（换了指纹还弹选图题）照旧关窗口；别的原因失败的窗口也留着方便看。
**这个脚本（面板里的「成员加入团队」）只做邀请链接这一种**（12-05 用户：「「成员加入团队」这个是邀请链接的方式 不是SSO」）。
配了 SSO 的队伍，成员用 SSO 登录进团队是另一个脚本「成员SSO登录进团队」（scripts/team_members_sso.py），共用这里的 join_members(sso=True)：
    打开登录页 → 填邮箱 → 点 Continue with SSO、到 IdP 页填邮箱登录（login_sso：按登录结果的数据包确认已经在团队里、读出席位）
    其余（换指纹、封禁、备用顶上、上架、关窗口）都一样。「开team车」单选「配置SSO」时，管理员配好后自动接着走 SSO 这一种。
几个成员同时做（2026-11-30 用户同意，为了省时间；原来是一个一个做）：同时开的人数 = 还空着的席位数，所以不会多加入；
有人被跳过或失败，这一轮都做完后下一轮再补。每隔 STAGGER 秒开一个。参数 parallel 不勾就还是一个一个做。
他们本地用的是同一条代理，同时开着几个窗口。

做几个：团队有几个席位就加入几个（默认 3 个高级席位 → 3 个成员）。成员比席位多，多出来的是备用：
    - 前面的成员出了 hCaptcha 图片验证 → 先换指纹（删掉浏览器、同邮箱重建）重新登录，最多 2 次；
      还弹才备注「跳过·图片验证」、关窗口，换下一个补上；
    - 前面的成员登录后发现账号被封禁（页面在 claude.ai/restricted）→ 移到「GG」分组、关窗口，换下一个补上；
    - 前面的成员别的原因失败 → 记下来、窗口留着方便看，换下一个补上；
    - 席位占满后还没轮到的成员不动（备注仍是「成员」，记录里标成备用）；
    - 备用也用完了还没凑够 → 新建身份当成员接着来（一个域名最多 9 个身份，到上限就停）。
      注册没成功的（空身份被图片验证挡住的）不算进这 9 个，新建之前会把它们删掉；一次执行最多补建 EXTRA_LIMIT 个。
某个成员加入后发现没分到席位（席位已经被占满）就停，不再让后面的加入；这个成员的窗口关掉（12-07 用户定，原来留着）。

上架（2026-11-30 用户要求，勾选项「ccmax S1」；12-01 加了「suphive」，两个都勾就先 ccmax 后 suphive）：
成员加入团队、分到席位之后，接着在它的浏览器里把这个号上架到勾选的平台。下面以 ccmax S1 为例
（子脚本 team_onboard：平台的「oa授权2」；授权是打开授权链接点 Authorize，弹选图题才走打码；
代理是成员源代理（os_linux）的 IP 换成这个成员的子域名）。上架没成不影响「已加入」，只记下原因；
以后勾着这个选项再执行，会给「已加入但还没上架成功」的成员补上架。开始前先确认平台能登录、允许 oa授权2。
"""

import json
import os
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))   # 同目录的 domain_fill 要能 import 到

import secrets_store
from claude_regions import random_proxy
from identity_store import identity_dir, load_account, load_meta, mask_proxy, set_note, set_proxy

TITLE = ""   # 第二台测试包：只在下拉框里留开team车和团队轮换（开team车 / 轮换照样按名字调用它）
GLOBAL = True
PARAMS = [
    {"name": "domain", "group": "哪一队", "label": "队伍的域名（例如 3v2tbm.sbs）；填这一队里谁的邮箱也行，自动取 @ 后面的域名",
     "type": "text", "default": "", "required": True, "domain_from_email": True},
    {"name": "count", "group": "哪一队", "label": "一共要有几个成员加入（0 = 按席位数：高级 + 标准）", "type": "int", "default": 0, "min": 0},
    {"name": "proxy", "group": "登录前", "label": "成员登录用的代理模板（每个成员随机一个 sessID / sid；留空 = 用成员身份里已有的代理）",
     "type": "text", "default": ""},
    {"name": "rebuild_old", "group": "登录前", "label": "老号（分组「自动注册…」）登录前一律先重建浏览器：删掉原来的、同邮箱新建，换一个指纹（原浏览器的 Cookie 不能恢复）",
     "type": "bool", "default": True},
    {"name": "clear_data", "group": "登录前", "label": "登录前先清浏览器数据（全部 cookie、claude.ai 本地存储、磁盘缓存）：清了再登录不容易出选图题",
     "type": "bool", "default": True},
    {"name": "parallel", "group": "成员", "label": "成员同时做（同时开的窗口数 = 还空着的席位数）；不勾 = 一个一个做", "type": "bool", "default": True},
    {"name": "ccgateways", "group": "上架", "label": "成员加入后上架到 ccgateways（已经加入、还没上架成功的也会补上）", "type": "bool", "default": False},
    {"name": "distill5", "group": "上架", "label": "成员加入后上架到 D5（已经加入、还没上架成功的也会补上）", "type": "bool", "default": False},
    {"name": "tmdapi", "group": "上架", "label": "成员加入后上架到 tmdapi（已经加入、还没上架成功的也会补上）", "type": "bool", "default": False},
    {"name": "ccmax_s1", "group": "上架", "per_account": "s1", "label": "成员加入后上架到 ccmax S1（已经加入、还没上架成功的也会补上）", "type": "bool", "default": False},
    {"name": "suphive", "group": "上架", "label": "成员加入后上架到 suphive（已经加入、还没上架成功的也会补上）", "type": "bool", "default": False},
    {"name": "suphive_pool", "group": "上架", "show_when": {"suphive": True}, "label": "suphive 上架到哪个池子", "type": "select", "default": "",
     "options": [["", "默认（config/secrets.ini 里指定的；没指定就是平台上第一个）"]], "options_from": "suphive_pools", "remember": True},
    {"name": "sync_join", "group": "成员", "label": "（测试）同时做的几个成员，入队请求扣住、同一时刻一起发", "type": "bool", "default": False, "remember": False},
    {"name": "dry_run", "group": "其它", "label": "只查看：列出这一队和各成员的状态，不开浏览器", "type": "bool", "default": True},
]

RECORD = HERE.parent / "config" / "domain_flow.json"
LOGIN_URL = "https://claude.ai/login?reauth=1&from=logout"
MEMBER_DONE_NOTE = "成员·已加入"
STEP_TIMEOUT = 300
NO_SEAT = ("", "null", "none", "unassigned")
# 一次执行里最多补建几个成员。注册没成功的身份不算进域名上限、会删掉重建（11-30 用户定），
# 所以要是每个新建的都被图片验证挡住，不设上限就会一直建下去（每建一个还会真的建一条子域名记录）
EXTRA_LIMIT = 6
# 成员加入后可以顺带上架到的平台：{勾选项的参数名: (平台配置名, 显示的名字)}，勾了几个就按这个顺序一个一个上。
# ccmax S1 = www.ccmax.club（控制台名 S1）；suphive = suphive.dev（12-01 用户要求加进来）
# ccmax S1 可以配多个供应商账号（12-01 用户：「让S1支持多账号」，每个账号各一个勾选框，见 onboard_accounts.py），
# 所以 S1 的目标按配置现算，这里只留固定的
# ccgateways = supper.ccgateways.com（Citywind 那一套后台，platforms/ccgateways.py；12-05 用户：「上架新增 [platform.ccgateways]」）
# D5 = distill5.iwz.cc（同一套后台，配置节 [platform.distill5]，platforms/distill5.py；12-05 用户：「把D5平台对接进来」）
# tmdapi = tmdapi.com/vendor-portal（上号平台·供应商端，配置节 [platform.tmdapi]，platforms/tmdapi.py；12-09 用户：「把这个平台对接到这个系统」）
ONBOARD_TARGETS = {"suphive": ("suphive", "suphive"), "ccgateways": ("ccgateways", "ccgateways"), "distill5": ("distill5", "D5"),
                   "tmdapi": ("tmdapi", "tmdapi")}
ONBOARD_SCRIPT = "team_onboard"
# SSO 成员勾了上架时，先拿第一个平台的授权链接在成员窗口打开、跳登录页 SSO 登录、登录完直接回同意页授权（join_members 里的
# combined_plan，12-05 用户定：「这样路径最优」）。走不通（还没登录就卡住）自动退回「先登录、再上架」。False = 一直走老路
LOGIN_VIA_AUTHORIZE = True
SSO_NO_TEAM = "没进团队"   # login_sso.NO_TEAM_MARK：SSO 登录成功但不在团队里（席位满了 / JIT 没开）
SSO_ORG_BANNED = "团队组织被封"          # login_sso.ORG_BANNED_MARK：登录结果里团队组织的 api_disabled_reason 不是空
SSO_AFTER_CAPTCHA = "登录后弹了选图题"   # login_sso.AFTER_CAPTCHA_MARK：IdP 登录完回到 claude.ai 才弹的选图题
GATE_STOP = "没让点 SSO"                 # sso_gate.STOP_MARK：团队轮换走到点 SSO 之前没放行（腾席位时踢人没成之类）
STAGGER = 2.0        # 几个成员同时做时，每隔这么多秒开一个（免得几个浏览器同一瞬间启动）


def sso_team(team: dict) -> bool:
    """这一队是不是配好了 SSO：是的话成员用 SSO 登录进团队，不走邀请链接（两种互斥，12-04 用户定）"""
    return bool((team.get("sso") or {}).get("ok"))


ADMIN_ROLES = ("admin", "owner", "primary_owner")


OUT_STATES = ("kicked", "left")     # 被踢出去的、自己不在团队里了的：以后不再让它进来（12-05 用户：「被踢的后面就不回来了」）
# 团队轮换里用满了、等新成员走到点 SSO 之前再踢的（12-07，见 sso_gate.py）：还在团队里、占着席位，但不算「已加入」（好让补人的
# 名额把它算成空出来的），核对成员时也不改回已加入。新成员一个都没上来，轮换会把它改回 joined
LEAVING = "leaving"
# 这些状态的成员不再安排登录
SETTLED = ("joined", "skipped_captcha", "joined_no_seat", "banned", "sso_no_team", "sso_captcha_after", "org_banned",
           LEAVING) + OUT_STATES


def live_members(ctx, out, team: dict, keep_open: bool = False) -> tuple:
    """团队里现在实际有谁：在管理员的浏览器里打开成员管理页，从页面自己发的数据包里读（子脚本 team_roster）。
    12-05 用户定用这种办法（「用方式A」）：原来不开浏览器直接请求接口，指纹不是这个号的浏览器，不稳妥。
    管理员的窗口开着就直接在它上面做、做完留着（用户：「如果管理员窗口开着 就不要关闭了再打开」）；没开才打开，查完关掉。
    keep_open：为了核对才打开的窗口也留着（常驻的轮换脚本每一轮都要用管理员窗口）。
    返回 ({邮箱(小写): 席位名}, 还空着的席位数（不限时是一个很大的数）, 席位说明)。管理员自己不算。查不了抛异常"""
    import claude_web
    import domain_fill as flow
    from identity_store import is_running, load_team_seats

    # 组织 ID 可以还没有（「添加已有队伍」登记的队伍，母号没在这台机器上登录过）：留空让 team_roster 用页面请求里的那个，
    # 读回来记进队伍记录（调用方存盘）
    admin, org = team["admin"], str(team.get("org") or "")
    was_open = is_running(admin)
    asked = time.time()
    try:
        flow.run_step(ctx, out, admin, 1, "核对团队成员（管理员的成员管理页）", "team_roster", {"org": org}, STEP_TIMEOUT, 1)
    finally:
        if not was_open and not keep_open and is_running(admin):
            flow.close_admin(ctx, out, admin, force=True)      # 这次为了核对才打开的：查完关掉
    snap = load_team_seats(admin) or {}
    if not org and snap.get("org") and float(snap.get("updated") or 0) >= asked - 5:
        org = team["org"] = str(snap["org"])
        out.log(f"这一队的组织 ID 记下了：{org}")
    if snap.get("org") != org or float(snap.get("updated") or 0) < asked - 5:
        raise RuntimeError("管理员那边没留下这次核对的结果")
    me = str(load_account(admin).get("email") or admin).lower()
    inside = {email: str(info.get("tier") or "") for email, info in (snap.get("members") or {}).items()
              if email != me and info.get("role") not in ADMIN_ROLES}
    free, text = claude_web.free_seats(snap)
    return inside, (UNLIMITED if free is None else free), text


UNLIMITED = 10 ** 6      # 席位不限量时当成这么多个空位


def sync_members(ctx, out, team: dict, save=None, keep_open: bool = False) -> object:
    """开始之前先和团队里的实际情况对一遍，把「已经在团队里、但记录里没有」的成员补记成已加入
    （12-05 用户：「目前这个脚本会丢失前面已经SSO登陆过的成员」——22xzeb.lat 那一队有个成员是手动用 SSO 登录进去的，
    记录里没有，脚本当成一个都没加入，会多让一个人去登录）。这些成员的窗口可能关着，勾了上架的话后面照「补上架」处理。
    反过来，记录里是已加入、团队里其实已经没有这个人了（被人手动踢了）：记成 left，以后不再安排它。
    返回团队里还空着的席位数（None = 没查成：只记一笔，照记录接着做）"""
    log = out.log
    had_org = team.get("org")
    try:
        inside, free, text = live_members(ctx, out, team, keep_open)
    except Exception as e:
        if type(e).__name__ == "TaskCancelled":
            raise
        log(f"没能核对团队里现在有谁（{str(e)[:160]}），按记录接着做")
        return None
    if team.get("org") != had_org and save:
        save()          # 这次核对才读到组织 ID（登记进来的已有队伍）
    status = team.setdefault("member_status", {})
    mine = {m.lower(): m for m in team.get("members") or []}
    found, strangers = [], []
    for email, tier in inside.items():
        name = mine.get(email)
        if name is None:
            strangers.append(email)
            continue
        if (status.get(name) or {}).get("state") in ("joined", LEAVING):    # 等着被替换的还在团队里是对的，不改
            continue
        has_seat = tier.lower() not in NO_SEAT
        status[name] = {**(status.get(name) or {}), "state": "joined" if has_seat else "joined_no_seat", "seat": tier or "unassigned",
                        "at": time.strftime("%Y-%m-%d %H:%M:%S"), "found": "核对团队成员时发现已经在团队里"}
        status[name].pop("step", None)
        status[name].pop("error", None)
        set_note(name, MEMBER_DONE_NOTE)
        found.append(f"{name.split('@')[0]}（{tier or '无席位'}）")
    gone = [name for name, info in status.items()
            if (info or {}).get("state") in ("joined", "joined_no_seat", LEAVING) and name.lower() not in inside]
    for name in gone:
        status[name] = {**status[name], "state": "left", "left_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "why": "核对团队成员时发现已经不在团队里"}
    log(f"核对团队成员：团队里现在有 {len(inside)} 个成员，席位 {text or '查不出'}"
        + (f"；补记成已加入 {len(found)} 个：{'、'.join(found)}" if found else "")
        + (f"；记录里已加入、实际已经不在团队里的 {len(gone)} 个：{'、'.join(n.split('@')[0] for n in gone)}（记成已离开）" if gone else "")
        + ("" if found or gone else "；和记录一致")
        + (f"；另有 {len(strangers)} 个不在这一队成员名单里：{'、'.join(e.split('@')[0] for e in strangers)}" if strangers else ""))
    if (found or gone) and save:
        save()
    return free


def member_steps(link: str, org: str, sso: bool = False) -> list:
    """一个成员要做的步骤：（步骤名, 子脚本, 参数, 最多等几秒）。
    sso：团队配了 SSO、开了 JIT——登录页填邮箱后点「Continue with SSO」，到 IdP 页填邮箱登录，回来就已经在团队里、
    席位也分好了（login_sso.py，12-05 接上）。不取 magic link，也不用邀请链接"""
    if sso:
        return [
            ("打开登录页", "open_url", {"url": LOGIN_URL}, STEP_TIMEOUT),
            ("填邮箱", "login_email", {}, STEP_TIMEOUT),
            ("SSO 登录进团队", "login_sso", {"org": org or ""}, STEP_TIMEOUT),
        ]
    return [
        ("打开登录页", "open_url", {"url": LOGIN_URL}, STEP_TIMEOUT),
        ("填邮箱", "login_email", {}, STEP_TIMEOUT),
        ("点 Continue with email", "login_continue", {}, STEP_TIMEOUT),
        ("取 magic link", "login_resend_link", {"resend": False}, STEP_TIMEOUT),
        ("打开 magic link 登录", "login_open_link", {}, STEP_TIMEOUT),
        ("打开邀请链接", "open_url", {"url": link}, STEP_TIMEOUT),
        ("点 Join team 加入团队", "team_join", {"org": org or ""}, STEP_TIMEOUT),
    ]


def seat_total(team: dict) -> int:
    """这一队一共有几个席位：记录里有就用记录的，没有就看配置（[team_billing] 的 seats_premium / seats_standard，默认 3 / 0）"""
    seats = team.get("seats")
    if isinstance(seats, dict) and sum(int(v or 0) for v in seats.values()) > 0:
        return sum(int(v or 0) for v in seats.values())
    conf = secrets_store.sections("").get("team_billing") or {}
    premium = int(conf.get("seats_premium") or 3) if str(conf.get("seats_premium") or "3").isdigit() else 3
    standard = int(conf.get("seats_standard") or 0) if str(conf.get("seats_standard") or "0").isdigit() else 0
    return premium + standard


class _Shared:
    """几个成员同时做时共用的 ctx。全局脚本的日志不能几个线程同时写（每写一行都要重写整个状态文件），所以写日志都加锁；
    等子任务也不用 ctx.wait_task（它里面会直接写日志），在这里自己轮询。别的原样转给真正的 ctx"""

    def __init__(self, ctx, lock, launch):
        self._ctx, self._lock, self._launch = ctx, lock, launch

    def __getattr__(self, attr):
        return getattr(self._ctx, attr)

    def log(self, message):
        with self._lock:
            self._ctx.log(message)

    def run_script(self, name, script, params=None, confirm_no_proxy=False):
        with self._launch:        # 下发（没开的要查出口、起浏览器进程）一个一个来，几个窗口自然错开
            return self._ctx.run_script(name, script, params, confirm_no_proxy=confirm_no_proxy)

    def wait_task(self, name, task_id, timeout=300):
        from task_runner import ACTIVE_STATES, TaskCancelled, signal_task, task_status
        deadline, seen, other_since = time.monotonic() + timeout, None, None
        revive = {}
        while True:
            status = task_status(name) or {}
            if status.get("id") != task_id:
                # task.json 正被替换的那一瞬间可能读不到：连着 3 秒都不是这个任务才算被顶掉（同 task_runner 里的 wait_task）
                other_since = time.monotonic() if other_since is None else other_since
                if time.monotonic() - other_since > 3:
                    raise RuntimeError(f"「{name}」的任务被别的任务顶掉了")
                time.sleep(0.3)
                continue
            other_since = None
            message = status.get("message")
            if message and message != seen:
                seen = message
                with self._lock:
                    self._ctx._report("running", f"  [{name}] {message}")
            if status.get("state") not in ACTIVE_STATES:
                return status
            if self._ctx._cancel.is_set():
                signal_task(name, "cancel", expected_id=task_id)
                raise TaskCancelled()
            with self._lock:      # 启动器刚起来就退出了：马上重开一次（它里面会写日志，所以拿着日志的锁）
                self._ctx.revive_launcher(name, task_id, status, revive)
            if time.monotonic() > deadline:
                raise RuntimeError(f"等「{name}」的任务超过 {timeout} 秒还没结束（{message or status.get('state')}）")
            time.sleep(0.3)


class _MemberOut:
    """几个成员同时做时每人一份的运行日志：写的时候加锁，每行标上是谁（几个人的日志是交错着写的）"""

    def __init__(self, out, lock, tag: str):
        self._out, self._lock, self._tag = out, lock, tag
        self.path = out.path

    def log(self, message, quiet: bool = False):
        with self._lock:
            self._out.log(f"[{self._tag}] {message}", quiet=quiet)

    def detail(self, text):
        text = str(text)
        if text.startswith("    | "):
            text = f"    | [{self._tag}] {text[6:]}"
        else:
            body = text.lstrip()
            text = f"{text[:len(text) - len(body)]}[{self._tag}] {body}"
        with self._lock:
            self._out.detail(text)


def team_proxy_source() -> str:
    import team_proxy
    return team_proxy.source_proxy()


def onboard_targets(ctx) -> list:
    """这次执行勾了哪些上架平台：[(平台配置名, 显示的名字)]。S1 的几个账号排前面，然后是别的平台"""
    import onboard_accounts
    accounts = onboard_accounts.s1_accounts()
    # 勾了的 S1 账号现在配置里没有（配置节被删了 / 关了 / 配置文件没放好）：以前是悄悄当成没勾，
    # 结果队伍做完了才发现没上架（12-01 用户：「下次勾选后 开始时检测一下账号是否存在」）。现在直接报出来
    known = {a["param"] for a in accounts}
    prefix = onboard_accounts.MAIN_PARAM
    gone = [key for key, value in (getattr(ctx, "_params", None) or {}).items()
            if value and (key == prefix or key.startswith(prefix + "__")) and key not in known]
    if gone:
        names = "、".join(key.split("__", 1)[1] if "__" in key else onboard_accounts.MAIN for key in gone)
        have = "、".join(f"{a['section']}（{a['label']}）" for a in accounts) or "一个也没有"
        raise RuntimeError(f"勾了上架到 ccmax S1 的账号「{names}」，但 config/secrets.ini 里现在没有这个账号"
                           f"（[platform.{names.split('、')[0]}] 这一节不在或者关了；现在配着的 S1 账号：{have}）")
    s1 = [(a["section"], a["label"]) for a in accounts if ctx.param(a["param"], False)]
    return s1 + [target for key, target in ONBOARD_TARGETS.items() if ctx.param(key, False)]


def flow_proxy_optional(platform: str) -> bool:
    """这个平台没有流程交过来的代理也能上架：平台自己有 IP 库 / IP 池（platforms/tmdapi.py 的 NEEDS_FLOW_PROXY = False）。
    这台机器没配「源代理 + 子域名」那一套（要不到子域名）时，这种平台照样上架，别的平台还是上架不了"""
    import platforms
    try:
        return not getattr(platforms.get(platform), "NEEDS_FLOW_PROXY", True)
    except Exception:
        return False


def host_slots(targets: list) -> int:
    """一个成员上架要几个不同的子域名：同一个平台不让两个号用同一条代理，所以勾了几个 S1 账号就要几个；
    别的平台（suphive）和第一个 S1 账号共用一个。没勾上架是 0"""
    if not targets:
        return 0
    import onboard_accounts
    s1 = {a["section"] for a in onboard_accounts.s1_accounts()}
    return max(1, sum(1 for name, _ in targets if name in s1))


def host_slot(targets: list, platform: str) -> int:
    """这个平台账号用这个成员的第几个子域名（0 起）：第 k 个勾中的 S1 账号用第 k 个，别的平台用第 0 个"""
    import onboard_accounts
    s1 = {a["section"] for a in onboard_accounts.s1_accounts()}
    order = [name for name, _ in targets if name in s1]
    return order.index(platform) if platform in order else 0


HOSTS_SETTLE = 60     # 新建的子域名最多等这么多秒（查不出生效没有时的上限）
HOSTS_SETTLE_MIN = 5  # 查到生效了也至少放这么多秒
DNS_CHECKS = (("Cloudflare", "https://1.1.1.1/dns-query"), ("Google", "https://dns.google/resolve"))


def host_resolved(host: str, want_ip: str = "") -> tuple:
    """这个子域名在公共 DNS 上查得到了没有：问 Cloudflare 和 Google 两家（DoH），返回 (都查到了, 说明)。
    给了 want_ip 还要求解析出来的就是它。哪一家连不上不算数；两家都连不上返回 (False, …)"""
    import requests
    seen, asked = [], 0
    for label, url in DNS_CHECKS:
        try:
            r = requests.get(url, params={"name": host, "type": "A"}, headers={"accept": "application/dns-json"},
                             timeout=6, proxies={"http": None, "https": None})
            data = r.json()
        except Exception:
            continue
        asked += 1
        ips = [a.get("data") for a in data.get("Answer") or [] if a.get("type") == 1]
        if not ips or (want_ip and want_ip not in ips):
            return False, f"{label} 还查不到" if not ips else f"{label} 查到的是 {ips[0]}，不是 {want_ip}"
        seen.append(f"{label} {ips[0]}")
    return (bool(asked), "、".join(seen) if asked else "两家公共 DNS 都连不上，没法检测")


def settle_hosts(team: dict, log, sleep=time.sleep, host: str = "") -> None:
    """上架前确认子域名已经生效。给了 host 就自己检测（12-02 用户：「这个优化一下 我们自己检测是否生效」）：
    每 2 秒问一次公共 DNS，两家都查到了、并且建好已满 HOSTS_SETTLE_MIN 秒就上架，不再傻等 60 秒；
    一直查不到（或者检测不了）最多等到建好满 HOSTS_SETTLE 秒。子域名建好已经超过 HOSTS_SETTLE 秒的不查、直接用。
    没给 host 走原来的办法（下面那段说明）：建好不满 HOSTS_SETTLE 秒就等够。"""
    if host:
        try:
            born = time.mktime(time.strptime(team.get("subdomains_at") or "", "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            return
        if time.time() - born >= HOSTS_SETTLE:
            return
        import re
        m = re.search(r"@(\d+\.\d+\.\d+\.\d+):", str(team.get("member_source_proxy") or team.get("proxy") or ""))             or re.match(r"(\d+\.\d+\.\d+\.\d+):", str(team.get("member_source_proxy") or team.get("proxy") or ""))
        want_ip, said = (m.group(1) if m else ""), ""
        while True:
            age = time.time() - born
            ok, said = host_resolved(host, want_ip)
            if ok and age >= HOSTS_SETTLE_MIN:
                log(f"子域名 {host} 已生效（{said}；建好 {age:.0f} 秒），可以上架")
                return
            if age >= HOSTS_SETTLE:
                log(f"子域名 {host} 等了 {HOSTS_SETTLE} 秒还没确认生效（{said}），不等了，直接上架")
                return
            sleep(2)
    _settle_by_age(team, log, sleep)


def _settle_by_age(team: dict, log, sleep=time.sleep) -> None:
    """子域名刚建好就拿去上架会被平台拒掉：12-01 mz3by.sbs 补上架，16:38:19 建好、同一秒就用，平台立刻回 409「代理不可用」，
    之后几分钟重试也一直 409（本机测这两个子域名代理是通的）。推测是平台那边在记录还没生效时查了一次、把「查不到」缓存住了
    （这个域名「查不到」的缓存时间是 30 分钟）。订阅流程里子域名是订阅成功时要的，到上架隔了一两分钟，从没出过这事。
    所以：子域名建好不满 HOSTS_SETTLE 秒就先等够"""
    try:
        age = time.time() - time.mktime(time.strptime(team.get("subdomains_at") or "", "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        return
    left = HOSTS_SETTLE - age
    if 0 < left <= HOSTS_SETTLE:
        log(f"上架用的子域名刚建好 {age:.0f} 秒，等 {left:.0f} 秒让它生效再上架（太快用会被平台当成代理不可用）")
        end = time.monotonic() + left
        while time.monotonic() < end:
            sleep(min(2, max(0.1, end - time.monotonic())))


def check_platforms(targets: list, ctx=None) -> None:
    """开始之前先确认要上架的平台都能用，不行抛 RuntimeError：配置在（config/secrets.ini 的 [platform.<名>]）、能登录；
    ccmax 还要允许「oa授权2」，suphive 要有能接「Claude 订阅 + 粘贴授权码」的通道。
    放在订阅之前做：平台登不上这种事不该等扣完款、成员都加入了才发现"""
    import platforms

    for name, label in targets:
        try:
            p = platforms.get(name)
            if p.TYPE == "suphive":
                # 只读：登录 + 拉池子（接入通道），没有合适的、或者这次选的池子不在，它自己会报
                p._connection_id(str(ctx.param("suphive_pool", "") or "") if ctx is not None else "")
                continue
            if hasattr(p, "preflight"):
                # 平台自己带上架前检查的（tmdapi）：只读——登录、供应商账号是 active、要用 IP 库时库里有空闲代理
                p.preflight()
                continue
            if hasattr(p, "_outbound_proxy"):
                # Citywind 那一套后台（ccgateways 等）：只读——登录 + 拉分组和策略模板，没有可选的分组它自己会报
                p._defaults()
                continue
            options = p.request("GET", "/api/v1/provider/creation-options") or {}
        except Exception as e:
            raise RuntimeError(f"{label} 现在用不了（{str(e)[:160]}），没法上架") from e
        allowed = (options.get("scope") or {}).get("methods") or []
        if "nerita-manual" not in allowed:
            raise RuntimeError(f"{label} 现在不允许「oa授权2」上架（平台允许的方式：{allowed}），脚本只会这一种")


def join_members(ctx, out, team: dict, want: int = 0, save=None, more=None, proxy_tpl: str = "",
                 clear: bool = True, parallel: bool = True, onboard: list = None, sso: bool = False,
                 check_roster: bool = True, info: dict = None, before_sso=None) -> str:
    """让这一队的成员加入，直到 want 个成员占上席位。sso=False 走邀请链接（默认），sso=True 成员用 SSO 登录进团队
    （由调用方定：「成员加入团队」脚本永远是邀请链接，「成员SSO登录进团队」脚本和开team车的「配置SSO」是 SSO）。结果写进 team["member_status"]，每做完一个调一次 save()。
    parallel：几个成员同时做——同时开的人数 = 还空着的席位数（所以不会多加入）；有人被跳过或失败，下一轮再补。
    不同时做就一个一个来。成员都轮过一遍还没凑够时调 more(还差几个)：它负责新建身份、加进 team["members"]、配好代理，
    返回新成员的名字（建不出来返回空列表，那就到此为止）。out 是 domain_fill.RunLog。返回一句总结。
    before_sso（只有 SSO 用；团队轮换给，12-07）：新成员走到登录页、马上要点「Continue with SSO」时调 before_sso(成员)，
    返回 (能不能点, 一句说明)——轮换在这时候才踢掉用满的成员、腾出席位（sso_gate.py）。不让点的，这个成员这一步算失败，
    后面的也不再登录（state full，info["gate_stop"] 是原因）"""
    import domain_fill as flow   # 用它的 do_steps / diagnose / close_admin（这里才 import，免得两个脚本互相 import 出问题）

    link, org = team.get("invite_link"), team.get("org")
    if sso and not sso_team(team):
        raise RuntimeError("这一队的记录里没有配好的 SSO（sso.ok），成员没法用 SSO 登录进团队")
    if not sso and not link:
        raise RuntimeError("这一队没有邀请链接（管理员那边没存下来），成员加不了")
    if sso and not org:
        raise RuntimeError("这一队配了 SSO，但记录里没有团队的组织 ID，没法核对成员进的是不是这个团队")
    members = list(team.get("members") or [])
    status = team.setdefault("member_status", {})
    want = int(want or 0) or seat_total(team)
    steps = member_steps(link, org, sso)
    done = lambda: [m for m in members if (status.get(m) or {}).get("state") == "joined"]
    if sso and check_roster:
        # SSO 的队伍先核对团队里已经有谁：别人手动登录进去的也算数；席位不够就少做几个（满了再登录也进不去）。
        # check_roster=False：刚订阅完的新队伍，里面肯定还没有成员，不用查（开team车里管理员的窗口也不用为这个留着）
        free = sync_members(ctx, out, team, save)
        if free is not None and len(done()) + free < want:
            out.log(f"团队里只剩 {free} 个空席位：这次最多再让 {free} 个成员登录（原本要凑到 {want} 个）")
            want = len(done()) + free
    out.log(f"成员加入：这一队 {len(members)} 个成员，要 {want} 个加入（团队席位数），已经加入 {len(done())} 个"
            + ("；方式：SSO 登录（不走邀请链接）" if sso else "；方式：邀请链接")
            + ("；同时做" if parallel else "；一个一个做"))
    lock, launch = threading.RLock(), threading.Lock()      # lock：写日志、改 status；launch：下发任务
    flow.show_progress(ctx, seats=want, msteps=len(steps) + len(onboard or []))
    state = {"full": False, "hosts_error": ""}
    info = info if info is not None else {}      # 给调用方看的：halt = 为什么不能再往团队里加人了（没有就是正常做完）
    if onboard:
        # 上架用的子域名：一个上架的号一个，有几个席位要几个（12-01 用户定）。订阅流程订阅成功时已经要过，这里只补差的；
        # 单独执行、当初没勾上架的队伍，在这里一次要齐。没要到不拦成员加入，只是这次上架不了
        import team_member_proxy
        short = team_member_proxy.hosts_needed(team, want, host_slots(onboard))
        if short:
            try:
                team_member_proxy.add_hosts(team, short, out.log)
                if save:
                    save()
            except Exception as e:
                if type(e).__name__ == "TaskCancelled":
                    raise
                state["hosts_error"] = str(e)[:160]
                own = [label for name, label in onboard if flow_proxy_optional(name)]
                out.log(f"上架用的子域名没要到：{e}（成员照常加入；"
                        + (f"{'、'.join(own)} 用平台自己那边的代理，照样上架" if len(own) == len(onboard) else
                           "这次上架不了的，之后勾着再执行会补" + (f"；{'、'.join(own)} 用平台自己那边的代理，照样上架" if own else ""))
                        + "）", quiet=True)

    def record(name: str, value: dict) -> None:
        with lock:
            status[name] = value
            if save:
                save()

    def member_host(o, name: str, platform: str) -> str:
        """这个成员在这个平台上架用的子域名：分过就用原来的，没分过从这一队空着的里拿一个；没有空的再向接口要一个。要不到返回 ''"""
        import team_member_proxy

        slot = host_slot(onboard, platform)
        with lock:
            host = team_member_proxy.host_for(team, name, slot)
            if not host and not state["hosts_error"]:
                try:
                    team_member_proxy.add_hosts(team, 1, o.log)
                    host = team_member_proxy.host_for(team, name, slot)
                except Exception as e:
                    if type(e).__name__ == "TaskCancelled":
                        raise
                    state["hosts_error"] = str(e)[:160]
            if save:
                save()
        return host

    def combined_plan(o, name: str):
        """SSO 成员勾了上架：先拿第一个平台的授权链接在成员窗口打开 → 被带到登录页 → SSO 登录 → 直接回到同意页授权
        （12-05 用户：「我们先获取授权链接在成员窗口打开 然后会跳登录 然后SSO登陆后直接到授权页面了 这样路径最优」）。
        省掉「登录完先到引导页、再打开授权链接」那一趟。返回 (平台, 显示名, 步骤)；用不了（没勾上架、不是 SSO、要不到子域名）返回 None，
        走原来的「先登录、再上架」"""
        if not (sso and onboard and LOGIN_VIA_AUTHORIZE) or state.get("sync"):
            return None
        import team_onboard

        platform, label = onboard[0]
        host = member_host(o, name, platform)
        path = team_onboard.handoff_path(name)
        if not host:
            if not flow_proxy_optional(platform):
                return None
            # 要不到子域名、但这个平台自己有代理（tmdapi 的 IP 库 / IP 池）：不交代理，照样先拿授权链接再登录
            path.unlink(missing_ok=True)       # 以前留下的交接文件不能被当成这次的代理
        else:
            settle_hosts(team, o.log, host=host)
            proxy = team_onboard.platform_proxy(team.get("member_source_proxy") or team_proxy_source(), host)
            # 代理交接文件放身份目录外面：老号登录前要重建浏览器，身份目录整个删掉重建（team_onboard.HANDOFF_DIR）
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(proxy, "utf-8")
        step = (f"打开 {label} 的授权链接 → SSO 登录 → 授权上架", ONBOARD_SCRIPT,
                {"platform": platform, "org": org or "", "sso_login": True, **team_onboard.extra_params(ctx, platform)}, STEP_TIMEOUT)
        return platform, label, [step]

    def onboard_one(c, o, name: str) -> None:
        """成员已经加入团队：在它的浏览器里上架到勾选的平台（现在只有 ccmax S1）。结果记进 status[name]["onboard"]。
        上架没成不影响「已加入」：记下原因，之后勾着这个选项再执行「成员加入团队」会补上"""
        import team_member_proxy
        import team_onboard

        for k, (platform, label) in enumerate(onboard or []):
            if ((status.get(name) or {}).get("onboard") or {}).get(platform, {}).get("ok"):
                continue
            slot = host_slot(onboard, platform)
            host = member_host(o, name, platform)
            result = {"ok": False, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
            if not host and not flow_proxy_optional(platform):
                result["error"] = "没有上架用的子域名" + (f"（{state['hosts_error']}）" if state["hosts_error"] else "")
                o.log(f"成员 {name} 没法上架到 {label}：{result['error']}", quiet=True)
            else:
                swapped = False
                while True:
                    if host:
                        # 代理带账号密码，不走脚本参数：写到它身份目录的文件里，子脚本读完就删
                        settle_hosts(team, o.log, host=host)
                        proxy = team_onboard.platform_proxy(team.get("member_source_proxy") or team_proxy_source(), host)
                        (identity_dir(name) / team_onboard.PROXY_FILE).write_text(proxy, "utf-8")
                    else:
                        # 要不到子域名、但这个平台自己有代理（tmdapi 的 IP 库 / IP 池）：不交代理，由平台那边取
                        team_onboard.handoff_path(name).unlink(missing_ok=True)
                    try:
                        # SSO 的队伍：成员的浏览器登录掉了（进队之后隔了一阵才上架、窗口关过）时，授权链接会被带到登录页，
                        # 让它就地用 SSO 登录再授权（2026-12-09 用户：「子号，席位，也是需要先登录，才能上台子的」）。
                        # 登录着的不受影响；org 指定给这个团队授权
                        login = {"sso_login": True, "org": org or ""} if sso else {}
                        result["message"] = flow.run_step(c, o, name, len(steps) + 1 + k, f"上架到 {label}", ONBOARD_SCRIPT,
                                                          {"platform": platform, **login, **team_onboard.extra_params(ctx, platform)},
                                                          STEP_TIMEOUT, len(steps) + len(onboard))[:200]
                        result["ok"] = True
                        result.pop("error", None)
                        o.log(f"成员 {name} 已上架到 {label}")
                    except flow.StepFailed as e:
                        result["error"] = e.message[:200]
                        # 平台说这条代理用不了（被占用 / 409 / 加不进出口代理）：换一个新子域名再试一次
                        # （12-05 用户：「代理失败的换一个新子域名」）。只换一次，再不行就留着之后补
                        if host and not swapped and team_member_proxy.proxy_failed(e.message):
                            swapped = True
                            try:
                                with lock:
                                    host = team_member_proxy.replace_host(team, name, slot, o.log)
                                    if save:
                                        save()
                                if host:
                                    continue
                            except Exception as e2:
                                if type(e2).__name__ == "TaskCancelled":
                                    raise
                                o.log(f"新子域名没要到：{str(e2)[:160]}", quiet=True)
                        o.log(f"成员 {name} 上架到 {label} 没成（已加入团队不受影响，之后可以补）：{e.message[:160]}", quiet=True)
                    finally:
                        (identity_dir(name) / team_onboard.PROXY_FILE).unlink(missing_ok=True)
                    break
            with lock:
                status.setdefault(name, {}).setdefault("onboard", {})[platform] = result
                if save:
                    save()
        # 勾的平台都上架（授权）成功了：这个成员的窗口用不着了，关掉（12-01 用户定：「授权成功后 就关闭窗口」）。
        # 有没成的就留着，方便看、也方便之后补上架
        done_all = all((((status.get(name) or {}).get("onboard") or {}).get(platform) or {}).get("ok") for platform, _ in onboard or [])
        if onboard and done_all:
            flow.close_admin(c, o, name, force=True)

    def join_one(c, o, name: str, slot: int) -> None:
        """一个成员从头做到加入（c、o 是给它用的 ctx 和运行日志），结果记进 status"""
        o.log(f"—— 成员 {name}（要占第 {slot}/{want} 个席位）——")
        flow.show_progress(c, mark={name: slot})
        if proxy_tpl:
            # 给了模板：这个成员登录前换成按模板生成的代理（随机 sessID），一人一个出口
            old = load_meta(name).get("proxy")
            meta = set_proxy(name, random_proxy(proxy_tpl))
            o.log(f"成员代理：{mask_proxy(old) or '（无）'} → {mask_proxy(meta.get('proxy'))}")
        started = time.monotonic()
        now = lambda: time.strftime("%Y-%m-%d %H:%M:%S")
        began = now()
        combo = combined_plan(o, name)
        first_done = None           # 先拿授权链接那条路：第一个平台的上架结果（成了 / 没成都记）
        watcher = None
        try:
            # 多机（12-07）：给这个成员挑一台电脑跑（本机或某台成员机，空名额多的优先；已经固定在一台在线的就不动）。
            # 面板没开成员机功能时 place 什么都不做。挑不到（都满了、等了几分钟）按这个成员失败处理，换下一个
            place = getattr(c, "place", None)
            if place is not None:
                try:
                    where = place(name)
                except Exception as e:
                    if type(e).__name__ == "TaskCancelled":
                        raise
                    raise flow.StepFailed(0, "挑一台电脑跑", "place", str(e)[:200]) from e
                if where:
                    o.log(f"{name} 派到成员机 {where} 上跑")
            # 老号先重建、空身份先清浏览器数据、出口不对换 sessID、老号弹选图题换指纹重来，都在 domain_fill.do_steps 里
            mine = steps
            if state.get("sync"):
                # 测试：这一批成员的入队请求扣住、一起发（team_join 的 sync_key / sync_n）
                mine = steps[:-1] + [(steps[-1][0], steps[-1][1], {**steps[-1][2], **state["sync"]}, steps[-1][3])]
            if sso and before_sso is not None:
                # 团队轮换：走到点「Continue with SSO」之前停下，这时候才让轮换踢掉用满的成员、腾出席位（sso_gate.py）。
                # 两条路（先登录 / 先拿授权链接就地登录）点 SSO 都在 login_sso 里，参数一样叫 sso_gate
                import sso_gate
                gate = sso_gate.token((org or "team")[:8], name)
                watcher = sso_gate.Watcher(gate, lambda: before_sso(name), o.log)
                mine = [(t, s, {**p, "sso_gate": gate} if s == "login_sso" else p, to) for t, s, p, to in mine]
                if combo is not None:
                    combo = (combo[0], combo[1], [(t, s, {**p, "sso_gate": gate}, to) for t, s, p, to in combo[2]])
            if combo is None:
                flow.do_steps(c, o, name, mine, clear=clear, proxy_tpl=proxy_tpl, rebuild_upto=len(steps))
            else:
                platform, label, plan = combo
                o.log(f"先拿 {label} 的授权链接在成员窗口打开，跳到登录页用 SSO 登录，登录完直接回同意页授权")
                try:
                    said = flow.do_steps(c, o, name, plan, clear=clear, proxy_tpl=proxy_tpl, rebuild_upto=1)
                    first_done = (platform, {"ok": True, "at": now(), "message": str(said)[:200]})
                except flow.StepFailed as e:
                    account = load_account(name)
                    joined_now = account.get("team_join_via") == "sso" and str(account.get("team_joined_at") or "") >= began
                    if joined_now:
                        # 登录进了团队，是后面上架没成：记下这个平台没成，下面接着按「已加入」处理（上架由 onboard_one 补）
                        first_done = (platform, {"ok": False, "at": now(), "error": e.message[:200]})
                        o.log(f"成员 {name} 已经 SSO 登录进团队，{label} 这次没上架成（下面再补）：{e.message[:160]}", quiet=True)
                    elif any(mark in e.message for mark in (flow.BANNED_MARK, SSO_ORG_BANNED, SSO_NO_TEAM, SSO_AFTER_CAPTCHA,
                                                            flow.CAPTCHA_MARK, "claude.ai/restricted", GATE_STOP)):
                        raise              # 登录这一段的问题：照原来的规矩处理（换人、封号、退出…）
                    else:
                        # 还没登录就卡住了（平台给链接没成、同意页没打开…）：退回原来的路，先登录、再上架
                        o.log(f"先拿授权链接这条路没走通（{e.message[:160]}），改走原来的：先登录、再上架", quiet=True)
                        flow.do_steps(c, o, name, mine, clear=False, proxy_tpl=proxy_tpl, rebuild_upto=len(steps))
                finally:
                    import team_onboard
                    team_onboard.handoff_path(name).unlink(missing_ok=True)
        except flow.StepFailed as e:
            if GATE_STOP in e.message:
                # 团队轮换：走到点 SSO 之前，轮换没放行（腾席位的时候踢人没成之类）。这个成员还没登录：关窗口、记失败（以后还能再用），
                # 后面的成员也不再登录（state full），原因交给轮换（info gate_stop）
                flow.close_admin(c, o, name, force=True)
                record(name, {"state": "failed", "step": f"{e.index} {e.title}", "error": e.message[:200], "at": now()})
                state["full"] = True
                info["halt"] = info["gate_stop"] = e.message[:200]
                o.log(f"成员 {name} 走到点 SSO 之前停下了，没放行：{e.message[:160]}；窗口已关，后面的成员不再登录", quiet=True)
            elif flow.is_banned(e.message):
                # 登录后发现账号被封禁：移到 GG 分组、备注改回原样、关窗口，换下一个（11-30 用户定）
                flow.close_admin(c, o, name, force=True)
                flow.move_banned(o, name, (team.get("old_notes") or {}).get(name))
                record(name, {"state": "banned", "step": f"{e.index} {e.title}", "at": now()})
                info.setdefault("banned", []).append(name)      # 调用方要不要因此停下自己定（团队轮换会停）
            elif sso and SSO_ORG_BANNED in e.message:
                # 团队这个组织被封了：谁进来都用不了，到此为止（12-05 用户：「组织封禁…那么就可以退出了」）
                record(name, {"state": "org_banned", "step": f"{e.index} {e.title}", "error": e.message[:200], "at": now()})
                state["full"] = True
                info["halt"] = f"团队这个组织被封禁了（{name.split('@')[0]} 登录时发现的）"
                info["org_banned"] = name      # 团队轮换看这个：组织被封谁都用不了，马上退出（别的 halt 是收尾：不补人、等在队的用满）
                o.log(f"成员 {name} 登录成功，但团队这个组织被封禁了：窗口留着，后面的成员不再登录", quiet=True)
            elif sso and SSO_NO_TEAM in e.message:
                # SSO 登录成功但没进团队：席位已经占满（或 JIT 没开）。后面的成员再登录也进不去，到此为止，不换人、不补建
                # （12-04 实际见过：JIT 开着、席位满了，登录结果里只有个人组织）
                record(name, {"state": "sso_no_team", "step": f"{e.index} {e.title}", "error": e.message[:200], "at": now()})
                state["full"] = True
                info["halt"] = f"{name.split('@')[0]} 用 SSO 登录成功但没进团队（席位已经占满，或者 JIT 没开）"
                o.log(f"成员 {name} 用 SSO 登录成功，但没进团队（席位已经占满，或者 JIT 没开）：窗口留着，后面的成员不再登录", quiet=True)
            elif sso and SSO_AFTER_CAPTCHA in e.message:
                # 已经在 IdP 登录完、回到 claude.ai 之后才弹的选图题：有可用的成员就换下一个（12-05 晚用户：「成员登录后弹选图题
                # 这个不是进入收尾 这个是有可用的成员就换下一个成员」；原来是停下来）。和登录前弹题一样：备注改成跳过、关窗口
                # （截图 login_sso 已经留了），这个号以后不再选；没有下一个了由调用方按「没人可换」处理
                set_note(name, flow.SKIP_CAPTCHA_NOTE)
                flow.close_admin(c, o, name, force=True)
                record(name, {"state": "sso_captcha_after", "step": f"{e.index} {e.title}", "error": e.message[:200], "at": now()})
                o.log(f"成员 {name} 在 IdP 登录完回到 claude.ai 后弹了选图题：备注改成「{flow.SKIP_CAPTCHA_NOTE}」、窗口已关，换下一个",
                      quiet=True)
            elif flow.CAPTCHA_MARK in e.message:
                set_note(name, flow.SKIP_CAPTCHA_NOTE)
                flow.close_admin(c, o, name, force=True)
                record(name, {"state": "skipped_captcha", "step": f"{e.index} {e.title}", "at": now()})
                o.log(f"成员 {name} 在第 {e.index} 步出了图片验证：备注改成「{flow.SKIP_CAPTCHA_NOTE}」、窗口已关，换下一个", quiet=True)
            else:
                if e.index > 1:
                    flow.diagnose(c, o, name, e.script)
                record(name, {"state": "failed", "step": f"{e.index} {e.title}", "error": e.message[:200], "at": now()})
                o.log(f"成员 {name} 第 {e.index} 步「{e.title}」失败，" + ("窗口留着，" if e.index > 1 else "") + "换下一个", quiet=True)
            return
        finally:
            if watcher is not None:
                watcher.stop()      # 这个成员没走到点 SSO 就停了：闸没开过，用满的那个不会被踢
        seat = str(load_account(name).get("team_seat") or "")
        has_seat = seat.lower() not in NO_SEAT
        set_note(name, MEMBER_DONE_NOTE)        # 加入成功的窗口留着不关（11-30 用户定）；勾了上架的，上架成功后在 onboard_one 里关
        joined = {"state": "joined" if has_seat else "joined_no_seat", "seat": seat or "unassigned", "at": now()}
        if first_done is not None:
            # 先拿授权链接那条路：第一个平台已经在登录那一步一起做了，记上结果（没成的下面 onboard_one 会补）
            joined["onboard"] = {first_done[0]: first_done[1]}
            if first_done[1].get("ok"):
                o.log(f"成员 {name} 已上架到 {onboard[0][1]}（和 SSO 登录一起做的）")
        record(name, joined)
        o.log(f"成员 {name} 已加入" + (f"，席位 {seat}" if has_seat else "，但没分到席位")
              + ("；接着上架，上架成功后关窗口" if has_seat and onboard else "；窗口留着" if has_seat else "；用不上，窗口关掉")
              + f"，备注改成「{MEMBER_DONE_NOTE}」（{time.monotonic() - started:.0f}s）")
        if not has_seat:
            # 进了团队没分到席位：占不到席位、也上不了架，窗口留着没用，关掉（12-07 用户：「入队没有席位的把窗口关闭了 目前是保留的」）
            flow.close_admin(c, o, name, force=True)
            state["full"] = True
            info["halt"] = f"{name.split('@')[0]} 进了团队但没分到席位（席位已经分完了）"
            info["no_seat"] = name      # 团队轮换看这个：这种情况让管理员顶上（12-05 用户定），不直接退出
        elif onboard:
            onboard_one(c, o, name)

    # 以前加入了、但上架还没成的成员：先补上架（一个一个来；窗口关着的会自动打开）
    if onboard:
        for name in done():
            if any(not ((status[name].get("onboard") or {}).get(p) or {}).get("ok") for p, _ in onboard):
                out.log(f"—— 成员 {name} 已经在团队里，补上架 ——")
                flow.show_progress(ctx, mark={name: done().index(name) + 1})
                onboard_one(ctx, out, name)

    queue = list(members)
    extra = 0
    while not state["full"]:
        need = want - len(done())
        if need <= 0:
            break
        # 这一轮做谁：同时做就取「还空着的席位数」那么多个，一个一个做就取 1 个
        batch = []
        while queue and len(batch) < (need if parallel else 1):
            name = queue.pop(0)
            if (status.get(name) or {}).get("state") not in SETTLED:
                batch.append(name)
        if not batch:
            # 成员都轮过一遍了还没凑够：备用耗光了，再建几个（域名上限 9 个，建不出来就到此为止）
            if extra >= EXTRA_LIMIT:
                out.log(f"这次已经补建了 {extra} 个成员（一次最多 {EXTRA_LIMIT} 个）还没凑够，先停；再执行一次可以接着补")
                break
            fresh = more(min(need, EXTRA_LIMIT - extra)) if more else []
            if not fresh:
                break
            extra += len(fresh)
            members[:] = list(team.get("members") or [])
            queue.extend(fresh)
            if save:
                save()
            continue
        base = len(done())
        if len(batch) == 1:
            join_one(ctx, out, batch[0], base + 1)
            continue
        out.log(f"{len(batch)} 个成员同时做：" + "、".join(n.split("@")[0] for n in batch) + f"（每隔 {STAGGER:g} 秒开一个）")
        state["sync"] = None
        if ctx.param("sync_join", False) and not sso:      # 扣住一起发的是邀请链接的入队请求，SSO 没有这一步
            state["sync"] = {"sync_key": f"{org or 'team'}-{time.strftime('%m%d%H%M%S')}", "sync_n": len(batch)}
            out.log(f"测试：这 {len(batch)} 个成员的入队请求会扣住、等都到了再同一时刻发出去")
        shared, errors = _Shared(ctx, lock, launch), []

        def work(name: str, slot: int) -> None:
            try:
                join_one(shared, _MemberOut(out, lock, name.split("@")[0]), name, slot)
            except BaseException as err:        # 被取消、意外的错：记下来，等大家都停了由主线程抛出去
                errors.append(err)

        threads = []
        for i, name in enumerate(batch):
            thread = threading.Thread(target=work, args=(name, base + i + 1), daemon=True, name=f"member-{i + 1}")
            threads.append(thread)
            thread.start()
            if i < len(batch) - 1:
                time.sleep(STAGGER)
        for thread in threads:
            thread.join()
        if errors:
            raise next((e for e in errors if type(e).__name__ == "TaskCancelled"), errors[0])
        if state["full"]:
            out.log("席位已经分完了，后面的成员不再加入")

    joined = done()
    by = lambda s: [m for m in members if (status.get(m) or {}).get("state") == s]
    spare = [m for m in members if m not in status]
    for name in spare:
        pass   # 备用成员不动：备注仍是「成员」，记录里没有状态
    team["members_joined_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    parts = [f"成员加入 {len(joined)}/{want} 个（" + "、".join(m.split("@")[0] for m in joined) + "）" if joined else f"成员加入 0/{want} 个"]
    if by("joined_no_seat"):
        parts.append(f"加入但没席位 {len(by('joined_no_seat'))} 个")
    if by("skipped_captcha"):
        parts.append(f"图片验证跳过 {len(by('skipped_captcha'))} 个")
    if by("sso_no_team"):
        parts.append(f"SSO 登录了但没进团队 {len(by('sso_no_team'))} 个（" + "、".join(m.split("@")[0] for m in by("sso_no_team"))
                     + "；席位已经占满，或者 JIT 没开）")
    for platform, label in onboard or []:
        good = [m for m in joined if ((status[m].get("onboard") or {}).get(platform) or {}).get("ok")]
        bad = [m for m in joined if m not in good]
        parts.append(f"上架到 {label} {len(good)}/{len(joined)} 个"
                     + (f"（没成的：{'、'.join(m.split('@')[0] for m in bad)}）" if bad else ""))
    if by("banned"):
        parts.append(f"被封禁移到 GG 分组 {len(by('banned'))} 个（" + "、".join(m.split("@")[0] for m in by("banned")) + "）")
    if by("failed"):
        parts.append(f"失败 {len(by('failed'))} 个（" + "、".join(f"{m.split('@')[0]} 停在 {status[m]['step']}" for m in by("failed")) + "）")
    if spare:
        parts.append(f"备用没动 {len(spare)} 个")
    if team.get("members_added"):
        parts.append(f"中途新建成员 {len(team['members_added'])} 个")
    if team.get("members_deleted"):
        parts.append(f"注册没成功删掉的 {len(team['members_deleted'])} 个")
    if len(joined) < want:
        parts.append(f"还差 {want - len(joined)} 个没凑够（" + ("团队里已经没有空席位了" if by("sso_no_team")
                     else "备用用完了；域名身份数到上限，或这次补建的次数用完了") + "）")
    return "；".join(parts)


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


def run(ctx):
    return run_members(ctx, sso=False)      # 「成员加入团队」= 邀请链接这一种（12-05 用户定）


def run_members(ctx, sso: bool = False) -> str:
    """两个面板脚本共用：sso=False 是「成员加入团队」（邀请链接），sso=True 是「成员SSO登录进团队」"""
    import domain_fill as flow

    domain = str(ctx.param("domain") or "").strip().lower().rsplit("@", 1)[-1].strip()      # 填邮箱也行：取 @ 后面的域名
    record = load_record()
    teams = [t for t in (record.get(domain) or {}).get("teams") or [] if t.get("status") == "subscribed"]
    if not teams:
        raise RuntimeError(f"{domain} 没有已订阅的队伍（config/domain_flow.json 里找不到）")
    team = teams[-1]
    members = list(team.get("members") or [])
    status = team.get("member_status") or {}
    want = int(ctx.param("count", 0) or 0) or seat_total(team)
    ctx.log(f"队伍：管理员 {team.get('admin')}，组织 {team.get('org')}，席位 {seat_total(team)} 个，邀请链接{'有' if team.get('invite_link') else '没有'}"
            + (f"；SSO {'已配好' if sso_team(team) else '没配'}" if sso or sso_team(team) else "")
            + ("；这次用 SSO 登录的方式" if sso else "；这次用邀请链接的方式"))
    if sso and not sso_team(team):
        raise RuntimeError(f"{domain} 这一队的记录里没有配好的 SSO，用不了这个脚本（邀请链接的方式用「成员加入团队」）")
    for name in members:
        info = status.get(name) or {}
        ctx.log(f"  {name}：{info.get('state') or '还没做'}" + (f"（席位 {info['seat']}）" if info.get("seat") else "")
                + (f"（停在 {info['step']}）" if info.get("step") else ""))
    if ctx.param("dry_run", True):
        joined = [m for m in members if (status.get(m) or {}).get("state") == "joined"]
        return (f"只查看：{len(members)} 个成员，记录里已加入 {len(joined)} 个，目标 {want} 个"
                + ("；正式执行时会先在管理员的浏览器里打开成员管理页核对团队里实际有谁，记录里没有的补记成已加入" if sso else "")
                + "；没有开浏览器")
    if not team.get("member_proxy_at") and not team.get("member_proxies"):
        # 成员的本地代理还没写过（订阅后那一步没做成）：现在写（纯本地，不调套子域名接口）
        import team_member_proxy
        team_member_proxy.prepare_team(team, ctx.log, hosts=0)
        save_record(record)
    targets = onboard_targets(ctx)
    check_platforms(targets, ctx)
    out = flow.RunLog(ctx, f"members_{domain}")
    flow.show_progress(ctx, teams=1, team=1, asteps=0, domain=domain, stage="member", label="成员加入")
    proxy_tpl = str(ctx.param("proxy", "") or "").strip()
    if proxy_tpl:
        random_proxy(proxy_tpl)   # 模板格式不对先报出来
    summary = join_members(ctx, out, team, want, save=lambda: save_record(record),
                           more=lambda n: flow.add_members(ctx, out, domain, team, n), proxy_tpl=proxy_tpl,
                           clear=bool(ctx.param("clear_data", True)), parallel=bool(ctx.param("parallel", True)),
                           onboard=targets, sso=sso)
    save_record(record)
    out.log(f"完整日志：{out.path}")
    return f"{domain}：{summary}；完整日志 {out.path}"
