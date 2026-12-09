"""取信接口：按邮箱拿最新一封邮件，解析 claude.ai 的 magic link。

接口（2026-11-30 用户给的）：GET https://panel.amumu.website:18088/api/v1/mailbox/<邮箱>/latest?wait=<秒>
- 带 wait 参数不用鉴权（不带 wait 回 401 unauthorized）。
- 长轮询：邮箱里有邮件马上返回；没有就最多等 wait 秒，等不到回 404 {"error": "no message"}。
- 本机直连，不走代理（和 claude_web.mailbox_latest 一样）。
- 真直连（2026-12-01 用户：「取信走直连」）：v2rayN 开着 TUN 模式（xray_tun 网卡抢了默认路由）时，光是不设代理
  请求还是会被 TUN 接走、从代理服务器出去。所以把连接绑在物理网卡的地址上发（_direct_ip 自动找：有网关的那条默认路由
  所在的网卡），绑了就不经过 TUN。找不到 / 绑不上就退回不绑。也可以在配置里写死：[mailbox] bind = 192.168.1.2

接口地址可以在 config/secrets.ini 里改（可选）：
    [mailbox]
    url = https://panel.amumu.website:18088/api/v1/mailbox/{email}/latest

旧的 47.251.121.206 取信接口仍由注册脚本自己用，这里不动它。
"""

import re
import subprocess
import time
from urllib.parse import quote

import requests
from requests.adapters import HTTPAdapter

import secrets_store

DEFAULT_URL = "https://panel.amumu.website:18088/api/v1/mailbox/{email}/latest"
MAX_WAIT = 50   # 用户给的用法是 wait=50
RETRIES = 2     # 连不上 / 超时时再试几次
MAGIC_LINK_RE = re.compile(r"https://claude\.ai/magic-link#[^\s)\"'<>]+")


class MailboxError(RuntimeError):
    pass


class _BoundAdapter(HTTPAdapter):
    """从指定的本机地址发起连接（绑在物理网卡上，绕开 TUN）"""

    def __init__(self, ip: str):
        self._ip = ip
        super().__init__()

    def init_poolmanager(self, *args, **kwargs):
        kwargs["source_address"] = (self._ip, 0)
        return super().init_poolmanager(*args, **kwargs)


_direct = {"at": 0.0, "ip": ""}


def _direct_ip() -> str:
    """物理网卡的本机地址：默认路由里网关不是 On-link 的那条（TUN 的默认路由网关是 On-link）。找不到返回 ''。
    结果记 5 分钟（网络可能会变）"""
    fixed = (secrets_store.get("mailbox", "bind") or "").strip()
    if fixed:
        return "" if fixed.lower() in ("0", "off", "no", "false") else fixed
    if time.monotonic() - _direct["at"] < 300 and _direct["at"]:
        return _direct["ip"]
    ip = ""
    try:
        out = subprocess.run(["route", "print", "-4", "0.0.0.0"], capture_output=True, text=True, timeout=10,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        rows = [m.groups() for m in re.finditer(
            r"^\s*0\.0\.0\.0\s+0\.0\.0\.0\s+(\d+\.\d+\.\d+\.\d+)\s+(\d+\.\d+\.\d+\.\d+)\s+(\d+)\s*$", out, re.M)]
        if rows:
            ip = min(rows, key=lambda r: int(r[2]))[1]
    except (OSError, subprocess.SubprocessError):
        pass
    _direct.update(at=time.monotonic(), ip=ip)
    return ip


def _get(url: str, params: dict, timeout: float):
    """直连发一次 GET：能绑物理网卡就绑；绑不上（地址不对、网卡没了）退回不绑"""
    ip = _direct_ip()
    if ip:
        s = requests.Session()
        s.trust_env = False
        s.mount("https://", _BoundAdapter(ip))
        s.mount("http://", _BoundAdapter(ip))
        try:
            return s.get(url, params=params, timeout=timeout)
        except requests.ConnectionError as e:
            if isinstance(e, requests.exceptions.ReadTimeout) or "10049" not in str(e) and "assign requested" not in str(e):
                raise
            _direct.update(at=time.monotonic(), ip="")      # 这个地址绑不了：这 5 分钟不再绑
        finally:
            s.close()
    return requests.get(url, params=params, timeout=timeout, proxies={"http": None, "https": None})


def latest(email: str, wait: int = 0):
    """最新一封邮件（接口原样的 JSON）；没有邮件返回 None。
    wait = 邮箱里没有邮件时最多等几秒（长轮询，接口上限按 50 用）；0 = 看一眼就回。接口出错抛 MailboxError"""
    wait = max(0, min(int(wait), MAX_WAIT))
    url = (secrets_store.get("mailbox", "url") or DEFAULT_URL).format(email=quote(email, safe="@._-"))
    # 接口偶尔会有一次不回（12-01 16:26 一次 ReadTimeout，前后几十次都是 1 秒内回，整条流程因为这一次停了）：
    # 连不上 / 超时再试两次，三次都不行才算不通
    for attempt in range(RETRIES + 1):
        try:
            r = _get(url, {"wait": wait}, wait + 15)
            break
        except requests.RequestException as e:
            if attempt >= RETRIES:
                raise MailboxError(f"取信接口连不上（连试 {RETRIES + 1} 次）：{type(e).__name__}") from e
            time.sleep(2)
    if r.status_code == 404:
        return None
    if r.status_code in (401, 403):
        raise MailboxError(f"取信接口鉴权失败（{r.status_code}）：{r.text[:200]}")
    if r.status_code != 200:
        raise MailboxError(f"取信接口返回 {r.status_code}：{r.text[:200]}")
    try:
        return r.json()
    except ValueError as e:
        raise MailboxError(f"取信接口返回的不是 JSON：{r.text[:200]}") from e


def mail_id(mail):
    """用来判断「是不是新的一封」的标识；没有邮件是 None"""
    if not isinstance(mail, dict):
        return None
    return mail.get("id") or mail.get("message_id") or mail.get("received_at") or mail.get("date")


def _texts(value):
    """把邮件 JSON 里所有字符串都翻出来（正文可能在 body.text / body.html / text / html，不同接口不一样）"""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _texts(v)
    elif isinstance(value, list):
        for v in value:
            yield from _texts(v)


def magic_link(mail):
    """从邮件里找 claude.ai 的 magic link，没有返回 None"""
    for text in _texts(mail):
        m = MAGIC_LINK_RE.search(text.replace("&amp;", "&"))
        if m:
            return m.group(0)
    return None


def wait_magic_link(email: str, before_id, sleep, log, budget: float = 150) -> str:
    """轮询邮箱，等一封比 before_id 新、带 magic link 的邮件，返回链接。sleep(秒) 由调用方给（能响应取消）"""
    log("等邮箱收 magic link…")
    t0 = time.monotonic()
    while (left := budget - (time.monotonic() - t0)) > 0:
        sleep(1)   # 顺带响应取消
        # 邮箱是空的时候接口自己会等（长轮询）；已经有旧邮件时它马上返回，所以每轮只短等一下再看
        mail = latest(email, wait=min(10, int(left)) if before_id is None else 2)
        if mail is None or mail_id(mail) == before_id:
            if before_id is not None:
                sleep(2)
            continue
        link = magic_link(mail)
        if link:
            log(f"收到 magic link（{time.monotonic() - t0:.0f}s）")
            return link
    raise MailboxError(f"{budget:.0f}s 内没收到新的 magic link 邮件")
