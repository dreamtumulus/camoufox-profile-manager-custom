"""tmdapi 上号平台·供应商端（https://tmdapi.com/vendor-portal/）。2026-12-09 用户：「把这个平台对接到这个系统」。
接口依据当天的网页前端代码（/vendor-portal/assets/app.js、vendor.js、vendor-import.js、stats.js）和用供应商账号实际调的结果：
登录、账号列表、上号记录、建会话 → 拿授权链接 → 用假授权码提交（被拒）→ 取消，这几步都真调过；
**真授权码提交之后的那一段（exchanging → … → done）没有自己跑过**，是照前端的状态机和上号记录里 6 条 done 的样子写的。

- 接口前缀 /vendor-portal/api/vendor/v1，失败一律 {"error": {"code", "message", "request_id"}}。
- 登录：POST /auth/login {login, password} → {user, vendor:{code, name, status}, csrf_token}，会话在 cookie vp_vendor_sid
  （HttpOnly、会话 cookie），非 GET 请求还要带 X-CSRF-Token。没登录回 401 unauthenticated，CSRF 不对回 403 csrf_invalid。
  同一个账号几处同时登录互不影响（实测：第二处登录、退出，第一处照常），所以 cookie + CSRF 拼成一个「token」
  走基类那套 config/platform_tokens.json，面板和各浏览器进程共用，不用每个进程各登一次。
- 账号列表：GET /accounts?page=&page_size=（最大 100，再大回 400）&q=（按邮箱搜）→ {items, total, page, page_size}。
  号的字段：id、email、name、plan、state（active / error / …）、display{badge（界面上那个词：正常 / 冷却中 / 待投入 /
  异常 / 已停用 / 已封禁）, reason, reason_code, actions（relogin / change_proxy）}、fault{type, message}、cooldown_until、
  proxy{label, source}、quota{five_hour / seven_day / seven_day_fable: {used（0~1 的比例）, resets_at}, sampled_at}、
  cost{today, total}（美元）、requests_today、lifetime_minutes、dead_at。
- 上架：POST /onboard/sessions {proxy, name, remark} → 201 {id, state:"awaiting_code", auth_url, expires_at（约 28 分钟）}
  → 浏览器里授权出 code#state → POST /onboard/sessions/{id}/complete {code}
  → 状态 exchanging → verifying → creating → testing → done / done_with_fault（号建了、可用性检测没过）/ failed / expired，
  GET /onboard/sessions/{id} 轮询；完成后 account_id 是平台上的账号 ID、detected{email, plan} 是平台认出来的号。
  授权码不对回 422 code_invalid，会话不变（还是 awaiting_code）；链接过期回 link_expired。
  不用了要 POST …/cancel，代理才放回去（实测：取消后那条代理又出现在空闲列表里）。
- 代理（proxy 这一项）三种写法：
  {"source":"own","address":"http://用户:密码@主机:端口","default_scheme":"http"}   自己填的代理
  {"source":"own","proxy_id": N}                                                    「我的 IP 库」里的一条（GET /proxies/idle 是空闲的）
  {"source":"pool"}                                                                 平台 IP 池自动分配（这个账号没开，GET /proxy-pool 回 403）
  代理不能用的错误码：not_found / proxy_invalid / proxy_in_use / proxy_unreachable（前端列的）。实测填一条连不上的代理，
  回的是 502 remote_error「处理失败，请稍后重试或联系平台」，上号记录里多一条 failed——平台建会话时会现测这条代理。
  **用 address 填的代理，平台会顺手存进「我的 IP 库」**（实测：会话失败了那条代理也留在库里、算空闲）。所以流程交来的
  代理先在库里按 主机 + 端口 + 用户名 找，库里已经有就用它的 proxy_id，不重复往库里塞。
  用哪种由 secrets.ini 这一节的 proxy_source 定：
    flow（默认）= 流程交过来的成员子域名代理，和别的平台一样；流程没交代理时才退到 IP 库、再退到 IP 池
    library     = 一律从「我的 IP 库」挑空闲的（不通、被占的换下一条）
    pool        = 一律让平台 IP 池分配
- 重新授权：POST /accounts/{id}/relogin → 一个 purpose=relogin 的会话，后面和上架一样（前端 showAccount 里的做法，没实际跑过）。
"""

import time
from datetime import datetime
from urllib.parse import quote, urlsplit

import requests

from identity_store import mask_proxy

from .base import TIMEOUT, AccountStatus, Platform, PlatformError, local_accounts, remember_account

API = "/vendor-portal/api/vendor/v1"
COOKIE = "vp_vendor_sid"
SESSION_TTL = 6 * 3600      # 登录不返回有效期（会话 cookie）；按 6 小时算，中途失效回 401 / csrf_invalid 会自动重登
PAGE_SIZE = 100             # 接口允许的最大值
POLL_SECONDS = 1
WAIT_SECONDS = 180          # 交了授权码之后等平台处理完最多多久；到点还在处理就按「处理中」返回，不算失败
LIBRARY_TRIES = 5           # 从 IP 库挑代理时，不能用的最多换几条
PROCESSING = {"exchanging", "verifying", "creating", "testing"}
BAD_PROXY = {"not_found", "proxy_invalid", "proxy_in_use", "proxy_unreachable"}
SESSION_LABELS = {"awaiting_code": "待提交授权码", "exchanging": "换取凭证中", "verifying": "校验中", "creating": "创建中",
                  "testing": "检测中", "done": "已完成", "done_with_fault": "处理异常", "failed": "失败",
                  "expired": "已过期", "canceled": "已取消"}
STATE_LABELS = {"ok": "正常", "active": "正常", "cooling": "冷却中", "pending": "待投入", "error": "异常",
                "disabled": "已停用", "banned": "已封禁"}
BADGE_LEVELS = {"正常": "ok", "冷却中": "warn", "待投入": "warn", "已停用": "off"}   # 别的（异常、已封禁、测试隔离…）都算 bad
PLAN_LABELS = {"team_premium": "Team Premium", "enterprise_premium": "Enterprise Premium", "max_20x": "Max 20x",
               "max_5x": "Max 5x", "pro": "Pro", "team": "Team", "enterprise": "Enterprise", "free": "Free"}


class TmdapiError(PlatformError):
    """带着平台错误码的 PlatformError（code 是 error.code，比如 proxy_in_use、code_invalid）"""

    def __init__(self, message, code="", status=0):
        super().__init__(message)
        self.code = code
        self.status = status


class Tmdapi(Platform):
    TYPE = "tmdapi"
    LABEL = "tmdapi"
    NEEDS_FLOW_PROXY = False    # 流程没交成员代理也能上架（从平台的 IP 库 / IP 池取），team_onboard 看这个

    def __init__(self, name, conf):
        conf = dict(conf)
        # 平台管它叫「登录名」（形如 1021-25-06@vp.test）；基类重登时查的是 email / password
        if not conf.get("email"):
            conf["email"] = conf.get("login") or conf.get("username") or ""
        super().__init__(name, conf)
        if not self.base_url:
            self.base_url = "https://tmdapi.com"
        # 填了带路径的地址（https://tmdapi.com/vendor-portal/）也认，只留站点
        parts = urlsplit(self.base_url)
        if parts.scheme and parts.netloc:
            self.base_url = f"{parts.scheme}://{parts.netloc}"
        source = ((conf.get("proxy_source") or "flow").split() or ["flow"])[0].lower()
        self.proxy_source = source if source in ("flow", "library", "pool") else "flow"

    # ---------- 登录 / 响应 ----------

    def _login(self):
        self.session.cookies.clear()
        try:
            resp = self.session.post(self.base_url + API + "/auth/login", timeout=TIMEOUT, headers={"Accept": "application/json"},
                                     json={"login": self.conf["email"].strip(), "password": self.conf["password"]})
        except requests.RequestException as e:
            raise PlatformError(f"连不上平台「{self.name}」：{type(e).__name__}") from e
        try:
            data = self._unwrap(resp)
        except TmdapiError as e:
            raise PlatformError(f"平台「{self.name}」登录失败：{e}") from None
        sid = resp.cookies.get(COOKIE) or self.session.cookies.get(COOKIE)
        csrf = data.get("csrf_token") if isinstance(data, dict) else ""
        # cookie 只放在 token 里、每次请求自己带，不留在 session 里（几个进程共用一份 token，免得各带各的）
        self.session.cookies.clear()
        if not sid or not csrf:
            raise PlatformError(f"平台「{self.name}」登录没有返回会话（cookie {COOKIE} / csrf_token）")
        status = ((data.get("vendor") or {}).get("status") or "active").lower()
        if status != "active":
            raise PlatformError(f"平台「{self.name}」的供应商账号状态是 {status}，不是 active")
        return f"{sid}|{csrf}", SESSION_TTL

    def _unwrap(self, resp):
        try:
            j = resp.json()
        except ValueError:
            if resp.status_code < 400 and not (resp.text or "").strip():
                return None
            raise TmdapiError(f"平台返回的不是 JSON（HTTP {resp.status_code}）：{(resp.text or '')[:150]}",
                              status=resp.status_code) from None
        if resp.status_code >= 400:
            err = j.get("error") if isinstance(j, dict) and isinstance(j.get("error"), dict) else {}
            code = str(err.get("code") or "")
            text = str(err.get("message") or resp.reason or "请求失败")[:300]
            raise TmdapiError(f"{text}（{code or 'HTTP'} {resp.status_code}）", code=code, status=resp.status_code)
        return j

    def _send(self, method, path, token, idempotent=None, **kw):
        sid, _, csrf = str(token).partition("|")
        headers = {"Authorization": None, "Accept": "application/json", "Cookie": f"{COOKIE}={sid}", **kw.pop("headers", {})}
        if csrf and method.upper() not in ("GET", "HEAD"):
            headers["X-CSRF-Token"] = csrf
        return super()._send(method, API + path, token, idempotent=idempotent, headers=headers, **kw)

    def request(self, method, path, idempotent=None, **kw):
        try:
            return super().request(method, path, idempotent=idempotent, **kw)
        except TmdapiError as e:
            if e.code != "csrf_invalid":
                raise
        # CSRF 对不上（会话被平台换掉了）：请求没被处理，重新登录后再发一次
        self._token = ""
        self._relogin_platform()
        return super().request(method, path, idempotent=idempotent, **kw)

    def preflight(self) -> None:
        """上架前的检查（只读）：能登录、供应商账号是 active；要从 IP 库取代理的，库里得有空闲的。不行抛 PlatformError"""
        me = self.request("GET", "/auth/me") or {}
        status = ((me.get("vendor") or {}).get("status") or "active").lower()
        if status != "active":
            raise PlatformError(f"供应商账号状态是 {status}，不是 active")
        if self.proxy_source == "library" and not self._idle_proxies():
            raise PlatformError("「我的 IP 库」里没有空闲的代理了（proxy_source = library）")

    # ---------- 状态 ----------

    def _pages(self, path: str, query: str = "") -> list:
        out, page = [], 1
        while True:
            d = self.request("GET", f"{path}?page={page}&page_size={PAGE_SIZE}{query}") or {}
            items = [i for i in d.get("items") or [] if isinstance(i, dict)]
            out.extend(items)
            if not items or len(out) >= int(d.get("total") or 0) or page >= 200:
                return out
            page += 1

    def list_accounts(self):
        mine = local_accounts(self.name)
        return [self._status(i, mine) for i in self._pages("/accounts")]

    def find_account(self, email):
        """按邮箱找：先用平台的搜索，搜不到再看上架时记下的账号 ID（平台上认出来的邮箱和身份邮箱不一样的时候）。
        同一个邮箱有几条的（封了又重新上的）：挑没死的"""
        email = email.strip().lower()
        mine = local_accounts(self.name)
        hits = [a for a in (self._status(i, mine) for i in self._pages("/accounts", "&q=" + quote(email))) if email in a.emails]
        if not hits:
            for account_id, owner in mine.items():
                if owner == email:
                    try:
                        hits.append(self._account(account_id))
                    except TmdapiError as e:
                        if e.status != 404:
                            raise
        if not hits:
            return None
        hits.sort(key=lambda a: (a.archived, a.level == "bad"))
        return hits[0]

    def _account(self, account_id) -> AccountStatus:
        return self._status(self.request("GET", f"/accounts/{quote(str(account_id))}") or {}, local_accounts(self.name))

    def _status(self, i: dict, mine: dict) -> AccountStatus:
        account_id = str(i.get("id") or "")
        emails = []
        for v in (i.get("email"), mine.get(account_id), i.get("name")):
            v = (v or "").strip().lower() if isinstance(v, str) else ""
            if v and "@" in v and v not in emails:
                emails.append(v)
        display = i.get("display") if isinstance(i.get("display"), dict) else {}
        fault = i.get("fault") if isinstance(i.get("fault"), dict) else {}
        state = str(i.get("state") or "").lower()
        label = str(display.get("badge") or STATE_LABELS.get(state) or state or "未知")
        if label in BADGE_LEVELS:
            level = BADGE_LEVELS[label]
        elif display.get("badge") or fault or state in ("error", "banned"):
            level = "bad"
        else:
            level = "warn"
        banned = fault.get("type") == "banned" or display.get("reason_code") == "banned" or label == "已封禁"
        detail = str(display.get("reason") or fault.get("message") or "")
        upstream = fault.get("upstream_message")
        if isinstance(upstream, str) and upstream.strip():
            detail = f"{detail}（{upstream.strip()}）" if detail else upstream.strip()
        if i.get("cooldown_until") and level != "bad":
            detail = (detail + "，" if detail else "") + f"预计 {_fmt(i['cooldown_until'])} 恢复"
        extra = {}
        if i.get("plan"):
            extra["套餐"] = PLAN_LABELS.get(str(i["plan"]), str(i["plan"]))
        proxy = i.get("proxy") if isinstance(i.get("proxy"), dict) else {}
        if proxy.get("label"):
            extra["代理"] = f"{proxy['label']}（{'IP 池' if proxy.get('source') == 'pool' else '自有'}）"
        if i.get("requests_today") is not None:
            extra["今日请求"] = i["requests_today"]
        if i.get("lifetime_minutes") is not None:
            extra["寿命"] = _lifetime(i["lifetime_minutes"])
        if i.get("last_used_at"):
            extra["最近使用"] = _fmt(i["last_used_at"])
        if i.get("onboarded_at"):
            extra["上号时间"] = _fmt(i["onboarded_at"])
        if i.get("remark"):
            extra["备注"] = str(i["remark"])
        # 平台判了「死号」（dead_at 有值；实测 12-09：封禁 fault.type = banned，授权失效 = auth，订阅失效 / 套餐不符 = lost）
        kind = "banned" if banned else str(fault.get("type") or display.get("reason_code") or "").lower()
        dead = (detail or label)[:120] if (banned or (i.get("dead_at") and level == "bad")) else ""
        return AccountStatus(
            platform=self.name, account_id=account_id, emails=emails, status=state or label, label=label, level=level,
            detail=detail[:300], archived=False, can_relogin="relogin" in (display.get("actions") or []) and not banned,
            extra=extra, raw=i, usage=self._usage(i.get("quota")), money=self._money(i.get("cost")),
            dead=dead, dead_kind=(kind or "dead") if dead else "",
        )

    @staticmethod
    def _money(cost) -> list:
        """金额：cost.today / cost.total 是这个号今天、累计的消耗（美元，字符串）"""
        out = []
        for key, name in (("today", "今日消费"), ("total", "累计消费")):
            try:
                out.append([name, f"${float((cost or {})[key]):,.2f}"])
            except (KeyError, TypeError, ValueError):
                pass
        return out

    @staticmethod
    def _usage(quota):
        """平台记的配额窗口 → 面板「用量 5h·周」列要的样子（见 AccountStatus.usage）。used 是 0~1 的比例。
        窗口的重置时间已经过了的：那是上个周期最后一次读数（号没流量就不更新），照前端的做法算已重置、0%"""
        if not isinstance(quota, dict):
            return None
        now = time.time()

        def win(key):
            w = quota.get(key)
            if not isinstance(w, dict) or w.get("used") is None:
                return None
            try:
                pct = round(min(100.0, max(0.0, float(w["used"]) * 100)), 1)
            except (TypeError, ValueError):
                return None
            reset = int(_ts(w.get("resets_at")))
            if reset and reset <= now:
                return {"pct": 0.0, "reset": 0}
            return {"pct": pct, "reset": reset}

        five, week, fable = win("five_hour"), win("seven_day"), win("seven_day_fable")
        if not five and not week:
            return None
        return {"five": five, "week": week, "scoped": [{"name": "Fable", **fable}] if fable else [],
                "updated": int(_ts(quota.get("sampled_at")))}

    # ---------- 代理 ----------

    def _idle_proxies(self) -> list:
        d = self.request("GET", "/proxies/idle") or {}
        return [i for i in d.get("items") or [] if isinstance(i, dict) and i.get("proxy_id")]

    @staticmethod
    def _own(proxy: str) -> dict:
        scheme = urlsplit(proxy).scheme.lower() if "://" in proxy else ""
        return {"source": "own", "address": proxy, "default_scheme": scheme if scheme in ("http", "https", "socks5", "socks5h") else "http"}

    def _saved(self, proxy: str):
        """这条代理在「我的 IP 库」里的那一条（按 主机 + 端口 + 用户名 对），没有返回 None。查不了也当没有"""
        try:
            parts = urlsplit(proxy if "://" in proxy else "http://" + proxy)
            host, port, user = (parts.hostname or "").lower(), parts.port, parts.username or ""
        except ValueError:
            return None
        if not host or not port:
            return None
        try:
            items = (self.request("GET", "/proxy-library") or {}).get("items") or []
        except PlatformError:
            return None
        for i in items:
            if (isinstance(i, dict) and i.get("id") and str(i.get("host") or "").lower() == host
                    and str(i.get("port") or "") == str(port) and str(i.get("username") or "") == user):
                return i
        return None

    def _proxy_choices(self, ctx, proxy: str) -> list:
        """这次上架依次试的代理 [(交给平台的 proxy, 日志里怎么叫它)]，见文件头「代理」"""
        source = self.proxy_source
        if source == "flow" and proxy:
            saved = self._saved(proxy)
            if saved:
                return [({"source": "own", "proxy_id": int(saved["id"])}, f"代理 {mask_proxy(proxy)}（平台 IP 库里已有，#{saved['id']}）")]
            return [(self._own(proxy), f"代理 {mask_proxy(proxy)}")]
        if source == "pool":
            return [({"source": "pool"}, "平台 IP 池自动分配")]
        idle = self._idle_proxies()
        if idle:
            if source == "flow":
                ctx.log(f"流程没有交代理过来，改从{self.label}的「我的 IP 库」里挑（空闲 {len(idle)} 条）")
            return [({"source": "own", "proxy_id": int(i["proxy_id"])}, f"IP 库 #{i['proxy_id']} {i.get('label') or ''}".strip())
                    for i in idle[:LIBRARY_TRIES]]
        if source == "library":
            raise PlatformError(f"{self.label}的「我的 IP 库」里没有空闲的代理了（proxy_source = library）；"
                                f"去平台上加代理，或者把 proxy_source 改成 flow 用成员代理")
        return [({"source": "pool"}, "平台 IP 池自动分配")]

    # ---------- 上架 / 重新授权 ----------

    def _session(self, sid) -> dict:
        return self.request("GET", f"/onboard/sessions/{quote(str(sid))}") or {}

    def _cancel(self, ctx, sid) -> None:
        """授权没做成：把会话取消，代理放回去。取消不了（已经过期、已经在处理）不管"""
        try:
            self.request("POST", f"/onboard/sessions/{quote(str(sid))}/cancel", idempotent=True)
            ctx.log("没授权成，已经取消平台上的这个上号会话（代理放回去了）")
        except Exception as e:  # noqa: BLE001
            if type(e).__name__ == "TaskCancelled":
                raise
            ctx.log(f"取消平台上的上号会话没成（不影响，会话到点自己过期）：{str(e)[:120]}")

    @staticmethod
    def _why(s: dict) -> str:
        text = str(s.get("message") or "")
        if s.get("upstream_message"):
            text += f"（错误原文：{str(s['upstream_message'])[:200]}）"
        if s.get("error_code"):
            text += f"［{s['error_code']}］"
        return text.strip() or "平台没给原因"

    def _finish(self, ctx, session: dict, email: str, what: str) -> AccountStatus:
        """拿着平台给的会话：浏览器里授权 → 交授权码 → 等平台处理完，返回这个号现在的状态"""
        sid, auth_url = session.get("id"), session.get("auth_url")
        if not sid or not auth_url:
            raise PlatformError(f"平台没有返回授权链接：{str(session)[:200]}")
        try:
            code = self.authorize(ctx, auth_url)
        except BaseException:
            self._cancel(ctx, sid)
            raise
        ctx.log("回填授权码到平台…")
        try:
            s = self.request("POST", f"/onboard/sessions/{quote(str(sid))}/complete", json={"code": code}) or {}
        except TmdapiError as e:
            if e.code in ("code_invalid", "link_expired"):
                self._cancel(ctx, sid)
            raise
        s = {**session, **s}
        deadline, last = time.monotonic() + WAIT_SECONDS, None
        while str(s.get("state") or "") in PROCESSING:
            state = str(s.get("state"))
            if state != last:
                last = state
                ctx.log(f"平台处理中：{SESSION_LABELS.get(state, state)}")
            if time.monotonic() > deadline:
                break
            ctx.sleep(POLL_SECONDS, POLL_SECONDS)
            s = {**s, **self._session(sid)}
        state = str(s.get("state") or "")
        account_id = s.get("account_id")
        seen = str((s.get("detected") or {}).get("email") or "").strip().lower()
        if account_id:
            remember_account(self.name, account_id, email)
        if seen and seen != email.lower():
            ctx.log(f"注意：平台认出来的号是 {seen}，和这个身份的邮箱 {email} 不一样（授权时登录的是哪个号，上去的就是哪个）")
        if state in PROCESSING:
            ctx.log(f"等了 {WAIT_SECONDS} 秒平台还在处理（{SESSION_LABELS.get(state, state)}），先算提交成功，面板上看后续状态")
            return AccountStatus(platform=self.name, account_id=str(account_id or f"会话 {str(sid)[:8]}"), emails=[email.lower()],
                                 status=state, label="处理中", level="warn", detail=self._why(s) if s.get("message") else "", raw=s)
        if state not in ("done", "done_with_fault"):
            raise PlatformError(f"{what}{SESSION_LABELS.get(state, state or '没成')}：{self._why(s)}")
        acc = None
        if account_id:
            try:
                acc = self._account(account_id)
            except PlatformError as e:
                ctx.log(f"查平台上这个号的详情失败：{e}")
        if state == "done_with_fault" or s.get("test_timed_out"):
            reason = "可用性检测超时" if s.get("test_timed_out") else "可用性检测没通过"
            detail = f"{reason}：{self._why(s)}" if s.get("message") or s.get("upstream_message") else reason
            if acc and acc.level != "ok":
                acc.detail = (acc.detail or detail)[:300]
                return acc
            return AccountStatus(platform=self.name, account_id=str(account_id or ""), emails=[email.lower()],
                                 status=state, label="处理异常", level="bad", detail=detail[:300], raw=s)
        if acc:
            return acc
        # 完成了但查不到详情：按会话结果给一个状态
        return AccountStatus(platform=self.name, account_id=str(account_id or ""), emails=[email.lower()],
                             status=state, label="已完成", level="ok", raw=s)

    def onboard(self, ctx, email, opts):
        proxy = (opts.get("proxy") or "").strip()
        remark = str(opts.get("remark") or self.conf.get("remark") or "").strip()
        choices = self._proxy_choices(ctx, proxy)
        session = None
        for n, (body, what) in enumerate(choices, 1):
            try:
                # 名称留空 = 平台用授权出来的邮箱当名称（和网页上不填一样）
                session = self.request("POST", "/onboard/sessions", json={"proxy": body, "name": "", "remark": remark}) or {}
                ctx.log(f"平台给了授权链接（{what}），在浏览器里授权…")
                break
            except TmdapiError as e:
                # remote_error：平台建会话时现测代理，连不上回的就是它（也可能是平台自己出错，分不出来）
                if e.code not in BAD_PROXY and e.code != "remote_error":
                    raise
                if n == len(choices):
                    hint = "；平台建会话时会现测代理，多半是这条代理它连不通" if e.code == "remote_error" else ""
                    raise PlatformError(f"{what} 平台不收：{e}{hint}") from None
                ctx.log(f"{what} 平台不收（{e}），换下一条")
        return self._finish(ctx, session, email, "上号")

    def relogin(self, ctx, acc):
        session = self.request("POST", f"/accounts/{quote(str(acc.account_id))}/relogin") or {}
        ctx.log("平台给了重新授权的链接，在浏览器里授权…")
        email = acc.emails[0] if acc.emails else (ctx.email or ctx.name)
        return self._finish(ctx, session, email, "重新授权")


def _ts(v) -> float:
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return 0


def _fmt(v) -> str:
    ts = _ts(v)
    return time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else str(v)


def _lifetime(minutes) -> str:
    try:
        m = int(minutes)
    except (TypeError, ValueError):
        return str(minutes)
    if m < 60:
        return f"{m} 分钟"
    if m < 1440:
        return f"{m // 60} 小时 {m % 60} 分"
    return f"{m // 1440} 天 {m % 1440 // 60} 小时"
