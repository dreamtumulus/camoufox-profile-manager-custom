"""被动抓包：在身份的浏览器上挂监听，把它发的请求 / 收到的响应记到 logs/capture_<身份>.jsonl。

2026-12-03 用户要求「所有监听」，现在是：
    - 所有浏览器：启动器一启动完就挂（launch_identity.py），手动打开、没跑过脚本的窗口也记；
    - 所有请求：接口类（页面、xhr、fetch 等）记请求头、请求体、状态、响应内容（非文本的存 base64）；
      静态资源（js / css / 图片 / 字体等）记地址、状态、类型、大小，不存内容（一个页面几 MB 的 JS，存了没法看）；
      没有响应的请求（失败、被取消）记一条 kind=failed；事件流（SSE）等它结束后补一条 kind=stream_body；
      WebSocket 记 ws_open / ws_frame（每一帧，方向 + 内容）/ ws_close。
    - 仍然不记的：付款服务商（Stripe）的请求体和请求头（可能带卡号），响应只留状态和报错几个字段。
脚本按数据包判断用的 records / count / find / wait_for 只看接口类的记录，和原来一样；别的只写进文件。

只订阅事件、读响应内容的副本：不拦截（不用 page.route，那会停用 HTTP 缓存）、不往页面注入脚本、不代发请求，
请求照旧由浏览器自己发，TLS / 请求头 / 顺序都不变，页面感知不到。

用法（脚本里，要在打开网址之前挂）：
    import net_capture
    cap = net_capture.attach(ctx.context, ctx.name)   # 一个浏览器只挂一次，重复调用拿到同一个
    cap.mark("打开登录页")                              # 往文件里写一行分隔，方便事后按步骤找
    ctx.page.goto(url)
    rec = cap.wait_for(ctx, lambda r: "/api/auth/" in r["url"], timeout=30)   # 等某个接口返回，按数据包判断结果

监听挂上后一直有效，到浏览器关闭为止：脚本跑完、空闲时（人在窗口里手动操作）也照样记，
由启动器的任务循环顺带调 flush() 把攒下的响应写进文件（task_runner.TaskRunner.serve / tick）。

注意：脚本每次执行都会重新加载项目模块（task_runner._drop_project_modules），所以状态不能放模块全局变量里，
挂在 context 对象上（context._net_capture）。
"""

import json
import time
from collections import deque
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent / "logs"
# 只关心接口调用；图片 / 字体 / css / js 这些静态资源跳过
KEEP_TYPES = {"document", "xhr", "fetch", "websocket", "eventsource", "other"}
SKIP_HOSTS = ("nel.cloudflare.com",)   # 纯遥测：照样写进文件，只是不进脚本看的 records
BODY_MAX = 200_000
BIN_MAX = 100_000                      # 非文本的响应内容（protobuf 之类）base64 存，最多这么多字节
WS_MAX = 50_000                        # WebSocket 单帧最多存这么多
MEDIA = ("image/", "font/", "video/", "audio/")
KEEP_IN_MEMORY = 500                   # 内存里留最近这么多条，给脚本按数据包判断用
_ATTR = "_net_capture"


def capture_path(name: str) -> Path:
    safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in name)
    return OUT_DIR / f"capture_{safe}.jsonl"


PAYMENT_HOSTS = ("stripe.com", "stripe.network")
PAYMENT_KEEP = ("id", "object", "status", "livemode")
ERROR_KEEP = ("type", "code", "decline_code", "message")


def _is_payment_host(url: str) -> bool:
    from urllib.parse import urlsplit
    host = (urlsplit(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in PAYMENT_HOSTS)


def _payment_brief(data) -> dict:
    """付款服务商的响应里只留：对象 id / 类型 / 状态、报错（类型、代码、拒绝原因、说明）、要不要额外验证"""
    if not isinstance(data, dict):
        return {}
    out = {k: data[k] for k in PAYMENT_KEEP if k in data}
    for key in ("error", "last_setup_error", "last_payment_error"):
        if isinstance(data.get(key), dict):
            out[key] = {k: data[key].get(k) for k in ERROR_KEEP if data[key].get(k) is not None}
    if isinstance(data.get("next_action"), dict):
        out["next_action"] = {"type": data["next_action"].get("type")}
    return out


class Capture:
    def __init__(self, context, name: str):
        self.name = name
        self.path = capture_path(name)
        self.records = deque(maxlen=KEEP_IN_MEMORY)   # 已经写进文件的记录（不含 mark 行）
        self.count = 0                                # 一共记了几条
        self._pending = deque()                       # 回调里收到、还没读内容的响应
        self._extra = deque()                         # 只写文件的：静态资源、失败的请求、结束了的事件流
        self._streams = set()                         # 还没结束的事件流请求
        self.extra_count = 0                          # 只写文件的一共几条（含 WebSocket 帧）
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        self._write({"mark": "挂上监听", "t": time.strftime("%Y-%m-%d %H:%M:%S")})
        context.on("response", self._on_response)
        # 下面几种是 12-03 加的。哪个挂不上都不影响原来那个（脚本靠它判断结果）
        for event, handler in (("requestfailed", self._on_failed), ("requestfinished", self._on_finished),
                               ("page", self._hook_page)):
            try:
                context.on(event, handler)
            except Exception:
                pass
        try:
            for page in context.pages:
                self._hook_page(page)
        except Exception:
            pass

    # 事件回调里不能调会阻塞的接口（读响应内容），只把响应收下，等 flush 再读
    def _on_response(self, resp) -> None:
        try:
            if resp.request.resource_type in KEEP_TYPES and not any(h in resp.url for h in SKIP_HOSTS):
                self._pending.append((time.strftime("%H:%M:%S"), resp))
                if "event-stream" in resp.headers.get("content-type", ""):
                    self._streams.add(resp.request)
            else:
                self._extra.append(("static", time.strftime("%H:%M:%S"), resp))
        except Exception:
            pass

    def _on_failed(self, req) -> None:
        self._streams.discard(req)
        self._extra.append(("failed", time.strftime("%H:%M:%S"), req))

    def _on_finished(self, req) -> None:
        if req in self._streams:
            self._streams.discard(req)
            self._extra.append(("stream", time.strftime("%H:%M:%S"), req))

    def _hook_page(self, page) -> None:
        try:
            page.on("websocket", self._on_websocket)
        except Exception:
            pass

    # WebSocket：回调里拿到的都是现成数据，直接写文件
    def _on_websocket(self, ws) -> None:
        try:
            url = ws.url
            if _is_payment_host(url):
                return
            self._ws_write({"kind": "ws_open", "url": url})

            def frame(direction):
                def handler(payload):
                    rec = {"kind": "ws_frame", "url": url, "dir": direction, "len": len(payload)}
                    if isinstance(payload, (bytes, bytearray)):
                        import base64
                        rec["b64"] = base64.b64encode(bytes(payload[:WS_MAX])).decode()
                    else:
                        rec["text"] = payload[:WS_MAX]
                    self._ws_write(rec)
                return handler

            ws.on("framesent", frame("send"))
            ws.on("framereceived", frame("recv"))
            ws.on("close", lambda _ws: self._ws_write({"kind": "ws_close", "url": url}))
            ws.on("socketerror", lambda err: self._ws_write({"kind": "ws_close", "url": url, "error": str(err)[:200]}))
        except Exception:
            pass

    def _ws_write(self, rec: dict) -> None:
        try:
            self._write({"t": time.strftime("%H:%M:%S"), **rec})
            self.extra_count += 1
        except Exception:
            pass

    def _extra_record(self, kind: str, t: str, item) -> dict:
        """只写文件的记录：static（静态资源，不读内容）/ failed（没有响应的请求）/ stream（结束了的事件流，补上内容）"""
        if kind == "static":
            req, headers = item.request, item.headers
            rec = {"kind": "static", "t": t, "method": req.method, "url": item.url, "status": item.status,
                   "type": req.resource_type, "resp_ctype": headers.get("content-type", "")}
            if headers.get("content-length"):
                rec["size"] = headers["content-length"]
            return rec
        pay = _is_payment_host(item.url)
        rec = {"kind": "failed" if kind == "failed" else "stream_body", "t": t, "method": item.method, "url": item.url,
               "type": item.resource_type}
        if kind == "failed":
            rec["failure"] = str(item.failure or "")[:200]
            rec["req_headers"] = {} if pay else dict(item.headers)
            post = item.post_data
            rec["post"] = ("（付款服务商的请求体，不记录）" if post else None) if pay else post
            return rec
        resp = item.response()
        if resp is not None:
            rec["status"] = resp.status
            if not pay:
                body = resp.text()
                rec["resp_body"] = body[:BODY_MAX]
                rec["resp_truncated"] = len(body) > BODY_MAX
        return rec

    def _write(self, rec: dict) -> None:
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def mark(self, text: str) -> None:
        """写一行分隔（先把之前攒的写完，保证顺序）"""
        self.flush()
        self._write({"mark": str(text), "t": time.strftime("%Y-%m-%d %H:%M:%S")})

    def _record(self, t: str, resp) -> dict:
        req = resp.request
        ctype = resp.headers.get("content-type", "")
        rec = {"t": t, "method": req.method, "url": resp.url, "status": resp.status, "type": req.resource_type,
               "req_headers": dict(req.headers), "post": req.post_data, "resp_ctype": ctype}
        if _is_payment_host(resp.url):
            # 付款服务商（Stripe）的请求：请求体可能带卡号，一律不记；响应只留状态和报错这几个字段，够判断成没成
            rec["post"] = "（付款服务商的请求体，不记录）" if rec["post"] else None
            rec["req_headers"] = {}
            if "json" in ctype:
                try:
                    rec["resp_body"] = json.dumps(_payment_brief(json.loads(resp.text())), ensure_ascii=False)
                except Exception as e:
                    rec["resp_body_err"] = type(e).__name__
            return rec
        # 事件流（SSE）要等连接结束才读得到内容，会卡住，不读
        if "event-stream" not in ctype and ("json" in ctype or "text" in ctype or "html" in ctype):
            try:
                body = resp.text()
                rec["resp_body"] = body[:BODY_MAX]
                rec["resp_truncated"] = len(body) > BODY_MAX
            except Exception as e:
                rec["resp_body_err"] = type(e).__name__
        elif "event-stream" not in ctype and not ctype.lower().startswith(MEDIA) and req.resource_type != "websocket":
            # 非文本的响应（protobuf 之类）：base64 存一份；图片 / 字体 / 音视频不存内容
            try:
                import base64
                body = resp.body()
                rec["resp_size"] = len(body)
                if body:
                    rec["resp_body_b64"] = base64.b64encode(body[:BIN_MAX]).decode()
                    rec["resp_truncated"] = len(body) > BIN_MAX
            except Exception as e:
                rec["resp_body_err"] = type(e).__name__
        return rec

    def flush(self) -> int:
        """把攒下的响应读出内容、写进文件。返回这次写了几条。出错的那条跳过，不影响调用方"""
        done = 0
        while self._pending:
            t, resp = self._pending.popleft()
            try:
                rec = self._record(t, resp)
            except Exception:
                continue
            try:
                self._write(rec)
            except OSError:
                pass
            self.records.append(rec)
            self.count += 1
            done += 1
        # 只写文件的那些（静态资源、失败的请求、事件流的内容）：不进 records / count，脚本看到的和原来一样
        while self._extra:
            kind, t, item = self._extra.popleft()
            try:
                self._write(self._extra_record(kind, t, item))
                self.extra_count += 1
            except Exception:
                continue
        return done

    def find(self, match, since: int = 0):
        """内存里最近的记录中，第 since 条（按 count 计）之后第一条 match(rec) 为真的；没有返回 None"""
        self.flush()
        start = self.count - len(self.records)
        for i, rec in enumerate(self.records, start):
            if i >= since and match(rec):
                return rec
        return None

    def wait_for(self, ctx, match, timeout: float = 30, since: int = None, check=None):
        """等到出现一条 match(rec) 为真的记录并返回它；超时返回 None。
        since 默认是调用这一刻的 count（只看之后的）；要包含刚才那次点击引发的请求，就在点击前先记下 cap.count 传进来"""
        since = self.count + len(self._pending) if since is None else since
        deadline = time.monotonic() + timeout
        while True:
            rec = self.find(match, since)
            if rec or time.monotonic() > deadline:
                return rec
            if check is not None:
                check()          # 等的时候顺带检查（比如弹没弹图片验证），有情况由它抛异常
            ctx.sleep(0.3, 0.4)


def get(context):
    """这个浏览器上已经挂着的监听；没挂过返回 None"""
    return getattr(context, _ATTR, None)


def attach(context, name: str) -> Capture:
    """挂监听（幂等：一个浏览器只挂一次）"""
    cap = get(context)
    if cap is None:
        cap = Capture(context, name)
        setattr(context, _ATTR, cap)
    return cap


def flush_if_attached(context) -> None:
    """启动器的任务循环里顺带调：挂了监听就把攒下的写进文件；任何错误都吞掉，不能连累任务循环"""
    cap = getattr(context, _ATTR, None)
    if cap is not None:
        try:
            cap.flush()
        except Exception:
            pass
