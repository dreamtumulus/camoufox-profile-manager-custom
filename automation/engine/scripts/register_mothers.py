"""母号注册：按我给的邮箱列表，一个邮箱一个固定指纹身份，跑 claude.ai 注册，成功后标成「母号」。

全局脚本（GLOBAL = True），在面板后端跑，不用勾身份。
流程：邮箱列表 → 建身份（已有就复用）→ 分组「母号」、备注「母号·注册中」→ 下发 claude_register 任务
（没开会先打开浏览器）→ 等它跑完 → 成功改备注「母号·已注册」，失败记下原因（身份留着，可以单独重跑）。

参数：
  emails          一行一个邮箱（也认逗号/分号/空格）
  proxy_template  代理模板（带 {rand} 或 sessID-数字，每个身份换一个）；留空 = 不用代理
  hc_nocaptcha    hCaptcha 走打码平台（0.1 元/次，每号最多 2 次）；不勾 = 浏览器里自己出码
  concurrency     同时注册几个（1~6）
  group           注册成功后进哪个分组（默认「母号」）

已经注册过的（备注以「母号·已注册」开头）直接跳过，可以放心重复执行。
"""

import re
import time

from claude_regions import random_proxy
from identity_store import (create_identity, list_identities, load_account, save_account, set_group, set_note)

TITLE = "母号注册（按邮箱列表 → 建身份 → 注册 → 标母号）"
GLOBAL = True
PARAMS = [
    {"name": "emails", "group": "邮箱", "label": "邮箱列表（一行一个）", "type": "textarea", "rows": 10, "default": "",
     "remember": False, "hint": "一行一个。已经有身份的直接复用；注册失败的也在，重跑这个列表会跳过已注册成功的、只重试失败的。"},
    {"name": "proxy_template", "group": "邮箱", "label": "代理模板（可留空）", "type": "text", "default": "",
     "remember": True, "hint": "带 {rand} 或 sessID-数字 / sid-数字 的模板，每条身份换一个出口；留空 = 不用代理。"},
    {"name": "concurrency", "group": "运行", "label": "同时注册几个", "type": "int", "default": 2, "min": 1, "max": 6,
     "width": "half"},
    {"name": "hc_nocaptcha", "group": "运行", "label": "hCaptcha 走打码平台", "type": "bool", "default": False,
     "width": "half", "hint": "勾上：0.1 元/次、每号最多 2 次，成功率高；不勾：浏览器里自己出码，verify 这步服务端几乎必弹题，成功率低。"},
    {"name": "group", "group": "运行", "label": "注册成功的分组", "type": "text", "default": "母号", "width": "half"},
]

MAX_EMAILS = 500
REGISTER_TIMEOUT = 1200         # 单个号最多等 20 分钟（浏览器启动 + 过 CF + 出码 + 取信）
DONE_NOTE = "母号·已注册"
FAIL_NOTE = "母号·注册失败"
RUNNING_NOTE = "母号·注册中"


def parse_emails(text) -> list:
    out, seen = [], set()
    for raw in re.split(r"[\s,;]+", str(text or "")):
        email = raw.strip().strip("<>()[]").lower()
        if not email or "@" not in email or email in seen:
            continue
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            continue
        seen.add(email)
        out.append(email)
        if len(out) >= MAX_EMAILS:
            break
    return out


def already_registered(item: dict) -> bool:
    return str(item.get("note") or "").strip().startswith(DONE_NOTE)


def run(ctx):
    emails = parse_emails(ctx.param("emails", ""))
    if not emails:
        raise ValueError("邮箱列表是空的")
    group = str(ctx.param("group", "") or "母号").strip() or "母号"
    template = str(ctx.param("proxy_template", "") or "").strip()
    if template:
        random_proxy(template)      # 模板格式不对先报出来
    hc = bool(ctx.param("hc_nocaptcha", False))
    concurrency = max(1, min(6, int(ctx.param("concurrency", 2) or 2)))

    items = {str(i.get("email") or i["name"]).lower(): i for i in list_identities()}
    todo, skipped = [], []
    for email in emails:
        item = items.get(email)
        if item and already_registered(item):
            skipped.append(email)
        elif item and item.get("locked"):
            ctx.log(f"{email} 已锁定，跳过")
            skipped.append(email)
        else:
            todo.append(email)
    ctx.log(f"邮箱 {len(emails)} 个：要注册 {len(todo)} 个，已注册/锁定跳过 {len(skipped)} 个"
            + (f"（{'、'.join(skipped[:5])}{'…' if len(skipped) > 5 else ''}）" if skipped else ""))
    if not todo:
        return "没有要注册的（都已经注册过）"

    total, done, failed = len(todo), 0, 0
    pending = []            # [(email, task_id)]，最多 concurrency 个在跑

    def settle(email: str, task_id: str):
        nonlocal done, failed
        status = ctx.wait_task(email, task_id, timeout=REGISTER_TIMEOUT)
        state = str(status.get("state") or "")
        message = str(status.get("message") or "").strip()
        if state == "done":
            done += 1
            try:
                account = load_account(email)
                save_account(email, {**account, "mother": True, "registered_at": time.strftime("%Y-%m-%d %H:%M:%S")})
            except Exception as e:
                ctx.log(f"{email} 的账号配置没写进去（不影响注册）：{e}")
            set_note(email, f"{DONE_NOTE} · {time.strftime('%Y-%m-%d %H:%M')}")
            ctx.log(f"✅ {email} 注册成功（{done}/{total}）")
        else:
            failed += 1
            reason = message or ("被取消" if state == "cancelled" else "没成功")
            set_note(email, f"{FAIL_NOTE}：{reason[:80]}")
            ctx.log(f"❌ {email} 注册失败：{reason[:200]}")
        ctx.progress(done=done, failed=failed, total=total,
                     pct=int((done + failed) * 100 / max(1, total)))
        return state

    for index, email in enumerate(todo, 1):
        item = next((i for i in list_identities() if str(i.get("email") or i["name"]).lower() == email), None)
        if item is None:
            proxy = random_proxy(template) if template else None
            try:
                create_identity(email, proxy)
            except Exception as e:
                failed += 1
                ctx.log(f"❌ {email} 建身份失败：{e}")
                continue
            set_group(email, group)
            ctx.log(f"新建身份 {email}"
                    + (f"（代理 {proxy[:24]}…）" if proxy else "（没有代理）"))
        set_note(email, RUNNING_NOTE)
        try:
            task = ctx.run_script(email, "claude_register", {"hc_nocaptcha": hc}, confirm_no_proxy=True)
        except Exception as e:
            failed += 1
            set_note(email, f"{FAIL_NOTE}：打开失败")
            ctx.log(f"❌ {email} 的浏览器没打开：{e}")
            continue
        pending.append((email, task.get("task_id")))
        while len(pending) >= concurrency:
            head_email, head_task = pending.pop(0)
            settle(head_email, head_task)
    for head_email, head_task in pending:
        settle(head_email, head_task)

    summary = f"母号注册结束：成功 {done} 个，失败 {failed} 个" + (f"，跳过 {len(skipped)} 个" if skipped else "")
    if failed:
        summary += "（失败的备注改成了「母号·注册失败」，可以只把失败的邮箱再跑一次）"
    return summary
