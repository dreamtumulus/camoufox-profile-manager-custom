# RPA 上号全流程验收方案

日期：2026-11-30。状态：**方案，已执行（多系统真机）；结果见 [验收记录](rpa-onboarding-acceptance-2026-11-30.md)。** 依据：本项目 `acd7526` 加本次改动；rpa-platform `7c60d1f`（新增第二个系统 S1 / `ccmax`）。应用从源码启动，RPA 平台在 `127.0.0.1:18000`，连接已保存。**S1 的上号通道已经关闭**，S1 成功路径暂时不可测；S1 返回的「订阅档位 team（Standard 席位） 不支持上号」是它自己的业务结果，失败路径已验。

这份方案测的是**真实链路**：真实的桌面端、应用自带的 Camoufox、真实 claude.ai、真实 Claude 账号、真实 RPA 平台，以及真实建号。已经用替身平台和替身页面验证过的部分（第三步的单元/接口/页面测试、真浏览器 + 替身平台、真实平台只读页面）不在这里重复，只作为前置检查。

## 1. 目标

从配置表点「上号」开始，走完：

```text
点「上号」
  → 打开这一行配置自己的浏览器（Camoufox，最大化）并进入 claude.ai
  → 人工登录，地址从 /login 到 /onboarding
  → 为勾选的每个系统取单号、取授权链接，在新标签页打开
  → 人工同意授权，到 callback 页点「Copy code」
  → 应用回填 code#state
  → 平台建号，返回结果
  → 关闭授权码标签页，写操作记录，记「已上号」
  → 配置表、面板数量、按钮状态跟着变
```

要证明的不只是「页面能点」，而是**每一段都有可核对的证据**：订单号、平台状态、记录、已上号、审计、界面，以及链接和授权码没有被保存。

## 2. 范围

做：

- 单系统全流程（ClaudeGateway / `iwz`）。
- 同一行两个系统（S1 / `ccmax` + ClaudeGateway）。
- 链接过期后再点、平台拒绝、浏览器关闭、应用重启后的行为。
- 记录抽屉、配置范围数量、按钮能否再点。
- 链接、授权码、密钥不进数据库、日志和接口。

不做：

- 「自动上号」页、1DayAPI、「Claude Team 上号」页。
- Firefox 随手浏览器（只做一次开/关回归）。
- 打包后的安装版（另开一轮）。

### 2.1 两条轨道

| | A 自动全流程 | B 真机验收 |
| --- | --- | --- |
| 用什么 | 真应用代码 + 真 Camoufox + 替身 RPA 平台 + 本地拦截的 claude.ai / callback 页面 | 真应用 + 真 RPA 平台 + 真 Claude 账号 |
| 覆盖 | 从点「上号」的接口到取单、取链接、回填、记录、已上号、关标签页；链接和码不落盘 | 在 A 之上，再验真实 claude.ai 页面和真实平台建号 |
| 副作用 | 没有：临时数据库、临时配置、替身平台，不建真号 | 会在平台上产生订单、在 ClaudeGateway/S1 建出真账号 |
| 代价 | 把现有的真浏览器脚本正式化成一个 `tests/browser/` 测试，约 1 分钟跑完 | 需要你登录/同意/点 Copy code，约 1–1.5 小时 |
| 何时 | 现在就能做，建议先做 | A 通过后再做 |

A 轨道不替代 B：它验证不了真实 claude.ai 的按钮字/地址路径，也验证不了真实平台接受授权码。但它能把「除了真实网站和真实平台之外」的所有环节固定成可重复的测试，B 出问题时更容易分清是应用还是真实页面/平台。

A 轨道的具体做法：

1. 新增 `tests/browser/test_rpa_onboarding_flow.py`（`pytest.mark.browser`，CI 的 `-m "not browser"` 会跳过，本机真跑）。
2. 临时数据库、临时配置、`tests/support/rpa.py` 的替身平台；真的启动应用自带的 Camoufox（带窗口），在它的 context 里拦截 `https://claude.ai/**` 和 `https://platform.claude.com/**`。
3. 调 `POST /rpa-onboarding/rows/{id}/open`（或等价的 manager 调用），在浏览器里从 `/login` 到 `/onboarding`；断言 `opened`、新标签页是 authorize 地址。
4. 点同意到 callback；断言 `awaiting_copy`；点「Copy code」；断言 `submitting → onboarded`、授权页关闭、记录 `done`、已上号写入、数据库里没有码和 state；再走一次平台拒绝→重点→成功的分支。
5. 在真机跑 `uv run pytest -m browser tests/browser/test_rpa_onboarding_flow.py`，把结果写进验收报告。

## 3. 现在的基础

| 已经验证的 | 证据 |
| --- | --- |
| 第三步的单元、接口、页面测试 | 后端 RPA 340 项；页面 72 项；`tsc`/`eslint`/97 项单测 |
| 真实浏览器 + 替身平台 | 0.95 秒回填；只调 1 次；数据库无码无 state；拒绝后标签页保留、再点成功 |
| 真实平台只读页面 | 列出 S1 和 ClaudeGateway；19 个配置；五个页面请求全 200 |
| 第二步的触发 | 真浏览器里 `/login → /onboarding` 后 0.1 秒取到链接 |

还没有验证、正是这轮要补的：

- 真实 claude.ai 登录后是否真的走 `/login → /onboarding`。
- 真实授权页的按钮是否就是「Copy code」、callback 地址是否就是那两个路径。
- 真实平台接受授权码、真的建出账号。
- 真实账号邮箱和这一行配置的邮箱是否一致。

## 4. 前置条件（开测前逐项打勾）

1. **平台**：`127.0.0.1:18000` 有应答；S1 和 ClaudeGateway 的常驻会话是 `ready`/`busy`/`recovering`；要测的系统已在系统管理里启用。
2. **连接**：应用「RPA 平台连接」显示密钥掩码、没有红字；点「刷新」能列出系统。
3. **应用**：从源码启动，页面是新的（有「等待复制授权码…」这些词）；桌面端窗口开着。
4. **测试配置**：指定**一个可丢弃的测试配置**，在「英国http」分组里、有邮箱；它的代理能打开 claude.ai。
5. **测试 Claude 账号**：一个**还没完成过 claude.ai onboarding 的账号**（新账号最好），邮箱最好就是这一行配置的邮箱；账号由你登录，我不碰密码。
6. **授权与副作用**：确认可以在 ClaudeGateway 和/或 S1 里真的建出账号；确认建出来的账号由谁清理。
7. **时间**：你有 30–60 分钟可以连续操作；测的时候不要有人在平台上关会话、停用密钥或跑别的单。
8. **记录基线**：现在订单 0、已上号 0、记录 0；开测前再记一次。

## 5. 角色

| 谁 | 做什么 |
| --- | --- |
| 我 | 开测前检查、切换勾选、点「上号」、观察进度、读本机接口和只读数据库、导出审计、记录耗时、截图（不带码）、最后写验收记录 |
| 你 | 选测试配置和 Claude 账号；在浏览器里登录、点同意、点「Copy code」；在平台执行台/账号池里核对建出的账号；失败场景里按需关会话/停密钥 |
| 都不做 | 不把密码、授权码、授权链接贴到对话或截图里；不在真实客户配置上试 |

## 6. 测试矩阵

| 编号 | 场景 | 系统 | 是否必做 | 通过标准 |
| --- | --- | --- | --- | --- |
| T1 | 单系统全流程 | ClaudeGateway | 必做，先做 | 1 单、1 条记录、已上号、平台真建号、链接和码不落盘 |
| T2 | 单系统全流程 | S1 | 必做（T1 通过后） | 同上，系统换成 S1 |
| T3 | 同一行两个系统 | S1 + ClaudeGateway | 必做 | 2 单、2 条记录、两个系统都显示已上号，互不影响 |
| T4 | 链接过期后再点 | ClaudeGateway | 必做 | 平台拒绝、标签页留着、行上是失败原因；再点「上号」能重新取链接并成功 |
| T5 | 浏览器中途关闭 | ClaudeGateway | 必做 | 进度停止、应用不崩、不为没有结果的流程写记录；重新点「上号」能重来 |
| T6 | 应用重启 | ClaudeGateway | 选做（放最后） | 监听结束、浏览器随应用关闭、行未上号；重启后可重来 |
| T7 | 平台拒绝/密钥失效 | 任一 | 选做 | 红字写平台原话或本机原因；恢复后能继续 |
| T8 | 记录与审计 | — | 必做 | 抽屉里能看到结果；审计三条动作；页面数量对得上 |

T1 不通过就不做 T3；先把单系统走顺。S1 通道已关闭，T2 的成功路径要等它重开；T1 的失败分支和「平台返回 failed」已经验过。

## 7. 逐步操作

### 7.1 开测快照

```bash
PID=$(pgrep -f 'camoufox_pm.desktop' | head -1)
PORT=$(lsof -nP -a -p "$PID" -iTCP -sTCP:LISTEN | awk 'NR==2{print $9}' | sed 's/.*://')
APP="http://127.0.0.1:$PORT"
echo "$APP"

curl -s "$APP/api/v1/rpa-onboarding/systems" | python3 -m json.tool
curl -s "$APP/api/v1/rpa-onboarding/scope" | python3 -m json.tool | head -40
curl -s "$APP/api/v1/rpa-onboarding/records?limit=5" | python3 -m json.tool
curl -s "$APP/api/v1/access/audit?limit=20" | python3 -m json.tool | head -60
```

数据库只读核对（不写）：

```bash
DB="file:$HOME/Library/Application Support/Camoufox Profile Manager/profiles.db?mode=ro"
sqlite3 "$DB" "select count(*) from rpa_onboarding_order;
select count(*) from rpa_onboarding_onboarded;
select count(*) from rpa_onboarding_record;"
```

截图：页面三块 + 配置表 + 连接块。记下所选的配置名、邮箱、勾选的系统。

### 7.2 T1：单系统 ClaudeGateway

1. 只勾 ClaudeGateway，取消 S1（页面上点勾选框，或 `PUT /api/v1/rpa-onboarding/systems/ccmax/picked {"picked": false}`；测完恢复）。
2. 点这一行的「上号」。**预期**：按钮「正在打开…」；Camoufox 最大化打开；地址 `https://claude.ai`；审计多一条 `open_rpa_row`；`POST /rows/{id}/open` 返回 200，`systems` 只有 `iwz`。
3. 你在浏览器里登录（确认从 `claude.ai/login` 进；如果已经是登录状态，先退出再登录，必须经过 `/login`）。
4. 地址变成 `/onboarding` 时**立刻**：后端取单、取链接，在新标签页打开 `claude.ai/oauth/authorize`。**预期**：几秒内进度从「正在取授权链接…」到「授权链接已打开」；审计 `open_rpa_auth_link`；`rpa_onboarding_order` 多一行 `opened`，有单号，没有链接。
5. 你在授权页点同意。**预期**：标签页到 `platform.claude.com/oauth/code/callback`；进度变「等待复制授权码…」（1 秒内）。
6. 你点「Copy code」。**预期**：进度「正在提交授权码…」；平台给出结果后，**整个浏览器关闭**（授权码页和 onboarding 页一起关），这一行从进度里消失；平台账号池出现新账号。
7. 核对：
   - 配置表这一行 ClaudeGateway 变绿「已上号」；按钮不能再点。
   - 面板标题「已上号」+1，「待上号」−1。
   - 抽屉里一条记录：配置名、邮箱、系统 ClaudeGateway、单号、已接入。
   - `GET /progress` 里这一行 `iwz` 是 `onboarded`。
   - `GET /scope` 里这一行的 `onboarded` 含 `iwz`。
   - 数据库：订单 `succeeded`；`rpa_onboarding_onboarded` 一行；记录 `done`。
   - 审计：`open_rpa_row`、`open_rpa_auth_link`、`submit_rpa_auth_code`（success）。
   - 平台执行台：这笔单 `succeeded`；账号池里的账号与这一行邮箱一致（不一致记下来，是发现）。
8. 安全核对：
   ```bash
   sqlite3 "$DB" "select * from rpa_onboarding_order order by id desc limit 1;"
   grep -cE "code_state|oauth/authorize|auth_link" "$HOME/Library/Application Support/Camoufox Profile Manager/desktop.log" || true
   ```
   授权码和链接不应出现在任何表、日志、`/progress` 回答里。截图不要截到 callback 页上的码。

### 7.3 T2：单系统 S1

重复 T1，只勾 S1（取消 ClaudeGateway）。注意 S1 是平台上新加的系统，流程和 iwz 一样；核对的是 `ccmax` 的单号、记录和平台账号。

### 7.4 T3：同一行两个系统

1. 勾选 S1 + ClaudeGateway；确认这一行两个系统都还是未上号。
2. 点「上号」，重复登录/onboarding。**预期**：按面板顺序一个系统一个系统地取链接；两个授权标签页先后打开。
3. 两个链接都要在**各自取到后的 3 分钟内**完成：点同意 → Copy code。两个都要做。
4. 核对：两张单、两条记录（结果都是已接入）、两个系统都变已上号；**两个系统都有结果后整个浏览器关闭**；平台两个账号池各多一个账号。
5. 如果其中一个失败：另一个不受影响；失败的那个行上是原因，可以重来；记录里只有成功的一个是 `done`。

### 7.5 T4：链接过期后再点

1. 单系统取到链接后，**等 3 分钟以上**，不点同意、不点 Copy code。
2. 再点「Copy code」。**预期**：平台拒绝（409 `BUSINESS_REJECTED` 或 502 `FLOW_STEP_FAILED` 之类），行上红字平台原话，标签页留着，没有新记录。
3. 保持 onboarding 标签页，再点「上号」。**预期**：不用重新登录，直接给失败的系统重新取单、取链接；完成后正常写记录、已上号。
4. 核对：本机旧单回到 `opened` 并记下这次拒绝的原因（平台侧那笔单按平台的有效期/结果走，可能已经 `expired`）；新单是 `succeeded`；只有新的一条记录。

### 7.6 T5 / T6：中断

- **T5 浏览器关闭**：等到「授权链接已打开」后，你手动关掉整个浏览器窗口。**预期**：进度不再更新；应用不崩；没有结果的流程不写记录（如果关闭前已经把码交给平台，平台有结果就照实记录）；再点「上号」能重新启动、重新登录、重新走。
- **T6 应用重启**：在链接打开、还没点 Copy code 时重启应用。**预期**：浏览器跟着关；监听结束；这一行没有新增记录；重启后这一行仍是未上号，可以重来。如果平台已经点了创建，账号可能已经建出，要到账号池核对。放最后做，因为它会关掉所有浏览器。

### 7.7 T7：平台侧拒绝（可选）

- 在平台执行台关掉某个系统的会话，再点 Copy code/重新取链接。**预期**：`SESSION_NOT_READY: …` 原话红字；标签页保留；平台重开后能重来。
- 在平台停用这把密钥，再点「刷新」。**预期**：连接块红字「密钥无效或已被停用」；系统这一块不列面板，写密钥无效；恢复密钥后正常。

### 7.8 T8：记录与审计

打开「查看操作记录」，确认最新的记录在最上面，列是时间、配置、系统/单号、结果、原因；数量与数据库一致。失败/未知的记录里原因写平台原话。`GET /access/audit` 里按动作过滤 `open_rpa_row`、`open_rpa_auth_link`、`submit_rpa_auth_code`。

## 8. 判定与停止

一条算通过，要同时满足：

- 进度状态的顺序对（`opened` → `awaiting_copy` → `submitting` → `onboarded`），没有跳步或卡住。
- 平台订单最终 `succeeded`，账号真的建出来。
- 记录、已上号、界面、数量四处一致。
- 授权码和链接不落盘、不进日志。
- 平台给出结果后整个浏览器被关；没取到链接的失败保留浏览器，方便重试。

立即停止并保留现场：

- 登录/同意的是**非测试账号**，或选错配置。
- 数据库、日志或接口里出现授权码、链接、密钥。
- 平台出现不属于这次测试的订单。
- 应用崩溃、重复提交、同一系统重复建号。
- 两张链接都过期且无法重试。

## 9. 安全、清理与回滚

- 只用你指定的测试配置和测试 Claude 账号；不碰客户配置。
- 真实副作用：平台上会产生订单；ClaudeGateway/S1 里会建出账号。平台没有取消/删除账号的接口，清理要在平台执行台/账号池里由你完成。
- 记下每张单号、建出的账号标识、时间；验收报告里列出来，方便你清理。
- 不在对话、截图、文档里放密码、授权码、授权链接、密钥。
- 测完恢复勾选（S1、ClaudeGateway 按你原来的选择），关掉测试浏览器；应用保持运行或按需退出。

## 10. 顺序与时间

1. 前置检查 + 快照：10 分钟。
2. T1 ClaudeGateway：15–20 分钟（含登录）。
3. T2 S1：10–15 分钟。
4. T3 两个系统：20–30 分钟（两个链接要在 3 分钟内各完成一次）。
5. T4 过期重试：10 分钟（等 3 分钟）。
6. T5 浏览器关闭：5 分钟；T6 应用重启：5 分钟；T7 可选。
7. 核对、记录、清理：15 分钟。

合计约 1.5 小时，建议分两次：先 T1，再 T2/T3。

## 11. 需要你确认的四件事

1. **用哪个测试配置和 Claude 账号？** 配置要在「英国http」分组里、有邮箱；Claude 账号最好是没完成过 onboarding 的新账号，邮箱最好与配置邮箱一致。请告诉我配置名（或行号）和账号来源，密码不用给我。
2. **先只测 ClaudeGateway，还是 T1 通过后连 S1 一起测？**
3. **可以真的在 ClaudeGateway/S1 里建号吗？建出来的账号由谁清理？**
4. **什么时候开始？** 你方便连续操作 30–60 分钟的时段。

确认后我就按 T1 → T2 → T3 → T4 → T5/T6 的顺序执行，并产出带时间、单号、截图（无码）和数据库/审计核对结果的验收记录。
