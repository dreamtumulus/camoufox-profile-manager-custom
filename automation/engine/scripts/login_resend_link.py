"""登录页第 3 步：通过取信接口拿登录邮件、解析出 magic link。先等刚才那封；等不到就重发一封再等。

给域名流程调用的子脚本，不写 TITLE，所以不出现在面板下拉框里。接在 login_continue 后面（页面停在「去邮箱查收」那一屏）。
只取链接，不访问它；链接存在这个身份目录的 magic_link.txt 里，给下一步用。取信接口见 mailbox.py。

重发入口有两种：刚发完是「Resend email」（直接重发）；过一会儿页面换成带验证码输入框的版本，入口叫
「Try sending again」，点它只是退回填好邮箱的表单，要再点一次「Continue with email」才发。
"""

import re

import captcha_guard
import human
import mailbox
import net_capture
from identity_store import identity_dir

AUTO_OPEN = False
PARAMS = [
    {"name": "resend", "label": "不等第一封，直接重发一封（不勾 = 先等第一封，等不到才重发）", "type": "bool", "default": False},
]

# 「去邮箱查收」这一屏有两种样子：刚发完是「Resend email」，过一会儿换成带验证码输入框的版本，重发入口叫「Try sending again」
RESEND = re.compile(r"^(Resend email|Try sending again)$")
SUBMIT = "Continue with email"
SEND_API = "/api/auth/send_magic_link"
WAIT_SEND = 90
WAIT_MAIL = 150
WAIT_FIRST = 40   # 第一封邮件等这么久，等不到就重发


def resend(ctx, email: str) -> None:
    """在「去邮箱查收」那一屏重发一封，等 send_magic_link 返回 200"""
    page = ctx.page
    cap = net_capture.attach(ctx.context, ctx.name)
    since = cap.count
    sent = lambda r: SEND_API in r["url"] and r["method"] == "POST"
    resend = page.get_by_role("button", name=RESEND).first
    submit = page.get_by_role("button", name=SUBMIT, exact=True)
    # 页面可能已经在邮箱表单上（上次点过 Try sending again 就停在这儿），那就直接提交
    if not submit.is_visible():
        resend.wait_for(state="visible", timeout=15_000)
        label = resend.inner_text().strip()
        cap.mark(f"点 {label}")
        human.click(ctx, resend, before="think")
        ctx.log(f"已点「{label}」")
    # 「Resend email」直接重发；「Try sending again」只是退回填好邮箱的表单，要再点一次「Continue with email」才发
    rec = cap.wait_for(ctx, sent, timeout=4, since=since)
    if rec is None and submit.is_visible():
        typed = page.locator("input[type=email]").first.input_value()
        if typed.strip().lower() != email.lower():
            raise RuntimeError(f"表单里的邮箱是「{typed}」，不是这个身份的 {email}")
        cap.mark(f"点 {SUBMIT}（重发）")
        human.click(ctx, submit)
        ctx.log(f"退回了邮箱表单，已点「{SUBMIT}」")
    if rec is None:
        ctx.log(f"等 {SEND_API} 返回…")
        rec = cap.wait_for(ctx, sent, timeout=WAIT_SEND, since=since,
                           check=lambda: captcha_guard.check(page, "重发登录邮件时"))
    if rec is None:
        raise RuntimeError(f"{WAIT_SEND} 秒内没等到 {SEND_API}（可能卡在验证码）")
    ctx.log(f"{SEND_API} -> {rec['status']} {(rec.get('resp_body') or '')[:160]}")
    if rec["status"] != 200:
        raise RuntimeError(f"重发登录邮件失败：{rec['status']} {(rec.get('resp_body') or '')[:200]}")


def run(ctx):
    email = (ctx.email or "").strip()
    if not email:
        raise ValueError(f"身份「{ctx.name}」没有邮箱")
    wait = lambda seconds: ctx.sleep(seconds, seconds)
    link = None
    if not ctx.param("resend", False):
        try:
            link = mailbox.wait_magic_link(email, None, wait, ctx.log, budget=WAIT_FIRST)
        except mailbox.MailboxError as e:
            ctx.log(f"第一封没等到（{e}），重发一封")
    if link is None:
        resend(ctx, email)
        link = mailbox.wait_magic_link(email, None, wait, ctx.log, budget=WAIT_MAIL)

    (identity_dir(ctx.name) / "magic_link.txt").write_text(link, "utf-8")
    nonce = link.split("#", 1)[1]
    return f"拿到 magic link：https://claude.ai/magic-link#{nonce[:6]}…{nonce[-6:]}（共 {len(link)} 字，已存 magic_link.txt）"
