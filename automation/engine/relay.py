"""本地自动重试中转：浏览器 → 127.0.0.1 中转 → 身份的 HTTP 代理网关。

代理网关偶尔会直接拒绝（0.1 秒内回 "404 NOTOK"，请求根本没到目标网站），
浏览器收到就报 NS_ERROR_UNKNOWN_HOST。中转遇到这种失败就重新连一次网关，浏览器感知不到。

HTTPS 走 CONNECT 隧道：中转只原样转发加密后的字节，不解密，TLS 指纹、请求头、
出口 IP 都和浏览器直连代理时一样；域名也原样交给代理，在出口那边解析。

顺带记流量（代理按流量计费）：上下行总字节和每个目标域名的字节，traffic_kb() 给脚本记日志用，
浏览器关闭时的统计行里也会打出来。加密隧道里看不到具体网址，只能按域名分。

有些地址不走代理、本机直连（DIRECT_HOSTS），直连的流量单独记，不算进 traffic_kb()：
- Firefox 自己在后台下的视频插件（Widevine 约 22MB、OpenH264 约 0.5MB），只有 Google / 思科的 CDN 看得到本机 IP；
- hCaptcha 的纯静态文件（hsw.js、hcaptcha.html、api.js，每号约 1.15MB，所有人拿到的都一样）。
  hCaptcha 按 IP 打分的接口（api.hcaptcha.com、*.w.hcaptcha.com）和 Cloudflare 验证（challenges.cloudflare.com，
  静态脚本和打分请求同一个域名、分不开）必须照旧走代理：走本地 = 所有号共用一个国内 IP，还和 claude.ai 看到的
  代理 IP 对不上。
"""

import asyncio
import base64
import socket
import ssl
import threading
from urllib.parse import unquote, urlsplit

from identity_store import mask_proxy, proxy_options

ATTEMPTS = 7                     # 第一次 + 最多重试 6 次
# 每次重试前等多久（秒），合计约 7.4 秒。11-16 查到网关一次抽风常持续几秒，原来 0.15/0.3/0.6 共约 1 秒，
# 全落在故障期里（js.hcaptcha.com 4 次全失败 → 浏览器报 NS_ERROR_DOM_NETWORK_ERR），所以拉长
BACKOFF = (0.3, 0.6, 1.0, 1.5, 2.0, 2.0)
RETRY_BUDGET = 25                # 一个连接重试的总时长上限（秒）：网关真挂了（连接超时）不至于每个请求干等几分钟
CONNECT_TIMEOUT = 15             # 连网关
RESPONSE_TIMEOUT = 30            # 等网关回应；等这么久说明不是"秒拒"，不再重试
RETRY_CONNECT_STATUS = {404, 500, 502, 503, 504}
# 本机直连的地址（2026-10-28 测过国内直连都通）。
# Widevine 的备用地址 www.google.com 国内直连不通，照旧走代理（主地址直连通了，基本用不到它）。
# hCaptcha 静态域名：副本对照实验里弹题率没变（直连 1/4、照旧 1/5），每号代理流量 2.66MB → 1.5MB。
# 别用"把这些文件预先拷进新号缓存"代替：试过，hCaptcha 看得出全新浏览器却有缓存，4 个号 3 个弹题。
DIRECT_HOSTS = {"edgedl.me.gvt1.com", "ciscobinary.openh264.org"}   # Firefox 视频插件
# hCaptcha 静态文件（newassets.hcaptcha.com、js.hcaptcha.com）10-28 改回走代理：直连让 hCaptcha
# 看到"静态文件走国内 IP、打分走美国 IP"不一致，弹题率升高（曾 7%→22%，12:20 整体收紧后更糟），
# 省 ~1.15MB/号不如少丢号划算。要再省流量等弹题率稳定了再议。

_RELAYS = []
# 暂时不放行的域名（hold() / release()）：带着任务启动浏览器时，Playwright 要等恢复出来的 claude.ai 页面
# 加载完才返回，期间经代理下 6MB 前端 JS（assets-proxy），代理慢时任务干等几分钟。启动期间直接回 502，
# 页面只剩 HTML，脚本本来就只用 HTML（请求头、页面内 fetch、hCaptcha），启动完就放开。见 launch_identity.main
_HELD = set()
_held = [0]   # 拦下的连接数


def hold(hosts) -> None:
    _HELD.update(h.lower() for h in hosts)


def release() -> int:
    """放开 hold() 拦的域名，返回期间拦下了几个连接"""
    _HELD.clear()
    return _held[0]


class RetryRelay:
    def __init__(self, upstream_url: str):
        parts = urlsplit(upstream_url)
        self.upstream = mask_proxy(upstream_url)
        self.host, self.port = parts.hostname, parts.port
        # https:// 代理 = 和网关之间套一层 TLS。明文 CONNECT 里的域名（accounts.google.com、facebook 等）
        # 会被国内线路看到直接 RST（11-13 实测：同一代理在美国服务器上通、本机 reset）；套 TLS 后就看不到了。
        # 网关证书和域名/IP 对不上，所以不校验证书——这层只是为了遮住 CONNECT，
        # 和网站之间的 TLS 仍是浏览器在隧道里端到端做的，不受影响。
        self.ssl = None
        if parts.scheme == "https":
            self.ssl = ssl.create_default_context()
            self.ssl.check_hostname = False
            self.ssl.verify_mode = ssl.CERT_NONE
        self.auth = b""
        if parts.username:
            token = base64.b64encode(f"{unquote(parts.username)}:{unquote(parts.password or '')}".encode()).decode()
            self.auth = f"Proxy-Authorization: Basic {token}\r\n".encode()
        self.stats = {"connections": 0, "retries": 0, "recovered": 0, "failed": 0, "up": 0, "down": 0, "direct": 0}
        self.reasons = {}   # 网关失败原因 -> 次数
        self.hosts = {}   # 目标域名 -> [连接数, 字节数]
        self.local_port = None

    def start(self) -> int:
        """在后台线程里起中转，返回本地端口"""
        ready = threading.Event()

        def serve():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            loop.set_exception_handler(_quiet_on_exit)
            # 自己监听、自己 accept，不用 asyncio.start_server：Windows 上它一遇到 accept 出错
            # （WinError 64，对方连上马上又断开时就会出，比如浏览器刷新页面一下子掐掉一批连接）就把监听口关了、再也不开，
            # 之后浏览器的每个请求都是 NS_ERROR_PROXY_CONNECTION_REFUSED，页面卡死到重启浏览器为止。
            # 2026-12-03 查到的：管理员走代理时付款页刷新卡住（12-02 uh8e0r.lol、12-03 yyn959hk.site）、
            # 订阅后过渡页不跳（12-03 pgy4iy.christmas）都是它；用 3000 次「连上就重置」能稳定复现。
            listener = self._listen(0)
            self.local_port = listener.getsockname()[1]
            loop.create_task(self._accept_loop(listener))
            ready.set()
            loop.run_forever()

        threading.Thread(target=serve, daemon=True, name="proxy-relay").start()
        if not ready.wait(10):
            raise RuntimeError("本地代理中转没能启动")
        return self.local_port

    @staticmethod
    def _listen(port: int):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", port))
        sock.listen(256)
        sock.setblocking(False)
        return sock

    async def _accept_loop(self, listener):
        """一直接连接。accept 出错不算事，接着接；监听口真坏了就在原来的端口上重新开一个"""
        loop = asyncio.get_running_loop()
        tasks = set()                      # 留着引用，不然连接处理到一半会被回收
        while True:
            try:
                conn, _ = await loop.sock_accept(listener)
            except asyncio.CancelledError:
                raise
            except OSError:
                self.stats["accept_errors"] = self.stats.get("accept_errors", 0) + 1
                if listener.fileno() == -1:
                    try:
                        listener = self._listen(self.local_port)
                    except OSError:
                        await asyncio.sleep(0.2)
                else:
                    await asyncio.sleep(0.01)
                continue
            task = loop.create_task(self._serve(conn))
            tasks.add(task)
            task.add_done_callback(tasks.discard)

    async def _serve(self, conn):
        try:
            conn.setblocking(False)
            reader, writer = await asyncio.open_connection(sock=conn)
        except Exception:
            conn.close()
            return
        await self._handle(reader, writer)

    def summary(self) -> str:
        s = self.stats
        top = sorted(self.hosts.items(), key=lambda kv: -kv[1][1])[:5]
        top_s = "，".join(f"{h} {n // 1024}KB" for h, (_, n) in top)
        direct = f"；不走代理直连 {s['direct'] // 1024}KB" if s["direct"] else ""
        reasons = f"；网关失败原因：{_count_text(self.reasons)}" if self.reasons else ""
        return (f"代理中转统计：共 {s['connections']} 个连接，重试 {s['retries']} 次，重试后成功 {s['recovered']} 个、"
                f"仍失败 {s['failed']} 个；流量 上行 {s['up'] // 1024}KB 下行 {s['down'] // 1024}KB（最多的：{top_s}）"
                f"{direct}{reasons}")

    async def _handle(self, reader, writer):
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 60)
            if head.split(b" ", 1)[0].upper() == b"CONNECT":
                await self._tunnel(head, reader, writer)
            else:
                await self._forward(head, reader, writer)
        except Exception:
            pass
        finally:
            writer.close()

    def _upstream_head(self, head: bytes, close: bool = False) -> bytes:
        """加上代理认证；明文 HTTP 请求改成用完就关的连接（这两个是逐跳头，代理不会转给网站）"""
        drop = (b"proxy-authorization:",) + ((b"connection:", b"proxy-connection:") if close else ())
        lines = [l for l in head[:-4].split(b"\r\n") if not l.lower().startswith(drop)]
        return b"\r\n".join(lines) + b"\r\n" + self.auth + (b"Connection: close\r\n" if close else b"") + b"\r\n"

    def _why(self, reason: str, why: list) -> None:
        """记一次网关失败的原因：这个连接的明细（失败时打日志）+ 整个中转的计数（统计行里打）"""
        why.append(reason)
        self.reasons[reason] = self.reasons.get(reason, 0) + 1

    async def _open_upstream(self, request: bytes, is_connect: bool):
        """连网关发请求，返回 (reader, writer, 响应头, 失败原因列表)；网关秒拒或连不上就重试。失败时 reader 为 None。
        原因记网关回的状态行（如「404 NOTOK」「502 Bad Gateway」）或连接层的情况（连不上 / 断开 / 超时），
        好看出是哪种拒绝（11-16 用户要求）"""
        last = None
        why = []
        started = asyncio.get_running_loop().time()
        for attempt in range(ATTEMPTS):
            if attempt:
                if asyncio.get_running_loop().time() - started > RETRY_BUDGET:
                    break
                self.stats["retries"] += 1
                await asyncio.sleep(BACKOFF[min(attempt - 1, len(BACKOFF) - 1)])
            try:
                ur, uw = await asyncio.wait_for(asyncio.open_connection(self.host, self.port, ssl=self.ssl),
                                                CONNECT_TIMEOUT)
            except asyncio.TimeoutError:
                self._why("连网关超时", why)
                continue
            except OSError as e:
                self._why(f"连不上网关({type(e).__name__})", why)
                continue
            try:
                uw.write(request)
                await uw.drain()
                resp = await asyncio.wait_for(ur.readuntil(b"\r\n\r\n"), RESPONSE_TIMEOUT)
            except asyncio.TimeoutError:
                uw.close()
                self._why(f"网关 {RESPONSE_TIMEOUT}s 没回应", why)
                break
            except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError) as e:
                uw.close()  # 网关直接断开
                self._why(f"网关断开({type(e).__name__})", why)
                continue
            status_line = resp.split(b"\r\n", 1)[0]
            parts = status_line.split(b" ", 2)
            status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
            # CONNECT 只要没建成隧道就是网关的问题；明文请求只认网关特有的 NOTOK，免得把网站自己的 404 当失败
            if (status in RETRY_CONNECT_STATUS) if is_connect else (b"NOTOK" in status_line):
                uw.close()
                last = resp
                self._why(b" ".join(parts[1:]).decode(errors="replace")[:40] or "空状态行", why)
                continue
            if why:
                self.stats["recovered"] += 1
            return ur, uw, resp, why
        self.stats["failed"] += 1
        return None, None, last, why

    async def _tunnel(self, head, reader, writer):
        self.stats["connections"] += 1
        host, _, port = head.split(b" ", 2)[1].decode(errors="replace").rpartition(":")
        if host.lower() in _HELD:
            _held[0] += 1
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            return
        if host.lower() in DIRECT_HOSTS:
            await self._tunnel_direct(host, port, reader, writer)
            return
        counter = self.hosts.setdefault(host, [0, 0])
        counter[0] += 1
        ur, uw, resp, why = await self._open_upstream(self._upstream_head(head), is_connect=True)
        if ur is None:
            target = head.split(b" ", 2)[1].decode(errors="replace")
            print(f"代理中转：{target} 重试 {len(why) - 1} 次后仍失败（网关：{_count_text(why)}）", flush=True)
            writer.write(resp or b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            return
        writer.write(resp)
        await writer.drain()
        await asyncio.gather(_pipe(reader, uw, self.stats, "up", counter), _pipe(ur, writer, self.stats, "down", counter))
        uw.close()

    async def _tunnel_direct(self, host, port, reader, writer):
        """不经代理，直接连目标建隧道；连不上就回 502（浏览器会换备用地址或下次再下）"""
        try:
            ur, uw = await asyncio.wait_for(asyncio.open_connection(host, int(port or 443)), CONNECT_TIMEOUT)
        except (OSError, ValueError, asyncio.TimeoutError) as e:
            print(f"代理中转：直连 {host}:{port} 失败（{type(e).__name__}）", flush=True)
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            return
        writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        await writer.drain()
        counter = [0, 0]   # 直连的不进 hosts（那是代理流量的明细）
        await asyncio.gather(_pipe(reader, uw, self.stats, "direct", counter), _pipe(ur, writer, self.stats, "direct", counter))
        uw.close()

    async def _forward(self, head, reader, writer):
        """明文 HTTP 请求（http:// 网址，很少见）：一个连接只转一个请求"""
        self.stats["connections"] += 1
        body = b""
        for line in head.split(b"\r\n"):
            if line.lower().startswith(b"content-length:"):
                body = await reader.readexactly(int(line.split(b":", 1)[1]))
        ur, uw, resp, why = await self._open_upstream(self._upstream_head(head, close=True) + body, is_connect=False)
        if ur is None:
            print(f"代理中转：明文请求重试 {len(why) - 1} 次后仍失败（网关：{_count_text(why)}）", flush=True)
            writer.write(resp or b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            return
        writer.write(resp)
        await writer.drain()
        await _pipe(ur, writer, self.stats, "down", self.hosts.setdefault("(明文 http)", [0, 0]))
        uw.close()


def _count_text(items) -> str:
    """原因列表或 {原因: 次数} → 「404 NOTOK×3，网关断开(ConnectionResetError)×1」，次数多的在前"""
    counts = dict(items) if isinstance(items, dict) else {}
    if not isinstance(items, dict):
        for r in items:
            counts[r] = counts.get(r, 0) + 1
    return "，".join(f"{r}×{n}" for r, n in sorted(counts.items(), key=lambda kv: -kv[1])) or "无记录"


def _quiet_on_exit(loop, context):
    """浏览器关闭、进程退出时还挂着的连接会报 "Task was destroyed but it is pending"，不是问题，不写进日志"""
    if "destroyed but it is pending" in str(context.get("message", "")):
        return
    # accept 时对方已经断开（WinError 64）：_accept_loop 已经接着接了，asyncio 内部那个协程还会再报一遍，不写进日志
    if getattr(context.get("exception"), "winerror", None) == 64:
        return
    loop.default_exception_handler(context)


async def _pipe(src, dst, stats=None, key=None, counter=None):
    """原样转发，读到对方关闭就把关闭也传过去；给了 stats 就把字节数记到 stats[key] 和 counter[1]"""
    try:
        while data := await src.read(65536):
            if stats is not None:
                stats[key] += len(data)
                counter[1] += len(data)
            dst.write(data)
            await dst.drain()
        if dst.can_write_eof():
            dst.write_eof()
    except (OSError, asyncio.IncompleteReadError):
        dst.close()


def relay_proxy(proxy_url: str) -> dict:
    """返回给浏览器用的代理参数：http / https 代理走本地自动重试中转（https 由中转连网关时套 TLS），socks5 直接用"""
    if urlsplit(proxy_url).scheme not in ("http", "https"):
        return proxy_options(proxy_url)
    relay = RetryRelay(proxy_url)
    port = relay.start()
    _RELAYS.append(relay)
    print(f"代理中转：127.0.0.1:{port} → {relay.upstream}", flush=True)
    return {"server": f"http://127.0.0.1:{port}"}


_LOCAL = {}                   # 代理地址 -> 本进程里给 Python 客户端用的中转
_local_lock = threading.Lock()


def local_proxy(proxy_url):
    """给 requests / curl_cffi 用的代理地址：https:// 代理换成本进程里的本地中转（http://127.0.0.1:端口），
    由中转和网关套 TLS，省得各个库分别处理"代理证书对不上"；其它协议原样返回。
    同一个代理地址只起一个中转，不计入 traffic_kb() 和浏览器关闭时的统计。"""
    if not proxy_url or urlsplit(proxy_url).scheme != "https":
        return proxy_url
    with _local_lock:
        relay = _LOCAL.get(proxy_url)
        if relay is None:
            relay = RetryRelay(proxy_url)
            relay.start()
            _LOCAL[proxy_url] = relay
    return f"http://127.0.0.1:{relay.local_port}"


def relay_summaries() -> list[str]:
    return [r.summary() for r in _RELAYS]


def traffic_kb() -> int:
    """本进程所有中转到目前为止经过代理的流量（上行 + 下行，KB）"""
    return sum(r.stats["up"] + r.stats["down"] for r in _RELAYS) // 1024
