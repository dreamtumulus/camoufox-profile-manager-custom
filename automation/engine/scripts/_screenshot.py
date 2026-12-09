"""只读调试：给当前页面截一张图存到 logs/screens/<身份>.png，顺带打印 URL、标题、按钮和输入框。不点任何东西。

文件名下划线开头，不出现在面板下拉框里；只对已经打开的浏览器执行。
"""

from pathlib import Path

AUTO_OPEN = False     # 没打开的不自动开
KEEP_PAGES = True     # 不关用户开着的其它标签页
PARAMS = [
    {"name": "full", "label": "截整页（不只是可见部分）", "type": "bool", "default": False},
]

OUT_DIR = Path(__file__).resolve().parent.parent / "logs" / "screens"


def run(ctx):
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    page = ctx.page
    safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in ctx.name)
    out = OUT_DIR / f"{safe}.png"
    page.screenshot(path=str(out), full_page=bool(ctx.param("full", False)), timeout=30_000)
    info = page.evaluate(r"""() => {
        const vis = e => e.offsetWidth || e.offsetHeight || e.getClientRects().length;
        const txt = e => (e.innerText || e.value || e.getAttribute('aria-label') || '').trim().replace(/\s+/g, ' ');
        return {
            buttons: [...document.querySelectorAll('button,[role=button],a[href]')].filter(vis).map(txt).filter(Boolean).slice(0, 40),
            inputs: [...document.querySelectorAll('input,textarea,[contenteditable=true]')].filter(vis)
                .map(e => `${e.tagName.toLowerCase()}[type=${e.getAttribute('type') || ''} name=${e.getAttribute('name') || ''} placeholder=${e.getAttribute('placeholder') || ''}]`),
        };
    }""")
    ctx.log(f"共 {len(ctx.context.pages)} 个标签页；当前：{page.url}")
    ctx.log(f"标题：{page.title()}")
    ctx.log("按钮/链接：" + " | ".join(info["buttons"]))
    ctx.log("输入框：" + " ".join(info["inputs"]))
    return f"截图已存 {out}"
