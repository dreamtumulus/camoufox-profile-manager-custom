# 赵露思上号系统 — 团队运营套件 设计与实施计划

> 状态：实施中（2026-12-08 起）
> 底座：`dreamtumulus/camoufox-profile-manager-custom`（桌面 App / 装包 / 更新）
> 引擎：`browser-node-panel-source/panel`（Claude 注册、开 team、轮换、平台上架）

## 一、目标

把面板的自动化能力并入赵露思桌面 App，新增 5 个页面，并自带邮箱系统与平台监控：

| 页面 | 做什么 |
| --- | --- |
| 母号注册 | 粘贴邮箱列表 → 一邮箱一个固定指纹配置（配置名=邮箱）+ 代理 → 跑注册 → 进「母号」分组 |
| 开 team 车 | 选母号（按邮箱）→ 粘贴成员邮箱列表 → 订阅 N 席 → 配 SSO → 成员 SSO 进队 → 上架平台 → 可选挂轮换 |
| 团队轮换 | 席位按平台用量踢换；一队接一队（afk）；总览 + 日志 |
| 平台监控 | 已上架平台账号的状态/5h·7d 用量/金额/最后检查/异常；重新登录；托盘常驻轮询 + Telegram 告警 |
| 邮箱 | 域名池（一键开 Email Routing + catch-all）、地址生成、收件箱、取信测试、API/KEY、保留期 |

## 二、已定决策

1. 底座：赵露思（Camoufox Profile Manager）为 App；面板脚本整体作为引擎随包分发，尽量不改脚本本身。
2. 邮箱：母号用我给的邮箱注册；成员是已有账号，只需登录/进队。
3. 成员入队：SSO（管理员配 SAML，成员从登录页 Continue with SSO 进队）。
4. 取信：自建域名 catch-all，本项目自建邮件服务（CF Worker + D1），API 契约与引擎现有 `mailbox.py` 完全一致。
5. 上架平台：ccmax S1、suphive、ccgateways、D5（distill5）全接；2026-12-09 加 tmdapi（tmdapi.com/vendor-portal 供应商端，`platforms/tmdapi.py`，配置节 `[platform.tmdapi]`）。
6. 付款卡：沿用面板卡库（cards.json + 台账）。
7. hCaptcha：页面开关，默认记住上次选择。
8. 首版范围：全部一次做到位（含卡库/成员代理池/设置页）。
9. 出包：GitHub Actions（tag `v*-zhaolusi` → Custom desktop releases）。
10. 仓库：私有（待仓库可见性切换完成）。
11. 品牌：沿用「赵露思上号系统」；安装器/进程名/数据目录一起改名（去掉 camoufox-pm）。
12. 监控：页面内 + 托盘常驻后台轮询 + Telegram 推送。

## 三、架构

```
赵露思上号系统.exe (PyInstaller onedir, WebView2)
├─ FastAPI (uvicorn, 127.0.0.1:随机端口)        ← App 自己的 API + 静态 UI
│   ├─ /api/automation/*   → 转发到引擎（127.0.0.1:engine_port）
│   ├─ /api/mail/*         → 邮件服务（CF Worker）
│   └─ /api/profiles/* …   ← 原有配置/代理/同步
├─ UI (Next.js 静态导出, 中文)
│   ├─ 原有：配置 / 分组 / 代理 / 上号 / 自动上号 / 定时 / 模板 / 设置
│   └─ 新增：母号注册 / 开team车 / 团队轮换 / 平台监控 / 邮箱
└─ 引擎子进程  app.exe --engine-host --root <data>/automation --port N
    ├─ panel.py 的 HTTP API（原文照搬，仅改路径与 spawn）
    ├─ task_runner → app.exe --engine-launch <name>   （每个浏览器一个进程）
    └─ Camoufox 浏览器（沿用装包内置的那个版本）

Cloudflare（本仓库 scripts/mail_deploy.py 部署）
├─ Worker zls-mailbox  (email handler + HTTP API)
└─ D1 zls_mailbox      (messages / domains / keys)
```

### 数据目录

```
%LOCALAPPDATA%\Programs\赵露思上号系统\     安装目录（只读代码 + 内置浏览器）
%LOCALAPPDATA%\赵露思上号系统\data\         用户数据（升级不动）
├─ profiles.db                             App 数据库
├─ profiles\profile_<id>\                  配置的浏览器数据
└─ automation\                              引擎根目录（从 engine_template 复制）
    ├─ identities\<邮箱>\{identity.json,account.json,fingerprint.json,profile\}
    ├─ config\{secrets.ini,domains.txt,cards.json,member_proxies.txt,domain_flow.json,...}
    └─ logs\
```

## 四、引擎移植（最小改动清单）

1. `panel.py` / `node_worker.py` 里两处 `[sys.executable, launch_identity.py]` → `spawn_launcher(name)`：
   - 冻结运行时：`[app.exe, "--engine-launch", name]`
   - 源码运行时：`[sys.executable, launch_identity.py, name]`
2. 引擎根目录可写：装包只带 `engine_template/`，首启复制到 `data/automation/<version>/`，之后原地升级代码但保留 config/identities/logs。
3. Camoufox 浏览器缓存：引擎子进程继承 `CPM_CAMOUFOX_CACHE`，用装包内置浏览器（面板锁 159.0-beta.47，与 App 一致）。
4. `tools/global_run.py`、`tools/*` 的 CLI 入口保留，便于排查。
5. 不改任何 `scripts/*.py` 的流程逻辑；"邮箱列表"通过参数与数据目录（domains.txt / 预先建好的身份）驱动。

### 新流程（脚本层新增，不改老逻辑）

- `scripts/claude_register.py`：从旧包补回（新包里被裁掉），保持接口注册 + hCaptcha 两种模式。
- 母号注册：新页面 → 引擎 API 建身份（校验邮箱唯一）→ 逐个跑 `claude_register`（并发可调）→ 成功写备注「母号」并进分组。
- 开 team 车：给 `domain_fill` 增加 `member_emails`（逗号/换行分隔）：管理员由 `admin_first` 指定；成员按列表逐个建/复用身份并用 SSO 进队；列表用完后才回落到原「随机补身份」逻辑。
- 轮换：沿用 `team_rotate`，成员池改为"列表 + 备用"，退出条件不变。

## 五、平台监控

- 数据源：`platforms/*.py` 的 `list_accounts()`（状态/等级/用量/金额），面板已有 `poll_seconds`。
- 新 API：`GET /api/automation/monitor`（聚合各平台 + 每个账号的上次检查、错误、历史趋势）。
- 历史：SQLite `platform_samples`（每 N 分钟一条：账号、状态、5h/week、金额），用于趋势与告警去抖。
- 动作：立即刷新 / 重新登录（调对应 `platforms/*_relogin`）/ 打开账号浏览器。
- 告警：状态由 ok→bad、连续 N 次取不到、用量 ≥ 阈值 → 站内 + Telegram（bot token/chat id 在设置页）。
- 托盘：关窗口不退出，继续轮询；异常时托盘气泡 + 任务栏徽标。

## 六、邮箱系统

- Worker 契约（引擎零改动）：
  - `GET /api/v1/mailbox/<email>/latest?wait=N` → 200 最新邮件 JSON / 404 `{"error":"no message"}`
  - `GET /api/v1/mailbox/<email>/messages?limit=`、`GET /api/v1/health`、`POST /api/v1/ingest`
  - `wait` 请求免鉴权（与面板一致），其余需 `X-API-Key`
- 域名池：`domains` 表 + 部署工具 `--domain <name>` 开 Email Routing/MX/TXT/catch-all→worker（幂等、dry-run）。
- App 设置页可增删域名、查看状态、一键开/关；`domains.txt` 由域名池自动生成（注册流程直接可用）。

## 七、实施顺序

1. 邮箱系统（Worker + D1 + 部署工具 + 自测）← 当前
2. 引擎移植 + 子进程/启动器补丁 + 冻结冒烟
3. 三个流程页（母号注册 / 开team车 / 轮换）+ 引擎新参数
4. 平台监控页 + 托盘 + Telegram
5. 设置页（secrets / 卡库 / 成员代理池 / 平台账号 / 邮箱）
6. 改名（安装器/进程/数据目录）+ Actions 私仓 + 首个可安装 exe + 验收

## 八、风险

| 风险 | 对策 |
| --- | --- |
| PyInstaller 冻结后子进程/Playwright 驱动 | 单进程只跑引擎 HTTP；浏览器一律子进程；CI 上跑冒烟脚本 |
| 两套身份存储 | 引擎 identities 为准；App 只读镜像到配置列表（不做双写） |
| Camoufox 版本漂移 | 引擎与 App 同版本 0.5.11 / 159.0-beta.47，锁死 |
| 真实扣款 | 默认 dry-run 开关；付款步骤日志脱敏；卡库页独立 |
| 公开仓库泄密 | 切私有后再推 automation 代码 |
