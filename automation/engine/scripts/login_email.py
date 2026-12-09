"""登录页第 1 步：读这个身份的邮箱，填进 claude.ai 登录页的邮箱输入框。只填，不点「Continue with email」。

给域名流程调用的子脚本，不写 TITLE，所以不出现在面板下拉框里。只对已经打开、停在登录页的浏览器执行。
邮箱以面板列表第一列显示的为准（account.json 的 email）。
"""

import human
import net_capture

AUTO_OPEN = False   # 浏览器没开就跳过：这一步接在「打开登录页」后面

EMAIL_INPUT = "input[type=email]"


def run(ctx):
    email = (ctx.email or "").strip()
    if not email or "@" not in email:
        raise ValueError(f"身份「{ctx.name}」没有邮箱")
    page = ctx.page
    if "claude.ai/login" not in page.url:
        raise RuntimeError(f"当前不在登录页：{page.url}")
    cap = net_capture.attach(ctx.context, ctx.name)   # 已经挂着就沿用
    cap.mark(f"填邮箱 {email}")
    box = page.locator(EMAIL_INPUT).first
    box.wait_for(state="visible", timeout=30_000)
    human.pause(ctx, "read")        # 页面刚出来，先看一眼
    human.wander(ctx)
    human.paste(ctx, box, email)    # 这个输入框逐字输入会丢字符，整段填入（鼠标先移过去点一下）
    ctx.sleep(0.3, 0.6)
    value = box.input_value()
    if value != email:
        raise RuntimeError(f"邮箱没填对：框里是「{value}」，应该是「{email}」")
    return f"已填入邮箱 {email}（还没点继续）"
