"""ccgateways 供应商后台（https://supper.ccgateways.com）。和 Citywind、CCMAX2、F2、distill5 是同一套后台
（2026-12-05 用户给的「docs/supper.ccgateways.com上架.har」逐个接口对过：admin-login、oauth-accounts 列表、groups、
account-policy-templates、outbound-proxies、auth-url、exchange 的地址和字段都一样），直接用 Citywind 的实现；
单独一个类型是为了面板上显示 ccgateways、一键上架里单独一个勾选（12-05 用户：「这个是Citywind系列的 完成对接」）。
名字叫 ccgateways，不叫 supper（12-05 用户：「名字改成 ccgateways 不能叫supper」；supper 只是网址里的子域名）。

比 Citywind 新的地方（这个后台的版本更新）：
- 上架回填（exchange）多带一个 cc_template_id：平台的「CC 伪装模板」，GET /api/admin/cc-disguise-templates 给列表
  （抓包时只有一个 cc-2.1.314-cli，不是默认的，网页上架时带的就是它）。CC_TEMPLATE = True 让 Citywind.onboard 带上。
- 登录多一个 captcha_token（抓包时平台没开验证码，GET /api/auth/admin-login/captcha 回 enabled=false，发的是空串）；
  不带也能登录（12-05 实测）。平台以后开了验证码，这里登录会失败，要另想办法。
- onboarding-config 回 outbound_proxy_required=true（上架必须有出口代理）；抓包里网页用的是 auto（平台从已上传的代理里挑）。
- 授权链接直接是 claude.ai/oauth/authorize，回调地址是 console.anthropic.com/oauth/code/callback（别家是 platform.claude.com），
  scope 里没有 org:create_api_key。授权那一段不受影响（回调地址、scope 都是照链接里的发）。
- 平台上别人手动上架的号账号名不是邮箱（网页上架不填名字），但 email 字段是明文，面板按它对身份；
  我们上架时账号名填身份邮箱。

抓包里回填用的是假授权码，平台回的是 Cloudflare 的 502 页面（不是 JSON）——**没有成功上架的样本**，
成功后的返回按 Citywind 的处理；第一次用真号跑要核对。
"""

from .citywind import Citywind


class Ccgateways(Citywind):
    TYPE = "ccgateways"
    LABEL = "ccgateways"
    CC_TEMPLATE = True
    # 分组只放默认组 default（12-05 用户：「不要选择 no-fable-5-2 这个分组 默认组就可以」）。
    # 原来照 Citywind 一套「允许供应商选的全选」，default 和 no-fable-5-2 都放了（网页上架抓包里也是两个都勾）
    DEFAULT_GROUP_ONLY = True
    # 流程没交成员代理也能上架：出口代理让平台从供应商自己上传的那些里挑（网页上架抓包里就是 auto）。
    # 12-10 用户的这台机器没配「源代理 + 子域名」，平台上有 19 条可绑定的出口代理。team_onboard 看这个
    NEEDS_FLOW_PROXY = False
