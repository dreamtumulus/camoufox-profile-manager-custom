"""SSO 登录前的「闸」：新成员走到登录页、马上要点「Continue with SSO」时先停下，等那边做完一件事再点。
团队轮换用它（12-07 用户：「踢人流程优化一下 到登录页面点击SSO前 才踢人」）：用满的成员不马上踢，等补上来的新成员
走到点 SSO 这一步，管理员才把用满的那个踢掉、腾出席位，新成员接着点 SSO 进团队。新成员在这之前出了问题（弹选图题、被封…）
就换下一个，用满的那个不会白踢；一个新成员都上不来，用满的就一直不踢（和收尾不踢一样）。

两边不在一个进程里（新成员的脚本在它自己的浏览器进程里跑，踢人在管理员的浏览器里跑、由面板里的轮换调度），
靠 logs/sso_gate/ 下的文件对表（和 team_join 的「入队请求同一时刻发」一样的办法）：
    <闸>.ready  新成员写：我到了、停在点 SSO 之前
    <闸>.go     调度那边写：可以点了（内容是一句说明，比如踢了谁）
    <闸>.stop   调度那边写：别点了（内容是原因，比如踢人没成）；新成员这一步按失败处理、报错里带 STOP_MARK
新成员这一边：wait(ctx, 闸)（login_sso.start_sso 点按钮之前调）。调度那一边：Watcher(闸, 回调)，回调返回 (能不能点, 一句说明)。
"""

import re
import threading
import time
from pathlib import Path

GATE_DIR = Path(__file__).resolve().parent.parent / "logs" / "sso_gate"
STOP_MARK = "没让点 SSO"     # 新成员这一步因为闸没放行而失败时，报错里带这几个字（team_members_join 认它）
WAIT = 240                   # 新成员在闸前最多等这么久（踢一个人一般 10~30 秒）
POLL = 0.3


def token(*parts) -> str:
    """一个闸的名字：几段拼起来、只留文件名能用的字符，再带上时刻（同一个成员前后几次各是各的）"""
    text = "-".join(str(p) for p in parts if p) + "-" + time.strftime("%m%d%H%M%S")
    return re.sub(r"[^A-Za-z0-9._@-]", "_", text)[:150]


def _path(gate: str, kind: str) -> Path:
    return GATE_DIR / f"{gate}.{kind}"


def wait(ctx, gate: str) -> str:
    """新成员这一边：登记「我到了」，等放行。放行返回那句说明；不放行或等太久抛 RuntimeError（带 STOP_MARK）。
    用 ctx.sleep 等，任务被取消时照常停下"""
    GATE_DIR.mkdir(parents=True, exist_ok=True)
    _path(gate, "ready").write_text(f"{time.time():.3f}", "utf-8")
    ctx.log("到点「Continue with SSO」这一步了：先停下，等管理员把用满的成员踢掉、腾出席位再点")
    started = time.monotonic()
    while time.monotonic() - started < WAIT:
        for kind in ("go", "stop"):
            path = _path(gate, kind)
            if path.exists():
                try:
                    said = path.read_text("utf-8").strip()
                except OSError:
                    continue
                if kind == "stop":
                    raise RuntimeError(f"{STOP_MARK}：{said or '调度那边叫停'}")
                ctx.log(f"可以点 SSO 了（等了 {time.monotonic() - started:.0f} 秒）" + (f"：{said}" if said else ""))
                return said
        ctx.sleep(POLL, POLL)
    raise RuntimeError(f"{STOP_MARK}：在点 SSO 之前等了 {WAIT} 秒，没等到放行（调度那边没回音）")


def cleanup(gate: str) -> None:
    for kind in ("ready", "go", "stop"):
        try:
            _path(gate, kind).unlink(missing_ok=True)
        except OSError:
            pass


class Watcher:
    """调度那一边：后台线程盯着这个闸，新成员一登记「我到了」就调 on_ready()（返回 (能不能点, 一句说明)），写 go / stop。
    只回一次。stop() 停掉线程、清掉文件（新成员这一步做完了就调，不管成没成）"""

    def __init__(self, gate: str, on_ready, log=None):
        self.gate, self.on_ready, self.log = gate, on_ready, log or (lambda text: None)
        self.answered = None          # 回过的话：(能不能点, 说明)
        self._stop = threading.Event()
        GATE_DIR.mkdir(parents=True, exist_ok=True)
        cleanup(gate)
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"sso-gate-{gate[:20]}")
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            if _path(self.gate, "ready").exists():
                try:
                    ok, said = self.on_ready()
                except BaseException as e:        # 回调出意外（包括被取消）：不放行，说清楚
                    ok, said = False, f"腾席位时出错：{type(e).__name__} {str(e)[:120]}"
                self.answered = (bool(ok), str(said or ""))
                _path(self.gate, "go" if ok else "stop").write_text(str(said or ""), "utf-8")
                return
            self._stop.wait(POLL)

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        cleanup(self.gate)
