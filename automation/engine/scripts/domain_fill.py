"""订阅流程：随机一个域名 → 补身份 → 选管理员 → 管理员登录、建 Team、订阅 → 成员配代理 → 成员加入团队。

全局脚本（GLOBAL = True）：和身份无关，面板里不用勾选身份，选中脚本直接点「执行」，在面板后端执行。

逻辑（2026-11-29 ~ 11-30 用户逐步定的，后面的步骤会接着往下加）：
    1. 随机一个域名（和面板「随机生成」同一个不放回池子，naming.random_domain）
    2. 拉这个域名下的所有身份（邮箱以 account.json 的 email 为准，没有就看身份名，同 panel._domain_counts）
    3. 身份数 > SKIP_OVER（9）：**随机到的域名直接跳过、接着随机下一个**（11-30 晚用户定；pick_domain）；
       域名下已经有管理员 / 成员（备注是这几种的身份）、或者记录里订阅成功过：也跳过——**一个域名只做一个 team**（12-01 用户定）；
       参数里指定的域名超过 9 个时照旧只是不新建、接着往下做。< FILL_TO（6）：建空身份补到 FILL_TO 个；6~9 个：不建
       ※ 一个域名下最多 9 个身份。不够用的时候可以再新建（11-30 用户定），但不超过 9 个：
         开通的席位多、可用身份不够 1 个管理员 + 席位数个成员；管理员被图片验证跳过后不够了；成员加入时备用耗光了
       建身份和面板「新建身份」同一个函数（create_identity，指纹不重复），代理留空、不随机生成
    4. 统计可用身份 = 分组以「自动注册」开头的 + 空身份（没分组、账号配置里只有邮箱，也就是这里建出来的那种），
       其中备注是 USED_NOTES（「管理员」「成员」，以后可能再加别的排除标记）的不算——它们已经在别的队伍里用过了，
       管理员要去开通 token，不能重复使用；锁定的也不算（管理员、成员后面都要打开浏览器）
    5. 可用身份数 > NEED_OVER（4）才往下走，否则到此为止
    ※ 登录过程中弹出 hCaptcha 图片验证（选图题）的：先换指纹再试——关掉并删掉这个身份的浏览器，用同一个邮箱新建一个
      （新指纹、新 profile；分组、备注、代理放回去），从头重新登录，最多 REBUILD_TRIES（2）次（rebuild_identity / do_steps）。
      11-30 实验：弹不弹跟着浏览器指纹走，不跟出口 IP 走；同一个邮箱换了指纹就过。用户定：老号也这样重建。
      同邮箱换指纹只对老号做（邮箱已经注册过，不能换）；空身份弹题不重试，直接跳过，之后删掉、另建一个新邮箱的
      新身份顶上（11-30 用户定：免得一个邮箱收太多次登录邮件）；新成员沿用被删成员留下的子域名。
      换了指纹还弹的才跳过——备注改成「跳过·图片验证」（以后不再选它）、关掉它的窗口，其余人的备注改回原样，
      在剩下的可用身份里重新选管理员再来。剩下的不够 NEED_OVER 个就到此为止。指定管理员重跑时同样处理，然后停下。
      以前被标成「跳过·图片验证」的老号用「重建弹过选图题的老号」脚本（rebuild_skipped.py）放回可用。
    ※ 老号（分组「自动注册…」的）登录前一律先重建浏览器（11-30 用户定，参数 rebuild_old 默认开）：不等它弹题，
      管理员和成员都是。老号的指纹弹题的比例高（当天约一半），新指纹大多一次过。空身份本来就是新指纹，不重建。
    ※ 管理员名下的组织被封也算被封（账号能登录，但验证接口返回的组织里 api_disabled_reason=trust_and_safety；这种号走到
      订阅时接口会报 banned organization、付不了款）：登录后就认出来，同样移到「GG」分组、换一个管理员。成员不按这个算。
    ※ 登录后发现账号被封禁的（页面被带到 claude.ai/restricted「Your account is on hold」，验证接口返回 account_banned）：
      这个号移到「GG」分组、备注改回原样、关窗口，然后换号——管理员就重新选一个，成员就换下一个（11-30 用户定）。
    ※ 已经做完引导的号当管理员（以前用界面注册、一路点到聊天页的那批，登录后直接在主界面 /new）：没有同意条款、
      With my team、Team 这几屏，第 6 步直接打开 claude.ai/create/team/name，第 7、8 步跳过；订阅后也可能没有选职业那一屏，
      第 13 步跳过（11-30 logan.coleman83@0g3sc7l2g.homes）。当成员不受影响：登录后直接打开邀请链接。
    6. 两种角色：管理员 1 个、其余是成员。在可用身份里随机选一个当管理员（自动注册的老号、空身份都可能选到；
       11-30 试过只从空身份选，那只是为了测新注册的流程，用户定回随机），备注改成「管理员」，其余的备注改成「成员」
    7. 管理员的浏览器里按 ADMIN_STEPS 一步步做（每一步是 scripts/ 里的一个子脚本，按数据包判断成没成）：
       打开登录页（先挂抓包监听）→ 填邮箱 → Continue with email → 取 magic link → 打开链接登录 → 同意条款建账号
       → With my team → Team → 团队名用默认的 Continue → 付款页（刷新 1 次、月付、姓名地址、卡）
       其中席位开几个由脚本开始时的参数定：seats = 高级席位（默认 3），seats_standard = 标准席位（默认 0），加起来最少 2 个。
       接着点 Subscribe（team_subscribe，**真实扣款**，高级席位每个月付 $125、标准 $25）→ 「邀请成员」那一屏把邀请链接保存下来
       （存进管理员的账号配置和这一队的记录，成员后面加入要用），点 Continue without inviting（team_invite），
       页面到 /onboarding/role → 随机选一个职业（onboarding_role）→ 进主界面 → 个人中心 → Organization settings → Members，
       把管理员自己的席位改成无席位（team_admin_unseat）。
       单选选了「配置SSO」时，SSO 分两段插在里面（12-05 用户：SSO 设置好要 50 秒左右才生效，先做它、中间做别的、最后再开 JIT）：
       选完职业 → SSO 第一段（验证域名 + 设置 SSO + 测试登录，不等生效）→ 管理员改无席位 →（升级席位）
       → SSO 第二段（确认管理后台显示已连接 → 开 JIT）。哪一段没成，这一队按「已付款、停在这一步」记，可以接着做。
       设了「升级席位」（升级后高级 / 标准，最终目标数；12-05 用户定）再升级一次：组织设置页 Total seats → Manage →
       Add or change seats → 调到目标数 → Next → 勾确认框 → Confirm & purchase（team_seats_upgrade，按剩余天数补差价、真实扣款）。
       成员数、要几个身份、卡要够多少钱都按升级后的席位算；队伍记录的 seats 升级成了才改成升级后的（原来的记在 seats_opened）。到这里管理员的操作完成：关窗口，备注改成「管理员·已完成」。
    ※ 成员代理池（11-30 用户定）：参数里的「成员代理」文本框一行一条，先存进 config/member_proxies.txt（member_proxies.py）；
      每做一队取池里第一条当这一队成员的源代理，订阅成功时才算用掉（从池里删、记进用过的名单），没用完的下次接着用。
      开始之前先测这一条连不连得上、出口在不在支持地区，不行的挪出去换下一条；池子空了就不开始（不会扣款）。
    ※ 连续做几队（参数 teams）：做完一队自动换下一个随机域名接着做；某一队出错、成员代理用完、或者这一队的成员代理 /
      成员加入出了问题就停下。身份不够这类「没做成、也没扣款」的域名不算数，换下一个域名（连着 SKIP_DOMAINS 个都这样就停）。
    8. 给成员准备代理（只在订阅过的队伍上做）：成员身份本地用的代理写这一队的源代理原样（成员代理池里取的那条）。
       勾了上架才调「套子域名」接口，要「席位数」个子域名（备用成员不要），上架时一个号拿一个；没勾上架不调这个接口
       （12-01 用户定；team_proxy.py、scripts/team_member_proxy.py；接口文档 docs/代理套子域名-对外API文档.md）。
    9. 成员加入团队：几个成员同时做（同时开的人数 = 还空着的席位数；参数 member_parallel 不勾就一个一个来）
       ——前 5 步和管理员一样登录，登录成功后直接跳邀请链接、点 Join team
       （不做「同意条款建账号」那一屏），加入后备注改成「成员·已加入」，窗口留着不关（勾了上架的，上架成功后关掉）。团队有几个席位就加入几个，
       多出来的成员是备用：前面的出了图片验证或失败，就换下一个补上（scripts/team_members_join.py、team_join.py）。
   10. 上架（勾了「上架到 ccmax S1」/「上架到 suphive」才做，两个都勾就先 ccmax 后 suphive）：成员加入团队后，接着在它的浏览器里把号上架到 ccmax S1
       （scripts/team_onboard.py：平台的 oa授权2；代理用源代理本身（os_linux），IP 换成这个成员的子域名，每个号写法不同、平台不会报代理已被占用）。
       订阅之前先确认平台能登录；上架没成不影响已加入，之后用「成员加入团队」勾着这个选项补。
    整条流程 = 1~10，一次跑完。这个脚本本来就是订阅脚本（11-30 用户定：订阅不做成开关），每跑一次真实扣一次款；
    只想看看不动手就勾「只查看」。开通几个席位就要 席位数 + 1 个可用身份（1 个管理员 + 那么多成员），不够就不开始。
    管理员的代理：默认清空、走本地环境（11-30 用户定）；勾了「管理员使用代理」就设成和这一队成员一样的那条
    （12-01 用户定：「增加管理员是否使用代理选项 如果勾选了 就设置和成员一样的代理」）；
    命令行给了代理模板的话：管理员的代理设成它（每次换一个随机 sessID / sid）。原来的代理记在记录里。
    参数里指定了管理员的话：跳过 1~6，只在这个身份的浏览器里重跑第 7 步（排查用，比如看做过引导的号再走一遍会卡在哪）。

失败怎么收场：
    - 第一步（打开登录页）就失败：这一队的备注改回原样，这些身份下次还能用。
    - 之后的步骤失败：管理员的号已经动过了，备注不改回去；这一队照样记下来，写明停在哪一步。
      同时在管理员窗口里读一遍当时的页面（地址、标题、按钮、正文）记进运行日志；不在付款页的话再截一张图。

日志：
    - 面板日志框里实时显示每一步。
    - 每次运行另存一份完整的到 logs/domain_flow/<时间>_<域名>.log（含每个子脚本自己的日志、每步用时）。
    - 管理员浏览器的数据包在 logs/capture_<身份>.jsonl（net_capture.py）。
    - 每一队记在 config/domain_flow.json。
"""

import json
import os
import re
import random
import time
from pathlib import Path

import sys

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))   # 同目录的 team_member_proxy 要能 import 到

from claude_regions import random_proxy
import shutil
import threading

from identity_store import (create_identity, delete_identity, is_running, list_identities, load_account, load_meta,
                            mask_proxy, normalize_proxy, profile_dir, purge_deleted, save_account, saved_proxy, set_group,
                            set_note, set_proxy)
from naming import random_domain, random_username

TITLE = "开team车（补身份 → 管理员建 Team 并订阅 → 成员加入；会真实扣款）"   # 12-02 用户起的名字，原来叫「订阅流程」
GLOBAL = True     # 不用勾选身份就能执行
# 弹框里的排版（2026-11-30 用户要求「不要一行一个」）：label 写短的，细节放 hint（鼠标停在上面显示）；
# width = third / half 表示一行放三个 / 两个，不写就独占一行；hidden = 弹框里不显示（命令行、别的脚本照样能传）。
# default_from = 弹框打开时由面板带出来的初始值（见 panel.script_defaults）；loaded_flag = 带出来之后提交时把哪个隐藏参数置真
# group = 弹框里归到哪一组（12-03 用户：「把参数分类 分组展示 不然增加一个参数 所以参数位置都变了」）：每组一个框、各排各的，
# 组按第一次出现的先后排。以后加参数写上 group，就只在自己那一组里加一格。
PARAMS = [
    {"name": "resume", "group": "接着做中断的一队", "label": "选一队接着做（选了就只做这一队，不开新的）",
     "hint": "列的是最近中断的 2 队（7 天以内；管理员被封、要 KYC 的不列）：没付款就停下的（从头重做，还用原来的管理员）、已经付款但管理员后面几步没做完的"
             "（重启浏览器接着做，再让成员加入）、已经订阅但成员没加够的（接着让成员加入）。上架、成员、登录前这几组的勾选照样生效。"
             "席位：选了之后先带出那一队原来的；没付款的可以改（比如 4 席改成 2 席再做），已经付款的改不了",
     "type": "select", "options": [["", "不接着做，照下面的设置开新的队"]], "options_from": "unfinished_teams",
     "none_text": "没有中断的队伍（照下面的设置开新的队）", "takes_over": ["席位和队数"], "free_when": "restart", "fills": ["seats", "seats_standard"],
     "default": "", "remember": False},
    {"name": "seats", "group": "席位和队数", "label": "开通高级席位", "hint": "付款页订阅时开通几个高级席位（每席月付 $125，会真实扣款）",
     "type": "int", "default": 3, "min": 0, "max": 50, "width": "third"},
    {"name": "seats_standard", "group": "席位和队数", "label": "开通标准席位", "hint": "付款页订阅时开通几个标准席位（每席月付 $25）。两种加起来最少 2 个。"
                                                                    "没设升级席位时，加起来几个就让几个成员加入",
     "type": "int", "default": 0, "min": 0, "max": 50, "width": "third"},
    {"name": "teams", "group": "席位和队数", "label": "连续做几队", "hint": "每队真实扣一次款；做完一队自动换下一个随机域名，某一队出错、成员代理用完就停",
     "type": "int", "default": 1, "min": 1, "max": 50, "width": "third"},
    {"name": "team_parallel", "group": "席位和队数", "live": True, "label": "同时做几队", "hint": "几队一起做（各开各的窗口），1 = 一队一队来。每队的管理员都走本地环境、"
                                                                   "成员各用各队的代理；同时开的窗口数 ≈ 这个数 ×（1 + 席位数）。某一队出错就不再开新的，已经在做的会做完",
     "type": "int", "default": 1, "min": 1, "max": 6, "width": "third"},
    # 升级席位（12-05 用户：「开通席位和升级席位 两个设置 设置的参数是最终的目标席位」）：订阅之后管理员在组织设置页把席位改成这个数，
    # 例：开通 1 高级 1 标准、升级 2 高级 0 标准。两个都填 0 = 不升级（Team 最少 2 席，0 + 0 不是合法的目标）
    {"name": "upgrade_premium", "group": "升级席位", "label": "升级后高级席位", "hint": "订阅之后再把高级席位改成一共几个（最终目标数，不是加几个）。"
                                                                    "两个都填 0 = 不升级。会按剩余天数补差价、真实扣款（scripts/team_seats_upgrade.py）",
     "type": "int", "default": 0, "min": 0, "max": 50, "width": "half"},
    {"name": "upgrade_standard", "group": "升级席位", "label": "升级后标准席位", "hint": "订阅之后再把标准席位改成一共几个（最终目标数，可以是 0）。"
                                                                     "设了升级席位时，成员按升级后的席位数加入",
     "type": "int", "default": 0, "min": 0, "max": 50, "width": "half"},
    {"name": "member_proxies", "group": "成员代理", "label": "成员代理：一行一条，一队用一条，用了就没了。这里显示的是还没用完的，可以直接增删",
     "hint": "存在 config/member_proxies.txt；用掉的记在 config/member_proxies_used.txt，以前用掉过的再填进来不会收",
     "type": "textarea", "default": "", "rows": 6, "default_from": "member_proxies", "loaded_flag": "member_proxies_sync"},
    {"name": "ccmax_s1", "group": "上架", "per_account": "s1", "label": "上架到 ccmax S1", "hint": "成员加入团队后，接着在它的浏览器里把号上架到 ccmax S1（www.ccmax.club，"
                                                           "平台的 oa授权2）。授权：打开授权链接点 Authorize，弹选图题才走打码（0.1 元）。代理：成员源代理（os_linux）的 IP 换成这个成员的子域名。上架成功后关掉这个成员的窗口；没成不影响已加入、窗口留着，之后可以补",
     "type": "bool", "default": False, "width": "half"},
    {"name": "suphive", "group": "上架", "label": "上架到 suphive", "hint": "成员加入团队后，接着在它的浏览器里把号上架到 suphive（suphive.dev）。授权、代理的做法和"
                                                       "上架到 ccmax S1 一样；平台收下授权码就算完成，不等它后台部署。要先在 config/secrets.ini 配好 [platform.suphive]",
     "type": "bool", "default": False, "width": "half"},
    {"name": "suphive_pool", "group": "上架", "show_when": {"suphive": True}, "label": "suphive 上架到哪个池子", "type": "select", "default": "",
     "options": [["", "默认（config/secrets.ini 里指定的；没指定就是平台上第一个）"]], "options_from": "suphive_pools", "remember": True, "width": "half"},
    {"name": "ccgateways", "group": "上架", "label": "上架到 ccgateways", "hint": "成员加入团队后，接着在它的浏览器里把号上架到 ccgateways（supper.ccgateways.com，"
                                                             "和 Citywind 同一套后台）。代理和别的平台一样用这个成员的子域名代理，平台会先把它加进出口代理再授权。"
                                                             "要先在 config/secrets.ini 配好 [platform.ccgateways]",
     "type": "bool", "default": False, "width": "half"},
    {"name": "distill5", "group": "上架", "label": "上架到 D5", "hint": "成员加入团队后，接着在它的浏览器里把号上架到 D5（distill5.iwz.cc，"
                                                         "和 ccgateways 同一套后台、同样的上架流程，策略模板用「通用速刷」）。代理用这个成员的子域名代理。"
                                                         "配置节是 config/secrets.ini 的 [platform.distill5]",
     "type": "bool", "default": False, "width": "half"},
    {"name": "tmdapi", "group": "上架", "label": "上架到 tmdapi", "hint": "成员加入团队后，接着在它的浏览器里把号上架到 tmdapi（tmdapi.com/vendor-portal，"
                                                     "上号平台的供应商端）：建上号会话 → 授权 → 回填，等平台建号、检测完。代理默认用这个成员的子域名代理"
                                                     "（[platform.tmdapi] 里 proxy_source = library 改用平台「我的 IP 库」里空闲的）。"
                                                     "要先在 config/secrets.ini 配好 [platform.tmdapi]",
     "type": "bool", "default": False, "width": "half"},
    {"name": "admin_use_proxy", "group": "管理员", "label": "管理员使用代理", "hint": "勾了：管理员用和这一队成员一样的代理（成员代理池里取的那条，原样写进管理员身份）；"
                                                                "不勾（默认）：管理员不用代理，走本地环境", "type": "bool", "default": False, "width": "half"},
    # 2026-12-04 用户要的三个参数：成员数量、指定管理员邮箱、选新身份 / 老身份
    {"name": "admin_first", "group": "管理员", "label": "指定管理员邮箱", "type": "text", "default": "", "remember": False, "width": "half",
     "hint": "留空 = 随机选。填了：这一队就用这个邮箱的域名（不再随机域名），由它当管理员——它要是这个域名下能用的身份"
             "（分组「自动注册…」的号或空身份）；它被跳过（图片验证 / 封禁 / KYC）后换人还是随机。只管第一队"},
    {"name": "identity_kind", "group": "身份", "label": "用哪种身份", "type": "radio", "default": "any",
     "options": [["any", "不限", "老身份、新身份都用（原来的做法）"],
                 ["new", "新身份", "只用空身份（没注册过的新邮箱）；不够就在这个域名下新建"],
                 ["old", "老身份", "管理员只用分组「自动注册…」的号；成员先用老号，不够就新建身份补上（12-05 起，原来是不够就不做这个域名）"]],
     "hint": "管理员（没指定邮箱时）和成员都按这个挑；指定的管理员邮箱不受它限制"},
    # 指定成员邮箱列表（2026-12-08 赵露思套件）：填了就不随机挑、不补建，按列表逐个进队；多出来的当备用
    {"name": "member_emails", "group": "成员", "label": "成员邮箱列表（一行一个；填了就只让这些号进队）", "type": "textarea", "rows": 6,
     "default": "", "remember": False,
     "hint": "一行一个邮箱。填了：不再随机挑成员、也不再自动补建身份——按列表逐个建配置（已有就复用）并按上面选的方式进队，"
             "列表里多出来的当备用（团队轮换时顶上）。管理员仍由「指定管理员邮箱」决定（必须填）。"},
    {"name": "members", "group": "成员", "label": "成员数量", "type": "int", "default": 0, "min": 0, "max": 50, "width": "half",
     "hint": "让几个成员进团队。0 = 和席位数一样（原来的做法）。比席位数多时，多出来的成员进了团队也没有席位"},
    # 成员怎么进团队：两种互斥（2026-12-04 用户定：「设置SSO就不需要邀请链接了 所以做个单选框 邀请链接 配置SSO 这两个互斥」）
    {"name": "join_mode", "group": "成员", "label": "成员怎么进团队", "type": "radio", "default": "invite",
     "options": [["invite", "邀请链接", "成员登录后打开邀请链接、点 Join team（原来的做法）"],
                 ["sso", "配置SSO", "管理员订阅后先做：验证域名 → 设置 SSO（Custom SAML）→ 测试 SSO 登录；"
                                  "SSO 生效要 50 秒左右，这段时间先做管理员席位、升级席位，最后再确认 SSO 已生效 → 开启 JIT"
                                  "（scripts/team_sso.py 分两段）。然后成员用 SSO 登录进团队（登录页点 Continue with SSO → IdP 页填邮箱登录，"
                                  "scripts/login_sso.py），不走邀请链接"]],
     "hint": "邀请链接 / 配置SSO 二选一"},
    # 团队轮换（12-05 用户：「把团队轮询加入开team脚本里面可以配置 勾选配置SSO后可选」）：只在单选选了「配置SSO」时显示
    # （show_when，panel.html 的 paramForm 认）。勾了：配好 SSO 后成员不在这里一次性进队，改成启动「团队轮换」（team_rotate）
    {"name": "rotate", "group": "团队轮换", "show_when": {"join_mode": "sso"}, "type": "bool", "default": False,
     "label": "配好 SSO 后启动团队轮换（成员不一次性占满：用量满了踢出、换新人）",
     "hint": "勾了：这一队配好 SSO 后，不在这里让成员一次性进队，而是启动「团队轮换」接着做（总览页 /rotate 能看）；"
             "上架平台用上面「上架」里勾的，至少要勾一个（用量从平台读）"},
    {"name": "rotate_interval", "group": "团队轮换", "show_when": {"join_mode": "sso"}, "type": "int", "default": 20, "min": 10,
     "width": "half", "label": "多久查一次用量（秒）"},
    {"name": "rotate_threshold", "group": "团队轮换", "show_when": {"join_mode": "sso"}, "type": "int", "default": 95, "min": 1, "max": 100,
     "width": "half", "label": "用量到百分之几踢出", "hint": "5 小时或 7 天用量，哪个到了都算"},
    {"name": "rotate_max", "group": "团队轮换", "show_when": {"join_mode": "sso"}, "type": "int", "default": 7, "min": 0,
     "width": "half", "label": "最多用几个新成员（0 = 不限）",
     "hint": "到了这个数就进入收尾：不再补新人，等在队的成员和顶上的管理员都用满（收尾中用满的不踢、留在团队里）后轮换退出"},
    {"name": "rotate_admin_last", "group": "团队轮换", "show_when": {"join_mode": "sso"}, "type": "bool", "default": True,
     "label": "没有成员可换时管理员自己顶上（席位改回来 → 上架；管理员不会被踢）"},
    # 团队轮换挂机（12-07）接着开的那一次会带上它：这次启动的轮换也挂机（一队接一队）。弹框里不显示，挂机开关在团队轮换的参数里
    {"name": "rotate_afk", "label": "（内部）团队轮换挂机接着开的：这次启动的轮换也挂机", "type": "bool", "default": False, "hidden": True},
    # Console 买 API 额度（12-05 用户：「把这个对接到我们的开team脚本 在SSO配置成功后」，流程见 docs/console-credits.md）：
    # 只在选了「配置SSO」时显示；SSO 配好（开了 JIT）之后，管理员在自己的窗口里登录 Console 买额度（scripts/console_topup.py）
    {"name": "console_credits", "group": "Console 额度", "show_when": {"join_mode": "sso"}, "type": "bool", "default": False,
     "label": "配好 SSO 后管理员在 Console 买 API 额度（真实扣款）",
     "hint": "管理员用 SSO 登录 platform.claude.com → 引导页填名字 admin → 选 Individual → 填地址和卡（[console_billing] 那张）→ Buy credits。"
             "要身份验证（Persona）就不买、记下来接着做成员，没扣款；不管成没成都不影响这一队后面的步骤"},
    {"name": "console_amount", "group": "Console 额度", "show_when": {"join_mode": "sso"}, "type": "select", "default": "20",
     "options": [["5", "$5"], ["20", "$20"], ["100", "$100"]], "width": "half", "label": "买多少额度"},
    {"name": "console_auto_reload", "group": "Console 额度", "show_when": {"join_mode": "sso"}, "type": "bool", "default": False,
     "width": "half", "label": "保留自动充值（Auto-reload）",
     "hint": "买额度页上 Auto-reload 默认开着：开着的话余额低了会从卡上反复自动扣。不勾（默认）= 买之前关掉"},
    {"name": "sync_join", "group": "成员", "label": "（测试）入队请求同一时刻发", "hint": "同时做的几个成员，「加入团队」的请求先扣住，等都到了再同一时刻一起发出去"
                                                              "（12-01 用户要的测试：看 7 天到期时间会不会一致）。要勾着「成员同时做」才有用",
     "type": "bool", "default": False, "width": "half", "remember": False},
    {"name": "rebuild_old", "group": "登录前", "label": "老号登录前先重建浏览器", "hint": "分组「自动注册…」的号登录前一律删掉原来的浏览器、同邮箱新建，换一个指纹"
                                                               "（原浏览器的 Cookie 不能恢复）", "type": "bool", "default": True, "width": "half"},
    {"name": "member_parallel", "group": "成员", "live": True, "label": "成员同时做", "hint": "同时开的窗口数 = 还空着的席位数；不勾 = 一个一个做",
     "type": "bool", "default": True, "width": "half"},
    {"name": "clear_data", "group": "登录前", "label": "登录前清浏览器数据", "hint": "全部 cookie、claude.ai 本地存储、磁盘缓存（刚重建的浏览器不用清）",
     "type": "bool", "default": True, "width": "half"},
    {"name": "close", "group": "管理员", "label": "管理员做完后关掉窗口", "hint": "不勾（默认）：管理员订阅、配置都做完后窗口留着（12-05 用户定：做成配置项、默认不关）。勾了：做完就关；指定管理员重跑时不管成功失败都关",
     "type": "bool", "default": False, "width": "half"},
    {"name": "clear_cf", "group": "登录前", "label": "先清 Cloudflare 凭证", "hint": "打开登录页前先清掉 Cloudflare 的放行凭证（测代理出口会不会被拦时用）",
     "type": "bool", "default": False, "width": "half"},
    {"name": "dry_run", "group": "其它", "label": "只查看", "hint": "不创建身份、不改备注、不开浏览器，只看随机到的域名够不够做一队",
     "type": "bool", "default": False, "width": "half"},
    # —— 下面这些弹框里不显示（11-30 用户：用不到）。命令行（tools/global_run.py）和别的脚本照样能传 ——
    {"name": "member_proxies_sync", "label": "（内部）成员代理文本框是面板带出来的：提交回来的内容整份替换池子", "type": "bool",
     "default": False, "remember": False, "hidden": True},
    {"name": "domain", "label": "域名（留空 = 随机取一个；填了第一队就用这个域名）", "type": "text", "default": "", "hidden": True},
    {"name": "proxy", "label": "管理员的代理模板（带 sessID-数字 / sid-数字 或 {rand}，每次换一个随机的）；"
                                "留空 = 把管理员的代理清空，走本地环境（默认，11-30 用户定）",
     "type": "text", "default": "", "remember": False, "hidden": True},
    {"name": "member_proxy", "label": "成员登录用的代理模板（每个成员随机一个 sessID / sid）；留空 = 成员登录就用这一队的成员代理",
     "type": "text", "default": "", "remember": False, "hidden": True},
    {"name": "admin", "label": "指定管理员（填身份名 / 邮箱）：只对它重跑管理员那几步，不选域名、不建身份、不改备注；留空 = 正常流程",
     "type": "text", "default": "", "hidden": True},
    {"name": "start", "label": "指定管理员时：从第几步开始（1 = 从打开登录页开始；浏览器要已经开着、停在对应页面才能从后面的步骤开始）",
     "type": "int", "default": 1, "min": 1, "hidden": True},
    {"name": "stop", "label": "指定管理员时：做到第几步为止（0 = 做到最后）", "type": "int", "default": 0, "min": 0, "hidden": True},
]

SKIP_OVER = 9    # 域名下的身份数大于它就跳过创建
FILL_TO = 6      # 域名下的身份数小于它就补到这么多
NEED_OVER = 4    # 可用身份（自动注册分组的 + 空身份）大于它才继续后面的流程
AUTO_GROUP_PREFIX = "自动注册"
ADMIN_NOTE = "管理员"
MEMBER_NOTE = "成员"
ADMIN_DONE_NOTE = "管理员·已完成"         # 管理员这边全做完了（订阅、存邀请链接、选职业、自己改成无席位）：窗口关掉，备注改成它
MEMBER_DONE_NOTE = "成员·已加入"          # 成员登录、通过邀请链接加入团队之后（scripts/team_members_join.py 里改的）
SKIP_CAPTCHA_NOTE = "跳过·图片验证"       # 登录时出了 hCaptcha 图片验证的身份：直接跳过，以后也不再选（11-30 用户定的）
# 备注是这些的不进可用身份的统计（已经用过，或者被跳过）；以后有别的排除标记加在这里
# 开pro车（pro_fill.py）用掉的号：开team车不能再选它们。12-02 用户定：「team成员和pro成员互斥 不能同时存在」——
# 互斥的是**账号**（一个号要么在 team 里、要么是 Pro 号），不是域名：同一个域名下可以既有 team 又有 Pro 号
PRO_NOTES = ("Pro", "Pro·已订阅", "Pro·已上架")
KICKED_NOTE = "成员·已踢出"               # 团队轮换里用量满了被踢出团队的成员（scripts/team_rotate.py，12-05）：以后不再用
USED_NOTES = (ADMIN_NOTE, ADMIN_DONE_NOTE, MEMBER_NOTE, MEMBER_DONE_NOTE, SKIP_CAPTCHA_NOTE, KICKED_NOTE) + PRO_NOTES
CAPTCHA_MARK = "出了图片验证"             # 子脚本报这种错 = 弹了 hCaptcha 选图题（captcha_guard.MARK）
BANNED_MARK = "账号被封禁"                # 子脚本报这种错 = 登录后发现账号被封禁（login_open_link.BANNED_MARK）
BAN_GROUP = "GG"                         # 被封禁的号移到这个分组（2026-11-30 用户定）；不是「自动注册…」分组，以后不会再被选中
REBUILD_TRIES = 2                        # 登录弹选图题：最多换几次指纹（删掉身份、同邮箱重建）重新登录，还弹才跳过
LOGIN_STEPS = 5                          # 管理员的前 5 步是登录：只有这几步里弹题才换指纹重来（后面已经在建 Team 了）
BAD_EXIT = "不在 Claude 支持地区"         # 面板不让开窗口时的说法（出口 IP 的国家不对）
SKIP_DOMAINS = 8                         # 连续做几队时：连着这么多个域名都没做成（身份不够之类，没扣款）就停，免得一直换域名
BANNED_ADMINS_GIVE_UP = 2                # 一个域名下被封的管理员累计到这么多个：放弃这个域名（见 banned_admins）
PENDING_RESTARTS = 2                     # 订阅后页面卡在过渡页不跳：最多重启几次浏览器再接着做
MAX_ADMIN_TRIES = 4                      # 一次运行里最多换几个管理员（每个被图片验证拦下的都会被标成跳过）
LOGIN_URL = "https://claude.ai/login?reauth=1&from=logout"
OPEN_TIMEOUT = 300   # 等管理员浏览器打开并载入页面的秒数
STEP_TIMEOUT = 300   # 其它每一步最多等这么久
SSO_TIMEOUT = 1200   # 配置 SSO 那一步：要等 TXT 记录、IdP 元数据地址生效（同 team_sso.MAX_SECONDS）

# 管理员浏览器里依次执行的步骤：（步骤名, 子脚本, 参数, 最多等几秒）
ADMIN_STEPS = [
    ("打开登录页", "open_url", {"url": LOGIN_URL}, OPEN_TIMEOUT),
    ("填邮箱", "login_email", {}, STEP_TIMEOUT),
    ("点 Continue with email", "login_continue", {}, STEP_TIMEOUT),
    ("取 magic link", "login_resend_link", {"resend": False}, STEP_TIMEOUT),
    # strict_org：管理员名下有被封的组织也算被封（付不了款），登录后就换号
    ("打开 magic link 登录", "login_open_link", {"strict_org": True}, STEP_TIMEOUT),
    ("同意条款建账号", "onboarding_create", {}, STEP_TIMEOUT),
    # 已经做完引导的号：上一步会直接打开建 Team 的页面，这两步看到地址已经在 /create/team/ 就跳过
    ("选 With my team", "ui_click", {"text": "With my team", "on_url": "/onboarding", "expect_text": "Team",
                                     "skip_if_url": "/create/team/"}, STEP_TIMEOUT),
    ("选 Team", "ui_click", {"text": "Team", "on_url": "/onboarding", "expect_url": "/create/team/name",
                             "skip_if_url": "/create/team/"}, STEP_TIMEOUT),
    ("团队名用默认的，点 Continue", "ui_click",
     {"text": "Continue", "exact": True, "on_url": "/create/team/name", "expect_url": "/create/team/billing"}, STEP_TIMEOUT),
    ("付款页填表（不点 Subscribe）", "team_billing", {"reload": True}, STEP_TIMEOUT),
]
NO_SCREENSHOT = {"team_billing", "team_subscribe", "console_topup", "console_credits"}   # 这些步骤页面上有卡号，出问题也不截图
MIN_SEATS = 2      # Team 方案最少 2 个席位
DOMAIN_MAX = 9     # 一个域名下最多这么多个身份（和 SKIP_OVER 是同一个数）：不够用时可以新建，但不超过它
# 付款页之后的步骤：点 Subscribe（真实扣款）往后。这个脚本本来就是订阅脚本，这些步骤一定会做（11-30 用户定：不做成开关）
SUBSCRIBE_STEPS = [
    ("点 Subscribe 订阅（真实扣款）", "team_subscribe", {}, STEP_TIMEOUT),
    # 订阅后是「邀请成员」那一屏：邀请链接保存下来（成员后面加入要用），然后点 Continue without inviting
    ("保存邀请链接，点 Continue without inviting", "team_invite", {}, STEP_TIMEOUT),
    # 「What's your role」那一屏：每次随机选一个职业，点 Continue
    ("随机选职业，点 Continue", "onboarding_role", {}, STEP_TIMEOUT),
    # 个人中心 → Organization settings → Members：管理员自己的席位改成无席位（3 个高级席位都留给成员）
    ("管理员席位改成无席位", "team_admin_unseat", {}, STEP_TIMEOUT),
]


# 设了升级席位才有这一步（接在管理员改成无席位后面）：组织设置页把席位改成目标数，真实扣款。
# 目标数由 step_params 运行时带进去（同付款页那一步）
UPGRADE_STEP = ("升级席位（真实扣款）", "team_seats_upgrade", {}, STEP_TIMEOUT)
# 单选「配置SSO」时的两段（scripts/team_sso.py 的 phase）。SSO 设置好之后要 50 秒左右才生效，所以先做第一段，
# 中间做管理员席位、升级席位，最后第二段确认生效再开 JIT（12-05 用户：「进来优先做域名验证+SSO设置 然后做其他设置
# 比如升级席位/管理员席位切换 其他设置完了 再看SSO是否设置成功 再执行后面的JIT」）
SSO_SETUP_STEP = ("配置 SSO 第一段：验证域名 + 设置 SSO（Custom SAML、测试登录）", "team_sso", {"phase": "setup"}, SSO_TIMEOUT)
SSO_FINISH_STEP = ("配置 SSO 第二段：确认 SSO 已生效 → 开 JIT", "team_sso", {"phase": "finish"}, STEP_TIMEOUT)


def build_steps(sso: bool, upgrade: dict = None) -> list:
    """管理员的步骤：登录、建 Team、填表 → 订阅、存邀请链接、选职业 →（SSO 第一段）→ 自己改成无席位 →（升级席位）→（SSO 第二段）。
    upgrade 给了（目标数）就把升级那一步带上目标数；给 {} 表示有升级、目标数运行时由 step_params 按弹框设置填"""
    head = [s for s in SUBSCRIBE_STEPS if s[1] != "team_admin_unseat"]
    unseat = [s for s in SUBSCRIBE_STEPS if s[1] == "team_admin_unseat"]
    steps = ADMIN_STEPS + head + ([SSO_SETUP_STEP] if sso else []) + unseat
    if upgrade is not None:
        params = {"premium": int(upgrade.get("premium") or 0), "standard": int(upgrade.get("standard") or 0)} if upgrade else {}
        steps = steps + [(UPGRADE_STEP[0], UPGRADE_STEP[1], params, UPGRADE_STEP[3])]
    return steps + ([SSO_FINISH_STEP] if sso else [])


def sso_chosen(ctx) -> bool:
    """单选「成员怎么进团队」选的是不是「配置SSO」"""
    return str(ctx.param("join_mode", "invite") or "invite") == "sso"


def admin_steps(ctx) -> list:
    """这次运行管理员要做的全部步骤（见 build_steps）：设了升级席位带升级那一步，选了「配置SSO」带 SSO 两段"""
    return build_steps(sso_chosen(ctx), {} if upgrade_plan(ctx) else None)


def seat_plan(ctx) -> dict:
    """这次运行开通的席位 {"premium": 高级几个, "standard": 标准几个}（脚本开始时设置的参数 seats / seats_standard，
    默认 3 个高级、0 个标准）。两种加起来几个，就让几个成员加入"""
    def number(key, default):
        try:
            return max(0, int(ctx.param(key, default)))
        except (TypeError, ValueError):
            return default
    plan = {"premium": number("seats", 3), "standard": number("seats_standard", 0)}
    if sum(plan.values()) < MIN_SEATS:
        raise ValueError(f"Team 方案最少 {MIN_SEATS} 个席位，现在填的是高级 {plan['premium']} 个 + 标准 {plan['standard']} 个")
    return plan


def upgrade_plan(ctx, plan: dict = None):
    """升级席位的目标 {"premium": 高级一共几个, "standard": 标准一共几个}；两个都是 0（没设）或者和开通的一样，返回 None（不升级）。
    目标加起来不到 Team 的最少席位数时报错（在付款之前就报出来）"""
    def number(key):
        try:
            return max(0, int(ctx.param(key, 0) or 0))
        except (TypeError, ValueError):
            return 0
    target = {"premium": number("upgrade_premium"), "standard": number("upgrade_standard")}
    if not any(target.values()):
        return None
    if sum(target.values()) < MIN_SEATS:
        raise ValueError(f"升级席位的目标最少 {MIN_SEATS} 个，现在填的是高级 {target['premium']} 个 + 标准 {target['standard']} 个"
                         f"（不升级就两个都填 0）")
    return None if target == (plan or seat_plan(ctx)) else target


def plan_price(plan: dict) -> int:
    """这些席位每月多少美元"""
    return sum(SEAT_PRICE[k] * int(plan.get(k) or 0) for k in SEAT_PRICE)


def member_count(ctx, seats: int) -> int:
    """这一队让几个成员进团队：参数「成员数量」，0 = 和席位数一样"""
    try:
        count = int(ctx.param("members", 0) or 0)
    except (TypeError, ValueError):
        count = 0
    return count if count > 0 else seats


def identity_kind(ctx) -> str:
    """参数「用哪种身份」：any 不限 / new 只用空身份 / old 只用自动注册的号"""
    kind = str(ctx.param("identity_kind", "any") or "any")
    return kind if kind in ("new", "old") else "any"


def seat_text(plan: dict) -> str:
    return " + ".join(f"{label} {plan[kind]} 个" for kind, label in (("premium", "高级"), ("standard", "标准")) if plan[kind]) \
        + f"（共 {sum(plan.values())} 个）"


ROOT = Path(__file__).resolve().parent.parent
RECORD = ROOT / "config" / "domain_flow.json"   # {域名: {updated, total, count, teams: [{time, admin, members, status, …}, …]}}
LOCK = ROOT / "logs" / "domain_fill.lock"
LOCK_STALE = 1800
RUN_LOG_DIR = ROOT / "logs" / "domain_flow"


def _acquire_lock() -> bool:
    """同时只跑一份：锁文件存在且不到 30 分钟就当还在跑（超时的当上次异常残留，直接接管）"""
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    try:
        if time.time() - LOCK.stat().st_mtime > LOCK_STALE:
            LOCK.unlink(missing_ok=True)
    except OSError:
        pass
    try:
        os.close(os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        return True
    except FileExistsError:
        return False


# ---------- 域名下的身份 ----------

def _domain_of(item: dict) -> str:
    email = (item.get("email") or item["name"] or "").lower()
    return email.rsplit("@", 1)[1] if "@" in email else ""


def members(items: list, domain: str) -> list:
    """这个域名下的所有身份，按创建时间从早到晚（list_identities 本来就是这个顺序）"""
    domain = domain.lower()
    return [i for i in items if _domain_of(i) == domain]


def is_auto(item: dict) -> bool:
    """分组是「自动注册 …」的（自动注册成功的号）"""
    return (item.get("group") or "").startswith(AUTO_GROUP_PREFIX)


def is_empty(item: dict) -> bool:
    """空身份：没分组、账号配置里除了邮箱什么都没有（这个脚本建出来的就是这种）"""
    return not item.get("group") and set(item.get("account") or {}) <= {"email"}


def never_registered(item: dict) -> bool:
    """注册没成功的：空身份（从来没有注册成功过）又被图片验证挡住、标了「跳过·图片验证」。
    2026-11-30 用户定：这种不算进域名的 9 个上限，可以删掉身份重新建。
    自动注册成功过的老号即使被图片验证跳过也不算这种（号是好的，只是这次登录没过），照样占名额、不删"""
    return is_empty(item) and (item.get("note") or "").strip() == SKIP_CAPTCHA_NOTE


def counted(items: list, domain: str) -> list:
    """算进域名身份数上限的身份：这个域名下的所有身份，去掉注册没成功的"""
    return [i for i in members(items, domain) if not never_registered(i)]


def email_list(ctx) -> list:
    """参数「成员邮箱列表」→ 小写、去重、合法邮箱（一行一个，也认逗号/分号/空格分隔）"""
    raw = str(ctx.param("member_emails", "") or "")
    out, seen = [], set()
    for item in re.split(r"[\s,;]+", raw):
        email = item.strip().strip("<>()[]").lower()
        if not email or "@" not in email or email in seen:
            continue
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            ctx.log(f"成员邮箱格式不对，跳过：{item.strip()}")
            continue
        seen.add(email)
        out.append(email)
    return out


def prepare_list_members(ctx, emails: list, admin_email: str) -> list:
    """按邮箱列表准备成员身份：已有就复用（锁定的跳过），没有就新建（指纹唯一、代理先空着）。
    返回能用的身份名，顺序和列表一致。"""
    by_email = {str(i.get("email") or i["name"]).lower(): i for i in list_identities()}
    names = []
    for email in emails:
        if admin_email and email == admin_email:
            continue
        item = by_email.get(email)
        if item is None:
            try:
                create_identity(email, None)
            except Exception as e:
                ctx.log(f"成员 {email} 建不出来：{e}，跳过")
                continue
            item = next((i for i in list_identities() if str(i.get("email") or i["name"]).lower() == email), None)
            if item is None:
                ctx.log(f"成员 {email} 建出来但没找到，跳过")
                continue
            by_email[email] = item
            ctx.log(f"新建成员身份：{email}")
        if item.get("locked"):
            ctx.log(f"成员 {email} 已锁定，跳过")
            continue
        names.append(item["name"])
    return names


def drop_unregistered(ctx, domain: str) -> list:
    """把这个域名下注册没成功的身份删掉（给新建的腾地方）。锁定的、浏览器还开着的不删。返回删掉的身份名。
    删除不能恢复：整个身份目录（指纹、登录状态）都没了；它们本来就没有账号，建过的子域名记录留在队伍记录里"""
    import threading

    dropped = []
    for item in members(list_identities(), domain):
        if not never_registered(item):
            continue
        name = item["name"]
        if item.get("locked") or is_running(name):
            ctx.log(f"  {name} 注册没成功，但{'已锁定' if item.get('locked') else '浏览器还开着'}，先不删")
            continue
        try:
            delete_identity(name)
            dropped.append(name)
            ctx.log(f"  删掉注册没成功的身份 {name}（空身份，备注「{SKIP_CAPTCHA_NOTE}」）")
        except Exception as e:
            ctx.log(f"  {name} 没删掉：{str(e)[:100]}")
    if dropped:
        threading.Thread(target=purge_deleted, daemon=True, name="purge").start()   # 真正删文件放后台
    return dropped


def is_used(item: dict) -> bool:
    """备注是排除标记（管理员 / 成员）的：已经在某一队里了，不能再用"""
    return (item.get("note") or "").strip() in USED_NOTES


def is_available(item: dict) -> bool:
    """可用身份：自动注册分组的或空身份，没用过、没锁定"""
    return (is_auto(item) or is_empty(item)) and not is_used(item) and not item.get("locked")


def is_kyc(item: dict) -> bool:
    """以前当管理员订阅时被要 KYC 的号（移到了 GG 分组、备注 kyc，见 move_banned）。
    它们**能当成员、不能当管理员**（12-05 用户：「成员在KYC状态是可以进入小组的 只有管理员不能是KYC状态」）：
    开team车把它们放进成员候选（排在别的成员后面），选管理员时排除。真被封的号（GG 分组里备注不是 kyc 的）照旧不用。
    要付钱的开pro车不用它们（那边用的是 is_available）"""
    return ((item.get("group") or "") == BAN_GROUP and (item.get("note") or "").strip().lower() == KYC_NOTE
            and not item.get("locked"))


PICK_TRIES = 60      # 随机取域名最多抽这么多次


def pick_domain(passed: list = None) -> str:
    """随机取一个域名，三种不要、接着抽下一个：
      - 已经建过队（订阅成功过）的：那些域名的身份已经用掉了（11-30 用户：「不要再用这个域名测试了」）；
      - 域名下已经有管理员 / 成员的（按备注认，team_roles）：一个域名只做一个 team（12-01 用户定：
        「随机出来的域名 如果已经有管理员和成员了 那么就跳过 一个域名只做一个team」）。记录里没有、但身份上留着
        这些备注的域名（以前别的办法建的队、中途失败留下的）也靠它挡住；
      - 身份数大于 SKIP_OVER（9）的：整个域名跳过（11-30 晚用户定：「随机出来的域名成员大于 9 了应该直接跳过，继续随机域名」。
        这种域名多是早先那批号，当晚抽到一个 13 个身份的，选出的管理员做完过引导、名下组织还被封）。
        数的时候注册没成功的不算（同域名上限的算法）。
    passed 给了就把跳过的域名和原因记进去（给日志用）。抽满 PICK_TRIES 次都不合适返回 ''"""
    record = load_record()
    done = {d for d, entry in record.items()
            if any(t.get("status") == "subscribed" for t in (entry or {}).get("teams") or [])}
    # 管理员被封过 BANNED_ADMINS_GIVE_UP 个的域名也不要了（见 banned_admins）
    done |= {d for d in record if banned_admins(d, record) >= BANNED_ADMINS_GIVE_UP}
    items = list_identities()
    for _ in range(PICK_TRIES):
        domain = random_domain().lower()
        if domain in done or domain in _BUSY["domains"]:      # 别的队正在做的域名也不要（几队同时做）
            continue
        admins, joined = team_roles(items, domain)
        if admins or joined:
            if passed is not None:
                passed.append(f"{domain}（已经有一队：管理员 {admins} 个、成员 {joined} 个）")
            continue
        count = len(counted(items, domain))
        if count > SKIP_OVER:
            if passed is not None:
                passed.append(f"{domain}（{count} 个身份）")
            continue
        return domain
    return ""


def banned_admins(domain: str, record: dict = None) -> int:
    """这个域名下有几个管理员是登录后发现被封的（含订阅时要 KYC 的，都记成 banned）。累计到 BANNED_ADMINS_GIVE_UP 个
    就放弃这个域名：这种多半是整批被封的域名，成员也是废的，付了钱也凑不满人。
    12-02 用户定（选的方案 2）：0z0hy2.rest 的号是 11-09 同一批封的，前两个管理员都被封，换到第三个才订阅成功（$500），
    结果成员 4 个里封了 3 个，域名又到了 9 个身份的上限，席位凑不满"""
    teams = ((record if record is not None else load_record()).get(domain) or {}).get("teams") or []
    return len({t.get("admin") for t in teams if t.get("status") == "banned"})


def team_roles(items: list, domain: str) -> tuple:
    """这个域名下已经在某一队里的身份有几个：(管理员, 成员)。按备注认：管理员 / 管理员·已完成、成员 / 成员·已加入"""
    notes = [(i.get("note") or "").strip() for i in members(items, domain)]
    return (sum(n in (ADMIN_NOTE, ADMIN_DONE_NOTE) for n in notes), sum(n in (MEMBER_NOTE, MEMBER_DONE_NOTE) for n in notes))


def has_team(items: list, domain: str) -> str:
    """这个域名是不是已经有一队了：有就返回一句原因，没有返回 ''。一个域名只做一个 team（12-01 用户定）"""
    domain = domain.lower()
    if any(t.get("status") == "subscribed" for t in (load_record().get(domain) or {}).get("teams") or []):
        return "记录里已经订阅成功过一队"
    admins, joined = team_roles(items, domain)
    return f"已经有管理员 {admins} 个、成员 {joined} 个（看备注）" if admins or joined else ""


def _clean_domain(text) -> str:
    domain = str(text or "").strip().lower().lstrip("@")
    if domain and ("." not in domain or "@" in domain or " " in domain):
        raise ValueError(f"域名格式不对：{domain}（例如 example.com）")
    return domain


def _new_name(domain: str, taken: set) -> str:
    """随机用户名@域名，不和已有身份的名字、邮箱重（不分大小写）"""
    for _ in range(50):
        name = f"{random_username()}@{domain}"
        if name.lower() not in taken:
            break
    else:
        name = f"{random_username()}{int(time.time()) % 10000}@{domain}"
    taken.add(name.lower())
    return name


def _describe(item: dict) -> str:
    return (f"{item.get('email') or item['name']} | 分组：{item.get('group') or '（未分组）'} | "
            f"备注：{item.get('note') or '（无）'} | 创建：{item.get('created_at')}"
            + (" | 已锁定" if item.get("locked") else ""))


# ---------- 记录 ----------

def load_record() -> dict:
    try:
        data = json.loads(RECORD.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def record_lock():
    """改 config/domain_flow.json 时拿的锁：几队同时做时，读出来—改—写回去这一串不能两条线程穿插（会丢掉另一队刚写的）。
    这个模块在面板进程里会有两份（订阅流程自己一份、「成员加入团队」import 的一份），锁得放在只有一份的地方：
    挂在 task_runner 模块上（它不会被重新加载）"""
    import task_runner
    lock = getattr(task_runner, "_domain_flow_record_lock", None)
    if lock is None:
        lock = task_runner._domain_flow_record_lock = threading.RLock()
    return lock


def save_record(domain: str, entry: dict) -> None:
    """把这个域名的统计结果和角色记下来（先写临时文件再替换）"""
    with record_lock():
        data = load_record()
        data[domain] = {**data.get(domain, {}), **entry, "updated": time.strftime("%Y-%m-%d %H:%M:%S")}
        RECORD.parent.mkdir(parents=True, exist_ok=True)
        tmp = RECORD.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
        os.replace(tmp, RECORD)


# ---------- 各步骤 ----------

def fill(ctx, domain: str, items: list, dry_run: bool) -> tuple[list, int]:
    """第 3 步：不足 FILL_TO 个就建空身份补上。返回（新建的身份名, 只查看时本来要建几个）"""
    found = counted(items, domain)     # 注册没成功的不算
    if len(found) > SKIP_OVER:
        ctx.log(f"已有 {len(found)} 个身份（大于 {SKIP_OVER}），跳过创建")
        return [], 0
    need = FILL_TO - len(found)
    if need <= 0:
        ctx.log(f"已有 {len(found)} 个身份（{FILL_TO}~{SKIP_OVER} 之间），不用补")
        return [], 0
    if dry_run:
        ctx.log(f"需要补 {need} 个到 {FILL_TO} 个（只查看，未创建）")
        return [], need
    taken = {v.lower() for i in items for v in (i["name"], i.get("email")) if v}
    created = []
    for n in range(1, need + 1):
        meta = create_identity(_new_name(domain, taken), None)   # 代理留空，不随机生成
        created.append(meta["name"])
        ctx.log(f"  新建 [{n}/{need}] {meta['name']}（空身份，没配代理）")
    return created, 0


def create_more(ctx, domain: str, count: int, why: str) -> list:
    """身份不够用了（开通的席位多、管理员或成员被跳过把备用耗光了）：再建 count 个空身份。
    一个域名下最多 DOMAIN_MAX 个身份（11-30 用户定；12-05 用户再次强调：「最大9的限制不能破」），到上限就不建了。
    返回新建身份的 item 列表（可能比要的少，或者是空的）。注册没成功的（never_registered）不算进上限，建之前先把它们删掉"""
    drop_unregistered(ctx, domain)
    items = list_identities()
    total = len(counted(items, domain))
    n = min(int(count), max(0, DOMAIN_MAX - total))
    if n <= 0:
        ctx.log(f"{why}：还差 {count} 个身份，但 {domain} 已经有 {total} 个（上限 {DOMAIN_MAX} 个），不能再建")
        return []
    ctx.log(f"{why}：再建 {n} 个空身份" + (f"（差 {count} 个，但 {domain} 上限 {DOMAIN_MAX} 个、现有 {total} 个，只能建 {n} 个）" if n < count else ""))
    taken = {v.lower() for i in items for v in (i["name"], i.get("email")) if v}
    names = []
    for k in range(1, n + 1):
        meta = create_identity(_new_name(domain, taken), None)   # 代理留空，不随机生成
        names.append(meta["name"])
        ctx.log(f"  新建 [{k}/{n}] {meta['name']}（空身份，没配代理）")
    fresh = {i["name"]: i for i in list_identities()}
    return [fresh[name] for name in names if name in fresh]


def stock_member_proxies(ctx) -> int:
    """把参数「成员代理」文本框里的内容存进成员代理池，返回池里现在一共几条"""
    import member_proxies

    text = str(ctx.param("member_proxies", "") or "")
    if ctx.param("member_proxies_sync", False):
        # 弹框里的文本框是面板带出来的池子内容（用户在上面增删过）：提交回来的就是池子现在该有的样子，整份替换
        got = member_proxies.replace(text)
        if got["added"] or got["removed"] or got["used"] or got["bad"]:
            ctx.log(f"成员代理：池子按文本框更新，现在 {got['total']} 条（新加 {got['added']}、去掉 {got['removed']}"
                    + (f"、以前用掉过没收的 {got['used']}" if got["used"] else "")
                    + (f"、格式不对没收的 {len(got['bad'])}：{'、'.join(got['bad'][:3])}…" if got["bad"] else "") + "）")
    elif text.strip():
        # 命令行或者旧页面传来的：往池子里加
        got = member_proxies.add(text)
        ctx.log(f"成员代理：新加 {got['added']} 条"
                + (f"，池里已经有的 {got['duplicate']} 条" if got["duplicate"] else "")
                + (f"，以前用掉过、没再加的 {got['used']} 条" if got["used"] else "")
                + (f"，格式不对没加的 {len(got['bad'])} 条（{'、'.join(got['bad'][:3])}…）" if got["bad"] else ""))
    return len(member_proxies.pool())


def pick_member_proxy(ctx) -> str:
    """成员代理池里第一条能用的（先不取走：订阅成功时才算用掉）。连不上、出口不在支持地区的挪到「不能用」里，接着看下一条。
    池子空了返回 ''。先测一下是因为这条代理要等订阅扣款之后才用得上，那时候才发现不能用就晚了"""
    import member_proxies
    import network
    from claude_regions import supported_region

    while True:
        # 池里第一条没被别的队占着的（几队同时做时，订阅成功前这条代理还留在池里，得自己记着谁占了）
        # 别的任务（另一个脚本：开pro车 / 开team车）正占着的也跳过，见 member_proxies 里「占用」那一段
        line = next((x for x in member_proxies.pool()
                     if x not in _BUSY["proxies"] and not member_proxies.held_by_other(x, _OWNER)), "")
        if not line:
            return ""
        member_proxies.hold(line, _OWNER)       # 先占上；下面测出来不能用会从池里拿走（占用跟着去掉）
        shown = mask_proxy(normalize_proxy(line))
        why = ""
        for attempt in (1, 2):
            try:
                exit_info = network.lookup_exit(saved_proxy(line))
            except Exception as e:
                why = f"连不上（{str(e).splitlines()[0][:60] if str(e) else type(e).__name__}）"
                time.sleep(2)
                continue
            if supported_region(exit_info.get("region")):
                ctx.log(f"这一队的成员代理：{shown}（出口 {exit_info.get('ip')} {exit_info.get('region')}）；"
                        f"池里连它还有 {len(member_proxies.pool())} 条")
                return line
            why = f"出口 {exit_info.get('ip')} 在 {exit_info.get('region') or '认不出的地区'}，不在支持地区"
            break
        member_proxies.drop(line, why)
        ctx.log(f"成员代理 {shown} 不能用：{why}；已从池里挪出，换下一条")


def add_members(ctx, out, domain: str, team: dict, count: int) -> list:
    # 按邮箱列表的队：备用就是列表里还没进队的那些，用完就没了（不再新建身份）
    spare = [m for m in team.get("spare_members") or [] if m]
    if spare:
        import team_proxy
        names = spare[:count]
        team["spare_members"] = spare[count:]
        for name in names:
            set_note(name, MEMBER_NOTE)
        team.setdefault("members", []).extend(names)
        try:
            team_proxy.write_local_proxy(names, ctx.log, proxy=team.get("member_source_proxy"))
        except team_proxy.ProxySubdomainError as e:
            # 这一队没用「源代理 + 子域名」那一套（[proxy_subdomain] 没配）：补位成员按自己现有的代理设置走，不拦
            ctx.log(f"补位成员的本地代理没写（{str(e)[:120]}）：按成员自己现有的代理设置走")
        ctx.log(f"从成员列表补 {len(names)} 个：{'、'.join(names)}（列表里还剩 {len(team['spare_members'])} 个）")
        return names
    if str(team.get("member_source") or "") == "list":
        return []

    """成员加入到一半备用不够了：新建身份当成员——备注标「成员」、加进这一队、写好本地代理（这一队的源代理原样）。
    上架用的子域名不在这里要：上架时从这一队空着的里拿，不够才向接口要（team_member_proxy.host_for / add_hosts）。
    返回新成员的名字（建不出来就是空列表）"""
    import team_proxy

    fresh = create_more(ctx, domain, count, "备用成员不够")
    # 上面可能删掉了注册没成功的身份：从这一队的成员里拿掉（状态和子域名记录留着，另记一笔）
    alive = {i["name"] for i in list_identities()}
    gone = [m for m in team.get("members") or [] if m not in alive]
    if gone:
        team["members"] = [m for m in team["members"] if m in alive]
        team.setdefault("members_deleted", []).extend(gone)
        for m in gone:
            (team.setdefault("member_status", {}).setdefault(m, {}))["deleted"] = time.strftime("%Y-%m-%d %H:%M:%S")
    names = [i["name"] for i in fresh]
    if not names:
        return []
    for name in names:
        set_note(name, MEMBER_NOTE)
    team.setdefault("members", []).extend(names)
    # 被删掉的成员（注册没成功的空身份）名下要是记着子域名（以前的队伍是每人一个）：放回空着的那一堆，
    # 以后谁上架谁拿（接口真的写 DNS、没有删除，少建一条是一条）
    proxies = team.setdefault("member_proxies", {})
    freed = [proxies.pop(m) for m in team.get("members_deleted") or [] if m in proxies]
    if freed:
        team.setdefault("subdomains_free", []).extend(freed)
        ctx.log(f"被删成员名下的 {len(freed)} 个子域名放回空着的，上架时接着用")
    ctx.log(f"给 {len(names)} 个新成员写本地代理（这一队的源代理原样）")
    team_proxy.write_local_proxy(names, ctx.log, proxy=team.get("member_source_proxy"))
    team.setdefault("members_added", []).extend(names)
    return names


def can_lead(ctx, item: dict) -> bool:
    """这个身份能不能当管理员：要过 KYC 的号不能（订阅会被要求做身份验证）；「用哪种身份」选了老身份只能是老号、
    选了新身份只能是空身份（成员不受这个限制：老身份模式下成员不够会用新身份补）"""
    if is_kyc(item):
        return False
    kind = identity_kind(ctx)
    return is_auto(item) if kind == "old" else is_empty(item) if kind == "new" else True


def assign_roles(ctx, domain: str, pool: list) -> tuple[dict, list, dict]:
    """第 6 步：随机选一个管理员，其余是成员；改备注并把这一队记下来。返回（管理员, 成员名单, 各自原来的备注）"""
    # 隐藏参数 admin_first：指定谁当管理员（它在可用身份里才算数，只管第一次选；它被跳过后换人还是随机；不受「用哪种身份」限制）
    want = str(ctx.param("admin_first", "") or "").strip().lower()
    named = lambda i: want and want in (i["name"].lower(), (i.get("email") or "").lower()) and not is_kyc(i)
    leads = [i for i in pool if can_lead(ctx, i) or named(i)]
    if not leads:
        raise RuntimeError("可用身份里没有能当管理员的（要过 KYC 的号、老身份模式下的新身份都只能当成员）")
    admin = next((i for i in leads if named(i)), None) or random.choice(leads)
    member_names = [i["name"] for i in pool if i["name"] != admin["name"]]
    old_notes = {i["name"]: i.get("note") or "" for i in pool}
    ctx.log(f"{'按指定的' if want and want in (admin['name'].lower(), (admin.get('email') or '').lower()) else '随机'}选中管理员：{admin['name']}（原备注：{old_notes[admin['name']] or '（无）'}），备注改成「{ADMIN_NOTE}」")
    set_note(admin["name"], ADMIN_NOTE)
    for name in member_names:
        set_note(name, MEMBER_NOTE)
    ctx.log(f"成员 {len(member_names)} 个，备注改成「{MEMBER_NOTE}」：{'、'.join(member_names)}")
    return admin, member_names, old_notes


def restore_notes(ctx, old_notes: dict) -> None:
    """管理员没打开成功：这一队的备注改回原样，这些身份下次还能用"""
    for name, note in old_notes.items():
        try:
            set_note(name, note)
        except Exception as e:
            ctx.log(f"  {name} 的备注没改回去：{e}")


class RunLog:
    """一次运行的完整日志：面板日志框里显示一份（ctx.log），另存一份到 logs/domain_flow/<时间>_<域名>.log。
    detail() 只写文件不上面板（子脚本自己的逐行日志、出问题时读到的页面内容）"""

    def __init__(self, ctx, domain: str):
        self._ctx = ctx
        RUN_LOG_DIR.mkdir(parents=True, exist_ok=True)
        self.path = RUN_LOG_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}_{domain}.log"
        self.detail(f"===== 域名流程 {time.strftime('%Y-%m-%d %H:%M:%S')}  域名 {domain} =====")

    def detail(self, text: str) -> None:
        try:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(text.rstrip("\n") + "\n")
        except OSError:
            pass

    def log(self, message: str, quiet: bool = False) -> None:
        self.detail(f"{time.strftime('%H:%M:%S')} {message}")
        if quiet:                     # 收尾时用：任务已经被取消的话 ctx.log 会再抛「已取消」
            try:
                self._ctx._report("running", str(message))
            except Exception:
                pass
        else:
            self._ctx.log(message)


class StepFailed(RuntimeError):
    def __init__(self, index: int, title: str, script: str, message: str):
        super().__init__(f"第 {index} 步「{title}」失败：{message}")
        self.index, self.title, self.script, self.message = index, title, script, message


def _last_run_lines(status: dict) -> list:
    """子任务状态里，最后一次执行的那一段日志（从最后一条「—— … ——」分隔行开始）"""
    log = status.get("log") or []
    start = max((i for i, line in enumerate(log) if line.startswith("——")), default=0)
    return log[start:]


def show_progress(ctx, mark: dict = None, **fields) -> None:
    """报进度给面板的进度条（12-01 用户：「缺一个进度条展示 完全不知道任务执行到哪了」）。状态都记在 ctx 上
    （订阅流程和「成员加入团队」各有一份这个模块，不能放模块变量里）。fields：
      teams / team   一共几队 / 现在第几队（1 起）      domain   这一队的域名
      asteps / msteps / seats   管理员几步 / 一个成员几步（含上架）/ 几个席位——算百分比用
      stage   prep（选域名、补身份）/ admin / member      seat   第几个席位的成员
      step / steps / label / who   现在第几步 / 共几步 / 这一步叫什么 / 哪个身份
    mark = {成员: 第几个席位}：记下来，run_step 靠它知道正在做的是管理员还是第几个成员。
    百分比 = （做完的队 + 这一队做到的步数 / 这一队的总步数）/ 总队数。进度只是给人看的，出什么错都不影响流程"""
    fn = getattr(ctx, "progress", None)
    if not callable(fn):
        return
    try:
        p = fn()
        if mark:
            fields["marks"] = {**(p.get("marks") or {}), **mark}
        p = {**p, **fields}
        teams = max(1, int(p.get("teams") or 1))
        team = min(teams, max(1, int(p.get("team") or 1)))
        admin, member, seats = int(p.get("asteps") or 0), int(p.get("msteps") or 0), int(p.get("seats") or 0)
        step = max(0, int(p.get("step") or 0) - 1)
        if p.get("stage") == "admin":
            units = min(step, admin)
        elif p.get("stage") == "member":
            units = admin + (max(1, int(p.get("seat") or 1)) - 1) * member + min(step, member)
        else:
            units = 0
        whole = admin + seats * member
        fields.update(teams=teams, team=team,
                      pct=round((team - 1 + (min(1.0, units / whole) if whole else 0)) / teams * 100, 1))
        fn(**fields)
    except Exception:
        pass


def run_step(ctx, out: RunLog, name: str, index: int, title: str, script: str, params: dict, timeout: int,
             total: int = 0) -> str:
    """在管理员浏览器里执行一步，等它跑完。成功返回它的结果文字，失败抛 StepFailed"""
    out.log(f"[{index}/{total or len(ADMIN_STEPS)}] {title}（{script}）")
    try:
        seat = ((ctx.progress() or {}).get("marks") or {}).get(name)
    except Exception:
        seat = None
    show_progress(ctx, who=name, stage="member" if seat else "admin", seat=seat, step=index,
                  steps=total or len(ADMIN_STEPS), label=title)
    started = time.monotonic()
    try:
        task = ctx.run_script(name, script, params, confirm_no_proxy=True)
        status = ctx.wait_task(name, task["task_id"], timeout=timeout)
    except Exception as e:
        if type(e).__name__ == "TaskCancelled":
            raise
        out.detail(f"    （下发或等待出错：{type(e).__name__}: {e}）")
        raise StepFailed(index, title, script, str(e) or type(e).__name__) from e
    took = time.monotonic() - started
    for line in _last_run_lines(status):
        out.detail(f"    | {line}")
    message = str(status.get("message") or status.get("state"))
    if status.get("state") != "done":
        out.log(f"    ✗ {took:.1f}s {message}")
        raise StepFailed(index, title, script, message)
    out.log(f"    ✓ {took:.1f}s {message}")
    return message


def fresh_browser(ctx, out: RunLog, name: str, total: int = 0) -> None:
    """登录前把这个身份浏览器里的旧数据清干净（算第 0 步），失败抛 StepFailed。
    清什么：磁盘上的 HTTP 缓存（profile/cache2，只删不看内容）、全部 cookie、claude.ai 的本地存储；指纹不动。
    为什么（2026-11-30 实测）：登录验证那一步的 hCaptcha，同一批号不清时 5/5 弹选图题，清了之后 3/3 静默通过
    （其中 1 个连代理都没换）。上一次留下的 hCaptcha 访客标识、Cloudflare 凭证、设备标识都会被带过去。
    旧的登录状态会一起清掉——反正接下来就是重新登录。浏览器开着删不了磁盘缓存，所以开着就先关掉"""
    import identity_store
    if not identity_store.has_profile(name):
        # 这个身份的浏览器还没打开过（刚新建的空身份）：里面什么都没有，不用清（省掉开一次页面的十来秒）。
        # 在成员机上的问成员机（多机）
        out.log(f"{name} 的浏览器还没打开过，不用清数据")
        return
    if is_running(name):
        close_admin(ctx, out, name, force=True)
        for _ in range(40):
            if not is_running(name):
                break
            time.sleep(0.5)
    if not is_running(name):
        identity_store.clear_disk_cache(name)    # 在成员机上的交给成员机删（它在下一次开浏览器之前删）
    run_step(ctx, out, name, 0, "登录前清浏览器数据", "clear_site_data", {}, 180, total)


def is_banned(message: str) -> bool:
    """这条失败是不是「账号被封禁」：子脚本明说了，或者报错里的页面地址是 claude.ai/restricted（被封的号登录后都被带到那里）"""
    return BANNED_MARK in message or "claude.ai/restricted" in message


KYC_NOTE = "kyc"      # 订阅时被要求做身份验证（KYC）的号的备注（12-02 用户：「kyc的备注kyc」）


def move_banned(out, name: str, note=None, why: str = "") -> None:
    """被封禁的号：移到 BAN_GROUP 分组，备注改回流程动它之前的样子（note 没给就从队伍记录里找）。
    why 给了报错原文：是订阅时要 KYC 的（按封号处理的那种），备注写成 KYC_NOTE，好和真被封的区分开"""
    set_group(name, BAN_GROUP)
    if "KYC" in (why or ""):
        set_note(name, KYC_NOTE)
        out.log(f"{name} 订阅时要做身份验证（KYC）：已移到「{BAN_GROUP}」分组，备注写成「{KYC_NOTE}」", quiet=True)
        return
    set_note(name, original_note(name) if note is None else note)
    out.log(f"{name} 被封禁：已移到「{BAN_GROUP}」分组，备注改回原样", quiet=True)


def original_note(name: str) -> str:
    """流程给它改备注之前的原备注（记在队伍记录的 old_notes 里）；找不到是空"""
    entry = load_record().get(name.rsplit("@", 1)[-1].lower()) or {}
    for team in reversed(entry.get("teams") or []):
        note = (team.get("old_notes") or {}).get(name)
        if note and note not in USED_NOTES:
            return note
    return ""


def rebuild_identity(ctx, out, name: str) -> None:
    """换指纹：关掉并删掉这个身份的浏览器，用同一个名字（邮箱）新建一个——新指纹、新 profile。
    分组、备注、代理、账号配置里除邮箱外的内容都放回去；原来浏览器里的 Cookie、登录状态没了，不能恢复。
    锁定的身份不动（抛 RuntimeError）。
    为什么（2026-11-30 实验，用户提的验证办法）：登录弹 hCaptcha 选图题是跟着浏览器指纹走的——同一个指纹换三个出口都弹，
    同一个邮箱、同一个出口换了指纹就过；清浏览器数据、重开窗口、等一会儿都没用"""
    item = next((i for i in list_identities() if i["name"] == name), None)
    if item is None:
        raise RuntimeError(f"没有这个身份：{name}")
    if item.get("locked"):
        raise RuntimeError(f"身份「{name}」已锁定，不能重建")
    if "@" not in name:
        # 老式身份：身份名不是邮箱（邮箱另存在账号配置里）。新建身份时名字里没有 @ 会被自动补一个随机域名，
        # 建出来的就不是它了——11-30 hannah5（邮箱在 tas3ci.forum）就这样被删掉、建到了别的域名下。这种不重建
        raise RuntimeError(f"身份「{name}」的名字不是邮箱（老式身份），不能按同名重建")
    group, note = item.get("group"), item.get("note")
    proxy = load_meta(name).get("proxy")
    node = load_meta(name).get("node") or ""     # 在哪台成员机上（多机）：重建后还在那台，成员机看到指纹变了会删掉旧浏览器数据
    extra = {k: v for k, v in (load_account(name) or {}).items() if k != "email"}
    if is_running(name):
        close_admin(ctx, out, name, force=True)
        for _ in range(40):
            if not is_running(name):
                break
            time.sleep(0.5)
    for attempt in range(8):
        try:
            delete_identity(name)
            break
        except RuntimeError:          # 浏览器刚退出，文件还被占着
            if attempt == 7:
                raise
            time.sleep(1.0)
    purge_deleted()
    create_identity(name, None)
    if node:
        import identity_store
        identity_store.set_node(name, node)
    if proxy:
        set_proxy(name, proxy)
    if group:
        set_group(name, group)
    if note:
        set_note(name, note)
    if extra:
        save_account(name, {**load_account(name), **extra})
    out.log(f"已重建 {name}：原来的浏览器删掉了，用同一个邮箱新建（新指纹、新 profile）；"
            f"分组「{group or '无'}」、备注「{note or ''}」、代理 {mask_proxy(proxy) or '（空）'} 都放回去了")


# 失败了可以重试的步骤：{脚本: (最多重试几次, 退回几步再做)}（12-05 用户要求）。
# 进来的条件：这个脚本重跑时自己会先打开 / 刷新它要的页面、先看已经做到哪一步（做过的跳过），再跑一遍不会重复做、不会多扣钱。
#   team_sso            打开管理后台重新看：域名验证过、SSO 配好、JIT 开着的部分都跳过
#   team_admin_unseat   直接打开成员页；已经是无席位就不改
#   team_billing        自己刷新付款页再填（不点 Subscribe）
#   open_url            重新打开网址
#   team_seats_upgrade  重新打开改席位对话框读现在几个，已经是目标数就不付款；点了确认购买之后的报错带 NO_RETRY_MARK，不重试
#   team_join           退回一步：重新打开邀请链接再点 Join team
#   login_sso           退回两步：重新打开登录页、填邮箱，再走 SSO
# 不进来的：付款（team_subscribe）、发登录邮件 / 打开 magic link（它们各自有针对性的重试）、选职业 / 存邀请链接（页面走过了就回不去）、
# 上架（会在平台上多建账号）。弹选图题、账号被封、SSO 登录了但没进团队、报错里带 NO_RETRY_MARK 的（等 DNS 等到超时这种，再等一遍也没用）都不重试
RETRY_STEPS = {"team_sso": (2, 0), "team_admin_unseat": (2, 0), "team_billing": (1, 0), "open_url": (1, 0),
               "team_seats_upgrade": (2, 0), "team_join": (1, 1), "login_sso": (1, 2)}
NO_RETRY_MARK = "（不重试）"        # 子脚本报错里带这几个字 = 重试也没用（或者可能已经扣了钱），直接按失败处理
NO_TEAM_MARK = "没进团队"            # login_sso：SSO 登录成功但不在团队里（席位满了），重试也进不去


def retry_back(script: str, message: str, done: int):
    """这一步失败了要不要重试：要的话返回退回几步（0 = 原地再做），不要返回 None"""
    rule = RETRY_STEPS.get(script)
    if not rule or done >= rule[0]:
        return None
    if any(mark in message for mark in (CAPTCHA_MARK, BANNED_MARK, NO_RETRY_MARK, NO_TEAM_MARK, "claude.ai/restricted", BAD_EXIT)):
        return None
    return rule[1]


def do_steps(ctx, out, name: str, steps: list, clear: bool = True, proxy_tpl: str = "", rebuild_upto: int = 0,
             start: int = 1, stop: int = 0, progress=None) -> str:
    """在这个身份的浏览器里依次做 steps（[(标题, 脚本, 参数, 最多等几秒)]）的第 start~stop 步，返回最后一步的结果文字；
    失败抛 StepFailed。管理员、成员、指定管理员重跑都走这里：
      - 从第 1 步开始时：老号（分组「自动注册…」）一律先重建浏览器换指纹（参数 rebuild_old，11-30 用户定）；
        不是老号的先清浏览器数据（clear）。刚重建的浏览器是全新的，不用再清；
      - 第 1 步面板说出口不在支持地区、又给了代理模板：换个 sessID 再来，最多 3 次；
      - 老号在前 rebuild_upto 步里弹了选图题：同邮箱换指纹（rebuild_identity）从第 1 步重来，最多 REBUILD_TRIES 次，
        还弹才把错抛出去。空身份弹题直接抛出去：调用方把它标成跳过，之后删掉、换一个新邮箱的新身份。
    progress(做完了第几步)：每做完一步调一次，换指纹重来时回到 0"""
    stop = min(stop or len(steps), len(steps))
    index, rebuilt, rolls, last = start, 0, 0, ""
    restarted = 0        # 订阅后卡在过渡页，重启过几次浏览器
    fresh = False        # 浏览器是不是刚重建的（全新的，不用清数据）
    item = next((i for i in list_identities() if i["name"] == name), None) if start == 1 else None
    # 老号 = 分组「自动注册…」的：邮箱在 claude.ai 已经注册过，只能留着这个邮箱换指纹。
    # 空身份弹题不在这里换指纹：照旧标成跳过，之后删掉、另建一个**新邮箱**的新身份顶上
    # （11-30 用户定：空身份换指纹时邮箱也换新的，免得一个邮箱收太多次登录邮件）
    old = item is not None and is_auto(item) and not item.get("locked")
    if old and ctx.param("rebuild_old", True):
        out.log(f"{name} 是老号（分组「{item.get('group')}」）：登录前先重建浏览器（换指纹）")
        try:
            rebuild_identity(ctx, out, name)
            fresh = True
        except Exception as err:
            if type(err).__name__ == "TaskCancelled":
                raise
            out.log(f"重建没成（{str(err)[:120]}），用原来的浏览器接着做")
    cleared = False      # 这一轮已经清过浏览器数据（重试回到第 1 步时不再清一遍）
    retried = {}         # 每一步已经重试了几次
    while index <= stop:
        title, script, params, timeout = steps[index - 1]
        try:
            if index == 1 and clear and not fresh and not cleared:
                fresh_browser(ctx, out, name, len(steps))
                cleared = True
            last = run_step(ctx, out, name, index, title, script, step_params(ctx, script, params), timeout, len(steps))
        except StepFailed as e:
            if index == 1 and proxy_tpl and BAD_EXIT in e.message and rolls < 3:
                rolls += 1
                meta = set_proxy(name, random_proxy(proxy_tpl))
                out.log(f"出口不在支持地区，换一个：{mask_proxy(meta.get('proxy'))}（第 {rolls}/3 次）")
                continue
            back = retry_back(script, e.message, retried.get(index, 0))
            if back is not None and index - back >= start:
                # 能重试的步骤（见 RETRY_STEPS）：页面上偶尔卡一下（新标签页没开出来、按钮没出现…），刷新页面再做一次往往就过了
                # （12-05 用户：「刚刚SSO跳转问题 刷新页面重试可能就成功了 但是直接就进入失败了 把可以重试的步骤 都做好健壮性」）
                retried[index] = retried.get(index, 0) + 1
                again = index - back
                out.log(f"{name} 第 {e.index} 步「{e.title}」没成：{e.message[:160]}；"
                        + (f"从第 {again} 步「{steps[again - 1][0]}」" if back else "刷新页面")
                        + f"重试（第 {retried[index]}/{RETRY_STEPS[script][0]} 次）")
                ctx.sleep(2.0, 3.5)
                index = again
                continue
            if CAPTCHA_MARK in e.message and old and index <= rebuild_upto and rebuilt < REBUILD_TRIES:
                out.log(f"{name} 在第 {e.index} 步弹了选图题：换指纹（删掉浏览器、同邮箱重建）从头再登录"
                        f"（第 {rebuilt + 1}/{REBUILD_TRIES} 次）")
                try:
                    rebuild_identity(ctx, out, name)
                except Exception as err:
                    if type(err).__name__ == "TaskCancelled":
                        raise
                    out.log(f"换指纹没成（{str(err)[:120]}），按弹题处理")
                    raise e from err
                rebuilt += 1
                fresh = True
                index = 1
                if progress:
                    progress(0)
                continue
            # 订阅成功后页面卡在过渡页（「Welcome to <团队名>」，不跳到邀请成员那一屏）：重启浏览器、直接打开邀请成员那一屏，
            # 再做这一步，最多 PENDING_RESTARTS 次。钱已经扣了，不能停在这儿
            # （12-03 lisa_thompson37@pgy4iy.christmas 第一次遇到；用户：「这种情况一般重启浏览器就可以解决」）
            stuck = re.search(r"/create/team/pending/([0-9a-f-]{36})", e.message) if script == "team_invite" else None
            if stuck and restarted < PENDING_RESTARTS:
                restarted += 1
                out.log(f"{name} 订阅后页面卡在过渡页不跳：重启浏览器、直接打开邀请成员那一屏再接着做"
                        f"（第 {restarted}/{PENDING_RESTARTS} 次）")
                close_admin(ctx, out, name, force=True)
                for _ in range(40):
                    if not is_running(name):
                        break
                    time.sleep(0.5)
                try:
                    run_step(ctx, out, name, index, "重启后打开邀请成员那一屏", "open_url",
                             {"url": f"https://claude.ai/create/team/invites?for={stuck.group(1)}"}, timeout, len(steps))
                except StepFailed as again:
                    out.log(f"重启后没打开邀请成员那一屏：{again.message[:160]}")
                continue
            raise
        if progress:
            progress(index, last)
        index += 1
    return last


def _task_status(name: str) -> dict:
    from task_runner import task_status   # 这里才 import：全局脚本只在面板进程里跑，task_runner 一定已经加载
    return task_status(name) or {}


def diagnose(ctx, out: RunLog, name: str, failed_script: str) -> None:
    """出问题时在管理员窗口里读一遍当时的页面，写进运行日志；不在付款页就再截一张图。全是只读的，自己出错不管"""
    todo = [("_inspect", {})] + ([] if failed_script in NO_SCREENSHOT else [("_screenshot", {})])
    for script, params in todo:
        try:
            task = ctx._services["run_script"](name, script, params, confirm_no_proxy=True)
            deadline = time.monotonic() + 60
            status = {}
            while time.monotonic() < deadline:
                status = _task_status(name)
                if status.get("id") != task["task_id"] or status.get("state") not in ("queued", "running", "waiting"):
                    break
                time.sleep(0.5)
            out.detail(f"    --- 出问题时的页面（{script}）---")
            for line in _last_run_lines(status):
                out.detail(f"    | {line}")
            if script == "_screenshot" and status.get("state") == "done":
                out.log(f"    出问题时的截图：{status.get('message')}", quiet=True)
        except Exception as e:
            out.detail(f"    （读页面 {script} 没成功：{type(e).__name__}: {e}）")


def set_admin_proxy(out: RunLog, name: str, template: str):
    """给管理员换上按模板生成的代理（随机 sessID / sid）。返回原来的代理（没有是 None）"""
    old = load_meta(name).get("proxy")
    meta = set_proxy(name, random_proxy(template))
    out.log(f"管理员代理：{mask_proxy(old) or '（无）'} → {mask_proxy(meta.get('proxy'))}")
    return old


def clear_admin_proxy(out: RunLog, name: str):
    """管理员不用代理：把它身份里的代理清空，浏览器走本地环境（2026-11-30 用户定的规矩）。返回原来的代理（没有是 None）"""
    old = load_meta(name).get("proxy")
    set_proxy(name, None)
    out.log(f"管理员代理：{mask_proxy(old) or '（无）'} → 清空，走本地环境")
    return old


def same_proxy_as_members(out: RunLog, name: str, member_proxy: str):
    """管理员用和成员一样的代理（12-01 用户定，勾了「管理员使用代理」时）：这一队的成员源代理原样写进它的身份。
    和写成员的本地代理是同一个做法（set_proxy：用户名里的 os_linux 存成 os_windows）。返回原来的代理（没有是 None）"""
    old = load_meta(name).get("proxy")
    meta = set_proxy(name, member_proxy)
    out.log(f"管理员代理：{mask_proxy(old) or '（无）'} → {mask_proxy(meta.get('proxy'))}（和这一队成员用的是同一条）")
    return old


def apply_admin_proxy(ctx, out: RunLog, name: str, proxy_tpl: str, member_proxy: str):
    """给管理员定代理，返回它原来的代理：
      - 命令行给了代理模板（隐藏参数 proxy）：按模板换一个随机的；
      - 勾了「管理员使用代理」：和这一队成员一样（member_proxy = 这一队的成员源代理）；
      - 都没有（默认）：清空，走本地环境（11-30 用户定的规矩）；
      - 分段执行的母号（admin_keep_proxy，没给模板时）：不动，它的代理是建身份时定下的"""
    if proxy_tpl:
        return set_admin_proxy(out, name, proxy_tpl)
    if ctx.param("admin_keep_proxy", False):
        old = load_meta(name).get("proxy")
        out.log(f"管理员代理不动：{mask_proxy(old) or '（没配代理，走本地环境）'}", quiet=True)
        return old
    if ctx.param("admin_use_proxy", False):
        if member_proxy:
            return same_proxy_as_members(out, name, member_proxy)
        out.log("勾了「管理员使用代理」，但找不到这一队的成员代理，管理员按不用代理处理", quiet=True)
    return clear_admin_proxy(out, name)


def _member_proxy_of_admin(name: str) -> str:
    """这个管理员带的那一队记下的成员源代理（指定管理员重跑时用）；没有记录返回 ''"""
    entry = load_record().get(name.rsplit("@", 1)[-1].lower()) or {}
    for team in reversed(entry.get("teams") or []):
        if team.get("admin") == name and team.get("member_source_proxy"):
            return team["member_source_proxy"]
    return ""


class _Quiet:
    """取消之后 ctx.log 会再抛「已取消」；收尾时的提示改用它，写不进日志就算了"""

    def __init__(self, ctx):
        self._ctx = ctx

    def log(self, message):
        try:
            self._ctx._report("running", str(message))
        except Exception:
            pass


class _LogTo:
    """包一层 ctx：log 同时写进运行日志，其它原样转给真正的 ctx"""

    def __init__(self, ctx, out: RunLog):
        self._ctx, self._out = ctx, out

    def log(self, message):
        self._out.detail(f"{time.strftime('%H:%M:%S')} {message}")
        self._ctx.log(message)

    def __getattr__(self, attr):
        return getattr(self._ctx, attr)


def step_params(ctx, script: str, params: dict) -> dict:
    """运行时往某一步的参数里加东西：打开登录页那一步带上「先清 cf_clearance」"""
    if script == "open_url" and ctx.param("clear_cf", False):
        return {**params, "clear_cf": True}
    if script == "team_billing":
        plan = seat_plan(ctx)                             # 付款页调席位：开通这次设置的席位数
        return {**params, "premium": plan["premium"], "standard": plan["standard"], "card": getattr(_TL, "card", "") or ""}
    if script == "team_seats_upgrade" and "premium" not in params:   # 接着做中断的一队时目标数已经从队伍记录带进来了
        target = upgrade_plan(ctx) or seat_plan(ctx)      # 升级席位：改成这次设置的目标数
        return {**params, "premium": target["premium"], "standard": target["standard"]}
    return params


# ---- 几队同时做时共用的东西（12-01 用户：「改成多线程并发多个team执行」）----
# 每队一条线程。选域名、取成员代理、挑卡这三件事要「看一眼再占上」，两队同时看会挑到同一个，所以用 _PICK 排队，
# 挑到的记进 _BUSY（占着）；这一队做完（run_one 收尾）再放开。一队一队做的时候这些也照走，只是没人抢
_PICK = threading.RLock()
_BUSY = {"domains": set(), "proxies": set(), "cards": {}}    # cards：{卡的编号: 占着、还没扣的钱}
_OWNER = f"{os.getpid()}-{time.time():.3f}-{id(_BUSY)}"      # 这一份脚本的记号：占代理时写上，好和别的任务区分
_TL = threading.local()       # 这条线程（这一队）的：card = 付款用的卡的编号，held = 占着的东西
TEAM_STAGGER = 6              # 几队同时做时，后一队比前一队晚几秒开始（别同一秒开一堆窗口）


def _held() -> dict:
    if not hasattr(_TL, "held"):
        _TL.held = {"domain": "", "proxy": "", "card": None}
    return _TL.held


def release_card() -> None:
    """这一队占着的卡额度放开（扣完款记了账、被拒付要换卡、这一队结束时）"""
    with _PICK:
        hold = _held().get("card")
        if hold:
            left = _BUSY["cards"].get(hold[0], 0) - hold[1]
            if left > 0.005:
                _BUSY["cards"][hold[0]] = left
            else:
                _BUSY["cards"].pop(hold[0], None)
        _held()["card"] = None


def release_all() -> None:
    """这一队结束：占着的域名、成员代理、卡额度都放开"""
    with _PICK:
        held = _held()
        _BUSY["domains"].discard(held.get("domain"))
        _BUSY["proxies"].discard(held.get("proxy"))
        if held.get("proxy"):
            try:
                import member_proxies
                member_proxies.release(held["proxy"])     # 没用掉的（这一队没订阅成）放开；用掉的早就不在池里了
            except Exception:
                pass
        release_card()
        held.update(domain="", proxy="")
    _TL.card = ""
SEAT_PRICE = {"premium": 125, "standard": 25}       # 每席月付多少美元，用来算这一队要付多少、挑余额够的卡
CARD_RISK = "卡风控"         # team_subscribe 付款被拦（…_payment_flow_banned）时报错里带的字：号按封号处理，卡也关掉（12-03 用户定）
CARD_DECLINED = "卡被拒付"     # team_subscribe 认出是卡的问题时报错里带的字（那边写的是同样的字）


def pick_card(ctx, plan: dict, budget: float = 0):
    """这一队用哪张卡：卡号管理里按顺序第一张开着、没过期、余额够付的。返回 (卡, 订阅要付多少)；
    卡号管理里一张卡都没有（没在用这个功能）返回 (None, 金额)，付款页照旧用 [team_billing] 里那张；
    有卡但没有一张能用，抛 RuntimeError。
    budget：这张卡一共要够付多少（设了升级席位时 = 升级后的月费，订阅 + 补差价都从这张卡扣）；不给就按开通的席位算"""
    import card_store
    price = plan_price(plan)
    need = max(price, budget or 0)
    _TL.card = ""
    if not card_store.managed():
        return None, price
    with _PICK:
        release_card()                       # 换卡时：原来那张占着的先放开
        card = card_store.pick(need, held=_BUSY["cards"])
        if card is None:
            busy = sum(_BUSY["cards"].values())
            raise RuntimeError(f"卡号管理里没有能付 ${need} 的卡（{card_store.why_none(need)}"
                               + (f"；别的队正占着 ${busy:.0f} 还没扣" if busy else "") + "）")
        _BUSY["cards"][card["id"]] = _BUSY["cards"].get(card["id"], 0) + need
        _held()["card"] = (card["id"], need)
    _TL.card = card["id"]
    return card, price


def sso_record(said: dict, log=None) -> dict:
    """SSO 两段都做完之后写进队伍记录的 sso：ok（开好 JIT 就算成，12-05 用户：「开启JIT后可以标记成功」）、两段的结果；
    勾了 Restrict 的另记 restrict 开没开成（它没开成不影响 ok）"""
    import team_sso
    finish = said.get("finish") or said.get("all") or ""
    out = {"ok": True, "at": time.strftime("%Y-%m-%d %H:%M:%S"), "message": finish[:300]}
    if said.get("setup"):
        out["setup"] = said["setup"][:300]
    if team_sso.RESTRICT_TEXT in finish:
        out["restrict"] = team_sso.RESTRICT_FAIL_MARK not in finish
        if not out["restrict"] and log:
            log(f"SSO 已配好（JIT 已开）；{team_sso.RESTRICT_FAIL_MARK}")
    return out


CONSOLE_TIMEOUT = 660   # Console 买额度那一步（console_topup.MAX_SECONDS 是 600，多留一点）


def console_wanted(ctx) -> bool:
    """这次要不要在 SSO 配好后去 Console 买额度：选了「配置SSO」并且勾了「配好 SSO 后管理员在 Console 买 API 额度」"""
    return sso_chosen(ctx) and bool(ctx.param("console_credits", False))


def console_topup(ctx, out, name: str, index: int) -> dict:
    """管理员在 Console 买 API 额度（scripts/console_topup.py），返回写进队伍记录的 console。
    成没成都不抛错（这一队已经付款、SSO 也配好了，后面成员照常做）：要身份验证 = 没扣款、记 idv；别的失败照实记下。
    只有被取消才往外抛"""
    params = {"amount": str(ctx.param("console_amount", "20") or "20"),
              "auto_reload": bool(ctx.param("console_auto_reload", False)), "full_name": "admin"}
    started = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        message = run_step(ctx, out, name, index, "Console 买 API 额度（真实扣款）", "console_topup", params, CONSOLE_TIMEOUT, index)
        failed = ""
    except StepFailed as e:
        message, failed = e.message, e.message
    said = load_account(name).get("console_topup") or {}
    fresh = str(said.get("at") or "") >= started          # 这一次写的结果（不是以前留下的）
    status = said.get("status") if fresh else ("failed" if failed else "done")
    record = {"ok": not failed and status in ("bought", "done"), "status": status, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
              "amount": int(params["amount"]), "message": message[:300]}
    if fresh and said.get("org"):
        record["org"] = said["org"]
    if status == "idv":
        out.log("Console 买额度要做身份验证（Persona），没扣款，跳过；"
                + ("验证长链接存在管理员账号配置 console_idv_link" if said.get("idv_link_saved") else "验证长链接没拿到（原因见上面这一步的日志）"),
                quiet=True)
    elif failed:
        out.log(f"Console 买额度没做成（这一队后面照常做）：{failed[:200]}", quiet=True)
    return record


def console_text(record: dict) -> str:
    """队伍记录里 Console 买额度的结果，一句话（给最后的汇总用）"""
    if not record:
        return ""
    status = record.get("status")
    if status == "bought":
        return f"Console 已买 ${record.get('amount')} 额度"
    if status == "idv":
        return "Console 买额度要身份验证，没扣款"
    if status == "skipped":
        return "Console 已经过了引导，没买"
    if record.get("ok"):
        return f"Console：{str(record.get('message') or '')[:80]}"
    return f"Console 买额度没做成（{str(record.get('message') or '')[:80]}）"


def apply_upgraded_seats(team: dict, account: dict, log=None) -> bool:
    """升级席位做成了（team_seats_upgrade 写在管理员账号配置的 team_seat_quantities，组织对得上）：队伍记录里的 seats 改成升级后的，
    原来开通的记到 seats_opened。成员加入按 seats 算要几个人。返回改没改"""
    got = account.get("team_seat_quantities") or {}
    want = team.get("seats_upgrade_to")
    if not want or not got or (got.get("org") and team.get("org") and got.get("org") != team.get("org")):
        return False
    now = {"premium": int(got.get("premium") or 0), "standard": int(got.get("standard") or 0)}
    if now != {"premium": int(want.get("premium") or 0), "standard": int(want.get("standard") or 0)}:
        return False
    if team.get("seats") != now:
        team.setdefault("seats_opened", dict(team.get("seats") or {}))
        team["seats"] = now
        team["seats_upgraded_at"] = got.get("at") or time.strftime("%Y-%m-%d %H:%M:%S")
        if got.get("paid"):
            team["seats_upgrade_paid"] = got["paid"]
        if log:
            log(f"席位已升级：{seat_text(team['seats_opened'])} → {seat_text(now)}" + (f"（今天实付 {got['paid']}）" if got.get("paid") else ""))
    return True


def record_upgrade_payment(ctx, said: str, card, admin: str, domain: str, target: dict, last4: str = "") -> None:
    """升级席位那一步扣了钱：记总账，卡的余额减掉（读结果里的「今天实付 $99.95」；没付款、读不到金额就不记）。记账出错不影响流程"""
    import card_store
    m = re.search(r"今天实付 -?\$([\d,]+\.\d{2})", said or "")
    if not m or "没有付款" in (said or ""):
        return
    paid = float(m.group(1).replace(",", ""))
    org = re.search(r"组织 ([0-9a-f-]{36})", said or "")
    try:
        card_store.record_payment({"last4": last4 or (card_store.last4(card) if card else ""), "label": (card or {}).get("label") or "",
                                   "card_id": (card or {}).get("id") or "", "account": admin, "domain": domain,
                                   "org": org.group(1) if org else "", "seats": f"升级到 {seat_text(target)}",
                                   "amount": paid, "status": "paid", "note": "升级席位（按剩余天数补差价）"})
        if card:
            left = card_store.charge(card["id"], paid, f"{domain} {admin} 升级席位")
            ctx.log(f"升级席位：卡 {card_store.describe(card)} 记了一笔 ${paid:.2f}"
                    + (f"，余额还有 ${left['balance']:.2f}" if left.get("balance") is not None else ""))
    except Exception as err:
        ctx.log(f"升级席位的账没记上（{type(err).__name__}: {err}），到「卡号管理」里手动改一下")


def close_admin(ctx, out, name: str, force: bool = False) -> None:
    """结束后关掉管理员的浏览器（参数 close；force=True 时不看参数，一定关）。关不掉只记一笔，不影响结果"""
    if not force and not ctx.param("close", False):
        return
    try:
        task = ctx._services["run_script"](name, "close_browser", {}, confirm_no_proxy=True)
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            status = _task_status(name)
            if status.get("id") != task["task_id"] or status.get("state") not in ("queued", "running", "waiting"):
                break
            time.sleep(0.5)
        out.log(f"已关闭 {name} 的浏览器窗口", quiet=True)
    except Exception as e:
        out.log(f"{name} 的浏览器没关掉（可能本来就没开着）：{str(e)[:80]}", quiet=True)


def rerun_admin(ctx, wanted: str, proxy_tpl: str, start: int = 1, stop: int = 0) -> str:
    """只对指定的身份重跑管理员那几步：不选域名、不建身份、不改备注、不记队伍。给了代理模板才换它的代理"""
    low = wanted.strip().lower()
    item = next((i for i in list_identities() if low in (i["name"].lower(), (i.get("email") or "").lower())), None)
    if item is None:
        raise ValueError(f"没有这个身份：{wanted}")
    if item.get("locked"):
        raise RuntimeError(f"身份「{item['name']}」已锁定，不能执行")
    name = item["name"]
    out = RunLog(ctx, f"rerun_{_domain_of(item) or 'unknown'}")
    out.log(f"指定管理员重跑：{_describe(item)}")
    if proxy_tpl or start == 1:
        # 从头重跑：和正常流程一样——默认不用代理、走本地环境；勾了「管理员使用代理」就用它那一队成员的代理
        apply_admin_proxy(ctx, out, name, proxy_tpl, _member_proxy_of_admin(name))
    else:
        out.log(f"代理不动（从中间接着做，浏览器已经开着）：{mask_proxy(item.get('proxy')) or '（没配代理，走本地环境）'}")
    started, last = time.monotonic(), ""
    try:
        if start > 1:
            out.log(f"从第 {start} 步开始（前面的步骤跳过）")
        steps = admin_steps(ctx)
        stop = min(stop or len(steps), len(steps))
        if stop < len(steps):
            out.log(f"做到第 {stop} 步为止")
        last = do_steps(ctx, out, name, steps, clear=bool(ctx.param("clear_data", True)), proxy_tpl=proxy_tpl,
                        rebuild_upto=LOGIN_STEPS, start=start, stop=stop)
    except StepFailed as e:
        if is_banned(e.message):
            close_admin(ctx, out, name, force=True)
            move_banned(out, name, item.get("note") if (item.get("note") or "") not in USED_NOTES else None, why=e.message)
            out.log(f"完整日志：{out.path}", quiet=True)
            raise RuntimeError(f"指定管理员 {name} 第 {e.index} 步发现{BANNED_MARK}，已移到「{BAN_GROUP}」分组并关窗口；完整日志 {out.path}") from e
        if CAPTCHA_MARK in e.message:
            set_note(name, SKIP_CAPTCHA_NOTE)
            close_admin(ctx, out, name, force=True)
            out.log(f"{name} 在第 {e.index} 步出了图片验证：备注改成「{SKIP_CAPTCHA_NOTE}」、窗口已关；完整日志：{out.path}", quiet=True)
            raise RuntimeError(f"指定管理员 {name} 第 {e.index} 步{CAPTCHA_MARK}，已标记跳过并关窗口；完整日志 {out.path}") from e
        if e.index > 1:
            diagnose(ctx, out, name, e.script)
        close_admin(ctx, out, name)
        out.log(f"完整日志：{out.path}", quiet=True)
        raise RuntimeError(f"指定管理员 {name} {e}；完整日志 {out.path}") from e
    except BaseException:
        close_admin(ctx, out, name)
        raise
    close_admin(ctx, out, name)
    out.log(f"第 {start}~{stop} 步共用时 {time.monotonic() - started:.0f}s；完整日志：{out.path}")
    return (f"指定管理员 {name}：第 {start}~{stop} 步都走通了（{last}）；"
            + ("窗口已关" if ctx.param("close", False) else "窗口留着") + f"，没点 Subscribe；完整日志 {out.path}")


RESUME_DAYS = 7      # 中断的队伍只看最近这么多天的
RESUME_SHOW = 2      # 下拉里只列最近的这么多队（12-03 用户：「只加载最近2个号就好了」）
# 这样停下的不列（12-03 用户：「重跑要排除KYC和封号的情况」）：重跑也是白跑
NO_RESUME = re.compile(r"封禁|KYC|idv|_banned|claude\.ai/restricted", re.I)


def _last_error(team: dict) -> str:
    """这一队运行日志里最后一条失败（✗ 那一行）；读不到返回 ''"""
    try:
        lines = Path(str(team.get("run_log") or "")).read_text("utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    # 一个运行日志里可能换过几个管理员（前一个 KYC、换下一个）：只看选中这一队的管理员之后的部分
    admin = str(team.get("admin") or "")
    start = max((n for n, line in enumerate(lines) if "选中管理员" in line and admin in line), default=0)
    return next((line for line in reversed(lines[start:]) if "✗" in line), "")


def _stopped_index(team: dict) -> int:
    m = re.match(r"\s*(\d+)", str(team.get("stopped_at") or ""))
    return int(m.group(1)) if m else 0


def _paid_org(admin: str) -> tuple:
    """这个管理员付过款没有（看扣款总账）：(付过没有, 组织 ID)"""
    try:
        import card_store
        rows = [r for r in card_store.ledger() if r.get("account") == admin and r.get("status") == "paid"
                and float(r.get("amount") or 0) > 0]
    except Exception:
        rows = []
    return bool(rows), (rows[-1].get("org") or "" if rows else "")


def _ago(at: float) -> str:
    """距离现在多久：「8 分钟前」「3 小时 12 分钟前」「2 天 5 小时前」"""
    minutes = max(0, int((time.time() - at) // 60))
    if minutes < 1:
        return "刚刚"
    if minutes < 60:
        return f"{minutes} 分钟前"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} 小时 {minutes} 分钟前"
    return f"{hours // 24} 天 {hours % 24} 小时前"


def unfinished_teams() -> list:
    """最近 RESUME_DAYS 天里中断的队伍（每个域名只看最后一队），给面板的「接着做中断的一队」下拉用。只读。
    每项 {value: "域名|管理员", text: 给人看的一行, kind, domain, admin}，kind 三种：
      restart  没付款就停下了（管理员的备注还是「管理员」，说明这一队还摆在那儿）→ 备注改回去，同一个域名、同一个管理员从头重做
      tail     已经付款，管理员后面几步（存邀请链接 / 选职业 / 改无席位）没做完 → 重启浏览器接着做，然后成员加入
      members  已经订阅，成员没加够 → 接着让成员加入（和「成员加入团队」脚本一样）"""
    import team_members_join
    who = {i["name"]: i for i in list_identities()}
    notes = {name: (i.get("note") or "").strip() for name, i in who.items()}
    pay_step = len(ADMIN_STEPS) + 1          # 点 Subscribe 是第几步
    oldest = time.time() - RESUME_DAYS * 86400
    found = []
    for domain, entry in load_record().items():
        teams = (entry or {}).get("teams") if isinstance(entry, dict) else None
        if not teams:
            continue
        team = teams[-1]
        admin = str(team.get("admin") or "")
        try:
            at = time.mktime(time.strptime(str(team.get("time") or ""), "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            continue
        if at < oldest or admin not in notes:
            continue
        # 管理员被封 / 要 KYC 的不列：已经移到 GG 分组的、备注是 kyc 的、或者当时就是因为这个停下的
        if (who[admin].get("group") == BAN_GROUP or notes[admin].lower() == KYC_NOTE
                or (team.get("status") == "failed" and NO_RESUME.search(_last_error(team)))):
            continue
        status, index = team.get("status"), _stopped_index(team)
        kind = text = ""
        if status == "subscribed":
            want = team_members_join.seat_total(team)
            joined = sum(1 for v in (team.get("member_status") or {}).values() if (v or {}).get("state") == "joined")
            if joined < want:
                kind, text = "members", f"已订阅，成员只加入了 {joined}/{want} → 接着让成员加入"
        elif status in ("failed", "cancelled"):
            paid = index > pay_step or _paid_org(admin)[0]
            if paid:
                kind, text = "tail", f"已付款，管理员停在第 {max(index, pay_step + 1)} 步 → 重启浏览器接着做，再让成员加入"
            elif notes.get(admin) == ADMIN_NOTE:
                kind, text = "restart", f"没付款，停在第 {index or '?'} 步 → 用原来的管理员从头重做"
        if kind:
            # 值里带上是哪一种、原来几个席位：弹框据此把席位带出来，没付款的可以改，付过款的改不了
            plan = team.get("seats") if isinstance(team.get("seats"), dict) else {}
            found.append({"value": f"{domain}|{admin}|{kind}|{int(plan.get('premium') or 0)}|{int(plan.get('standard') or 0)}",
                          "kind": kind, "domain": domain, "admin": admin, "at": at,
                          "text": f"{_ago(at)} · {domain} · {admin.split('@')[0]} · {text}（{str(team.get('time'))[5:16]}）"})
    return sorted(found, key=lambda t: -t["at"])[:RESUME_SHOW]


class _Params:
    """包一层 ctx：个别参数换成指定的值，其它原样转给真正的 ctx"""

    def __init__(self, ctx, **over):
        self._ctx, self._over = ctx, over

    def param(self, name, default=None):
        return self._over[name] if name in self._over else self._ctx.param(name, default)

    def __getattr__(self, attr):
        return getattr(self._ctx, attr)


def resume_team(ctx, value: str) -> str:
    """接着做中断的一队（value = "域名|管理员"，面板下拉里选的）。三种情况见 unfinished_teams"""
    import team_members_join
    key = "|".join(value.split("|")[:2])
    hit = next((t for t in unfinished_teams() if "|".join(t["value"].split("|")[:2]) == key), None)
    if hit is None:
        return f"{key.replace('|', ' ')}：这一队现在不是中断的状态了（可能已经接着做完，或者备注被改过），什么都没做"
    domain, admin, kind = hit["domain"], hit["admin"], hit["kind"]
    ctx.log(f"接着做中断的一队：{hit['text']}")
    team = ((load_record().get(domain) or {}).get("teams") or [])[-1]
    if kind == "restart":
        # 没付款：这一队当没组过——备注、管理员的代理改回原样，再照正常流程在这个域名上做，管理员还用它
        restore_notes(ctx, team.get("old_notes") or {})
        if "admin_old_proxy" in team:
            set_proxy(admin, team.get("admin_old_proxy"))
        was, now = team.get("seats") if isinstance(team.get("seats"), dict) else {}, seat_plan(ctx)
        ctx.log(f"{domain} 这一队的备注和管理员代理已改回原样，从头重做（管理员还是 {admin}）；"
                f"席位按这次弹框里填的：{seat_text(now)}"
                + (f"（上次是 {seat_text(was)}）" if was and dict(was) != dict(now) else ""))
        return run_one(_Params(ctx, domain=domain, admin_first=admin), {})

    out = RunLog(ctx, f"resume_{domain}")
    ctx = _LogTo(ctx, out)
    onboard = team_members_join.onboard_targets(ctx)
    want = team_members_join.seat_total(team)
    if kind == "tail":
        # 管理员剩下的步骤，按当初那一队排（和当时一样的步骤，「停在第几步」才对得上）：当初选了配置SSO 的带 SSO 两段；
        # 当初设了升级席位的（记录里 seats_upgrade_to）带升级那一步，按当初的目标数做，不看这次弹框里填的
        # （已经升级过的，那一步看到已经是目标数就什么都不点，不会重复扣款）
        upgrade_to = team.get("seats_upgrade_to")
        steps = build_steps(team.get("join_mode") == "sso", upgrade_to or None)
        pay_step = len(ADMIN_STEPS) + 1
        index = max(_stopped_index(team), pay_step + 1)
        org = team.get("org") or _paid_org(admin)[1] or load_account(admin).get("team_org") or ""
        script = steps[index - 1][1]
        if script == "team_invite":
            if not org:
                raise RuntimeError(f"{admin} 已经付款，但记录和总账里都没有组织 ID，没法直接打开邀请成员那一屏；"
                                   f"手动收尾后用「成员加入团队」接着做")
            url = f"https://claude.ai/create/team/invites?for={org}"
        else:
            url = "https://claude.ai/onboarding/role" if script == "onboarding_role" else "https://claude.ai/admin-settings/members"
        show_progress(ctx, teams=1, team=1, domain=domain, who=admin, stage="admin", label="重启浏览器接着做")
        close_admin(ctx, out, admin, force=True)
        for _ in range(40):
            if not is_running(admin):
                break
            time.sleep(0.5)
        try:
            run_step(ctx, out, admin, index, "重启浏览器，打开中断的那一屏", "open_url", {"url": url}, OPEN_TIMEOUT, len(steps))
            paid_card = team.get("card") or None
            sso_said = {}

            def upgraded(n: int, said: str = "") -> None:
                if 0 < n <= len(steps) and steps[n - 1][1] == "team_seats_upgrade":
                    record_upgrade_payment(ctx, said, paid_card, admin, domain, upgrade_to or {},
                                           (paid_card or {}).get("last4") or "")
                if 0 < n <= len(steps) and steps[n - 1][1] == "team_sso":
                    sso_said[steps[n - 1][2].get("phase") or "all"] = said or ""
            do_steps(ctx, out, admin, steps, clear=False, start=index, progress=upgraded)
        except StepFailed as e:
            if e.script == "team_sso":
                with record_lock():
                    teams = (load_record().get(domain) or {}).get("teams") or []
                    teams[-1] = {**teams[-1], "sso": {"ok": False, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                                      "error": e.message[:200], "phase": steps[e.index - 1][2].get("phase")},
                                 "stopped_at": f"{e.index} {e.title}"}
                    save_record(domain, {"teams": teams})
            diagnose(ctx, out, admin, e.script)
            out.log(f"完整日志：{out.path}", quiet=True)
            raise RuntimeError(f"{domain} 管理员 {admin} 接着做时{e}；窗口留着；完整日志 {out.path}") from e
        account = load_account(admin)
        if not account.get("team_invite_link"):
            raise RuntimeError(f"{admin} 的账号配置里没有邀请链接，这一队的记录没改；完整日志 {out.path}")
        with record_lock():
            teams = (load_record().get(domain) or {}).get("teams") or []
            teams[-1] = {**teams[-1], "org": account.get("team_org") or org, "invite_link": account.get("team_invite_link"),
                         "invite_expires": account.get("team_invite_expires"), "status": "subscribed", "stopped_at": ""}
            apply_upgraded_seats(teams[-1], account, ctx.log)      # 升级席位做成了：seats 改成升级后的
            if teams[-1].get("join_mode") == "sso" and (sso_said.get("finish") or sso_said.get("all")):
                teams[-1]["sso"] = sso_record(sso_said, ctx.log)    # SSO 第二段做完了：标记成功（成员按 SSO 进团队）
            save_record(domain, {"teams": teams})
        if not rotating(ctx):              # 要接着团队轮换的不关（轮换要用管理员的窗口）
            close_admin(ctx, out, admin)   # 关不关看配置项「管理员做完后关掉窗口」，默认不关
        set_note(admin, ADMIN_DONE_NOTE)
        ctx.log(f"管理员 {admin} 剩下的步骤做完了：{'窗口已关' if ctx.param('close', False) else '窗口留着'}，"
                f"备注改成「{ADMIN_DONE_NOTE}」，这一队的记录改成已订阅")

    # 成员加入（tail 做完接着做，或者本来就只差成员）：和「成员加入团队」脚本一样，记录整份读出来、做完一个存一次
    record = team_members_join.load_record()
    team = ((record.get(domain) or {}).get("teams") or [])[-1]
    want = team_members_join.seat_total(team)      # 重新算：上面接着做时可能刚升级了席位
    if not team.get("member_proxy_at") and not team.get("member_proxies"):
        import team_member_proxy
        team_member_proxy.prepare_team(team, ctx.log, hosts=want * team_members_join.host_slots(onboard))
        team_members_join.save_record(record)
    if team_members_join.sso_team(team) and rotating(ctx):
        # 接着做的这一队配好了 SSO、这次勾了团队轮换：成员交给团队轮换，不在这里一次性进队
        summary = start_rotation(ctx, out, domain)
        out.log(f"完整日志：{out.path}")
        return f"接着做 {domain}：{summary}；完整日志 {out.path}"
    show_progress(ctx, teams=1, team=1, asteps=0, domain=domain, stage="member", label="成员加入")
    summary = team_members_join.join_members(
        ctx, out, team, want, save=lambda: team_members_join.save_record(record),
        more=lambda n: add_members(ctx, out, domain, team, n),
        proxy_tpl=str(ctx.param("member_proxy", "") or "").strip(),
        clear=bool(ctx.param("clear_data", True)), parallel=bool(ctx.param("member_parallel", True)), onboard=onboard,
        sso=team_members_join.sso_team(team))      # 接着做：这一队当初配好了 SSO 就接着用 SSO，否则邀请链接
    team_members_join.save_record(record)
    out.log(f"完整日志：{out.path}")
    return f"接着做 {domain}：{summary}；完整日志 {out.path}"


def rotating(ctx) -> bool:
    """这次是不是选了「配置SSO」+ 勾了「配好 SSO 后启动团队轮换」"""
    return str(ctx.param("join_mode", "invite") or "invite") == "sso" and bool(ctx.param("rotate", False))


def start_rotation(ctx, out, domain: str) -> str:
    """启动这一队的团队轮换（全局脚本 team_rotate，按域名一份）。参数用开team车弹框里填的：轮换那一组、上架勾选、登录前那几项。
    返回一句结果；启动不了不抛，返回原因（这一队照样记成已订阅，可以在面板里手动启动团队轮换）"""
    import onboard_accounts
    import task_runner
    import team_members_join

    params = {"domain": domain, "dry_run": False,
              "interval": int(ctx.param("rotate_interval", 20) or 20), "threshold": int(ctx.param("rotate_threshold", 95) or 95),
              "max_members": int(ctx.param("rotate_max", 7) or 0), "admin_last": bool(ctx.param("rotate_admin_last", True)),
              "rebuild_old": bool(ctx.param("rebuild_old", True)), "clear_data": bool(ctx.param("clear_data", True)),
              "parallel": bool(ctx.param("member_parallel", True))}
    # 上架勾选原样带过去：S1 各账号（ccmax_s1、ccmax_s1__<账号>）和别的平台（suphive、ccgateways）
    prefix = onboard_accounts.MAIN_PARAM
    for key, value in (getattr(ctx, "_params", None) or {}).items():
        if key == prefix or key.startswith(prefix + "__") or key in team_members_join.ONBOARD_TARGETS:
            params[key] = bool(value)
    params["suphive_pool"] = str(ctx.param("suphive_pool", "") or "")      # suphive 上架到哪个池子，也带过去
    if ctx.param("rotate_afk", False):
        # 团队轮换挂机接着开的这一队：轮换也挂机，再开team车的参数就用这一次的（轮换那边会再套一遍必须改的那几项）
        params["afk"] = True
        params["afk_params"] = json.dumps(getattr(ctx, "_params", None) or {}, ensure_ascii=False, sort_keys=True)
    try:
        task_runner.start_global_job("team_rotate", params, services=getattr(ctx, "_services", None))
    except Exception as e:
        if type(e).__name__ == "TaskCancelled":
            raise
        text = f"团队轮换没启动起来：{e}（在面板里选「团队轮换」、域名填 {domain} 手动启动）"
        out.log(text, quiet=True)
        return text
    text = (f"已启动团队轮换（每 {params['interval']} 秒查一次用量，超过 {params['threshold']}% 踢出"
            + (f"，最多用 {params['max_members']} 个新成员" if params["max_members"] else "")
            + ("；挂机：收尾完成后自动再开下一队" if params.get("afk") else "") + "；总览页 /rotate 能看）")
    out.log(text, quiet=True)
    return text


def run_one(ctx, info: dict, use_domain: bool = True) -> str:
    """做一队（见 _run_one）。做完不管成没成，把这一队占着的域名、成员代理、卡额度放开"""
    try:
        return _run_one(ctx, info, use_domain)
    finally:
        release_all()


def _run_one(ctx, info: dict, use_domain: bool = True) -> str:
    """做一队：一个域名 → 补身份 → 管理员建 Team 并订阅 → 成员加入。返回一句结果。
    info 是给调用方看的：真的建了队（订阅过了）会写上 done=True、domain、problem（成员代理或成员加入出的问题，没有是空）；
    该停下来的情况（成员代理用完了）写上 stop。use_domain=False 时不看参数里指定的域名（连续做几队的第 2 队起）"""
    dry_run = bool(ctx.param("dry_run", False))
    plan = seat_plan(ctx)                  # 开通的席位（付款页订阅的数量）
    final = upgrade_plan(ctx, plan)        # 升级席位的目标（没设 / 和开通一样是 None）
    target = final or plan                 # 最后团队里有的席位：成员数、要几个身份、卡要够多少钱都按它算
    seats = sum(target.values())   # 一共几个席位
    joiners = member_count(ctx, seats)     # 让几个成员进团队（参数「成员数量」，默认和席位数一样）
    kind = identity_kind(ctx)              # 用哪种身份：any / new / old
    first_admin = str(ctx.param("admin_first", "") or "").strip().lower() if use_domain else ""
    proxy_tpl = str(ctx.param("proxy", "") or "").strip()
    list_emails = email_list(ctx)
    list_mode = bool(list_emails and first_admin)
    if proxy_tpl:
        random_proxy(proxy_tpl)   # 模板格式不对先报出来
    wanted_admin = str(ctx.param("admin", "") or "").strip()
    if wanted_admin:
        # 起始步骤的上限按「全部步骤」算（含订阅之后那几步）。11-30 出过事：上限还是旧的 10 步时，
        # 「从第 12 步开始」被截成了第 11 步——点订阅。好在订阅那一步自己会核对是不是在付款页，没有重复扣款
        start = int(ctx.param("start", 1) or 1)
        if not 1 <= start <= len(admin_steps(ctx)):
            raise ValueError(f"「从第几步开始」要在 1~{len(admin_steps(ctx))} 之间，现在是 {start}")
        return rerun_admin(ctx, wanted_admin, proxy_tpl, start, max(0, int(ctx.param("stop", 0) or 0)))
    items = list_identities()
    passed = []
    given = _clean_domain(ctx.param("domain", "")) if use_domain else ""
    if not given and "@" in first_admin:
        given = _clean_domain(first_admin.rsplit("@", 1)[1])     # 指定了管理员邮箱：这一队就用它的域名
    if given:
        # 指定的域名也守「一个域名只做一个 team」：已经有一队就不开始（不然会在同一个域名上再订阅一队）
        why = has_team(items, given)
        if why:
            info["stop"] = "指定的域名已经有一队"
            return f"{given}：{why}，一个域名只做一个 team，这次没有开始、没有扣款"
    with _PICK:
        domain = given or pick_domain(passed)
        if domain:
            _BUSY["domains"].add(domain)
            _held()["domain"] = domain
    if not domain:
        return (f"随机了 {PICK_TRIES} 次都没有合适的域名（不是已经有一队的，就是身份超过 {SKIP_OVER} 个的"
                + (f"，比如 {'、'.join(passed[:3])}" if passed else "") + "），这次没有开始")
    out = RunLog(ctx, domain)
    show_progress(ctx, domain=domain)
    ctx = _LogTo(ctx, out)        # 下面各步的 ctx.log 同时进运行日志
    if passed:
        ctx.log(f"随机到的域名里这些直接跳过了（已经有一队的、身份超过 {SKIP_OVER} 个的）：{'、'.join(passed)}")

    # 1~2 这个域名下现有的身份
    found = members(items, domain)
    ctx.log(f"域名 {domain}：现有 {len(found)} 个身份")
    for n, item in enumerate(found, 1):
        ctx.log(f"  [{n}] {_describe(item)}")

    # 3 补身份（按邮箱列表时不补：成员都在列表里）
    created, would_create = ([], 0) if list_mode else fill(ctx, domain, items, dry_run)
    if created:
        found = members(list_identities(), domain)

    # 4 统计可用身份
    auto = [i for i in found if is_auto(i) and is_available(i)]
    empty = [i for i in found if is_empty(i) and is_available(i)]
    # 要过 KYC 的号只当成员（排在最后，前面的不够才轮到它们）；只用新身份（空身份）时不用它们
    kyc = [i for i in found if is_kyc(i)] if kind != "new" else []
    pool = auto + empty + kyc
    if kind == "new":
        # 只用新身份：管理员、成员都只用空身份（不够就新建，见下面）。指定的管理员不受限制（是老号也留在里面当管理员）
        keep = empty
        named = [i for i in pool if first_admin and first_admin in (i["name"].lower(), (i.get("email") or "").lower()) and i not in keep]
        ctx.log(f"只用新身份（空身份）：{len(keep)} 个" + (f"，外加指定的管理员 {named[0]['name']}" if named else "")
                + f"；老号 {len(pool) - len(keep) - len(named)} 个这次不用")
        pool = keep + named
    elif kind == "old":
        # 老身份：管理员只从老号里挑；成员先用老号（再是要过 KYC 的号），不够就用新身份（空身份）补上、还不够就新建
        #（12-05 用户：「设置成员7 假如随机的域名只有4个身份 它就退出运行了 应该新增成员继续执行」；原来是老号不够就不做这个域名）
        pool = auto + kyc + empty
        ctx.log(f"管理员只用老号（{len(auto)} 个）；成员先用老号，不够再用新身份补" + (f"（现有新身份 {len(empty)} 个）" if empty else ""))
    if list_mode:
        # 按邮箱列表：管理员 + 列表里的成员，不受「用哪种身份」/分组/域名限制（母号注册完的分组是「母号」）
        all_items = list_identities()
        admin_item = next((i for i in all_items if first_admin in (i["name"].lower(), (i.get("email") or "").lower())), None)
        if admin_item is None:
            return f"找不到指定的管理员身份 {first_admin}（先注册母号），这次没有开始、没有扣款"
        if admin_item.get("locked"):
            return f"指定的管理员 {first_admin} 已锁定，这次没有开始、没有扣款"
        member_names = prepare_list_members(ctx, list_emails, first_admin)
        if not member_names:
            return f"成员邮箱列表里没有可用的成员（都在跳过/锁定里），这次没有开始、没有扣款"
        by_name = {i["name"]: i for i in list_identities()}
        pool = [admin_item] + [by_name[n] for n in member_names if n in by_name]
        joiners = len(pool) - 1
        ctx.log(f"按邮箱列表：管理员 {admin_item['name']}，成员 {joiners} 个（多出来的当备用）")
    if first_admin and not any(first_admin in (i["name"].lower(), (i.get("email") or "").lower()) for i in pool if not is_kyc(i)):
        return (f"{domain}：指定的管理员 {first_admin} 不在这个域名能当管理员的身份里"
                f"（要是分组「{AUTO_GROUP_PREFIX}…」的号或空身份，没锁定、没用过；要过 KYC 的号只能当成员），这次没有开始、没有扣款")
    used = [i for i in found if is_used(i)]
    locked = [i for i in found if not is_used(i) and i.get("locked") and (is_auto(i) or is_empty(i))]
    other = [i for i in found if not (is_auto(i) or is_empty(i) or is_kyc(i)) and not is_used(i)]
    ctx.log(f"可用身份 {len(pool)} 个 = 分组「{AUTO_GROUP_PREFIX}…」的 {len(auto)} 个 + 空身份 {len(empty)} 个"
            + (f" + 要过 KYC 的 {len(kyc)} 个（只当成员，不当管理员）" if kyc else ""))
    if used:
        ctx.log(f"  不算：备注是「{'」「'.join(USED_NOTES)}」的 {len(used)} 个（已经用过）：{'、'.join(i['name'] for i in used)}")
    if locked:
        ctx.log(f"  不算：锁定的 {len(locked)} 个：{'、'.join(i['name'] for i in locked)}")
    if other:
        ctx.log(f"  不算：别的分组 / 已有账号配置的 {len(other)} 个：{'、'.join(i['name'] for i in other)}")
    # 可用身份至少要这么多：大于 NEED_OVER，并且够 1 个管理员 + 成员数量。不够就在这个域名下新建空身份补上，
    # 但一个域名最多 DOMAIN_MAX（9）个身份，不能超（12-05 用户：「当前3个身份 但是我设置的成员数量是6 这个情况创建3个新的就好了
    # 最大9的限制不能破」）。建满 9 个也凑不够才不做这个域名。老身份模式也照样新建（新建的只当成员，管理员还是老号；原来是不新建）
    floor = joiners if kind == "old" else NEED_OVER
    need = max(floor + 1, joiners + 1)
    short = need - (len(pool) + would_create)
    if list_mode:
        short = 0        # 按邮箱列表：成员就是这些，不补建
    if short > 0:
        room = max(0, DOMAIN_MAX - len(found) - would_create)
        why = (f"可用身份不够让 {joiners} 个成员进团队（要 {need} 个，现在 {len(pool) + would_create} 个）"
               + ("；新建的只当成员，管理员还是老号" if kind == "old" else ""))
        if short > room:
            # 建满 DOMAIN_MAX 个也凑不够：一个都不建（免得白建几个用不上的身份），下面按「不够」收场
            ctx.log(f"{why}，{domain} 已有 {len(found) + would_create} 个身份、每个域名最多 {DOMAIN_MAX} 个，"
                    f"最多再建 {room} 个，凑不够，不新建" + ("（只查看）" if dry_run else ""))
        elif dry_run:
            ctx.log(f"{why}：还要新建 {short} 个（只查看，未创建）")
            would_create += short
        else:
            fresh = create_more(ctx, domain, short, why)
            found, empty, pool = found + fresh, empty + fresh, pool + fresh
            created = created + [i["name"] for i in fresh]
    if dry_run:
        total = len(pool) + would_create
        return (f"{domain}（只查看）：共 {len(found)} 个身份，可用 {len(pool)} 个"
                + (f"，新建 {would_create} 个后是 {total} 个" if would_create else "")
                + (f"，不大于 {floor}，流程会停在这里" if total <= floor
                   else f"，{joiners} 个成员进团队至少要 {joiners + 1} 个，不够，流程会停在这里" if total - 1 < joiners
                   else f"，够开通 {seat_text(plan)}席位" + (f"、再升级到 {seat_text(final)}" if final else "")
                        + f"（1 个管理员 + {joiners} 个成员加入，其余 {total - 1 - joiners} 个备用），正式执行会真实扣款"))

    # 5 够不够
    entry = {"total": len(found), "count": len(pool), "auto": [i["name"] for i in auto],
             "empty": [i["name"] for i in empty], "created_last_run": created}
    if len(pool) <= floor:
        save_record(domain, entry)
        return f"{domain}：可用身份只有 {len(pool)} 个（要大于 {floor}），已记录，流程到此为止"
    if len(pool) - 1 < joiners:
        # 开通几个席位就要几个成员加入，再加 1 个管理员
        save_record(domain, entry)
        return (f"{domain}：要开通 {seat_text(plan)}席位，至少要 {joiners + 1} 个可用身份（1 个管理员 + {joiners} 个成员），"
                f"现在只有 {len(pool)} 个，已记录，流程到此为止")

    # 这一队成员用的代理：成员代理池里第一条能用的（订阅成功时才算用掉）。池子空了就不开始——订阅之后才发现没代理就晚了
    with _PICK:
        member_proxy = pick_member_proxy(ctx)
        if member_proxy:
            _BUSY["proxies"].add(member_proxy)
            _held()["proxy"] = member_proxy
    if not member_proxy:
        info["stop"] = "成员代理用完了"
        return (f"{domain}：成员代理池是空的（或者剩下的都不能用），这一队没有开始、没有扣款；"
                f"在「成员代理」文本框里填上再执行（一行一条，一队用一条）")

    # 勾了上架的平台（ccmax S1 / suphive）：订阅之前先确认平台配了、能登录、能上架，不行就不开始
    import team_members_join
    onboard = team_members_join.onboard_targets(ctx)
    if onboard:
        try:
            team_members_join.check_platforms(onboard, ctx)
        except RuntimeError as e:
            info["stop"] = "上架的平台用不了"
            return f"{domain}：{e}；这一队没有开始、没有扣款（不想上架就把勾去掉）"
        ctx.log(f"成员加入后会上架到：{'、'.join(label for _, label in onboard)}（平台已确认能用）")

    # 这一队付款用的卡：卡号管理里挑一张余额够的；一张能用的都没有就不开始（12-01 用户：「使用时自动获取」）
    import card_store
    try:
        # 注意：这里的金额不能叫 need——上面的 need 是「要几个可用身份」，后面换管理员时还要用
        # （12-01 夜里出过：被这里盖成了 500，管理员遇到 KYC 换人时日志写「要 500 个」、白建了 3 个空身份、这一队也没换成人）
        card, price = pick_card(ctx, plan, plan_price(target))
    except RuntimeError as e:
        info["stop"] = "没有能用的卡"
        return f"{domain}：{e}；这一队没有开始、没有扣款（到面板的「卡号管理」里加卡、开卡或者改余额）"
    if card:
        balance = card.get("balance")
        ctx.log(f"这一队付款用的卡：{card_store.describe(card)}，"
                + (f"余额 ${balance:.2f}" if balance is not None else "余额没填（不按余额挑）") + f"，这次要付 ${price}"
                + (f"，升级到 {seat_text(final)} 还要按剩余天数补差价（月费 ${plan_price(final)}）" if final else ""))
    if final:
        ctx.log(f"升级席位：订阅 {seat_text(plan)}后，再升级到 {seat_text(final)}；成员按升级后的 {seats} 个席位加入")

    # 6~7 选管理员 → 管理员浏览器里一步步做；被图片验证拦下就跳过这个身份、换一个管理员再来
    skipped = []
    steps = admin_steps(ctx)
    subscribed = True            # 一定订阅（以前是个开关，11-30 用户定：这本来就是订阅脚本）
    sso_mode = sso_chosen(ctx)   # 单选：邀请链接 / 配置SSO（选了 SSO，管理员步骤里带 SSO 两段，见 build_steps）
    pick_kind = kind             # 参数「用哪种身份」（下面的 kind 会被改成「自动注册的号 / 空身份」这种说明）
    for attempt in range(1, MAX_ADMIN_TRIES + 1):
        if not any(can_lead(ctx, i) for i in pool):
            # 剩下的都不能当管理员（要过 KYC 的号；老身份模式下的新身份）。不是老身份模式就新建一个空身份当管理员；
            # 老身份模式建不出老号，到此为止（还没付款）
            fresh = create_more(ctx, domain, 1, "可用身份里没有能当管理员的") if pick_kind != "old" else []
            pool = fresh + pool
            created = created + [i["name"] for i in fresh]
            if not any(can_lead(ctx, i) for i in pool):
                out.log(f"完整日志：{out.path}", quiet=True)
                return (f"{domain}：能当管理员的身份一个都没有（剩下 {len(pool)} 个"
                        + ("要么是新身份、要么是要过 KYC 的号，选了老身份只能老号当管理员" if pick_kind == "old" else "都是要过 KYC 的号")
                        + f"），流程到此为止，没有扣款；完整日志 {out.path}")
        # 6 角色：随机选管理员（KYC 的号不选），其余是成员，都打上备注
        admin, member_names, old_notes = assign_roles(ctx, domain, pool)
        name = admin["name"]
        kind = "自动注册的号" if is_auto(admin) else "空身份"
        ctx.log(f"管理员 {name} 是{kind}；它的数据包记在 logs/ 下 capture_ 开头、带这个邮箱的 jsonl 文件里")
        spare_members = member_names[joiners:] if list_mode else []
        team = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "admin": name, "admin_kind": kind,
                "members": member_names[:joiners] if list_mode else member_names, "old_notes": old_notes,
                "run_log": str(out.path), "seats": dict(plan), "member_source_proxy": member_proxy}
        if list_mode:
            team["member_source"] = "list"
            team["spare_members"] = spare_members
            if spare_members:
                ctx.log(f"成员列表里多出来的 {len(spare_members)} 个当备用：{'、'.join(spare_members)}")
        if final:
            team["seats_upgrade_to"] = dict(final)     # 设了升级席位：升级成了再把 seats 改成它（见订阅之后抄账号配置那里）
        if sso_mode:
            team["join_mode"] = "sso"                  # 接着做中断的一队时据此排出同样的步骤（SSO 两段）
        if card:
            team["card"] = {"id": card["id"], "last4": card_store.last4(card), "label": card.get("label") or ""}
        # 管理员默认不用代理、走本地环境（11-30 用户定）；勾了「管理员使用代理」就和这一队成员用同一条（12-01）；
        # 命令行给了模板的按模板换
        team["admin_old_proxy"] = apply_admin_proxy(ctx, out, name, proxy_tpl, member_proxy)

        def record(status: str, step: str = "") -> int:
            with record_lock():
                teams = (load_record().get(domain) or {}).get("teams") or []
                teams.append({**team, "status": status, "stopped_at": step})
                save_record(domain, {**entry, "teams": teams})
                return len(teams)

        # 7 管理员浏览器里一步步做
        paying = {}                  # 这一队付款页填的卡（末 4 位），记总账用
        sso_said = {}                # SSO 两段各自的结果（setup / finish），写进队伍记录的 sso
        flow_started = time.monotonic()
        done, last = 0, ""
        alloc = {"thread": None, "error": None, "lines": []}     # 后台分配成员子域名：线程、出的错、它的日志

        def alloc_work() -> None:
            try:
                import team_member_proxy
                # 成员写本地代理；勾了上架才要子域名，有几个席位要几个（12-01 用户定）
                team_member_proxy.prepare_team(team, alloc["lines"].append, hosts=joiners * team_members_join.host_slots(onboard))
            except BaseException as err:
                alloc["error"] = err

        def alloc_finish():
            """等后台的子域名分配做完，把它的日志补进运行日志。返回它出的错（没开始过或者没出错是 None）"""
            if alloc["thread"] is None:
                return None
            alloc["thread"].join(180)
            for line in alloc["lines"]:
                out.log(line, quiet=True)
            alloc["lines"] = []
            if alloc["thread"].is_alive():
                return RuntimeError("套子域名接口 180 秒还没返回")
            return alloc["error"]

        try:
            def progress(n: int, said: str = "") -> None:
                nonlocal done
                done = n
                if n == len(ADMIN_STEPS):
                    # 付款页填完了：记下这次填的是哪张卡（末 4 位）。没在用卡号管理时只有从这句话里才知道
                    m = re.search(r"末 4 位 (\d{4})", said or "")
                    paying["last4"] = m.group(1) if m else (card_store.last4(card) if card else "")
                if n == len(ADMIN_STEPS) + 1 and alloc["thread"] is None:
                    # 实付多少：订阅那一步的结果里有「账单 paid 500.00 USD」，读不到就按席位数算
                    m = re.search(r"paid ([\d.]+) USD", said or "")
                    paid = float(m.group(1)) if m else float(price)
                    m = re.search(r"组织 ([0-9a-f-]{36})", said or "")
                    card_store.record_payment({
                        "last4": paying.get("last4") or (card_store.last4(card) if card else ""),
                        "label": (card or {}).get("label") or "", "card_id": (card or {}).get("id") or "",
                        "account": name, "domain": domain, "org": m.group(1) if m else "", "seats": seat_text(plan),
                        "amount": paid, "status": "paid"})
                    # 订阅成功了：这一队的成员代理到这里才算用掉（从池里删、记进用过的名单）；
                    # 成员的子域名现在就开始分配，和管理员剩下的几步同时做
                    # （套子域名接口一次要十几二十秒；订阅之前不分配——它真的写 DNS、没有删除）
                    import member_proxies
                    with _PICK:
                        member_proxies.take(member_proxy, domain)
                    if card:
                        # 卡的余额减掉这次付的（按席位数算的应付金额），记一笔。记账出错不影响流程
                        try:
                            left = card_store.charge(card["id"], paid, f"{domain} {name}")
                            ctx.log(f"卡 {card_store.describe(card)} 记了一笔 ${paid:.2f}"
                                    + (f"，余额还有 ${left['balance']:.2f}" if left.get("balance") is not None else ""))
                        except Exception as err:
                            ctx.log(f"卡的余额没记上（{type(err).__name__}: {err}），到「卡号管理」里手动改一下")
                        release_card()           # 钱已经扣了、账也记了：占着的额度放开
                    alloc["thread"] = threading.Thread(target=alloc_work, daemon=True, name="member-proxy")
                    alloc["thread"].start()
                if 0 < n <= len(steps) and steps[n - 1][1] == "team_seats_upgrade":
                    record_upgrade_payment(ctx, said, card, name, domain, target, paying.get("last4") or "")
                if 0 < n <= len(steps) and steps[n - 1][1] == "team_sso":
                    sso_said[steps[n - 1][2].get("phase") or "all"] = said or ""

            # 登录那几步弹选图题会先换指纹重来（do_steps）；换了 REBUILD_TRIES 次还弹才落到下面的「跳过」
            begin = 1
            while True:
                try:
                    last = do_steps(ctx, out, name, steps, clear=bool(ctx.param("clear_data", True)), proxy_tpl=proxy_tpl,
                                    rebuild_upto=LOGIN_STEPS, progress=progress, start=begin)
                    break
                except StepFailed as e:
                    # 卡被拒付（余额 / 额度不够、发卡方拒绝）：没有扣款。把这张卡关掉、换卡号管理里下一张能用的，
                    # 同一个管理员从付款页那一步重填、再点订阅；没有别的卡了才算失败
                    # （12-01 用户要的卡号管理第一次真用就碰上：记的余额和卡里实际的对不上）
                    if not (card and e.script == "team_subscribe" and CARD_DECLINED in e.message):
                        raise
                    card_store.decline(card["id"], e.message)
                    card_store.record_payment({"last4": card_store.last4(card), "label": card.get("label") or "",
                                               "card_id": card["id"], "account": name, "domain": domain,
                                               "seats": seat_text(plan), "amount": 0, "status": "declined",
                                               "note": e.message[:160]})
                    out.log(f"卡 {card_store.describe(card)} 被拒付（没有扣款），已在卡号管理里关掉：{e.message[:160]}")
                    try:
                        card, price = pick_card(ctx, plan, plan_price(target))
                    except RuntimeError as err:
                        raise StepFailed(e.index, e.title, e.script,
                                         f"{e.message}；这张卡已经关掉，换不了别的卡：{err}") from e
                    team["card"] = {"id": card["id"], "last4": card_store.last4(card), "label": card.get("label") or ""}
                    begin = next(i for i, step in enumerate(steps, 1) if step[1] == "team_billing")
                    out.log(f"换一张卡：{card_store.describe(card)}，从第 {begin} 步（付款页填表）重做")
        except StepFailed as e:
            banned = is_banned(e.message)
            # 选图题只在付款之前（登录、建 Team、订阅那一步）才算「这个管理员不能用，换一个」；付款之后的步骤（升级席位、配置 SSO…）
            # 弹题不能换管理员——换了就要在同一个域名上再订阅一队、再扣一次钱。那种按普通失败记下，可以接着做
            if (CAPTCHA_MARK in e.message and e.index <= len(ADMIN_STEPS) + 1) or banned:
                # 换了指纹还是出 hCaptcha 图片验证，或者登录后发现账号被封禁：这个号不用了，换一个管理员
                restore_notes(_Quiet(ctx), {n: v for n, v in old_notes.items() if n != name})
                close_admin(ctx, out, name, force=True)
                if banned:
                    move_banned(out, name, old_notes.get(name), why=e.message)
                    record("banned", f"{e.index} {e.title}")
                    if card and e.script == "team_subscribe" and CARD_RISK in e.message:
                        # 付款时被拦（…_payment_flow_banned）：用户 12-03 定「标记成卡风控 遇到直接把卡关闭」。
                        # 号照样按封号处理；卡关掉、总账记一笔 0 元，换下一个管理员时会另选一张卡（没卡了就停在选卡那里）
                        card_store.decline(card["id"], e.message)
                        card_store.record_payment({"last4": card_store.last4(card), "label": card.get("label") or "",
                                                   "card_id": card["id"], "account": name, "domain": domain,
                                                   "seats": seat_text(plan), "amount": 0, "status": "declined",
                                                   "note": e.message[:160]})
                        release_card()
                        out.log(f"卡 {card_store.describe(card)} {CARD_RISK}（付款被拦、没有扣款），已在卡号管理里关掉")
                        try:
                            card, price = pick_card(ctx, plan, plan_price(target))      # 下一个管理员换一张卡
                            out.log(f"换一张卡：{card_store.describe(card)}")
                        except RuntimeError as err:
                            out.log(f"完整日志：{out.path}", quiet=True)
                            info["stop"] = "没有能用的卡"
                            return (f"{domain}：管理员 {name} 付款被拦（{CARD_RISK}），号移到「{BAN_GROUP}」、卡已关掉，"
                                    f"换不了别的卡：{err}；没有扣款；完整日志 {out.path}")
                else:
                    set_note(name, SKIP_CAPTCHA_NOTE)
                    record("skipped_captcha", f"{e.index} {e.title}")
                skipped.append(name)
                pool = [i for i in pool if i["name"] != name]
                out.log(f"管理员 {name} 在第 {e.index} 步" + (f"发现账号被封禁：移到「{BAN_GROUP}」分组" if banned
                                                          else f"出了图片验证：备注改成「{SKIP_CAPTCHA_NOTE}」")
                        + f"、窗口已关，其余 {len(pool)} 个身份的备注改回原样", quiet=True)
                if banned and banned_admins(domain) >= BANNED_ADMINS_GIVE_UP:
                    # 这个域名已经有 2 个管理员被封：不再换人，放弃这个域名（还没付款）。连续做几队时会接着换下一个域名
                    out.log(f"完整日志：{out.path}", quiet=True)
                    return (f"{domain}：已经有 {banned_admins(domain)} 个管理员被封禁（{'、'.join(skipped)}），多半是整批被封的域名，"
                            f"放弃这个域名、以后也不再选它；没有扣款；完整日志 {out.path}")
                if len(pool) < need:
                    # 补成员（老身份模式下新建的也只当成员；管理员能不能选出来由下一轮开头的检查管）
                    fresh = create_more(ctx, domain, need - len(pool), f"管理员被跳过后可用身份只剩 {len(pool)} 个（要 {need} 个）")
                    pool = pool + fresh
                    created = created + [i["name"] for i in fresh]
                if len(pool) < need:
                    out.log(f"完整日志：{out.path}", quiet=True)
                    return (f"{domain}：{'、'.join(skipped)} 出了图片验证或被封禁，已跳过；剩下可用身份 {len(pool)} 个"
                            f"（要 {need} 个，域名上限 {DOMAIN_MAX} 个也建不出来了），流程到此为止；完整日志 {out.path}")
                if attempt == MAX_ADMIN_TRIES:
                    out.log(f"完整日志：{out.path}", quiet=True)
                    raise RuntimeError(f"{domain}：连着 {len(skipped)} 个管理员都出了图片验证或被封禁（{'、'.join(skipped)}），"
                                       f"这次先停下；完整日志 {out.path}") from e
                ctx.log(f"在剩下的 {len(pool)} 个可用身份里重新选管理员（第 {attempt + 1} 次）")
                continue
            alloc_finish()        # 订阅之后才失败的：子域名可能已经在分配了，等它做完一起记进这一队
            if e.script == "team_sso":
                # SSO 哪一段没做成：记下来；这一队记成停在这一步（已付款），可以用「接着做中断的一队」从这一步接着做
                team["sso"] = {"ok": False, "at": time.strftime("%Y-%m-%d %H:%M:%S"), "error": e.message[:200],
                               "phase": steps[e.index - 1][2].get("phase") if 0 < e.index <= len(steps) else ""}
            if e.index <= 1:
                # 浏览器都没打开（或者还在登录前清数据那一步）：这一队当没组过，备注（和代理）改回去
                restore_notes(_Quiet(ctx), old_notes)
                set_proxy(name, team.get("admin_old_proxy"))
                out.log("管理员没打开登录页，这一队的备注和管理员代理已改回原样", quiet=True)
            else:
                diagnose(ctx, out, name, e.script)
                n = record("failed", f"{e.index} {e.title}")
                out.log(f"这一队已记录（{domain} 的第 {n} 队，停在第 {e.index} 步）", quiet=True)
            close_admin(ctx, out, name)
            out.log(f"完整日志：{out.path}", quiet=True)
            raise RuntimeError(f"{domain} 管理员 {name}（{kind}）{e}；完整日志 {out.path}") from e
        except BaseException:
            # 被取消等：做到哪算哪，记下来
            alloc_finish()
            if done:
                record("cancelled", f"{done + 1} {steps[done][0]}" if done < len(steps) else "")
            else:
                restore_notes(_Quiet(ctx), old_notes)
                set_proxy(name, team.get("admin_old_proxy"))
            raise
        proxy_problem, member_summary, rotate_after = "", "", False
        if subscribed:
            # 管理员那边已经把邀请链接存进了它的账号配置（team_invite），抄一份进这一队的记录
            account = load_account(name)
            team.update(org=account.get("team_org"), invite_link=account.get("team_invite_link"),
                        invite_expires=account.get("team_invite_expires"))
            ctx.log(f"邀请链接：{team.get('invite_link') or '（没拿到）'}")
            apply_upgraded_seats(team, account, ctx.log)
            if sso_mode:
                # 选了「配置SSO」：SSO 两段已经在管理员步骤里做完了（第一段在改无席位之前，第二段在最后，见 build_steps）。
                # 没做成的会在上面按「停在第几步」记下、抛出去，不会走到这里
                team["sso"] = sso_record(sso_said, out.log)
                if console_wanted(ctx):
                    # 勾了「配好 SSO 后管理员在 Console 买 API 额度」：管理员窗口还开着，接着去 platform.claude.com 买（成没成都往下做）
                    team["console"] = console_topup(ctx, out, name, len(steps) + 1)
            # 管理员的操作到此完成：改备注；窗口关不关看配置项「管理员做完后关掉窗口」（参数 close），默认不关
            #（12-05 用户：「管理员配置完成后 目前会关闭窗口 我们把这个改成配置项 默认不关闭」；原来是 11-30 定的一律关）
            # 要接着团队轮换的：管理员窗口不关（轮换要在它的成员管理页上核对成员、踢人）
            rotate_after = sso_mode and rotating(ctx)
            if not rotate_after:
                close_admin(ctx, out, name)
            set_note(name, ADMIN_DONE_NOTE)
            ctx.log(f"管理员 {name} 的操作完成："
                    + ("窗口留着（团队轮换要用）" if rotate_after else '窗口已关' if ctx.param('close', False) else '窗口留着')
                    + f"，备注改成「{ADMIN_DONE_NOTE}」")
            # 成员的代理：本地代理写这一队的源代理；勾了上架再要「席位数」个子域名（team_member_proxy.prepare_team）。
            # 订阅成功时已经在后台开始了，这里等它做完
            try:
                if alloc["thread"] is None:          # 正常不会走到（订阅那一步做完就会开始），保险起见
                    import team_member_proxy
                    team_member_proxy.prepare_team(team, ctx.log, hosts=joiners * team_members_join.host_slots(onboard))
                else:
                    failed = alloc_finish()
                    if failed is not None:
                        raise failed
            except Exception as e:
                if type(e).__name__ == "TaskCancelled":
                    raise
                proxy_problem = f"成员代理没配成：{e}"
                team["member_proxy_error"] = str(e)[:200]
                out.log(proxy_problem + "（这一队照样记下来；配好后用「成员代理（本地代理 / 上架用的子域名）」脚本补做）", quiet=True)
            # 最后是成员：一个一个登录、跳邀请链接、Join team，直到席位占满（team_members_join.py）
            # 单选「配置SSO」：成员用 SSO 登录进团队，不走邀请链接（join_members 的 sso=True；12-05 用户：「把成员sso接上」）
            if rotate_after:
                # 勾了团队轮换：成员不在这里进队，这一队记下来之后启动团队轮换，由它一个一个补人（见下面 record 之后）
                member_summary = "成员交给团队轮换"
            elif not proxy_problem:
                try:
                    import team_members_join
                    member_summary = team_members_join.join_members(
                        ctx, out, team, joiners, more=lambda n: add_members(ctx, out, domain, team, n),
                        proxy_tpl=str(ctx.param("member_proxy", "") or "").strip(),
                        clear=bool(ctx.param("clear_data", True)), parallel=bool(ctx.param("member_parallel", True)),
                        onboard=onboard, sso=sso_mode, check_roster=False)     # 刚订阅的新队伍，里面还没有成员，不用核对
                except Exception as e:
                    if type(e).__name__ == "TaskCancelled":
                        record("subscribed")       # 做到一半被取消：做过的先记下来
                        raise
                    member_summary = f"成员加入这一段出错：{e}"
                    team["member_join_error"] = str(e)[:200]
                    out.log(member_summary + "（这一队照样记下来；之后用「成员加入团队」脚本接着做）", quiet=True)
        n = record("subscribed" if subscribed else "billing_filled")
        if not subscribed:
            close_admin(ctx, out, name)
        elif rotate_after:
            # 团队轮换读的是队伍记录：记下来之后再启动
            member_summary = start_rotation(ctx, out, domain)
        took = time.monotonic() - flow_started
        ctx.log(f"这一队已记录到 {RECORD.name}（{domain} 的第 {n} 队）；管理员 {len(steps)} 步共用时 {took:.0f}s")
        ctx.log(f"完整日志：{out.path}")
        info.update(done=bool(subscribed), domain=domain, problem=proxy_problem or team.get("member_join_error") or "")
        return (f"{domain}：可用身份 {len(pool)} 个（新建 {len(created)} 个），管理员 {name}（{kind}），成员 {len(member_names)} 个；"
                + (f"之前 {'、'.join(skipped)} 出了图片验证或被封禁，已跳过；" if skipped else "")
                + ((f"管理员已建 Team 并订阅、改成无席位，{'窗口已关' if ctx.param('close', False) else '窗口留着'}；"
                    + (f"{console_text(team.get('console'))}；" if team.get("console") else "")
                    + (proxy_problem if proxy_problem else
                       f"成员本地代理已配 {len(team.get('members') or [])} 个"
                       + (f"，上架用的子域名 {len(team.get('member_proxies') or {}) + len(team.get('subdomains_free') or [])} 个" if onboard else "")
                       + f"；{member_summary}")) if subscribed
                   else f"管理员已登录、建到付款页并填好表（{last}）；窗口留着，没点 Subscribe"))


class _Board:
    """几队同时做时的进度汇总：每队各记各的（_TeamCtx），合成一份报给面板的进度条。
    百分比 = （做完的队数 + 正在做的各队做到的比例）/ 总队数"""

    def __init__(self, ctx, total: int, base: dict):
        self.ctx, self.total, self.base = ctx, total, base
        self.lock = threading.RLock()
        self.done, self.live, self.parallel = 0, {}, 1

    def push(self) -> None:
        with self.lock:
            part = sum(float(c._p.get("pct") or 0) / 100 for c in self.live.values())
            running = [{k: c._p.get(k) for k in ("domain", "stage", "seat", "seats", "step", "steps", "label")}
                       for _, c in sorted(self.live.items())]
            pct = round(min(self.total, self.done + part) / self.total * 100, 1)
            done = self.done
        try:
            self.ctx.progress(pct=pct, teams=self.total, done=done, running=running, parallel=self.parallel,
                              team=None, domain=None, stage=None, seat=None, step=None, steps=None, label=None,
                              who=None, marks=None)
        except Exception:
            pass


class _TeamCtx:
    """几队同时做时每队一份的 ctx：日志前面带上是哪一队；进度记在自己这里（show_progress / run_step 读写的都是这一份），
    再由 _Board 合起来。别的（参数、下发脚本、等任务、取消）原样转给真正的 ctx"""

    def __init__(self, ctx, slot: int, board: _Board):
        self._ctx, self._slot, self._board = ctx, slot, board
        self._tag = f"[第{slot}队]"
        self._p = {**board.base, "teams": 1, "team": 1, "stage": "prep", "label": "选域名、补身份"}

    def log(self, message):
        self._ctx.log(f"{self._tag} {message}")

    def _report(self, state, message):
        self._ctx._report(state, f"{self._tag} {message}")

    def progress(self, **fields) -> dict:
        with self._board.lock:
            for key, value in fields.items():
                if value is None:
                    self._p.pop(key, None)
                else:
                    self._p[key] = value
            if fields.get("domain"):
                self._tag = f"[第{self._slot}队 {fields['domain']}]"
            snap = dict(self._p)
        if fields:
            self._board.push()
        return snap

    def __getattr__(self, attr):
        return getattr(self._ctx, attr)


def run_many(ctx, total: int, workers: int, left: int) -> str:
    """同时做几队（12-01 用户：「改成多线程并发多个team执行」）：开 workers 条线程，每条线程一队一队地领着做，
    直到做够 total 队。和一队一队做时一样的规矩：
      - 有一队中途出错（订阅前后都算）、成员代理用完、没有能用的卡、连着几个域名都没做成：不再开新的队；
        已经在做的队让它做完（可能已经扣了款，不能半路丢下）；
      - 域名、成员代理、卡的额度：一队占上了别的队就不会再挑到（_PICK / _BUSY）；
      - 被取消：各队在自己的下一步停下。
    运行中可以改「同时做几队」（live 参数）：调小了，多出来的线程做完手上这一队就不再领新的"""
    import member_proxies

    ctx.log(f"同时做 {workers} 队，一共做 {total} 队（每队真实扣一次款）；成员代理池里现在有 {left} 条"
            + ("，不够做这么多队，用完就停" if left < total else ""))
    board = _Board(ctx, total, {k: v for k, v in (ctx.progress() or {}).items() if k in ("asteps", "msteps", "seats")})
    board.parallel = workers
    lock = threading.Lock()
    state = {"done": [], "busy": 0, "started": 0, "skipped": 0, "stop": "", "last": "", "errors": [], "cancel": None,
             "first": True}

    def say(message: str) -> None:           # 汇总用的日志：已经被取消时 ctx.log 会抛，这里不让它抛
        try:
            ctx._report("running", str(message))
        except Exception:
            pass

    def work(index: int) -> None:
        if index:
            time.sleep(index * TEAM_STAGGER)
        while True:
            with lock:
                allowed = max(1, min(int(ctx.param("team_parallel", workers) or 1), 6))
                if (state["stop"] or state["cancel"] or len(state["done"]) + state["busy"] >= total
                        or state["busy"] >= allowed):
                    return
                state["busy"] += 1
                state["started"] += 1
                slot, first = state["started"], state["first"]
                state["first"] = False
            team_ctx = _TeamCtx(ctx, slot, board)
            with board.lock:
                board.live[slot] = team_ctx
            board.push()
            info, last, error = {}, "", None
            try:
                last = run_one(team_ctx, info, use_domain=first)
            except BaseException as e:
                error = e
            with board.lock:
                board.live.pop(slot, None)
                if info.get("done"):
                    board.done += 1
            with lock:
                state["busy"] -= 1
                if error is not None:
                    if type(error).__name__ == "TaskCancelled":
                        state["cancel"] = state["cancel"] or error
                    else:
                        state["errors"].append(str(error)[:300])
                        state["stop"] = state["stop"] or "有一队出错"
                        say(f"[第{slot}队] 出错停下：{error}（不再开新的队，已经在做的会做完）")
                elif info.get("done"):
                    state["done"].append(info["domain"])
                    state["last"] = last
                    say(f"[第{slot}队] 做完（{len(state['done'])}/{total}）：{last}")
                    if info.get("problem"):
                        state["errors"].append(f"{info['domain']} 已经订阅，但后面出了问题：{info['problem']}")
                        state["stop"] = state["stop"] or "有一队订阅后出了问题"
                elif info.get("stop"):
                    state["stop"] = state["stop"] or f"{info['stop']}：{last}"
                    say(f"[第{slot}队] {last}")
                else:
                    state["skipped"] += 1
                    say(f"[第{slot}队] 这个域名没做成（没有扣款），换下一个域名：{last}")
                    if state["skipped"] >= SKIP_DOMAINS:
                        state["stop"] = state["stop"] or f"连着 {state['skipped']} 个域名都没做成，最后一个：{last}"
            board.push()

    threads = [threading.Thread(target=work, args=(i,), daemon=True, name=f"team-{i + 1}") for i in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if state["cancel"] is not None:
        raise state["cancel"]
    names = "、".join(state["done"]) or "一队也没有"
    text = f"同时做 {workers} 队：做完了 {len(state['done'])}/{total} 队（{names}）"
    if state["errors"]:
        raise RuntimeError(text + "；出了问题停下：" + "；".join(state["errors"]))
    if state["stop"]:
        return text + f"就停了——{state['stop']}"
    return text + f"；成员代理池里还剩 {len(member_proxies.pool())} 条"


def run(ctx):
    if not _acquire_lock():
        return "这个脚本已经在执行了，这次跳过"
    try:
        # 一开始就查勾了的上架账号在不在、能不能用（12-01 用户：「下次勾选后 开始时检测一下账号是否存在」）：
        # 不行现在就停，别等选了域名、改了备注才发现。每一队订阅之前还会再查一次
        import team_members_join
        try:
            onboard = team_members_join.onboard_targets(ctx)
            team_members_join.check_platforms(onboard, ctx)
        except RuntimeError as e:
            return f"{e}；什么都没做，没有扣款（不想上架就把勾去掉）"
        if rotating(ctx) and not onboard:
            # 团队轮换的用量是从上架平台读的：没勾平台就转不起来，扣款之前就停
            return "勾了「配好 SSO 后启动团队轮换」，但一个上架平台都没勾（用量要从平台读）；什么都没做，没有扣款"
        if onboard:
            ctx.log(f"上架账号已确认能用：{'、'.join(label for _, label in onboard)}")
        else:
            import onboard_accounts
            can = [a["label"] for a in onboard_accounts.s1_accounts()] + [label for _, label in team_members_join.ONBOARD_TARGETS.values()]
            ctx.log(f"这次没勾上架（成员加入后不会上架）；现在能勾的：{'、'.join(can)}")
        try:
            member_n = len(team_members_join.member_steps("", "")) + len(onboard)
        except Exception:
            member_n = 7 + len(onboard)
        show_progress(ctx, teams=1, team=1, stage="prep", label="选域名、补身份", asteps=len(admin_steps(ctx)),
                      msteps=member_n, seats=sum((upgrade_plan(ctx) or seat_plan(ctx)).values()))
        left = stock_member_proxies(ctx)       # 文本框里填的成员代理先存进池子
        resume = str(ctx.param("resume", "") or "").strip()
        if resume and not bool(ctx.param("dry_run", False)) and not str(ctx.param("admin", "") or "").strip():
            # 弹框里选了「接着做中断的一队」：只做这一队，不开新的（12-03 用户要的）
            try:
                return resume_team(ctx, resume)
            finally:
                release_all()
        single = bool(ctx.param("dry_run", False)) or bool(str(ctx.param("admin", "") or "").strip())
        total = 1 if single else max(1, int(ctx.param("teams", 1) or 1))
        if bool(ctx.param("dry_run", False)):
            ctx.log(f"成员代理池里现在有 {left} 条（一队用一条）")
        # 卡的余额自检（12-01 用户：「参数设置后需要自检 席位和数量 对开启的卡的余额是否满足」）：
        # 席位数 × 队数要付的钱，开着的卡够不够。不够现在就停，一队都不开始；卡号管理是空的（没在用）就不查
        import card_store
        if card_store.managed() and not str(ctx.param("admin", "") or "").strip():
            plan = seat_plan(ctx)
            final = upgrade_plan(ctx, plan)
            # 设了升级席位：订阅 + 补差价都从同一张卡扣，一队按升级后的月费算（当天升级，补的差价接近两档月费之差）
            need = max(plan_price(plan), plan_price(final or plan))
            can, lines = card_store.afford(need, total)
            what = (f"要做 {total} 队，每队 {seat_text(plan)}席位" + (f"、再升级到 {seat_text(final)}" if final else "")
                    + f" 约 ${need}，一共约 ${need * total}")
            if can < total:
                text = f"卡的余额不够：{what}；开着的卡只够付 {can} 队（{'；'.join(lines)}）"
                if not bool(ctx.param("dry_run", False)):
                    return (text + "。什么都没做，没有扣款——到面板的「卡号管理」里加卡 / 开卡 / 改余额，"
                                   "或者把队数、席位数调小")
                ctx.log(text)
            else:
                ctx.log(f"卡的余额够：{what}（{'；'.join(lines)}）")
        if not single and left == 0:
            # 一条成员代理都没有：现在就停，别等补完身份、选好管理员才发现
            return "成员代理池是空的：在「成员代理」文本框里填上再执行（一行一条，一队用一条）；什么都没做，没有扣款"
        if total == 1:
            return run_one(ctx, {})
        import member_proxies

        workers = max(1, min(int(ctx.param("team_parallel", 1) or 1), total, 6))
        if workers > 1:
            return run_many(ctx, total, workers, left)

        ctx.log(f"连续做 {total} 队（每队真实扣一次款）；成员代理池里现在有 {left} 条" + ("，不够做这么多队，用完就停" if left < total else ""))
        done, skipped, last = [], 0, ""
        names = lambda: "、".join(done) or "一队也没有"
        while len(done) < total:
            info = {}
            show_progress(ctx, teams=total, team=len(done) + 1, stage="prep", label="选域名、补身份", step=0, steps=0,
                          domain=None, who=None, seat=None, marks={})
            ctx.log(f"======== 连续做 {total} 队：现在做第 {len(done) + 1} 队 ========")
            try:
                last = run_one(ctx, info, use_domain=not done and not skipped)
            except Exception as e:
                if type(e).__name__ == "TaskCancelled":
                    raise
                raise RuntimeError(f"连续做 {total} 队：做完了 {len(done)} 队（{names()}），第 {len(done) + 1} 队出错停下：{e}") from e
            if info.get("done"):
                done.append(info["domain"])
                ctx.log(f"第 {len(done)}/{total} 队做完：{last}")
                if info.get("problem"):
                    return (f"连续做 {total} 队：做完了 {len(done)} 队（{names()}）；最后这一队（{info['domain']}）已经订阅，"
                            f"但后面出了问题，先停下：{info['problem']}")
                continue
            if info.get("stop"):
                return f"连续做 {total} 队：做完了 {len(done)} 队（{names()}）就停了——{last}"
            skipped += 1
            ctx.log(f"这个域名没做成（没有扣款），换下一个域名：{last}")
            if skipped >= SKIP_DOMAINS:
                return f"连续做 {total} 队：做完了 {len(done)} 队（{names()}）；连着 {skipped} 个域名都没做成，先停下。最后一个：{last}"
        return f"连续做 {total} 队：都做完了（{names()}）；成员代理池里还剩 {len(member_proxies.pool())} 条"
    finally:
        LOCK.unlink(missing_ok=True)
