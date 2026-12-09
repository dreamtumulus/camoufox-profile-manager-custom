"""luban 号池后台（http://43.110.16.234:4600）。接口依据 2026-11-16 用户给的接口说明、「luban.har」和前端代码
（/assets/index-*.js 里的 DU / IU / Kj / BG 几个函数）。

- 两种鉴权，都是 Authorization: Bearer：
  - 上架 Key（lbp- 开头，secrets.ini 的 api_key）：只能加号，GET /api/authorize、POST /api/exchange、/api/groups、
    /api/proxies 能用，/api/credentials 回 403「a provision key can only add accounts」；不会过期。
  - 网页账号（username / password）：POST /api/auth/login {username,password} → {ok, token, role}，
    能查账号列表 GET /api/credentials（面板状态、上架前查重靠它）。没配就不显示状态、上架前也查不了重。
- 上架：GET /api/authorize → {url}（平台持有 PKCE verifier）→ 浏览器里授权出 code#state →
  POST /api/exchange {code, label, proxy, group_ids}。label 是平台上的账号名，填身份邮箱，面板才能对上；
  代理：proxy 填完整 URL = 用这个代理；proxy / proxy_id 都不传 = 平台自动分配「用得最少、测试能通」的代理。
  失败时返回纯文本（不是 JSON），比如 400「this login attempt expired or was not found; …」。
- 状态：照前端 BG() 判定（resume_at / ban_reason / disabled / rate_limited_secs），Usage credits、用量将满
  这些细分不做，算「运行正常」。
- 重新授权：前端有 POST /api/credentials/{id}/reauthorize {code}，这里还没接（一键上架不用）。
"""

import re
import time

import requests

from identity_store import mask_proxy

from .base import TIMEOUT, AccountStatus, Platform, PlatformError, local_accounts, remember_account

TOKEN_TTL = 12 * 3600   # 登录接口不返回有效期；先按 12 小时算，回 401 基类会自动重登


class Luban(Platform):
    TYPE = "luban"
    LABEL = "luban"

    def __init__(self, name, conf):
        conf = dict(conf)
        # 基类重登时检查 email / password，这个平台网页登录用的是用户名
        if conf.get("username") and not conf.get("email"):
            conf["email"] = conf["username"]
        super().__init__(name, conf)
        if not self.base_url:
            self.base_url = "http://43.110.16.234:4600"
        self.api_key = (conf.get("api_key") or "").strip()

    @property
    def web_login(self) -> bool:
        return bool(self.conf.get("username") and self.conf.get("password"))

    # ---------- 登录 / 响应 ----------

    def _login(self):
        try:
            resp = self.session.post(self.base_url + "/api/auth/login", timeout=TIMEOUT,
                                     json={"username": self.conf["username"], "password": self.conf["password"]})
        except requests.RequestException as e:
            raise PlatformError(f"连不上平台「{self.name}」：{type(e).__name__}") from e
        data = self._unwrap(resp)
        if not isinstance(data, dict) or not data.get("token"):
            raise PlatformError(f"平台「{self.name}」登录没有返回 token")
        return data["token"], TOKEN_TTL

    def _unwrap(self, resp):
        if resp.status_code >= 400:
            text = (resp.text or "").strip() or resp.reason
            raise PlatformError(f"{text[:300]}（HTTP {resp.status_code}）")
        try:
            return resp.json()
        except ValueError:
            raise PlatformError(f"平台返回的不是 JSON（HTTP {resp.status_code}）：{resp.text[:150]}") from None

    def _provision(self, method, path, **kw):
        """上架用的接口：有上架 Key 用 Key（不过期、不用登录），没有就用网页账号的 token"""
        if not self.api_key:
            if not self.web_login:
                raise PlatformError(f"平台「{self.name}」没配上架 Key 也没配网页账号（config/secrets.ini 的 [platform.{self.name}]）")
            return self.request(method, path, **kw)
        return self._unwrap(self._send(method, path, self.api_key, **kw))

    # ---------- 状态 ----------

    def list_accounts(self):
        if not self.web_login:
            return []   # 只有上架 Key 查不了账号列表
        mine = local_accounts(self.name)
        return [self._status(i, mine) for i in self.request("GET", "/api/credentials") or []]

    def find_account(self, email):
        if not self.web_login:
            if self.ctx:
                self.ctx.log(f"{self.label} 没配网页账号，查不了平台上有没有这个号，直接上架")
            return None
        email = email.strip().lower()
        for acc in self.list_accounts():
            if email in acc.emails:
                return acc
        return None

    def _status(self, i: dict, mine: dict) -> AccountStatus:
        emails = []
        # 上架时 label 填的是身份邮箱；平台上改过名的话靠上架时记下的 ID → 邮箱对上
        for v in (mine.get(str(i.get("id"))), i.get("label"), i.get("email")):
            v = (v or "").strip().lower()
            if v and "@" in v and v not in emails:
                emails.append(v)
        reason = (i.get("ban_reason") or "").strip()
        if i.get("resume_at") is not None and reason.startswith("[refresh-failed] "):
            status, label, level, detail = "refresh_failed", "刷新失败暂停", "warn", reason[17:]
        elif i.get("resume_at") is not None:
            status, label, level, detail = "rate_limited", "限流暂停", "warn", f"将于 {_fmt(i['resume_at'])} 自动恢复"
        elif re.match(r"^\[subscription-inactive \d{3}] organization does not allow OAuth authentication", reason):
            status, label, level, detail = "subscription_inactive", "订阅未生效", "bad", reason
        elif reason:
            if _banned(reason):
                status, label, level, detail = "banned", "已封禁", "bad", reason
            else:
                status, label, level, detail = "token_invalid", "token 失效", "bad", reason
        elif i.get("disabled"):
            status, label, level, detail = "disabled", "已停用", "off", ""
        elif (i.get("rate_limited_secs") or 0) > 0:
            mins = max(1, -(-int(i["rate_limited_secs"]) // 60))
            status, label, level, detail = "cooldown", "冷却中", "warn", f"约 {mins} 分钟后恢复调度"
        else:
            status, label, level, detail = "normal", "运行正常", "ok", ""
        extra = {}
        if i.get("tier"):
            extra["套餐"] = str(i["tier"])
        if i.get("org_name"):
            extra["组织"] = str(i["org_name"])
        if i.get("proxy"):
            extra["代理"] = mask_proxy(str(i["proxy"])) or ""
        if i.get("last_used"):
            extra["最后使用"] = _fmt(i["last_used"])
        return AccountStatus(
            platform=self.name, account_id=str(i.get("id", "")), emails=emails, status=status, label=label,
            level=level, detail=detail[:300], can_relogin=False, extra=extra, raw=i,
        )

    # ---------- 上架 ----------

    @staticmethod
    def _group_ids(opts):
        text = str(opts.get("group_ids") or "").replace("，", ",")
        try:
            return [int(g) for g in text.split(",") if g.strip()]
        except ValueError:
            raise PlatformError(f"luban 分组 ID 要填数字，逗号分隔（现在是「{text}」）") from None

    def onboard(self, ctx, email, opts):
        proxy = (opts.get("proxy") or "").strip()
        groups = self._group_ids(opts)
        d = self._provision("GET", "/api/authorize")
        auth_url = d.get("url") if isinstance(d, dict) else None
        if not auth_url:
            raise PlatformError("平台没有返回授权链接")
        where = f"代理 {mask_proxy(proxy)}" if proxy else "平台自动分配代理"
        ctx.log(f"平台给了授权链接（{where}、分组 {','.join(map(str, groups)) or '默认'}），在浏览器里授权…")
        code = self.authorize(ctx, auth_url)
        ctx.log("回填授权码到平台…")
        body = {"code": code, "label": email, "group_ids": groups}
        if proxy:
            body["proxy"] = proxy   # 不传 proxy / proxy_id = 平台自动分配
        r = self._provision("POST", "/api/exchange", json=body)
        cred = r.get("credential") if isinstance(r, dict) and isinstance(r.get("credential"), dict) else r
        account_id = cred.get("id") if isinstance(cred, dict) else None
        if account_id:
            remember_account(self.name, account_id, email)
        if isinstance(cred, dict) and account_id and ("disabled" in cred or "ban_reason" in cred):
            return self._status(cred, {str(account_id): email.lower()})
        if self.web_login:
            acc = self.find_account(email)
            if acc:
                return acc
        # 回填成功但看不到账号详情（只有上架 Key、或返回结构没见过）：按成功算
        return AccountStatus(platform=self.name, account_id=str(account_id or ""), emails=[email.lower()],
                             status="added", label="已添加", level="ok", raw=r if isinstance(r, dict) else None)

    def relogin(self, ctx, acc):
        raise PlatformError("luban 的重新授权还没接入")


def _banned(reason: str) -> bool:
    """照前端 Uh()：账号被封 / 停用算封禁；只是 token 撤销 / 过期算 token 失效"""
    t = reason.lower()
    if re.search(r"account_on_hold|account.{0,5}(?:suspend|disable|ban|terminat|deactivat)|violat|/restricted", t):
        return True
    return not (re.search(r"(?:token|grant).{0,15}(?:revoked|expired|invalid|not found)", t) or "invalid_grant" in t)


def _fmt(ts) -> str:
    try:
        return time.strftime("%m-%d %H:%M", time.localtime(float(ts)))
    except (TypeError, ValueError):
        return str(ts)
