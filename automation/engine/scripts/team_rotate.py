"""团队轮换（常驻）：席位不一次占满就完事——谁的额度用完了就踢出去，换新人用 SSO 登录进来，一直转到进不了人为止。

全局脚本（GLOBAL = True）：不用勾选身份，面板里选中直接点「执行」，会一直跑到退出条件出现或者你点取消。
2026-12-05 用户定的流程（原话：「不一次性加入 谁用完了额度 就出去 换新人进来」）。
1~3 步要用管理员 / 成员的浏览器，只在要动手的时候做：刚启动、踢了人、有在队的成员哪个平台还没上架成功
（12-05 用户：「应该拉取3方用量数据 需要操作时才刷新管理员界面」）。平时每一轮只做 4、5 两步，只问平台、不碰浏览器：
    1. 拉团队现状：在管理员的浏览器里打开成员管理页，看现在谁在团队里、还空几个席位（team_roster；管理员窗口一直留着）。
       已经在团队里、记录里没有的补记成已加入；记录里已加入、实际不在团队里了的记成已离开。
    2. 已经在队里、但勾选的平台上还没上架的：补上架。
    3. 还有空席位：让新成员用 SSO 登录进团队（login_sso），接着上架，上架成功关窗口。
       2、3 两步就是「成员SSO登录进团队」那一套（team_members_join.join_members(sso=True)）。
    4. 从勾选的上架平台的接口读在队成员的用量（平台记的 5 小时、7 天两个窗口，platforms 的 AccountStatus.usage）。
       ccgateways 上的用量太久没更新就让平台强制刷新一次（超过 95% 是 1 分钟，没超过是 3 分钟；见 refreshed）。
    5. 5 小时或者 7 天用量超过阈值（默认 98%）的成员：**先不踢**，标成「等着被替换」（12-07 用户：「踢人流程优化一下
       到登录页面点击SSO前 才踢人」）。被踢的以后不再进来（「被踢的后面就不回来了」）；平台上那个号不处理（「平台不需要处理」）。
    6. 有人用满了就马上进下一轮补人：补上来的新成员走到登录页、马上要点「Continue with SSO」时停下（sso_gate），
       这时候才在管理员浏览器里踢掉一个等着被替换的（team_kick），腾出席位，新成员接着点 SSO 进团队。团队里本来就有空席位的先用空席位、
       不踢人；新成员在这之前出了问题就换下一个，用满的不会白踢；一个都没上来，用满的就不踢、留在团队里（这时候就是收尾）。
       没人用满就等「多久查一次」那么多秒再读用量。
什么时候退出（12-05 用户：「收尾的时候没处理好 在队成员满足退出条件后才停止 即使是管理员 也需要满足设置的大于98%才退出」
「不是收尾阶段不补人 而是不补人才进入收尾阶段」）：
    **补不了人才算收尾**，每次核对成员、补人的那一轮重新看：有空席位、有人可补就照常补；补不了人才记成收尾。
    收尾中照常每轮读用量，但**用满的不踢**（12-07 用户：「团队轮换收尾的逻辑会把跑完的踢掉 最后可以不踢掉」——
    收尾 = 补不了人，踢了席位空着也没人顶，白踢），留在团队里，只记一笔（member_status 里的 full_at）。
    在收尾、并且在队的成员都用满了（超过阈值）、顶上的管理员（如果顶上了）也超过了，才退出；退出时他们都还在团队里。
    不在收尾时照常踢：用满就踢、下一轮补人。收尾前已经踢掉的不受影响。
    补不了人（= 收尾）的情况：
    - 这次的 N 个新成员（参数 max_members）都进过队了（管理员也不顶上）；
    - 有空席位，但没有能用的成员了（备用用完、域名身份数到上限，新建不出来），管理员也顶不上；
    - 补的人用 SSO 登录成功但没进团队（席位满了 / JIT 没开）；进了团队没分到席位，管理员又顶不上
      （顶得上就让管理员顶上，接着轮换）。
    轮换自己退出（收尾完成和下面这几种）时关掉管理员窗口（12-07 用户：「退出后把管理员窗口也关闭了」）；手动取消、出意外的错不关。
    马上退出（这些情况等也等不出结果）：
    - 团队这个组织被封禁（12-05 用户最后定的：「成员封禁是换人 组织封禁是退出」）；
    - 踢人没成；
    - 连着几轮都核对不了团队成员（管理员登录失效之类）。
    换下一个成员接着做、不算补不了人：登录**之前**弹选图题、成员账号被封（移到 GG 分组）、
    登录**之后**（IdP 登录完回到 claude.ai）弹选图题（12-05 晚用户：「这个是有可用的成员就换下一个成员」）。
    没有下一个了，才落到上面的「没有能用的成员」。
哪一队：按域名找 config/domain_flow.json 里这个域名最近一支「已订阅」、SSO 配好了的队伍。
必须至少勾一个上架平台：用量是从平台读的，不上架就没有用量可看。
挂机（参数 afk，12-07）：收尾完成退出前，按 afk_params 那份参数再启动一次开team车（只开 1 队、新域名），
新的一队照样启动轮换、也挂机，一队接一队；别的退出方式不开。见 PARAMS 里 afk / afk_params 的说明和 afk_launch。
"""

import json
import re
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from identity_store import set_note

TITLE = "团队轮换（SSO 进人 → 上架 → 用量满了踢出 → 换新人；常驻）"
GLOBAL = True
# 按域名开多份：每次启动一个队伍，可以多次启动，同一个域名同时只跑一份（12-05 用户：「启动时只能启动一个 但是可以多次启动」）。
# 每一份的状态、进度在总览页 /rotate 上看（panel.py、rotate.html）；这里用 ctx.progress 把总览要显示的东西报上去
INSTANCE_PARAM = "domain"
PARAMS = [
    # recent / recent_from：输入框下面列出最近轮换过的 10 个域名，点一下连同那次的参数一起填上（12-05 用户：「新增最近运行的域名缓存
    # 方便下次快速运行」；panel.html 的 paramForm 认）。instances = 也从面板上各个域名的轮换状态里取（带着那次的参数、在跑的标出来）
    {"name": "domain", "group": "哪一队", "label": "队伍的域名（要已经订阅、配好 SSO）；填这一队里谁的邮箱也行，自动取 @ 后面的域名", "type": "text", "default": "", "required": True,
     "recent": 10, "recent_from": "instances", "domain_from_email": True},
    {"name": "interval", "group": "轮换", "label": "多久查一次用量（秒）", "type": "int", "default": 20, "min": 10,
     # live：运行中可以改（12-05 用户：「让多久查一次参数可以运行中修改」），总览页上改；正在等的那一次也按新的算
     "live": True,
     "hint": "这一轮没有人要踢时，等这么多秒再从头来一轮（核对成员 → 补上架 → 补人 → 查用量）；运行中可以在总览页上改"},
    {"name": "threshold", "group": "轮换", "label": "用量到百分之几就踢出", "type": "int", "default": 95, "min": 1, "max": 100,
     # live：运行中可以改（12-10：号在 95%~97% 不涨了，开着的那一份还是 98，只能停了重开），每一轮开头重新读
     "live": True,
     "hint": "5 小时用量或者 7 天用量，哪个到了都算（12-09 用户：「95 以上都可以踢」）；运行中可以在上号页上改"},
    # 手动换人（12-10 用户：「增加手动，强制踢席位，拉新席位的，按钮，进入下一轮」）：上号页上点「换下」/「全部换下」，
    # 写进这个 live 参数，值是「<请求编号>|<all 或者 逗号隔开的成员邮箱>」。脚本每次读用量前、等的时候都看一眼，
    # 编号没处理过的就把点到的人标成「等着被替换」，走的还是那条路：备用成员走到点 SSO 之前才踢、腾席位。
    # 还可以写「<编号>|top:3」= 换下用量最高的 3 个
    {"name": "swap_now", "type": "text", "default": "", "hidden": True, "live": True, "label": "手动换下"},
    {"name": "ccmax_s1", "group": "上架", "per_account": "s1", "label": "上架到 ccmax S1（用量也从它读）", "type": "bool", "default": False},
    {"name": "suphive", "group": "上架", "label": "上架到 suphive（用量也从它读）", "type": "bool", "default": False},
    {"name": "suphive_pool", "group": "上架", "show_when": {"suphive": True}, "label": "suphive 上架到哪个池子", "type": "select", "default": "",
     "options": [["", "默认（config/secrets.ini 里指定的；没指定就是平台上第一个）"]], "options_from": "suphive_pools", "remember": True},
    {"name": "ccgateways", "group": "上架", "label": "上架到 ccgateways", "type": "bool", "default": False},
    {"name": "distill5", "group": "上架", "label": "上架到 D5", "type": "bool", "default": False},
    {"name": "tmdapi", "group": "上架", "label": "上架到 tmdapi（用量也从它读）", "type": "bool", "default": False},
    {"name": "max_members", "group": "轮换", "label": "这次最多用几个新成员（0 = 不限）", "type": "int", "default": 7, "min": 0,
     "hint": "只算这次启动后新进队的。到了这个数就进入收尾：不再补新人（管理员也不顶上），"
             "等在队的成员和顶上的管理员都用满（收尾中用满的不踢、留在团队里）后退出"},
    {"name": "replace_dead", "group": "轮换", "type": "bool", "default": True,
     "label": "平台上已经不能用的号（封禁、授权 / 订阅失效）也当成跑完了，换下一个",
     "hint": "不勾 = 只看用量百分比；号在平台上停了、用量不再涨的话会一直占着席位"},
    {"name": "admin_last", "group": "轮换", "type": "bool", "default": True,
     "label": "域名身份到上限、没有成员可换时，管理员自己顶上（席位改回来 → 上架；管理员不会被踢）"},
    {"name": "rebuild_old", "group": "登录前", "label": "老号（分组「自动注册…」）登录前先重建浏览器换指纹（原浏览器的 Cookie 不能恢复）",
     "type": "bool", "default": True},
    {"name": "clear_data", "group": "登录前", "label": "登录前先清浏览器数据", "type": "bool", "default": True},
    {"name": "parallel", "group": "成员", "label": "成员同时做（同时开的窗口数 = 还空着的席位数）；不勾 = 一个一个做", "type": "bool", "default": True},
    # 挂机（12-07 用户：「团队轮换新增挂机模式 轮换结束后把开team启动起来 需要参数一致」；只有收尾完成才接着开、不设上限、
    # 每结束一队补 1 队；开关「不放在参数面板 放到/rotate这个页面」）。两个都是 hidden：弹框里不显示。
    # afk：开关，live = 运行中在 /rotate 页上勾 / 不勾（走「运行中改参数」），收尾完成那一刻读到勾着才接着开。
    # afk_params：再开team车用的参数（JSON）。手动启动的轮换不带它 = 启动时取开team车最近一次执行的参数；挂机接着开的开team车
    # 启动轮换时把自己这一次的参数带进来。启动时就定下来（套上 override），报给 /rotate 页预览，运行中不变。
    # override 是「参数一致」里必须改掉的几项（不改会出事）：只开 1 队；域名随机（一个域名只做一个 team）；不接着做中断的那一队、
    # 不指定管理员；成员代理用池子里现在的（原样带回旧文本 + member_proxies_sync 会把池子整份换回当时的样子，后来加的代理就没了）；
    # 不是只查看；一定配置 SSO + 启动团队轮换，rotate_afk 让新的那一队也挂机（一队接一队）。脚本里读的是同一份（AFK_OVERRIDE）
    {"name": "afk", "type": "bool", "default": False, "hidden": True, "live": True,
     "label": "挂机（收尾完成后自动再开一队）"},
    {"name": "afk_params", "type": "text", "default": "", "hidden": True,
     "label": "（内部）挂机再开team车用的参数（JSON；空 = 开team车最近一次执行的参数）",
     "override": {"teams": 1, "domain": "", "resume": "", "admin": "", "admin_first": "", "start": 1, "stop": 0,
                  "member_proxies": "", "member_proxies_sync": False, "dry_run": False,
                  "join_mode": "sso", "rotate": True, "rotate_afk": True}},
    {"name": "dry_run", "group": "其它", "label": "只查看：列出这一队的记录和平台上的用量，不开浏览器、不踢人", "type": "bool", "default": True},
    # 套件的上号页带过来的成员代理模板（开队时给成员指定的那一条；带账号密码，不显示）。空 = 成员按自己现有的代理设置走
    {"name": "member_proxy", "type": "text", "default": "", "hidden": True, "label": "（内部）成员代理模板"},
]

AFK_OVERRIDE = next(p for p in PARAMS if p["name"] == "afk_params")["override"]
AFK_WAIT = 30                  # 挂机：开team车正在跑，隔这么多秒再看一次能不能启动


def afk_fill_params(text: str) -> dict:
    """挂机再开team车用的参数：弹框里那份 JSON（留空 = 开team车最近一次执行的参数），再套一遍 AFK_OVERRIDE
    （弹框里改过也一样：那几项不改会出事，见 PARAMS 里的说明）。写得不对抛 ValueError"""
    text = str(text or "").strip()
    if text:
        try:
            got = json.loads(text)
        except ValueError as e:
            raise ValueError(f"挂机的开team车参数不是合法的 JSON：{e}") from None
        if not isinstance(got, dict):
            raise ValueError("挂机的开team车参数要是 {参数名: 值} 这种 JSON")
    else:
        import task_runner
        got = dict((task_runner.global_status("domain_fill") or {}).get("params") or {})
    return {**got, **AFK_OVERRIDE}


def afk_summary(params: dict) -> str:
    """挂机参数里要紧的几项，一句话（日志里看得出下一队会怎么开）"""
    on = [k for k in ("ccmax_s1", "suphive", "ccgateways", "distill5", "tmdapi") if params.get(k)] + \
         [k for k, v in params.items() if k.startswith("ccmax_s1__") and v]
    return (f"开通席位 高级 {params.get('seats', '默认')} + 标准 {params.get('seats_standard', '默认')}，"
            f"升级到 高级 {params.get('upgrade_premium', '默认')} + 标准 {params.get('upgrade_standard', '默认')}；"
            f"上架 {'、'.join(on) or '没勾'}；Console 额度 {'买 $' + str(params.get('console_amount')) if params.get('console_credits') else '不买'}；"
            f"轮换 每 {params.get('rotate_interval', '默认')} 秒查、超过 {params.get('rotate_threshold', '默认')}% 踢、"
            f"最多 {params.get('rotate_max', '默认')} 个新成员；共 {len(params)} 项参数（没写的用开team车的默认值）")


def afk_launch(ctx, log, board, params: dict) -> str:
    """收尾完成后再启动开team车（全局脚本 domain_fill，同一时间只能跑一份）：正在跑就每 AFK_WAIT 秒再试，直到启动起来。
    等的时候点取消就停（不开）。返回一句结果"""
    import task_runner

    waited = 0.0
    while True:
        try:
            task_runner.start_global_job("domain_fill", params, services=getattr(ctx, "_services", None))
        except RuntimeError as e:
            if "还在执行" not in str(e):
                raise
            if not waited:
                log(f"挂机：开team车正在跑，等它跑完再启动（每 {AFK_WAIT} 秒看一次；点取消就不开了）")
            board("挂机：等开team车空出来再开下一队")
            ctx.sleep(AFK_WAIT, AFK_WAIT + 5)
            waited += AFK_WAIT
            continue
        text = "挂机：已启动开team车开下一队" + (f"（等了约 {waited / 60:.0f} 分钟）" if waited >= 60 else "")
        log(f"{text}；{afk_summary(params)}")
        return text


KICKED_NOTE = "成员·已踢出"     # 用量满了被踢出团队的成员的备注（domain_fill.USED_NOTES 里有它：以后不会再被选中）
MIN_INTERVAL = 10             # 「多久查一次」最短这么多秒（原来是 30；12-05 用户要设 10 秒，改成 10。PARAMS 里的 min、rotate.html 里也是这个数）
REFRESH_HIGH = 95              # 用量超过这个百分数：REFRESH_HIGH_AFTER 秒没更新就让平台强制刷新；没超过：REFRESH_LOW_AFTER 秒（12-05 用户定）
REFRESH_HIGH_AFTER = 60
REFRESH_LOW_AFTER = 180
ONBOARD_RETRY = 300            # 一个平台上架没成，隔这么多秒才再试一次（不然每一轮都去刷管理员页面、再撞一次）
ROSTER_FAILS = 3            # 连着这么多轮核对不了团队成员就退出
KICK_SETTLE = 2             # 新成员点 SSO 之前踢掉用满的，踢掉后等这么多秒再放行（12-07 用户：「踢掉后等待2秒」）
# 用量日志（12-06 用户嫌刷屏：「优化一下这个日志输出」）：在队的人合成一行；比上次记的变了 USAGE_STEP 个点以上才再记，
# 哪一项到了 USAGE_NEAR 以上每变 1 个点都记；数字一直没怎么变也每 USAGE_HEARTBEAT 秒记一行；核对成员那一轮照常记
USAGE_STEP = 5
USAGE_NEAR = 90
USAGE_HEARTBEAT = 600


def refreshed(platform, acc, label: str, watch: dict, log):
    """平台上这个号的用量太久没更新，就让平台现在去取一次（platform.refresh_usage，现在只有 ccgateways 那一套后台有）。
    12-05 用户定：「如果使用量大于95%且1分钟用量没有更新 可以用这个接口强制刷新 小于95%时且3分钟没变化才刷新」。
    用量 = 5 小时、7 天里大的那个。多久没更新：平台给了取用量的时间（usage["updated"]）就按它算，没给就按这里看到数字
    上一次变化的时间算；这里刚刷新过的，从刷新那一刻重新算。返回这一轮该用的用量；不用刷新、没刷成返回 None（用列表里的）。
    刷新接口只把新数字回给调用的人，账号列表里记的那份不一定跟着变（12-05 实测：刷新回 64%，随后列表里还是 62%、
    更新时间也还是 5 分钟前），所以刷新回来的数字这里留着：列表里那份比它旧的时候，接着用刷新回来的。
    watch：{(平台显示名, 账号): {"sig": 上次看到的数字, "since": 数字上次变化的时间, "refreshed": 上次刷新的时间,
    "fresh": 上次刷新回来的用量}}，跨轮次留着"""
    usage, now = acc.usage, time.time()
    seen = watch.setdefault((label, acc.account_id), {"sig": None, "since": now, "refreshed": 0, "fresh": None})
    kept = seen["fresh"] if seen["fresh"] and (usage.get("updated") or 0) < seen["refreshed"] else None
    usage = kept or usage
    sig = tuple((usage.get(key) or {}).get("pct") for key in ("five", "week"))
    if seen["sig"] != sig:
        seen["sig"], seen["since"] = sig, now
    top = max((v for v in sig if v is not None), default=None)
    if top is None:
        return kept
    idle = now - max(usage.get("updated") or seen["since"], seen["refreshed"])
    limit = REFRESH_HIGH_AFTER if top > REFRESH_HIGH else REFRESH_LOW_AFTER
    if idle < limit:
        return kept
    seen["refreshed"] = now
    who = (acc.emails[0] if acc.emails else acc.account_id).split("@")[0]
    try:
        fresh = platform.refresh_usage(acc)
    except Exception as e:
        if type(e).__name__ == "TaskCancelled":
            raise
        log(f"  {who}：{label} 上的用量 {idle:.0f} 秒没更新，让平台刷新没成：{str(e)[:120]}")
        return kept
    new = tuple((fresh.get(key) or {}).get("pct") for key in ("five", "week"))
    show = lambda pair: " / ".join("没数据" if v is None else f"{v:g}%" for v in pair)
    if new != sig:          # 刷新了数字没变的不记（12-06：日志太密）；没刷成的上面照记
        log(f"  {who}：{label} 上的用量 {idle:.0f} 秒没更新（{show(sig)}），让平台刷新了一次，变成 {show(new)}")
    if new != sig:
        seen["sig"], seen["since"] = new, now
    seen["fresh"] = fresh
    return fresh


def usage_of(targets: list, names: list, log, watch: dict = None, money: dict = None, also=()) -> dict:
    """从勾选的平台读这些成员的用量：{成员: {"five": 百分比或 None, "week": 百分比或 None, "from": 平台显示名}}。
    一个成员在几个平台上都有就各项取大的。平台读不了只记一笔（那个平台这一轮就没数据），读不到的成员不在结果里。
    watch：给了（正式轮换时）就顺带看用量是不是太久没更新，是就让平台刷新（见 refreshed）；不给（只查看）就只读不刷新。
    money：给了就顺带把这些成员、再加上 also 里的（已经不在队的、等着踢的）在各平台上的账号和金额填进去（只读、不刷新）：
    {成员: {平台显示名: {"id": 平台上的账号 ID, "money": [[名字, 文字], …]}}}。12-07 用户：「把账号在上架平台的金额也拉取回去显示」"""
    import platforms

    want = {n.lower(): n for n in names}
    others = {n.lower(): n for n in also if n and n.lower() not in want}
    out = {}
    gone, alive = {}, set()     # 平台判了死号的 {成员: {平台显示名: (哪一种, 原因)}}；在哪个平台上还有能用的号的成员
    for platform, label in targets:
        try:
            handle = platforms.get(platform)
            accounts = handle.list_accounts()
        except Exception as e:
            if type(e).__name__ == "TaskCancelled":
                raise
            log(f"{label} 的用量这一轮没读到：{str(e)[:120]}")
            continue
        for acc in accounts:
            name = next((want[e] for e in acc.emails if e in want), None)
            who = name or next((others[e] for e in acc.emails if e in others), None)
            if money is not None and who:
                # 同一个平台上有两个号（一个已归档）：用没归档的那个
                if not acc.archived or label not in money.get(who, {}):
                    money.setdefault(who, {})[label] = {"id": acc.account_id, "money": list(acc.money or []),
                                                        "archived": bool(acc.archived)}
            if acc.archived or name is None:
                continue
            if getattr(acc, "dead", ""):
                gone.setdefault(name, {})[label] = (getattr(acc, "dead_kind", ""), acc.dead)
                out.setdefault(name, {"five": None, "week": None, "from": label})
            else:
                alive.add(name)
            if not acc.usage:
                continue
            if watch is not None and hasattr(handle, "refresh_usage"):
                acc.usage = refreshed(handle, acc, label, watch, log) or acc.usage
            item = out.setdefault(name, {"five": None, "week": None, "from": label})
            for key in ("five", "week"):
                pct = (acc.usage.get(key) or {}).get("pct")
                if pct is not None and (item[key] is None or pct > item[key]):
                    item[key], item["from"] = pct, label
    # 平台说这个号不能再用了（2026-12-09 用户：「自动检测，跑完了，换席位」；当天 tmdapi 上 10 个号全是这样停的，
    # 用量停在 0%~96%，光看用量永远等不到）：号被封了，哪个平台报的都算；只是授权 / 订阅失效的，要它在别的平台上也没有能用的号才算
    for name, marks in gone.items():
        banned = next(((label, why) for label, (kind, why) in marks.items() if kind == "banned"), None)
        if banned or name not in alive:
            label, why = banned or next((label, why) for label, (_, why) in marks.items())
            out[name]["dead"] = f"{label}：{why}"
    return out


def usage_text(item: dict) -> str:
    show = lambda v: "没数据" if v is None else f"{v:g}%"
    return f"5 小时 {show(item.get('five'))}、7 天 {show(item.get('week'))}" + ("、平台上已停用" if item.get("dead") else "")


def _pct(v) -> str:
    """日志里的百分数：USAGE_NEAR 以下取整（平台列表和刷新接口精度不一样，11% / 10.2% 来回跳），以上照原样"""
    return "没数据" if v is None else (f"{v:g}%" if v >= USAGE_NEAR else f"{v:.0f}%")


def usage_line(people: list, usage: dict, last: dict) -> str:
    """在队的人合成一行用量日志，离踢出最近的排前面。people：[(邮箱, 是不是管理员)]；last：上次记日志时的 {邮箱: (5 小时, 7 天)}，
    用来标「比上次记的涨了多少」。例：用量 5 小时 / 7 天（ccgateways）：grace.r 79% / 13%（+6），sharon62 64% / 11%"""
    top = lambda name: max((v for v in (usage.get(name) or {}).values() if isinstance(v, (int, float))), default=-1)
    sources = {usage[n]["from"] for n, _ in people if n in usage}
    parts = []
    for name, is_admin in sorted(people, key=lambda p: -top(p[0])):
        who = name.split("@")[0] + ("（管理员，不踢）" if is_admin else "")
        if name not in usage:
            parts.append(f"{who} 没读到用量")
            continue
        item = usage[name]
        text = f"{who} {_pct(item.get('five'))} / {_pct(item.get('week'))}"
        before = (last.get(name) or (None, None))[0]
        if before is not None and item.get("five") is not None and round(item["five"] - before) >= 1:
            text += f"（+{round(item['five'] - before)}）"
        if len(sources) > 1:
            text += f"（{item['from']}）"
        parts.append(text)
    head = "用量 5 小时 / 7 天" + (f"（{next(iter(sources))}）" if len(sources) == 1 else "")
    return f"{head}：" + ("，".join(parts) if parts else "没有在队的人")


def usage_worth_logging(people: list, usage: dict, last: dict) -> bool:
    """这一轮的用量值不值得记一行（不算核对成员那一轮、心跳，那两种调用方自己判断）：
    人变了、有没有数据变了、哪一项比上次记的变了 USAGE_STEP 个点以上，或者到了 USAGE_NEAR 以上、变了 1 个点以上"""
    if {n for n, _ in people} != set(last):
        return True
    for name, _ in people:
        now = tuple((usage.get(name) or {}).get(key) for key in ("five", "week")) if name in usage else None
        before = last.get(name)
        if (now is None) != (before is None):
            return True
        for a, b in zip(now or (), before or ()):
            if (a is None) != (b is None):
                return True
            if a is None:
                continue
            if abs(a - b) >= USAGE_STEP or (max(a, b) >= USAGE_NEAR and abs(a - b) >= 1):
                return True
    return False


def over_limit(item: dict, threshold: float) -> str:
    """超了返回一句原因，没超返回 ''"""
    hit = [f"{label} {item[key]:g}%" for key, label in (("five", "5 小时用量"), ("week", "7 天用量"))
           if item.get(key) is not None and item[key] >= threshold]
    if item.get("dead"):
        hit.append(f"{DEAD_MARK}（{item['dead']}）")
    return "、".join(hit)


DEAD_MARK = "在平台上已经不能用了"


def past(why: str, threshold: float) -> str:
    """日志里接在 over_limit 的原因后面的那半句：用量到了的写「，到了 95%」，只是平台停用的不写"""
    return f"，到了 {threshold:g}%" if "用量" in why else ""


def account_of(message) -> str:
    """上架结果那句话里的平台账号（「已上架到小川总（账号 79274，状态 正常）」→ 79274）；没有返回 ''"""
    found = re.search(r"账号 (?!会话)([\w-]+)", str(message or ""))      # 「账号 会话 1a2b3c4d」是还没有账号 ID（suphive 上架中）
    return found.group(1) if found else ""


def onboard_view(info: dict, labels: dict, found: dict = None) -> tuple:
    """一个成员在各平台上的上架情况，给总览页用：({平台显示名: 上架成功没有}, {平台显示名: 平台上的账号})。
    这次勾选的平台都列出来（没上架的是 False）；记录里有、这次没勾的平台（以前上架的）也带上。
    found：读用量时在平台上对上的 {平台显示名: {"id": 账号 ID, …}}（usage_of 的 money 里这个人的那份），有就用它的账号 ID——
    上架结果那句话里不一定有真的账号 ID（suphive 上架完成前只有「会话 xxxx」，12-07 总览页上显示成了「会话」）"""
    record, found = info.get("onboard") or {}, found or {}
    done, accounts = {}, {}
    for platform in list(labels) + [p for p in record if p not in labels]:
        label, one = labels.get(platform, platform), record.get(platform) or {}
        done[label] = bool(one.get("ok"))
        if (found.get(label) or {}).get("id"):
            accounts[label] = found[label]["id"]
        elif one.get("ok") and account_of(one.get("message")):
            accounts[label] = account_of(one.get("message"))
    return done, accounts


def adopt_added(team: dict, disk: dict) -> list:
    """上号运行中在页面上点了「增加成员」：新加的人只写在记录里，这边内存里的那一份没有，原样写回去会把它们冲掉
    （2026-12-09 第一次真跑时发现的）。把记录里多出来的名单 / 备用接过来，返回新接过来的备用"""
    mine = set(team.get("members") or []) | set(team.get("spare_members") or [])
    added = [m for m in disk.get("spare_members") or [] if isinstance(m, str) and m not in mine]
    if added:
        team["spare_members"] = list(team.get("spare_members") or []) + added
        if disk.get("idp_users"):
            team["idp_users"] = disk["idp_users"]
    listed = list(team.get("member_list") or [])
    more = [e for e in disk.get("member_list") or [] if e not in listed]
    if more:
        team["member_list"] = listed + more
    return added


def money_view(found: dict) -> dict:
    """总览页上一个人在各平台的金额：{平台显示名: [[名字, 文字], …]}，没有金额的平台不带"""
    return {label: one["money"] for label, one in (found or {}).items() if one.get("money")}


def run(ctx):
    import domain_fill as flow
    import team_members_join as tm

    domain = str(ctx.param("domain") or "").strip().lower().rsplit("@", 1)[-1].strip()      # 填邮箱也行：取 @ 后面的域名

    def every() -> int:
        """多久查一次（秒）。每次用都重新读：运行中可以改"""
        try:
            return max(MIN_INTERVAL, int(ctx.param("interval", 20) or 20))
        except (TypeError, ValueError):
            return 180
    interval = every()

    def limit_now() -> float:
        """踢人的门槛。每一轮开头重新读：运行中可以改"""
        try:
            return min(100.0, max(1.0, float(ctx.param("threshold", 95) or 95)))
        except (TypeError, ValueError):
            return 95.0
    threshold = limit_now()
    swap_seen = {"id": str(ctx.param("swap_now", "") or "")}     # 启动时就带着的不算（上一份留下的）

    def swap_pending() -> bool:
        return str(ctx.param("swap_now", "") or "") not in ("", swap_seen["id"])

    def swap_take() -> list:
        """页面上新点的「换下」：返回要换的人（["all"] 或者邮箱 / 邮箱 @ 前面那段），没有新的返回 []"""
        value = str(ctx.param("swap_now", "") or "")
        if value in ("", swap_seen["id"]):
            return []
        swap_seen["id"] = value
        return [n.strip().lower() for n in value.split("|", 1)[-1].split(",") if n.strip()]
    all_teams = (tm.load_record().get(domain) or {}).get("teams") or []
    index = max((i for i, t in enumerate(all_teams) if t.get("status") == "subscribed"), default=-1)
    if index < 0:
        raise RuntimeError(f"{domain} 没有已订阅的队伍（config/domain_flow.json 里找不到）")
    team = all_teams[index]

    def save() -> None:
        """只把这一队写回记录：几个队伍同时在轮换（各是一份任务），不能拿整份记录覆盖回去，会冲掉别的队伍刚写的。
        拿着记录的锁重新读一遍，只换这个域名的这一队"""
        with flow.record_lock():
            teams = (flow.load_record().get(domain) or {}).get("teams") or []
            if index < len(teams) and teams[index].get("admin") == team.get("admin"):
                adopt_added(team, teams[index])      # 运行中「增加成员」加进来的备用：先接过来，别冲掉
                teams[index] = team
                flow.save_record(domain, {"teams": teams})

    def pull_added() -> list:
        """看记录里有没有运行中新加的备用成员（页面上点的「增加成员」），有就接过来。返回新接过来的"""
        with flow.record_lock():
            teams = (flow.load_record().get(domain) or {}).get("teams") or []
            if index < len(teams) and teams[index].get("admin") == team.get("admin"):
                return adopt_added(team, teams[index])
        return []
    if not tm.sso_team(team):
        raise RuntimeError(f"{domain} 这一队的记录里没有配好的 SSO：轮换靠成员用 SSO 登录进团队，这一队用不了")
    targets = tm.onboard_targets(ctx)
    if not targets:
        raise RuntimeError("至少勾一个上架平台：用量是从上架平台读的，不上架就没有用量可看")
    status = team.setdefault("member_status", {})
    members = lambda: list(team.get("members") or [])
    joined = lambda: [m for m in members() if (status.get(m) or {}).get("state") == "joined"]
    ctx.log(f"队伍：管理员 {team.get('admin')}，组织 {team.get('org')}；记录里在队 {len(joined())} 个；"
            f"每 {interval} 秒查一次用量，5 小时或 7 天到 {threshold:g}% 就踢出；"
            f"上架到 {'、'.join(label for _, label in targets)}")
    # 挂机：开关在 /rotate 页上，运行中随时勾 / 不勾（afk 是 live 参数，每次用都重新读）。再开team车的参数一开始就定下来、
    # 核对好（写错了现在就报，不要等收尾完了才发现），报给 /rotate 页预览；没勾也先定下来，中途勾上就用这一份
    afk = lambda: bool(ctx.param("afk", False))
    afk_params = afk_fill_params(ctx.param("afk_params", ""))
    ctx.log(("挂机已开" if afk() else "挂机没开（可以在 /rotate 页上随时打开）")
            + f"：收尾完成后再开team车会用的参数——{afk_summary(afk_params)}")

    if ctx.param("dry_run", True):
        usage = usage_of(targets, joined(), ctx.log)
        for name in members():
            info = status.get(name) or {}
            ctx.log(f"  {name}：{info.get('state') or '还没做'}"
                    + (f"；{usage_text(usage[name])}（{usage[name]['from']}）" if name in usage else "")
                    + (f"；该踢了（{over_limit(usage[name], threshold)}）" if name in usage and over_limit(usage[name], threshold) else ""))
        return (f"只查看：{len(members())} 个成员，记录里在队 {len(joined())} 个，平台上读到用量的 {len(usage)} 个；"
                f"正式执行时每一轮会先在管理员的浏览器里核对团队成员；没有开浏览器、没有踢人")

    tm.check_platforms(targets, ctx)
    try:
        import team_stage
    except ImportError:
        team_stage = None
    if team_stage is not None and team.get("admin"):
        # 母号在本地的登录掉了就先登录：第一步核对成员、后面踢人都在母号的浏览器里做
        team_stage.relogin_admin(ctx, team["admin"])
    proxy_tpl = str(ctx.param("member_proxy", "") or "").strip()
    replace_dead = bool(ctx.param("replace_dead", True))
    if not team.get("member_proxy_at") and not team.get("member_proxies"):
        import team_member_proxy
        try:
            team_member_proxy.prepare_team(team, ctx.log, hosts=0)      # 成员的本地代理还没写过：现在写（纯本地）
            save()
        except Exception as e:
            # 这台机器没配「源代理 + 子域名」那一套（[proxy_subdomain]）：成员按自己现有的代理设置走，不拦
            # （套件里成员的代理是开队时指定的；上架用的代理看平台，tmdapi 自己有 IP 库）
            if type(e).__name__ != "ProxySubdomainError":
                raise
            ctx.log(f"成员的本地代理没写（{str(e)[:120]}）：按成员自己现有的代理设置走")
    out = flow.RunLog(ctx, f"rotate_{domain}")
    flow.show_progress(ctx, teams=1, team=1, asteps=0, domain=domain, stage="member", label="团队轮换")
    kicked_total, joined_total, fails, round_no = [], set(), 0, 0

    def add_from_spare(count: int) -> list:
        """补人：从这一队的备用里拿（按名单开的队伍，备用是「增加成员」提前建好的，SSO 用户也建好了）；老的队伍照原来的新建身份。
        这台机器没配「源代理 + 子域名」那一套时，补位的人已经排进成员了、只是没有源代理可写：照常接着做"""
        pull_added()
        before = list(team.get("members") or [])
        try:
            return flow.add_members(ctx, out, domain, team, count)
        except Exception as e:
            if type(e).__name__ != "ProxySubdomainError":
                raise
            added = [m for m in team.get("members") or [] if m not in before]
            out.log(f"补位成员的本地代理没写（{str(e)[:120]}）：按成员自己现有的代理设置走，补了 {len(added)} 个")
            return added
    # 这次最多用几个新成员（参数 max_members，0 = 不限）。只算这次启动后新进队的，启动前已经在队的不算
    try:
        limit = max(0, int(ctx.param("max_members", 7) or 0))
    except (TypeError, ValueError):
        limit = 0
    quota_left = lambda: None if not limit else max(0, limit - len(joined_total))
    last_usage = {}
    last_money = {}     # 上一次读用量时顺带读到的平台账号和金额（usage_of 的 money），总览页显示
    watch = {}          # 各平台上各个号的用量上次什么时候变的、什么时候刷新过（refreshed 用）
    # 收尾（12-05 用户：「在队成员满足退出条件后才停止 即使是管理员 也需要满足设置的大于98%才退出」
    # 「不是收尾阶段不补人 而是不补人才进入收尾阶段」）：每次核对成员、补人的那一轮，补不了人（有空席位却没人可补、
    # 新成员额度用完、补的人进不了团队）就记下原因 = 在收尾；下一次核对时能补上人了就不在收尾了。
    # 收尾中照常读用量，用满的不踢（12-07）；在队的都用满了才退出（见 finished）
    closing = {"why": ""}

    def board(phase: str, **more) -> None:
        """把总览页要显示的东西报上去：第几轮、在做什么、在队的人和各自的用量、累计进队 / 踢出几个"""
        labels = dict(targets)
        people, history = [], []
        for name in joined():
            info, use = status.get(name) or {}, last_usage.get(name) or {}
            done, accounts = onboard_view(info, labels, last_money.get(name))
            people.append({"name": name, "seat": info.get("seat") or "", "five": use.get("five"), "week": use.get("week"),
                           "from": use.get("from") or "", "onboard": done, "accounts": accounts, "at": info.get("at") or "",
                           "money": money_view(last_money.get(name)), "dead": use.get("dead") or use.get("dead_seen") or ""})
        for name in members():      # 用满了、等新成员点 SSO 之前再踢的：还在团队里，也列出来、标出来
            info = status.get(name) or {}
            if info.get("state") != tm.LEAVING:
                continue
            use, done = last_usage.get(name) or info.get("usage") or {}, onboard_view(info, labels, last_money.get(name))
            people.append({"name": name, "seat": info.get("seat") or "", "five": use.get("five"), "week": use.get("week"),
                           "from": use.get("from") or "", "onboard": done[0], "accounts": done[1], "at": info.get("at") or "",
                           "leaving": True, "money": money_view(last_money.get(name))})
        if (team.get("admin_member") or {}).get("state") == "joined":      # 管理员自己顶上了：也列在在队的人里，标出来
            info, use = team["admin_member"], last_usage.get(team.get("admin")) or {}
            done, accounts = onboard_view(info, labels, last_money.get(team.get("admin")))
            people.append({"name": team.get("admin"), "seat": info.get("seat") or "", "five": use.get("five"), "week": use.get("week"),
                           "from": use.get("from") or "", "onboard": done, "accounts": accounts, "at": info.get("at") or "", "admin": True,
                           "money": money_view(last_money.get(team.get("admin")))})
        # 以前在这一队里、现在不在了的（被踢出的、自己不在了的）：它们上架到平台的账号还在平台上，总览页上也要看得到
        # （12-05 用户：「历史上架的账号也显示出来」）
        for name in members():
            info = status.get(name) or {}
            if info.get("state") not in tm.OUT_STATES:
                continue
            done, accounts = onboard_view(info, labels, last_money.get(name))
            use = info.get("usage") or {}
            history.append({"name": name, "state": info.get("state"), "at": info.get("at") or "",
                            "out_at": info.get("kicked_at") or info.get("left_at") or "", "why": info.get("why") or "",
                            "five": use.get("five"), "week": use.get("week"), "onboard": done, "accounts": accounts,
                            "money": money_view(last_money.get(name))})
        history.sort(key=lambda x: x["out_at"], reverse=True)
        waiting = [m for m in members() if m not in status]        # 排进成员、还没轮到登录的
        ctx.progress(spare=len(team.get("spare_members") or []) + len(waiting), listed=len(members()) + len(team.get("spare_members") or []))
        ctx.progress(domain=domain, run_log=str(out.path), round=round_no, phase=phase, people=people, history=history,
                     joined_total=len(joined_total), kicked_total=len(kicked_total), interval=every(), threshold=threshold,
                     max_members=limit, closing=closing["why"] or None,
                     afk=afk(), afk_params=afk_params, afk_summary=afk_summary(afk_params),
                     admin=team.get("admin"), platforms=[label for _, label in targets], **more)

    def wait(phase: str) -> None:
        """等「多久查一次」那么多秒。等的中途这个参数被改了，就按新的算（从开始等的那一刻起算，改短了可能马上就到）"""
        start, seconds = time.time(), every()
        board(phase, next_check=start + seconds)
        while (left := start + seconds - time.time()) > 0:
            ctx.sleep(min(2.0, left), min(2.0, left))
            if swap_pending() or limit_now() != threshold:
                return      # 页面上点了「换下」或者改了门槛：不等了，马上进下一轮
            if every() != seconds:
                out.log(f"多久查一次改了：{seconds} 秒 → {every()} 秒")
                seconds = every()
                board(phase, next_check=start + seconds)

    # ---- 管理员自己顶上（12-05 用户：「到达9人上限时 管理员自己本身也可以上 把席位改回来 上架」）----
    # 域名下的身份到上限、新建不出成员了，还有空席位：管理员把自己的席位从无席位改回来（team_admin_unseat，seat=premium），
    # 再像成员一样上架到勾选的平台。管理员不在 team["members"] 里（核对成员时管理员本来就不算成员），单独记在
    # team["admin_member"]，样子和 member_status 里的一项一样。管理员不会被踢：它用满了就留着，额度到点自己恢复
    admin = team.get("admin") or ""
    admin_info = lambda: team.get("admin_member") or {}
    admin_in = lambda: admin_info().get("state") == "joined"
    at_limit = lambda: len(flow.counted(flow.list_identities(), domain)) >= flow.DOMAIN_MAX
    if admin_in() and str(admin_info().get("seat") or "").strip().lower() in tm.NO_SEAT:
        # 记成「管理员已顶上」但没记下席位：12-05 第一次真跑留下的错记录（席位其实没改成）。当成还没顶上，上架记录留着
        out.log("记录里管理员标着已顶上、但没有席位：当成还没顶上，需要时重新改席位")
        team["admin_member"] = {"onboard": admin_info().get("onboard") or {}}
        save()

    def admin_onboard() -> None:
        """管理员上架到勾选的平台里还没成的那些。和成员上架是同一套（team_members_join.join_members 里的 onboard_one）：
        子域名从这一队拿（没有就向接口要一个），代理写到身份目录的文件里交给 team_onboard；多带一个 org，指定给团队这个组织授权"""
        import team_member_proxy
        import team_onboard
        from identity_store import identity_dir

        record = team.setdefault("admin_member", {}).setdefault("onboard", {})
        for k, (platform, label) in enumerate(targets):
            if (record.get(platform) or {}).get("ok"):
                continue
            slot = tm.host_slot(targets, platform)
            result = {"ok": False, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
            swapped = False
            while True:
                try:
                    host = team_member_proxy.host_for(team, admin, slot)
                    if not host:
                        try:
                            team_member_proxy.add_hosts(team, 1, out.log)
                        except Exception as e:
                            if type(e).__name__ == "TaskCancelled" or not tm.flow_proxy_optional(platform):
                                raise
                        host = team_member_proxy.host_for(team, admin, slot)
                    save()
                    if host:
                        tm.settle_hosts(team, out.log, host=host)
                        proxy = team_onboard.platform_proxy(team.get("member_source_proxy") or tm.team_proxy_source(), host)
                        (identity_dir(admin) / team_onboard.PROXY_FILE).write_text(proxy, "utf-8")
                    elif tm.flow_proxy_optional(platform):
                        out.log(f"没有上架用的子域名：{label} 用它自己那边的代理（IP 库 / IP 池）")
                    else:
                        raise RuntimeError("没有上架用的子域名")
                    try:
                        result["message"] = flow.run_step(ctx, out, admin, k + 1, f"管理员上架到 {label}", tm.ONBOARD_SCRIPT,
                                                          {"platform": platform, "org": team.get("org") or "", **team_onboard.extra_params(ctx, platform)},
                                                          tm.STEP_TIMEOUT, len(targets))[:200]
                        result["ok"] = True
                        result.pop("error", None)
                        out.log(f"管理员 {admin} 已上架到 {label}")
                    finally:
                        (identity_dir(admin) / team_onboard.PROXY_FILE).unlink(missing_ok=True)
                except Exception as e:
                    if type(e).__name__ == "TaskCancelled":
                        raise
                    result["error"] = str(getattr(e, "message", "") or e)[:200]
                    # 平台说这条代理用不了：换一个新子域名再试一次（12-05 用户：「代理失败的换一个新子域名」）。只换一次
                    if not swapped and team_member_proxy.proxy_failed(result["error"]):
                        swapped = True
                        try:
                            team_member_proxy.replace_host(team, admin, slot, out.log)
                            save()
                            continue
                        except Exception as e2:
                            if type(e2).__name__ == "TaskCancelled":
                                raise
                            out.log(f"新子域名没要到：{str(e2)[:160]}")
                    out.log(f"管理员 {admin} 上架到 {label} 没成（{ONBOARD_RETRY} 秒后再补）：{result['error'][:160]}")
                break
            record[platform] = result
            save()

    # ---- 用满了的什么时候踢（12-07 用户：「踢人流程优化一下 到登录页面点击SSO前 才踢人」）----
    # 用满的不马上踢：先标成「等着被替换」（tm.LEAVING，还在团队里占着席位，但不算在队），去补人；补上来的新成员走到登录页、
    # 马上要点「Continue with SSO」时（sso_gate），才在管理员浏览器里踢掉一个等着被替换的、腾出席位，新成员接着点 SSO。
    # 新成员在这之前出了问题就换下一个，用满的那个不会白踢；一个都没上来，等着被替换的改回在队（不踢，和收尾不踢一样）。
    # 本来就有空席位的先用空席位（room["spare"]），不踢人。管理员顶上改席位之前也一样先腾席位
    leaving = lambda: [m for m in members() if (status.get(m) or {}).get("state") == tm.LEAVING]
    room = {"spare": 0, "failed": ""}
    room_lock = threading.Lock()

    def kick(name: str) -> str:
        """在管理员浏览器里把这个成员踢出团队（team_kick），记成 kicked。踢成了返回 ''，没成返回原因"""
        info = status.get(name) or {}
        why = info.get("why") or "用满了"
        board(f"踢出 {name.split('@')[0]}（{why}）")
        try:
            flow.run_step(ctx, out, team["admin"], 1, f"踢出 {name.split('@')[0]}", "team_kick",
                          {"email": name, "org": team.get("org") or ""}, tm.STEP_TIMEOUT, 1)
        except flow.StepFailed as e:
            return e.message[:160]
        status[name] = {**info, "state": "kicked", "kicked_at": time.strftime("%Y-%m-%d %H:%M:%S"), "why": why}
        status[name].pop("leaving_at", None)
        set_note(name, KICKED_NOTE)
        kicked_total.append(name)
        save()
        out.log(f"成员 {name} 已踢出团队，备注改成「{KICKED_NOTE}」，以后不再进来")
        return ""

    def make_room(who: str, doing: str = "马上要点 SSO 进团队") -> tuple:
        """who（补上来的新成员 / 顶上的管理员）马上要占席位了：有空席位先用空席位；没有就踢掉一个等着被替换的。
        返回 (能不能接着, 一句说明)。sso_gate 的回调就是它（新成员停在点 SSO 之前等它）"""
        with room_lock:
            if room["failed"]:
                return False, f"前面腾席位时踢人没成（{room['failed']}），不再让新成员进来"
            if room["spare"] > 0:
                room["spare"] -= 1
                return True, "团队里本来就有空席位，不用踢人"
            queue = leaving()
            if not queue:
                return True, "没有要踢的人（席位应该是空着的）"
            name = queue[0]
            out.log(f"{who.split('@')[0]} {doing}：先把用满的 {name.split('@')[0]}"
                    f"（{(status.get(name) or {}).get('why') or '用满了'}）踢出团队，腾出席位")
            failed = kick(name)
            if failed:
                room["failed"] = f"踢 {name} 没成：{failed}"
                return False, room["failed"]
            # 踢掉后等一会儿再让新成员点 SSO（12-07 用户：「踢掉后等待2秒」），让席位在团队那边真正空出来
            time.sleep(KICK_SETTLE)
            return True, f"已踢出 {name.split('@')[0]}，等了 {KICK_SETTLE:g} 秒，腾出了席位"

    def admin_steps_in(why: str) -> bool:
        """管理员顶上：席位改回来 → 上架。席位改成了返回 True（上架没成的之后每轮补），席位没改成返回 False"""
        out.log(f"{why}：管理员 {admin} 自己顶上——席位改回来，再上架")
        ok, said = make_room(admin, "要把自己的席位改回来")    # 改席位之前先腾席位（有等着被替换的就这时候才踢）
        if not ok:
            out.log(f"管理员顶不上：{said}")
            return False
        board("管理员顶上：席位改回来")
        try:
            message = flow.run_step(ctx, out, admin, 1, "管理员席位改回来", "team_admin_unseat", {"seat": "premium"}, tm.STEP_TIMEOUT, 1)
        except flow.StepFailed as e:
            out.log(f"管理员的席位没改回来：{e.message[:200]}")
            return False
        # 只认子脚本明说改成了 / 本来就有席位的那两句话（它是按改席位那个请求的数据包判断的）；别的话一律当没改成
        import team_admin_unseat
        if not str(message or "").startswith((team_admin_unseat.TOOK_MARK, team_admin_unseat.HAS_MARK)):
            out.log(f"管理员的席位没改回来（子脚本回的是：{str(message)[:160]}）")
            return False
        seat = re.search(r"席位 ([\w-]+)）", message or "")
        team["admin_member"] = {**admin_info(), "state": "joined", "seat": seat.group(1) if seat else "",
                                "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        save()
        board("管理员顶上：上架")
        admin_onboard()
        return True

    def finish(text: str) -> str:
        """轮换自己定下要退出时（收尾完成、组织被封、踢人没成、核对不了成员）：关掉管理员窗口再退出
        （12-07 用户：「退出后把管理员窗口也关闭了」；原来一直留着）。手动取消、出意外的错不走这里，窗口留着
        （取消多半是要改完代码马上重启，重启第一件事就是在管理员窗口里核对成员）"""
        from identity_store import is_running
        if admin and is_running(admin):
            flow.close_admin(ctx, out, admin, force=True)
        return text

    board("开始", next_check=None)
    tally =lambda:(f"共 {round_no} 轮，这次新进队 {len(joined_total)} 个、踢出 {len(kicked_total)} 个"
                     + (f"（{'、'.join(n.split('@')[0] for n in kicked_total)}）" if kicked_total else "")
                     + f"；现在在队 {len(joined())} 个；完整日志 {out.path}")

    # 管理员的成员管理页只在要动手的时候才去刷新（12-05 用户：「10秒刷新管理员流程不对 应该拉取3方用量数据
    # 需要操作时才刷新管理员界面」）：刚启动、踢了人（席位空出来要补人）、有在队的成员哪个平台还没上架成功。
    # 平时每一轮只读平台上的用量，不碰管理员的浏览器
    need_sync, shown = True, {}

    def set_closing(why: str) -> None:
        """这一次核对、补人的结果：why 有 = 补不了人（在收尾），空 = 补得上人 / 本来就满员（不在收尾）。变了才记日志"""
        if why == closing["why"]:
            return
        if why:
            out.log(f"补不了人：{why}——进入收尾：用满的不再踢（踢了也没人补），等在队的"
                    + ("人（含顶上的管理员）" if admin_in() else "成员") + f"都到 {threshold:g}% 再退出，退出时都留在团队里"
                    + "（之后核对时又能补上人，就照常补、照常踢，不在收尾了）")
            board(f"收尾：{why}")
        else:
            out.log(f"又能补上人了，不在收尾了（原来是：{closing['why']}）")
        closing["why"] = why

    def full(usage: dict, name: str) -> bool:
        return name in usage and bool(over_limit(usage[name], threshold))

    def not_full(usage: dict) -> list:
        """在队的人（含顶上的管理员）里还没用满的"""
        return [n for n in joined() + ([admin] if admin_in() else []) if not full(usage, n)]

    def finished(usage: dict) -> str:
        """收尾中、在队的都满足退出条件了：返回一句说明；还没满足返回 ''。
        满足 = 平台上读到的用量超过阈值。收尾中用满的不踢（12-07），所以成员和管理员一样，超过了就算满足、留在团队里；
        收尾前被踢掉的已经不在队里，不算"""
        if not closing["why"] or not_full(usage):
            return ""
        stay = [n.split("@")[0] for n in joined()] + ([f"{admin.split('@')[0]}（管理员）"] if admin_in() else [])
        return (f"在队的都用满了（{'、'.join(stay)}），没踢，都留在团队里" if stay
                else "现在没有在队的成员了（收尾前都已用满踢出）")

    def retry_due(info: dict) -> bool:
        """这个人有平台还没上架成功、而且该再试了：从没试过，或者上次没成已经过了 ONBOARD_RETRY 秒。
        不隔开的话，一个平台一直上架不了（12-05 管理员上架 ccmax S1 一直回 409）就会每一轮都去刷管理员页面、再撞一次"""
        for platform, _ in targets:
            one = ((info or {}).get("onboard") or {}).get(platform) or {}
            if one.get("ok"):
                continue
            try:
                last = time.mktime(time.strptime(one.get("at") or "", "%Y-%m-%d %H:%M:%S"))
            except ValueError:
                return True
            if time.time() - last >= ONBOARD_RETRY:
                return True
        return False
    not_onboarded = lambda: [m for m in joined() if retry_due(status.get(m))]

    while True:
        round_no += 1
        if limit_now() != threshold:
            out.log(f"踢人的门槛改了：{threshold:g}% → {limit_now():g}%")
            threshold = limit_now()
        fresh = pull_added()
        if fresh:
            out.log(f"名单上新加了 {len(fresh)} 个备用成员（{'、'.join(n.split('@')[0] for n in fresh)}），"
                    f"备用现在 {len(team.get('spare_members') or [])} 个")
            if closing["why"]:
                need_sync = True        # 在收尾（没人可换）：现在有人了，这一轮就去核对、补人
        synced = need_sync or bool(not_onboarded()) or (admin_in() and retry_due(admin_info()))
        if synced:
            out.log(f"======== 第 {round_no} 轮（核对成员、补人）========")
            # 1 拉团队现状（管理员窗口留着，下一次还用）
            board("核对团队成员", next_check=None)
            free = tm.sync_members(ctx, out, team, save, keep_open=True)
            if free is None:
                fails += 1
                if fails >= ROSTER_FAILS:
                    return finish(f"{domain}：连着 {fails} 轮都核对不了团队成员（管理员登录失效？），退出；{tally()}")
                out.log(f"这一轮先不动（第 {fails}/{ROSTER_FAILS} 次核对不了），{every()} 秒后再试")
                wait(f"核对不了团队成员（第 {fails}/{ROSTER_FAILS} 次），等着再试")
                continue
            fails = 0
            before = set(joined())
            going = leaving()           # 用满了、等着被替换的：还占着席位，补人时一个新成员顶掉一个（点 SSO 之前才踢）
            seats = len(before) + len(going) + free
            # 这次还能进几个新成员（参数 max_members，0 = 不限）：空席位 + 等着被替换的，比它多也只补这么多
            left = quota_left()
            open_seats = free + len(going) if free < tm.UNLIMITED else free
            can_fill = open_seats if left is None else min(open_seats, left)
            want = len(before) + can_fill
            room.update(spare=free if free < tm.UNLIMITED else 10 ** 6, failed="")
            # 这一轮补不了人的原因（下面补完再定）；新成员额度用完了就是补不了（管理员也不顶上）
            cannot = f"这次的 {limit} 个新成员都已经进过队了" if left == 0 else ""
            board("补上架 / 补人", seats=seats if free < tm.UNLIMITED else None, free=free if free < tm.UNLIMITED else None)
            # 2~3 补上架、补人（SSO 登录 → 上架）。want = 在队的 + 这次能补的空席位，所以不会多进人
            info = {}
            if want > 0:
                summary = tm.join_members(ctx, out, team, want, save=save,
                                          more=lambda n: add_from_spare(n), proxy_tpl=proxy_tpl,
                                          clear=bool(ctx.param("clear_data", True)), parallel=bool(ctx.param("parallel", True)),
                                          onboard=targets, sso=True, check_roster=False, info=info, before_sso=make_room)
                save()
                out.log(f"这一轮补人 / 补上架：{summary}")
            now_in = joined()
            joined_total.update(m for m in now_in if m not in before)
            can_step_in = bool(ctx.param("admin_last", True)) and not admin_in() and bool(admin) and left != 0
            stepped = False
            if room["failed"]:
                # 腾席位时踢人没成（新成员停在点 SSO 之前、没点）：和原来「踢人没成」一样，退出
                return finish(f"{domain}：{room['failed']}；退出；{tally()}")
            if info.get("org_banned"):
                # 团队这个组织被封了：谁都用不了，等也等不出结果，马上退出（12-05 用户：「组织封禁是退出」）
                return finish(f"{domain}：{info['halt']}，退出；{tally()}")
            if info.get("halt"):
                # 成员登录进了团队但没分到席位：也让管理员顶上（12-05 用户：「登录成功，已在团队里，但没分到席位…
                # 这种情况也走管理员顶上」）。那个没席位的成员留在团队里不动（不占席位）。
                # 顶不上、或者补的人进不了团队（席位满了 / JIT 没开）：这一轮补不了人
                stepped = bool(info.get("no_seat") and can_step_in and admin_steps_in(
                    f"成员 {info['no_seat'].split('@')[0]} 用 SSO 登录进了团队但没分到席位"))
                if not stepped:
                    cannot = f"补的人进不了团队（{info['halt']}）"
            elif len(now_in) < want:
                # 没人可换了（登录前后弹选图题、被封的都已经换过下一个了）。域名身份到上限、管理员还没顶上：
                # 让管理员占一个空席位，接着轮换（管理员不会被踢）；顶不上就是这一轮补不了人
                stepped = bool(can_step_in and at_limit() and admin_steps_in(
                    f"{domain} 的身份已经到上限（{flow.DOMAIN_MAX} 个），没有成员可换了"))
                if not stepped:
                    short = want - len(now_in)
                    stuck = len([n for n in going if (status.get(n) or {}).get("state") == tm.LEAVING])   # 没被替换的用满成员
                    cannot = ((f"还有 {short} 个席位要补" + (f"（其中 {stuck} 个是用满了等着被替换的）" if stuck else "（空着）"))
                              + f"，但没有能用的成员了"
                              f"（备用用完、域名身份数到上限，或者这次补建的次数用完了"
                              + ("；管理员已经顶上了" if admin_in() else "") + "）")
            if room["failed"]:
                return finish(f"{domain}：{room['failed']}；退出；{tally()}")      # 管理员顶上前腾席位没成
            if not stepped and admin_in() and retry_due(admin_info()):
                admin_onboard()         # 管理员顶上了、但哪个平台还没上架成功：补（两次之间隔 ONBOARD_RETRY 秒）
            # 没有新成员替上来的「等着被替换」：不踢，改回在队（用满了照样留在团队里；补不了人就是收尾，收尾中用满的不踢）
            stay = leaving()
            for name in stay:
                status[name] = {**status[name], "state": "joined"}
                status[name].pop("leaving_at", None)
            if stay:
                save()
                out.log(f"没有新成员替上来：等着换下的 {'、'.join(n.split('@')[0] for n in stay)} 不踢，留在团队里")
            set_closing(cannot)
            need_sync = False
            board("读用量", free=max(0, want - len(now_in)) if free < tm.UNLIMITED else None)
        # 4 读用量（只问平台，不碰管理员的浏览器）。管理员顶上了的话也一起读，但它不会被踢
        now_in = joined()
        money = {}
        usage = usage_of(targets, now_in + ([admin] if admin_in() else []), out.log, watch,
                         money=money, also=members() + ([admin] if admin else []))
        if not replace_dead:
            # 不换平台上停用的号：只留着给总览页看（dead_seen），判断踢不踢时不算
            for item in usage.values():
                if item.get("dead"):
                    item["dead_seen"] = item.pop("dead")
        last_usage.clear()
        last_usage.update(usage)
        last_money.clear()
        last_money.update(money)
        board("读用量")
        # 在队的人（顶上的管理员也算）合成一行记；只查用量的轮次很密，变化够大、核对成员那一轮、或者隔了 USAGE_HEARTBEAT 秒才记
        people = [(name, False) for name in now_in] + ([(admin, True)] if admin_in() else [])
        logged = shown.setdefault("_usage", {"at": 0.0, "vals": {}})
        if synced or time.time() - logged["at"] >= USAGE_HEARTBEAT or usage_worth_logging(people, usage, logged["vals"]):
            out.log("  " + usage_line(people, usage, logged["vals"])
                    + ("；没读到的：还没上架成功、在平台上被停用了，或者平台还没数据" if any(n not in usage for n, _ in people) else ""))
            logged["at"] = time.time()
            logged["vals"] = {name: (tuple(usage[name].get(key) for key in ("five", "week")) if name in usage else None)
                              for name, _ in people}
        # 5 踢用量满了的
        over = [(name, over_limit(usage[name], threshold)) for name in now_in if name in usage and over_limit(usage[name], threshold)]
        if closing["why"] and over:
            # 收尾中（补不了人）用满的不踢：踢了席位空着也没人顶（12-07 用户：「收尾的逻辑会把跑完的踢掉 最后可以不踢掉」）。
            # 留在团队里，第一次看到时记一笔
            for name, why in over:
                if not (status.get(name) or {}).get("full_at"):
                    status[name] = {**(status.get(name) or {}), "full_at": time.strftime("%Y-%m-%d %H:%M:%S"), "full_why": why}
                    save()
                    out.log(f"成员 {name} {why}{past(why, threshold)}：在收尾（{closing['why']}），踢了也补不上人，不踢，留在团队里")
            over = []
        # 手动换下（上号页上点的）：不看用量、在不在收尾都算，和用满的一样标成「等着被替换」，下一轮去补人
        wanted = swap_take()
        if wanted:
            picked = [n for n in now_in if "all" in wanted or n.lower() in wanted or n.split("@")[0].lower() in wanted]
            # 「top:N」= 用量最高的 N 个（12-10 用户：「我手动选择可以踢拉多少个席位，按照满额的进行踢拉席位」）：
            # 按 5 小时 / 7 天里高的那个从高到低排，没读到用量的排最后
            top = next((int(w.split(":", 1)[1]) for w in wanted if w.startswith("top:") and w.split(":", 1)[1].isdigit()), 0)
            if top > 0:
                used = lambda n: max((usage.get(n) or {}).get("five") or -1.0, (usage.get(n) or {}).get("week") or -1.0)
                ranked = sorted((n for n in now_in if n not in picked), key=used, reverse=True)
                picked += ranked[:top]
            already = {name for name, _ in over}
            over += [(name, "手动换下") for name in picked if name not in already]
            out.log("页面上点了换下：" + ("、".join(n.split("@")[0] for n in picked) if picked
                                     else f"要换的人（{'、'.join(wanted)}）现在不在队里，没有可换的"))
        for name, why in over:
            # 不马上踢：标成「等着被替换」，下一轮去补人，补上来的新成员点 SSO 之前才踢（见 make_room）
            status[name] = {**(status.get(name) or {}), "state": tm.LEAVING, "leaving_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                            "why": why, "usage": {key: (usage.get(name) or {}).get(key) for key in ("five", "week")}}   # 用满时的用量，总览页历史里显示
            out.log(f"成员 {name} {why}{past(why, threshold)}：先不踢，去补人——补上来的新成员走到点 SSO 之前再踢它、腾席位")
        if over:
            save()
        # 收尾中、在队的都满足了才退出：在队的成员、顶上的管理员用量都超过阈值（收尾中都不踢，退出时留在团队里）
        # （12-05 用户：「在队成员满足退出条件后才停止 即使是管理员 也需要满足设置的大于98%才退出」；
        # 12-07：「最后可以不踢掉」）。
        # 这一轮踢了人就先不判断：席位空出来了，下一轮核对时可能又补得上人（收尾与否以那一次核对为准）
        done_why = "" if over else finished(usage)
        if done_why:
            text = finish(f"{domain}：收尾完成——{closing['why']}；{done_why}，退出；{tally()}")    # 先关管理员窗口
            if afk():
                # 挂机：只有收尾完成才接着开下一队（12-07 用户定；别的退出方式都不开）。开关以这一刻 /rotate 页上的为准
                out.log(text)
                text += "；" + afk_launch(ctx, out.log, board, afk_params)
            return text
        if closing["why"] and not over:
            # 还没用满的（用满了的不踢、留在队里，不用再等）
            waiting = [n.split("@")[0] + ("（管理员" + ("" if n in usage else "，平台上还没读到用量") + "）" if n == admin and admin_in() else "")
                       for n in not_full(usage)]
            line = f"收尾中，还在等用满（到 {threshold:g}%）：{'、'.join(waiting)}"
            if synced or shown.get("_closing") != line:
                out.log(line)
            shown["_closing"] = line
            board(f"收尾：等 {'、'.join(waiting)} 用满")
        if over:
            need_sync = True
            continue        # 有人用满了：马上进下一轮，去管理员页面核对、补人（新成员点 SSO 之前才踢用满的）
        if synced:
            out.log(f"这一轮没有人要踢；接下来每 {every()} 秒只读一次平台上的用量，有人该踢了再去管理员页面")
        # 等的时候把「正在做哪一步」那几项清掉，总览上只显示在等
        ctx.progress(who=None, step=None, steps=None, seat=None, label=None, stage=None)
        wait("等下次查用量")
