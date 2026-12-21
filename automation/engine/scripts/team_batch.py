"""批量开队：按我给的母号邮箱，一个母号一队，从注册一路做到成员进队。

2026-12-09 用户定的流程（「注册母号就是跟开队整合在一起的一个流程」）：
    我给邮箱 → 填这次做几个母号、每个母号几个席位 → 每个母号依次：
        1. 注册母号（按邮箱建固定指纹身份，走 claude_register；已经注册过 / 已经登录着的跳过）。
           注册前先用 Cloudflare token 把邮箱域名的收信配好（mail_routing：兜底规则 → 收信 worker）
        2. 建 Team、自动付款（真实扣款；母号名下已经有团队的不付）。付款分两次：付款页先订阅 2 个标准席位，
           订阅之后再升级到这里填的席位数（team_stage.pay_plan；用户 2026-12-09 定）
        3. 配 SSO（验证域名 → Custom SAML → 测试登录 → 开 JIT），配好就生成成员邮箱、在 authentik 上建好 SSO 用户（默认密码）
        4. 拉成员进组织，把席位占满（没给成员邮箱就在母号的域名下自动生成，见 team_stage.member_emails_for）
        5. 勾了平台就上架
    2~5 就是 team_stage 的「全自动」段，这里只是在前面接上注册、再一个母号一个母号地排着做。

全局脚本（GLOBAL = True），在面板后端跑。一个母号一个母号地做（每一队都是真实扣款，不并行）。
规则：
    - 一个域名只能开一队（队伍记录、SSO 的域名验证都按域名算）：列表里同域名的第二个母号跳过并说明。
    - 已经做完的母号（付款、SSO、成员都齐了）跳过，不占「这次做几个」的名额，所以同一份列表可以放心重复执行。
    - 开始之前先查配置（账单地址、卡、SSO 的 authentik / Cloudflare、勾了的平台账号），缺了就不开始、也不注册。
    - 某个母号中途失败：记下原因，接着做下一个；失败的那一队停在哪一段都记在队伍记录里，重跑这份列表会从缺的那段接着做。
      但卡付不了款了（卡库没有能付的卡）就整批停下——后面的母号也付不了。
    - 「只查看」：只做上面的检查、列出这次会做哪几个母号，不开浏览器、不注册、不扣款。
    - 做某个母号的过程中用户点了「人工介入」（那个母号的浏览器被改成有界面打开、交给了用户）：整批停在这个母号上，
      不接着做下一个。用户处理完原样再跑一次，从缺的那一段接着做（就在那个开着的窗口里）。

参数：
    emails          母号邮箱，一行一个（也认逗号 / 分号 / 空格）
    count           这次做几个母号（0 = 列表里没做完的全做）
    seats / seats_standard   每个母号最后要几个高级 / 标准席位（加起来至少 2）。付款页先开 2 个标准席位，再升级到这个数
    join_mode       成员怎么进队：sso（默认）/ invite（邀请链接）
    member_emails   成员邮箱（可空）。给了就按域名分给同域名的母号；某个母号没有同域名的成员邮箱就自动生成
    spare           自动生成成员时每队多备几个（默认 1）
    proxy_template  母号的代理模板（可空；只在第一次按邮箱建母号身份时写进去）
    proxy_fixed     指定的代理（开队页从代理库里选的那一条，套件后端换成完整地址传进来）：这一批的母号都用它，原样使用、
                    不换出口；母号身份已经有了也换成它（浏览器正开着的除外）。给了它就不看 proxy_template
    member_proxy    成员的代理模板（可空）
    hc_nocaptcha    注册 / 登录的 hCaptcha 走打码平台（配了打码平台的 token 时不勾也会用）
    dry_run         只查看
"""

import sys
import time
from pathlib import Path

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from claude_regions import random_proxy
from identity_store import list_identities, load_account, save_account, set_group, set_note
from task_runner import TaskCancelled

TITLE = "批量开队（母号邮箱 → 注册 → 建队付款 → SSO → 成员进队；会真实扣款）"
GLOBAL = True
PARAMS = [
    {"name": "emails", "group": "母号", "label": "母号邮箱（一行一个）", "type": "textarea", "rows": 8, "default": "",
     "remember": False, "hint": "一个母号开一队。已经注册过的直接用；已经整队做完的跳过；一个域名只能有一个母号。"},
    {"name": "count", "group": "母号", "label": "这次做几个母号（0 = 全做）", "type": "int", "default": 0, "min": 0, "max": 200,
     "width": "third"},
    {"name": "seats", "group": "母号", "label": "每个母号高级席位", "type": "int", "default": 2, "min": 0, "max": 50, "width": "third",
     "hint": "最后要几个（每席月付 $125，真实扣款）。付款页先开 2 个标准席位，订阅之后再升级到这个数"},
    {"name": "seats_standard", "group": "母号", "label": "每个母号标准席位", "type": "int", "default": 0, "min": 0, "max": 50,
     "width": "third", "hint": "最后要几个（每席月付 $25）。两种加起来至少 2 个"},
    {"name": "proxy_template", "group": "母号", "label": "母号代理模板（可留空）", "type": "text", "default": "", "remember": True,
     "hint": "带 {rand} 或 sessID-数字 / sid-数字 的模板，每个母号换一个出口；留空 = 本机网络。只在第一次建母号身份时写入"},
    {"name": "proxy_fixed", "group": "母号", "label": "指定的代理（原样使用）", "type": "text", "default": "", "hidden": True,
     "remember": False},
    {"name": "join_mode", "group": "成员", "label": "成员怎么进队", "type": "select", "default": "sso",
     "options": [["sso", "SSO 登录进队"], ["invite", "邀请链接"]]},
    {"name": "member_emails", "group": "成员", "label": "成员邮箱（可空，一行一个）", "type": "textarea", "rows": 5, "default": "",
     "remember": False, "hint": "留空 = 每队在母号的域名下自动生成成员邮箱。给了就按域名分给同域名的母号"},
    {"name": "spare", "group": "成员", "label": "每队多备几个成员", "type": "int", "default": 1, "min": 0, "max": 10, "width": "half"},
    {"name": "member_proxy", "group": "成员", "label": "成员代理模板（可留空）", "type": "text", "default": "", "hidden": True},
    {"name": "idp_password", "group": "成员", "label": "IdP 默认密码", "type": "text", "default": "", "hidden": True},
    {"name": "ccmax_s1", "group": "上架", "per_account": "s1", "type": "bool", "default": False},
    {"name": "suphive", "group": "上架", "type": "bool", "default": False},
    {"name": "suphive_pool", "group": "上架", "type": "text", "default": "", "hidden": True},
    {"name": "ccgateways", "group": "上架", "type": "bool", "default": False},
    {"name": "distill5", "group": "上架", "type": "bool", "default": False},
    {"name": "tmdapi", "group": "上架", "type": "bool", "default": False},
    {"name": "hc_nocaptcha", "group": "其它", "label": "hCaptcha 走打码平台", "type": "bool", "default": False},
    {"name": "dry_run", "group": "其它", "label": "只查看（只检查配置、列出会做哪几个母号；不注册、不扣款）", "type": "bool",
     "default": False},
]

MOTHER_GROUP = "母号"
DONE_NOTE = "母号·已注册"        # 和 register_mothers 用同一套备注，身份列表里看起来一致
FAIL_NOTE = "母号·注册失败"
RUNNING_NOTE = "母号·注册中"
CARD_STOP = "卡库里没有能付"     # team_stage.payment_problems 的原话：出现它后面的母号也付不了


def _stage():
    """team_stage 模块。这个脚本每次运行都是重新读文件的，但 import 进来的 team_stage 会一直留在引擎进程里：
    引擎开着的时候脚本文件被换过（装了新版 / 热修），不重新加载的话跑的还是旧代码。按文件修改时间判断，变了就重载"""
    import importlib

    import team_stage

    try:
        stamp = Path(team_stage.__file__).stat().st_mtime
    except OSError:
        return team_stage
    if getattr(team_stage, "_file_stamp", None) != stamp:
        if hasattr(team_stage, "_file_stamp") or "team_stage" in _SEEN:
            team_stage = importlib.reload(team_stage)
        team_stage._file_stamp = stamp
    return team_stage


_SEEN = set(sys.modules)      # 这个脚本被加载时引擎进程里已经有的模块：里面的 team_stage 可能是旧文件加载的


def team_done(team: dict, sso: bool) -> bool:
    """这一队是不是整队做完了：付过款、（SSO 进队的）SSO 配好、进队的成员够席位数"""
    import team_members_join

    if not team or team.get("status") not in _stage().PAID_STATES:
        return False
    if sso and not (team.get("sso") or {}).get("ok"):
        return False
    joined = [m for m, s in (team.get("member_status") or {}).items() if (s or {}).get("state") == "joined"]
    return len(joined) >= team_members_join.seat_total(team)


def pick_mothers(ctx, emails: list, want: int, sso: bool) -> tuple:
    """列表里这次要做的母号 [(邮箱, 域名)]，和跳过的 [说明]"""
    stage = _stage()
    todo, skipped, seen = [], [], {}
    for email in emails:
        domain = stage.clean_domain(email)
        if domain in seen:
            skipped.append(f"{email}：和 {seen[domain]} 同一个域名，一个域名只能开一队")
            continue
        seen[domain] = email
        teams = stage.teams_of(domain)
        team = teams[-1] if teams else {}
        owner = str(team.get("admin") or "").lower()
        if team.get("status") in stage.PAID_STATES and owner and owner != email:
            mine = next((i for i in list_identities() if i["name"].lower() == owner), None)
            if str((mine or {}).get("email") or owner).lower() != email:
                skipped.append(f"{email}：域名 {domain} 已经有一队了（母号 {owner}），不再开第二队")
                continue
        if team_done(team, sso):
            skipped.append(f"{email}：这一队已经做完")
            continue
        if want and len(todo) >= want:
            continue
        todo.append((email, domain))
    return todo, skipped


def preflight(ctx, plan: dict, sso: bool, teams: int) -> list:
    """开始之前配置齐不齐（只读本地配置，不开浏览器、不联网）。返回缺什么"""
    import secrets_store
    import team_members_join

    stage = _stage()
    problems = list(stage.payment_problems(plan))
    conf = secrets_store.sections("")
    if not (conf.get("mailbox") or {}).get("url"):
        problems.append("没有取信接口（流程配置 →「注册和登录」）：注册母号收不到登录邮件")
    if sso:
        idp = conf.get("authentik") or {}
        missing = [label for key, label in (("base", "authentik 地址"), ("token", "authentik API 令牌"),
                                            ("default_password", "成员默认密码")) if not idp.get(key)]
        if not idp.get("default_password") and str(ctx.param("idp_password", "") or ""):
            missing = [m for m in missing if m != "成员默认密码"]
        if not (conf.get("cloudflare") or {}).get("token"):
            missing.append("Cloudflare API 令牌")
        if missing:
            problems.append(f"SSO 的配置没填全（流程配置 →「SSO」），缺：{'、'.join(missing)}；不想配 SSO 就把成员进队方式改成邀请链接")
    try:
        team_members_join.onboard_targets(ctx)      # 勾了的平台账号在不在
    except Exception as e:  # noqa: BLE001
        problems.append(str(e)[:300])
    if not secrets_store.nocaptcha_token():
        ctx.log("提示：没配打码平台的 token，注册 / 登录由浏览器自己出码，验证那一步很可能弹选图题过不去")
    price = stage.pay_budget(plan)
    ctx.log(f"每队 {stage._flow().seat_text(plan)}：{stage.pay_text(plan)}；这次 {teams} 队一共约 ${price * teams}"
            f"（卡按卡库顺序取，一张付不了换下一张）")
    return problems


def mail_check(ctx, todo: list) -> list:
    """还要注册的母号，邮箱域名收不收得到信（联网只读 Cloudflare）。能自动配的只说一声（注册前会自动配）；
    自动配不了的返回原因。已经注册过 / 登录着的母号不查"""
    import mail_routing

    stage = _stage()
    mail_routing = stage.fresh(mail_routing)
    known = {str(i.get("email") or i["name"]).lower(): i for i in list_identities()}
    problems = []
    for email, _domain in todo:
        item = known.get(email)
        if item and (str(item.get("note") or "").strip().startswith(DONE_NOTE) or stage.has_session(item["name"])):
            continue
        try:
            info = mail_routing.inspect(email)
        except Exception as e:  # noqa: BLE001 - 查不成不挡流程，注册前还会再配一次
            ctx.log(f"  收信 {email}：没查成（{str(e)[:120]}）")
            continue
        if info["state"] == "blocked":
            problems.append(info["text"])
        elif info["state"] == "fixable":
            ctx.log(f"  收信：{info['text']} → 注册这个母号前会自动配好")
        elif info["state"] == "unknown":
            ctx.log(f"  收信：注意：{info['text']}")
    return problems


def register_mother(ctx, pctx, email: str, proxy: str) -> str:
    """第 1 步：母号身份建好、注册好（登录着）。返回身份名"""
    stage = _stage()
    name = stage.ensure_admin_identity(pctx, email, proxy)
    item = next((i for i in list_identities() if i["name"] == name), {}) or {}
    if not str(item.get("group") or "").strip():
        set_group(name, MOTHER_GROUP)
    registered = str(item.get("note") or "").strip().startswith(DONE_NOTE)
    if registered or stage.has_session(name):
        ctx.log(f"① 注册母号：{email} {'已经注册过' if registered else '浏览器里已经登录着'}，跳过")
        if not registered:
            set_note(name, f"{DONE_NOTE} · {time.strftime('%Y-%m-%d %H:%M')}")
        return name
    ctx.log(f"① 注册母号：{email}")
    set_note(name, RUNNING_NOTE)
    try:
        ctx.log(stage.stage_login(pctx))
    except TaskCancelled:
        raise
    except Exception as e:  # noqa: BLE001
        set_note(name, f"{FAIL_NOTE}：{str(e)[:80]}")
        raise RuntimeError(f"母号注册没成：{str(e)[:300]}") from e
    try:
        save_account(name, {**load_account(name), "mother": True, "registered_at": time.strftime("%Y-%m-%d %H:%M:%S")})
    except Exception as e:  # noqa: BLE001
        ctx.log(f"{email} 的账号配置没写进去（不影响后面）：{e}")
    set_note(name, f"{DONE_NOTE} · {time.strftime('%Y-%m-%d %H:%M')}")
    return name


def run(ctx):
    stage = _stage()
    flow = stage._flow()
    emails = stage.parse_emails(ctx.param("emails", ""))
    if not emails:
        raise ValueError("母号邮箱列表是空的")
    plan = flow.seat_plan(ctx)                       # 席位加起来不到 2 个在这里就报出来
    sso = str(ctx.param("join_mode", "sso") or "sso") == "sso"
    dry = bool(ctx.param("dry_run", False))
    want = max(0, int(ctx.param("count", 0) or 0))
    template = str(ctx.param("proxy_template", "") or "").strip()
    fixed = str(ctx.param("proxy_fixed", "") or "").strip()
    if fixed:
        from identity_store import normalize_proxy

        fixed = normalize_proxy(fixed) or ""         # 格式不对先报出来
        ctx.log(f"母号代理：用指定的那一条（{stage.proxy_label(fixed)}），这一批的母号都走它")
    elif template:
        random_proxy(template)                       # 模板格式不对先报出来
    pool = stage.parse_emails(ctx.param("member_emails", ""))

    todo, skipped = pick_mothers(ctx, emails, want, sso)
    ctx.log(f"母号邮箱 {len(emails)} 个：这次做 {len(todo)} 个" + (f"，跳过 {len(skipped)} 个" if skipped else ""))
    for line in skipped:
        ctx.log(f"  跳过 {line}")
    if not todo:
        return "没有要做的母号（列表里的都做完了，或者都被跳过了）"

    problems = preflight(ctx, plan, sso, len(todo))
    blocked = mail_check(ctx, todo)
    if dry:
        problems += blocked
        lines = "；".join(email for email, _ in todo)
        return (f"只查看：这次会做 {len(todo)} 个母号（{lines}）；"
                + ("配置齐了，可以开始" if not problems else "还缺：" + "；".join(problems)))
    if problems:
        raise RuntimeError("配置没齐，没有开始（也没有注册）：" + "；".join(problems))
    for line in blocked:            # 只影响那一个母号：到它的时候会停在注册前，别的母号照做
        ctx.log(f"  收信：❌ {line}")

    total, done, failed = len(todo), [], []
    for index, (email, domain) in enumerate(todo, 1):
        ctx.progress(total=total, done=len(done), failed=len(failed), team=index, teams=total, domain=domain,
                     label=email, pct=int((index - 1) * 100 / total))
        ctx.log(f"━━ 第 {index}/{total} 个母号：{email}（队伍域名 {domain}）━━")
        left = stage.payment_problems(plan)
        teams = stage.teams_of(domain)
        paid = bool(teams) and teams[-1].get("status") in stage.PAID_STATES
        if left and not paid:
            ctx.log(f"付款的条件不够了，整批停在这里：{'；'.join(left)}")
            failed.append(f"{email}（没开始：{left[0][:60]}）")
            break
        mine = [e for e in pool if stage.under(e, domain) and e != email]
        proxy = fixed or (random_proxy(template) if template else "")
        began = time.time()
        pctx = flow._Params(ctx, stage="auto", admin=email, domain=domain, proxy=proxy, proxy_force=bool(fixed),
                            member_emails="\n".join(mine), count=0, start=1, stop=11, phase="all",
                            pay_again=False, assume_sso=False, dry_run=False)
        try:
            name = register_mother(ctx, pctx, email, proxy)
            team = stage.ensure_team(pctx, domain, name)
            changed = not team.get("registered_at") or team.get("join_mode") != ("sso" if sso else "invite")
            team.setdefault("registered_at", time.strftime("%Y-%m-%d %H:%M:%S"))
            team["join_mode"] = "sso" if sso else "invite"
            if team.get("status") not in stage.PAID_STATES and team.get("seats") != plan:
                team["seats"], changed = dict(plan), True    # 还没付款的队伍：席位以这次填的为准
            if changed:
                stage.save_team(domain, team)
            ctx.log("② 建队付款 → ③ 配 SSO → ④ 成员进队" if sso else "② 建队付款 → ③ 成员用邀请链接进队（不配 SSO）")
            result = stage.stage_auto(pctx)
            ctx.log(f"✅ {email}：{result}")
            done.append(email)
        except TaskCancelled:
            raise
        except Exception as e:  # noqa: BLE001 - 一个母号没成不挡后面的
            reason = str(e).strip() or type(e).__name__
            ctx.log(f"❌ {email} 没做完：{reason[:400]}")
            held = next((i["name"] for i in list_identities()
                         if email in (i["name"].lower(), str(i.get("email") or "").lower())), "")
            if held and stage.taken_over(held, began):
                ctx.log("这个母号的浏览器已经按「人工介入」交给你了（有界面开着）：整批停在这里，不接着做下一个母号。"
                        "处理完原样再点一次「开始」，会在这个开着的窗口里从缺的那一段接着做")
                failed.append(f"{email}（人工介入，停在这里）")
                break
            failed.append(f"{email}（{reason[:80]}）")
            if CARD_STOP in reason:
                ctx.log("卡付不了款了，后面的母号也付不了，整批停在这里")
                break
    ctx.progress(total=total, done=len(done), failed=len(failed), pct=100, label=None, domain=None)
    summary = f"批量开队结束：做完 {len(done)} 队，没做完 {len(failed)} 个"
    rest = total - len(done) - len(failed)
    if rest > 0:
        summary += f"，没轮到 {rest} 个"
    if failed:
        summary += "：" + "；".join(failed[:5]) + ("…" if len(failed) > 5 else "") + "。原样再跑一次这份列表，会从各自缺的那一段接着做"
    return summary
