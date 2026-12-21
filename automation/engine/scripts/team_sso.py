"""给 Team 配置 SSO：验证域名 → 配置 SSO（Custom SAML）→ 测试 SSO 登录 → 刷新页面确认 → 开启 JIT。

给「开team车」（domain_fill）调用的子脚本，不写 TITLE，所以不出现在面板下拉框里。在管理员的浏览器里执行
（要已登录、已订阅 Team）。「开team车」的单选项选「配置SSO」时，管理员做完订阅那几步后接着做这个（2026-12-04 用户定：
「设置SSO就不需要邀请链接了…勾选配置SSO后 就走这一次的 验证域名 配置SSO 测试SSO登录 刷新页面 成功后 开启JIT」）。

2026-12-03 ~ 12-04 和用户在 lucas.flores@yyn959hk.site 上一起走通的流程（数据包在 logs/capture_<身份>.jsonl）：
  管理后台 https://claude.ai/admin-settings/organization，域名验证和 SSO 配置都是**新开一个标签页**去 setup.workos.com
  （Anthropic 用 WorkOS 做这一块。这个脚本是 KEEP_PAGES 的：启动器不关它新开的标签页，做完自己关）。
  1. 验证域名：域名那一行点「Verify」→ 新标签页填域名、Continue → 页面给出一条 TXT 记录
     （主机 @，值 anthropic-domain-verification-xxxxxx=…，每次不同）→ 点「Start verification」。
     TXT 记录加到域名上之后，**回管理后台刷新页面**才显示 Verified（GET …/enterprise_auth/v2/domains）。
  2. 配置 SSO：点「Set up SSO」→ 新标签页选「Custom SAML」，五步：
     ① IdP 名称：填邮箱前缀（用户定）   ② 记下 Entity ID / ACS URL（https://sso.claude.com/sso/saml/acs/<Entity ID>），Continue
     ③ IdP 元数据 URL：https://auth.<域名>/<Entity ID>（用户定：「那个idp就是第二步的id」）。这个地址要已经能返回元数据 XML，
        不然平台回「Failed to fetch SAML metadata」（12-03 晚就是 auth 子域名还没解析）
     ④ 属性说明，直接 Continue          ⑤ 测试登录：新标签页到 IdP 登录页，填管理员邮箱点「登录」
        （IdP 配了白名单，输入邮箱自动就登录了，不要密码）→ 回到 WorkOS，页面是「Connection activated」。
  3. 回管理后台刷新：Single sign-on 一栏从「Set up SSO」变成「Manage SSO / Connected」，GET …/sso_settings 里 sso_enabled=true。
  4. 开 JIT：User provisioning 选「Just-in-time (JIT)」→ 出现「Unsaved changes」→ 点「Save」
     （PUT …/enterprise_auth/v2/sso_settings {"provisioning_mode":"JIT_PERMISSIVE"}）。
  5. 开「Restrict organization creation」（Security 一栏；2026-12-05 用户定：「在开team脚本的设置SSO 开启JIT后 开启这个」）：
     不让别人在这个域名下再建新的组织（包括个人账号）。这个开关在页面上没有名字，按它和这行字的位置认。
  「Require SSO for Claude」「Enable group mappings」不动。

TXT 记录和 auth.<域名> 的解析都由接口来加（用户 12-04 给的 docs/PROGRAM-API-CALLER-GUIDE-1.3.18 / 1.3.19，封装在 domain_txt.py）：
publish_txt、publish_auth。auth 解析只支持主域名；它不登记 IdP 的登录白名单（要另外有人登记）。
不管是接口加的还是人手加的，脚本都是自己去查（公共 DNS 查 TXT、直接访问元数据地址），查到了才往下走，等不到就失败。

可以重复执行：域名已经 Verified、SSO 已经 Connected、JIT 已经开着的部分会跳过。
"""

import json
import re
import time
from urllib.parse import urljoin, urlsplit

import requests

import human
import net_capture

AUTO_OPEN = True
KEEP_OPEN = True
KEEP_PAGES = True          # 自己管标签页：要开新标签页，做完自己关
MAX_SECONDS = 1200
PARAMS = [
    {"name": "dns_wait", "label": "等 TXT 记录 / IdP 元数据地址生效最多等几秒", "type": "int", "default": 600, "min": 30},
    # 分两段做（12-05 用户：「SSO配置生效大概需要50s 所以进来优先做域名验证+SSO设置 然后做其他设置 比如升级席位/管理员席位切换
    # 其他设置完了 再看SSO是否设置成功 再执行后面的JIT」）：开team车先跑 setup，中间做别的设置，最后跑 finish
    {"name": "phase", "label": "做哪一段：all = 全做；setup = 只做验证域名 + 设置 SSO（含测试登录），不等生效；"
                                "finish = 确认 SSO 已生效 → 开 JIT（→ Restrict）", "type": "select", "default": "all",
     "options": [["all", "全做"], ["setup", "第一段：验证域名 + 设置 SSO"], ["finish", "第二段：确认生效 → 开 JIT"]]},
    {"name": "jit", "label": "SSO 配好后开启 JIT（用 SSO 登录的人自动加入）", "type": "bool", "default": True},
    {"name": "idp_password", "label": "（内部）authentik 账号的默认密码", "type": "text", "default": "", "hidden": True},
    # 12-05 下午用户改主意：「最后那个“Restrict organization creation” 就不打开了」。默认不开；restrict_creation 留着，要开再勾
    {"name": "restrict", "label": "开了 JIT 之后再打开「Restrict organization creation」（不让这个域名下再建新组织）", "type": "bool", "default": False},
]

ADMIN_URL = "https://claude.ai/admin-settings/organization"
TXT_RE = re.compile(r"anthropic-domain-verification-[\w-]+=[\w+/=-]+")
ACS_RE = re.compile(r"https://sso\.claude\.com/sso/saml/acs/([A-Za-z0-9]+)")
SAML_BUTTON = "[data-testid=provider-GenericSAML]"
NEXT = "[data-testid=next-step-button]"
JIT_TEXT = "Just-in-time (JIT)"
JIT_MODES = ("JIT_PERMISSIVE", "JIT")
# 报错里带这几个字 = 再跑一遍也没用（等 DNS 等到超时、白名单没登记…），开team车不重试（domain_fill.NO_RETRY_MARK，同一串字）。
# 别的失败（新标签页没开出来、按钮没出现、页面不是预期的样子）开team车会刷新页面重跑这一步（12-05 用户要求）
NO_RETRY_MARK = "（不重试）"
# 上一次没做完留下的 SSO 相关标签页（WorkOS 配置页、IdP 登录页）：重跑时先关掉
STRAY_HOSTS = ("workos.com", "sso.claude.com")


# ---------- 外部接口（还没给，见文件开头） ----------

def publish_txt(ctx, domain: str, value: str) -> None:
    """让域名根（@）上有这条 TXT 记录。优先用 Cloudflare API（authentik.py）；没有 [cloudflare] token
    时退回老的 domain_txt 接口。加不上不在这里失败：写明原因，后面照样等记录出现，人手加上也能接着走。"""
    import hashlib

    tag = value.split("=", 1)[0]
    try:
        import authentik

        did = authentik.publish_txt(domain, value)
        ctx.log(f"{domain} 的 TXT 记录（{tag}=…）：" + {"already": "已经有了，没有重复加", "added": "已通过 Cloudflare 加上"}.get(did, did))
        return
    except Exception as e:  # noqa: BLE001 - 退回老接口
        ctx.log(f"用 Cloudflare 写 TXT 没成功（{str(e)[:160]}），试老的 domain_txt 接口")
    import domain_txt

    try:
        did = domain_txt.ensure(domain, value, "@", key=f"sso-{domain}-{hashlib.sha1(value.encode()).hexdigest()[:16]}")
        ctx.log(f"{domain} 的 TXT 记录（{tag}=…）：" + {"already": "接口说已经有了，没有重复加", "added": "已通过接口加上",
                                                  "noop": "接口说已经有了"}[did])
    except domain_txt.DomainTxtError as e:
        ctx.log(f"{domain} 的 TXT 记录（{tag}=…）没能通过接口加上：{e}。接着等它出现（可以手动加：主机 @，值在域名验证页上）")


def publish_auth(ctx, domain: str) -> str:
    """让 auth.<域名> 解析到 IdP：调 auth 解析接口（domain_txt.auth_ensure，1.3.19；只支持主域名）。
    和加 TXT 放在同一步做（接口文档 4.5），好让解析和证书在后面几步进行的时候生效。
    返回 ''，或者一句「等也等不好」的原因（子域名不支持、auth 上有别的记录…）——到第 3 步元数据地址还不能用时，
    带着这句话立刻失败，不白等。别的失败（接口没上线、前置条件没好…）只写日志，后面照样等：人手加上也能接着走。
    注意：这个接口不登记 IdP 的登录白名单，白名单没登记的域名测试登录会过不去"""
    host = f"auth.{domain}"
    try:
        import authentik

        said = authentik.ensure_auth_dns(domain)
        ctx.log(f"{host} 的解析：{said}")
    except Exception as e:  # noqa: BLE001
        ctx.log(f"{host} 的解析没能自动加上：{str(e)[:200]}（人手加一条 A 记录到 IdP 也可以）")
        return ""
    # 解析有了之后的两件事都只是提前铺路，做不成只记日志：第 3 步等元数据地址时还会再看
    try:
        changed = authentik.ensure_auth_ssl(domain)
        if changed:
            ctx.log(changed)
    except Exception as e:  # noqa: BLE001
        ctx.log(f"{domain} 的 SSL 模式没能检查（{str(e)[:160]}）：是 off / flexible 的话要在 Cloudflare 里改成 full")
    try:
        # authentik 那台机器是第一次访问时才给新域名签证书：现在就访问一次，证书在后面几步进行的时候签好
        waiting = authentik.origin_problem(domain)
        ctx.log(f"{host} 回源：{waiting}" if waiting else f"{host} 回源正常（证书已经有了）")
    except Exception as e:  # noqa: BLE001
        ctx.log(f"{host} 回源没能检查：{str(e)[:160]}")
    return ""


def publish_idp(ctx, domain: str, entity_id: str, acs_url: str) -> None:
    """第 2 步拿到 Entity ID / ACS 之后：在 authentik 上建好（或更新）这个域名的 SAML 租户。"""
    import authentik

    try:
        data = authentik.ensure_tenant(domain, entity_id, acs_url)
        ctx.log(f"authentik 租户已就绪：provider {data['provider_pk']}，组 {data['group_pk']}，"
                f"元数据 {authentik.metadata_url(domain)}")
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"authentik 租户没建好：{str(e)[:300]}") from e
    # 第 5 步「测试登录」是管理员自己在 authentik 的登录页填邮箱 + 默认密码：这个账号以前没有哪一步建，
    # 租户（组）刚建好，在这里把它建上。建不成只记日志——老的白名单 IdP 不需要账号，测试登录那一步自己会报
    try:
        email = (ctx.email or ctx.name).strip().lower()
        password = str(ctx.param("idp_password") or "") or authentik.cfg("default_password")
        user = authentik.ensure_user(domain, email, password)
        ctx.log(f"authentik 上管理员的账号 {email}：{'新建' if user.get('created') else '已有，重设了密码'}")
    except Exception as e:  # noqa: BLE001
        ctx.log(f"authentik 上管理员的账号没建好（测试登录可能过不去）：{str(e)[:200]}")


def metadata_url(domain: str, entity_id: str = "") -> str:
    import authentik

    return authentik.metadata_url(domain)


# ---------- 自己查生效没有 ----------

def txt_records(domain: str) -> list:
    """公共 DNS 上这个域名现在的 TXT 记录（两家都问，谁先答用谁的）；都问不到返回 []"""
    for url, headers in (("https://dns.google/resolve", {}), ("https://cloudflare-dns.com/dns-query", {"accept": "application/dns-json"})):
        try:
            data = requests.get(url, params={"name": domain, "type": "TXT"}, headers=headers, timeout=15).json()
            return [str(a.get("data") or "").strip('"') for a in data.get("Answer") or []]
        except Exception:
            continue
    return []


def metadata_ready(url: str) -> str:
    """元数据地址现在能不能用：能返回 ''，不能返回一句原因"""
    try:
        resp = requests.get(url, timeout=15)
    except Exception as e:
        return f"连不上（{type(e).__name__}）"
    if resp.status_code != 200:
        try:
            import authentik

            hint = authentik.ORIGIN_HINTS.get(resp.status_code, "")
        except Exception:  # noqa: BLE001
            hint = ""
        return f"HTTP {resp.status_code}" + (f"（{hint}）" if hint else "")
    return "" if "EntityDescriptor" in resp.text else "返回的不是 SAML 元数据"


def wait_until(ctx, check, what: str, limit: float, every: float = 8.0) -> None:
    """一直等到 check() 返回空（= 好了）；超时抛 RuntimeError。check 返回的是「还差什么」"""
    started, told = time.monotonic(), 0.0
    while True:
        why = check()
        if not why:
            waited = time.monotonic() - started
            if waited > 2:
                ctx.log(f"{what}：好了（等了 {waited:.0f}s）")
            return
        waited = time.monotonic() - started
        if waited > limit:
            raise RuntimeError(f"等了 {limit:.0f} 秒，{what}还没好：{why}{NO_RETRY_MARK}")
        if waited - told >= 60 or not told:
            told = waited or 0.1
            ctx.log(f"等{what}…（{why}，已等 {waited:.0f}s）")
        ctx.sleep(every, every)


# ---------- 页面上的小动作 ----------

def body_text(page) -> str:
    try:
        return page.evaluate("() => document.body ? document.body.innerText : ''") or ""
    except Exception:
        return ""


def visible(locator) -> bool:
    try:
        return locator.first.is_visible()
    except Exception:
        return False


def wait_text(ctx, page, ready, seconds: float = 25) -> str:
    """等页面文字满足 ready(text)，返回当时的文字；到时间了返回最后看到的"""
    deadline = time.monotonic() + seconds
    while True:
        text = body_text(page)
        if ready(text) or time.monotonic() > deadline:
            return text
        ctx.sleep(0.4, 0.5)


def open_in_new_tab(ctx, locator, what: str):
    """点一个会新开标签页的元素，返回新标签页（已等到开始加载）"""
    with ctx.context.expect_page(timeout=30_000) as opened:
        human.click(ctx, locator)
    page = opened.value
    try:
        page.wait_for_load_state("domcontentloaded", timeout=45_000)
    except Exception:
        pass
    ctx.log(f"{what}：新标签页 {page.url.split('?')[0][:90]}")
    return page


class NoPermissionYet(RuntimeError):
    """管理后台的按钮点了，接口回 403 Missing permissions：刚订阅完，这个号的管理员权限还没生效"""


PERM_WAIT = 150      # 权限还没生效时最多等这么久（每次等 PERM_EVERY 秒、刷新管理后台再点）
PERM_EVERY = 10
NEW_TAB_WAIT = 30


def open_admin_tab(ctx, page, find, what: str):
    """点管理后台上会新开标签页的按钮（域名的「Verify」、「Set up SSO」），返回新标签页。
    12-05 20:51 mv2m.store 第一次撞到（用户：「太快的点击验证域名 提示没有权限 账号初始化还没完成」）：订阅、选完职业马上点「Verify」，
    页面请求 GET …/enterprise_auth/v2/add_domain_url 回 403「Missing permissions: iam:sso-domain:create required」，
    不开新标签页，原来干等 30 秒超时、整步重来。现在按数据包认：回了 403 Missing permissions 就等 PERM_EVERY 秒、
    刷新管理后台再点，最多等 PERM_WAIT 秒。find() 返回要点的按钮（刷新后要重新找）"""
    cap = net_capture.attach(ctx.context, ctx.name)
    deadline = time.monotonic() + PERM_WAIT
    tries = 0
    while True:
        tries += 1
        before, since = list(ctx.context.pages), cap.count
        human.click(ctx, find())
        denied, tab, waited = None, None, time.monotonic() + NEW_TAB_WAIT
        while time.monotonic() < waited:
            fresh = [p for p in ctx.context.pages if p not in before]
            if fresh:
                tab = fresh[-1]
                break
            cap.flush()
            denied = cap.find(lambda r: urlsplit(r["url"]).netloc == "claude.ai" and "/enterprise_auth/" in r["url"]
                              and r.get("status") == 403 and "Missing permissions" in (r.get("resp_body") or ""), since)
            if denied:
                break
            ctx.sleep(0.3, 0.4)
        if tab is not None:
            try:
                tab.wait_for_load_state("domcontentloaded", timeout=45_000)
            except Exception:
                pass
            ctx.log(f"{what}：新标签页 {tab.url.split('?')[0][:90]}" + (f"（第 {tries} 次才点开）" if tries > 1 else ""))
            return tab
        if denied is None:
            raise RuntimeError(f"{what}后 {NEW_TAB_WAIT} 秒没开出新标签页")
        message = re.search(r"Missing permissions: [\w:.-]+", denied.get("resp_body") or "")
        if time.monotonic() > deadline:
            raise NoPermissionYet(f"{what}：等了 {PERM_WAIT} 秒管理员权限还没生效（{message.group(0) if message else '403'}）")
        ctx.log(f"{what}：账号权限还没生效（{message.group(0) if message else '403'}，刚订阅完的号要等一会儿），"
                f"等 {PERM_EVERY} 秒刷新管理后台再点（第 {tries} 次）")
        ctx.sleep(PERM_EVERY, PERM_EVERY + 1)
        reload_admin(ctx, page)


def reload_admin(ctx, page) -> str:
    page.goto(ADMIN_URL, timeout=60_000, wait_until="domcontentloaded")
    return wait_text(ctx, page, lambda t: "Authentication" in t and "Single sign-on" in t, 40)


def last_json(cap, part: str, method: str = "GET", since: int = 0) -> dict:
    """抓包里最近一条地址含 part 的 claude.ai 请求的返回（JSON）；没有返回 {}"""
    cap.flush()
    start = cap.count - len(cap.records)
    for i in range(len(cap.records) - 1, -1, -1):
        rec = cap.records[i]
        if start + i < since:
            break
        if rec["method"] == method and urlsplit(rec["url"]).netloc == "claude.ai" and part in rec["url"] and rec["status"] == 200:
            try:
                data = json.loads(rec.get("resp_body") or "{}")
                return data if isinstance(data, dict) else {}
            except ValueError:
                return {}
    return {}


# ---------- 三段 ----------

def verify_domain(ctx, page, domain: str, limit: float) -> None:
    """第 1 段：验证域名。page 是管理后台那一页，已经确认域名那一行是 Unverified"""
    tab = open_admin_tab(ctx, page, lambda: page.get_by_text("Verify", exact=True).first, "点域名旁边的「Verify」")
    try:
        text = wait_text(ctx, tab, lambda t: "Verify your organization domain" in t or TXT_RE.search(t))
        if not TXT_RE.search(text):
            box = tab.get_by_label("Domain").or_(tab.locator("input[name=domain]")).first
            human.paste(ctx, box, domain)    # SSO 站点（WorkOS 配置页、IdP 登录页）的输入都粘贴进去（12-05 用户定）
            human.click(ctx, tab.get_by_role("button", name="Continue").first)
            text = wait_text(ctx, tab, lambda t: TXT_RE.search(t), 30)
        found = TXT_RE.search(text)
        if not found:
            raise RuntimeError(f"域名验证页上没有给出 TXT 记录的值，页面文字：{text[:200]!r}")
        value = found.group(0)
        publish_txt(ctx, domain, value)
        start = tab.get_by_role("button", name="Start verification")
        if visible(start):
            human.click(ctx, start.first)
            wait_text(ctx, tab, lambda t: "Checking your DNS records" in t, 20)
            ctx.log("已点「Start verification」，平台开始检查 DNS 记录")
        wait_until(ctx, lambda: "" if value in txt_records(domain) else "公共 DNS 上还查不到这条 TXT 记录", "TXT 记录生效", limit)
    finally:
        close_tab(tab)

    # 平台那边查到记录也要一点时间；管理后台要刷新才显示 Verified（用户 12-04：「需要刷新页面才会有验证成功」）
    def verified() -> str:
        text = reload_admin(ctx, page)
        return "" if "Unverified" not in text and "Verified" in text else "管理后台上域名还是 Unverified"
    wait_until(ctx, verified, "域名验证通过", max(limit, 120), every=10)


def setup_sso(ctx, page, domain: str, email: str, limit: float, auth_problem: str = "") -> str:
    """第 2 段：配置 SSO（Custom SAML）并做测试登录。返回 Entity ID。
    auth_problem：auth 解析那一步「等也等不好」的原因；元数据地址不能用时带着它立刻失败"""
    tab = open_admin_tab(ctx, page, lambda: page.get_by_role("button", name=re.compile(r"^\s*Set up SSO")).first, "点「Set up SSO」")
    entity = ""
    try:
        for _ in range(14):
            text = wait_text(ctx, tab, lambda t: any(k in t for k in ("Select your identity provider", "Step ", "Connection activated")), 30)
            if "Connection activated" in text:
                ctx.log("WorkOS：Connection activated")
                return entity
            step = re.search(r"Step (\d): ", text)
            if not step:
                if "Select your identity provider" not in text:
                    raise RuntimeError(f"SSO 配置页不是预期的样子：{text[:200]!r}")
                human.click(ctx, tab.locator(SAML_BUTTON).first)
                ctx.log("选了 Custom SAML")
                wait_text(ctx, tab, lambda t: "Step 1: " in t, 25)
                continue
            number = int(step.group(1))
            if number == 1:
                name = email.split("@")[0]
                human.paste(ctx, tab.locator("[data-testid=identity-provider-input]").first, name)
                ctx.log(f"第 1 步：IdP 名称填 {name}")
            elif number == 2:
                found = ACS_RE.search(text)
                if not found:
                    raise RuntimeError(f"第 2 步页面上没找到 ACS URL：{text[:200]!r}")
                entity = found.group(1)
                ctx.log(f"第 2 步：Entity ID {entity}，ACS {found.group(0)}")
                publish_idp(ctx, domain, entity, found.group(0))
            elif number == 3:
                if not entity:
                    # 接着上次做到一半的：回第 2 步把 Entity ID 读出来
                    tab.goto(tab.url.split("?")[0] + "?step=create-saml-application", timeout=45_000, wait_until="domcontentloaded")
                    continue
                url = metadata_url(domain, entity)
                if auth_problem and metadata_ready(url):
                    raise RuntimeError(f"IdP 元数据地址 {url} 不能用：{auth_problem}{NO_RETRY_MARK}")
                wait_until(ctx, lambda: metadata_ready(url), f"IdP 元数据地址 {url} 能访问", limit)
                human.paste(ctx, tab.locator("[data-testid=metadata-url-input]").first, url)
                ctx.log(f"第 3 步：元数据地址填 {url}")
            elif number == 4:
                ctx.log("第 4 步：属性说明，直接 Continue")
            elif number == 5:
                test_login(ctx, tab, email)
                tab.reload(timeout=45_000, wait_until="domcontentloaded")
                done = wait_text(ctx, tab, lambda t: "Connection activated" in t or "Step 5: " in t, 30)
                if "Connection activated" not in done:
                    raise RuntimeError(f"测试登录做完了，但 WorkOS 没显示 Connection activated：{done[:200]!r}")
                continue
            if number <= 4:
                human.click(ctx, tab.locator(NEXT).first)
                after = wait_text(ctx, tab, lambda t: f"Step {number}: " not in t or "Failed to fetch" in t, 30)
                if "Failed to fetch" in after:
                    raise RuntimeError("平台说拉不到 IdP 元数据（Failed to fetch SAML metadata）")
                if f"Step {number}: " in after:
                    raise RuntimeError(f"第 {number} 步点了 Continue 没往下走：{after[:200]!r}")
        raise RuntimeError("SSO 配置页来回了太多次还没做完")
    finally:
        close_tab(tab)


def test_login(ctx, tab, email: str) -> None:
    """第 5 步：测试 SSO 登录（authentik：邮箱 + 密码；老的白名单 IdP 只填邮箱）。"""
    link = tab.locator("a[href*=test-sign-in]").first
    setup_url = tab.url
    setup_host = urlsplit(setup_url).netloc
    # 新标签页在这台机器上经常停在空白（弹窗被拦/标签没导航），改成当前标签直接打开
    href = ""
    try:
        href = link.get_attribute("href") or ""
    except Exception:  # noqa: BLE001
        href = ""
    if href:
        # 页面上写的是相对地址（/p/<id>/test-sign-in?...），goto 只认完整地址
        href = urljoin(setup_url, href)
        ctx.log(f"第 5 步：在当前标签打开 IdP 登录（{href.split('?')[0]}）")
        try:
            tab.goto(href, timeout=90_000, wait_until="domcontentloaded")
        except Exception as e:  # noqa: BLE001
            ctx.log(f"打开 IdP 登录页时报错（继续试着填）：{str(e)[:120]}")
        idp = tab
    else:
        idp = open_in_new_tab(ctx, link, "第 5 步：点「Continue to sign-in」")
    try:
        try:
            import authentik
            from identity_store import load_account

            password = str(ctx.param("idp_password") or "") or str(load_account(ctx.name).get("idp_password") or "") \
                or authentik.cfg("default_password")
        except Exception:  # noqa: BLE001
            password = ""
        try:
            authentik.login(idp, email, password, log=ctx.log, timeout=150)
        except Exception as e:  # noqa: BLE001 - 老 IdP 只填邮箱
            ctx.log(f"按 authentik 的登录页填失败（{str(e)[:120]}），退回老写法：只填邮箱")
            try:
                idp.screenshot(path=str(__import__("pathlib").Path(ctx.identity_dir if hasattr(ctx, "identity_dir") else ".") / "idp-login.png"))
            except Exception:  # noqa: BLE001
                pass
            box = idp.locator("input[type=email]").first
            box.wait_for(state="visible", timeout=45_000)
            human.paste(ctx, box, email)
            human.click(ctx, idp.locator("button[type=submit]").first)
            ctx.log(f"IdP 登录页填了 {email}，点了登录")
        host = urlsplit(idp.url).netloc
        same_tab = idp is tab
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            # 同一个标签里做的：登录太快时这里读到的 host 已经是配置页自己的了，那也算跳回去了
            if idp.is_closed() or urlsplit(idp.url).netloc != host or (same_tab and host == setup_host):
                ctx.log("测试登录已从 IdP 跳回去")
                if same_tab:
                    back_to_setup(ctx, tab, setup_url)
                return
            ctx.sleep(0.5, 0.6)
        raise RuntimeError(f"在 IdP 登录页点了登录 60 秒还没跳走（这个邮箱不在白名单里？）：{body_text(idp)[:160]!r}{NO_RETRY_MARK}")
    finally:
        if idp is not tab:       # 同一个标签就是配置页本身，关了后面没法接着做
            close_tab(idp)


def back_to_setup(ctx, tab, setup_url: str) -> None:
    """测试登录是在配置页那个标签里做的：等 WorkOS 把结果页开出来（断言要先交到 ACS，不能抢着跳走），再回到配置页。"""
    setup_host = urlsplit(setup_url).netloc
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline and urlsplit(tab.url).netloc != setup_host:
        ctx.sleep(0.5, 0.6)
    try:
        tab.wait_for_load_state("domcontentloaded", timeout=20_000)
    except Exception:  # noqa: BLE001
        pass
    ctx.sleep(2, 3)
    ctx.log(f"测试登录之后落在 {tab.url.split('?')[0]}：{body_text(tab)[:160]!r}")
    tab.goto(setup_url, timeout=45_000, wait_until="domcontentloaded")


def enable_jit(ctx, page, cap) -> str:
    """第 4 段：开 JIT。返回一句结果"""
    reload_admin(ctx, page)
    mode = last_json(cap, "/enterprise_auth/v2/sso_settings").get("provisioning_mode")
    if mode in JIT_MODES:
        return f"JIT 本来就开着（{mode}）"
    human.click(ctx, page.get_by_text(JIT_TEXT, exact=True).first)
    save = page.get_by_role("button", name="Save", exact=True)
    save.first.wait_for(state="visible", timeout=15_000)
    since = cap.count
    human.click(ctx, save.first)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        mode = last_json(cap, "/enterprise_auth/v2/sso_settings", "PUT", since).get("provisioning_mode")
        if mode:
            break
        ctx.sleep(0.4, 0.5)
    if mode not in JIT_MODES:
        raise RuntimeError(f"点了 Save，但没看到 JIT 保存成功（接口返回的 provisioning_mode = {mode}）")
    return f"JIT 已开启（{mode}）"


RESTRICT_TEXT = "Restrict organization creation"
RESTRICT_KEY = "organization_creation_blocked"
# 文字那一行的开关是页面上第几个 [role=switch]：这几个开关大多没有名字，按位置认——和这行字上下最近的那个（差太远算没找到）
SWITCH_JS = r"""(text) => {
    const shown = el => { const r = el.getBoundingClientRect(); return r.width > 2 && r.height > 2; };
    const label = [...document.querySelectorAll('main *, body *')]
        .find(el => el.children.length === 0 && (el.textContent || '').trim() === text && shown(el));
    if (!label) return -1;
    const at = label.getBoundingClientRect(), mid = at.top + at.height / 2;
    let best = -1, gap = 1e9;
    [...document.querySelectorAll('[role=switch]')].forEach((el, i) => {
        if (!shown(el)) return;
        const r = el.getBoundingClientRect(), d = Math.abs(r.top + r.height / 2 - mid);
        if (d < gap) { gap = d; best = i; }
    });
    return gap <= 60 ? best : -1;
}"""


RESTRICT_FAIL_MARK = "Restrict organization creation 没打开"     # 结果里带这句 = 这一步没成（SSO 照样算配成）
TOAST_TEXT = re.compile(r"\b(settings updated|saved|changes saved|updated successfully)\b", re.I)     # 保存成功的提示，不是确认框


def restrict_creation(ctx, page, cap) -> str:
    """第 5 段：打开「Restrict organization creation」。返回一句结果。按 sso_settings 接口里的 organization_creation_blocked 判断"""
    if last_json(cap, "/enterprise_auth/v2/sso_settings").get(RESTRICT_KEY) is True:
        return f"{RESTRICT_TEXT} 本来就开着"
    label = page.get_by_text(RESTRICT_TEXT, exact=True).first
    label.wait_for(state="visible", timeout=20_000)
    try:
        label.scroll_into_view_if_needed(timeout=5000)
    except Exception:
        pass
    ctx.sleep(0.4, 0.6)
    index = page.evaluate(SWITCH_JS, RESTRICT_TEXT)
    if not isinstance(index, int) or index < 0:
        raise RuntimeError(f"管理后台上找不到「{RESTRICT_TEXT}」那一行的开关")
    switch = page.locator("[role=switch]").nth(index)
    if switch.get_attribute("aria-checked") == "true":
        return f"{RESTRICT_TEXT} 本来就开着"
    cap.mark(f"打开 {RESTRICT_TEXT}")
    since = cap.count
    human.click(ctx, switch)
    ctx.log(f"已点「{RESTRICT_TEXT}」的开关，等接口返回…")
    save = page.get_by_role("button", name="Save", exact=True).first
    dialog = page.locator("[role=dialog], [role=alertdialog]").first
    confirm = dialog.get_by_role("button", name=re.compile(r"^\s*(Restrict|Confirm|Enable|Turn on|Continue|Save|Yes)\b", re.I)).first
    saved = confirmed = False
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        sent = last_json(cap, "/enterprise_auth/v2/sso_settings", "PUT", since)
        if RESTRICT_KEY in sent:
            if sent[RESTRICT_KEY] is not True:
                raise RuntimeError(f"保存了，但接口返回的 {RESTRICT_KEY} = {sent[RESTRICT_KEY]}")
            return f"{RESTRICT_TEXT} 已开启"
        if not confirmed and visible(dialog):
            words = " ".join((dialog.inner_text() or "").split())
            if TOAST_TEXT.search(words):
                # 不是确认框，是保存成功后右下角弹的提示（「Settings updated.」，页面也用 role=dialog）。
                # 12-05 ajjkzka.cyou：保存请求 14:07:28 已经 200，这里先看到了提示、抓包还没记上那条请求，就当成确认框报错了，
                # 整个 SSO 被记成没配成。提示不用管，接着等保存的请求（成没成按数据包认）
                ctx.sleep(0.4, 0.5)
                continue
            # 弹了确认框：点确认；认不出确认按钮就把框里的字报出来，不乱点
            if not visible(confirm):
                raise RuntimeError(f"点开关后弹了一个确认框，认不出该点哪个按钮：{words[:200]!r}")
            ctx.log(f"弹了确认框：{' '.join((dialog.inner_text() or '').split())[:120]!r}，点确认")
            human.click(ctx, confirm)
            confirmed = True
        elif not saved and visible(save):
            human.click(ctx, save)      # 和开 JIT 一样：改完出现「Unsaved changes」，要点 Save
            saved = True
        ctx.sleep(0.4, 0.5)
    raise RuntimeError(f"点了「{RESTRICT_TEXT}」的开关，40 秒没看到保存成功的请求（开关现在 aria-checked={switch.get_attribute('aria-checked')}）")


def close_tab(tab) -> None:
    try:
        if not tab.is_closed():
            tab.close()
    except Exception:
        pass


def run(ctx):
    email = (ctx.email or ctx.name).strip().lower()
    if "@" not in email:
        raise RuntimeError("这个身份没有邮箱，配不了 SSO" + NO_RETRY_MARK)
    domain = email.rsplit("@", 1)[1]
    limit = float(ctx.param("dns_wait", 600) or 600)
    phase = str(ctx.param("phase", "all") or "all")
    if phase not in ("all", "setup", "finish"):
        raise ValueError(f"phase 只能是 all / setup / finish，现在是 {phase}")
    cap = net_capture.attach(ctx.context, ctx.name)
    cap.mark("配置 SSO" + {"all": "", "setup": "（第一段：验证域名 + 设置 SSO）", "finish": "（第二段：确认生效 → 开 JIT）"}[phase])
    # KEEP_PAGES 脚本：启动器不替我们挑页面、也不关新开的标签页。在已经开着 claude.ai 的那一页上做，没有就用当前页
    mine = [p for p in ctx.context.pages if urlsplit(p.url).netloc == "claude.ai"]
    page = mine[-1] if mine else ctx.page
    for other in list(ctx.context.pages):      # 上一次没做完（重试）留下的 WorkOS / IdP 标签页先关掉
        host = urlsplit(other.url).netloc
        if other is not page and (any(h in host for h in STRAY_HOSTS) or host == f"auth.{domain}"):
            close_tab(other)
    text = reload_admin(ctx, page)
    if domain not in text:
        raise RuntimeError(f"管理后台的域名一栏里没有 {domain}（不是这个团队的管理员？），当前 {page.url}{NO_RETRY_MARK}")
    done = []
    sso_done = visible(page.get_by_role("button", name=re.compile(r"^\s*Manage SSO")))

    def connected() -> str:
        reload_admin(ctx, page)
        return "" if last_json(cap, "/enterprise_auth/v2/sso_settings").get("sso_enabled") is True else "sso_enabled 还不是 true"

    if phase == "finish":
        # 第二段：第一段设置好 SSO 之后做了别的设置（管理员席位、升级席位），这时 SSO 多半已经生效（要 50 秒左右）。
        # 确认管理后台显示已连接，再开 JIT。没生效就再等一会儿，等不到就报错（第一段可能没做成）
        if "Unverified" in text:
            raise RuntimeError(f"{domain} 还没验证（先做第一段：验证域名 + 设置 SSO）{NO_RETRY_MARK}")
        if connected():
            ctx.log("SSO 还没显示已连接，等它生效…")
            wait_until(ctx, connected, "管理后台显示 SSO 已连接", 150, every=6)
        done.append("SSO 已生效（管理后台显示已连接）")
        return finish(ctx, page, cap, domain, done)
    # auth.<域名> 的解析：SSO 还没配的话一开始就加上，和验证域名同一步做，后面几步进行时它有时间生效
    auth_problem = "" if sso_done else publish_auth(ctx, domain)

    if "Unverified" in text:
        verify_domain(ctx, page, domain, limit)
        done.append("域名验证通过")
        text = body_text(page)
    else:
        done.append("域名本来就验证过")

    if sso_done:
        done.append("SSO 本来就配好了")
    else:
        entity = setup_sso(ctx, page, domain, email, limit, auth_problem)
        if phase == "setup":
            # 第一段到这里：测试登录过了，生效要等 50 秒左右——不在这里干等，开team车先去做别的设置，最后跑第二段确认
            done.append("SSO 已设置、测试登录成功，等它生效" + (f"（Entity ID {entity}）" if entity else ""))
        else:
            # 刷新页面确认（用户定的顺序：测试 SSO 登录 → 刷新页面 → 成功后开 JIT）
            wait_until(ctx, connected, "管理后台显示 SSO 已连接", 90, every=6)
            done.append("SSO 已配置、测试登录成功" + (f"（Entity ID {entity}）" if entity else ""))
    if phase == "setup":
        close_others(ctx, page)
        return f"{domain}：" + "；".join(done)
    return finish(ctx, page, cap, domain, done)


def close_others(ctx, page) -> None:
    """测试登录跳回来时可能多留下一个管理后台的标签页：只留做事的这一个。
    只关 claude.ai 和 SSO 相关（WorkOS、IdP、sso.claude.com）的标签页；人在窗口里自己开的别的网站（比如 platform.claude.com）不动"""
    domain = ""
    try:
        domain = (ctx.email or ctx.name).strip().lower().rsplit("@", 1)[1]
    except Exception:
        pass
    for other in list(ctx.context.pages):
        host = urlsplit(other.url).netloc
        if other is not page and (host == "claude.ai" or any(h in host for h in STRAY_HOSTS) or (domain and host == f"auth.{domain}")):
            close_tab(other)


def finish(ctx, page, cap, domain: str, done: list) -> str:
    """SSO 已连接之后：开 JIT，（勾了的话）开 Restrict organization creation。返回整句结果"""
    if ctx.param("jit", True):
        done.append(enable_jit(ctx, page, cap))
    if ctx.param("restrict", False):
        # JIT 开好就算 SSO 配成了（12-05 用户：「开启JIT后可以标记成功」）：Restrict 这一步出错只记一笔，不让整步失败。
        # 结果那句话里带 RESTRICT_FAIL_MARK，开team车看到它就在队伍记录的 sso.restrict 里记 false
        try:
            done.append(restrict_creation(ctx, page, cap))
        except Exception as e:
            if type(e).__name__ == "TaskCancelled":
                raise
            ctx.log(f"{RESTRICT_TEXT} 没打开（不影响 SSO，SSO 和 JIT 已经好了）：{e}")
            done.append(f"{RESTRICT_FAIL_MARK}：{str(e)[:120]}")
    close_others(ctx, page)
    return f"{domain}：" + "；".join(done)
