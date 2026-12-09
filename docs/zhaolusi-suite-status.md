# 赵露思上号系统 · 团队运营套件 — 交付状态

> 2026-12-09 · 本文记录「做到哪了、怎么用、还差什么」。设计与决策见 `zhaolusi-suite-plan.md`。

## 一、已经做完并验证过的

| 模块 | 状态 | 验证方式 |
| --- | --- | --- |
| 引擎随包装（`automation/engine`） | ✅ | 冻结后的 exe 用 `--engine-host` 起来，`/api/scripts` 返回 `domain_fill / register_mothers / team_rotate` |
| 引擎子进程生命周期 | ✅ | 应用启动时按需拉起；应用被强杀后 4~5 秒内引擎自己退出（父进程看门狗） |
| 母号注册脚本 `register_mothers` | ✅（未跑真号） | 脚本进引擎列表、参数/并发/备注逻辑完成；真注册需要你的邮箱 + 代理 + 打码 token |
| 开 team 车「成员邮箱列表」模式 | ✅（dry-run 验证） | dry-run 用测试身份跑通，参数完整传到 `domain_fill`；停在「ccmax 账号没配」这种正确的前置检查上，没有扣款 |
| 团队轮换 / 挂机 | ✅（脚本原样） | 直接复用引擎 `team_rotate`；页面能列实例、看日志、改参数、启动/停止 |
| 平台监控 | ✅ | 页面读引擎 `/api/identities/delta`，按平台账号聚合 level / 5h / 7d / 金额；后台每 N 秒采样入库；状态变差推 Telegram（token 留空） |
| 邮箱系统（Worker + D1） | ✅ 已部署 | `https://mailbox.lusizhao.app`：ingest → D1 → `/api/v1/mailbox/<email>/latest?wait=`；冻结后的 App 里点「查询」能读到测试信（含验证码和 magic link） |
| 域名池 | ✅（未开新域名） | 邮箱页可加/停用/刷新；加域名会开 Email Routing + MX/TXT + catch-all→worker，并写进 `config/domains.txt` |
| 设置页 | ✅ | 平台账号（写 `secrets.ini`）、打码/取信/子域名 token、域名池、卡库、成员代理、Telegram |
| 6 个新页面 + 中文导航 | ✅ | 静态导出 + 打包后 `/register/` 等路由 200 |
| 本机 Windows 安装包 | ✅ | `F:\zhaolusi-suite\dist\camoufox-pm-windows-x86_64-setup.exe`（1.49 GB，未签名） |

## 一·五、分段执行（2026-12-09 晚加的）

「开 team 车」页现在有两种用法：

- **已付款的队（常用）**：母号邮箱直接输入（不是下拉）＋ 子号邮箱列表 ＋ 席位 → 点「已付款：配 SSO + 拉成员」。
  它按顺序做：按邮箱建/读母号身份 → 没登录过就先跑 1~6 步登录（不订阅）→ 配 SSO（验证域名 + auth 解析 + JIT）→
  按席位拉成员进队（SSO、占席位）→ 勾了平台就上架。不建队、不扣款。
- **新开一队（扣款）**：原来的「新开一队并订阅」还留着，走完整 `domain_fill`。

右侧还有分段按钮（只看状态 / 配域名解析 / 母号段 / 配 SSO / 拉成员 / 上架），每段都能单独重试；
队伍记录 `config/domain_flow.json` 是唯一共享状态，失败重跑从缺的那段继续。

## 二、装好之后你要做的四件事

1. **装 exe**：双击 `camoufox-pm-windows-x86_64-setup.exe`（未签名，Defender 会提示，选「仍要运行」）。
   也可以直接用免安装的 `F:\zhaolusi-suite\dist\camoufox-pm\camoufox-pm.exe` 先试。
2. **套件设置**（侧栏「套件设置」）：
   - 平台账号：`ccmax` / `suphive` / `ccgateways` / `distill5` 各一节（名字 → 类型 → 接口地址 → 账号密码）。
   - 打码：NoCaptcha token（注册母号走打码才需要）。
   - 成员代理池：一队一条（带账号密码，会写 `config/member_proxies.txt`）。
   - 卡库：一行一张「卡号｜MM/YY｜CVC」。
   - Telegram：bot token + chat id（留空就不推）。
3. **邮箱页加域名**：输入你自己的域名 → 「加入并开启」。**会改这个域名的 MX**，生产邮箱别加。
   验证：给 `随便什么@这个域名` 发一封信，回「邮箱」页查那个地址。
4. **母号注册 → 开 team 车**：
   - 母号注册：粘邮箱列表 → 选打码/并发 → 开始。成功的号备注变成「母号·已注册」。
   - 开 team 车：选母号 → 粘成员邮箱列表 → 席位自动等于成员数 → 勾平台 → 先「只查看」跑一遍，没问题再真跑。

## 三、邮件系统（已部署）

| 项 | 值 |
| --- | --- |
| Worker | `zls-mailbox`（`automation/mail/worker`，postal-mime 打包进 `dist/index.js`） |
| D1 | `zls_mailbox`（`automation/mail/schema.sql`） |
| 访问地址 | `https://mailbox.lusizhao.app`（自定义域名；workers.dev 被账号级 token 拒绝） |
| 引擎读信 | 首次启动自动写 `config/secrets.ini` 的 `[mailbox] url`，指向这个地址 |
| API Key / Ingest Key | `automation/mail/.keys.json`（0600；管理员列表接口要它，引擎的 `wait` 请求不需要） |
| 部署/改域名 | `python3 scripts/mail_deploy.py deploy|status|domain add ...` |
| 邮件保留 | 14 天（Worker 里 `RETENTION_DAYS`），超过自动删 |

契约（和引擎 `mailbox.py` 一致）：

```
GET  /api/v1/mailbox/<email>/latest?wait=50   → 200 最新邮件 JSON / 404 {"error":"no message"}
GET  /api/v1/mailbox/<email>/messages?limit=  → 列表（X-API-Key）
POST /api/v1/ingest                           → 外部投递（X-Ingest-Key）
GET  /api/v1/health
```

## 四、GitHub 与出包

- 本机：`F:\zhaolusi-suite` 里 `uv sync --extra build --extra sync` → `python -m PyInstaller packaging/camoufox-pm.spec` → `python scripts/build_desktop.py --package-only`（NSIS 在 `F:\tools\nsis`）。
- 仓库：改动已提交在 `main`（本地）。**还没有推送到私有仓库**——SSH 只能推代码，建不了仓库。两个办法：
  1. 你在 GitHub 网页把 fork 的 Settings → Danger Zone → Change visibility 改成 Private（10 秒），我直接推；
  2. 给我一个有 `repo` 权限的 classic PAT（写进 `~/.config/gh/token` 或环境变量），我新建 **私有** 仓库 `zhaolusi-onboarding-suite` 再推。
- 推上去之后：打 tag `v0.8.0-zhaolusi` → Actions「Custom desktop releases」直接出 Windows 安装包并发布（公开仓库免费，私有仓库走 2000 分钟免费额度，Windows 构建按 2x 计时）。

## 五、还没做的（按优先级）

1. **托盘常驻**：现在关窗口就退出，监控只在开着窗口时轮询。要常驻需要 pywebview 隐藏窗口 + pystray 图标（下一步）。
2. **平台「重新登录」按钮**：引擎有 `platforms/*.relogin`，但这一版没把按钮接上；先在面板/脚本里做。
3. **内部改名**：安装器/窗口/开始菜单已经是「赵露思上号系统」，但 exe 仍叫 `camoufox-pm.exe`、数据目录仍是 `Camoufox Profile Manager`（改名会牵动更新清单，单独做）。
4. **真号演练**：母号注册、开队、SSO、上架四段都只做了 dry-run / 前置校验；第一次真跑建议只开 1 队、1 个成员、只勾 ccmax S1，确认卡和平台配置。
5. **单元测试**：新模块只过了 ruff + 打包冒烟，没有补 pytest（引擎原代码也没带测试）。

## 六、已知坑

- `workers.dev` 在这个账号级 token 上是 405，所以 Worker 走自定义域名；换账号时记得改 `DEFAULT_HOSTNAME`。
- Windows 保留端口段（`netsh int ipv4 show excludedportrange`）会让 `bind(0)` 拿到的端口起不来；引擎端口改成 20000–39000 里挑。
- 引擎的 `desktop.log` 会一直长（历史遗留），装完可以定期清 `%LOCALAPPDATA%\Camoufox Profile Manager\desktop.log`。
- 域名开 Email Routing 会改 MX；停用只关 catch-all，不动 MX。
