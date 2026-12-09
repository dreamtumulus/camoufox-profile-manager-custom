"""distill5 供应商后台（https://distill5.iwz.cc），用户叫它 **D5**。和 Citywind、CCMAX2、F2、ccgateways 是同一套后台（11-16 核对过：
/api/auth/admin-login 回同样的报错，/api/admin/oauth-accounts、groups、account-policy-templates 都在且要登录；
前端 bundle 文件名和 F2 不同，应是同一套的另一个版本），直接用 Citywind 的实现；单独一个类型是为了面板上显示、
一键上架里单独一个勾选（11-16 用户要求"这个也加入和F2一样"）。

2026-12-05 用户给了新版的抓包 docs/D5授权.har（「也是Citywind系列 和ccgateways一样的架构 一样的上架流程」），逐个对过：
- 接口和 ccgateways 一样：cc-disguise-templates、account-policy-templates、outbound-proxies、auth-url、exchange；
  授权链接直接是 claude.ai/oauth/authorize，回调 console.anthropic.com/oauth/code/callback。
- 分组只有一个 default（供应商可选），和代码自己取的一样。
- **策略模板选的是「0 通用速刷模板」，不是平台默认的「0 通用慢速模板」** → POLICY_TEMPLATE = "速刷"。
- 平台上有 CC 伪装模板（cc-2.1.321-cli，标了默认），但网页上架的 exchange **没带 cc_template_id** → 照抓包不带（CC_TEMPLATE 保持 False）。
- onboarding-config 对供应商账号回 403（"Not available for vendor accounts"），用不着。
抓包里回填用的是假授权码（平台回 502 invalid_grant），**没有成功上架的样本**；12-05 只读核对过（登录、分组、策略模板、CC 模板、账号列表），
平台上当时一个号都没有。用量照 Citywind 一套的 stats.claude_utilization 读（见 citywind._usage），有了号再核对。
"""

from .citywind import Citywind


class Distill5(Citywind):
    TYPE = "distill5"
    LABEL = "D5"
    POLICY_TEMPLATE = "速刷"
