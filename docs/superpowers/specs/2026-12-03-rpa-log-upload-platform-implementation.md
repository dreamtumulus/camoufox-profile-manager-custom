# 客户端日志：服务端实施方案（交给 rpa-platform 实现）

> status: proposed

日期：2026-12-03。写给在 rpa-platform 仓库里实现的人。这份文档自己就够用，不需要再看别的稿子。

依据的平台源码：`feat/luban-system` 分支 `230629d`。文中提到的平台文件都对着这个版本核对过；动手时如果已经变了，以当时的代码为准。

附件（都在 camoufox-profile-manager-custom 仓库里）：

| 文件 | 用途 |
| --- | --- |
| `docs/superpowers/specs/assets/rpa-log-upload/prototype.html` | 执行台页面的原型，可以点。需求方已确认。实现前复制到平台仓库的 `docs/prototypes/client-logs.html` |
| `docs/superpowers/specs/2026-12-03-rpa-log-upload-platform-plan.md` | 方案的审核稿，记着每一处是谁在什么时候定的 |
| `docs/superpowers/specs/2026-12-03-rpa-log-upload-client-plan.md` | 客户端一侧怎么做，联调时参考 |

## 一、要做成什么

上号客户端（Camoufox Profile Manager）每上完一次号，把这一次的日志传给平台。平台收下、保存 30 天，在执行台上能按账号、单号、系统、结果、日期查到，能看每一行，能下载。

现在平台没有任何接收上传的接口，这是新增的一组接口和一个新页面。不改现有的接口、表和流程。

## 二、哪些已经定了

**需求方定的，实现时不能改：**

| 事项 | 决定 |
| --- | --- |
| 怎么存 | 存成文件，不建表 |
| 留多久 | 30 天，总量上限 1 GB，超过时从最早的删起 |
| 同一个编号再传 | 拒绝，返回 409，保留第一次的 |
| 执行台页面 | 要做。列表分页，每页最多 200 条 |
| 谁能读 | 有密钥都能读，也都能传，不另分权限 |

**写这份文档时补的三处，需求方 2026-12-04 同意：**

| 事项 | 决定 |
| --- | --- |
| 敏感字段 | 只删每一行最外层的，不往里找（4.2） |
| 不认识的字段 | 忽略，不保存，不报错（4.2） |
| 列出的速度 | 一万份时第一页不超过 1 秒，实现后实测（5.3） |

**我定的，实现时发现不合适可以改，改了要告诉客户端一侧：**

每页 50、100、200 三档和默认 50；各字段的长度上限（4.2）；清理由 `api` 进程做；临时目录的名字；列出时在进程里留概要（5.3）。

**对外的约定，发布后客户端就依赖它们，改动要先和客户端一侧对齐：**

接口的地址和方法；201、409、401、404、413、422、5xx 各自的含义（十二）；请求体的字段名。

## 三、分成两个任务

平台的规范要求一个任务一个范围文件。分两个，先后做：

| 任务 | 内容 | 范围文件 |
| --- | --- | --- |
| A | 四个接口、存储、清理、配置、接口文档 | `docs/superpowers/tasks/<日期>-client-logs-api.md` |
| B | 执行台的「客户端日志」页 | `docs/superpowers/tasks/<日期>-client-logs-page.md` |

A 做完就可以发布，客户端就能联调，不用等 B。

## 四、接口

四个接口都在 `/api/client-logs` 下，挂在 `_guarded` 里，和别的接口一样要 `X-API-Key`。接口文档页上新开一组「客户端日志」。

| 操作 | 接口 | 成功 |
| --- | --- | --- |
| 上传一次的日志 | `PUT /api/client-logs/{log_id}` | 201 |
| 列出 | `GET /api/client-logs` | 200 |
| 查看一次 | `GET /api/client-logs/{log_id}` | 200 |
| 取回日志 | `GET /api/client-logs/{log_id}/trail.jsonl` | 200 |

### 4.1 编号

`log_id` 由客户端生成：16 到 64 个字符，只能是字母、数字、`_`、`-`（`[0-9A-Za-z_-]{16,64}`）。不合格是 422 `FLOW_INPUT_INVALID`。

客户端现在用的是 16 位十六进制。

### 4.2 上传

请求体：

```json
{
  "kind": "rpa_onboarding",
  "client": {"name": "camoufox-profile-manager", "version": "0.8.2", "os": "macOS"},
  "account": "someone@example.com",
  "trigger": "auto",
  "started_at": "2026-12-03T16:50:11.120+08:00",
  "finished_at": "2026-12-03T16:52:40.031+08:00",
  "result": "done",
  "reason": null,
  "systems": [
    {"system": "onedayapi", "order_no": "ODAY-ACC-20261203-000012", "result": "done", "reason": null}
  ],
  "lines": [
    {"time": "2026-12-03T16:50:11.120+08:00", "level": "INFO", "step": "press", "event": "pressed"}
  ]
}
```

| 字段 | 必填 | 规则 |
| --- | --- | --- |
| `kind` | 是 | 小写字母开头，小写字母、数字、下划线，最多 32 个字符。现在客户端只传 `rpa_onboarding`；别的合规的值也收下 |
| `client.name`、`client.version`、`client.os` | 是 | 各 1 到 64 个字符 |
| `account` | 否 | 最多 254 个字符 |
| `trigger` | 否 | 最多 32 个字符。现在有 `onboard`、`retry`、`auto` |
| `started_at`、`finished_at` | 是 | 带时差的 ISO 时间。只校验能不能解析，不比较先后，原样保存客户端的写法 |
| `result` | 是 | 1 到 64 个字符。平台不解释它的含义 |
| `reason` | 否 | 最多 500 个字符 |
| `systems` | 否 | 最多 20 项；不给时当作空的 |
| `systems[].system` | 是 | 1 到 64 个字符 |
| `systems[].order_no` | 否 | 最多 64 个字符 |
| `systems[].result` | 否 | 最多 64 个字符 |
| `systems[].reason` | 否 | 最多 500 个字符 |
| `lines` | 是 | 1 到 5000 项，每一项必须是 JSON 对象。里面有什么字段平台不校验 |

不认识的字段（最外层、`client` 里、`systems[]` 里）忽略，不保存，不报错：以后客户端加字段时旧平台仍然收得下。

平台收到后：

1. 校验，不合格返回 422 `FLOW_INPUT_INVALID`，`error.details` 指出字段（现有的校验错误处理会自动做）。
2. 去掉敏感字段：`lines` 里每一行**最外层**名字是 `link`、`auth_link`、`code`、`code_state`、`key`、`api_key`、`password`、`token`、`cookie`、`authorization` 的字段删掉，名字不分大小写。去掉了几个记进概要的 `removed_fields`。
   - 只看最外层，不往里找。客户端的日志里有嵌套的 `{"code": "onedayapi", "name": ...}`，那个 `code` 是系统编码，不是授权码，不能删。
3. 保存（五）。

成功返回 201：

```json
{
  "log_id": "3f9a1c0e5b7d4a21",
  "date": "20261203",
  "received_at": "2026-12-03T16:52:41+08:00",
  "uploaded_by": "operator-a",
  "lines": 96,
  "size": 32617
}
```

- `date`：存在哪一天的目录下。按平台收到的时间、`RPA_ORDER_UTC_OFFSET` 的时差算，和证据目录、单号里的日期一个算法。
- `received_at`：平台收到的时间，同一个时差，到秒。
- `uploaded_by`：`caller_name(request)`，上传用的那把密钥的名称；没有启用鉴权时是 `null`。
- `lines`：行数。`size`：存下的 `trail.jsonl` 的字节数。

同一个编号已经有一份时返回 409 `CLIENT_LOG_EXISTS`，什么都不写，原来那份一个字节都不变。不比较两次的内容是否相同。

### 4.3 列出

`GET /api/client-logs?page=1&page_size=50&account=…&order_no=…&system=…&result=…&date=2026-12-03&kind=…`

| 参数 | 规则 |
| --- | --- |
| `page` | 从 1 开始，默认 1。小于 1 是 422 |
| `page_size` | 默认 50，1 到 200。超出是 422 |
| `account` | 和概要里的 `account` 完全相等，去掉首尾空白、不分大小写 |
| `order_no` | `systems` 里有一项的 `order_no` 和它完全相等 |
| `system` | `systems` 里有一项的 `system` 和它完全相等 |
| `result` | 和最外层的 `result` 完全相等 |
| `date` | 写成 `2026-12-03`，只看这一天目录下的 |
| `kind` | 和 `kind` 完全相等 |

给了的条件都要满足。没有模糊匹配。

响应：

```json
{
  "items": [ { "…": "和 4.4 的概要相同" } ],
  "total": 230,
  "page": 1,
  "page_size": 50
}
```

- 排序：`received_at` 从新到旧；同一秒的按 `log_id` 从小到大。同样的条件翻页，顺序不变。
- `total` 是符合条件的总数，不是这一页的条数。
- 页码超过最后一页：`items` 是空的，`total` 照常给，状态 200。
- 一份都没有、目录还不存在：`items` 是空的，`total` 是 0，状态 200。
- 翻页中间有新日志传上来，列表整体往后挪，下一页开头会重复上一页末尾的几份。不为此做快照。

### 4.4 查看一次

`GET /api/client-logs/{log_id}`，返回这一份的概要：

```json
{
  "log_id": "3f9a1c0e5b7d4a21",
  "kind": "rpa_onboarding",
  "client": {"name": "camoufox-profile-manager", "version": "0.8.2", "os": "macOS"},
  "account": "someone@example.com",
  "trigger": "auto",
  "started_at": "2026-12-03T16:50:11.120+08:00",
  "finished_at": "2026-12-03T16:52:40.031+08:00",
  "result": "done",
  "reason": null,
  "systems": [
    {"system": "onedayapi", "order_no": "ODAY-ACC-20261203-000012", "result": "done", "reason": null}
  ],
  "date": "20261203",
  "received_at": "2026-12-03T16:52:41+08:00",
  "uploaded_by": "operator-a",
  "trace_id": "9c0f…",
  "lines": 96,
  "size": 32617,
  "removed_fields": 0
}
```

`trace_id` 是上传那次请求的追踪编号。没有这份日志、已经被清理、编号格式不对：404 `CLIENT_LOG_NOT_FOUND`。

### 4.5 取回日志

`GET /api/client-logs/{log_id}/trail.jsonl`，返回存下的文件：一行一个 JSON 对象，UTF-8。

- `Content-Type: text/plain; charset=utf-8`，当作下载，文件名 `client-log-<log_id>.jsonl`。
- 带 `Cache-Control: no-store` 和 `X-Content-Type-Options: nosniff`（和取证的文件一样，见 `app/api/evidence.py` 的 `_SAFE_HEADERS`）。
- 没有时 404 `CLIENT_LOG_NOT_FOUND`。

### 4.6 错误码

新增三个，都用平台统一的错误格式（`status`、`trace_id`、`error.code`、`error.message`）：

| 错误码 | HTTP | 什么时候 |
| --- | --- | --- |
| `CLIENT_LOG_NOT_FOUND` | 404 | 没有这份日志，或者已经过了保留期 |
| `CLIENT_LOG_EXISTS` | 409 | 这个编号已经有一份，这次没有保存 |
| `CLIENT_LOG_STORE_UNAVAILABLE` | 503 | 日志目录写不了或读不了 |

沿用现有的：401（密钥）、413 `REQUEST_TOO_LARGE`（超过 1 MB 或没带 `Content-Length`，现有的中间件已经拦）、422 `FLOW_INPUT_INVALID`。

**不要返回 500。** 磁盘满、没有权限、目录读不了都是 503。客户端遇到 5xx 会稍后重试，遇到 422、413 会放弃这一份，所以 422 只能用于内容真的不合格。

## 五、存储

### 5.1 放在哪

取证目录（`settings.session_evidence_dir`）下面，和证据并排：

```
<取证目录>/client-logs/<日期>/<log_id>/
    meta.json      4.4 的概要，另加 "format": 1
    trail.jsonl    日志：去掉敏感字段后的每一行，一行一个 JSON 对象
<取证目录>/client-logs/.incoming/<随机名>/     写到一半的，改名之前在这里
```

- 证据在 `<取证目录>/calls/` 下，会话宿主的清理（`app/rpa/retention.py` 的 `prune_bundles`）只看 `calls/`，不会碰 `client-logs/`。已对着代码核对。
- 生产环境不用加挂载：`api` 容器已经把数据目录的 `sessions/` 挂在 `/srv/platform/logs/sessions`，可读可写（`docker-compose.yml` 的 `api` 服务）。开发编排里 `api` 挂的是 `session-evidence` 卷，也够用。
- `trail.jsonl` 每行用 `json.dumps(行, ensure_ascii=False, separators=(",", ":"))` 写，字段顺序不变。

### 5.2 写入

写文件是同步的磁盘操作，放进 `asyncio.to_thread`。步骤：

1. 拿一把进程里的锁（模块级的 `threading.Lock` 就够：`api` 只有一个实例，保存只要几毫秒）。
2. 在 `client-logs/` 下每一天的目录里看有没有叫这个编号的目录。有就是 409。
3. 在 `.incoming/<随机名>/` 里写好 `trail.jsonl` 和 `meta.json`。
4. 建好当天的目录，把临时目录改名成 `<日期>/<log_id>/`。
5. 放锁。

任何一步出 `OSError`：删掉临时目录，返回 503。`.incoming` 的名字以点开头，不符合日期目录的规则，列出和清理都不会把它当成日志。

启动时把 `.incoming/` 里超过一小时的残留删掉。

读的一方只认：名字是 8 位数字的日期目录、名字符合编号规则的日志目录、是真目录而不是符号链接（用 `app/rpa/retention.py` 里现成的 `platform_dirs` 和 `DATE_NAME`）。`meta.json` 读不出来或不是对象的那一份跳过，记一条警告。

第一次那份过了保留期被清理之后，同一个编号可以再传。

### 5.3 列出要快

列出要给总数，所以要看保留期内的全部概要。按每天几百份、保留 30 天算，大约一万个 `meta.json`。

**要求：目录里有一万份时，列出第一页不超过 1 秒，并且这期间别的接口照常响应。** 实现后要造一万份实测一次，把数字写进实施记录。1 秒这条线是我提的，需求方 2026-12-04 同意；没有测过用户能接受多慢。

建议的做法：`meta.json` 写下后不会再改，所以读过一次的概要可以留在进程里（按日志目录的路径记）。每次列出只列目录名，新出现的才读文件，目录没了的从内存里去掉。读文件和筛选排序都放在 `asyncio.to_thread` 里。

为什么要紧：`api` 只有一个进程，上号客户端取单、取授权链接也走它。列出慢，这些请求会跟着慢。

## 六、清理

- 规则和证据相同：超过保留天数的删；总量超过上限时从最早的删起；清理后空了的日期目录删掉。以一份日志（一个 `<log_id>/` 目录）为单位。
- 一份日志的时间按它的 `meta.json` 的修改时间算，大小是目录里两个文件的总和。
- 由 `api` 进程做：启动时一次，之后每小时一次，放在 `asyncio.to_thread` 里。某一轮出错只记日志，下一轮照常。可以照 `app/core/session_evidence.py` 的 `EvidenceSweeper` 写一个，但不要改它。
- 清理和上传用同一把锁，避免清理时正好在写。
- 只动 `client-logs/` 下平台自己建的目录，不跟着符号链接走，不碰 `calls/`。

## 七、配置

`app/config.py` 的 `Settings` 加两项，都用现成的 `_positive_int` 读：

| 环境变量 | 字段 | 默认 | 含义 |
| --- | --- | --- | --- |
| `RPA_CLIENT_LOG_KEEP_DAYS` | `client_log_keep_days` | 30 | 客户端日志保留几天 |
| `RPA_CLIENT_LOG_MAX_MB` | `client_log_max_mb` | 1024 | 总共最多占多少 MB |

两份编排文件都把这两项传给 `api`（只传给 `api`：清理是它做的）。`.env.example` 加上说明。请求体上限 `RPA_MAX_BODY_BYTES` 不动。

## 八、任务 A：后端要动的文件

| 文件 | 改动 |
| --- | --- |
| `app/api/client_logs.py`（新） | 四个路由；把核心的异常映射成 404、409、503 |
| `app/api/client_log_docs.py`（新） | 文档页上的参数说明、响应说明、上传的手写示例 |
| `app/api/schemas/client_logs.py`（新） | 请求和响应模型 |
| `app/core/client_logs.py`（新） | 去敏感字段、保存、查找、列出、取文件路径、清理、定时清理。不依赖 FastAPI |
| `app/config.py` | 两项配置 |
| `app/bootstrap.py` | 一个函数：按配置建好定时清理 |
| `app/main.py` | 挂路由；`_API_GROUPS` 加「客户端日志」；`lifespan` 里启动和停止清理 |
| `docker-compose.yml`、`docker-compose-dev.yml`、`.env.example` | 两项配置 |
| `docs/api.md` | 新增「客户端日志」一节；错误码表加三行 |
| `docs/frontend-api.md` | 一段：执行台用到的三个读接口 |
| `docs/deployment.md` | 环境变量表加两行；数据目录表里 `sessions/` 那一行补上 `client-logs/` |
| `tests/api/test_client_logs_api.py`（新） | 接口测试 |
| `tests/test_client_log_store.py`（新） | 存储和清理的测试 |
| `tests/test_client_log_config.py`（新） | 配置和编排的测试 |
| `tests/api/test_docs_all_groups.py` | `BODY_EXAMPLES` 加上传接口：这个文件要求每个带请求体的接口都有手写示例 |

不能动：`app/api/evidence*.py`、`app/core/evidence_archive.py`、`app/rpa/`、`app/core/session_evidence.py`、`app/systems/`、`migrations/`、`connector/`。不加依赖。

要留意的：

- `app/main.py` 的 `lifespan` 现在 64 行，已经超过函数 50 行的软上限，硬上限是 80 行。建清理的代码放进 `app/bootstrap.py`，`lifespan` 里只加启动和停止两三行。
- 新模块要有中文的职责说明，公开的类和跨模块的函数要有中文 docstring；普通模块 350 行软上限、500 行硬上限。`app/core/client_logs.py` 写不下就按「保存和读取」「清理」拆成两个文件。
- 测试里取证目录是换成临时目录的（`tests/api/test_evidence_api.py` 的 `api` 夹具改 `app.state.settings`）。路由每次请求都从 `request.app.state.settings` 取目录，不要在启动时把目录记死。
- 测试不许跳过（`pytest.skip`、`skipif` 都不行）。

## 九、任务 A：测试要覆盖的

**上传和读取**

- 上传后能列出、能查看，取回的 `trail.jsonl` 逐行和传上去的一样（去掉敏感字段之后）。
- 响应里的 `date`、`received_at` 按配置的时差算；`uploaded_by` 是密钥名称，没有鉴权时是 `null`。
- 中文、表情符号原样存取。

**拒绝第二次**

- 同一个编号再传是 409，`meta.json` 和 `trail.jsonl` 的字节没变，修改时间也没变。
- 第一次是前一天传的（在另一天的目录里）也是 409。
- 两个请求同时传同一个编号，一个 201，一个 409，磁盘上只有一份。
- 第一份被清理后，同一个编号能再传。

**不合格的请求**

- 不带密钥 401。
- 编号太短、太长、有别的字符：422。
- 缺必填项、`lines` 是空的、超过 5000 行、某一行不是对象、`systems` 超过 20 项、时间不带时差：422，`error.details` 指出字段。
- 超过 1 MB：413。
- 多出不认识的字段：201，概要里没有它。

**敏感字段**

- 十个名字各自被去掉，大写的也去掉，`removed_fields` 的数对。
- 嵌套在里面的同名字段不动（用 `{"systems": [{"code": "onedayapi"}]}` 这样的行验证）。

**列出**

- 每个筛选条件单独用、组合用都对；`account` 不分大小写；没取到单号的日志按单号筛不出来。
- 新的在前；同一秒的顺序固定。
- `total` 是符合条件的总数；各页不重不漏；最后一页不满；页码超出时 `items` 是空的；`page_size` 是 0 或 201 是 422。
- 目录不存在时是空列表，不是错误。

**安全**

- 路径里夹带 `..`、斜杠、编码过的斜杠，取不到别的文件。
- 日志目录或日期目录是符号链接时不跟着走。
- `trail.jsonl` 的响应头有 `no-store` 和 `nosniff`，类型是纯文本。

**清理**

- 过期的被删；超量时从最早的删起，删到上限以内为止；空的日期目录被删。
- 清理不动 `calls/`；`prune_bundles` 不动 `client-logs/`。
- `.incoming/` 里一小时前的残留在启动时被删，刚写的不删。

**存不了**

- 目录不能写时上传返回 503，不是 500，磁盘上不留半份。
- 目录读不了时列出返回 503。

**配置和文档**

- 两项配置的默认值、读环境变量、写错时启动报错并指出是哪个变量。
- 两份编排都把两项配置传给 `api`。
- 文档页上有「客户端日志」这一组，四个接口都有中文说明，上传有手写示例。

## 十、任务 B：执行台的页面

照原型做。原型里灰色的顶条和底部「页面上没写出来的规则」是原型自己的，不属于页面。

**位置**：导航「客户端日志」，排在「取证」后面，地址 `/console/client-logs`，进入时才加载。

**列表**

- 标题旁写「共多少份」。新的在前。不自动刷新，「刷新」重新读当前这一页。
- 每页 50 条，可以改成 100 或 200 条。页码在列表下面；手机上只有上一页、下一页和「第几页 / 共几页」。只有一页时两个箭头都不能点。
- 每份显示：结束时间和用时、账号、结果、系统和业务单号、原因、怎么开始的、上传用的密钥名称和客户端版本。
- 桌面端是表格，手机上是卡片（以 768 宽为界，用 `shared/ui/useIsMobile.ts`）。

**筛选**

- 账号、业务单号、系统、结果、日期，可以同时用，点「查询」才生效，「重置」清空。
- 条件、页码、每页条数都写进地址栏；带着这些参数的地址直接打开能看到同样的内容。
- 换了条件或每页条数，回到第 1 页。
- 系统的选项用平台的系统列表（和取证页一样）；结果的选项是下面七个。
- 手机上条件收进「筛选」按钮。

**抽屉**

- 点一行或点「查看」打开；桌面端宽 760，手机上全屏。
- 上半部分是概要；下半部分是日志，一行一条：时刻、步骤、事件、其余各项。
- 可以只看警告和错误、按步骤筛选；点一行展开这一行的原文。
- 「下载」保存 `trail.jsonl`（用 `shared/utils/download.ts` 的 `saveBlob`）。
- 概要里每个单号后面有「这笔单的证据」，到 `/console/evidence?order_no=<单号>`。
- 日志已经不在（404）时，抽屉里说明「没有这份日志」，可以关闭并刷新列表。
- 某一行不是合格的 JSON 时，这一行按原文显示，别的行照常。

**名称对照**（不认识的值原样显示）

| 结果 | 显示 | 颜色 |
| --- | --- | --- |
| `done` | 成功 | 绿 |
| `failed` | 失败 | 红 |
| `timeout` | 超时 | 橙 |
| `challenge` | 遇到验证 | 橙 |
| `skipped` | 跳过 | 灰 |
| `unknown` | 结果不明 | 橙 |
| `stopped` | 没办完 | 灰 |

怎么开始的：`auto` 自动上号、`onboard` 上号、`retry` 重试。原因原样显示。结果不能只靠颜色区分，要有文字。

**保密**：日志带着平台密钥发请求取回来（`shared/api/http.ts` 的 `requestBlob`），再在本页显示或保存，密钥不进地址。日志内容一律按文字显示，不当成 HTML。

**要动的文件**

| 文件 | 改动 |
| --- | --- |
| `docs/prototypes/client-logs.html`（新） | 原型，从附件复制 |
| `frontend/src/pages/ClientLogsPage.tsx`、`ClientLogsPage.module.css`（新） | 页面 |
| `frontend/src/features/client-logs/`（新） | 照 `features/evidence/` 的分法：`api/`、`components/`、`hooks/`、`model/`、`index.ts` |
| `frontend/src/app/navigation.tsx`、`router.tsx` | 导航项、路由 |
| `frontend/src/shared/ui/icons.ts` | 一个新图标，按用途起名 |
| `frontend/src/pages/ClientLogsPage*.test.tsx` 和 `features/client-logs/` 下的测试（新） | 测试 |
| `docs/status/frontend-client-logs-page-baseline.md`（新） | 做完后的验收记录 |
| `docs/frontend.md` | 开头那一段列着已有的页面，补上这一页、它的基线和原型 |

**测试要覆盖的**（桌面端和移动端各一套）：列表、空状态、读取失败；每个筛选条件和地址栏；翻页、改每页条数、换条件回到第 1 页、只有一页；抽屉里的概要、只看警告和错误、按步骤筛选、展开一行、下载；日志已经不在时的说明；到取证页的链接；不认识的结果原样显示。

测试环境看不到真实的样式。颜色、对齐、横向溢出要在浏览器里实际看一遍，桌面端和 375 宽各一遍，记进验收记录。

## 十一、文档

- `docs/api.md`：新增一节「客户端日志」，写四个接口、请求体的字段表、保留规则、谁能读。错误码表加三行。
- `docs/frontend-api.md`：执行台用到的三个读接口。
- `.env.example`：两项配置的说明。
- `docs/deployment.md`：环境变量表加两行；数据目录表里 `sessions/` 那一行补上 `client-logs/`。
- 两个任务范围文件做完后把 `status` 改成 `verified`，`evidence` 指向实际的文件。

## 十二、客户端会怎么调用

写在这里是为了让服务端知道每个状态码在对面会引起什么。

- 每上完一次号传一次，一次一个请求，带 `Content-Length`。请求体中位约 32 KB，最大见过 39 KB；客户端自己限制在 900 KB、5000 行以内。
- 上号结束约 5 秒后发。一台电脑一天最多见过 90 次。同一时刻只发一份。
- 请求超时 15 秒。

| 平台的回答 | 客户端怎么办 |
| --- | --- |
| 201 | 记成已传 |
| 409 `CLIENT_LOG_EXISTS` | 当作上一次已经传上去了，记成已传 |
| 连不上、超时、5xx | 1、5、15 分钟后重试，之后每小时一次，满 7 天放弃。每次用同一个编号 |
| 404 | 认为平台还没升级，全部暂停，一小时后再试 |
| 401 | 全部暂停，等密钥重新可用 |
| 413、422 | 放弃这一份，不再重试 |

所以：

- 已经保存成功但响应没送到时，客户端会用同一个编号再传，得到 409，这是正常路径，不是错误。
- 路由存在但找不到东西时用的 404 只出现在读接口上。上传接口不要返回 404，否则客户端会当成平台没升级。

## 十三、验收

**检查命令**（任务 A 在仓库根，任务 B 另外在 `frontend/` 下）：

```bash
uv run ruff check app tests
```

```bash
uv run ruff format --check app tests
```

```bash
uv run pytest -m "not live"
```

```bash
uv run python scripts/check_code_policy.py --changed --task docs/superpowers/tasks/<任务文件>.md
```

```bash
npm run lint && npm run format:check && npm run typecheck && npm test && npm run build
```

**手工联调**（服务跑起来之后；`$RPA_URL` 是平台地址，`$RPA_KEY` 是一把有效的密钥，`sample.json` 是 4.2 那样的请求体）：

```bash
curl -sS -i -X PUT "$RPA_URL/api/client-logs/0123456789abcdef" -H "X-API-Key: $RPA_KEY" -H "Content-Type: application/json" --data-binary @sample.json
```

```bash
curl -sS "$RPA_URL/api/client-logs?page=1&page_size=50" -H "X-API-Key: $RPA_KEY"
```

```bash
curl -sS "$RPA_URL/api/client-logs/0123456789abcdef/trail.jsonl" -H "X-API-Key: $RPA_KEY"
```

第一条再发一次应该是 409。

**和真实客户端联调**：客户端一侧做完后，用装好的应用真的上一次号，在「客户端日志」页看到这一份，再和那台电脑上 `rpa-onboarding.log` 里这一次的行对比。这一步要等客户端，不挡任务 A 发布。

## 十四、发布

1. 任务 A：重建并重启 `api`。新接口只增不改，老客户端不受影响。
2. 任务 B：重建并重启 `console`。
3. 发布后在服务器上确认一次：`api` 容器能在数据目录的 `sessions/` 下建出 `client-logs/`（传一份，看是 201 还是 503）。
4. 之后再发客户端。

## 十五、没有验证过的

- 只需要重启 `api` 和 `console`、常驻会话不受影响：这是读编排文件得出的（会话由 `session-host` 持有），没有实际试过。
- `api` 容器对 `sessions/` 目录有写权限：编排里挂载没有写成只读，但现在 `api` 只读这个目录，没有实际写过。所以有十四的第 3 步。
- 一万份时列出要多久：没有测过，见 5.3。
- 上传 1 MB 的请求体时解析要多久：没有测过。校验是在处理请求的循环里做的，按 1 MB 估计是几毫秒到几十毫秒；正常的请求只有 32 KB。

## 十六、这一期不做的

- 在执行台上删除日志。
- 平台解析日志内容、做统计。
- 按密钥区分谁能读哪些日志。
- 在取证页或业务单上显示对应的客户端日志（这一期只有从日志到取证页的链接）。
- 模糊搜索账号或单号。
- 记审计：谁看了、谁下载了哪一份。

实现中发现需要其中哪一项，记进任务范围文件的「范围外发现」，不要顺手做。
