# # """删除 sso.py 创建的组 / Provider / 应用（以及应用上的组绑定）"""
# from sso import call, ApiError, DOMAIN

# # 按这次运行的输出填写
# GROUP_UUID = "97850e74-db2b-46da-a495-f97b34bc13af"
# PROVIDER_PK = 23
# APP_UUID = "79ed732f-ab1f-442b-88ec-01c309befd86"

# slug = "claude-" + DOMAIN.strip().lower().replace(".", "-")


# def delete(desc, path):
#     try:
#         call("DELETE", path)
#         print(f"已删除 {desc}")
#     except ApiError as e:
#         if e.status == 404:
#             print(f"{desc} 已不存在")
#         else:
#             print(f"删除 {desc} 失败: {e}")


# # 1) 应用上的组绑定
# for b in call("GET", f"/policies/bindings/?target={APP_UUID}")["results"]:
#     delete(f"绑定 {b['pk']}", f"/policies/bindings/{b['pk']}/")

# # 2) 应用（按 slug 删）
# delete(f"应用 {slug}", f"/core/applications/{slug}/")

# # 3) Provider
# delete(f"Provider {PROVIDER_PK}", f"/providers/saml/{PROVIDER_PK}/")

# # 4) 组
# delete(f"组 {GROUP_UUID}", f"/core/groups/{GROUP_UUID}/")

# """删除第 2 次运行残留的用户 4865（只删邮箱属于自己域名的）"""
from sso import call, DOMAIN

USER_PK = 4865

u = call("GET", f"/core/users/{USER_PK}/")
print(f"pk={u['pk']} username={u['username']} email={u['email']}")
if (u.get("email") or "").lower().endswith("@" + DOMAIN.lower()):
    call("DELETE", f"/core/users/{USER_PK}/")
    print("已删除")
else:
    print("邮箱不是你的域名，没有删除，请人工确认")