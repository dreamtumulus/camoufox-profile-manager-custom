# Magic Link 报错与 Stripe 支付被拒的排查与修复说明

本文记录了两类问题的现象、根因、代码修改位置以及验证方法：

1. Claude 登录 magic link 报 `sign_in_not_permitted` / `missing_client_attestation` 等错误；
2. Claude 订阅付款时 Stripe 返回 `card_declined / generic_decline`。

修复版本：**v0.8.15**（commit `1781a51`，tag `v0.8.15`）。

---

## 一、Magic Link 登录报错

### 1. 现象与错误判定

在 `https://claude.ai/magic-link` 页面，前端会在以下情况显示登录失败：

- `error.details.error_code === "sign_in_not_permitted"`  
  前端函数 `Gc()` 判断 `e instanceof Z && e.errorCode === "sign_in_not_permitted"`，随后映射为 `identity.heading_blocked`，页面提示 "Couldn't complete sign-in / You can try signing in from a different browser."
- `missing_client_attestation`：同浏览器路径 `POST /api/auth/verify_magic_link` 缺少 `client_attestation`（需要 hCaptcha token 和 `device_signals`）。
- 其他错误码：`login_link_expired`、`login_link_already_used`、`login_link_not_found`、`too_many_attempts`、`account_banned`、`identity_verification_required`。

同浏览器流程会调用 `POST /api/auth/verify_magic_link`；跨浏览器流程会调用 `POST /api/auth/exchange_nonce_for_code` 返回 6 位数字码，后者通常更容易通过。

### 2. 根因

问题与浏览器环境的 `navigator.languages` / `Accept-Language` 语言链不完整有关：

- 旧逻辑给 Camoufox/Firefox 传的是单个语言（例如 `--accept-lang=en-US` 或 `options["locale"] = "en-US"`）。
- 部分版本下这会让 `navigator.languages` 变成单元素数组 `["en-US"]`，而正常的英文桌面浏览器通常是 `["en-US", "en"]`。
- Claude 登录风控会把这种单元素语言链识别为异常环境，返回 `sign_in_not_permitted`（见 Claude-Cage PR #1588 的同类修复思路）。

另外，headless 浏览器访问 `claude.ai/magic-link` 会被 Cloudflare 的 managed challenge 拦住，必须使用有界面的 headed 浏览器或已通过验证的 profile。

### 3. 具体修复

已把所有生成/启动路径统一为 **主语言 + 基础语言** 的完整链，例如 `en-US` → `["en-US", "en"]`：

- `automation/engine/network.py`
  - 新增 `locale_preferences(locale: str) -> list[str]`：
    ```python
    def locale_preferences(locale: str) -> list[str]:
        language = locale.split("-", 1)[0]
        return [locale] if language == locale else [locale, language]
    ```
- `automation/engine/launch_identity.py`
  - `browser_options()` 不再把单个字符串传给 `options["locale"]`，而是传 `locale_preferences(locale)`；
  - 日志同步输出完整链，例如 `语言：en-US, en`。
- 浏览器 profile 的 prefs 中保持 `intl.accept_languages = "en-US, en"`，避免只下发单元素语言。
- 新增回归测试：`tests/unit/test_automation_locale.py`
  - 断言 `en-US` → `["en-US", "en"]`、`de-DE` → `["de-DE", "de"]`、`zh-CN` → `["zh-CN", "zh"]`、`en` → `["en"]`；
  - 断言 Camoufox `handle_locales()` 生成的 `locale:all` 为 `en-US, en`。

### 4. 使用注意事项

- 更新后重启 profile 再生成新的 magic link，避免复用已消费/过期的旧链接。
- 如果同一浏览器 profile 仍触发 `sign_in_not_permitted`，可改走跨浏览器路径：在已登录设备生成链接/或在目标 profile 打开 magic link，走 `/api/auth/exchange_nonce_for_code` 获取 6 位码。
- 抓取/验证 magic link 时使用 headed 浏览器；headless 被 Cloudflare 拦是预期行为。

---

## 二、Stripe 支付报错 `card_declined / generic_decline`

### 1. 现象与抓包证据

典型请求链路：

1. Anthropic 创建结账/SetupIntent：
   - `POST /api/organizations/{org}/subscription/checkout_session`
   - 或 `POST /api/organizations/{org}/subscription/cw/setup_intent`
2. Stripe 确认支付/绑卡：
   - `POST /api.stripe.com/v1/payment_intents/{pi}/verify_challenge`
   - 或 `POST /api.stripe.com/v1/setup_intents/{seti}/confirm`
3. 返回：
   ```json
   {
     "last_payment_error": {
       "type": "card_error",
       "code": "card_declined",
       "decline_code": "generic_decline",
       "message": "Your card was declined."
     }
   }
   ```
   没有 `network_decline_code`、没有 `advice_code`，hCaptcha `checkcaptcha` 返回 `pass: true`，Anthropic `/approve` 当时也返回成功。

### 2. 根因 A：浏览器自身拦截了 Stripe 遥测/设备检查

修复前抓包发现：

- `https://r.stripe.com/b` 出现大量 `NS_ERROR_ABORT`；
- `https://m.stripe.network/inner.html` 出现 `NS_ERROR_FINGERPRINTING_URI`；
- 原因是：
  - Camoufox 自带的 **uBlock Origin** 中 EasyPrivacy 规则包含 `||r.stripe.com^$ping,script,xmlhttprequest`；
  - Firefox 的 tracking/fingerprinting URL 保护把 Stripe 设备检查 iframe 拦掉了。

这些请求是 Stripe.js / Stripe Radar 判断设备是否正常的重要链路；被断掉后付款容易被拒。

#### 修复

新增 `src/camoufox_pm/core/browser_defaults.py`：

- `apply_launch_defaults(options)` 统一在每次有界面 profile 启动前：
  - 把 `DefaultAddons.UBO` 加入 `exclude_addons`，不再加载自带 uBlock Origin；
  - 关闭以下 Firefox URL 分类/追踪保护：
    - `privacy.trackingprotection.enabled`
    - `privacy.trackingprotection.pbmode.enabled`
    - `privacy.trackingprotection.fingerprinting.enabled`
    - `privacy.trackingprotection.cryptomining.enabled`
    - `privacy.trackingprotection.socialtracking.enabled`
    - `privacy.trackingprotection.emailtracking.enabled`
    - `privacy.trackingprotection.emailtracking.pbmode.enabled`
  - 使用 `setdefault`，不覆盖调用方显式传入的偏好。

调用位置：

- `src/camoufox_pm/core/profile_manager.py`：`launch_profile()` 构建 launch options 后调用 `apply_launch_defaults(options)`；
- `src/camoufox_pm/core/account_browser.py`：账号浏览器 `launch_options()` 同样调用；
- `automation/engine/launch_identity.py`：`CANVAS_PREFS` 中加入同样的 7 个 `privacy.trackingprotection.* = False`，让自动化引擎启动的 profile 也保持支付链路可达。

修复后验证：

- `r.stripe.com/b` → HTTP 200；
- `m.stripe.network/inner.html` → HTTP 200；
- `m.stripe.com/6` 里 `n=false`（HasAdBlocker=false）；
- 抓包中不再出现上述 `NS_ERROR_ABORT` / `NS_ERROR_FINGERPRINTING_URI`。

### 3. 根因 B：多个 profile 共用同一个原生 CanvasId

抓包中 Stripe 的 `POST https://m.stripe.com/6` 请求体（base64 + URL encode）里，字段 `a.o` 是 Stripe 计算出的 `CanvasId`。

修复前，同一台电脑上多个新建 profile 的字段完全相同：

```
canvas = 086e800a0acab366d4e62b247b6fd732
```

原因链路：

1. `v0.8.13` 为 Windows 新生成的 profile 设置了默认 `stable_canvas=true`；
2. `web/src/components/profile-form.tsx` 新建表单默认 `stableCanvas: true`；
3. `src/camoufox_pm/core/models.py` 在 `stable_canvas=true` 时传入 `canvas_noise=False` 并关闭 baseline fingerprinting protection；
4. 结果：Canvas 直接使用本机原生渲染，所有 profile 得到完全相同的 CanvasId；
5. Stripe 会把不同 profile/账号/卡尝试识别为同一台设备，增加 Radar 风险，导致反复 `card_declined / generic_decline`。

#### 修复

- `src/camoufox_pm/core/fingerprint_generator.py`：
  - 新生成 profile 默认 `stable_canvas=False`（不再按 `os_name == "windows"` 默认开启）；
- `web/src/components/profile-form.tsx`：
  - 新建 profile 表单默认 `stableCanvas: false`；
- `docs/profile-settings.md` 更新说明：默认关闭 stable canvas，需要时手动显式开启；
- 新增/调整测试：
  - `tests/unit/test_fingerprint_generator.py` 断言 Windows 生成默认 `stable_canvas is False`；
  - 保留 `stable_canvas=True` 显式开启的路径。
- 已有 profile 需要把 `browser_settings.stable_canvas` 改为 `false` 后关闭窗口重新打开（运行中的窗口不会重新读取数据库配置）。

修复后验证：

- 同一台机器上新/重开的 profile 在 `m.stripe.com/6` 中 `o` 字段变为新的独立值（例如 `f8a4b6b124c0e2a2485599af8225e25b`），不再与其他 profile 相同；
- 之后 `setup_intents/.../confirm` 返回 200，`PUT /subscription/cw` 返回 200，`subscription_details.status = "active"`。

### 4. 关于 158 / 159 内核的对照结论

- 本机缓存同时存在 158.0.1-beta.41 和 159.0-beta.48；
- 用同一套固定指纹分别启动 158 和 159（headless 对照），Stripe 采集的 screen、plugins、timezone、canvas（原生稳定模式）结果一致，差异仅在 UA 版本号；
- 因此不是 159 内核本身导致 `generic_decline`。真正的变化是 12-20 升级时把 Windows 新 profile 默认改成了 `stable_canvas=true`，同时引入了 uBlock/tracking protection 对 Stripe 链路的拦截。
- 如果后续需要验证内核，必须用相同完整指纹并在 158 下重新生成/固定 UA 与 GPU，而不是只替换二进制。

### 5. 额外排查点：代理 IP 与时区/国家一致性

抓包中还发现一个环境一致性问题：

- 某 profile 的出口 IP 被 Cloudflare 判为 `MY`，但 Camoufox 使用的 GeoIP 库返回 `Asia/Jakarta`（UTC+7），而账单地址和页面 Country 都是 `MY`（UTC+8）；
- Stripe `m.stripe.com/6` 会收到 `g=7` / `browser_timezone=Asia/Jakarta`，与 IP/账单国家不一致。

处理建议：

- 使用地理位置无歧义的代理出口；
- 或把 profile 的 timezone 固定为与出口 IP / 账单一致的时区（如 `Asia/Kuala_Lumpur`）；
- 付款前检查：`m.stripe.com/6` 的 `g` 时区、页面 `ipCountryHint`、账单国家、浏览器时区四者一致。

---

## 三、代码修改文件清单（v0.8.15）

| 文件 | 作用 |
| --- | --- |
| `automation/engine/network.py` | 新增 `locale_preferences()`，补齐基础语言 |
| `automation/engine/launch_identity.py` | 传入完整语言链；`CANVAS_PREFS` 关闭 tracking protection 相关 prefs |
| `src/camoufox_pm/core/browser_defaults.py` | 新增：排除默认 uBlock Origin + 关闭 tracking protection prefs |
| `src/camoufox_pm/core/profile_manager.py` | 手动启动 profile 时应用 launch defaults |
| `src/camoufox_pm/core/account_browser.py` | 账号浏览器启动 options 应用 launch defaults |
| `src/camoufox_pm/core/fingerprint_generator.py` | Windows 新 profile 默认 `stable_canvas=False` |
| `web/src/components/profile-form.tsx` | 新建 profile 表单默认 `stableCanvas=false` |
| `docs/profile-settings.md` | 更新 canvas 默认行为说明 |
| `docs/extensions.md` | 说明默认 uBlock Origin 在 profile 启动时被排除 |
| `tests/unit/test_automation_locale.py` | 语言链回归测试 |
| `tests/unit/test_browser_defaults.py` | 支付兼容 launch defaults 回归测试 |
| `tests/unit/test_fingerprint_generator.py` | 更新 canvas 默认值断言 |

---

## 四、升级与验证步骤

1. 安装 v0.8.15（或源码更新后重启桌面程序）；
2. 如果使用已有 profile：编辑 profile，将 Canvas 设置为 **Randomised / 非 stable**，保存后关闭窗口重新打开（仅在数据库里改设置时，必须重新启动浏览器进程才会生效）；
3. 打开 Claude 结账页，用抓包/开发工具确认：
   - `POST https://m.stripe.com/6` 字段 `a.o` 与其它 profile 不再相同；
   - `https://r.stripe.com/b` 和 `https://m.stripe.network/inner.html` 返回 200；
   - `m.stripe.com/6` 中 `n=false`；
4. 提交付款后确认：
   - `setup_intents/.../confirm` 或 `payment_intents/.../verify_challenge` 返回 200；
   - `last_setup_error` / `last_payment_error` 为 `null`；
   - `subscription_details.status == "active"`。

---

## 五、构建与发布

```bash
# 1. 重建前端与 Windows 安装包
python scripts/build_webui.py
python scripts/build_desktop.py --package

# 2. 发布源码与 tag
git push custom custom-onboarding
git push custom v0.8.15
```

本地产物：

- `dist/camoufox-pm-windows-x86_64-setup.exe`
- `dist/camoufox-pm-windows-x86_64-setup.exe.sha256`

GitHub Release：`dreamtumulus/camoufox-profile-manager-custom` 的 `v0.8.15` tag 会触发 `.github/workflows/release.yml`，构建 Windows / macOS / Linux 安装包并自动发布。
