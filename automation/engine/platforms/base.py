"""外部平台（我们把 claude.ai 号上架到的地方）的公共部分。

一个平台账号 = config/secrets.ini 里的一节 [platform.<名>] = 一个 Platform 实例：

    [platform.ccmax]
    type = ccmax                        # 用哪个实现（platforms/<type>.py），不写就用节名
    base_url = https://www.ccmax.club
    email = …                           # 我们在平台上的供应商账号
    password = …
    proxy =                             # 访问平台接口用的代理：空 = 本机直连，system = 跟随系统代理，或代理地址
    poll_seconds = 60                   # 面板多久拉一次状态
    enabled = true                      # false = 先不用这一节

同一个平台有第二个供应商账号，就再加一节（比如 [platform.ccmax-2]，type = ccmax）。

每个平台实现三件事：
- list_accounts()            平台上所有号的状态，面板定时拉，显示在列表「平台状态」列；
- onboard(ctx, email, opts)   上架，「上架」脚本手动执行；
- relogin(ctx, acc)          已在平台上、状态需要重新登录的号重新授权，「重新登录」脚本手动执行。
平台的登录（拿 token）在这里统一做：token 存 config/platform_tokens.json，面板和各浏览器进程共用；
过期或接口回 401 就用密码重新登录，谁先发现谁登。平台允许多个 token 同时有效（2026-10-28 实测 ccmax），
所以几个进程各登一次也不会互相挤掉。
"""

import json
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import requests

import claude_web

TOKENS = Path(__file__).resolve().parent.parent / "config" / "platform_tokens.json"
TIMEOUT = 20
NET_TRIES = 3   # 平台接口网络出错（超时、连不上）最多试几次
NET_WAIT = 3    # 第 n 次失败后等 n × 3 秒
_tokens_lock = threading.Lock()

# 状态颜色等级：ok 绿（正常）/ warn 黄 / bad 红 / off 灰。文字用平台自己的说法，颜色按这四级统一
LEVELS = ("ok", "warn", "bad", "off")


class PlatformError(RuntimeError):
    pass


@dataclass
class AccountStatus:
    platform: str                 # 平台实例名（配置节 [platform.<名>] 的名字）
    account_id: str               # 平台上的账号 ID
    emails: list                  # 这个号的邮箱（小写），按它对上面板的身份；可能有两个（账号名、登录邮箱）
    status: str                   # 平台原始状态值
    label: str                    # 平台界面上显示的文字
    level: str                    # LEVELS 之一
    detail: str = ""              # 异常原因等
    archived: bool = False        # 平台上已归档（不在用）
    can_relogin: bool = False     # 「重新登录」脚本要不要处理它
    extra: dict = field(default_factory=dict)   # 悬停时显示的附加信息 {说明: 值}
    tag: str = ""                 # 列表标签里跟在平台名后面的短标记：aka 是方案 ID（「aka3」），同一个号上了几个方案好区分
    # 这个号的用量（面板「用量 5h·周」列用，2026-12-01 用户定：从 ccmax 取，不再本地直接查 claude.ai）：
    # {"five": {"pct": 0~100, "reset": 时间戳秒}, "week": {…}, "scoped": [{"name": "Fable", "pct":…, "reset":…}]}，没有是 None
    usage: dict = None
    # 这个号在平台上的金额（团队轮换总览页 /rotate 显示，12-07 用户：「把账号在上架平台的金额也拉取回去显示」）：
    # [[名字, 显示的文字], …]，比如 [["今日消费", "$42.39"]]、[["24h 积分", "25.20"], ["7 天积分", "25.20"]]；平台没给就是空的
    money: list = field(default_factory=list)
    # 平台说这个号不能再用了（团队轮换看它换人，2026-12-09 用户：「自动检测，跑完了，换席位」）：一句原因，没事是 ''。
    # dead_kind：banned = 号被封了（哪个平台报的都算数）；别的（auth 授权失效 / lost 订阅失效…）只说明这个平台上的授权废了
    dead: str = ""
    dead_kind: str = ""
    raw: dict = field(default=None, repr=False, compare=False)   # 平台原始数据，只给平台模块自己用

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("raw")
        return d


_NODE = None    # 成员机上（多机，NODE_MODE=1）：{"tokens": …, "accounts": …}，面板下发的，只在内存里，不落盘


def _node() -> dict:
    """成员机上返回内存里的那份平台 token / 账号记录；不在成员机上返回 None（照旧读写 config/ 下的文件）"""
    global _NODE
    if os.environ.get("NODE_MODE") != "1":
        return None
    if _NODE is None:
        try:
            data = json.loads(os.environ.get("NODE_SECRETS") or "{}") or {}
        except ValueError:
            data = {}
        _NODE = {"tokens": dict(data.get("tokens") or {}), "accounts": dict(data.get("accounts") or {})}
    return _NODE


def _read_tokens() -> dict:
    node = _node()
    if node is not None:
        return dict(node["tokens"])
    try:
        return json.loads(TOKENS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


# 上架成功时记下的 平台账号 ID → 邮箱：平台只给打码邮箱/脱敏账号名时（aka、Citywind），状态列表靠它对身份
ACCOUNTS = TOKENS.with_name("platform_accounts.json")


def local_accounts(platform: str) -> dict:
    """{平台账号 ID: 邮箱}"""
    node = _node()
    if node is not None:
        return dict(node["accounts"].get(platform) or {})
    try:
        return json.loads(ACCOUNTS.read_text(encoding="utf-8")).get(platform) or {}
    except (OSError, ValueError):
        return {}


def remember_account(platform: str, account_id, email: str) -> None:
    node = _node()
    if node is not None:
        # 成员机上：记在内存里，再交给面板记进它的 config/platform_accounts.json（面板的状态列表靠这份对身份）
        node["accounts"].setdefault(platform, {})[str(account_id)] = email.lower()
        import node_sync
        node_sync.outbox(Path(__file__).resolve().parent.parent, "remember_account",
                         {"platform": platform, "account_id": str(account_id), "email": email.lower()})
        return
    with _tokens_lock:
        try:
            data = json.loads(ACCOUNTS.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data.setdefault(platform, {})[str(account_id)] = email.lower()
        tmp = ACCOUNTS.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, ACCOUNTS)


class Platform:
    TYPE = ""
    LABEL = ""   # 界面上显示的平台名
    SKIP_EXISTING = True   # 上架前已经在平台上（按邮箱查到）就跳过；平台允许同一个号上架多次的（aka）设 False

    def __init__(self, name: str, conf: dict):
        self.name = name
        self.conf = conf
        # 主实例（节名与 type 相同）沿用类的固定显示名；同一类型的其它实例默认显示配置节名，
        # 例如 [platform.c1] type=ccmax 应显示 c1，而不是和 [platform.ccmax] 都显示 ccmax。
        # secrets.ini 显式配置 label 时始终优先。
        self.label = conf.get("label") or (self.LABEL if name == self.TYPE else name) or name
        # ini 不认行尾注释，「http://1.2.3.4:38080 #备注」会整个读进来；地址里不会有空格，只取第一段
        url = (conf.get("base_url") or "").split()
        self.base_url = (url[0] if url else "").rstrip("/")
        try:
            self.poll_seconds = max(15, int(conf.get("poll_seconds") or 60))
        except ValueError:
            self.poll_seconds = 60
        self.session = requests.Session()
        proxy = (conf.get("proxy") or "").strip()
        self.session.trust_env = proxy == "system"
        if proxy and proxy != "system":
            self.session.proxies = {"http": proxy, "https": proxy}
        self._token = ""
        self.ctx = None   # 在脚本里用时是任务的 ctx（重试时写日志、等待时能响应取消）；面板轮询时是 None

    # ---------- 平台登录 / token ----------

    def _login(self) -> tuple[str, int]:
        """用配置里的账号密码登录平台，返回 (token, 有效秒数)。子类实现"""
        raise NotImplementedError

    def _unwrap(self, resp: requests.Response):
        """把响应拆成数据；失败抛 PlatformError。子类按平台的响应格式实现"""
        raise NotImplementedError

    def _owner(self) -> str:
        """token 属于哪个平台账号：地址 + 登录账号。配置里换了账号或地址，旧 token 就不能再用
        （11-16 实际出过：[platform.ccmax] 改成新账号后，还在用旧账号没过期的 token，号上到了旧账号名下）"""
        return f"{self.base_url}|{(self.conf.get('email') or '').strip().lower()}"

    def _saved_token(self) -> str:
        t = _read_tokens().get(self.name) or {}
        if t.get("owner") != self._owner():
            return ""   # 旧版没记 owner 的、或账号变了的：都当没有，重新登录
        # 提前当过期，免得用到一半失效：一般提前 10 分钟，有效期短的（Citywind 只有 15 分钟）提前五分之一
        margin = min(600, (t.get("ttl") or 86400) / 5)
        return t.get("token", "") if t.get("expires_at", 0) > time.time() + margin else ""

    def _relogin_platform(self) -> str:
        if not self.conf.get("email") or not self.conf.get("password"):
            raise PlatformError(f"平台「{self.name}」没配账号密码（config/secrets.ini 的 [platform.{self.name}]）")
        for attempt in range(1, NET_TRIES + 1):
            try:
                token, ttl = self._login()
                break
            except PlatformError as e:
                # 各平台 _login 把网络错误包成「连不上平台」，原始异常在 __cause__；登录重发无害
                if not isinstance(e.__cause__, requests.RequestException) or attempt == NET_TRIES:
                    raise
                self._net_wait(attempt, "登录", e.__cause__)
        with _tokens_lock:
            entry = {"token": token, "owner": self._owner(), "expires_at": int(time.time() + (ttl or 86400)),
                     "ttl": ttl or 86400, "login_at": time.strftime("%Y-%m-%d %H:%M:%S")}
            node = _node()
            if node is not None:
                node["tokens"][self.name] = entry      # 成员机上：新 token 只放内存，不写盘
            else:
                data = _read_tokens()
                data[self.name] = entry
                tmp = TOKENS.with_suffix(".tmp")
                tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
                os.replace(tmp, TOKENS)
        self._token = token
        return token

    def request(self, method: str, path: str, idempotent=None, **kw):
        """带 token 调平台接口，返回拆好的数据。token 没有/过期先登录；回 401 先看别的进程是不是已经换了
        新 token，没有再用密码重新登录，然后重试一次。
        idempotent：重发无害的请求（不给就是 GET/HEAD 算），网络错误、超时都重试；其它的只在连接没建立时重试，
        读超时不重发（平台可能已经处理了，重发会重复建号）"""
        token = self._token or self._saved_token() or self._relogin_platform()
        resp = self._send(method, path, token, idempotent=idempotent, **kw)
        if resp.status_code == 401:
            newer = self._saved_token()
            token = newer if newer and newer != token else self._relogin_platform()
            resp = self._send(method, path, token, idempotent=idempotent, **kw)
        self._token = token
        return self._unwrap(resp)

    def _send(self, method, path, token, idempotent=None, **kw):
        headers = {"Authorization": f"Bearer {token}", **kw.pop("headers", {})}
        if idempotent is None:
            idempotent = method.upper() in ("GET", "HEAD")
        for attempt in range(1, NET_TRIES + 1):
            try:
                return self.session.request(method, self.base_url + path, headers=headers, timeout=TIMEOUT, **kw)
            except requests.RequestException as e:
                # 11-16「S2 失败：连不上平台「S2」：ReadTimeout」：平台偶发慢，重试
                safe = idempotent or isinstance(e, requests.exceptions.ConnectTimeout)
                if not safe or attempt == NET_TRIES:
                    raise PlatformError(f"连不上平台「{self.name}」：{type(e).__name__}"
                                        + (f"（试了 {attempt} 次）" if attempt > 1 else "")) from e
                self._net_wait(attempt, f"{method} {path}", e)

    def _net_wait(self, attempt, what, e):
        wait = NET_WAIT * attempt
        msg = f"平台「{self.name}」{what} 网络出错（{type(e).__name__}），{wait} 秒后重试（第 {attempt + 1}/{NET_TRIES} 次）"
        if self.ctx:
            self.ctx.log(msg)
            self.ctx.sleep(wait, wait)   # 等的时候能响应取消
        else:
            print(msg, flush=True)
            time.sleep(wait)

    # ---------- 平台上的号 ----------

    def list_accounts(self) -> list[AccountStatus]:
        raise NotImplementedError

    def find_account(self, email: str):
        """按邮箱找平台上的号，没有返回 None"""
        raise NotImplementedError

    def onboard(self, ctx, email: str, opts: dict) -> AccountStatus:
        raise NotImplementedError

    def relogin(self, ctx, acc: AccountStatus) -> AccountStatus:
        raise NotImplementedError

    @staticmethod
    def authorize(ctx, auth_url: str) -> str:
        """在身份浏览器里把 Claude Code 授权链接换成 code#state（平台给链接、我们回填 code 的上架方式都用它）。
        hCaptcha 按脚本弹框里的「hCaptcha 走打码」勾选项（没这个参数的脚本默认直接打码）。
        脚本把 ctx.oauth_code_mode 设成 "click" 时（上架子脚本 team_onboard，2026-11-30 用户定：
        「直接url打开点击操作 出图片再走打码」）：先在浏览器里打开授权链接点「Authorize」（oauth_click.py），
        弹了选图题或者页面点不了，再走打码平台出码 + 直接发授权请求"""
        mode = getattr(ctx, "oauth_code_mode", "browser")
        if mode == "sk":
            return claude_web.oauth_authorize_sk(ctx.page, ctx.log, auth_url, ctx.get("org_uuid", ""), ctx.name)
        org, sleep = ctx.get("org_uuid", ""), lambda s: ctx.sleep(s, s)
        if mode == "click":
            import oauth_click
            try:
                return oauth_click.authorize(ctx, auth_url, org)
            except oauth_click.Fallback as e:
                ctx.log(f"点界面授权没走通：{e}。改走打码平台出码（0.1 元）")
            code = claude_web.oauth_authorize(ctx.page, ctx.log, sleep, auth_url, org, hc_nocaptcha=True)
            oauth_click.leave_consent_page(ctx, auth_url, code)
            return code
        return claude_web.oauth_authorize(ctx.page, ctx.log, sleep, auth_url, org,
                                          hc_nocaptcha=ctx.param("hc_nocaptcha", True))
