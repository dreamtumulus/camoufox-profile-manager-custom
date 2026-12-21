"""Citywind 供应商后台（http://47.252.8.139:38080，Express 网关）。接口和字段说明见 docs/platforms/citywind.md（2026-10-30 抓包）。
同一套后台的别家继承这个类：CCMAX2（platforms/ccmax2.py，http://47.89.254.216:38080，10-30「ccmax2.har」对过，接口一致）。

- 登录：POST /api/auth/admin-login → accessToken（JWT，15 分钟），之后 Authorization: Bearer。过期回 401，基类自动重登。
- 状态：/admin/oauth-accounts 分页拉全（page_size 最大 100）。照搬前端：status（启用 / 已停用 / 异常）
  + health_status（Token 异常 / 授权已撤销 / 需身份验证…）+ stats.cooldown（冷却中），合成一个状态文字。
- 上架：oauth-accounts/auth-url（opts 里有 proxy = 身份代理：先导入平台出口代理，manual 绑定这一条；
  没有：平台从我们上传的出口代理里自动挑）→ 浏览器里授权出 code#state
  → oauth-accounts/exchange（账号名填身份邮箱，分组和策略模板用平台默认的）。
- 重新登录：oauth-accounts/{id}/reauthorize → 授权 → {id}/reauthorize/exchange。
"""

import base64
import json
import time
from datetime import datetime, timezone
from urllib.parse import unquote, urlsplit

from identity_store import mask_proxy

from .ccmax import _proxy_variants   # gw.arjfr.org 换 host 的规则和 ccmax 的 409 共用

from .base import AccountStatus, Platform, PlatformError, local_accounts, remember_account

API = "/api"
PAGE_SIZE = 100   # 最大 100，传更大会被打回默认的 20

# 照搬前端 dS / hS
STATUS = {"active": "启用", "disabled": "已停用", "error": "异常"}
HEALTH = {"token_error": "Token 异常", "revoked": "授权已撤销", "identity_verification_required": "需身份验证",
          "degraded": "降级", "recovering": "恢复中", "cooldown": "冷却中", "failed": "失败",
          "recovery_failed": "恢复失败", "unhealthy": "不健康"}
BAD_HEALTH = {"failed", "recovery_failed", "unhealthy", "token_error", "revoked", "identity_verification_required"}
WARN_HEALTH = {"degraded", "cooldown", "recovering"}
NAMED_BAD = {"token_error", "revoked", "identity_verification_required"}   # 这几种原因单独显示，其它坏状态统称「异常」
# 重新授权能救的：授权失效类。需身份验证要本人去 claude.ai 验证，重新授权解决不了
RELOGIN_HEALTH = {"token_error", "revoked", "failed", "recovery_failed", "unhealthy"}
PLANS = {"pro": "Pro", "max": "Max", "team": "Team", "enterprise": "Enterprise", "free": "Free"}


def _jwt_ttl(token: str) -> int:
    """JWT 里的 exp 换成剩余秒数；解不开按 15 分钟算"""
    try:
        p = token.split(".")[1]
        exp = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4))).get("exp")
        return max(60, int(exp - time.time()))
    except (IndexError, ValueError, TypeError):
        return 900


def _secs(n) -> str:
    n = int(n or 0)
    return f"{n // 60} 分 {n % 60} 秒" if n >= 60 else f"{n} 秒"


def _plan(info) -> str:
    """照搬前端 md()：套餐 + Team/Enterprise 的席位类型"""
    if not info or info.get("plan") in (None, "unknown"):
        return "套餐待识别"
    name = PLANS.get(info["plan"], "套餐待识别")
    if info["plan"] in ("team", "enterprise"):
        seat = {"premium": "Premium", "standard": "Standard"}.get(info.get("seat_tier"), "席位待识别")
        return f"{name} · {seat}"
    return name


class Citywind(Platform):
    TYPE = "citywind"
    LABEL = "Citywind"
    CC_TEMPLATE = False    # 上架回填时带不带「CC 伪装模板」（新版后台才有，见 platforms/ccgateways.py）
    POLICY_TEMPLATE = ""   # 上架用哪个策略模板（名字里含这几个字）；空 = 平台默认的（见 _defaults）
    DEFAULT_GROUP_ONLY = False   # True = 上架只放平台的默认组；False = 允许供应商选的分组全选（见 _defaults）

    def _login(self):
        try:
            resp = self.session.post(self.base_url + API + "/auth/admin-login", timeout=20, json={
                "identifier": self.conf["email"], "email": self.conf["email"], "password": self.conf["password"]})
        except Exception as e:
            raise PlatformError(f"连不上平台「{self.name}」：{type(e).__name__}") from e
        if resp.status_code in (400, 401):
            raise PlatformError(f"平台「{self.name}」登录失败：账号或密码错误（HTTP {resp.status_code}）")
        token = (self._unwrap(resp) or {}).get("accessToken")
        if not token:
            raise PlatformError(f"平台「{self.name}」登录没返回 accessToken")
        return token, _jwt_ttl(token)

    def _unwrap(self, resp):
        """响应没有外层包装；失败是 {"error": 原因, "message"/"detail": 说明}（照前端 p0）"""
        if resp.status_code == 204:
            return None
        try:
            j = resp.json()
        except ValueError:
            raise PlatformError(f"平台返回的不是 JSON（HTTP {resp.status_code}）：{resp.text[:150]}") from None
        if resp.status_code >= 400:
            j = j if isinstance(j, dict) else {}
            err = j.get("error") or resp.reason
            more = j.get("message") or j.get("detail")
            if more and not isinstance(more, str):
                more = json.dumps(more, ensure_ascii=False)[:200]
            raise PlatformError(f"{err}{('：' + more) if more and more != err else ''}（HTTP {resp.status_code}）")
        return j

    def api(self, method, path, **kw):
        return self.request(method, API + path, **kw)

    # ---------- 状态 ----------

    def _page(self, page, query=""):
        params = {"page_mode": 1, "page": page, "page_size": PAGE_SIZE, "status": "all", "recovery_window": "all",
                  "fable_recovery_window": "all", "sort": "name", "direction": "asc"}
        if query:
            params["query"] = query
        return self.api("GET", "/admin/oauth-accounts", params=params) or {}

    def _accounts(self, query=""):
        items, page = [], 1
        while True:
            d = self._page(page, query)
            items += d.get("accounts") or []
            if page >= ((d.get("pagination") or {}).get("total_pages") or 1):
                return items
            page += 1

    def list_accounts(self):
        local = local_accounts(self.name)
        return [self._status(i, local) for i in self._accounts()]

    def find_account(self, email):
        email = email.strip().lower()
        local = local_accounts(self.name)
        # 先按邮箱搜；账号名在平台上可能脱敏、搜不到，再拉全部用本地记录对
        for query in (email, ""):
            for i in self._accounts(query):
                acc = self._status(i, local)
                if email in acc.emails:
                    return acc
        return None

    def _status(self, i: dict, local: dict) -> AccountStatus:
        st, health = i.get("status") or "", i.get("health_status") or ""
        stats = i.get("stats") or {}
        if st == "disabled":
            label, level = "已停用", "off"
        elif health in NAMED_BAD:
            label, level = HEALTH[health], "bad"
        elif st == "error" or health in BAD_HEALTH:
            label, level = "异常", "bad"
        elif st == "active" and stats.get("cooldown"):
            label, level = "冷却中", "warn"
        elif health in WARN_HEALTH:
            label, level = HEALTH[health], "warn"
        elif st == "active":
            label, level = "启用", "ok" if health == "healthy" else "warn"
        else:
            label, level = STATUS.get(st, st or "未知"), "off"
        aid = str(i.get("id", ""))
        emails = []
        for v in (i.get("name"), i.get("email"), local.get(aid)):
            v = (v or "").strip().lower()
            if "@" in v and "*" not in v and v not in emails:
                emails.append(v)
        # 悬停详情照前端状态列：平台状态 · 健康 · 错误数 · 恢复进度 + 最后一次错误
        detail = " · ".join(x for x in (
            STATUS.get(st, st), HEALTH.get(health, health), stats.get("errors") and f"错误 {stats['errors']}",
            i.get("recovery_state") not in (None, "", "none", "idle") and f"恢复：{i['recovery_state']}"
            + (f" {i['recovery_attempts']}/{i['max_retries']}" if i.get("max_retries") else "")) if x)
        if i.get("last_error"):
            detail += f"（{str(i['last_error'])[:160]}）"
        extra = {"套餐": _plan(i.get("subscription_info"))}
        if stats.get("cooldown") and stats.get("cooldown_remaining_seconds"):
            extra["冷却剩余"] = _secs(stats["cooldown_remaining_seconds"])
        if stats.get("daily_cost") is not None:
            extra["今日消费"] = f"${float(stats['daily_cost'] or 0):,.2f}"
        if stats.get("rpm") is not None:
            extra["RPM / 并发"] = f"{stats.get('rpm', 0)} / {stats.get('concurrent', 0)}"
        if i.get("last_used_at"):
            extra["最后使用"] = str(i["last_used_at"])[5:16].replace("T", " ")
        # 金额：stats.daily_cost 是这个号今天的消费（美元）；顶层 total_cost 12-07 在 ccgateways 上实测一直是 0（没在记），大于 0 才显示
        money = []
        if stats.get("daily_cost") is not None:
            money.append(["今日消费", f"${float(stats['daily_cost'] or 0):,.2f}"])
        try:
            if float(i.get("total_cost") or 0) > 0:
                money.append(["累计消费", f"${float(i['total_cost']):,.2f}"])
        except (TypeError, ValueError):
            pass
        return AccountStatus(
            platform=self.name, account_id=aid, emails=emails, status=f"{st}/{health}".strip("/"), label=label,
            level=level, detail=detail, money=money,
            can_relogin=(i.get("auth_kind") in (None, "oauth") and i.get("can_manage") is not False
                         and (st == "error" or health in RELOGIN_HEALTH)),
            extra=extra, raw=i, usage=self._usage(stats),
        )

    @staticmethod
    def _usage(stats: dict):
        """平台记的这个号的用量窗口 → 面板「用量 5h·周」列、团队轮换要的样子（见 AccountStatus.usage）。
        2026-12-05 用户给的抓包 docs/supper.ccgateways.com详情.har：账号的 stats.claude_utilization 是 Claude 自己的用量接口
        原样（平台定时去取，时间在 claude_utilization_updated_at），列表和详情里都带。five_hour / seven_day 形如
        {"utilization": 2, "utilization_precise": 0.5, "resets_at": "2026-12-05T08:20:00.000Z", "status": "allowed"}，
        utilization 已经是百分数。两个数有时对不上（12-05 实测一个号 utilization 20、utilization_precise 0），取大的那个，
        宁可早踢。老版本后台（Citywind 等）没有这一项，返回 None"""
        cu = stats.get("claude_utilization")
        if not isinstance(cu, dict):
            return None

        def win(w):
            if not isinstance(w, dict):
                return None
            nums = [float(w[k]) for k in ("utilization", "utilization_precise") if isinstance(w.get(k), (int, float))]
            if not nums:
                return None
            try:
                reset = int(datetime.fromisoformat(str(w.get("resets_at")).replace("Z", "+00:00")).timestamp())
            except ValueError:
                reset = 0
            return {"pct": round(min(100.0, max(0.0, max(nums))), 1), "reset": reset}

        five, week = win(cu.get("five_hour")), win(cu.get("seven_day"))
        if not (five or week):
            return None
        # updated：平台上一次取到这份用量的时间（时间戳秒，没有是 0）。团队轮换拿它判断「用量多久没更新了」，太久就强制刷新
        try:
            updated = int(datetime.fromisoformat(str(stats.get("claude_utilization_updated_at")).replace("Z", "+00:00")).timestamp())
        except ValueError:
            updated = 0
        return {"five": five, "week": week, "scoped": [], "updated": updated}

    def refresh_usage(self, acc) -> dict:
        """让平台现在就去取一次这个号的用量（网页账号详情里的「刷新用量」），返回新的用量（同 AccountStatus.usage），取不到抛 PlatformError。
        2026-12-05 用户给的抓包 docs/supper.ccgateways.com刷新用量.har：POST /admin/oauth-accounts/<id>/refresh-usage，不带请求体，
        回 {"ok": true, "utilization": {…}}，utilization 和账号 stats.claude_utilization 是同一个样子。
        平台自己取用量有间隔，号快用满时数字会停在 95% 上下好几分钟（12-05 实测停过 8 分钟），所以团队轮换在用量久了没更新时调这个"""
        r = self.api("POST", f"/admin/oauth-accounts/{acc.account_id}/refresh-usage") or {}
        usage = self._usage({"claude_utilization": r.get("utilization"),
                             "claude_utilization_updated_at": datetime.now(timezone.utc).isoformat()}) if r.get("ok") else None
        if not usage:
            raise PlatformError(f"平台没刷新出用量：{str(r.get('error') or r.get('message') or r)[:120]}")
        return usage

    def _by_id(self, account_id):
        local = local_accounts(self.name)
        for i in self._accounts():
            if str(i.get("id")) == str(account_id):
                return self._status(i, local)
        return None

    # ---------- 上架 / 重新登录 ----------

    def _defaults(self):
        """上架要带的：(分组 [(id, 名)], 策略模板 id, 限额 {})
        - 分组：平台上所有允许供应商选的（vendor_assignable）。10-30 用户定的：ccmax2 抓包里手动上架「蒸馏1」「coding1」都勾了；
          Citywind 只有一个分组 citywind，不受影响
        - 策略模板：平台默认的（is_default）；类上写了 POLICY_TEMPLATE（或配置节里写了 policy_template）就用名字里含这几个字
          （或者 id 就是它）的那个，找不到再用默认的（12-05 D5：网页上架选的是「0 通用速刷模板」，不是默认的慢速）
        - 限额：供应商看得到策略时（ccmax2），前端把默认模板 policy 里的 max_rpm / max_tpm / max_concurrent / max_sessions
          预填进去一起发，照抄；看不到策略（Citywind）模板里没有 policy，就不带"""
        items = (self.api("GET", "/admin/account-policy-templates") or {}).get("items") or []
        want = str(self.conf.get("policy_template") or self.POLICY_TEMPLATE or "").strip()
        tpl = (next((t for t in items if want and (want == str(t.get("id")) or want in str(t.get("name") or ""))), None)
               or next((t for t in items if t.get("is_default")), None) or {})
        self._tpl_name = str(tpl.get("name") or "")
        usable = [g for g in (self.api("GET", "/admin/groups") or {}).get("items") or [] if g.get("vendor_assignable")]
        if self.DEFAULT_GROUP_ONLY:
            # 只放平台的默认组（is_default；没标默认的就找名字叫 default 的）。ccgateways 12-05 用户定：
            # 「不要选择 no-fable-5-2 这个分组 默认组就可以」——那个组是放用不了 fable 模型、不绑定 key 的号的
            usable = ([g for g in usable if g.get("is_default")]
                      or [g for g in usable if str(g.get("name") or "").strip().lower() == "default"])
        groups = [(g["id"], g.get("name") or g["id"]) for g in usable]
        if not groups:
            raise PlatformError("平台上没有可选的分组，没法上架" + ("（找不到默认组）" if self.DEFAULT_GROUP_ONLY else ""))
        policy = tpl.get("policy") or {}
        limits = {k: policy[k] for k in ("max_rpm", "max_tpm", "max_concurrent", "max_sessions") if policy.get(k) is not None}
        return groups, tpl.get("id"), limits

    def _cc_template(self):
        """上架回填要带的「CC 伪装模板」(id, 名字)：平台标了默认的那个，没有标默认的就用第一个
        （12-05 ccgateways 抓包：只有一个模板、没标默认，网页上架带的就是它）。平台没有这个接口、列表是空的返回 (None, "")"""
        try:
            items = (self.api("GET", "/admin/cc-disguise-templates") or {}).get("items") or []
        except PlatformError:
            return None, ""
        pick = next((t for t in items if t.get("is_default")), items[0] if items else None) or {}
        return pick.get("id"), pick.get("name") or ""

    # ---------- 出口代理 ----------

    def _proxy_id(self, url):
        """刚导入的代理的 id：import 接口只回计数不回 id（11-17 查过前端，也没有别的返回 id 的添加接口，
        前端导入完也是重新拉列表），只能按地址查。照网页「选中代理授权」拉可绑定列表，q 按主机过滤，
        再比对协议、主机、端口、用户名"""
        parts = urlsplit(url)
        want = ((parts.scheme or "http").lower(), (parts.hostname or "").lower(), parts.port, unquote(parts.username or ""))
        d = self.api("GET", "/admin/outbound-proxies", params={
            "limit": 1000, "available_for_binding": 1, "inference_backend": "native", "q": parts.hostname}) or {}
        for p in d.get("proxies") or []:
            got = ((p.get("scheme") or "").lower(), (p.get("host") or "").lower(), p.get("port"), p.get("username") or "")
            if got == want:
                return p.get("id")
        return None

    def _bindable_proxies(self):
        """平台上现在能绑给新号的出口代理有几条；接口问不到返回 None（不拦上架）"""
        try:
            d = self.api("GET", "/admin/outbound-proxies", params={
                "limit": 1000, "available_for_binding": 1, "inference_backend": "native"}) or {}
        except PlatformError:
            return None
        return len(d.get("proxies") or [])

    def _outbound_proxy(self, ctx, proxy_url):
        """上架用的出口代理参数 + 日志说明。
        给了代理（身份代理）：事先不查列表，直接 POST /admin/outbound-proxies/import {"text": 完整 URL}
        （11-16 抓包；不带 http:// 会被拒），导入成功再按地址取 id（接口不回 id），
        auth-url / exchange 发 outbound_proxy_mode=manual + outbound_proxy_id。
        导入没成（平台上已经有这个代理、测试不通等，11-17 用户要求「代理存在了就走切换」）：和 ccmax 的 409 一样，
        gw.arjfr.org:8001-8100 依次把 host 换成 ALT_HOSTS（端口、账号不变）再导入，全不行就失败。
        没给代理：原来的 auto，平台自己挑。"""
        if not proxy_url:
            # 平台说上架必须有出口代理的（ccgateways 的 onboarding-config：outbound_proxy_required），先看一眼平台上
            # 还有没有能绑的：一条都没有时 auto 也挑不出来，报错里看不出原因
            free = self._bindable_proxies()
            if free == 0:
                raise PlatformError(f"{self.label}上没有可绑定的出口代理了（流程也没交成员代理）：先到平台的「出口代理」里加代理")
            return ({"outbound_proxy_mode": "auto", "outbound_proxy_id": None},
                    "出口代理由平台自动挑" + (f"，平台上可绑定的有 {free} 条" if free else ""))
        variants = _proxy_variants(proxy_url)
        problems = []
        for url in variants:
            shown, host = mask_proxy(url), urlsplit(url).hostname
            ctx.log(f"把代理 {shown} 添加到平台出口代理（平台会测一下通不通）…")
            r = self.api("POST", "/admin/outbound-proxies/import", json={"text": url}) or {}
            errs = "；".join(str(e.get("error") or e) for e in r.get("errors") or [] if isinstance(e, dict))
            if r.get("imported"):
                pid = self._proxy_id(url)
                if pid:
                    return {"outbound_proxy_mode": "manual", "outbound_proxy_id": pid}, f"出口代理用 {shown}"
                problems.append(f"{host} 添加成功但可绑定代理里找不到")
            else:   # 已存在（或被跳过）、测试不通：都换下一个地址
                problems.append(f"{host} 没加上" + (f"（{errs[:120]}）" if errs else "（可能已存在）"))
            ctx.log(f"{shown} {problems[-1].split(' ', 1)[1]}" + ("，换下一个地址" if url != variants[-1] else ""))
        raise PlatformError(f"身份代理在平台上没有可用的出口代理：{'；'.join(problems)}")

    def onboard(self, ctx, email, opts):
        groups, tpl_id, limits = self._defaults()
        group_ids = [g for g, _ in groups]
        proxy, where = self._outbound_proxy(ctx, (opts.get("proxy") or "").strip())
        template = {}
        if self.CC_TEMPLATE:
            tpl_cc, tpl_name = self._cc_template()
            if tpl_cc:
                template = {"cc_template_id": tpl_cc}
                ctx.log(f"CC 伪装模板用 {tpl_name or tpl_cc}")
        d = self.api("POST", "/admin/oauth-accounts/auth-url", json={
            **proxy, "provider": "anthropic", "oauth_flow": "login", "name": email, "inference_backend": "native",
            "overwrite_existing": False})
        ctx.log(f"平台给了授权链接（{where}），在浏览器里授权…")
        code = self.authorize(ctx, d["url"])
        ctx.log(f"回填授权码到平台（分组：{'、'.join(n for _, n in groups)}"
                + (f"；策略模板：{self._tpl_name}" if getattr(self, "_tpl_name", "") else "") + "）…")
        r = self.api("POST", "/admin/oauth-accounts/exchange", json={
            "code": code, "pending_state": d.get("state") or code.split("#", 1)[-1], "name": email,
            "inference_backend": "native", **template, **proxy, **limits, "group_ids": group_ids,
            "policy_template_id": tpl_id}) or {}
        aid = r.get("id")
        if aid:
            remember_account(self.name, aid, email)
        if r.get("overwritten") or r.get("restored_from_archive"):
            ctx.log("平台上原来有这个号，这次" + ("从归档里恢复了" if r.get("restored_from_archive") else "覆盖了原来的授权"))
        acc = self._by_id(aid) if aid else None
        if acc:
            return acc
        return AccountStatus(platform=self.name, account_id=str(aid or "?"), emails=[email.lower()], status="",
                             label="已添加", level="ok")

    def relogin(self, ctx, acc):
        d = self.api("POST", f"/admin/oauth-accounts/{acc.account_id}/reauthorize", json={"oauth_flow": "login"})
        ctx.log("平台给了重新授权的链接，在浏览器里授权（必须是原账号）…")
        code = self.authorize(ctx, d["url"])
        ctx.log("回填授权码到平台…")
        self.api("POST", f"/admin/oauth-accounts/{acc.account_id}/reauthorize/exchange", json={"code": code})
        return self._by_id(acc.account_id) or acc
