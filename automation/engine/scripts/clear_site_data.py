"""清掉这个身份浏览器里的网站数据：全部 cookie + claude.ai 的本地存储，让它像第一次来一样（指纹不动）。

给流程调用的子脚本，不写 TITLE，所以不出现在面板下拉框里。订阅流程里管理员和成员登录前都先做这一步
（domain_fill.fresh_browser），换代理出口重测时也用（tools/fresh_proxy.py）。
为什么（2026-11-30 实测）：上一次留下的 hCaptcha 访客标识、Cloudflare 放行凭证、claude.ai 的设备标识都会带进这次登录；
同一批号不清时登录验证 5/5 弹选图题，清了之后 3/3 静默通过。
会把登录状态一起清掉（sessionKey 也是 cookie），只对接下来要重新登录的身份用。

清什么：
    - 所有 cookie（claude.ai、hcaptcha.com、Cloudflare 的都在里面）；清完再列一遍，报告有没有清不掉的
    - claude.ai 这个站点的 localStorage / sessionStorage / IndexedDB / Cache Storage / Service Worker
      （要先打开 claude.ai 下的一个地址才清得了，所以清存储在前、清 cookie 在后——打开那一下会种新 cookie）
清不了的：磁盘上的 HTTP 缓存（profile/cache2）浏览器开着时动不了，要在浏览器关着的时候另外删。
"""

AUTO_OPEN = True

ORIGIN_URL = "https://claude.ai/robots.txt"   # 只为了站到 claude.ai 这个源上；被 Cloudflare 拦成挑战页也一样能清

STORAGE_JS = r"""async () => {
    const out = {local: 0, session: 0, idb: 0, caches: 0, sw: 0};
    try { out.local = localStorage.length; localStorage.clear(); } catch (e) { out.local = 'x'; }
    try { out.session = sessionStorage.length; sessionStorage.clear(); } catch (e) { out.session = 'x'; }
    try {
        const dbs = indexedDB.databases ? await indexedDB.databases() : [];
        for (const d of dbs) { if (d.name) { indexedDB.deleteDatabase(d.name); out.idb++; } }
    } catch (e) { out.idb = 'x'; }
    try { for (const k of await caches.keys()) { await caches.delete(k); out.caches++; } } catch (e) { out.caches = 'x'; }
    try {
        for (const r of await navigator.serviceWorker.getRegistrations()) { await r.unregister(); out.sw++; }
    } catch (e) { out.sw = 'x'; }
    return out;
}"""


def _by_site(cookies) -> str:
    sites = {}
    for c in cookies:
        host = (c.get("domain") or "").lstrip(".")
        site = ".".join(host.split(".")[-2:])
        sites[site] = sites.get(site, 0) + 1
    return "、".join(f"{k} {v} 个" for k, v in sorted(sites.items())) or "没有"


def run(ctx):
    page = ctx.page
    before = ctx.context.cookies()
    ctx.log(f"清之前的 cookie：共 {len(before)} 个（{_by_site(before)}）")
    try:
        page.goto(ORIGIN_URL, timeout=45_000, wait_until="commit")
        ctx.sleep(1.0, 1.5)
        stats = page.evaluate(STORAGE_JS)
        ctx.log(f"claude.ai 的本地存储已清：localStorage {stats['local']} 项、sessionStorage {stats['session']} 项、"
                f"IndexedDB {stats['idb']} 个库、Cache Storage {stats['caches']} 个、Service Worker {stats['sw']} 个")
    except Exception as e:
        ctx.log(f"claude.ai 的本地存储没清成（{type(e).__name__}: {str(e)[:80]}），只清 cookie")
    try:
        page.goto("about:blank", timeout=15_000)
    except Exception:
        pass
    ctx.context.clear_cookies()
    ctx.sleep(0.5, 0.8)
    left = ctx.context.cookies()
    if left:
        ctx.log("没清掉的 cookie：" + "、".join(sorted({f"{c.get('domain')}:{c.get('name')}" for c in left}))[:300])
    return f"cookie 清掉 {len(before) - len(left)} 个，剩 {len(left)} 个；claude.ai 的本地存储已清"
