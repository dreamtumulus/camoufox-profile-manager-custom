"""8098 台子（http://202.189.12.178:8098，后台叫 portunex）供应商后台。
接口依据 2026-11-20「8098台子上架包.har」。HAR 里只有一次用假 code（test#test）提交、被拒的过程，
**没有成功上架的样本，账号列表也是空的**——成功后的任务状态、账号列表字段都是按常见写法猜的，第一次用真号跑要核对。

- 登录：POST /api/login {username, password} → {ok, id, username, role:"supplier", ...}，没有 token，
  靠 Set-Cookie 的会话 cookie（HAR 里 cookie 被抹掉了），所以每个进程自己登一次，不复用 platform_tokens.json。
- 上架：POST /api/workbench/jobs {expected_email, proxy, runner_node:"auto", note, idempotency_key}
  → {job:{id, status:"queued", expiresAt(20 分钟)}}；
  建任务时 authUrl 是空的，GET /api/workbench/jobs/{id} 约 5 秒后变成 awaiting_code 才带 authUrl
  （queued → connecting → preparing → awaiting_code）；建任务已经带链接就直接用，不查。
  → POST /api/workbench/jobs/{id}/code {code:"code#state"}，交完不再轮询（11-20 用户要求）。state 和任务对不上平台回 502
  {"error":"授权码属于其他任务","upstreamStatus":400}，任务状态不变（还是 awaiting_code）。
- proxy 空 = 平台默认代理（/api/workbench 里 defaultProxyAvailable=true）。
- 账号列表：GET /api/providers → {providers:[], total, counts}，HAR 里是空的，字段不知道。
- 没看到重新授权的接口，不做重新登录。
"""

import time
import uuid

from identity_store import mask_proxy

from .base import AccountStatus, Platform, PlatformError, local_accounts, remember_account

POLL_SECONDS = 2
WAIT_LINK_SECONDS = 240     # 建任务到拿到授权链接：HAR 里 5 秒左右，执行器忙时会慢
BAD_STATES = {"failed", "failure", "error", "expired", "cancelled", "canceled", "timeout", "rejected"}


class P8098(Platform):
    TYPE = "p8098"
    LABEL = "8098"

    def __init__(self, name, conf):
        super().__init__(name, conf)
        if not self.base_url:
            self.base_url = "http://202.189.12.178:8098"

    # ---------- 登录（会话 cookie） ----------

    def _owner(self):
        return f"{self.base_url}|{(self.conf.get('username') or self.conf.get('email') or '').strip().lower()}"

    def _saved_token(self):
        return ""   # 会话 cookie 在本进程的 session 里，不从文件复用

    def _relogin_platform(self):
        user = self.conf.get("username") or self.conf.get("email")
        if not user or not self.conf.get("password"):
            raise PlatformError(f"平台「{self.name}」没配账号密码（config/secrets.ini 的 [platform.{self.name}]：username / password）")
        token, _ = self._login()
        self._token = token
        return token

    def _login(self):
        self.session.cookies.clear()
        user = self.conf.get("username") or self.conf.get("email")
        try:
            resp = self.session.post(self.base_url + "/api/login", timeout=20,
                                     json={"username": user, "password": self.conf["password"]})
        except Exception as e:
            raise PlatformError(f"连不上平台「{self.name}」：{type(e).__name__}") from e
        if resp.status_code in (400, 401, 403):
            raise PlatformError(f"平台「{self.name}」登录失败：{self._error_text(resp) or '账号或密码错误'}")
        data = self._unwrap(resp)
        if not isinstance(data, dict) or not data.get("ok"):
            raise PlatformError(f"平台「{self.name}」登录失败：{str(data)[:150]}")
        return "cookie", 12 * 3600

    def _send(self, method, path, token, idempotent=None, **kw):
        kw.setdefault("headers", {})["Authorization"] = None   # 靠 cookie，不发 Bearer
        return super()._send(method, path, token, idempotent=idempotent, **kw)

    @staticmethod
    def _error_text(resp):
        try:
            j = resp.json()
        except ValueError:
            return ""
        return str(j.get("error") or j.get("message") or j.get("detail") or "") if isinstance(j, dict) else ""

    def _unwrap(self, resp):
        try:
            j = resp.json()
        except ValueError:
            raise PlatformError(f"平台返回的不是 JSON（HTTP {resp.status_code}）：{resp.text[:150]}") from None
        if resp.status_code >= 400 or (isinstance(j, dict) and j.get("ok") is False):
            raise PlatformError(f"{self._error_text(resp) or resp.reason}（HTTP {resp.status_code}）")
        return j

    # ---------- 状态 ----------

    def list_accounts(self):
        mine = local_accounts(self.name)
        d = self.request("GET", "/api/providers") or {}
        items = d.get("providers") if isinstance(d, dict) else d
        return [self._status(i, mine) for i in items or [] if isinstance(i, dict)]

    def find_account(self, email):
        email = email.strip().lower()
        for acc in self.list_accounts():
            if email in acc.emails:
                return acc
        return None

    def _status(self, i: dict, mine: dict) -> AccountStatus:
        """字段是猜的（HAR 里列表为空）：id、email / expectedEmail / name / note、status / healthy"""
        pid = str(i.get("id") or i.get("providerId") or "")
        emails = []
        for v in (mine.get(pid), i.get("email"), i.get("expectedEmail"), i.get("expected_email"), i.get("accountEmail"),
                  i.get("name"), i.get("note"), i.get("label")):
            v = (v or "").strip().lower() if isinstance(v, str) else ""
            if v and "@" in v and v not in emails:
                emails.append(v)
        status = str(i.get("status") or i.get("state") or "").lower()
        healthy = i.get("healthy")
        if status in ("disabled", "paused", "inactive"):
            label, level = "已停用", "off"
        elif healthy is False or status in ("error", "unhealthy", "failed", "invalid", "expired", "banned"):
            label, level = "异常", "bad"
        elif healthy is True or status in ("active", "healthy", "ok", "normal", "enabled"):
            label, level = "正常", "ok"
        else:
            label, level = status or "未知", "warn"
        detail = i.get("lastError") or i.get("last_error") or i.get("error") or ""
        return AccountStatus(platform=self.name, account_id=pid, emails=emails, status=status or str(healthy),
                             label=label, level=level, detail=str(detail)[:300], can_relogin=False, raw=i)

    # ---------- 上架 ----------

    def _job(self, job_id):
        return (self.request("GET", f"/api/workbench/jobs/{job_id}") or {}).get("job") or {}

    @staticmethod
    def _tail(job):
        """任务输出（执行器终端）最后几行有内容的，失败时带上"""
        lines = [x.strip() for x in str(job.get("output") or "").splitlines()
                 if x.strip() and not x.startswith("@PLATFORM")]
        return " / ".join(lines[-3:])[:300]

    def onboard(self, ctx, email, opts):
        proxy = (opts.get("proxy") or "").strip()
        node = (str(opts.get("runner_node") or "").strip() or "auto")
        d = self.request("POST", "/api/workbench/jobs", json={
            "expected_email": email, "proxy": proxy, "runner_node": node, "note": email,
            "idempotency_key": str(uuid.uuid4())})
        job = (d or {}).get("job") or {}
        job_id = job.get("id")
        if not job_id:
            raise PlatformError(f"建上架任务没返回任务 ID：{str(d)[:200]}")
        ctx.log(f"建好上架任务 {job_id}（{'代理 ' + mask_proxy(proxy) if proxy else '平台默认代理'}、执行节点 {job.get('runnerNode') or node}）")
        if d.get("proxyWarning"):
            ctx.log(f"平台提示：{d['proxyWarning']}")

        # 建任务的响应里有 authUrl 就直接用；HAR 里建任务回的是 queued、authUrl 为空，
        # 约 5 秒后才变成 awaiting_code，所以没有链接时才查任务（兜底）
        deadline = time.monotonic() + WAIT_LINK_SECONDS
        last = None
        while not job.get("authUrl"):
            st = str(job.get("status") or "")
            if st in BAD_STATES:
                raise PlatformError(f"上架任务{st}：{job.get('message') or ''} {self._tail(job)}".strip())
            if st != last:
                last = st
                ctx.log(f"任务状态 {st}：{job.get('message') or ''}")
            if time.monotonic() > deadline:
                raise PlatformError(f"等了 {WAIT_LINK_SECONDS} 秒还没拿到授权链接（状态 {st}：{job.get('message') or ''}）")
            ctx.sleep(POLL_SECONDS, POLL_SECONDS)
            job = self._job(job_id)

        ctx.log("平台给了授权链接，在浏览器里授权…")
        code = self.authorize(ctx, job["authUrl"])
        ctx.log("回填授权码到平台…")
        # 回填后不轮询（11-20 用户要求）：平台拒绝会回 4xx/5xx（request 里抛 PlatformError），否则算成功
        r = self.request("POST", f"/api/workbench/jobs/{job_id}/code", json={"code": code})
        if isinstance(r, dict) and isinstance(r.get("job"), dict):
            job = r["job"]
        st = str(job.get("status") or "").lower()
        if st in BAD_STATES:
            raise PlatformError(f"上架任务{st}：{job.get('message') or ''} {self._tail(job)}".strip())
        pid = job.get("providerId") or (r.get("providerId") if isinstance(r, dict) else None)
        ctx.log(f"授权码已提交：{job.get('status') or ''} {job.get('message') or ''}（账号 {pid or '未返回'}）")
        if pid:
            remember_account(self.name, pid, email)
        acc = None
        try:
            acc = self.find_account(email)
        except PlatformError as e:
            ctx.log(f"查平台账号列表失败：{e}")
        if acc:
            return acc
        # 列表字段没对上（HAR 里没样本）：按任务结果给一个状态
        return AccountStatus(platform=self.name, account_id=str(pid or job_id), emails=[email.lower()],
                             status=str(job.get("status")), label="已上架", level="ok",
                             detail=str(job.get("message") or ""), raw=job)

    def relogin(self, ctx, acc):
        raise PlatformError("8098 抓包里没有重新授权的接口，暂不支持重新登录")
