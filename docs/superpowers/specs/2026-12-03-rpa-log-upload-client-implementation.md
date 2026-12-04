# 上号日志上传：客户端实施方案

> status: implemented

日期：2026-12-04。写给在本项目里实现的人。这份文档自己就够用。**2026-12-04 已照这份文档实现**，做了什么、和这份文档不同的四处、验证到哪一步，记在 `2026-11-29-rpa-platform-onboarding-design.md` 的 11.17。

依据的源码：`custom-onboarding` 分支 `b7ec196`。文中的文件和函数都对着这个版本核对过；数字来自这台 Mac 上装好的应用 12 月 2 日、3 日的上号日志（130 次、9296 行）。

相关文档：

| 文件 | 用途 |
| --- | --- |
| `2026-12-03-rpa-log-upload-client-plan.md` | 客户端方案的审核稿，记着每一处是谁在什么时候定的 |
| `2026-12-03-rpa-log-upload-platform-implementation.md` | 服务端实施方案：接口的请求、响应、错误码以它为准 |
| `assets/rpa-log-upload/client-flow.svg` | 流程图 |

## 一、要做成什么

每次上号结束后，把这一次的上号日志传到 RPA 平台的 `PUT /api/client-logs/{编号}`。不管结果是什么都传。传不上去不影响上号的结果、操作记录和速度。页面一个字不加。

## 二、哪些已经定了

**需求方定的，实现时不能改：**

| 事项 | 决定 |
| --- | --- |
| 哪些传 | 不管结果是什么，每一次都传 |
| 应用被强制结束的那一次 | 下次启动时从本机文件补传 |
| 传不上去 | 从存进待上传表算起，满 7 天放弃 |
| 页面 | 不显示上传状态，只写应用日志 |
| 结束后 | 等 5 秒再打包 |
| 速度 | 等待、打包、存表、发送都不在上号的路上（十一） |

**写这份文档时补的七处，需求方 2026-12-04 同意：**

| 事项 | 做法 | 在哪 |
| --- | --- | --- |
| 手动上号按下后没有开始监听（被拒绝、浏览器没开成、没有系统） | 这一次当场结束并上传。审核稿里漏了这种情形，不处理的话它要等到下次按下或应用退出才传 | 四 |
| 自动上号的一次什么时候结束 | 只认「这一行结束」，监听停止不算：结果和原因在「这一行结束」那一行里 | 四 |
| 一次里最多留多少行 | 开头 500 行加最后 4000 行，中间的不要 | 五 |
| 没取到结果的系统 | 也列进概要，结果是空的，这样在平台上按系统能筛到 | 6.2 |
| 「没办完」的原因 | 取被拒绝的原因；没有时写这一次是怎么结束的 | 6.3 |
| 密钥被拒绝之后什么时候再发 | 连接被重新接受，或者过了一小时 | 8.3 |
| 表里没列的状态码 | 一律稍后再试 | 8.2 |

**和平台的约定，改动要先和服务端对齐：** 接口地址、请求体的字段名、每个状态码的含义（8.2）。

## 三、现在的代码

实现要接的地方，都核对过：

| 事实 | 位置 |
| --- | --- |
| 日志一行一个 JSON，只写进文件，内存里不留。每行带 `run_id`、`trigger`、`profile`、`name`、`email` | `core/rpa_onboarding/trail.py` 的 `log` |
| 编号是 `secrets.token_hex(4)`，8 位。平台要求至少 16 位 | `trail.begin` |
| 同一个账号再 `begin`，上一次直接被换掉，没有任何通知 | `trail.begin`：`_runs[profile_id] = run` |
| 一次从三处开始：`open_row`（`onboard`）、`retry_row`（`retry`）、`run_row`（`auto`） | `api/routes/rpa_onboarding.py`、`core/onboarding_queue.py` |
| 自动上号的一行结束时写 `queue`/`row_finished`，带 `result` 和 `reason` | `OnboardingQueue._work` |
| 监听停止时写 `watch`/`stopped`。五种情形会停：浏览器关了、被新的浏览器换掉、监听被拒绝、读进度时发现浏览器没了、应用退出 | `core/rpa_onboarding/watch.py` 的 `Onboarding._drop` |
| 成功的结果写在 `settle`/`result` 行的 `record` 字段（`done`、`failed`、`unknown`）；`record`/`written` 行只在失败时写 | `watch.py` 的 `_settle`、`_failed`；`onboarding_queue.py` 的 `run_row` |
| 向平台发请求都经过 `_client()`：15 秒超时、连接 5 秒、不跟重定向；测试用模块级的 `transport` 换成替身 | `core/rpa_onboarding/platform.py` |
| 保存的地址和密钥用 `RpaStore.credentials()` 取；`saved()` 里有 `read_at`（上次被接受的时间）和 `refused_at`（被拒绝的时间，被接受时是空的） | `core/rpa_onboarding/store.py` |
| 数据库是一个 SQLite 连接（WAL），在事件循环的线程里同步使用 | `core/database.py` |
| 启动：`trail.open_in(...)` 之后是 `queue.recover()`。退出：`watch.shutdown()`，再 `queue.shutdown()` | `main.py` 的 `lifespan` |
| 桌面应用拿到数据目录的锁之后才导入 `main.app`，同一个数据目录只开一个 | `desktop.py` 的 `run_desktop`、`_instance_lock` |

审核稿第二节有一句写错了，已改：它说「记录已写」那一行带结果，实际上成功的结果只在 `settle`/`result` 行里。

平台会删掉每一行最外层名字是 `link`、`auth_link`、`code`、`code_state`、`key`、`api_key`、`password`、`token`、`cookie`、`authorization` 的字段。本机两天的 9296 行里没有一行用到这些名字。

## 四、一次上号什么时候结束

开始的三处不动。结束时调 `log_upload.finish(profile_id, ended_by)`：

| 情形 | 在哪里调 | `ended_by` | 等 5 秒 |
| --- | --- | --- | --- |
| 自动：队列里这一行结束 | `OnboardingQueue._work`，写完 `row_finished` 之后 | `row_finished` | 等 |
| 手动：监听停止 | `Onboarding._drop`，写完 `watch`/`stopped` 之后。这一次是 `auto` 时不算 | `watch_stopped` | 等 |
| 手动：按下之后没有开始监听 | `open_row`、`retry_row`：`trail.begin` 之后的部分用 `try`/`finally` 包住，出口处这个账号没有监听就结束 | `press_ended` | 等 |
| 同一个账号又开始一次 | `trail.begin`，换掉之前 | `pressed_again` | 不等 |
| 应用正常退出 | `main.py` 的收尾 | `app_closed` | 不等 |

要点：

- `finish` 可以重复调：已经在等、已经打包的这一次，再调什么都不做。
- 自动上号不认监听停止：`row_finished` 比监听停止晚（本机 91 次里中位 0.59 秒，最晚 1.81 秒），而结果和原因只在它那一行里。用户点「停止」时队列会关掉这一行的浏览器，这一行照常走到 `row_finished`；只有应用退出时一行会被取消，那由退出来结束。
- 手动上号按下被拒绝时，如果这个账号之前的监听还在，这一次不结束，等那个监听停止。
- 手动上号有一个系统在交出授权码之前失败时，浏览器会留着等人再按一次，监听不停，这一次也就不结束。再按一次、关掉浏览器、退出应用，它才结束。这是需求方知道的。
- 等 5 秒用事件循环的 `call_later`，常量 `SETTLE_SECONDS = 5.0`。没有在运行的事件循环时当场打包。
- 同一个账号再按一次时，上一轮可能还在跑：上一次当场打包，之后的行归新的一次。这是现有的行为（每按一次是新的一次），不改。

## 五、收集（`trail.py`）

- `begin`：编号改成 `secrets.token_hex(8)`，16 位十六进制，直接当平台的日志编号。
- `Run` 加四项：`head`（开头的行）、`tail`（最后的行，`deque(maxlen=4000)`）、`dropped`（被挤掉几行）、`taken`（已经被取走打包）。
- `log`：在写文件的同一处，把**写进文件的同一段 JSON 文本**留进这一次。前 500 行进 `head`，之后的进 `tail`，`tail` 满了挤掉最早的并计数。`taken` 之后不再留。放在现有的 `try` 里面：`log` 不抛异常这一条不变。
- `begin`：换掉之前，上一次还没被取走时调模块级的回调 `on_replaced(旧的这一次)`。回调由 `log_upload` 启动时挂上，没挂时什么都不做；回调出错不能影响按下。
- 新增两个读的函数：`run_of(profile_id)`、`open_runs()`（还没被取走的全部）。
- `_SECRETS` 加上 `auth_link`、`cookie`、`authorization`，和平台去掉的名单一致。现在没有哪一处写这三个名字。
- `trail.py` 不引入事件循环、数据库和网络。

没有打开日志文件时（`_handler is None`）`log` 照旧直接返回，也就不留行：留下来的和写进文件的永远是同一批。

## 六、打包

一个纯函数，正常结束和补传用同一个：

```python
def pack(lines: list[dict], *, dropped: int = 0, ended_by: str | None = None,
         recovered: bool = False) -> tuple[str, dict] | None:
    """这一次的编号和请求体；一行都没有时返回 None。"""
```

只用这一次的日志行，不读别的状态。

### 6.1 各字段

| 字段 | 取什么 |
| --- | --- |
| 编号 | 第一行的 `run_id` |
| `kind` | `rpa_onboarding` |
| `client.name` | `camoufox-profile-manager` |
| `client.version` | `camoufox_pm.__version__` |
| `client.os` | `macOS`、`Windows`、`Linux` |
| `account` | 第一行的 `email`；空的时候不传 |
| `trigger` | 第一行的 `trigger` |
| `started_at`、`finished_at` | 第一行和最后一行的 `time`。打包时自己加的行（6.4）不算 |
| `systems` | 6.2 |
| `result`、`reason` | 6.3 |
| `lines` | 这一次的全部行，原样 |

平台对长度有上限，超过会整份拒绝（422）。打包时截断：`reason` 和 `systems[].reason` 500 个字符，`account` 254，`result`、`system`、`order_no` 和 `client` 的三项各 64，`trigger` 32。

`log_upload.py` 里取操作系统名时注意：同一个包里有 `platform.py`，标准库的 `platform` 要换个名字导入。

### 6.2 `systems`

按行的先后看一遍，后面的盖前面的：

1. `press`/`systems_chosen` 行：`systems` 列表里每一项的 `code` 是一个系统。
2. 带 `system`（字符串）的任何一行：没有这个系统就加上；行里有 `order_no` 就记成它的单号。
3. `settle`/`result` 行：这个系统的结果是行里的 `record`，原因是 `platform_reason`。
4. `record`/`written` 行：结果是 `result`，原因是 `reason`。

没取到结果的系统也留着，结果和单号是空的。最多 20 项。

### 6.3 `result` 和 `reason`

1. 有 `queue`/`row_finished` 行：用最后一条的 `result` 和 `reason`。
2. 没有时从 `systems` 得出：

| 情形 | `result` | `reason` |
| --- | --- | --- |
| 有系统的结果是 `failed` | `failed` | 那个系统的编码 |
| 没有 `failed`，有 `unknown` | `unknown` | 那个系统的编码 |
| 至少一个系统，而且全是 `done` | `done` | 空 |
| 其余（一个结果都没有，或者有的系统没结果） | `stopped` | 见下 |

`stopped` 的原因，按顺序取第一个有的：最后一条 `press`/`refused`、`press`/`skipped`、`launch`/`failed` 行的 `reason`；补传的写 `interrupted`；`ended_by` 是 `app_closed` 或 `pressed_again` 时写它；都没有就空着。

第 1 条让自动上号的结果和页面上队列显示的一致（`done`、`failed`、`timeout`、`challenge`、`skipped`）。

### 6.4 上限

平台一次最多收 5000 行、1 MB。客户端自己限制在 4502 行、900 000 字节以内：

- 行数：收集时已经限制在 500 加 4000。
- 字节：请求体序列化（`ensure_ascii=False`，UTF-8）后超过 900 000 字节时，从第 501 行起往后删，删到放得下为止，删掉的计进 `dropped`。
- `dropped` 大于 0 时，在第 500 行后面插一行：`{"time": 上一行的时间, "level": "WARNING", "run_id": 编号, "step": "upload", "event": "lines_dropped", "dropped": 几行}`。
- 补传的那一份在末尾加一行：`{"time": 现在, "level": "INFO", "run_id": 编号, "step": "upload", "event": "recovered"}`。

本机两天里最大的一次是 115 行、39 KB，离上限很远。

## 七、待上传表

`store.py` 的 `initialize_tables` 里加：

```sql
CREATE TABLE IF NOT EXISTS rpa_onboarding_log_upload (
    log_id TEXT PRIMARY KEY,
    state TEXT NOT NULL,              -- pending、uploaded、abandoned
    body TEXT,                        -- 请求体（JSON 文本）；传完或放弃后清空
    created_at TIMESTAMP NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_try_at TIMESTAMP,
    last_error TEXT,
    finished_at TIMESTAMP
)
```

另加一个索引 `(state, next_try_at)`。读写的方法放在 `log_upload.py` 里，不往 `store.py` 的 `RpaStore` 里加（它已经 651 行）。

- 存入用 `INSERT OR IGNORE`：同一个编号存两次，第二次什么都不做。
- 传上去或放弃后，这一行留着、`body` 清空：补传靠它知道哪些编号处理过。
- 编号在本机两个日志文件里都找不到了，这一行才删（九）。
- 内容里有账号邮箱，不另外加密：数据库里本来就有这些邮箱。
- 时间用 UTC 的 ISO 文本，和 `store.py` 的 `_now()` 一样。

## 八、发送

### 8.1 请求

`platform.py` 加一个函数：

```python
async def put_client_log(url: str, key: str, log_id: str, body: bytes) -> tuple[int, str | None]:
    """把一次的日志交给平台。返回状态码和平台的错误码；连不上或超时返回 (0, None)。"""
```

- `PUT {url}/api/client-logs/{log_id}`，请求头 `X-API-Key`、`Content-Type: application/json`。
- 用 `content=body` 发字节，这样带 `Content-Length`（平台要求）；不能用流。
- 用现有的 `_client()`，测试的替身才接得上。
- 不抛异常，不调 `_answered`、`_unreached`，不写上号日志。
- 密钥只在请求头里。

### 8.2 平台的回答

| 平台的回答 | 怎么办 |
| --- | --- |
| 2xx | 记成 `uploaded`，清空内容 |
| 409，错误码是 `CLIENT_LOG_EXISTS` | 上一次其实已经传上去了：记成 `uploaded`，清空内容 |
| 413、422 | 记成 `abandoned`，清空内容，应用日志写一条警告 |
| 401、403 | 全部暂停（8.3），这一份不计次数 |
| 404、405 | 平台还没有这个接口：全部暂停一小时，这一份不计次数 |
| 其余：连不上、超时、5xx、408、429、别的 409、别的状态码 | 这一份稍后再试 |

稍后再试的间隔：第 1 次失败后 1 分钟，第 2 次 5 分钟，第 3 次 15 分钟，之后每次 1 小时。从 `created_at` 算起满 7 天还是 `pending` 的，记成 `abandoned`，原因 `expired`。

### 8.3 后台任务

应用里一个任务，一次只发一份，按 `created_at` 从早到晚。有新的一份存入时叫醒它；没事做时最多睡 60 秒。

不发送的时候：

- 没有保存连接（`credentials()` 是空的）。
- 连接标着被拒绝（`saved().refused_at` 有值）。
- 上传得到 401 或 403 之后：记下当时的 `read_at`，直到 `read_at` 变了（连接被重新接受或换了密钥）或者过了一小时。
- 得到 404 或 405 之后的一小时内。

上传得到 401 时**不调** `store.refused()`：不改页面上连接的状态。暂停只记在内存里，应用重启后重新试一次。

应用日志用现有的 `loguru` 的 `logger`，只写编号、状态码、错误码、第几次，不写内容和邮箱。

## 九、启动时：清理和补传

`main.py` 的 `lifespan` 里，在 `trail.open_in(...)` 之后、`queue.recover()` **之前**：

```python
await log_upload.start(profile_manager, Path(settings.db_path).parent)
```

必须在 `queue.recover()` 之前：它可能接着跑没跑完的队列，那些新开始的次不能被当成断掉的。

`start` 做五件事：

1. 挂上 `trail.on_replaced`。
2. 读数据目录里的 `rpa-onboarding.log` 和 `rpa-onboarding.log.*`，按 `run_id` 把行分开。只要 16 位十六进制的编号；不是 JSON 的行跳过。读文件放在线程里（3.1 MB 实测 108 毫秒）。
3. 清理：表里 `uploaded`、`abandoned` 而编号不在文件里的行删掉。
4. 补传：`log_upload.single_instance` 是真的时候，文件里有、表里没有的编号，用文件里的行打包（`recovered=True`）存进表，按第一行的时间从早到晚。
5. 启动后台发送。

`single_instance` 默认是假的。`desktop.py` 的 `run_desktop` 在拿到锁之后、`from camoufox_pm.main import app` 之前把它设成真的。别的启动方式可能同时有两个进程，会把另一个进程正在上号的那一次当成断掉的，所以不补。

`start` 里任何一步出错只写应用日志，不能挡住应用启动。

补传能补到什么程度：

- 应用隔多久再开都能补：日志文件只在写日志时才换，应用没开的时候文件不动。
- 旧版本留下的 8 位编号不传。
- 断电时最后一两行可能没落到磁盘上，补传的那一份就少这几行。

## 十、退出时

`main.py` 的收尾里，在 `onboarding_watch.shutdown()` 和 `queue.shutdown()` **之后**：

```python
await log_upload.stop()
```

- 取消还在等 5 秒的定时器。
- 把还没被取走的每一次当场打包存表（`ended_by` 没有的写 `app_closed`）。
- 取消后台任务，不等正在发的请求。那一份留在表里，下次启动再发；平台其实已经收下的话会得到 409，按已传处理。
- 不发送：退出不等网络。

## 十一、不能拖慢上号

本机实测：每写一行多留一份不到 0.1 微秒；打包最大的一次 0.7 毫秒；存表 0.6 毫秒。现在队列里上一行结束到下一行开始是 1 毫秒（113 对相邻的行，最大 10 毫秒）。

三条必须守住，各有测试：

1. **等 5 秒不在队列里。** `finish` 只登记一个定时器就返回，`_work` 不 `await` 它。
2. **发送不让上号等。** 发送在自己的任务里，用自己的连接；平台不回答时最长 15 秒，只卡住这一份。
3. **退出时只打包存表，不发送。**

## 十二、模块的样子

`core/rpa_onboarding/log_upload.py`（新）对外只有这些：

```python
SETTLE_SECONDS = 5.0
single_instance = False

def finish(profile_id: str, ended_by: str | None = None, *, now: bool = False) -> None: ...
def pack(lines, *, dropped=0, ended_by=None, recovered=False): ...
async def start(manager, folder) -> None: ...
async def stop() -> None: ...
def reset() -> None: ...   # 给测试：清掉定时器、任务和暂停
```

`finish` 不抛异常：上号的路上调它，它出错只写应用日志。

## 十三、要动的文件

| 文件 | 改动 |
| --- | --- |
| `src/camoufox_pm/core/rpa_onboarding/trail.py` | 16 位编号；留行；`on_replaced`；`run_of`、`open_runs`；`_SECRETS` 加三个名字 |
| `src/camoufox_pm/core/rpa_onboarding/log_upload.py`（新） | 结束、打包、待上传表的读写、后台发送、启动时清理和补传、退出时收尾 |
| `src/camoufox_pm/core/rpa_onboarding/store.py` | `initialize_tables` 里加表和索引 |
| `src/camoufox_pm/core/rpa_onboarding/platform.py` | `put_client_log` |
| `src/camoufox_pm/core/onboarding_queue.py` | `_work`：写完 `row_finished` 后调 `finish` |
| `src/camoufox_pm/core/rpa_onboarding/watch.py` | `_drop`：写完 `watch`/`stopped` 后，这一次不是 `auto` 就调 `finish` |
| `src/camoufox_pm/api/routes/rpa_onboarding.py` | `open_row`、`retry_row`：出口处没有监听就调 `finish` |
| `src/camoufox_pm/main.py` | `lifespan` 里 `start` 和 `stop` 各一行 |
| `src/camoufox_pm/desktop.py` | 设 `single_instance` |
| `tests/support/rpa.py` | 替身平台加上传接口（十四） |
| `tests/unit/test_rpa_log_upload.py`（新） | 打包、表、发送、补传 |
| `tests/unit/test_rpa_trail.py`、`test_onboarding_queue.py`、`test_queue_run_row.py`、`test_rpa_watch.py`、`tests/integration/test_api_rpa_onboarding.py` | 各自加用例；清理 `trail._runs` 的夹具同时调 `log_upload.reset()` |
| `docs/superpowers/specs/2026-11-29-rpa-platform-onboarding-design.md` | 新增 11.17，记下这次的做法 |
| `CHANGELOG.md` | `[Unreleased]` 下加一条 |

不动：`web/`、页面、旧的「自动上号」（`core/auto_onboarding/`、`core/onboarding.py`）、1dayapi。不加依赖。

## 十四、测试

替身平台（`tests/support/rpa.py`）现在只认 `GET` 和 `POST`，别的方法返回 405。加上：

- `PUT /api/client-logs/{编号}`：收下的请求体按编号记在 `client_logs` 里，返回 201；同一个编号再来返回 409 `CLIENT_LOG_EXISTS`。
- 没带 `Content-Length` 时返回 413。
- 一个可以设置的回答，用来演 404、401、422、503 和一直不回答。
- 默认不带这个接口的一种状态，用来演还没升级的平台（404）。

要覆盖的：

**收集（`trail`）**

- 编号是 16 位十六进制。
- 留下来的行和文件里的行一字不差。
- 第 4501 行起挤掉中间的，`dropped` 的数对。
- 同一个账号再 `begin`，回调带着上一次被调一次；上一次已经被取走时不调。
- 回调抛异常时 `begin` 照常返回新的编号。

**什么时候结束**

- 自动：一行结束后传上去一份，结果和原因与 `row_finished` 一致；监听停止不会让它提前打包。
- 手动：浏览器关了之后传上去一份；`browser_closed` 那一行在里面（它比监听停止晚约 0.5 秒）。
- 手动按下被拒绝（没存 Authentik 密码、没有可重试的系统、浏览器开不了）：传上去一份，结果 `stopped`，原因是拒绝的原因。
- 被拒绝时旧的监听还在：不结束。
- 同一个账号又按一次：上一次当场存进表，两份编号不同。
- `finish` 调两次只有一份。

**打包**

- `systems`：成功的（`settle`/`result`）、失败的（`record`/`written`）、只取了单号的、选了没开始的，各自的单号和结果都对；重试后成功的以后面的为准。
- `result`、`reason` 的每一种情形（6.3 的表逐行）。
- 超长的原因被截到 500 个字符。
- 超过 900 000 字节时删中间的行，插了说明的那一行，结果仍在上限以内。
- 请求体里没有平台会去掉的那十个字段名。

**表和发送**

- 2xx、409 `CLIENT_LOG_EXISTS` 之后是 `uploaded`，内容是空的。
- 连不上、503 时留着，间隔是 1、5、15 分钟，之后 1 小时。
- 404 时全部暂停，一小时内不再发任何一份，次数不变。
- 401 时全部暂停；`read_at` 变了之后接着发；`store.refused()` 没有被调，`saved().refused_at` 没变。
- `refused_at` 有值、没有保存连接时一份都不发。
- 413、422 之后是 `abandoned`。
- 满 7 天的被放弃。
- 密钥只在请求头里，请求带 `Content-Length`。
- 应用日志里没有邮箱和内容。

**启动和退出**

- 补传：文件里有、表里没有的 16 位编号被打包，末尾有 `recovered` 那一行，没结果的是 `stopped`/`interrupted`；已在表里的、8 位编号的不传；一次跨了两个文件的行数对；坏的行被跳过。
- `single_instance` 是假的时候不补，但清理照做。
- 再启动一次不会重复传。
- 清理：编号不在文件里的 `uploaded` 行被删，还在文件里的留着，`pending` 的不删。
- `start` 里读文件出错时应用照常启动。
- 退出：还在等 5 秒的、还没结束的都存进了表；没有发出任何请求。

**不拖慢上号**

- 替身平台的上传一直不回答时：队列里下一行照常马上开始，这一行的结果照常写下。
- `SETTLE_SECONDS` 是 5 的时候，`_work` 写完 `row_finished` 到开始下一行不等这 5 秒。
- 上传失败、表写不了时，上号的结果、操作记录、「已上号」都不变。

## 十五、验收

**检查命令**（在仓库根；开发工具要先用 `uv run --extra dev python -c "import pytest"` 装上）：

```bash
.venv/bin/python -m ruff check src tests
```

```bash
.venv/bin/python -m pytest tests/unit/test_rpa_log_upload.py tests/unit/test_rpa_trail.py tests/unit/test_onboarding_queue.py tests/unit/test_queue_run_row.py -q --no-network
```

```bash
.venv/bin/python -m pytest tests/unit tests/integration -q --no-network
```

最后一条要跑 12 分钟左右，放到后台跑。不要跑 `pytest tests`：它会把 `tests/browser/` 也带上，那是真的开浏览器。

已知和这次无关的失败：`tests/unit/test_system_proxy.py` 里和本机系统代理有关的几条。

**和真实平台联调**（平台一侧发布之后）：

1. 用装好的应用真的上一次号，等 5 秒以上。
2. 在执行台的「客户端日志」页看到这一份；行数、账号、单号、结果和本机 `rpa-onboarding.log` 里这一次的一致。
3. 上号中途强制结束应用，再打开：这一次被补传，结果是「没办完」。
4. 把平台地址改成连不上的，上一次号：上号照常完成；改回来后这一份自己传上去。

## 十六、发布

1. 平台先发。
2. 客户端后发，需要一个新的版本号（现在最新的是 0.8.3），到时候问需求方。
3. 新客户端连到还没升级的平台：得到 404，日志留在待上传表里，每小时试一次，平台升级后自己传上去，最多留 7 天。
4. 升级客户端不用迁移数据：新表是 `CREATE TABLE IF NOT EXISTS`。旧版本留在日志文件里的次不会被补传。

## 十七、没有验证过的

- 发给平台要多久：平台的接口还没有，没法测。
- 平台不回答时会不会影响上号发给平台的别的请求：每个请求用自己的连接，按代码不会，没有实测。
- Windows 上的行为：数字都是在这台 Mac 上量的。日志文件在 Windows 上正被写着时能不能同时读，没有试过；补传是在写第一行之前读的，按理不冲突。
- 手动上号（点「上号」）在本机两天的日志里一次都没有（128 次自动、2 次重试），所以手动的那几条是照代码写的，没有真实的日志对过。

## 十八、这一期不做的

- 页面上的任何改动。
- 每次上传记审计日志。
- 上传这个请求本身写进上号日志。
- 旧版本（8 位编号）的次补传。
- 不是桌面应用时的补传。
- 手动上号浏览器一直开着时，隔一段时间先传一部分。
