"""只读调试：打印当前页面是什么（URL、标题、标题行、按钮、输入框、各识别标志、正文片段），不点任何东西。

给 claude_login 的新屏排错用。文件名下划线开头，不出现在面板下拉框里。
"""

import json

AUTO_OPEN = False          # 只对已打开的浏览器执行，不会自动开浏览器
TITLE = ""   # 第二台测试包：只在下拉框里留开team车和团队轮换（开team车 / 轮换照样按名字调用它）


def run(ctx):
    pages = ctx.context.pages
    ctx.log(f"共 {len(pages)} 个标签页：" + " || ".join(p.url for p in pages))
    page = ctx.page        # 最近打开的那个标签

    info = None
    for _ in range(3):     # 正在跳转时 body 可能还没好，重试几次
        try:
            info = page.evaluate(r"""() => {
                const vis = e => e.offsetWidth || e.offsetHeight || e.getClientRects().length;
                const txt = e => (e.innerText || '').trim().replace(/\s+/g, ' ');
                return {
                    url: location.href,
                    title: document.title,
                    headings: [...document.querySelectorAll('h1,h2,h3,[role=heading]')].filter(vis).map(txt).filter(Boolean),
                    buttons: [...document.querySelectorAll('button,[role=button]')].filter(vis).map(txt).filter(Boolean),
                    links: [...document.querySelectorAll('a')].filter(vis).map(e => (txt(e) + ' -> ' + (e.getAttribute('href') || ''))).filter(s => s.length > 4).slice(0, 25),
                    inputs: [...document.querySelectorAll('input,textarea,[contenteditable]')].filter(vis).map(e => e.tagName.toLowerCase() + ':' + (e.getAttribute('type') || e.getAttribute('contenteditable') || '')),
                    btnAttrs: [...document.querySelectorAll('button,[role=button]')].filter(vis).map(e => ({
                        t: txt(e).slice(0, 20), type: e.getAttribute('type'), disabled: e.disabled || e.getAttribute('aria-disabled'),
                        pressed: e.getAttribute('aria-pressed'), checked: e.getAttribute('aria-checked'),
                        testid: e.getAttribute('data-testid'), role: e.getAttribute('role'),
                    })),
                    flags: {
                        checkbox: !!document.querySelector('[role=checkbox]'),
                        switch: !!document.querySelector('[role=switch]'),
                        combobox: !!document.querySelector('[role=combobox]'),
                        textinput: !!document.querySelector('input[type=text]'),
                        price0: /\$\s?0/.test(document.body ? document.body.innerText : ''),
                        upgrade: !!document.querySelector("a[href*='/upgrade']"),
                        composer: document.querySelectorAll('[contenteditable="true"]').length,
                        cf: !!document.querySelector("iframe[src*='challenges.cloudflare.com']"),
                    },
                    body: (document.body ? document.body.innerText : '').replace(/\s+/g, ' ').slice(0, 1500),
                };
            }""")
            break
        except Exception as e:
            ctx.log(f"读取失败重试：{type(e).__name__}")
            ctx.sleep(1.0, 1.5)
    if not info:
        return "页面读不出来（可能正在跳转）"

    ctx.log("URL: " + info["url"])
    ctx.log("标题: " + info["title"])
    ctx.log("标题行: " + " | ".join(info["headings"]))
    ctx.log("按钮(" + str(len(info["buttons"])) + "): " + " | ".join(info["buttons"]))
    ctx.log("链接: " + " | ".join(info["links"]))
    ctx.log("输入框: " + " ".join(info["inputs"]))
    ctx.log("识别标志: " + json.dumps(info["flags"], ensure_ascii=False))
    for b in info.get("btnAttrs", []):
        ctx.log("  按钮 " + json.dumps(b, ensure_ascii=False))
    ctx.log("正文: " + info["body"])
    return "已打印页面信息（看日志）"
