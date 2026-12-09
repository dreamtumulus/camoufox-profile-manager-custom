"""ccmax.club 供应商控制台。接口和字段说明见 docs/platforms/ccmax.md（2026-10-28 抓包）。

- 状态：provider/page 分 lifecycle=active / archived 两次拉全（异常号平台会自动归档，只拉 active 看不到）；
  状态判定照搬前端：error 异常 / disabled 已停用 / pending 待登录 / 可调度 正常 / 否则 暂停调度；
  另外已归档又不是异常的显示「已归档」，这样个数和平台统计（可用 / 异常）对得上。
- 上架：oa-auth1/start（opts 里有 proxy 就用 manual 指定代理，否则平台按地区自动分配）→ 浏览器里授权出 code#state → oa-auth1/complete。
- 重新登录：{id}/oa-auth1/relogin/start → 授权 → {id}/oa-auth1/relogin/complete，必须用原账号授权。
"""

import time
from datetime import datetime
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from identity_store import mask_proxy

from .base import AccountStatus, Platform, PlatformError

PAGE_SIZE = 200   # 前端最大也就用 200
# gw.arjfr.org 端口 8001-8100 的代理，上架回 409 时 host 依次换成这些（11-16 用户给的，同一个代理的其它入口）
ALT_HOST = "gw.arjfr.org"
ALT_PORTS = range(8001, 8101)
ALT_HOSTS = ("79.127.200.9", "79.127.200.10", "79.127.200.15", "disp.oxylabs.io", "isp.oxylabs.io")


def _proxy_variants(url: str) -> list:
    """原地址排第一；是 gw.arjfr.org:8001-8100 的，后面跟上把 host 换成 ALT_HOSTS 的各个地址"""
    if not url:
        return [url]
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        port = None
    if (parts.hostname or "").lower() != ALT_HOST or port not in ALT_PORTS:
        return [url]
    auth, _, _ = parts.netloc.rpartition("@")
    return [url] + [parts._replace(netloc=f"{auth}@{h}:{port}" if auth else f"{h}:{port}").geturl() for h in ALT_HOSTS]
WINDOW_NAMES = {"5h": "5 小时", "7d": "7 天", "7d_fable": "7 天 Fable"}


class Ccmax(Platform):
    TYPE = "ccmax"
    LABEL = "ccmax"

    def _login(self):
        try:
            resp = self.session.post(self.base_url + "/api/v1/auth/login", timeout=20,
                                     json={"email": self.conf["email"], "password": self.conf["password"]})
        except Exception as e:
            raise PlatformError(f"连不上平台「{self.name}」：{type(e).__name__}") from e
        if resp.status_code == 401:
            raise PlatformError(f"平台「{self.name}」登录失败：邮箱或密码错误")
        data = self._unwrap(resp)
        return data["access_token"], int(data.get("expires_in") or 0)

    def _unwrap(self, resp):
        try:
            j = resp.json()
        except ValueError:
            raise PlatformError(f"平台返回的不是 JSON（HTTP {resp.status_code}）：{resp.text[:150]}") from None
        if resp.status_code >= 400 or not isinstance(j, dict) or j.get("code") != 0:
            msg = j.get("message") if isinstance(j, dict) else None
            raise PlatformError(f"{msg or resp.reason}（HTTP {resp.status_code}）")
        return j.get("data")

    # ---------- 状态 ----------

    def _page(self, **params):
        return self.request("GET", "/api/v1/provider/page", params={**params, "include_environment": "false"}) or {}

    def list_accounts(self):
        out = []
        for lifecycle in ("active", "archived"):
            page = 1
            while True:
                d = self._page(lifecycle=lifecycle, page=page, page_size=PAGE_SIZE)
                out += [self._status(i, lifecycle == "archived") for i in d.get("items") or []]
                if page >= (d.get("pages") or 1):
                    break
                page += 1
        return out

    def find_account(self, email):
        email = email.strip().lower()
        for lifecycle in ("active", "archived"):
            for i in self._page(lifecycle=lifecycle, search=email, page=1, page_size=50).get("items") or []:
                acc = self._status(i, lifecycle == "archived")
                if email in acc.emails:
                    return acc
        return None

    def _status(self, i: dict, archived: bool) -> AccountStatus:
        st = i.get("status") or ""
        if st == "error":
            label, level = "异常", "bad"
        elif st == "disabled":
            label, level = "已停用", "off"
        elif st == "pending":
            label, level = "待登录", "warn"
        elif i.get("schedulable"):
            label, level = "正常", "ok"
        else:
            label, level = "暂停调度", "warn"
        # 已归档的号平台不算可用（stats-summary 的 available_accounts 不含它，哪怕 status 还是 active），
        # 不是异常的就显示「已归档」；异常的照旧算异常（平台的 error_accounts 含已归档的）
        if archived and st != "error":
            label, level = "已归档", "off"
        emails = []
        for v in (i.get("name"), i.get("driver_user_email")):
            v = (v or "").strip().lower()
            if v and v not in emails:
                emails.append(v)
        extra = {}
        windows = i.get("quota_windows") or [w for w in (i.get("five_hour"), i.get("seven_day")) if w]
        for w in windows:
            u = min(100.0, (w.get("utilization") or 0) * 100)
            extra[(w.get("display_name") or WINDOW_NAMES.get(w.get("window_type"), w.get("window_type") or "窗口")) + "用量"] = \
                f"{u:.1f}%"
        cooldown = _ts(i.get("cooldown_until"))
        if cooldown and cooldown > time.time():
            extra["冷却到"] = time.strftime("%m-%d %H:%M", time.localtime(cooldown))
        if i.get("unstable"):
            extra["不稳定"] = "近 30 分钟有会话因它失败过多被迁走"
        if i.get("today_total_requests") is not None:
            extra["今日请求"] = f"{i.get('today_success_requests', 0)}/{i['today_total_requests']}"
        if i.get("last_used_at"):
            extra["最后使用"] = str(i["last_used_at"])[5:16].replace("T", " ")
        if i.get("proxy_region_name"):
            extra["代理地区"] = i["proxy_region_name"]
        return AccountStatus(
            platform=self.name, account_id=str(i.get("id", "")), emails=emails, status=st, label=label, level=level,
            detail=(i.get("error_message") or "暂无错误详情") if st == "error" else (i.get("error_message") or ""),
            archived=archived,
            # 异常、待登录才需要重新登录；已停用是手动停的、暂停调度多是冷却/额度，重新授权解决不了
            can_relogin=st == "error" or (st == "pending" and not archived),
            extra=extra, raw=i, usage=self._usage(i), money=self._money(i),
        )

    @staticmethod
    def _money(i: dict) -> list:
        """金额：today_cost / total_cost 是这个号今天、累计的消费（美元）"""
        out = []
        for key, name in (("today_cost", "今日消费"), ("total_cost", "累计消费")):
            try:
                if i.get(key) is not None:
                    out.append([name, f"${float(i[key]):,.2f}"])
            except (TypeError, ValueError):
                pass
        return out

    @staticmethod
    def _usage(i: dict):
        """平台记的这个号的用量窗口 → 面板「用量 5h·周」列要的样子（见 AccountStatus.usage）。
        five_hour / seven_day / quota_windows 里每个窗口形如
        {"window_type": "5h", "utilization": 0.78, "status": "allowed", "reset_at": 1796073000, "remaining_seconds": 15779}
        （utilization 是小数，0.78 = 已用 78%；reset_at 是时间戳秒）。2026-12-01 时 S1 上 115 个号都带这三样"""
        def win(w):
            if not isinstance(w, dict) or w.get("utilization") is None:
                return None
            return {"pct": round(min(100.0, max(0.0, float(w["utilization"]) * 100)), 1), "reset": _ts(w.get("reset_at")) or 0}

        by = {w.get("window_type") or w.get("window"): w for w in i.get("quota_windows") or [] if isinstance(w, dict)}
        five, week = win(i.get("five_hour") or by.get("5h")), win(i.get("seven_day") or by.get("7d"))
        scoped = [{"name": w.get("display_name") or WINDOW_NAMES.get(kind, kind).replace("7 天", "").strip() or kind, **win(w)}
                  for kind, w in by.items() if kind not in ("5h", "7d") and win(w)]
        return {"five": five, "week": week, "scoped": scoped} if five or week else None

    # ---------- 上架 / 重新登录 ----------

    @staticmethod
    def _groups(opts):
        groups = [g.strip() for g in str(opts.get("groups") or "").replace("，", ",").split(",") if g.strip()]
        if not groups:
            raise PlatformError("至少要一个分组")
        return groups

    @staticmethod
    def _callback_url(auth_url, code_state):
        """nerita 要完整 OAuth callback URL；现有授权器返回 code#state。"""
        code, sep, state = (code_state or "").partition("#")
        if not code:
            raise PlatformError("授权成功但没有拿到 code")
        q = parse_qs(urlsplit(auth_url).query)
        redirect = (q.get("redirect_uri") or ["https://platform.claude.com/oauth/code/callback"])[0]
        u = urlsplit(redirect)
        params = [("code", code)]
        if sep and state:
            params.append(("state", state))
        query = "&".join(x for x in (u.query, urlencode(params)) if x)
        return urlunsplit((u.scheme, u.netloc, u.path, query, u.fragment))

    def _nerita_login(self, ctx, account_id, archived=False):
        d = self.request("POST", f"/api/v1/provider/{account_id}/nerita/login")
        auth_url = d.get("authorize_url") or d.get("auth_url")
        if not auth_url:
            raise PlatformError("平台没有返回 nerita 授权链接")
        ctx.log("平台给了 oa授权2 链接，在浏览器里授权…")
        code_state = self.authorize(ctx, auth_url)
        ctx.log("回填 OAuth 回调地址到平台…")
        path = f"/api/v1/provider/{account_id}/nerita/login/callback"
        try:
            r = self.request("POST", path, json={"callback_url": self._callback_url(auth_url, code_state)})
        except PlatformError as e:
            # 回填的写法没有成功样本：2026-11-30 抓包里填的是测试值 test#test，平台回 400 invalid OAuth state，
            # 看不出它要的是完整回调地址还是授权页上显示的 code#state。先交完整地址；被说 state 不对时把 code#state
            # 原样再交一次（state 校验按常理在换 token 之前，这时 code 还没用掉）。哪种成了日志里会写明
            if "state" not in str(e).lower() or "#" not in (code_state or ""):
                raise
            ctx.log(f"平台不认完整回调地址（{e}），换成 code#state 的写法再交一次")
            r = self.request("POST", path, json={"callback_url": code_state})
            ctx.log("平台收下了 code#state 的写法（完整回调地址它不认）")
        account = r.get("account") if isinstance(r, dict) else None
        if not isinstance(account, dict):
            # 成功响应结构在抓包里没有样本；平台若不回 account，就从列表重新取。
            for lifecycle in (("archived", "active") if archived else ("active", "archived")):
                for item in self._page(lifecycle=lifecycle, page=1, page_size=PAGE_SIZE).get("items") or []:
                    if str(item.get("id")) == str(account_id):
                        return self._status(item, lifecycle == "archived")
            raise PlatformError("oa授权2 回填成功，但平台没有返回账号状态")
        return self._status(account, archived)

    def _pending_nerita(self, proxy_url):
        """上次上架建了账号、授权没做完留下的「待登录」账号；没有返回 None。
        oa授权2 建号时不带名字（授权完平台才填 driver_user_email），按邮箱找不到，只能按代理认：
        同一条代理、还在待登录、名字和邮箱都空着的那个。不接着用它而是再建一个的话，
        同一条代理已经被它占着，平台会回 409「代理不可用」"""
        want = (proxy_url or "").strip().lower()
        if not want:
            return None
        page = 1
        while True:
            d = self._page(lifecycle="active", page=page, page_size=PAGE_SIZE)
            for i in d.get("items") or []:
                if (i.get("runtime") == "nerita" and i.get("status") == "pending"
                        and not (i.get("name") or "").strip() and not (i.get("driver_user_email") or "").strip()
                        and (i.get("proxy") or "").strip().lower() == want):
                    return i
            if page >= (d.get("pages") or 1):
                return None
            page += 1

    @staticmethod
    def _proxy_payload(opts):
        """上架用的代理参数和日志里的说明。

        opts["proxy"] 有值 → proxy_mode=manual，proxy 填这个地址、不传 region_id（2026-11-08 用户给的格式
        {"proxy":"http://user:pass@host:port","proxy_mode":"manual","groups":[...]}）；
        没有 → 原来的 auto，平台按 region_id 从代理池分配。"""
        proxy = (opts.get("proxy") or "").strip()
        if proxy:
            return {"proxy": proxy, "proxy_mode": "manual"}, f"指定代理 {mask_proxy(proxy)}"
        try:
            region_id = int(opts.get("region") or 0)
        except (TypeError, ValueError):
            region_id = 0
        if region_id <= 0:
            raise PlatformError("上架要先选代理地区（或者给身份配代理）")
        return {"proxy": "", "proxy_mode": "auto", "region_id": region_id}, f"地区 {region_id}"

    def _first_request(self, ctx, path, body):
        """上架的第一个请求（建待登录账号 / 拿授权链接）。manual 代理回 409「代理不可用」
        （同一个代理已经被别的号用了，11-16 ccmax / S2 实际出的）时，gw.arjfr.org:8001-8100 的代理
        依次把 host 换成 ALT_HOSTS 里的再试；这一步在浏览器授权之前，换着试不花打码。
        返回 (平台数据, 实际用的 proxy 参数)"""
        tried = []
        for proxy_url in _proxy_variants(body.get("proxy") or ""):
            payload = {**body, "proxy": proxy_url} if proxy_url else body
            try:
                # oa-auth1/start 只是拿授权链接，重发无害；nerita/create 会建账号，读超时不重发
                return self.request("POST", path, json=payload, idempotent=path.endswith("/start")), payload
            except PlatformError as e:
                if "HTTP 409" not in str(e) or not proxy_url:
                    raise
                tried.append(urlsplit(proxy_url).hostname)
                ctx.log(f"代理 {mask_proxy(proxy_url)} 回 409（{e}），换下一个地址再试")
        raise PlatformError(f"代理不可用（HTTP 409），换了 {len(tried)} 个地址都不行：{'、'.join(tried)}")

    def onboard(self, ctx, email, opts):
        proxy, where = self._proxy_payload(opts)
        groups = self._groups(opts)
        if opts.get("auth_mode") == "nerita":
            left = self._pending_nerita(proxy.get("proxy"))
            if left:
                ctx.log(f"平台上已经有一个用这条代理、还没授权完的待登录账号 {left['id']}（上次建的），接着用它，不再新建")
                return self._nerita_login(ctx, left["id"])
            d, used = self._first_request(ctx, "/api/v1/provider/nerita/create", {
                **proxy, "groups": groups,
                "concurrency": int(opts.get("concurrency") or 20),
                "weight": int(opts.get("weight") or 100), "login_mode": "manual"})
            if used.get("proxy") != proxy.get("proxy"):
                where = f"指定代理 {mask_proxy(used['proxy'])}"
            account = d.get("account") if isinstance(d, dict) else None
            if not isinstance(account, dict) or not account.get("id"):
                raise PlatformError("oa授权2 创建账号后没有返回账号 ID")
            ctx.log(f"已创建待登录账号 {account['id']}（{where}、分组 {','.join(groups)}）")
            return self._nerita_login(ctx, account["id"])
        d, used = self._first_request(ctx, "/api/v1/provider/oa-auth1/start", {**proxy, "groups": groups})
        if used.get("proxy") != proxy.get("proxy"):
            where = f"指定代理 {mask_proxy(used['proxy'])}"
        ctx.log(f"平台给了授权链接（{where}、分组 {','.join(groups)}），在浏览器里授权…")
        code = self.authorize(ctx, d["auth_url"])
        ctx.log("回填授权码到平台…")
        r = self.request("POST", "/api/v1/provider/oa-auth1/complete", json={
            "session": d["session"], "code": code, "name": email, "groups": groups,
            "concurrency": int(opts.get("concurrency") or 20), "weight": int(opts.get("weight") or 100)})
        return self._status(r["account"], False)

    def relogin(self, ctx, acc):
        runtime = (acc.raw or {}).get("runtime")
        if runtime == "nerita":
            return self._nerita_login(ctx, acc.account_id, acc.archived)
        if runtime != "ccrelay":
            raise PlatformError(f"这个号不是支持的 oa 授权方式（runtime={runtime}），脚本不支持重新登录")
        d = self.request("POST", f"/api/v1/provider/{acc.account_id}/oa-auth1/relogin/start")
        ctx.log("平台给了重新登录的授权链接，在浏览器里授权（必须是原账号）…")
        code = self.authorize(ctx, d["auth_url"])
        ctx.log("回填授权码到平台…")
        r = self.request("POST", f"/api/v1/provider/{acc.account_id}/oa-auth1/relogin/complete",
                         json={"session": d["session"], "code": code})
        return self._status(r["account"], acc.archived)

    def switch_proxy(self, acc, region_id):
        """把现有账号切到平台指定地区的自动代理池，其它账号配置保持不变。

        2026-11-04「ccmax系列切换IP池.har」观察到前端 PUT /provider/{id} 会同时回传
        groups / concurrency / weight / remark；不能只发 region_id，否则可能把原配置清掉。
        """
        try:
            region_id = int(region_id or 0)
        except (TypeError, ValueError):
            region_id = 0
        if region_id <= 0:
            raise PlatformError("切换代理要先选目标地区")
        raw = acc.raw or {}
        groups = raw.get("groups") or []
        if not isinstance(groups, list):
            groups = self._groups({"groups": groups})
        payload = {
            "remark": raw.get("remark") or "",
            "proxy": "",
            "proxy_mode": "auto",
            "keep_proxy": False,
            "region_id": region_id,
            "concurrency": int(raw.get("concurrency") or 20),
            "weight": int(raw.get("weight") or 100),
            "groups": groups,
        }
        d = self.request("PUT", f"/api/v1/provider/{acc.account_id}", json=payload)
        account = d.get("account") if isinstance(d, dict) else None
        if not isinstance(account, dict):
            raise PlatformError("平台返回成功，但没有返回更新后的账号")
        return self._status(account, acc.archived)

    def set_enabled(self, acc, enabled):
        """启用或停用账号。接口依据 2026-11-04「ccmax系列状态设置.har」。"""
        self.request("POST", f"/api/v1/admin/accounts/{acc.account_id}/status",
                     json={"enabled": bool(enabled)})
        # 状态接口只回 code=0、data=null，重新从账号列表读取确认。
        found = None
        for lifecycle in ("active", "archived"):
            page = 1
            while True:
                d = self._page(lifecycle=lifecycle, page=page, page_size=PAGE_SIZE)
                for item in d.get("items") or []:
                    if str(item.get("id")) == str(acc.account_id):
                        found = self._status(item, lifecycle == "archived")
                        break
                if found or page >= (d.get("pages") or 1):
                    break
                page += 1
            if found:
                break
        if not found:
            raise PlatformError("状态接口返回成功，但重新查询时找不到账号")
        if enabled and found.status == "disabled":
            raise PlatformError("状态接口返回成功，但账号仍是已停用")
        if not enabled and found.status != "disabled":
            raise PlatformError(f"状态接口返回成功，但账号状态是「{found.label}」")
        return found

    # ---------- 代理 IP 管理 ----------
    # 接口依据 2026-11-12「ccmax系列删除所有代理IP.har」（供应商控制台 vendor-console 的代理列表页）。

    def list_proxies(self):
        """供应商代理列表全部条目。GET provider/proxies?page=&page_size=100（前端用 100），按 data.pages 翻页。
        条目字段：id、url（含账号密码）、source_type（vendor 自己加的 / admin 平台分配的）、capacity、
        used_count、account_ids、alive_count、proxy_failed_count、last_test_ok、last_test_ms、region 等"""
        out, page = [], 1
        while True:
            d = self.request("GET", "/api/v1/provider/proxies", params={"page": page, "page_size": 100}) or {}
            out += d.get("items") or []
            if page >= (d.get("pages") or 1):
                return out
            page += 1

    def delete_proxy(self, proxy_id):
        """DELETE provider/proxies/{id}。返回 data：{"migrated": [...], "unbound": n, "failed": [...]}——
        有账号绑在这条代理上时平台会迁走或解绑，failed 非空表示有账号没处理掉"""
        return self.request("DELETE", f"/api/v1/provider/proxies/{int(proxy_id)}") or {}


def _ts(v):
    """平台的时间（ISO 字符串或秒）转成时间戳，转不了返回 None"""
    if not v:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return datetime.fromisoformat(str(v)).timestamp()
    except ValueError:
        return None
