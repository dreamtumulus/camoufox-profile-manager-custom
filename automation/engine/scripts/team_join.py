"""成员加入团队：在邀请链接页面（Join <团队名>）点「Join team」，按数据包确认加入成功，并读出分到的席位。

给流程调用的子脚本，不写 TITLE，所以不出现在面板下拉框里。接在「登录 → 打开邀请链接」后面（页面在 claude.ai/join/…）。
成员登录后不做「同意条款建账号」那一屏，直接跳邀请链接（2026-11-30 用户定的）。

数据包（2026-11-30 抓的）：
    打开邀请链接      POST /api/organizations/invite_link_preview   → {"valid": true, "organization_name": "…"}
    点 Join team      POST /api/organizations/join_via_link          请求体带邀请 token 和一个 hCaptcha 码
                                                                    → {"status": "approved", "organization_uuid": "<团队>"}
                      直接通过，不用管理员批准。请求里带 hCaptcha，所以这一步也可能弹图片验证（弹了按「跳过这个身份」报出去）
    随后页面刷新      GET /edge-api/bootstrap/<团队>/app_start       里面 "seat_tier": "team_tier_1" = 分到了高级席位
    团队同时开了高级和标准两种席位时，加入的人分到哪一种是 Claude 那边定的，脚本控制不了，只负责读出来记下；
    标准席位在这个字段里叫什么还没见过（没有实际开过标准席位），所以席位名原样记，不是空 / unassigned 就算有席位。
加入后页面到 /onboarding（推荐装桌面应用那一屏），到这里成员的准备工作就完成了，不再往下点。
结果写进这个身份的账号配置：team_org / team_seat / team_joined_at（面板「账号」里能看到，流程脚本也从这里读）。
"""

import json
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

import captcha_guard
import human
import net_capture
from identity_store import load_account, save_account

AUTO_OPEN = False
PARAMS = [
    {"name": "org", "label": "要加入的团队的组织 ID（留空不核对）", "type": "text", "default": ""},
    # 测试用（12-01 用户：「在入队的那个请求 你让他们在同一秒发送 看看到期时间是否一致」）：同一批的几个成员用同一个 sync_key，
    # 入队请求发出去之前先扣住，等 sync_n 个都到齐了再一起放行
    {"name": "sync_key", "label": "（测试）同一批成员的入队请求一起发：这一批的标记", "type": "text", "default": ""},
    {"name": "sync_n", "label": "（测试）这一批几个人", "type": "int", "default": 0, "min": 0},
]

BUTTON = "Join team"
JOIN_API = "/api/organizations/join_via_link"
PREVIEW_API = "/api/organizations/invite_link_preview"
WAIT_JOIN = 90
# 加入接口偶尔返回 400 missing_client_attestation（请求里带的 hCaptcha 码没被认；11-30 anthonyjenkins427@uqf3u.cfd 遇到，
# 页面停在邀请页、多出一个 Reload 按钮）。重新加载邀请页再点一次就过了，所以自动重试这么多次
RETRY_CODE = "missing_client_attestation"
JOIN_RETRIES = 1      # 12-01 用户定：hCaptcha 没出码就刷新一次页面（原来是重来 2 次）
NO_SEAT = ("", "null", "none", "unassigned")
SYNC_DIR = Path(__file__).resolve().parent.parent / "logs" / "join_sync"
SYNC_WAIT = 45        # 扣住请求最多等别人这么多秒，等不齐就自己先发（hCaptcha 的码有时效，不能扣太久）
SYNC_LEAD = 2.0       # 到齐之后定在这么多秒后一起放行


def _hold_until_all(ctx, name: str, key: str, count: int):
    """入队请求的拦截函数：这个成员的请求到了就登记，等这一批 count 个都登记了，按第一个发现到齐的人定下的时刻一起放行。
    几个成员各在自己的启动器进程里，靠 logs/join_sync/<标记>/ 下的文件对表：<成员>.ready = 我的请求到了；
    go = 放行时刻（时间戳，独占创建，谁先建谁说了算）；<成员>.sent = 我实际放行的时刻"""
    folder = SYNC_DIR / "".join(c if c.isalnum() or c in "-_." else "_" for c in key)
    folder.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isalnum() or c in "-_.@" else "_" for c in name)

    def handler(route):
        arrived = time.time()
        (folder / f"{safe}.ready").write_text(f"{arrived:.3f}", "utf-8")
        go_file, go = folder / "go", None
        while time.time() - arrived < SYNC_WAIT:
            if go_file.exists():
                try:
                    go = float(go_file.read_text("utf-8"))
                    break
                except (OSError, ValueError):
                    pass
            elif len(list(folder.glob("*.ready"))) >= count:
                try:
                    with open(go_file, "x", encoding="utf-8") as fh:
                        fh.write(f"{time.time() + SYNC_LEAD:.3f}")
                except FileExistsError:
                    pass
                continue
            time.sleep(0.05)
        if go is not None:
            while time.time() < go:
                time.sleep(min(0.02, max(0.0, go - time.time())))
        sent = time.time()
        route.continue_()
        (folder / f"{safe}.sent").write_text(f"{sent:.3f}", "utf-8")
        ctx.log(f"入队请求扣了 {sent - arrived:.1f} 秒，" + (f"和这一批一起在 {time.strftime('%H:%M:%S', time.localtime(sent))}.{int(sent * 1000) % 1000:03d} 放行"
                                                     if go is not None else f"{SYNC_WAIT} 秒没等齐 {count} 个，自己先发了"))

    return handler


def _json(rec) -> dict:
    try:
        data = json.loads(rec.get("resp_body") or "{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def run(ctx):
    page = ctx.page
    if "/join/" not in page.url:
        raise RuntimeError(f"当前不在邀请链接页面：{page.url}")
    want_org = str(ctx.param("org") or "").strip()
    cap = net_capture.attach(ctx.context, ctx.name)
    is_claude = lambda r: urlsplit(r["url"]).netloc == "claude.ai"

    # 邀请链接有没有效：页面打开时自己查过一次，结果在数据包里
    preview = cap.find(lambda r: is_claude(r) and PREVIEW_API in r["url"], max(0, cap.count - 80))
    if preview is not None:
        info = _json(preview)
        if preview["status"] != 200 or info.get("valid") is not True:
            raise RuntimeError(f"邀请链接无效：{preview['status']} {(preview.get('resp_body') or '')[:160]}")
        ctx.log(f"邀请链接有效，团队「{info.get('organization_name')}」" + ("（快到期了）" if info.get("expires_soon") else ""))

    button = page.get_by_role("button", name=BUTTON, exact=True)
    sync_key, sync_n = str(ctx.param("sync_key") or "").strip(), int(ctx.param("sync_n", 0) or 0)
    if sync_key and sync_n > 1:
        # 只拦这一个接口；拦截期间这个页面不走 HTTP 缓存，所以拿到结果就撤掉
        page.route("**/api/organizations/join_via_link", _hold_until_all(ctx, ctx.name, sync_key, sync_n))
        ctx.log(f"测试：入队请求会先扣住，等这一批 {sync_n} 个成员都到了再一起发")
    for attempt in range(JOIN_RETRIES + 1):
        waited = 0.0
        while not button.is_visible():
            captcha_guard.check(page, "邀请链接页面")
            if waited > 40:
                raise RuntimeError(f"40 秒了页面上没有「{BUTTON}」（可能已经在团队里，或者链接不对），标题「{page.title()}」，地址 {page.url}")
            ctx.sleep(0.4, 0.5)
            waited += 0.45
        human.pause(ctx, "read")
        cap.mark(f"点 {BUTTON}" + (f"（第 {attempt + 1} 次）" if attempt else ""))
        since = cap.count
        human.click(ctx, button)
        ctx.log(f"已点「{BUTTON}」，等 {JOIN_API} 返回…")

        rec = cap.wait_for(ctx, lambda r: is_claude(r) and JOIN_API in r["url"] and r["method"] == "POST", timeout=WAIT_JOIN,
                           since=since, check=lambda: captcha_guard.check(page, "点 Join team 后"))
        if rec is None:
            raise RuntimeError(f"{WAIT_JOIN} 秒内没等到 {JOIN_API}（可能卡在验证码），当前页面 {page.url}")
        data = _json(rec)
        ctx.log(f"{JOIN_API} -> {rec['status']} {(rec.get('resp_body') or '')[:200]}")
        if rec["status"] == 400 and RETRY_CODE in (rec.get("resp_body") or "") and attempt < JOIN_RETRIES:
            ctx.log(f"接口说 {RETRY_CODE}：重新加载邀请页再点一次（第 {attempt + 1}/{JOIN_RETRIES} 次重试）")
            ctx.sleep(2.0, 4.0)
            page.reload(timeout=60_000)
            continue
        break
    if sync_key and sync_n > 1:
        try:
            page.unroute("**/api/organizations/join_via_link")
        except Exception:
            pass
    if rec["status"] != 200:
        raise RuntimeError(f"加入团队失败：{rec['status']} {(rec.get('resp_body') or '')[:200]}")
    org = str(data.get("organization_uuid") or "")
    if data.get("status") != "approved":
        raise RuntimeError(f"加入的结果不是 approved 而是 {data.get('status')}（可能要管理员批准），组织 {org}")
    if want_org and org != want_org:
        raise RuntimeError(f"加入的组织不对：要 {want_org}，实际 {org}")

    # 加入后页面会重新拉自己的信息：读出在这个团队里分到的席位
    boot = cap.wait_for(ctx, lambda r: is_claude(r) and f"/bootstrap/{org}/app_start" in r["url"] and r["status"] == 200,
                        timeout=30, since=since)
    seat = ""
    if boot is not None:
        found = re.search(r'"seat_tier"\s*:\s*("([^"]*)"|null)', boot.get("resp_body") or "")
        seat = (found.group(2) or "") if found else ""
    account = load_account(ctx.name)
    account.update(team_org=org, team_seat=seat or "unassigned", team_joined_at=time.strftime("%Y-%m-%d %H:%M:%S"))
    save_account(ctx.name, account)
    ctx.sleep(0.4, 0.6)
    has_seat = seat.lower() not in NO_SEAT
    return (f"已加入团队（approved），" + (f"分到席位 {seat}" if has_seat else "但没分到席位（席位可能满了）")
            + f"；组织 {org}；当前页面 {page.url}")
