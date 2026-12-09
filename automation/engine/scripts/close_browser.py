"""关闭浏览器：正常退出 Firefox，下次打开时恢复现在开着的标签页。
只对已经打开的身份执行，没打开的直接跳过。
"""

TITLE = ""   # 第二台测试包：只在下拉框里留开team车和团队轮换（开team车 / 轮换照样按名字调用它）
AUTO_OPEN = False


def run(ctx):
    tabs = len(ctx.context.pages)
    ctx.log(f"正在关闭浏览器（{tabs} 个标签页）")
    ctx.context.close()
    return f"浏览器已关闭（{tabs} 个标签页，下次打开会恢复）"
