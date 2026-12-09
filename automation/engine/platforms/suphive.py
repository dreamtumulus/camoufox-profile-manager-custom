"""suphive.dev 供应商后台。接口依据 2026-11-13「suphive登录上架.har」、前端代码（/assets/Session-*.js 等）和
2026-11-30 的两份抓包（一份拒码、一份真号上架成功），整理在 docs/platforms/suphive.md。

- 登录：POST /api/v1/auth/login {email,password} → {token, expires_at, user}，token 放 Authorization: Bearer，有效期 12 小时；
  出错统一是 {title, status, detail}。
- 状态：GET /api/v1/accounts 返回数组（不分页），每个号的 label 是健康状态：
  healthy 正常 / idle 闲置 / rate_limited 限流中 / needs_reauth 需重新授权 / error 异常 / disabled 已停用 /
  removed 已移除 / unknown 未检测。
- 上架是一个 onboarding 会话（状态机），每一步平台返回 step，我们按 step 填：
  POST /onboarding {connection_id, kind: claude.subscription, method: oauth_paste_code}
  → form（11-30 起是一张表单：http_proxy、name、rpm_limit、rps_limit、available_from、available_until，值都是字符串；
    11-13 是分两步交、还有 max_concurrent 和一步 confirm。这里按平台给的字段填，两种都能走）
  → open_link_paste_code(auth_url；交 code#state) → confirm（带 refresh 按钮 = 平台在后台部署，实测 38 秒）
  → done（status=completed，会话顶层的 account_id 就是新账号）/ failed。
  步骤里有 refresh 按钮时前端每 5 秒提交 {action: refresh} 轮询；我们不轮询（11-30 用户要求）：
  交完 code 平台回了部署中的等待页就算上架完成，部署在平台后台跑，结果出现在账号列表里。
  提交 code 后还是 open_link_paste_code（auth_url 不变、字段里多一个 problem）= 平台拒绝了这个 code（message 里有原因）。
- 账号详情里这个号的 claude.ai 邮箱在 upstream.login_email；它和 upstream.proxy / rpm_limit / rps_limit 在接入完成后
  十几秒才填上，刚完成时查不到。
- 重新授权：前端的「重新接入账号」就是新开一个 onboarding，没有针对已有账号的接口，所以这里不做重新登录。
"""

import re
import time
from datetime import datetime

from identity_store import mask_proxy

from .base import AccountStatus, Platform, PlatformError, local_accounts, remember_account

KIND = "claude.subscription"
METHOD = "oauth_paste_code"
BUTTONS = {"action", "back", "regenerate", "refresh", "cta", "problem"}   # 前端当按钮的字段，不当输入框
MAX_STEPS = 12            # 正常 1 步表单就到授权链接，防止平台返回意外的步骤时死循环

HEALTH = {   # label → (界面文字, 颜色)，文字照前端中文
    "healthy": ("正常", "ok"),
    "idle": ("闲置", "ok"),
    "rate_limited": ("限流中", "warn"),
    "needs_reauth": ("需重新授权", "bad"),
    "error": ("异常", "bad"),
    "disabled": ("已停用", "off"),
    "removed": ("已移除", "off"),
    "unknown": ("未检测", "warn"),
}
WINDOW_NAMES = {"5h": "5 小时", "7d": "7 天"}


class Suphive(Platform):
    TYPE = "suphive"
    LABEL = "suphive"

    def __init__(self, name, conf):
        super().__init__(name, conf)
        if not self.base_url:
            self.base_url = "https://suphive.dev"

    # ---------- 登录 / 响应 ----------

    def _login(self):
        try:
            resp = self.session.post(self.base_url + "/api/v1/auth/login", timeout=20,
                                     json={"email": self.conf["email"], "password": self.conf["password"]})
        except Exception as e:
            raise PlatformError(f"连不上平台「{self.name}」：{type(e).__name__}") from e
        if resp.status_code == 401:
            raise PlatformError(f"平台「{self.name}」登录失败：邮箱或密码错误")
        data = self._unwrap(resp)
        if not isinstance(data, dict) or not data.get("token"):
            raise PlatformError(f"平台「{self.name}」登录没有返回 token")
        exp = _ts(data.get("expires_at"))
        return data["token"], int(exp - time.time()) if exp else 12 * 3600

    def _unwrap(self, resp):
        try:
            j = resp.json()
        except ValueError:
            raise PlatformError(f"平台返回的不是 JSON（HTTP {resp.status_code}）：{resp.text[:150]}") from None
        if resp.status_code >= 400:
            msg = (j.get("detail") or j.get("title") or j.get("message")) if isinstance(j, dict) else None
            raise PlatformError(f"{msg or resp.reason}（HTTP {resp.status_code}）")
        return j

    # ---------- 状态 ----------

    def list_accounts(self):
        mine = local_accounts(self.name)
        return [self._status(i, mine) for i in self.request("GET", "/api/v1/accounts") or []]

    def find_account(self, email):
        email = email.strip().lower()
        for acc in self.list_accounts():
            if email in acc.emails:
                return acc
        return None

    def _account(self, account_id):
        return self._status(self.request("GET", f"/api/v1/accounts/{account_id}"), local_accounts(self.name))

    def _status(self, i: dict, mine: dict) -> AccountStatus:
        up = i.get("upstream") or {}
        health = i.get("label") or "unknown"
        label, level = HEALTH.get(health, (health, "warn"))
        emails = []
        # upstream.login_email 是平台从授权结果里取的 claude.ai 邮箱（接入完成后十几秒才有）；
        # 没有时靠上架时记下的 ID → 邮箱，或者账号名（上架时填的是身份邮箱）对上
        for v in (mine.get(str(i.get("id"))), up.get("login_email"), i.get("name"), i.get("email"), up.get("name"),
                  up.get("email")):
            v = (v or "").strip().lower()
            if v and "@" in v and v not in emails:
                emails.append(v)
        extra = {}
        for w in up.get("windows") or []:
            kind = w.get("kind") or ""
            u = min(100.0, float(w.get("utilization") or 0) * 100)
            # 同一种窗口可能有两条：全部模型（model_pattern = "*"）和单算某类模型的（"*fable*"）。名字里带上模型，
            # 不然后一条会把前一条盖掉（12-01 之前就是这样，带 Fable 窗口的号悬停里的「7 天用量」其实是 Fable 的）
            extra[WINDOW_NAMES.get(kind, kind or "窗口") + _model_name(w.get("model_pattern")) + "用量"] = f"{u:.1f}%"
        if up.get("tier"):
            extra["套餐"] = str(up["tier"])
        pts = i.get("points_24h")
        if isinstance(pts, dict) and pts.get("display") is not None:
            extra["24h 积分"] = pts["display"]
        if i.get("last_active_at"):
            extra["最后使用"] = str(i["last_active_at"])[5:16].replace("T", " ")
        if up.get("max_concurrent"):
            extra["并发上限"] = str(up["max_concurrent"])
        if up.get("rpm_limit"):
            extra["RPM 限制"] = str(up["rpm_limit"])
        if up.get("rps_limit"):
            extra["RPS 限制"] = str(up["rps_limit"])
        detail = (up.get("last_error") or up.get("error") or i.get("error") or "")
        detail = detail if isinstance(detail, str) else str(detail)
        return AccountStatus(
            platform=self.name, account_id=str(i.get("id", "")), emails=emails, status=health, label=label,
            level=level, detail=detail.strip()[:300] or ("暂无错误详情" if level == "bad" else ""),
            archived=health == "removed", can_relogin=False, extra=extra, raw=i, usage=self._usage(up),
            money=self._money(i),
        )

    @staticmethod
    def _money(i: dict) -> list:
        """金额：points_24h / points_7d 是这个号近 24 小时、近 7 天挣的积分（{minor, currency: "PTS", display}，
        minor 是 display × 10⁶）。显示保留两位小数"""
        out = []
        for key, name in (("points_24h", "24h 积分"), ("points_7d", "7 天积分")):
            pts = i.get(key)
            if not isinstance(pts, dict) or pts.get("display") is None:
                continue
            try:
                out.append([name, f"{float(pts['display']):,.2f}"])
            except (TypeError, ValueError):
                out.append([name, str(pts["display"])])
        return out

    @staticmethod
    def _usage(up: dict):
        """平台记的这个号的用量窗口 → 面板「用量 5h·周」列要的样子（见 AccountStatus.usage）。2026-12-01 用户要求
        suphive 的 5h / 7d 也拉来显示。upstream.windows 里每条形如（当天实测）：
        {"kind": "5h", "window_seconds": 18000, "stat_type": "requests", "model_pattern": "*", "utilization": 0.99,
         "start": ISO, "end": ISO, "request_count": 1421, …}
        utilization 是小数（0.99 = 已用 99%），end 是这个窗口的结束时间 = 重置时间。model_pattern 是 "*" 的算总的，
        别的（"*fable*"）是单算某类模型的周额度。刚接入、还没跑过请求的号 windows 是空的"""
        five = week = None
        scoped = []
        for w in up.get("windows") or []:
            if not isinstance(w, dict) or w.get("utilization") is None:
                continue
            win = {"pct": round(min(100.0, max(0.0, float(w["utilization"]) * 100)), 1), "reset": _ts(w.get("end")) or 0}
            kind, model = w.get("kind") or "", _model_name(w.get("model_pattern")).strip()
            if not model and kind == "5h":
                five = win
            elif not model and kind == "7d":
                week = win
            else:
                scoped.append({"name": model or WINDOW_NAMES.get(kind, kind), **win})
        return {"five": five, "week": week, "scoped": scoped} if five or week else None

    # ---------- 上架 ----------

    def pools(self) -> list:
        """能上架的池子（平台叫接入通道 connection）：[(id, 名字)]，只列支持「Claude 订阅 + 粘贴授权码」的。
        12-06 平台上有 1「自营 · Coding（不含 Fable）」、2「自营 · Coding Fable 专线」、4「自营 · Coding 2（不含 Fable）」"""
        return [(c["id"], str(c.get("name") or c["id"])) for c in self.request("GET", "/api/v1/connections") or []
                if any(k.get("kind") == KIND and METHOD in (k.get("methods") or []) for k in c.get("kinds") or [])]

    def _connection(self, pick=""):
        """上架到哪个池子，返回 (id, 名字)。pick = 这次上架时选的（弹框里的「suphive 上架到哪个池子」，12-06 用户：「每次上架时选」）；
        没选就用 secrets.ini 的 connection_id；再没有取平台上第一个。指定的那个不在就报错，不悄悄换成别的"""
        want = str(pick or "").strip() or str(self.conf.get("connection_id") or "").strip()
        pools = self.pools()
        for cid, name in pools:
            if not want or str(cid) == want:
                return cid, name
        have = "、".join(f"{cid}（{name}）" for cid, name in pools) or "一个也没有"
        raise PlatformError("平台上没有支持 Claude 订阅授权码接入的池子" + (f"（指定的是 {want}；现在有：{have}）" if want else ""))

    def _connection_id(self, pick=""):
        return self._connection(pick)[0]

    @staticmethod
    def _http_proxy(proxy):
        """平台只认 HTTP 代理；不带协议的（user:pass@host:port）补上 http://"""
        proxy = (proxy or "").strip()
        if not proxy:
            return ""
        scheme = proxy.split("://", 1)[0].lower() if "://" in proxy else ""
        if scheme.startswith("socks"):
            raise PlatformError(f"suphive 只支持 HTTP 代理，身份代理是 {scheme}")
        return proxy if scheme else "http://" + proxy

    def _submit(self, sid, data):
        return self.request("POST", f"/api/v1/onboarding/{sid}/submit", json={"input": data})

    def onboard(self, ctx, email, opts):
        proxy = self._http_proxy(opts.get("proxy"))
        if not proxy:
            raise PlatformError("suphive 必须用身份代理，但这个身份没配代理")   # 11-13 用户要求：不允许不填代理
        # 表单字段 → 要填的值，都是字符串；0 / 空 = 不限制。没列在这里的输入框（可用时段等）交空字符串
        values = {"http_proxy": proxy, "name": email}
        for k in ("rpm_limit", "rps_limit", "max_concurrent"):   # max_concurrent 11-30 起表单里没有了，平台再要时才会交
            v = str(opts.get(k) or "").strip()
            values[k] = "" if v == "0" else v
        pool_id, pool_name = self._connection(opts.get("connection_id"))
        s = self.request("POST", "/api/v1/onboarding",
                         json={"connection_id": pool_id, "kind": KIND, "method": METHOD})
        sid = s["id"]
        ctx.log(f"建好接入会话 {sid}（池子 {pool_id}「{pool_name}」、代理 {mask_proxy(proxy)}、RPM {values['rpm_limit'] or '不限'}、"
                f"RPS {values['rps_limit'] or '不限'}）")
        submitted_code = None   # 交过 code 的那个授权链接
        last_form = None        # 上一次交的表单有哪些字段：交完还是同一张 = 平台没收
        for _ in range(MAX_STEPS):
            if s.get("status") == "expired":
                raise PlatformError("接入会话已过期，重新上架")
            step = s.get("step") or {}
            kind = step.get("type")
            names = {f.get("name") for f in step.get("fields") or []}
            if kind == "done":
                break
            if kind == "failed":
                raise PlatformError(f"平台接入失败：{(step.get('message') or '').strip() or '没有原因'}")
            if kind == "open_link_paste_code":
                if submitted_code == step.get("auth_url") or (submitted_code and "problem" in names):
                    raise PlatformError(f"平台没收这个授权码：{(step.get('message') or '').strip()[:300]}")
                ctx.log("平台给了授权链接，在浏览器里授权…")
                code = self.authorize(ctx, step["auth_url"])
                ctx.log("回填授权码到平台…")
                submitted_code = step["auth_url"]
                s = self._submit(sid, {"code": code})
                continue
            if "refresh" in names:
                # 部署中的等待页（type 是 confirm，要排在下面的 confirm 前面）= 平台收下了 code，在后台部署。
                # 11-30 用户要求：到这里就算完成，不刷新等结果。平台自己也写着「无需等待，部署结果会出现在我的账号」。
                # 这时还没有账号 ID，面板之后靠 upstream.login_email / 账号名（都是身份邮箱）对上这个号
                ctx.log("平台收下了授权码，在后台部署，不等结果")
                return AccountStatus(platform=self.name, account_id=f"会话 {sid[:8]}", emails=[email.lower()],
                                     status="deploying", label="已提交，平台后台部署中", level="ok", raw=s)
            if kind == "form":
                inputs = sorted(n for n in names if n and n not in BUTTONS)
                if inputs == last_form:
                    raise PlatformError(f"平台没收接入表单：{(step.get('message') or '').strip()[:300] or '没有原因'}")
                last_form = inputs
                s = self._submit(sid, {n: values.get(n, "") for n in inputs})
            elif kind == "confirm":
                s = self._submit(sid, {})
            else:
                raise PlatformError(f"平台给了没见过的接入步骤 {kind}（字段 {','.join(sorted(n for n in names if n))}）："
                                    f"{(step.get('message') or '')[:200]}")
        else:
            raise PlatformError(f"接入步骤超过 {MAX_STEPS} 步还没完成，停下")
        account_id = s.get("account_id")
        if not account_id:
            acc = self.find_account(email)
            if not acc:
                raise PlatformError("平台说接入完成，但没返回账号 ID，账号列表里也找不到这个邮箱")
            return acc
        remember_account(self.name, account_id, email)
        try:
            return self._account(account_id)
        except PlatformError:
            acc = self.find_account(email)
            if acc:
                return acc
            raise

    def relogin(self, ctx, acc):
        raise PlatformError("suphive 没有给已有账号重新授权的接口（前端的「重新接入」是新开一次接入），暂不支持重新登录")


def _model_name(pattern) -> str:
    """窗口的 model_pattern → 显示用的模型名（前面带一个空格）：「*」「空」= 全部模型，返回 ''；「*fable*」→「 Fable」"""
    name = str(pattern or "").strip("* ")
    return f" {name.capitalize()}" if name else ""


def _ts(v):
    """平台时间（ISO，小数秒可能有 9 位）转时间戳"""
    if not v:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = re.sub(r"(\.\d{6})\d+", r"\1", str(v)).replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return None
