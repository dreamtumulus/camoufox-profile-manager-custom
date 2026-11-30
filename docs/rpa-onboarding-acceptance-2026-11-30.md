# RPA 上号验收记录（2026-11-30）

状态：**多系统真实链路已走通；S1 成功路径因通道关闭暂不可测。**

环境：本项目从源码启动；rpa-platform `7c60d1f`（`127.0.0.1:18000`）；应用自带 Camoufox；真实 Claude 账号 `frances.foster@barolo.study`；分组 `S1-test`，配置 `S1-test 001`。

## 1. 结果摘要

| 场景 | 系统 | 结果 |
| --- | --- | --- |
| 新号、同一行两个系统 | S1（`ccmax`）+ ClaudeGateway（`iwz`） | S1 **创建失败**（S1 关闭上号通道，原话已记录）；ClaudeGateway **已接入**，记「已上号」 |
| 两个都有结果后 | — | 整个浏览器自动关闭，配置释放；配置表只剩 S1 未上号 |
| 记录 | — | 两条新记录：ClaudeGateway `done`、S1 `failed` 并带原因；S1 的原话在「原因」列 |
| 安全 | — | 数据库、日志、接口里没有授权码、授权链接、链接 state、密钥 |

![两个系统跑完后的页面：ClaudeGateway 已上号，S1 未上号](screenshots/rpa-onboarding-multi.png)

![操作记录：S1 失败带原因，ClaudeGateway 已接入](screenshots/rpa-onboarding-multi-records.png)

## 2. 这一次的时间线

同一行、两个系统、新账号 `frances.foster@barolo.study`：

| 时间 | 发生了什么 |
| --- | --- |
| 19:55:35 | 点「上号」；浏览器启动，进入 claude.ai；监听 S1 和 ClaudeGateway |
| 19:56:53 | 新号登录后到 onboarding；S1 开始取单 |
| 19:56:55 | S1 单号 `CCMAX-ACC-20261130-000009` |
| 19:57:01 | S1 授权链接打开；接着 ClaudeGateway 开始取单 |
| 19:57:04 | ClaudeGateway 单号 `IWZ-ACC-20261130-000003` |
| 19:57:08 | ClaudeGateway 授权链接打开（两个标签页都开着） |
| 19:57:16 / 19:57:21 | 两边先后进入「等待复制授权码…」 |
| 19:57:30 | ClaudeGateway 提交授权码 |
| 19:57:34 | S1 提交授权码 |
| 19:57:36 | ClaudeGateway **已上号**，写 `done` 记录，记已上号 |
| 19:57:39 | S1 **创建失败**：`订阅档位 team（Standard 席位） 不支持上号`，写 `failed` 记录并带原因 |
| 19:57:42 | 两个系统都有结果，整个浏览器自动关闭；`/progress` 变空 |

核对：

- 订单：`IWZ-ACC-20261130-000003` = `succeeded`；`CCMAX-ACC-20261130-000009` = `create_failed` 并带 S1 原话。
- 已上号：`(配置, frances.foster@barolo.study, iwz)`；S1 没有。
- 记录：`iwz` = `done`（原因空）；`ccmax` = `failed`（原因是 S1 原话）。
- 审计：两条 `open_rpa_auth_link`，`submit_rpa_auth_code` 一条 success、一条 failure。
- 页面：S1 面板「待上号 1 · 已上号 0」，ClaudeGateway「待上号 0 · 已上号 1」；配置表 S1 未上号、ClaudeGateway 已上号；「上号」按钮仍可点（S1 还能再试）。
- 安全：`grep` 应用日志，没有授权码、链接、state、单号；数据库导出没有授权码和链接。

## 3. 第一次 S1 失败（旧账号）

用 `harold.hawthorne@barolo.study`、只勾 S1 时，S1 返回同一个「订阅档位 team（Standard 席位） 不支持上号」。你确认这是 **S1 已关闭上号通道** 的正常业务结果，不是应用或平台故障。应用当时的表现：

- 订单 `CCMAX-ACC-20261130-000008` 记 `create_failed`；
- 记录 `failed`，但那次是加「原因」列之前，所以原因一栏为空；
- 界面红字显示 S1 原话，未记已上号，按钮还能点；
- 审计 failure；数据库、日志无码无链接。

## 4. 这轮发现并修好的三处

| 问题 | 修法 | 验证 |
| --- | --- | --- |
| 点真实「Copy code」没被识别（按钮文字前有一个 aria-hidden 图标字符，锚定正则不匹配） | 改为在按钮文字里查找 `copy code`；补真实结构的浏览器测试 | 新号这次点击后 19:57:30/34 正常提交 |
| 失败原因只在行上，浏览器一关就没了 | 记录表加 `reason`，失败/未知保存平台原话；抽屉加「原因」列（窄屏隐藏） | 这次 S1 记录里能看到 S1 原话 |
| 有结果后浏览器一直开着 | 成功/创建失败/未知都关整个浏览器；多系统等所有系统都有结果再关；没取到链接的失败保留浏览器以便重试 | 19:57:42 浏览器自动关闭 |

## 5. 自动化验证

- 后端 RPA 相关 **342 项**通过。
- 全套 `tests/unit tests/integration`（不含 `test_system_proxy.py`，原因同前）：**3186 通过、22 跳过、0 失败**。
- `ruff check`、`ruff format --check` 通过；RPA 模块 `mypy` 通过。
- 前端：`tsc`、`eslint` 通过；单测 **97 项**；页面测试 **73 项**在 Chrome 里通过（含「浏览器关闭后重读范围」和「记录原因列」）。
- 新增真浏览器测试 `tests/browser/test_rpa_copy_button.py`：按真实按钮结构（图标 + 文字）点图标和点文字都算一次，通过。

## 6. 还没有验证的

- **S1 成功路径**：S1 通道关闭，暂时无法成功；等它重开后再验。S1 的失败路径已经验证。
- **ClaudeGateway 的失败/未知分支**：这次它成功了；失败/未知由单元和接口测试覆盖，没有在真实平台上强制造这两种结果。
- **链接过期、手动关浏览器、应用重启**：还没在真实链路上走。自动关浏览器的路径这次已经走到。
- **打包后的安装版、Windows、Linux**：没有试。
- 真实平台里 ClaudeGateway 这次真的建出了一个账号（`IWZ-ACC-20261130-000003`），需要你在账号池核对/清理。S1 两次都是 `failed`；第一次你已在账号池确认没有建出账号，第二次是同样的失败结果，建议再核对一次。

## 7. 现场数据（供清理）

- 订单：`CCMAX-ACC-20261130-000007`（opened，已过期）、`000008`（create_failed）、`000009`（create_failed）、`IWZ-ACC-20261130-000003`（succeeded）。
- 记录：3 条（id 1 旧 S1 失败无原因；id 2 ClaudeGateway done；id 3 S1 failed 带原因）。
- 已上号：`S1-test 001` / `frances.foster@barolo.study` / `iwz`。
- 配置邮箱现在是 `frances.foster@barolo.study`；两个系统都仍勾选；浏览器已关闭。
