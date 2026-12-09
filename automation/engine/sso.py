#!/usr/bin/env python3
"""
在 authentik (auth.priru.org) 上为 Claude 组织创建 SAML SSO：
组 -> SAML Provider -> 应用 -> 组绑定 -> 用户（随机密码）

填好下面「需要填写」部分，然后直接运行：python claude_sso.py
"""
import json
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# ==================== 需要填写 ====================
TOKEN = ""
DOMAIN = ""
AUDIENCE = ""
ACS_URL = ""
USERS = []
PASSWORD = ""
ROLLBACK_ON_FAIL = True                                 # 中途失败时删除本次已创建的对象
USE_PROXY = False                                        # True 走系统代理(HTTPS_PROXY)；连接老断就改 False 直连
RESET_EXISTING_PASSWORD = False                         # 复用已存在的用户时是否重置密码
RETRIES = 4                                             # 网络错误最多尝试次数
# ==================================================

API = ""
BASE = ""

# 复用朋友 authentik 里现有的配置，一般不用改
AUTHORIZATION_FLOW = ""
INVALIDATION_FLOW = ""
NAME_ID_MAPPING = ""
SIGNING_KP = ""
PROPERTY_MAPPINGS = []

HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "User-Agent": "curl/8.5.0",  # 不带这个经常 403
    "Content-Type": "application/json",
    "Accept": "application/json",
}

# 不走代理时显式清空代理设置，否则 urllib 会读 HTTPS_PROXY 环境变量
_opener = (urllib.request.build_opener() if USE_PROXY
           else urllib.request.build_opener(urllib.request.ProxyHandler({})))


class ApiError(Exception):
    def __init__(self, msg, status=None):
        super().__init__(msg)
        self.status = status


class NetworkError(ApiError):
    pass


def call(method: str, path: str, data=None, retries: int = RETRIES):
    """发请求；网络错误和 502/503/504 自动重试。retries=1 表示不重试"""
    body = json.dumps(data).encode() if data is not None else None
    for attempt in range(1, retries + 1):
        req = urllib.request.Request(API + path, data=body, method=method, headers=HEADERS)
        try:
            with _opener.open(req, timeout=30) as r:
                raw = r.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")
            if e.code in (502, 503, 504) and attempt < retries:
                err = f"HTTP {e.code}"
            else:
                raise ApiError(f"{method} {path} -> HTTP {e.code}: {detail}", e.code) from None
        except OSError as e:  # 包括 URLError、SSL EOF、连接重置、超时
            err = getattr(e, "reason", e)
            if attempt >= retries:
                raise NetworkError(f"{method} {path} -> 网络错误: {err}") from None
        wait = attempt * 2
        print(f"  {method} {path} 出错({err})，{wait}s 后重试 [{attempt}/{retries}]", file=sys.stderr)
        time.sleep(wait)


def create(path: str, data: dict, find):
    """POST 创建对象。网络中断时请求可能其实已经成功，所以重试前先用 find() 查一遍，避免重复创建"""
    for attempt in range(1, RETRIES + 1):
        if attempt > 1:
            existing = find()
            if existing:
                print(f"  上次请求实际已成功，复用已创建的对象", file=sys.stderr)
                return existing
        try:
            return call("POST", path, data, retries=1)
        except NetworkError as e:
            if attempt >= RETRIES:
                raise
            wait = attempt * 2
            print(f"  {e}，{wait}s 后重试 [{attempt}/{RETRIES}]", file=sys.stderr)
            time.sleep(wait)


def find_one(path: str, **params):
    """按条件查列表接口，返回第一个结果或 None"""
    q = urllib.parse.urlencode(params)
    results = call("GET", f"{path}?{q}")["results"]
    return results[0] if results else None


def main():
    if not TOKEN:
        sys.exit("请先在脚本开头填写 TOKEN")

    domain = DOMAIN.strip().lower()
    slug = "claude-" + domain.replace(".", "-")
    group_name = f"{domain}-user"
    app_name = f"Claude ({domain})"
    created = []  # (描述, 删除路径)，失败时倒序删除
    accounts = []

    try:
        # 1) 建组
        group = create("/core/groups/", {"name": group_name, "is_superuser": False},
                       lambda: find_one("/core/groups/", name=group_name))
        group_uuid = group["pk"]
        created.append((f"组 {group_name}", f"/core/groups/{group_uuid}/"))
        print(f"[1/5] 组已创建  GROUP_UUID={group_uuid}")

        # 2) 建 SAML Provider
        provider = create("/providers/saml/", {
            "name": app_name,
            "authorization_flow": AUTHORIZATION_FLOW,
            "invalidation_flow": INVALIDATION_FLOW,
            "acs_url": ACS_URL.strip(),
            "audience": AUDIENCE.strip(),
            "issuer": domain,
            "sp_binding": "post",
            "name_id_mapping": NAME_ID_MAPPING,
            "property_mappings": PROPERTY_MAPPINGS,
            "signing_kp": SIGNING_KP,
            "sign_assertion": True,
            "sign_response": False,
            "digest_algorithm": "http://www.w3.org/2001/04/xmlenc#sha256",
            "signature_algorithm": "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256",
            "assertion_valid_not_before": "minutes=-5",
            "assertion_valid_not_on_or_after": "minutes=5",
            "session_valid_not_on_or_after": "minutes=86400",
        }, lambda: find_one("/providers/saml/", name=app_name))
        provider_pk = provider["pk"]
        created.append((f"Provider {provider_pk}", f"/providers/saml/{provider_pk}/"))
        print(f"[2/5] Provider 已创建  PROVIDER_PK={provider_pk}")

        # 3) 建应用（authentik 的应用接口按 slug 定位）
        app = create("/core/applications/", {
            "name": app_name,
            "slug": slug,
            "provider": provider_pk,
            "meta_launch_url": f"https://claude.ai/login?sso_domain={domain}",
            "policy_engine_mode": "any",
        }, lambda: find_one("/core/applications/", slug=slug))
        app_uuid = app["pk"]
        created.append((f"应用 {slug}", f"/core/applications/{slug}/"))
        print(f"[3/5] 应用已创建  APP_UUID={app_uuid}")

        # 4) 组绑定到应用，target 必须是应用 UUID
        def find_binding():
            rows = call("GET", f"/policies/bindings/?target={app_uuid}")["results"]
            return next((b for b in rows if b.get("group") == group_uuid), None)

        binding = create("/policies/bindings/", {
            "target": app_uuid, "group": group_uuid,
            "order": 0, "enabled": True, "timeout": 30,
        }, find_binding)
        created.append(("组绑定", f"/policies/bindings/{binding['pk']}/"))
        print("[4/5] 组已绑定到应用")

        # 5) 建用户 + 随机密码（用户名用完整邮箱，避免和 authentik 上其他用户重名）
        for username, name in USERS:
            email = f"{username}@{domain}"
            user = find_one("/core/users/", username=email)
            if user:
                if (user.get("email") or "").lower() != email.lower():
                    raise ApiError(f"用户名 {email} 已被占用，且邮箱是 {user.get('email')}，不是你的账号，请换一个用户名")
                call("POST", f"/core/groups/{group_uuid}/add_user/", {"pk": user["pk"]})
                print(f"  {email} 已存在 (pk={user['pk']})，已加入组")
                if not RESET_EXISTING_PASSWORD:
                    accounts.append((email, "(沿用原密码)"))
                    continue
            else:
                user = create("/core/users/", {
                    "username": email, "name": name, "email": email,
                    "path": "users", "type": "internal",
                    "groups": [group_uuid], "is_active": True,
                }, lambda u=email: find_one("/core/users/", username=u))
                created.append((f"用户 {email}", f"/core/users/{user['pk']}/"))
            # pw = secrets.token_urlsafe(14)
            call("POST", f"/core/users/{user['pk']}/set_password/", {"password": PASSWORD})  # 设密码可安全重试
            accounts.append((email, PASSWORD))
        print(f"[5/5] 用户已处理 {len(accounts)} 个")

    except (ApiError, KeyError) as e:
        print(f"\n失败: {e}", file=sys.stderr)
        if created and ROLLBACK_ON_FAIL:
            print("开始回滚已创建的对象…", file=sys.stderr)
            for desc, path in reversed(created):
                try:
                    call("DELETE", path)
                    print(f"  已删除 {desc}", file=sys.stderr)
                except ApiError as de:
                    if de.status == 404:
                        print(f"  {desc} 已不存在", file=sys.stderr)
                    else:
                        print(f"  删除 {desc} 失败，请到后台手动删: {de}", file=sys.stderr)
        sys.exit(1)

    print("\n===== 填回 Claude 后台 =====")
    print(f"IdP Metadata URL: {BASE}/application/saml/{slug}/metadata/")
    print(f"SSO URL (POST):   {BASE}/application/saml/{slug}/sso/binding/post/")
    print(f"Issuer:           {domain}")
    print(f"测试登录:         https://claude.ai/login?sso_domain={domain}")
    if accounts:
        print("\n===== 账号（只显示这一次，请保存） =====")
        for email, pw in accounts:
            print(f"{email}  {pw}")


if __name__ == "__main__":
    main()