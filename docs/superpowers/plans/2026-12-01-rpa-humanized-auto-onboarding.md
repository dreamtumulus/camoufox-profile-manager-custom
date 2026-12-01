# RPA 上号拟人操作 + 自动上号队列 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** 让自动化在网页上的输入/点击在页面看来像真人，并新增「自动上号」串行队列（持久化、可暂停/继续、失败跳过）。

**Architecture:** 新增 `core/human_input.py` 提供 `human_click` / `human_type`（失败回退原生 `click`/`fill`）；在 `browser_session` 与 `watch` 的自动化路径接入；新增 `core/onboarding_queue.py` 串行执行并用 SQLite 持久化 run/row；`rpa_onboarding` 路由暴露 `/auto` 接口；前端在「配置范围」头部加按钮与进度。

**Tech Stack:** Python 3.10 / FastAPI / Playwright / Camoufox / SQLite / Next.js。

**Spec:** `docs/superpowers/specs/2026-12-01-rpa-humanized-auto-onboarding-design.md`

## Global Constraints

- 只在 `automation_enabled` 为真时启用拟人输入与新按钮；关闭时行为与现在一致。
- 不升级 camoufox/Playwright；不引入新依赖。
- 每步失败必须回退到现有 `locator.click()` / `locator.fill()`，不得让上号失败。
- 不记录邮箱/密码明文；日志只记类型、耗时、是否回退。
- 单行超时 5 分钟；每行结束关闭浏览器；失败跳过继续。
- 队列跨服务重启持久化；中断行标 `interrupted`，不自动重跑。
- UI 文案中文；代码注释按仓库现有风格（英文）。

## Review Focus

- 密码/邮箱在日志或异常信息里泄漏（驱动异常可能带输入值）。
- 坐标点击落在遮挡物、动画或 shadow root 上导致点击无效。
- 队列在服务重启/多实例下重复执行同一行或重复下单。
- 拟人失败回退时重复点击（一次动作点两次）。
- 自动化关闭、平台读不到系统时按钮仍可点。

---

### Task 1: `core/human_input.py` 拟人输入原语

**Files:**
- Create: `src/camoufox_pm/core/human_input.py`
- Test: `tests/unit/test_human_input.py`

**Interfaces:**
- Produces:
  - `Level = Literal["off", "basic", "realistic"]`
  - `@dataclass(frozen=True) HumanInput(level="basic", hover_ms=(100,250), press_ms=(50,120), iki_ms=(60,150), pause_ms=(200,600), timeout_s=8.0, seed=None)`
  - `async def human_click(page: Any, locator: Any, *, human: HumanInput | None = None) -> str` — 返回 `"human"` 或 `"fallback"`。
  - `async def human_type(page: Any, locator: Any, text: str, *, human: HumanInput | None = None, clear: bool = True) -> str`

- [x] **Step 1: 写失败测试**：`test_human_click_moves_then_presses`（fake page 记录 `mouse.move/down/up` 顺序与耗时）、`test_human_click_falls_back_without_box`、`test_level_off_uses_native_click`、`test_human_type_types_char_by_char`（每字符一次 `keyboard.type`，次数等于 `len(text)`）、`test_human_type_falls_back_on_error`（`fill` 被调用）。
- [x] **Step 2: 运行测试确认失败**：`.venv/bin/python -m pytest tests/unit/test_human_input.py -v`
- [x] **Step 3: 实现**：`human_click` 取 `bounding_box`，`scroll_into_view_if_needed`，移到元素外侧→停 `hover_ms`→移到元素内随机点→`mouse.down`→停 `press_ms`→`mouse.up`；任何异常或 `level == "off"` 走 `locator.click(timeout=...)` 并返回 `"fallback"`。`human_type` 先 `human_click`，`clear` 时 `ControlOrMeta+a` + `Backspace`，逐字符 `keyboard.type`，字间取 `iki_ms` 均匀值，每 12–20 字符停 `pause_ms`；异常回退 `locator.fill`。
- [x] **Step 4: 运行测试确认通过**。
- [x] **Step 5: 提交** `feat(rpa): add human-like input primitives`。

### Task 2: 接入 `browser_session` 的 SSO / Authentik 路径

**Files:**
- Modify: `src/camoufox_pm/core/browser_session.py`（`_sign_in_with_sso`、`_authentik_login`、`_fill_authentik_password`、`_press_authentik`、`_press_visible_submit`）
- Test: `tests/unit/test_browser_human_sso.py`

**Interfaces:**
- Consumes: Task 1 的 `HumanInput`、`human_click`、`human_type`。
- Produces: `_sign_in_with_sso(..., human: HumanInput | None = None)` 等参数；`human` 为 None 时保持现状。

- [x] **Step 1: 写失败测试**：自动化开启（传 `human`）时邮箱 `fill` 不被调用、`keyboard.type` 逐字；Authentik 仍用 `fill`/`click`；关闭时不传 `human`，行为同旧测试。
- [x] **Step 2: 运行确认失败**。
- [x] **Step 3: 实现**：`open_start_page` 在 `sso_password` 存在时构造 `HumanInput()` 并下传；Claude 登录页的邮箱用 `human_type`、SSO 按钮用 `human_click`；**Authentik 身份/密码与提交保持 `fill`/`click`（不拟人）**；`press_sequentially` 路径改 `human_type`。
- [x] **Step 4: 运行 `tests/unit/test_browser_session.py`、`test_browser_human_sso.py`、`test_browser_input_methods.py` 全过**。
- [x] **Step 5: 提交**。

### Task 3: 接入 `watch.py` 的 Authorize / Copy code

**Files:**
- Modify: `src/camoufox_pm/core/rpa_onboarding/watch.py`
- Test: `tests/unit/test_rpa_onboarding.py`（新增用例）

**Interfaces:**
- Consumes: `human_click`。

- [x] **Step 1: 写失败测试**：`_auto_authorize` / `_auto_copy` 在自动化开启时走 `human_click`（fake page 记录 `mouse.move`），关闭时仍走 `locator.click`。
- [x] **Step 2–4: 红 → 实现 → 绿**。
- [x] **Step 5: 提交**。

### Task 4: `human_level` 设置与 UI

**Files:**
- Modify: `src/camoufox_pm/core/app_settings.py`、`api/routes/system.py`、`api/models/system.py`
- Modify: `web/src/app/settings/page.tsx`、`web/src/lib/locales/*.json`
- Test: `tests/unit/test_app_settings.py`、前端既有测试

- [x] **Step 1: 写失败测试**：默认 `basic`、可设 `off/realistic`、非法值拒绝。
- [x] **Step 2–4: 红 → 实现 → 绿**。
- [x] **Step 5: 提交**。

### Task 5: 队列、持久化与接口

**Files:**
- Create: `src/camoufox_pm/core/onboarding_queue.py`
- Modify: `src/camoufox_pm/core/rpa_onboarding/store.py`（两张队列表）
- Modify: `src/camoufox_pm/api/routes/rpa_onboarding.py`、`api/models/rpa_onboarding.py`
- Modify: `src/camoufox_pm/main.py`（启动时续跑、退出时暂停）
- Test: `tests/unit/test_onboarding_queue.py`

**Interfaces:**
- `POST /rpa-onboarding/auto`、`GET /rpa-onboarding/auto`、`POST /auto/pause|resume|stop`。
- 队列状态字段见设计稿 4.7。

- [x] **Step 1: 写失败测试**：顺序执行、失败跳过、5 分钟超时、暂停/继续、重启续跑（中断行核对记录）、自动化关闭 409。
- [x] **Step 2–4: 红 → 实现 → 绿**。
- [x] **Step 5: 提交**。

### Task 6: 前端按钮与进度

**Files:**
- Modify: `web/src/app/rpa-onboarding/page.tsx`、`web/src/lib/rpa-onboarding.ts`、`web/src/lib/rpa-onboarding-api.ts`、`web/src/lib/locales/*.json`
- Test: 前端既有测试

- [x] **Step 1: 写失败测试**：自动化关闭时按钮禁用、运行中显示 `第 n/m 行`、暂停/停止、结束汇总。
- [x] **Step 2–4: 红 → 实现 → 绿**。
- [x] **Step 5: 提交**。

### Task 7: 回归与验收

- [ ] 探针页（`tests/unit/test_human_input_probe.py`）断言轨迹/逐键/悬停/按下间隔。
- [ ] 真实 1DayAPI 连跑 3 行；记录单号耗时、回退次数、挑战次数。
- [ ] `ruff`、`pytest tests/unit`、前端 `tsc`/`eslint`/单测全过。

## 验收（摘自设计稿第 5 节）

1. 自动化关闭 → 按钮置灰、接口 409；
2. 3 行批量逐行执行，每行关浏览器，总时长 < 2 分钟；
3. 第 2 行失败跳过并汇总；
4. 运行中关自动化 → 暂停，重新开启后手动继续；
5. 停止 → 关当前浏览器并取消；
6. 连续 2 行挑战 → 暂停；
7. 读不到系统 → 按钮禁用；
8. 重启续跑：中断行 `interrupted`、已完成行不重复、不重复下单。
