"""akacode.org（aka）任务平台。接口和字段说明见 docs/platforms/aka.md（2026-10-29 抓包 + 开放接口文档）。

- 鉴权：开放接口 /api/open/v1/*，固定 API Key（Authorization: Bearer dtp_…），没有登录和过期，不走基类的 token 那套。
- 状态：accounts/usage 拉全部号，按 health.bucket 显示平台原样的文字（在线 / 限额 / 掉登 / 停用 / 待确认）。
- 上架 = 领一个任务：tasks/claim 提交代理 → 等平台生成授权链接 → 浏览器里授权出 code#state
  → steps/submit_pass_code → 等平台确认（completed 即上架成功）。代理每次执行时在面板弹框里选：
  自己提供代理（填一个，批量共用）或平台代理资源（10-30 抓包：proxy_source=internal + 国家/城市 ID，平台给每个任务
  各分一个代理；开放接口文档没写，但实测认这个参数；aka 网页上标着"内部灰度测试中，慎用"）。
- 没有重新登录接口：「掉登」的号只能在 aka 网页上找团长处理，所以 can_relogin 一律 False，也没有 aka 重新登录脚本。
- 平台主机不稳定（10-29 实测：同一个接口时而 0.2 秒、时而 20 秒超时；明明有可领任务也会回 409 no_claimable_task），
  所以脚本里每个请求失败都每秒重试、最多 60 次（用户定的），领任务失败（包括领到的任务直接失败）也重领 60 次，全失败才报错。
  面板轮询拉状态只重试 3 次，免得卡住别的平台的轮询。
- 一个 API Key 同时只能有一个进行中的任务，所以 aka 只能单线程上架（10-30 用户）：跨进程锁住整个上架流程
  （领任务 → 授权 → 交 pass code → 等确认），批量并发时别的身份在锁这里排队，其它平台照常并发。
- 拿到锁后领任务还回 409 active_task_exists，那个任务就是之前的身份丢下的（比如授权失败）：还没交 pass code
  （pass_code_submitted=false）就接手它完成授权，不干等它过期（10-30 用户要求；nora 授权失败丢下 2777，
  后面的身份干等 60 次，最后靠在网页上点「无法完成」才放出来）。授权链接已经过期的（10 分钟）：
  上报「无法完成」再领新的（10-30 用户："遇到过期的 先反馈失败 再获取新的"）。开放接口没有这一步，
  走网页接口 POST /api/v1/tasks/{id}/fail，要 [platform.<名>] 配 web_username / web_password。
- 方案（solution）：同一个号每个方案能各上架一次，但领任务时选不了方案，进行中的任务里也看不出来（团长策略分配，
  完成后账号里才有 solution）。分到这个号已经有的方案，交 pass code 后任务失败「该账号已在池中」（already_in_pool）。
  所以撞上就换个任务重领，不限次数（10-30 用户："那就只有无限尝试了"），每次撞上白出一次码、平台多一条失败任务。
  停的条件：这个号已经有了所有有效方案（可领余量占 30% 以上的，再领大概率撞），或者脚本给的 deadline 快到了（免得被看门狗强杀、丢下半截任务）。
- 两种用法（10-30 用户定的）：「一键上架」只占一个位置（onboard + skip_existing：已经在 aka 上就跳过，没有才上一个）；
  「aka 批量上架」上满（fill：一直上到有效方案都有了）。
"""

import json
import os
import time
from contextlib import contextmanager
from datetime import datetime
from urllib.parse import urlsplit

import requests

from identity_store import mask_proxy, normalize_proxy

from .base import TOKENS, AccountStatus, Platform, PlatformError
# 上架成功时记下的 平台账号 ID → 邮箱（任务里只给打码邮箱 n***@…，状态列表靠它对身份）
from .base import local_accounts as _local_map, remember_account as _remember

API = "/api/open/v1"
WEB_API = "/api/v1"   # 网页自己用的接口（cookie 登录 + ditui_csrf），只用它上报「无法完成」（开放接口没有）
FAIL_REASON = "成员主动上报无法完成"   # 网页上点「无法完成」发的原话
PAGE_SIZE = 100       # accounts/usage 每页最多 100（传更大也只回 100）
RETRIES = 60          # 脚本里：失败每秒重试一次，最多 60 次，全失败才报错（用户 10-29 定的）
INTERVAL = 1
POLL_TRIES = 3        # 面板轮询拉状态时的重试次数
TIMEOUT = 15          # 单个请求的超时；平台正常时 0.2~1 秒
CLAIM_TIMEOUT = 20    # 领任务正常 2~3 秒
LINK_WAIT = 90        # 领到任务后等授权链接生成（平台一般 3 秒）
CONFIRM_WAIT = 180    # 提交 pass code 后等平台确认
ENDED = ("failed", "cancelled", "expired")
OPEN = ("claimed", "auth_link_pending", "auth_link_ready")
# 领到的任务一建出来就失败：和请求失败不同，每重领一次平台就多一条失败任务（10-29 21:36 一个号 4 分钟刷了
# 60 条 enrollment_entry_capacity_exhausted，可领任务也跟着没了）。所以分两类：
# - 这几种原因重领多少次都一样（容量满了 / 代理不行，而批量共用同一个代理）：立刻停，并记一个冷却标记，
#   同一批里用这个代理的其它身份也别领了；
# - 其它原因（任务中心暂不可用等）：隔 TASK_FAIL_INTERVAL 秒再领，最多 TASK_FAIL_RETRIES 次。
STOP_REASONS = {"enrollment_entry_capacity_exhausted", "proxy_binding_failed", "proxy_in_use", "proxy_required"}
# 平台代理资源：领任务回这两种错误码时，aka 前端提示"代理申请待确认，请原参数重试，不要重复发起新申请"，照原参数重试
PENDING_CODES = {"proxy_acquire_pending", "task_center_unavailable"}
INTERNAL_US = 211   # 平台代理的国家 ID：211 = 美国（10-30 抓包领到的是洛杉矶的代理；国家列表只有网页接口能读）
TASK_FAIL_RETRIES = 3
TASK_FAIL_INTERVAL = 10
STOP_MINUTES = 10
ACTIVE_EXISTS = "active_task_exists"   # 领任务时平台上已经有一个进行中的任务（同时只能有一个）
ONBOARD_WAIT = 900    # 排队等别的身份上完 aka 最多这么久（一个一般 1~3 分钟，最坏七八分钟）；脚本给了 deadline 就等到它
# 分到这个号已经有的方案：任务失败「该账号已在池中，未新增交付」（10-30 日志里 10 次）。account_already_exists 抓包里见过，一并算
DUP_REASONS = {"already_in_pool", "account_already_exists"}
ATTEMPT_SECONDS = 300  # 留给一次上架（领任务 → 授权 → 交 pass code → 等确认）的时间，deadline 前不够这么多就不再领
MIN_SHARE = 0.25     # 方案的可领余量占所有方案合计这么多以上才算有效（_check_solutions），占比小的很难分到

# 领任务的跨进程锁 + 我们各进程领到的任务 ID：领任务超时后去平台找"响应丢了但其实建好的任务"时，排除别的身份领的
CLAIM_LOCK = TOKENS.with_name("aka_claim.lock")
CLAIMS = TOKENS.with_name("aka_claims.json")
# 冷却标记：{代理主机(出口 IP): {"until": 时间戳, "reason": …, "task": 任务 ID}}，见 STOP_REASONS
CLAIM_STOP = TOKENS.with_name("aka_claim_stop.json")
# 单线程上架锁：内容是持锁进程 {"pid", "by", "at"}，见 _onboard_lock
ONBOARD_LOCK = TOKENS.with_name("aka_onboard.lock")
# 刚授权成功、平台账号列表还没刷出来的号（列表有十几秒延迟）：{平台名: {账号 ID: {"email","solution","task","at"}}}，见 list_accounts
LOCAL_ACCOUNTS = TOKENS.with_name("aka_local_accounts.json")
LOCAL_KEEP = 86400     # 本地记录最多当一天；平台列表里出现这个账号 ID 就以平台为准
SOLUTION_WAIT = 30     # 任务完成时还没给方案号，最多等这么久（10-30 实测完成那一刻 account.solution 还是空的，十几秒后才有）

# 照搬 aka 前端：健康分组（Z1）、任务状态（k5）、失败原因（of）
WINDOW_NAMES = {"5h": "5 小时", "7d": "7 天"}
BUCKETS = {"online":("在线", "ok"), "quota_limited": ("限额", "warn"), "re_auth": ("掉登", "bad"),
           "disabled": ("停用", "off"), "pending": ("待确认", "off")}
TASK_STATUS = {"ready": "待领取", "claimed": "已领取", "auth_link_pending": "认证链接生成中", "auth_link_ready": "待授权",
               "passcode_pending": "完成确认中", "completed": "已完成", "failed": "已失败", "cancelled": "已取消",
               "expired": "已过期"}
FAILURES = {
    "login_not_completed": "未完成登录授权", "pass_code_expired": "Pass code 已过期", "pass_code_mismatch": "Pass code 不匹配",
    "account_risk_control": "账号触发风控", "invalid_pass_code": "Pass code 格式无效", "proxy_required": "代理信息缺失",
    "task_center_unavailable": "任务中心暂不可用，本次任务已结束，请重新领取任务",
    "MEMBER_REPORTED": "用户反馈无法完成", "member_reported": "用户反馈无法完成",
    "proxy_binding_failed": "代理探测失败，本次任务已结束，请更换代理后重新领取任务",
    "proxy_in_use": "代理被任务中心拒绝，本次任务已结束，请重新领取任务",
    "submission_conflict": "认证会话冲突，本次任务已结束，请重新领取任务",
    "duplicate_account": "该账号已授权过，买断任务不能重复提交同一账号", "task_center_rejected": "任务中心拒绝了本次请求",
    "authorization_failed": "登录授权失败", "enrollment_entry_capacity_exhausted": "授权入口容量已耗尽",
    "oauth_exchange_rejected": "授权码兑换被上游拒绝", "PASS_CODE_REJECTED": "Pass code 校验未通过",
    "RELAY_RETRIES_EXHAUSTED": "任务中心暂不可用，本次任务已结束，请重新领取任务",
}


class AkaError(PlatformError):
    """status = HTTP 状态码（连不上 / 超时是 None）；retry = 值不值得重试：
    连不上、超时、408/409/425/429、5xx 重试；401（key 无效）、其它 4xx（参数不对）重试也没用"""

    def __init__(self, msg, status=None, code="", retry=None, task=None, stop_batch=False):
        super().__init__(msg)
        self.status, self.code = status, code
        self.retry = retry if retry is not None else (status is None or status in (408, 409, 425, 429) or status >= 500)
        self.task = task   # 领到的任务一建就失败时是那个任务（重领会多一条失败任务，按 STOP_REASONS 处理）
        # 这一批后面的身份也不用跑了（批量共用同一个代理，出口 IP 满了 / 代理不能用）：task_runner 写进状态，面板停掉这一批
        self.stop_batch = stop_batch


class DupSolution(PlatformError):
    """任务分到的方案这个号已经上过了（already_in_pool），换个任务重领"""


class AllSolutions(PlatformError):
    """有效方案这个号都有了：再领大概率撞。「上满」时这是正常结束"""

    def __init__(self, msg, have):
        super().__init__(msg)
        self.have = have


def failure_text(task: dict) -> str:
    """照搬前端 na()：detail 是中文就用 detail，否则用原因的中文说明，附上原文"""
    reason, detail = task.get("failure_reason"), (task.get("failure_detail") or "").strip()
    known = FAILURES.get(detail) or FAILURES.get(reason)
    if detail:
        return detail if not known or any("㐀" <= c <= "鿿" for c in detail) else f"{known}（原文：{detail}）"
    return known or reason or "没给原因"


def _stop_reason(t: dict):
    """任务失败原因属于 STOP_REASONS 就返回它（原因可能在 failure_reason 也可能在 failure_detail 里）"""
    return next((r for r in (t.get("failure_detail"), t.get("failure_reason")) if r in STOP_REASONS), None)


def _task_label(t: dict) -> str:
    st = t.get("status")
    return TASK_STATUS.get(st, st or "查不到")


def _usd(micros) -> str:
    return "—" if micros is None else f"${micros / 1e6:,.2f}"


def _read_json(path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_json(path, data) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


class Aka(Platform):
    TYPE = "aka"
    LABEL = "aka"
    SKIP_EXISTING = False   # aka 允许同一个号上架多次（用户 10-30 说"不用限制"），已经在平台上也照样领任务上架

    # ---------- 请求：固定 API Key + 重试 ----------

    def _send(self, method, path, token, timeout=TIMEOUT, **kw):
        headers = {"Authorization": f"Bearer {token}", **kw.pop("headers", {})}
        try:
            return self.session.request(method, self.base_url + path, headers=headers, timeout=timeout, **kw)
        except requests.RequestException as e:
            raise AkaError(f"连不上平台「{self.name}」：{type(e).__name__}") from e

    def _call(self, method, path, timeout=TIMEOUT, **kw):
        """发一次请求，不重试"""
        key = (self.conf.get("api_key") or "").strip()
        if not key:
            raise AkaError(f"平台「{self.name}」没配 API Key（config/secrets.ini 的 [platform.{self.name}] api_key）",
                           retry=False)
        resp = self._send(method, API + path, key, timeout=timeout, **kw)
        if resp.status_code == 401:
            raise AkaError(f"平台「{self.name}」的 API Key 无效或已停用（HTTP 401）", 401)
        return self._unwrap(resp)

    def request(self, method, path, tries=None, timeout=TIMEOUT, **kw):
        """发请求，失败（值得重试的）每秒重试：脚本里最多 RETRIES 次，面板轮询 POLL_TRIES 次"""
        tries = tries or (RETRIES if self.ctx else POLL_TRIES)
        for n in range(1, tries + 1):
            try:
                return self._call(method, path, timeout, **kw)
            except AkaError as e:
                if not e.retry:
                    raise
                if n == tries:
                    raise AkaError(f"{e}（重试 {tries} 次都失败）", e.status, e.code, retry=True) from e
                self._note(f"{method} {path.split('?')[0]}", n, tries, e)
            self._pause()

    def _unwrap(self, resp):
        if resp.status_code == 204:
            return None
        try:
            j = resp.json()
        except ValueError:
            raise AkaError(f"平台返回的不是 JSON（HTTP {resp.status_code}）：{resp.text[:150]}", resp.status_code) from None
        if resp.status_code >= 400:
            err = (j.get("error") if isinstance(j, dict) else None) or {}
            raise AkaError(f"{err.get('message') or resp.reason}（{err.get('code') or 'error'}，HTTP {resp.status_code}）",
                           resp.status_code, err.get("code") or "", retry=True if err.get("code") in PENDING_CODES else None)
        return j

    def _pause(self, seconds=INTERVAL):
        if self.ctx:
            self.ctx.sleep(seconds, seconds)   # 等的时候能响应取消
        else:
            time.sleep(seconds)

    def _log(self, msg):
        if self.ctx:
            self.ctx.log(msg)

    def _note(self, what, n, tries, e):
        """重试时记日志：第 1 次、每 10 次、错误变了时记一行，免得 60 行刷屏"""
        msg = str(e)
        if n == 1 or n % 10 == 0 or msg != getattr(self, "_last_note", None):
            self._log(f"{what} 失败（第 {n}/{tries} 次）：{msg}，{INTERVAL} 秒后重试")
        self._last_note = msg

    # ---------- 状态 ----------

    def _accounts(self) -> list:
        items, offset = [], 0
        while True:
            d = self.request("GET", "/accounts/usage", params={"page_size": PAGE_SIZE, "offset": offset}) or {}
            page = d.get("items") or []
            items += page
            offset += len(page)
            total = d.get("total")
            if not page or len(page) < PAGE_SIZE or (total is not None and offset >= total):
                return items

    def list_accounts(self):
        local = _local_map(self.name)
        out = [self._status(i, local) for i in self._accounts()]
        # 刚授权成功、平台账号列表还没刷出来的（10-30：列表有十几秒延迟，脚本以为这个号还缺这个方案又去领，撞「已在池中」）：
        # 本地先当它成功了，标「待确认」（用户："授权成功 本地默认他就成功了 等网页自动扫码到了 会更正的"）；
        # 平台列表里出现这个账号 ID 就以平台为准。面板平台状态、一键上架的「已在 aka 上就跳过」、上满时缺哪些方案都走这里
        seen = {a.account_id for a in out}
        for aid, v in (_read_json(LOCAL_ACCOUNTS).get(self.name) or {}).items():
            if aid in seen or v.get("at", 0) < time.time() - LOCAL_KEEP:
                continue
            sol = v.get("solution")
            out.append(AccountStatus(
                platform=self.name, account_id=aid, emails=[v.get("email") or ""], status="pending", label="待确认", level="off",
                detail="刚授权成功，平台账号列表还没刷出来（本地记录，平台刷出来以平台为准）",
                extra={"方案": f"{v.get('solution_name') or '?'}（ID {sol if sol is not None else '?'}）", "任务": str(v.get("task"))},
                tag=str(sol) if sol is not None else ""))
        return out

    def find_account(self, email):
        email = email.strip().lower()
        return next((a for a in self.list_accounts() if email in a.emails), None)

    def _status(self, i: dict, local: dict) -> AccountStatus:
        h = i.get("health") or {}
        bucket = h.get("bucket") or "pending"
        label, level = BUCKETS.get(bucket, ("待确认", "off"))
        aid = str(i.get("id", ""))
        emails = []
        for v in (i.get("email"), local.get(aid)):
            v = (v or "").strip().lower()
            if v and "*" not in v and v not in emails:
                emails.append(v)
        # 悬停详情照搬前端 zse()：分类 · 状态 · 原因 · 动作
        detail = " · ".join(x for x in (
            h.get("category_label"), h.get("status") and f"状态 {h['status']}", h.get("reason") and f"原因 {h['reason']}",
            h.get("required_action") not in (None, "", "none") and f"动作 {h['required_action']}") if x)
        extra = {}
        # 开放接口 accounts/usage 的消费在 usage 里；网页接口（任务详情里的 account 可能是这种）分在 spend / settlement
        usage = i.get("usage") or {}
        spend = usage or i.get("spend") or {}
        if spend:
            extra["今日消费"] = _usd(spend.get("today_amount_micros"))
            extra["累计消费"] = _usd(spend.get("lifetime_amount_micros"))
        unsettled = usage.get("unsettled_micros") if usage else (i.get("settlement") or {}).get("unsettled_micros")
        if unsettled is not None:
            extra["待结算"] = _usd(unsettled)
        # quota.windows 形如 [{"window":"5h","utilization":0.23,"state":"ok","reset_at":ISO}, {"window":"7d",…}]（10-30 实测）
        for w in (i.get("quota") or {}).get("windows") or []:
            kind = w.get("window") or w.get("window_type") or w.get("name")
            u = w.get("utilization")
            if u is not None:
                extra[(w.get("label") or WINDOW_NAMES.get(kind, kind) or "额度") + "用量"] = \
                    f"{min(100.0, u * 100 if u <= 1 else u):.1f}%"
        # 方案（solution）：同一个号每个方案能各上架一次（10-30 用户），列表标签写成「aka<方案 ID>」区分
        sol = i.get("solution") or {}
        tag = str(sol["id"]) if sol.get("id") is not None else ""
        if sol.get("name") or tag:
            extra["方案"] = f"{sol.get('name') or '?'}（ID {tag or '?'}）"
        if i.get("membership_label"):
            extra["订阅"] = i["membership_label"]
        if (i.get("proxy_location") or {}).get("label"):
            extra["代理地区"] = i["proxy_location"]["label"]
        last_ok = _ts(h.get("last_success_at"))
        if last_ok:
            extra["最后成功"] = time.strftime("%m-%d %H:%M", time.localtime(last_ok))
        if i.get("pause"):
            extra["暂停"] = str(i["pause"])[:80]
        return AccountStatus(
            platform=self.name, account_id=aid, emails=emails, status=bucket, label=label, level=level,
            detail=detail, archived=False,
            can_relogin=False,   # aka 没有重新登录接口
            extra=extra, tag=tag, raw=i,
        )

    # ---------- 上架（领任务） ----------

    @contextmanager
    def _onboard_lock(self, deadline=None):
        """aka 单线程上架：跨进程锁住整个上架流程，别的身份在这里排队（等的时候能响应取消）。
        最多等 ONBOARD_WAIT；脚本给了 deadline（前面的身份撞方案会一直重领，可能占很久）就等到 deadline 前还够上一次为止。
        持锁进程没了（被看门狗强杀，finally 没跑到）就当锁失效；同一个进程留下的也算失效（一个启动器同时只跑一个脚本）"""
        me = {"pid": os.getpid(), "by": getattr(self.ctx, "name", ""), "at": time.time()}
        end = deadline - ATTEMPT_SECONDS if deadline else time.monotonic() + ONBOARD_WAIT
        noted = None
        while True:
            try:
                fd = os.open(ONBOARD_LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(me, f)
                break
            except FileExistsError:
                cur = _read_json(ONBOARD_LOCK)
                pid = cur.get("pid")
                try:
                    young = time.time() - ONBOARD_LOCK.stat().st_mtime < 5   # 刚建、还没写进内容
                except OSError:
                    continue   # 刚被释放
                if (pid and (pid == me["pid"] or not _pid_alive(pid))) or (not pid and not young):
                    ONBOARD_LOCK.unlink(missing_ok=True)
                    continue
                if time.monotonic() > end:
                    raise AkaError(f"排队等 {cur.get('by') or '别的身份'} 上架 aka 等到这次执行的时间快用完了，放弃"
                                   f"（aka 只能单线程上，批量执行建议并发 1）", retry=False) from None
                if pid and pid != noted:
                    noted = pid
                    self._log(f"aka 只能单线程上架，等 {cur.get('by') or '别的身份'} 上完"
                              f"（最多等 {max(0, end - time.monotonic()) / 60:.0f} 分钟）…")
                self._pause(2)
        try:
            yield
        finally:
            if _read_json(ONBOARD_LOCK).get("pid") == me["pid"]:
                ONBOARD_LOCK.unlink(missing_ok=True)

    @contextmanager
    def _claim_lock(self):
        """同一时间只让一个身份领任务：这样领任务超时后，平台上新冒出来、又没被别的身份登记的任务，就是自己领到的"""
        end = time.monotonic() + 600
        while True:
            try:
                os.close(os.open(CLAIM_LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                break
            except FileExistsError:
                try:   # 持锁的进程被看门狗杀了会留下锁文件
                    if time.time() - CLAIM_LOCK.stat().st_mtime > CLAIM_TIMEOUT * 3 + 30:
                        CLAIM_LOCK.unlink(missing_ok=True)
                        continue
                except OSError:
                    pass
                if time.monotonic() > end:
                    raise AkaError("等别的身份领完任务等了 10 分钟，放弃", retry=False) from None
                if self.ctx:
                    self.ctx.sleep(0.3, 0.3)
                else:
                    time.sleep(0.3)
        try:
            yield
        finally:
            try:
                CLAIM_LOCK.unlink()
            except OSError:
                pass

    def _mark_claimed(self, tid) -> None:
        """登记"这个任务是我们哪个身份领的"（持锁时调用），只留 2 小时内的"""
        data = _read_json(CLAIMS)
        mine = {k: v for k, v in (data.get(self.name) or {}).items() if v.get("at", 0) > time.time() - 7200}
        mine[str(tid)] = {"by": getattr(self.ctx, "name", ""), "at": time.time()}
        data[self.name] = mine
        _write_json(CLAIMS, data)

    def _take_over(self, e: AkaError) -> dict:
        """领任务回 409 active_task_exists 时：持着单线程上架锁，所以平台上那个进行中的任务没人在做（之前的身份丢下的，
        或者网页上手动领的）。还没交 pass code、授权链接没过期就返回它，接手完成授权；已经交了在确认 → 原样抛 e
        （外面照常重试，等平台确认完）。授权链接过期了 → 上报「无法完成」（_web_fail），返回 None，外面马上重领
        （10-30 用户："遇到过期的 先反馈失败 再获取新的"）"""
        try:
            d = self.request("GET", "/tasks", tries=3, params={"page_size": 20}) or {}
        except AkaError:
            raise e from None
        t = next((x for x in d.get("items") or [] if x.get("status") in OPEN), None)
        if not t:
            raise e   # 列表里已经没有了（刚结束），外面重领
        tid = t["id"]
        if t.get("pass_code_submitted"):
            raise e
        try:
            t = {**t, **self._task(tid)}   # 最新详情（授权链接可能换了）
        except AkaError:
            pass
        by = ((_read_json(CLAIMS).get(self.name) or {}).get(str(tid)) or {}).get("by")
        who = f"{_task_label(t)}，{f'{by} 领的' if by else '不是脚本领的'}，还没交 Pass code"
        exp = _ts(t.get("auth_link_expires_at"))
        if t.get("status") == "auth_link_ready" and exp and exp < time.time() + 60:   # 过期了（或者授权完也来不及交）
            self._log(f"aka 上有个没完成的任务 {tid}（{who}），授权链接 {_hm(exp)} 已过期：上报「无法完成」，再领新的")
            ft = self._web_fail(tid)
            self._log(f"任务 {tid} 已上报无法完成（现在「{_task_label(ft)}」），重新领任务")
            return None
        self._log(f"aka 上有个没完成的任务 {tid}（{who}），接手它完成授权")
        t["_resumed"] = True
        return t

    # ---------- 网页接口：上报「无法完成」 ----------

    def _web_session(self, fresh=False) -> requests.Session:
        """网页接口的登录态（cookie，里面有 ditui_csrf）。一个实例登录一次，fresh=True 重新登录。
        用 [platform.<名>] 的 web_username / web_password（就是 aka 网页登录的用户名、密码），
        POST /api/v1/auth/login {"username","password"}（前端 bundle 里看到的；登录不用 CSRF）。代理同开放接口"""
        if getattr(self, "_web", None) is not None and not fresh:
            return self._web
        user = (self.conf.get("web_username") or "").strip()
        pwd = (self.conf.get("web_password") or "").strip()
        if not user or not pwd:
            raise AkaError(f"授权链接过期的任务要上报「无法完成」，开放接口没有这一步、只能用网页登录：在 config/secrets.ini 的 "
                           f"[platform.{self.name}] 填 web_username / web_password（aka 网页登录的用户名、密码），"
                           f"或者先去网页上手动点「无法完成」", code="no_web_login", retry=False)
        s = requests.Session()
        s.trust_env, s.proxies = self.session.trust_env, dict(self.session.proxies)
        s.headers.update({"Accept": "application/json", "Origin": self.base_url, "Referer": self.base_url + "/"})
        try:
            r = s.post(self.base_url + WEB_API + "/auth/login", json={"username": user, "password": pwd}, timeout=TIMEOUT)
        except requests.RequestException as e:
            raise AkaError(f"网页登录 aka 连不上：{type(e).__name__}") from e
        if r.status_code != 200:
            raise AkaError(f"网页登录 aka 失败（HTTP {r.status_code}，用户名密码对吗？）：{r.text[:150]}", r.status_code,
                           "web_login", retry=r.status_code >= 500 or r.status_code == 429)
        self._web = s
        return s

    def _web_fail(self, tid) -> dict:
        """网页上点「无法完成」：POST /api/v1/tasks/{id}/fail {"reason":"成员主动上报无法完成"}（10-30 用户抓的请求），
        非 GET 要带 X-CSRF-Token = cookie ditui_csrf（前端 pc() 就是这么带的）。返回任务（应该是「已失败」）。
        连不上 / 5xx 每秒重试，最多 RETRIES 次；登录态失效（401）重新登录"""
        last, relogin = None, False
        for n in range(1, RETRIES + 1):
            try:
                s = self._web_session(fresh=relogin)
                csrf = next((c.value for c in s.cookies if c.name == "ditui_csrf"), "")
                try:
                    r = s.post(f"{self.base_url}{WEB_API}/tasks/{tid}/fail", json={"reason": FAIL_REASON},
                               headers={"Content-Type": "application/json", "X-CSRF-Token": csrf}, timeout=TIMEOUT)
                except requests.RequestException as e:
                    raise AkaError(f"连不上 aka 网页接口：{type(e).__name__}") from e
                return (self._unwrap(r) or {}).get("task") or {}
            except AkaError as e:
                if e.code in ("no_web_login", "web_login") and not e.retry:
                    raise   # 没配网页账号 / 用户名密码不对：重试没用
                last, relogin = e, e.status == 401
                if not e.retry and not relogin:
                    raise AkaError(f"上报任务 {tid}「无法完成」失败：{e}", e.status, e.code, retry=False) from e
                if n < RETRIES:
                    self._note(f"上报任务 {tid}「无法完成」", n, RETRIES, e)
                    self._pause()
        raise AkaError(f"上报任务 {tid}「无法完成」重试 {RETRIES} 次都失败：{last}", retry=False)

    def _orphan(self, since):
        """领任务的响应丢了时，找平台上是不是已经建了任务：since 之后领的、还开着、没交过 pass code、没被登记过的"""
        try:
            d = self.request("GET", "/tasks", tries=3, params={"page_size": 20}) or {}
        except AkaError:
            return None
        taken = set((_read_json(CLAIMS).get(self.name) or {}).keys())
        for t in d.get("items") or []:
            claimed = _ts(t.get("claimed_at"))
            if (str(t.get("id")) not in taken and t.get("status") in OPEN and not t.get("pass_code_submitted")
                    and claimed and claimed >= since - 5):
                return t
        return None

    def _check_stop(self, proxy) -> None:
        if not proxy:   # 平台代理资源：每个任务平台各分一个代理，没有"同一个出口"可冷却
            return
        """这个代理的出口在冷却中（刚有身份领到的任务因 STOP_REASONS 失败）就不领，免得同一批的身份接着刷失败任务。
        按代理主机（= 出口 IP）记：aka 按出口 IP 限制能上架的号数（10-29 用户确认，一个 IP 上了 6 个就"容量耗尽"），
        而 yanc-1~29 这些账号在同一台主机上出口 IP 都一样，换编号不换主机没用"""
        host = urlsplit(proxy).hostname
        s = (_read_json(CLAIM_STOP).get(self.name) or {}).get(host) or {}
        left = s.get("until", 0) - time.time()
        if left > 0:
            raise AkaError(f"请换 IP：出口 {host} 刚有任务 {s.get('task')} 因「{FAILURES.get(s.get('reason'), s.get('reason'))}」"
                           f"失败，{left / 60:.0f} 分钟内不再用这台机器的代理领（再领只会多刷失败任务），换一台机器的代理再执行",
                           retry=False, stop_batch=True)

    def _set_stop(self, proxy, reason, tid) -> None:
        data = _read_json(CLAIM_STOP)
        data.setdefault(self.name, {})[urlsplit(proxy).hostname] = {"until": time.time() + STOP_MINUTES * 60,
                                                                     "reason": reason, "task": tid}
        _write_json(CLAIM_STOP, data)

    def _claim_once(self, body: dict) -> dict:
        """body：自己的代理 {"proxy_value": …}，平台代理 {"proxy_source": "internal", "proxy_country_id": …, "proxy_city_id": …}"""
        with self._claim_lock():
            self._check_stop(body.get("proxy_value"))
            since = time.time()
            try:
                t = (self._call("POST", "/tasks/claim", CLAIM_TIMEOUT, json=body) or {}).get("task") or {}
            except AkaError as e:
                if e.code == ACTIVE_EXISTS:
                    t = self._take_over(e)   # 平台上已有进行中的任务：没过期就接手；交了 pass code 的抛出去接着等
                    if t is None:            # 过期的已经上报无法完成，名额空出来了，马上再领一次（再不行外面照常重试）
                        t = (self._call("POST", "/tasks/claim", CLAIM_TIMEOUT, json=body) or {}).get("task") or {}
                elif e.status is not None:
                    raise
                else:
                    t = self._orphan(since)   # 超时 / 断连：平台上可能其实已经建了任务
                    if not t:
                        raise
                    self._log(f"领任务的响应丢了，但平台上已经建好了任务 {t['id']}，接着用它")
            if not t.get("id"):
                raise AkaError(f"领任务没返回任务：{str(t)[:200]}")
            self._mark_claimed(t["id"])
            return t

    def _claim(self, body: dict) -> dict:
        """领任务直到拿到授权链接。
        请求失败（超时、409 没有可领任务、5xx、平台代理申请待确认，平台没建任务）：每秒重试，最多 RETRIES 次；
        领到的任务一建就失败（平台多一条失败任务）：用自己的代理时，原因在 STOP_REASONS 里就立刻停并让这个代理冷却；
        其它原因、以及用平台代理（每次重领平台都换一个代理，没有"这个代理不行"一说）：隔 TASK_FAIL_INTERVAL 秒重领，
        最多 TASK_FAIL_RETRIES 次"""
        proxy = body.get("proxy_value")   # 用平台代理时是 None
        last, task_fails = None, 0
        for n in range(1, RETRIES + 1):
            try:
                t = self._claim_once(body)
                tid = t["id"]
                if t.get("status") in ENDED:
                    raise AkaError(f"领到的任务 {tid}「{_task_label(t)}」：{failure_text(t)}", task=t)
                if t.get("status") != "auth_link_ready" or not t.get("auth_link"):
                    t = self._wait_task(tid, {"auth_link_ready"}, LINK_WAIT, proxy)
                    if t.get("status") in ENDED:
                        raise AkaError(f"任务 {tid} 生成授权链接时「{_task_label(t)}」：{failure_text(t)}", task=t)
                    if not t.get("auth_link"):
                        raise AkaError(f"任务 {tid} 是「{_task_label(t)}」但没有授权链接", retry=False)
                return t
            except AkaError as e:
                if not e.retry:
                    raise
                last = e
                if e.task:
                    reason = _stop_reason(e.task) if proxy else None
                    if reason:
                        self._set_stop(proxy, reason, e.task.get("id"))
                        host, tid = urlsplit(proxy).hostname, e.task.get("id")
                        if reason == "enrollment_entry_capacity_exhausted":
                            msg = (f"请换 IP：出口 {host} 能上架的号满了（任务 {tid} 回「授权入口容量已耗尽」，aka 按出口 IP 限数量），"
                                   f"换一台机器的代理再执行")
                        else:
                            msg = f"请换代理：{mask_proxy(proxy)} 不能用（任务 {tid}：{failure_text(e.task)}），换个代理再执行"
                        raise AkaError(msg + "；这一批后面的身份不再执行", retry=False, stop_batch=True) from e
                    task_fails += 1
                    if task_fails > TASK_FAIL_RETRIES:
                        raise AkaError(f"领到的任务连续 {task_fails} 次一建就失败，不再重领（每次重领平台都多一条失败任务）："
                                       f"{e}", retry=False) from e
                    self._log(f"{e}，{TASK_FAIL_INTERVAL} 秒后重领（任务失败最多重领 {TASK_FAIL_RETRIES} 次）")
                    self._pause(TASK_FAIL_INTERVAL)
                    continue
                if n < RETRIES:
                    self._note("领任务", n, RETRIES, e)
                    self._pause()
        raise AkaError(f"领任务重试 {RETRIES} 次都失败，最后一次：{last}", retry=False)

    def _task(self, tid) -> dict:
        return (self._call("GET", f"/tasks/{tid}") or {}).get("task") or {}

    def _wait_task(self, tid, done: set, limit: int, proxy: str) -> dict:
        """每秒查一次任务详情，直到状态进入 done 或结束（失败/取消/过期）。查询出错不算失败，接着查；
        平台要求重新提交代理（current_step=submit_proxy）就再交一次。超时抛不可重试的错（任务还开着，不能再领一个）"""
        end = time.monotonic() + limit
        t, err, resubmit_at = {}, None, 0
        while True:
            try:
                t, err = self._task(tid), None
            except AkaError as e:
                if not e.retry:
                    raise
                err = e
            if t.get("status") in done or t.get("status") in ENDED:
                return t
            if t.get("current_step") == "submit_proxy" and time.monotonic() > resubmit_at:
                resubmit_at = time.monotonic() + 10
                if not proxy:
                    self._log(f"任务 {tid} 要求重新提交代理，但这次用的是平台代理、没有代理可交，继续等平台处理")
                else:
                    self._log(f"任务 {tid} 要求重新提交代理，再交一次")
                    try:
                        self._call("POST", f"/tasks/{tid}/steps/submit_proxy", json={"proxy_value": proxy})
                    except AkaError as e:
                        self._log(f"重新提交代理失败：{e}")
            if time.monotonic() > end:
                raise AkaError(f"任务 {tid} 等了 {limit} 秒还是「{_task_label(t)}」"
                               + (f"（最后一次查询出错：{err}）" if err else ""), retry=False)
            self._pause()

    def _submit_code(self, tid, code) -> dict:
        """提交 pass code，失败每秒重试。响应丢了时先查任务：已经交上了就不重复交"""
        last = None
        for n in range(1, RETRIES + 1):
            try:
                return (self._call("POST", f"/tasks/{tid}/steps/submit_pass_code", json={"pass_code": code}) or {}).get("task") or {}
            except AkaError as e:
                last = e
                try:
                    t = self._task(tid)
                    if t.get("pass_code_submitted") or t.get("status") in ("passcode_pending", "completed") + ENDED:
                        return t
                except AkaError:
                    pass
                if not e.retry:
                    raise
                if n < RETRIES:
                    self._note(f"任务 {tid} 提交 Pass code", n, RETRIES, e)
                    self._pause()
        raise AkaError(f"任务 {tid} 提交 Pass code 重试 {RETRIES} 次都失败：{last}", retry=False)

    def _claim_body(self, opts) -> tuple[dict, str]:
        """弹框里选的代理方式 → (领任务的请求体, 日志里怎么称呼它)"""
        if opts.get("proxy_source") == "internal":
            try:
                country = int(opts.get("proxy_country_id") or INTERNAL_US)
            except ValueError:
                raise PlatformError("平台代理的国家 ID 要填数字（211 = 美国）") from None
            return ({"proxy_source": "internal", "proxy_country_id": country, "proxy_city_id": 0},
                    f"平台代理资源（国家 {country}{'·美国' if country == INTERNAL_US else ''}，不限城市）")
        try:
            proxy = normalize_proxy(opts.get("proxy"))
        except ValueError as e:
            raise PlatformError(str(e)) from None
        if not proxy or "@" not in proxy:
            raise PlatformError("aka 要求代理带用户名和密码，例如 http://user:pass@1.2.3.4:51677"
                                "（不想自己提供就把代理方式选成「平台代理资源」）")
        return {"proxy_value": proxy}, f"代理 {mask_proxy(proxy)} "

    def onboard(self, ctx, email, opts):
        """上一个新方案。「一键上架」带 skip_existing，号在 aka 上已经有（占了位）就不会走到这里（见 platforms.onboard）"""
        self.ctx = ctx
        with self._onboard_lock(opts.get("deadline")):   # 单线程上架：领任务到平台确认，整个流程同一时间只有一个身份在做
            t = self._onboard_one(ctx, email, opts)
        return self._result(t, email)

    def fill(self, ctx, email, opts) -> str:
        """「aka 批量上架」：一直上，直到有效方案（_check_solutions）这个号都有了（10-30 用户："单独上架脚本就是一直上满所有类型"）。
        每一个都走 _onboard_one（撞方案换任务重领）。中途出错 / 时间快到就停，这次已经上了的记在日志里"""
        self.ctx = ctx
        got = []
        with self._onboard_lock(opts.get("deadline")):
            while True:
                try:
                    t = self._onboard_one(ctx, email, opts, known={int(a.tag) for a in got if a.tag.isdigit()})
                except AllSolutions as e:
                    have = "、".join(map(str, sorted(e.have)))
                    if not got:
                        return f"有效方案这个号都上过了（已有方案 {have}），这次没上新的"
                    return (f"这次上了 {len(got)} 个方案：" + "、".join(f"aka{a.tag}（账号 {a.account_id}，{a.label}）" for a in got)
                            + f"；有效方案都有了（已有方案 {have}）")
                except Exception:
                    if got:
                        self._log("这次已经上了：" + "、".join(f"aka{a.tag}（账号 {a.account_id}）" for a in got) + "，然后停了")
                    raise
                acc = self._result(t, email)
                got.append(acc)
                self._log(f"✓ 上了方案 {acc.tag or '?'}，接着上下一个方案")

    def _onboard_one(self, ctx, email, opts, known=frozenset()) -> dict:
        """上一个这个号还没有的方案，返回完成的任务。分到已有的方案（DupSolution）就换个任务重领，不限次数；
        有效方案都有了抛 AllSolutions；deadline 前不够上一次就停。known：刚上的、账号列表里可能还没刷出来的方案"""
        body, what = self._claim_body(opts)
        proxy = body.get("proxy_value")
        deadline = opts.get("deadline")   # time.monotonic() 时刻：脚本按自己的 MAX_SECONDS 给，到点前要收手
        dups, resumed_failed = 0, False
        while True:
            self._check_solutions(email, known)   # 可领的方案这个号都有了就不领
            if deadline and time.monotonic() > deadline - ATTEMPT_SECONDS:
                raise PlatformError("这次执行的时间快用完了，先停" + (f"（已经撞了 {dups} 次这个号已有的方案）" if dups else "")
                                    + "；再执行一次接着领")
            self._log(f"用{what}领任务（失败每秒重试，最多 {RETRIES} 次）…" if not dups
                      else f"换个任务重领（第 {dups + 1} 次，撞方案不限次数）…")
            t = self._claim(body)
            try:
                return self._finish(ctx, t, proxy)
            except DupSolution as e:
                dups += 1
                self._log(str(e))
            except PlatformError as e:
                # 接手的别人丢下的任务没成（比如授权链接早过期了）：它结束了名额就空出来，领个新的接着上，只这样放过一次
                if not t.get("_resumed") or resumed_failed:
                    raise
                resumed_failed = True
                self._log(f"接手的任务没成（{e}），领个新任务接着上")

    def _result(self, t, email) -> AccountStatus:
        """完成的任务 → 平台账号状态，顺手记下 账号 ID → 邮箱，以及本地的「刚上了哪个方案」（见 list_accounts）"""
        acc = t.get("account") or {}
        if acc.get("id") is not None and (acc.get("solution") or {}).get("id") is None:
            acc = self._wait_solution(t["id"]) or acc
        if acc.get("id") is not None:
            _remember(self.name, acc["id"], email)
            self._remember_local(acc, email, t["id"])
        sol = (acc.get("solution") or {}).get("id")
        self._log(f"✓ 任务 {t['id']} 已完成" + (f"，平台账号 {acc['id']}" if acc.get("id") is not None else "")
                  + (f"，方案 {sol}" if sol is not None else "，平台还没给方案号（等平台刷出来再算）"))
        if acc:
            return self._status(acc, _local_map(self.name))
        # 任务详情里没带账号：去账号列表里按邮箱找
        found = self.find_account(email)
        return found or AccountStatus(platform=self.name, account_id="?", emails=[email.lower()], status="pending",
                                      label="待确认", level="off")

    def _wait_solution(self, tid):
        """任务完成那一刻 account.solution 常常还是空的（10-30 实测，十几秒后才有）：每 2 秒查一次任务详情，
        最多等 SOLUTION_WAIT 秒，等到了返回带方案的 account，等不到返回 None"""
        self._log(f"任务 {tid} 完成了，平台还没给方案号，等一下（最多 {SOLUTION_WAIT} 秒）…")
        end = time.monotonic() + SOLUTION_WAIT
        while time.monotonic() < end:
            self._pause(2)
            try:
                a = self._task(tid).get("account") or {}
            except AkaError:
                continue
            if (a.get("solution") or {}).get("id") is not None:
                return a
        return None

    def _remember_local(self, acc, email, tid) -> None:
        """记下刚上架的号（单线程锁里调，不会两个进程同时写），顺手清掉过期的"""
        sol = acc.get("solution") or {}
        data = _read_json(LOCAL_ACCOUNTS)
        now = time.time()
        mine = {k: v for k, v in (data.get(self.name) or {}).items() if v.get("at", 0) > now - LOCAL_KEEP}
        mine[str(acc["id"])] = {"email": email.lower(), "solution": sol.get("id"), "solution_name": sol.get("name"),
                                "task": tid, "at": now}
        data[self.name] = mine
        _write_json(LOCAL_ACCOUNTS, data)

    def _finish(self, ctx, t, proxy) -> dict:
        """领到 / 接手的任务：浏览器里授权 → 提交 pass code → 等平台确认，返回完成的任务"""
        tid = t["id"]
        if not proxy:
            q = t.get("proxy_quality") or {}
            where = " ".join(x for x in (q.get("country"), q.get("region"), q.get("city")) if x)
            self._log(f"平台分配的代理：{mask_proxy(t.get('proxy')) or '（没返回）'}"
                      + (f"，{where}" if where else "")
                      + (f"，纯净度 {q['purity_score']}" if q.get("purity_score") is not None else ""))
        self._log(f"{'接手' if t.get('_resumed') else '领到'}任务 {tid}，在浏览器里授权…")
        code = self.authorize(ctx, t["auth_link"])
        self._log("提交 Pass code 到 aka…")
        t = self._submit_code(tid, code)
        if t.get("status") not in ("completed", "auth_link_ready") + ENDED:
            t = self._wait_task(tid, {"completed", "auth_link_ready"}, CONFIRM_WAIT, proxy)
        st = t.get("status")
        if st == "auth_link_ready":
            raise PlatformError(f"任务 {tid}：Pass code 没校验通过（{failure_text(t)}），任务还开着，可以在 aka 网页上处理")
        if st != "completed":
            if t.get("failure_reason") in DUP_REASONS or t.get("failure_detail") in DUP_REASONS:
                raise DupSolution(f"任务 {tid} 分到的方案这个号已经上过了（{failure_text(t)}），白花了一次打码费")
            raise PlatformError(f"任务 {tid}「{_task_label(t)}」：{failure_text(t)}")
        return t

    def _check_solutions(self, email, known=frozenset()) -> None:
        """日志里写现在各方案的余量、这个号已有哪些方案；有效方案这个号都上过了就抛 AllSolutions（再领大概率撞「已在池中」）。
        有效方案 = 可领余量占所有方案合计 MIN_SHARE（30%）以上的（10-30 用户："任务数量占总数30%+才作为有效的id"）：
        平台按余量比例分方案，占比小的很难分到，为它一直重领只会一直撞。一个都不到 30%（分得太散）就退一步只算余量最多的。
        known 并进已有的方案（刚上完、账号列表里可能还没有）。查不到（平台抖）、现在一个可领的都没有，都不拦，照常领"""
        try:
            opt = self.request("GET", "/tasks/claim-options", tries=3) or {}
        except AkaError as e:
            self._log(f"查可领任务失败（{e}），直接去领")
            return
        avail = {}
        for item in opt.get("items") or []:
            for s in item.get("solutions") or []:
                if s.get("solution_id") is not None:
                    avail[s["solution_id"]] = avail.get(s["solution_id"], 0) + int(s.get("available") or 0)
        total = sum(int(x.get("available") or 0) for x in opt.get("items") or [])
        try:
            have = {int(a.tag) for a in self.list_accounts() if email.lower() in a.emails and a.tag.isdigit()}
        except AkaError as e:
            self._log(f"aka 现在可领任务 {total} 个；查这个号已有的方案失败（{e}），直接去领")
            return
        have |= set(known)
        pool = sum(avail.values())
        if not pool:
            self._log(f"aka 现在可领任务 {total} 个，各方案都没有余量，照常去领（领不到会重试）")
            return
        valid = {s for s, n in avail.items() if n / pool >= MIN_SHARE}
        note = ""
        if not valid:   # 分得太散，一个都不到 30%：只算余量最多的
            top = max(avail.values())
            valid = {s for s, n in avail.items() if n == top}
            note = f"（没有一个占到 {MIN_SHARE:.0%}，退一步只算余量最多的）"
        miss = sorted(valid - have)
        ids = lambda xs: "、".join(map(str, sorted(xs)))
        self._log(f"aka 现在可领任务 {total} 个（" + "、".join(f"方案 {s} 剩 {n}（{n / pool:.0%}）" for s, n in sorted(avail.items()))
                  + f"）；占 {MIN_SHARE:.0%} 以上才算有效：方案 {ids(valid)}{note}；"
                  + (f"这个号已有方案 {ids(have)}" + (f"，还缺有效方案 {ids(miss)}" if miss else "") if have else "这个号还没上过 aka"))
        if not miss:
            raise AllSolutions(f"这个号已有方案 {ids(have)}，有效方案（可领余量占 {MIN_SHARE:.0%} 以上：{ids(valid)}）都上过了，"
                               f"再领大概率撞「该账号已在池中」，跳过", have)

    def relogin(self, ctx, acc):
        raise PlatformError("aka 没有重新登录接口，掉登的号要在 aka 网页上处理")


def _pid_alive(pid: int) -> bool:
    """进程还在不在。Windows 上不能用 os.kill(pid, 0)（那会直接结束进程），用 OpenProcess + GetExitCodeProcess"""
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        code = ctypes.c_ulong()
        return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259   # STILL_ACTIVE
    finally:
        k32.CloseHandle(h)


def _hm(ts) -> str:
    return time.strftime("%H:%M", time.localtime(ts))


def _ts(v):
    """平台的 ISO 时间（带 Z）转时间戳，没有或转不了返回 None"""
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None
