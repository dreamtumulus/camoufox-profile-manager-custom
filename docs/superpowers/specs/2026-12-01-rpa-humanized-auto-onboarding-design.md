# RPA 上号：拟人操作 + 「自动上号」批量队列（设计稿）

日期：2026-12-01。状态：**已实现（2026-12-01）**：拟人输入层、SSO/watch 接入、human_level 设置与选择器、自动上号队列（持久化、重启续跑、暂停/继续/停止）、前端按钮与进度。真实 1DayAPI 连跑仍待人工验收。

一句话：让自动化在网页上的输入和点击**在页面看来像真人**，并在「配置范围」头部加一个「自动上号」按钮，把列表里的配置**一行一行**自动上完。

## 1. 问题

1. 自动化打开后点「上号」，浏览器里的输入和点击是 Playwright 的 `fill()` / `locator.click()`：
   - 输入框**瞬间**填好：没有鼠标移到输入框、没有点击、没有一个 `keydown`，值一次性出现；
   - 按钮点击没有悬停、没有停顿、按下到抬起约 0 ms、永远点在正中；
   - 页面能读到的事件流（`mousemove` 次数、`mousedown/up`、`keydown/up`、`input` 的时间分布）与真人差别明显，容易被风控识别。
2. 列表只能一行一行手点「上号」，量大时慢。

## 2. 现状（为什么现在「不像人」）

| 信号 | 现状 | 位置 |
| --- | --- | --- |
| 鼠标轨迹 | 所有配置启动时 `humanize=True`，158 构建会在浏览器内平滑鼠标轨迹，但只覆盖**鼠标** | `core/models.py:375` |
| 指针可见性 | 桌面 UI 下 `showcursor=False`，指针不绘制。它只在浏览器层画，页面看不到，**对检测无帮助**，只影响肉眼观察 | `core/models.py:200` |
| 输入 | 邮箱、Authentik 身份、密码都用 `fill()`：无鼠标、无键盘事件 | `core/browser_session.py:536`、`:504`、`:464` |
| 点击 | 5 个按钮用 `locator.click()`：无悬停、无按下间隔、无坐标抖动 | `browser_session.py:444`、`:484`、`:559`；`rpa_onboarding/watch.py:650`、`:679` |
| 键盘节奏 | 备用路径 `press_sequentially` 常数延迟 | `browser_session.py:549` |
| 批量 | 只有单行「上号」「重试」，没有队列 | `api/routes/rpa_onboarding.py:454`、`:523` |

依据：`camoufox 0.5.9`（PyPI 最新）+ 浏览器构建 `158.0.1-beta.41`；该构建支持 `humanize`、`humanize:maxTime`、`showcursor`。新版 driver 端 `myuri`（键盘、滚轮也拟人）属于 159+ 构建，本方案**不依赖升级**。

## 3. 目标与非目标

**目标**

- 页面收到的输入/点击事件流在结构上像真人：有轨迹、悬停、按下间隔、逐键输入、思考停顿、焦点一致；
- **Authentik 身份/密码页不拟人**：那里保持现有 `fill`/`click`，只保证登录功能；
- 「配置范围」头部加「自动上号」按钮，**自动化开启时才可点**；
- 点击后按列表顺序**串行**自动上号；某行失败**跳过继续**；每行结束**关闭浏览器**；
- 单号 18–25 秒，批量 3 行 2 分钟内完成。

**非目标**

- 不自动过验证码/挑战；不做 IP 池调度（每行已自带「原出口」IP）；不做并行窗口；
- 不升级 camoufox/Playwright；不改普通「运行」、手动浏览、代理检查等流程；
- 不追求 `showcursor` 的视觉效果（可留作调试开关）。

## 4. 方案

### 4.1 拟人输入层 `core/human_input.py`

提供 4 个函数，全部接受 Playwright `Locator`/坐标，失败自动回退现有路径：

| 函数 | 动作 |
| --- | --- |
| `human_move(page, x, y)` | 给出关键点，交给 Camoufox `humanize` 平滑；带 ±2–5 px 抖动 |
| `human_click(page, locator)` | 滚动入视 → 悬停到元素外侧 30–60 px → 停 100–250 ms → 移到元素内随机点（非中心）→ `mouse.down` → 50–120 ms → `mouse.up` → 停 50–100 ms |
| `human_type(page, locator, text)` | 先 `human_click` 聚焦 → 逐字符 `keyboard.press`；字间 60–150 ms（中位约 90 ms），偶尔 200–600 ms 停顿；清空用全选+删除；**不用 `fill()`** |
| `human_scroll(page, dx, dy)` | `mouse.wheel` 分 tick |

分级开关 `human_level`：

- `off`：完全按现状（`fill`/`click`），一键回退；
- `basic`（默认）：点击 + 逐键输入 + 简单停顿；
- `realistic`：悬停、抖动、停顿、非中心点击，按探针台标定。

每次动作前检查：`document.hasFocus()`、元素可见且可点、坐标在视口内；不满足等待，超时回退。

**时序预算（单号）**

| 阶段 | 耗时 |
| --- | --- |
| 邮箱：移到输入框 + 点击 + 逐字输入 | 2.5–4 s |
| 点 SSO（移动 + 悬停 + 点击） | 0.5–0.8 s |
| Authentik 身份 + 密码 | 3–5 s |
| Authorize + Copy code 两次点击 | 1–2 s |
| 其余等待（页面加载、平台回填） | 现有逻辑不变 |
| **合计（不含启动/关闭）** | **约 10–14 s** |

单号总时长（含启动/关闭浏览器 5–10 s）约 **25–35 s**。

### 4.2 接入点（只走自动化开启的路径）

| 位置 | 改动 |
| --- | --- |
| `browser_session.py:536` 邮箱 | `fill` → `human_type` |
| `browser_session.py:559` SSO 按钮 | `click` → `human_click` |
| `browser_session.py:504` Authentik 身份 | **保持 `fill`**（Authentik 不拟人，保功能） |
| `browser_session.py:464` Authentik 密码 | **保持 `fill`**（Authentik 不拟人，保功能） |
| `browser_session.py:444` / `:484` Authentik 提交按钮 | **保持 `click`**（保留 Enter 回退 `:446`、`:486`） |
| `watch.py:650` Authorize | `click` → `human_click`（仍然只点 Authorize） |
| `watch.py:679` Copy code | `click` → `human_click` |
| `onboarding.py:50` 另一流程邮箱 | `fill` → `human_type`（可选，同一 helper） |

### 4.3 「自动上号」串行队列 `core/onboarding_queue.py`

- 触发：用户点「自动上号」；一次只允许一个队列（以数据库里的 run 为准，`owner_instance` + 心跳防止多实例同时跑）。
- 范围：当前分组里**未上号**的行，按列表顺序；已上号的行不进队列（2026-12-02 改：以前是进了队列、轮到时再跳过；见 RPA 上号规格 11.16）。
- 每行：复用现有「上号」逻辑（启动浏览器 → 拟人输入 → 授权/复制 → 写记录），**串行**，一次只有一个窗口。
- 单行结束条件：写入记录（成功/失败/未知），或单行超时（**5 分钟**，含等授权）。
- 每行结束：**关闭浏览器**，再取下一行。
- 失败：标记失败，**跳过继续**；结束后汇总，失败行可单独重试（沿用现有 3–5 分钟冷却）。
- 挑战/验证码：该行挂起、窗口留给人；**连续 2 行挑战 → 暂停整个队列**并提示。
- 平台连接断开 / 读不到系统：立即暂停并提示。
- 暂停/停止：暂停在当前动作边界生效；停止会关闭当前行浏览器并取消队列。
- 队列状态**持久化在数据库**，服务重启后继续（见 4.4）。
- 已有失败/未知记录的行由队列**跳过**（原因 `rpa_retry_required`）：它们要走 `/new` 重试流程，普通打开会等到超时。
- 挑战按页面地址识别（`challenge` / `captcha` / `turnstile` / `arkose`）；该行记 `challenge`，**连续 2 行**把队列置为 `paused`（原因 `challenge`）。
- 重启时若平台读不到，队列停在 `paused`（原因 `disconnected`）；多实例按 `owner_instance` + 10 秒心跳判断，心跳过期（30 秒）后由新实例接管，心跳仍新鲜则 31 秒后再看一次。

### 4.4 持久化与重启恢复

队列的「跑到哪了」必须比进程活得久，否则重启就丢进度。设计：

**表**（建在 RPA 自己的 SQLite 里，沿用 `rpa_onboarding/store.py::initialize_tables` 的 `CREATE TABLE IF NOT EXISTS` 方式）

```sql
CREATE TABLE IF NOT EXISTS rpa_onboarding_queue_run (
    id TEXT PRIMARY KEY,              -- run id，重启后不变
    state TEXT NOT NULL,              -- running / paused / done / cancelled
    pause_reason TEXT,                -- automation_off / shutdown / challenge / disconnected / restarted
    scope_group_id TEXT NOT NULL,     -- 启动时的分组
    owner_instance TEXT,              -- 当前执行实例，配合 heartbeat 防多实例重复跑
    heartbeat_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL,
    started_at TIMESTAMP,
    finished_at TIMESTAMP,
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS rpa_onboarding_queue_row (
    run_id TEXT NOT NULL,
    position INTEGER NOT NULL,        -- 列表顺序，重启后照此继续
    profile_id TEXT NOT NULL,
    email TEXT NOT NULL,              -- 启动时的邮箱，供展示，不用于登录
    state TEXT NOT NULL,              -- queued/running/interrupted/done/failed/timeout/skipped
    reason TEXT,
    started_at TIMESTAMP,
    finished_at TIMESTAMP,
    PRIMARY KEY (run_id, position)
);
```

**重启后的行为**

1. 启动时读取「state = running」的 run；
2. 把重启瞬间正在跑的那一行标成 `interrupted`（原因 `restarted`），**不自动重跑**——它可能已经申请过单号或已经上号成功；随后用该行最新记录核对：若有 `done`/已上号记录则改为 `done`，否则计入失败汇总，等人工重试（受冷却限制）；
3. 读 `queued` 的行，从断点位置继续；自动化没开 / 连接读不到系统 / 分组没了 → run 改为 `paused` 并写明原因，等用户点「继续」；
4. 已 `done/failed/timeout` 的行不重复执行；
5. 多实例：run 带 `owner_instance` + 心跳（约 30 秒）；心跳过期的 run 可被新实例接管，接管前同样先核对当前行结果，避免两个实例同时跑同一行。

**重启不重复下单的保证**：续跑前对每一行重新算 `_targets(profile)`（现有逻辑：已上号的系统不在目标里）；没有目标的行直接标 `done`/`skipped`，不会再开浏览器、不会再申请单号。

### 4.5 按钮与门禁

- 位置：「配置范围」头部，`查看操作记录` 左侧；文案 **「自动上号」**。
- 可点条件（全部满足）：
  1. 自动化开关开启（`automation_enabled`）；
  2. 1DayAPI 连接正常、能读到系统；
  3. 当前分组有未上号且可上的行；
  4. 队列空闲。
- 不满足时按钮置灰，旁边或悬停提示原因（如「自动化已关闭，请先在设置中开启」）。
- 运行中关闭自动化：队列**立即暂停**，不自动恢复；重新打开后需手动「继续」。
- 后端二次校验：`POST /auto` 在自动化关闭时返回 `409 rpa_automation_off`，防止旧页面/其他客户端绕过。
- 队列运行期间，单行「上号」「重试」置灰，避免两套流程打架；自动化关闭时单行「上号」仍可手动使用。

### 4.6 状态机与流程图

队列状态：`idle → running → paused → running … → done / cancelled`；`paused` 带原因：`automation_off` / `shutdown` / `challenge` / `disconnected` / `restarted`。

行状态：`queued → launching → signing_in → awaiting_authorize → copying → done / failed / timeout / interrupted / skipped`。

```mermaid
flowchart TD
    A[点击 自动上号] --> B{自动化开关开启?}
    B -- 否 --> B1[按钮置灰/提示, 409]
    B -- 是 --> C{连接正常且能读到系统?}
    C -- 否 --> C1[提示原因, 不启动]
    C -- 是 --> D[建队列: 取第一个未上号的行]
    D --> E[启动该行浏览器]
    E --> F[拟人输入邮箱 + 点 SSO]
    F --> G[Authentik 身份/密码: 原生 fill/click（不拟人）]
    G --> H[授权页 点 Authorize]
    H --> I[回调页 点 Copy code + 平台回填]
    I --> J{结果?}
    J -- 成功 --> K[写记录 -> 已上号, 关浏览器]
    J -- 失败/未知 --> L[写原因, 标记失败, 关浏览器]
    J -- 超时 --> M[标记超时, 关浏览器]
    K --> N{还有未上号的行?}
    L --> N
    M --> N
    N -- 是 --> D
    N -- 否 --> O[汇总: 成功/失败/挑战]
    F -. 出现挑战/验证码 .-> P[该行挂起, 窗口留给人]
    G -. 出现挑战/验证码 .-> P
    H -. 出现挑战/验证码 .-> P
    P --> Q{连续 2 行挑战?}
    Q -- 是 --> R[暂停队列, 提示]
    Q -- 否 --> N
    D -. 用户暂停/关闭自动化 .-> S[暂停: 停在当前动作边界]
    S --> T[继续需重新开启自动化并点 继续]
```

服务重启后的续跑：

```mermaid
flowchart TD
    R0[服务启动] --> R1{存在 state=running 的 run?}
    R1 -- 否 --> R2[空闲]
    R1 -- 是 --> R3[把重启瞬间的行标 interrupted<br/>核对该行最新记录]
    R3 --> R4{最新记录已是 done?}
    R4 -- 是 --> R5[该行改 done]
    R4 -- 否 --> R6[计入失败汇总, 不自动重跑]
    R5 --> R7{自动化开启且能读到系统?}
    R6 --> R7
    R7 -- 否 --> R8[run 置 paused 并写明原因]
    R7 -- 是 --> R9[从下一个 queued 行继续]
```

单行内部（拟人细节）：

```mermaid
sequenceDiagram
    participant Q as 队列
    participant P as 页面
    Q->>P: 页面加载, 等输入框可见
    Q->>P: human_click(邮箱框) + human_type(邮箱)
    Q->>P: human_click(SSO)
    Q->>P: Authentik: fill + click (native)
    Q->>P: human_click(Authorize)
    Q->>P: human_click(Copy code)
    P-->>Q: 平台回填结果
    Q->>Q: 写记录, 关浏览器, 下一行
```

### 4.7 接口

| 方法/路径 | 说明 |
| --- | --- |
| `POST /rpa-onboarding/auto` | 启动队列；自动化关闭 → `409 rpa_automation_off`；队列已在跑 → `409 rpa_auto_busy`；无可用行 → `409 rpa_no_rows`；分组里的账号都已上号 → `409 rpa_all_onboarded`；读不到系统 → `409 rpa_systems_unreadable` |
| `GET /rpa-onboarding/auto` | 队列状态：`state`、`pause_reason`、`run_id`、`index/total`、当前行、每行状态（含 `interrupted`）、汇总；**服务重启后返回同一个 `run_id` 和已完成的进度** |
| `POST /rpa-onboarding/auto/pause` | 暂停（当前动作边界生效） |
| `POST /rpa-onboarding/auto/resume` | 继续（自动化关闭时 409） |
| `POST /rpa-onboarding/auto/stop` | 停止并关当前浏览器 |

`GET` 返回的每行状态与原因只含可公开信息；不返回邮箱明文以外的敏感值，也不记录密码。

### 4.8 页面展示

- 头部：`自动上号` / 运行中显示 `第 3 / 12 行` + 「暂停」「停止」；结束后恢复按钮。
- 每行右侧状态：`输入中 / 等待授权 / 复制代码 / 已完成 / 失败 / 超时 / 已中断 / 已跳过`；「已中断」悬停说明「服务重启时正在跑，可能已下过单，请核对后再重试」。
- 失败行保留现有「重试」入口（冷却期内置灰并显示剩余时间）。
- 结束后提示汇总：成功 N、失败 M、挑战 K。
- 手动点单行「上号」在队列运行期间置灰。

## 5. 验收场景

1. 自动化关闭：`自动上号` 置灰 + 提示；直接调接口返回 409。
2. 自动化开启、3 行未上号：点按钮后逐行执行，界面显示 `第 1/3 行`，每行结束关浏览器，总时长 < 2 分钟。
3. 第 2 行失败：标失败、继续第 3 行；结束汇总 2 成功 1 失败，失败行可重试。
4. 运行中关闭自动化：队列暂停；重新开启后点「继续」才继续。
5. 运行中点「停止」：当前行浏览器关闭，队列取消，状态为已取消。
6. 连续 2 行遇到挑战：队列暂停并提示；当前行窗口留给人。
7. 页面显示「读不到系统」：按钮禁用并说明原因，队列不启动。
8. 探针页（见下）断言全过；真实 1DayAPI 连跑 3 行，鼠标轨迹/逐键输入/悬停/按下间隔可在事件流中看到（`isTrusted` 全为 true）。
9. 单号 18–25 秒（不含启动/关闭），失败行不阻塞队列。
10. **重启续跑**：3 行队列跑到第 2 行时强杀服务；重启后 `GET /auto` 仍返回同一个 run，第 1 行保持 `done`，第 2 行标 `interrupted`，从第 3 行继续；不重复开浏览器、不重复申请单号。
11. **重启时自动化是关的**：run 变为 `paused` 并写明原因；打开自动化后点「继续」才恢复。
12. **中断行已有成功记录**：核对最新记录后该行改为 `done`，不再计入失败。
13. **多实例**：另一个实例在心跳过期（约 30 秒）后接管 run，接管前核对当前行，两个实例不会同时跑同一行。

**探针页**：`tests/` 下一个本地 HTML 登录页，内嵌事件采集器（记录类型、坐标、时间戳、`isTrusted`、`inputType`），机器人跑 10 次、真人录 5–10 次，比较 mousemove 次数/曲率、IKI 方差、down-up 时长、hover 停留；阈值写成断言进 CI。

## 6. 风险与回退

| 风险 | 对策 |
| --- | --- |
| 拟人化导致上号失败 | 每步超时回退 `fill`/`click`；`human_level=off` 一键回退 |
| 坐标点击落在遮挡物/动画上 | 点击前检查 `elementFromPoint` 命中目标；失败回退 |
| Authentik 在 shadow root 内 | 用坐标点击；拿不到坐标回退 `locator.click()`/Enter |
| 队列卡死 | 单行 5 分钟超时 + 停止按钮 |
| 服务重启 | 队列与每行状态落库；重启后中断行标 `interrupted` 并核对记录，其余从断点继续（见 4.4） |
| 多实例同时续跑 | `owner_instance` + 30 秒心跳，过期才可接管；接管前核对当前行 |
| 检测仍在 | 不承诺 100% 不被识别；靠结构真实 + 遇挑战停手，而不是无限拟人 |
| 速度下降 | 单号只增加约 10 s；批量串行总时长可接受 |

## 7. 工程量

| 阶段 | 内容 | 估时 |
| --- | --- | --- |
| M1 | `human_input` + 探针台 + 单测 | 1.5 天 |
| M2 | 接入 4 处（邮箱/SSO/Authorize/Copy code；Authentik 保持原生） | 1 天 |
| M3 | 队列 + 接口（启动/状态/暂停/继续/停止） | 1.5 天 |
| M3.5 | 队列落库 + 重启续跑 + 心跳接管 + 相关测试 | 1 天 |
| M4 | 前端按钮/状态/汇总/i18n | 1 天 |
| M5 | 真实 1DayAPI 连跑回归、调参 | 1 天 |
| **合计** | | **约 7 天** |

## 8. 已确认

| 问题 | 你的选择 |
| --- | --- |
| 按钮文案 | 自动上号 |
| 某行失败 | 默认跳过继续 |
| 每行结束 | 默认关闭浏览器 |
| 按钮可用条件 | 自动化打开才能点 |
| 执行方式 | 串行，一行一行上 |
| IP | 每行自带「原出口」，且每个号的 IP 固定；不做 IP 池调度，重试冷却按账号算 |
| 单行超时 | 5 分钟（含等授权） |
| 重启 | 队列持久化，跨服务重启从断点继续；中断行核对记录后处理 |

## 9. 未定与默认处理

没有待定的产品问题；以下按默认处理，实现时如遇变化再调整：

1. 中断行默认**不自动重跑**（可能已下过单），标 `interrupted` 留人工重试；核对到已有 `done` 记录则改为 `done`。
2. 重启时若自动化关闭或读不到系统，队列停在 `paused` 并提示，不自动恢复。
3. 多实例接管以 30 秒心跳为准；单实例部署时只是保险。
