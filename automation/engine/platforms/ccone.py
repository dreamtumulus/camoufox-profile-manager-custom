"""ccone（https://www.ccone.cc，接口 https://api.ccone.cc/portunex）供应商后台。
接口依据 2026-11-20「ccone上架包.har」。HAR 里只有一次用假 code（test#test）提交、部署失败（state 不匹配）的过程，
**没有成功上架的样本**——部署成功后 deployment_status 是什么值不知道，第一次用真号跑要核对。

- 登录：POST /portunex/auth/login {email, password} → {token, expires_at（一年）, user:{role:"supplier"}}。
  HAR 是 Chrome「已清理」导出的，请求里的 Authorization 头被抹掉了，按常见写法用 Bearer token。
- 上架：POST /portunex/admin/providers/isthmus/oauth/sessions {http_proxy} → {id, authorization_url, expires_at}
  → 浏览器里授权出 code#state
  → POST .../sessions/{id}/authorize {request_id(uuid), code, provider:{name, tags:[], max_concurrent}}
  → 202 {status:"queued", operation:"create", phase:"authorizing", provider_id}。
  号是异步部署的，回填后按 provider_id 在账号列表里等部署结果（HAR 里失败几十毫秒就出来了）。
  账号名 name 填身份邮箱，账号列表靠它对身份。
- 账号列表：GET /portunex/admin/providers/live?offset=&limit= 是 SSE（text/event-stream），
  第一条 event: realtime 的 kind=snapshot 就是完整一页 {list:{providers, total, offset, limit}}，读到就断开。
  号的字段：id、kind:"claude_console"、name、healthy、deployment_status（失败是 "failed"）、deployment_message、
  last_error、http_proxy、max_concurrent、deleted_at。
- 部署失败的号还留在列表里（deployment_status=failed），查重时不算，再跑会重新上一个。
- 没看到重新授权的接口，不做重新登录。
"""

import json
import time
import uuid
from datetime import datetime

from identity_store import mask_proxy

from .base import AccountStatus, Platform, PlatformError, remember_account

PAGE_SIZE = 100            # 前端用 20；平台若限得更小，按实际返回的条数翻页
SSE_SECONDS = 30           # 等列表快照最多多久
DEPLOY_WAIT_SECONDS = 90   # 回填后等部署结果最多多久，到点还在部署就按「部署中」返回，不算失败
POLL_SECONDS = 3
FAILED = {"failed", "error"}


def _ts(v):
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return 0


class Ccone(Platform):
    TYPE = "ccone"
    LABEL = "ccone"

    def __init__(self, name, conf):
        super().__init__(name, conf)
        if not self.base_url:
            self.base_url = "https://api.ccone.cc"

    # ---------- 登录 ----------

    def _login(self):
        try:
            resp = self.session.post(self.base_url + "/portunex/auth/login", timeout=20,
                                     json={"email": self.conf["email"], "password": self.conf["password"]})
        except Exception as e:
            raise PlatformError(f"连不上平台「{self.name}」：{type(e).__name__}") from e
        if resp.status_code in (400, 401, 403):
            raise PlatformError(f"平台「{self.name}」登录失败：{self._error_text(resp) or '账号或密码错误'}")
        d = self._unwrap(resp)
        token = d.get("token") if isinstance(d, dict) else None
        if not token:
            raise PlatformError(f"平台「{self.name}」登录没返回 token")
        ttl = int(_ts(d.get("expires_at")) - time.time()) if d.get("expires_at") else 0
        return token, ttl if ttl > 0 else 86400

    @staticmethod
    def _error_text(resp):
        try:
            j = resp.json()
        except ValueError:
            return resp.text[:150]
        if isinstance(j, dict):
            return str(j.get("error") or j.get("message") or j.get("detail") or "")[:300]
        return ""

    def _unwrap(self, resp):
        if resp.status_code >= 400:
            raise PlatformError(f"{self._error_text(resp) or resp.reason}（HTTP {resp.status_code}）")
        try:
            return resp.json()
        except ValueError:
            raise PlatformError(f"平台返回的不是 JSON（HTTP {resp.status_code}）：{resp.text[:150]}") from None

    # ---------- 账号列表（SSE 快照） ----------

    def _snapshot_once(self, token, offset):
        resp = self._send("GET", f"/portunex/admin/providers/live?offset={offset}&limit={PAGE_SIZE}", token,
                          stream=True, headers={"Accept": "text/event-stream", "Cache-Control": "no-cache"})
        try:
            if resp.status_code == 401:
                return None
            if resp.status_code >= 400:
                resp.content   # 读完错误内容再拆
                self._unwrap(resp)
            deadline = time.monotonic() + SSE_SECONDS
            for line in resp.iter_lines():
                if time.monotonic() > deadline:
                    break
                if not line or not line.startswith(b"data:"):
                    continue
                try:
                    msg = json.loads(line[5:].decode("utf-8"))
                except ValueError:
                    continue
                if msg.get("kind") == "snapshot":
                    return (msg.get("data") or {}).get("list") or {}
            raise PlatformError(f"平台「{self.name}」账号列表 {SSE_SECONDS} 秒内没给快照")
        finally:
            resp.close()

    def _snapshot(self, offset):
        token = self._token or self._saved_token() or self._relogin_platform()
        page = self._snapshot_once(token, offset)
        if page is None:   # 401：先看别的进程是不是换了新 token，没有再用密码登录
            newer = self._saved_token()
            token = newer if newer and newer != token else self._relogin_platform()
            page = self._snapshot_once(token, offset)
            if page is None:
                raise PlatformError(f"平台「{self.name}」登录后查账号列表还是 401")
        self._token = token
        return page

    def _providers(self):
        out, offset = [], 0
        while True:
            page = self._snapshot(offset)
            items = [i for i in page.get("providers") or [] if isinstance(i, dict)]
            out.extend(items)
            offset += len(items)
            if not items or offset >= int(page.get("total") or 0):
                return out

    def list_accounts(self):
        return [self._status(i) for i in self._providers() if not i.get("deleted_at")]

    def find_account(self, email):
        """部署失败的不算（平台上留着，但号没上去），再跑会重新上一个"""
        email = email.strip().lower()
        hits = [a for a in self.list_accounts() if email in a.emails]
        return next((a for a in hits if a.status not in FAILED), None)

    def _status(self, i: dict) -> AccountStatus:
        name = str(i.get("name") or "").strip().lower()
        dep = str(i.get("deployment_status") or "").lower()
        healthy = i.get("healthy")
        detail = i.get("deployment_message") or i.get("last_error") or ""
        if dep in FAILED:
            label, level = "部署失败", "bad"
        elif healthy is True:
            label, level = "正常", "ok"
        elif dep in ("", "pending", "queued", "deploying", "authorizing", "running", "in_progress"):
            label, level = "部署中", "warn"
        elif healthy is False:
            label, level = "异常", "bad"
        else:
            label, level = dep, "warn"
        extra = {}
        if i.get("http_proxy"):
            extra["代理"] = mask_proxy(i["http_proxy"])
        if i.get("max_concurrent"):
            extra["并发"] = i["max_concurrent"]
        return AccountStatus(platform=self.name, account_id=str(i.get("id") or ""),
                             emails=[name] if "@" in name else [], status=dep or str(healthy),
                             label=label, level=level, detail=str(detail)[:300], extra=extra, raw=i)

    # ---------- 上架 ----------

    def onboard(self, ctx, email, opts):
        proxy = (opts.get("proxy") or "").strip()
        try:
            concurrency = int(opts.get("max_concurrent") or 20)
        except (TypeError, ValueError):
            concurrency = 20
        d = self.request("POST", "/portunex/admin/providers/isthmus/oauth/sessions",
                         json={"http_proxy": proxy} if proxy else {}) or {}
        sid, auth_url = d.get("id"), d.get("authorization_url")
        if not sid or not auth_url:
            raise PlatformError(f"平台没返回授权链接：{str(d)[:200]}")
        ctx.log(f"平台给了授权链接（{'代理 ' + mask_proxy(proxy) if proxy else '不指定代理'}），在浏览器里授权…")
        code = self.authorize(ctx, auth_url)
        ctx.log("回填授权码到平台…")
        r = self.request("POST", f"/portunex/admin/providers/isthmus/oauth/sessions/{sid}/authorize", json={
            "request_id": str(uuid.uuid4()), "code": code,
            "provider": {"name": email, "tags": [], "max_concurrent": concurrency}}) or {}
        pid = str(r.get("provider_id") or "")
        ctx.log(f"平台已受理：{r.get('status') or ''} {r.get('phase') or ''}（账号 {pid or '未返回'}），等部署结果…")
        if pid:
            remember_account(self.name, pid, email)

        # 异步部署：按 provider_id 在列表里等结果
        deadline = time.monotonic() + DEPLOY_WAIT_SECONDS
        acc = None
        while True:
            try:
                acc = next((a for a in self.list_accounts()
                            if (pid and a.account_id == pid) or (not pid and email.lower() in a.emails)), None)
            except PlatformError as e:
                ctx.log(f"查平台账号列表失败：{e}")
            if acc and acc.status in FAILED:
                raise PlatformError(f"部署失败：{acc.detail or acc.status}")
            if acc and acc.label != "部署中":
                return acc
            if time.monotonic() > deadline:
                break
            ctx.sleep(POLL_SECONDS, POLL_SECONDS)
        if acc:
            ctx.log(f"等了 {DEPLOY_WAIT_SECONDS} 秒还在部署（{acc.detail or acc.status}），先算上架成功，面板上看后续状态")
            return acc
        return AccountStatus(platform=self.name, account_id=pid or sid, emails=[email.lower()],
                             status=str(r.get("status")), label="已提交", level="warn",
                             detail=str(r.get("message") or ""), raw=r)

    def relogin(self, ctx, acc):
        raise PlatformError("ccone 抓包里没有重新授权的接口，暂不支持重新登录")
