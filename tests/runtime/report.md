# task-8 报告：双端运行时与接口适配（网页版 + PddWorkbench 客户端）

## 0. 结论摘要

| 项 | 状态 | 证据 |
|---|---|---|
| 统一 target 抽象（web / client_cdp / client_import / auto） | 完成 | `runtime/targets.py` |
| 只读能力探测 `probe_targets()`（不崩溃、不杀进程、不改工作台） | 完成，实测 | `scripts/probe_targets.py` 输出、`evidence/runtime_test_evidence.json` |
| 统一端点注册表 + URL/CDP 端点校验 | 完成 | `runtime/endpoints.py` |
| 新增 target/API 设置项（旧默认保持 web 行为） | 完成 | `core/settings.py` |
| `connect_over_cdp` 附着机制实测（系统 Chrome 159 + 专用临时 profile） | **通过**（真实系统 Chrome、临时 profile、本地 mms 域名 stub 页） | `evidence/runtime_test_evidence.json → real_chrome_cdp_attach` |
| PddWorkbench 当前实例支持 CDP 调试端口 | **当前不支持 / 未开启**（只读核验：无端口监听、无 DevToolsActivePort、可见命令行无 `--remote-debugging-port`；客户端不改造就不声称可直连） | `evidence/workbench_cdp_facts.txt` |
| 自动化自测 `tests/runtime/test_targets.py` | **13/13 通过** | `test_run.log` |
| 旧回归 `llm._smoke_test` | **通过** | `smoke_regression.log` |

关键限制（如实）：

- **真实 PddWorkbench 客户端当前没有可用的 CDP 端口**，因此 `probe_targets()` 对真实客户端返回
  `cdp_reachable=False, cdp_target_found=False, supported_modes=["client_import"]`；
  在客户端未改造/未开启调试端口前，`client_cdp` 只能对「已开启调试端口的 Chromium」在机制上工作
  （已用系统 Chrome 实测），**不能宣称已能直接控制 PddWorkbench**。
- 已核验可行的链路：`client_import`（仅导入聊天/知识归档、不可发送）现在即可用；
  `web`（Playwright 启动浏览器打开 mms 聊天页）保持旧行为。
- 本次没有、也没有尝试修改/启动/关闭/注入真实 PddWorkbench 或其用户数据；测试只读探测。
- `tests/runtime` 中真实 Chrome 测试只使用自己启动的临时 profile 与进程，结束时只杀自己启动的 PID
  （证据：测试后 `PddWorkbench PID 2680` 仍在运行、`pddwebworkbench` 6 个进程不变、
  `pddbot_cdp_profile` 残留 Chrome 进程 0 个）。

---

## 1. 环境

- 项目：`C:\Users\myy24\Downloads\pddbot`（Windows，Python 3.11.18 `.venv\Scripts\python.exe`）
- Playwright：`.venv\Lib\site-packages\playwright`（Chromium 130 已安装）
- 系统 Chrome：`C:\Program Files\Google\Chrome\Application\chrome.exe`，版本 `159.0.8154.108`
- PddWorkbench：`C:\Program Files (x86)\pinduoduo\PddWorkbench.exe`，版本目录
  `C:\Program Files (x86)\pinduoduo\3.7.7.10`，探针实测 `installed=True, running=True`
- CEF 用户数据目录：`C:\Users\Public\Documents\PDD\PddBrowser104\User Data`
- 测试全程使用临时数据目录（`PDDBOT_DATA_DIR=<temp>`）与临时 Chrome profile，未写真实
  `db\pddbot.db`、未改 `.env`、未碰 `storage_state.json`/`logs`。

## 2. 改动文件

| 文件 | 说明 |
|---|---|
| `runtime/endpoints.py`（新建） | 统一端点注册表；`validate_http_url` / `normalize_cdp_endpoint`；`target_page_kind` / `is_target_page_url`（仅 `mms.pinduoduo.com` 的 chat-merchant / xiaoerweb）；`sanitize_url`；超时/UA 常量 |
| `runtime/workbench_bridge.py`（新建） | PddWorkbench 只读探测：安装路径/版本目录/进程/`DevToolsActivePort` 只读端口；不写工作台目录、不读 WBChat 加密库 |
| `runtime/targets.py`（新建） | 双端 target：异常层级、`TargetDecision`/`TargetHandle`、`probe_client_cdp`、`probe_targets`、`decide_target_mode`、`CdpAttachedSession`（`connect_over_cdp`）、`open_browser_session`、`open_target` |
| `runtime/__init__.py` | 仅更新模块 docstring，说明新模块 |
| `core/settings.py` | 新增 `app.target_mode`、`app.workbench_cdp_endpoint`、`app.workbench_path`、`app.workbench_user_data_dir`、`app.workbench_cdp_timeout_ms` 及 getter/校验函数；旧默认与旧 getter 行为不变 |
| `scripts/probe_targets.py`（新建） | 只读探测 CLI（文本 / `--json` / `--registry`） |
| `tests/runtime/test_targets.py`（新建） | 13 项自测（含真实系统 Chrome CDP 附着） |
| `tests/runtime/report.md`（本文件） | 报告 |
| `tests/runtime/evidence/*` | 测试证据 JSON / 只读事实 / 运行日志 |

未改动：`gui/**`、`knowledge/**`、`core/store.py`、`core/stage.py`、`llm/**`、`bot.py`、
`core/config.py`、`pddbot_entry.py`、`pddbot.spec`、`packaging/**`、`dist/**`、`.env`、真实 DB/登录态/日志。
未创建 git commit。

---

## 3. 接口文档（给 task-9 工作流 / task-10 GUI）

### 3.1 `core/settings.py` 新增设置项

| key | 默认 | 说明 |
|---|---|---|
| `app.target_mode` | `"web"` | 允许 `auto` / `web` / `client_cdp` / `client_import`；**默认 web 保持旧行为** |
| `app.workbench_cdp_endpoint` | `"http://127.0.0.1:9222"` | 接受 `host:port` 或 `http://host:port`，必须显式端口；规范化存储为 `http://host:port` |
| `app.workbench_path` | `""` | 可空；空=自动探测；非空则只认该路径（不存在时 `installed=False, install_source="configured_missing"`） |
| `app.workbench_user_data_dir` | `""` | 可空；空=默认 CEF 用户数据目录；仅用于只读检测 `DevToolsActivePort` |
| `app.workbench_cdp_timeout_ms` | `"10000"` | `connect_over_cdp` 超时毫秒，读取时夹紧到 1000..120000 |

新增 getter / 校验（均可直接给 GUI 保存前调用）：

```python
settings.TARGET_MODES                       # ("auto","web","client_cdp","client_import")
settings.target_mode() -> str               # 非法值抛 ValueError（信息含允许值）
settings.workbench_cdp_endpoint() -> str    # 规范化 http://host:port；非法抛 ValueError
settings.workbench_path() -> str
settings.workbench_user_data_dir() -> str
settings.workbench_cdp_timeout_ms() -> int  # 1000..120000

settings.validate_app_settings(overrides: dict[str, Any]) -> dict[str, str]
# 可校验 key：app.chat_url、app.login_url、app.redeem_page_url、app.order_list_api、
#            app.target_mode、app.workbench_cdp_endpoint、app.workbench_path、
#            app.workbench_user_data_dir、app.workbench_cdp_timeout_ms
# 空 URL 合法（= 用内置默认）；非法抛 ValueError（含字段名与原因）；返回规范化后可写入值
```

`all()` 现在会包含上述新 key；旧 key（`app.chat_url` 等）默认值不变；`chat_url()/login_url()/
redeem_page_url()/order_list_api_url()/storage_state_path()` 行为不变。

### 3.2 `runtime/endpoints.py`

```python
EndpointConfigError(ValueError)
validate_http_url(url, *, field="URL") -> str          # http/https，拒绝空白/控制字符/用户信息/非法端口
normalize_cdp_endpoint(value, *, field="CDP endpoint") -> str
target_page_kind(url) -> "chat-merchant" | "xiaoerweb" | None
is_target_page_url(url) -> bool
sanitize_url(url, *, max_len=300) -> str               # 去掉 userinfo/query/fragment

all_endpoints() -> list[EndpointSpec]
get_endpoint(key) -> EndpointSpec
endpoint_url(key) / endpoint_path(key) -> str
endpoints_by_surface("web"|"client"|"both") -> list[EndpointSpec]
registry_summary() -> dict   # 供 GUI 只读展示；含 static_clue 声明（未在线验证）

DEFAULT_HTTP_TIMEOUT / NAV_TIMEOUT_MS / DEFAULT_USER_AGENT / API_TIMEOUTS
```

登记的端点 key：`login_page`、`chat_page`、`xiaoerweb_page`、`redeem_page`、`chat_list_api`、
`sync_message_api`、`order_list_api`，以及 3 个标记为 `source="static_clue"` 的线索
（`quick_reply_list_api`、`mall_hot_qa_api`、`goods_all_list_api`）。

> 目标页匹配规则：`host` 精确等于 `mms.pinduoduo.com`，且 `path + fragment` 含
> `chat-merchant` 或 `xiaoerweb`；**不看 query**（因此 `/login?redirectUrl=...chat-merchant`
> 不会被误判为目标页）。

### 3.3 `runtime/targets.py`

异常层级：

```
TargetError(RuntimeError)
├─ TargetConfigError(TargetError, ValueError)
│  └─ CdpEndpointInvalidError
└─ TargetUnavailable(TargetError)
   ├─ CdpUnreachableError
   └─ CdpTargetNotFoundError
```

工厂与探测：

```python
probe_client_cdp(endpoint: str, *, timeout: float = 1.0) -> dict
# -> {cdp_endpoint, reachable, error, version:{Browser,Protocol-Version},
#     pages_count, matched_count, target_found, target_kind, target_url,
#     matching_targets:[{kind,url}], endpoint_raw}；绝不抛异常；不返回 ws 调试地址/token

probe_targets(*, timeout=1.0, requested_mode=None, client_endpoint=None,
              exe_path=None, user_data_dir=None, process_check=True) -> dict
# -> {
#   checked_at, requested_mode, resolved_mode, decision:{...}, current_capabilities,
#   web:{installed, running, channel, browser_executable, chat_url, available, capabilities, fallback_hint},
#   client:{
#     installed, install_path, version_dir, running, user_data_dir, user_data_exists,
#     devtools_active_port,
#     cdp_endpoint_configured, cdp_endpoint, cdp_endpoint_raw,
#     cdp_reachable, cdp_target_found, cdp_target_kind, cdp_target_url,
#     cdp_matching_targets, cdp_pages_count, cdp_error, cdp_version,
#     capabilities:{can_observe_chat, can_send, can_import, needs_cdp},
#     import_capabilities:{can_observe_chat:False, can_send:False, can_import:True},
#     supported_modes:["client_import"(+"client_cdp" 仅当命中)], fallback_hint, notes, read_only
#   },
#   capabilities:{web, client_cdp, client_import},
#   fallback_hint, read_only
# }
# 任何异常都转为字段，不向外抛；requested_mode 非法时 decision.ok=False + 可读原因

decide_target_mode(requested_mode=None, *, probe=None) -> TargetDecision
# TargetDecision{requested_mode, resolved_mode, fallback_used, reason, trace:list[str]}

async def open_browser_session(**kwargs) -> BrowserSession
# 仅网页版；kwargs 与 BrowserSession(...) 一致；返回已 start 的会话；失败清理后原样抛异常

async def open_target(mode=None, *, headless=False, force_relogin=False,
                      on_login_required=None, on_login_completed=None,
                      require_send=False, probe: dict|None=None,
                      probe_timeout: float = 1.0, cdp_timeout_ms: int|None=None) -> TargetHandle
# TargetHandle{mode, requested_mode, session, capabilities, decision}
#   .page / .context / .browser / .require_send() / .to_dict()
#   async with handle: 自动 stop
```

模式决策（`decision.trace` 记录全过程）：

| 请求模式 | 条件 | 结果 |
|---|---|---|
| `web` | — | `resolved=web`，`fallback_used=False`；不探测客户端 |
| `client_import` | — | `resolved=client_import`，`session=None`，`can_send=False`，`can_import=True`；`require_send=True` 时抛 `TargetUnavailable` |
| `client_cdp` | 端点不可达 | 抛 `CdpUnreachableError`（**不回退 web**） |
| `client_cdp` | 可达但无 mms 聊天/xiaoer 页 | 抛 `CdpTargetNotFoundError`（**不误连其它页面、不回退 web**） |
| `client_cdp` | 可达且命中目标页 | `resolved=client_cdp`，`CdpAttachedSession` 已附着 |
| `auto` | 可达且命中目标页 | `resolved=client_cdp`，`fallback_used=False` |
| `auto` | 不可达 / 可达但无目标页 | `resolved=web`，`fallback_used=True`，`reason`/`trace` 写明原因 |

`CdpAttachedSession`（client_cdp 会话）：

- 属性：`page` / `context` / `browser` / `endpoint` / `matched_kind` / `is_client_cdp=True`；
- 不导航、不刷新、不写 `storage_state.json`（`save_storage_state()` 返回 False）；
- `stop()` 只断开 CDP 连接（Playwright 对 `connect_over_cdp` 的 `browser.close()` 只关闭
  WebSocket 传输，不发送关闭浏览器指令、不调用 `context.close()`）——**已实测断开后临时
  Chrome 仍存活且 CDP 仍可达**。

给 task-9 的接入示例：

```python
from runtime.targets import open_target, TargetUnavailable

handle = await open_target()  # 按 settings.target_mode()（默认 web=旧行为）
if handle.mode == "client_import":
    ...  # 仅导入；不要发送
page = handle.page           # client_import 时为 None
try:
    ...                      # 复用现有 tools.chat_fetch / messaging 等
finally:
    await handle.stop()
# 或：async with await open_target("auto") as h: ...
```

`bot.py` 本次**未改**（按任务约束交由 task-9 接线）。现有 `BrowserSession` 未改，
`runtime.targets.BrowserSession` 即 `runtime.browser.BrowserSession`。

### 3.4 `runtime/workbench_bridge.py`

```python
read_devtools_active_port(user_data_dir=None) -> int | None   # 只读首行端口
detect_workbench(*, exe_path=None, user_data_dir=None, process_check=True) -> dict
# {installed, install_source, install_path, version_dir, running, user_data_dir,
#  user_data_exists, devtools_active_port, devtools_active_port_file, notes, read_only}
WORKBENCH_CDP_NOTE   # 统一限制说明，供 GUI/报告复用
```

### 3.5 CLI

```powershell
.venv\Scripts\python.exe scripts\probe_targets.py            # 摘要
.venv\Scripts\python.exe scripts\probe_targets.py --json     # 完整 JSON
.venv\Scripts\python.exe scripts\probe_targets.py --registry # 端点注册表
.venv\Scripts\python.exe scripts\probe_targets.py --mode auto --endpoint 127.0.0.1:1 --timeout 0.3
```

---

## 4. 实际运行命令与结果

### 4.1 自测（13/13）

```powershell
cd C:\Users\myy24\Downloads\pddbot
.venv\Scripts\python.exe -m tests.runtime.test_targets > tests\runtime\test_run.log 2> tests\runtime\test_run.stderr.log
# exit=0
```

`test_run.log` 摘要：

```
[PASS] endpoints_registry (0.00s)
[PASS] target_page_matching (0.00s)
[PASS] url_and_cdp_validation (0.00s)
[PASS] settings_defaults_preserve_old (0.25s)
[PASS] settings_target_roundtrip_and_validation (0.09s)
[PASS] workbench_readonly_detection (0.21s)
[PASS] probe_targets_readonly (1.78s)
[PASS] decide_target_mode (0.00s)
[PASS] open_target_client_import (0.00s)
[PASS] open_target_client_cdp_unreachable_no_web_fallback (0.50s)
[PASS] open_target_auto_fallback_and_web_factory_mock (0.52s)
[PASS] browser_session_compat (0.00s)
[PASS] real_chrome_cdp_attach (5.58s)

结果: 13/13 通过, 0 跳过, 0 失败
```

覆盖内容：

1. 端点注册表必需 key/path、static_clue 标记、`registry_summary` 可序列化；
2. mms 聊天/xiaoer 目标页匹配（含伪造 host、login 跳转 query、其它路径全部拒绝）、`sanitize_url` 去 token；
3. `validate_http_url` / `normalize_cdp_endpoint` 正反用例与字段名错误信息；
4. settings 旧默认/旧 getter 不变 + 新 key 默认（`target_mode=web`）+ 往返读写 + 非法值校验；
5. `detect_workbench` / `read_devtools_active_port` 只读行为（含临时目录构造 DevToolsActivePort 正反例）；
6. `probe_targets` 真实机器不崩溃 + 非法端点 + 不可达端口 + 非法模式；
7. `decide_target_mode` 全部分支与 trace；
8. `open_target("client_import")` 能力（不可发送、require_send 拒绝）；
9. 显式 `client_cdp` 不可达 → `CdpUnreachableError` 且 **未调用** web 工厂（不静默回退）；
10. `auto` 不可达 → 回退 web（mock 工厂验证调用与 headless 参数传递）；
11. `BrowserSession` 导入/构造/签名兼容；
12. 真实系统 Chrome CDP 附着（见 §5）。

### 4.2 旧 smoke 回归

```powershell
.venv\Scripts\python.exe -m llm._smoke_test > tests\runtime\smoke_regression.log 2>&1
# exit=0；尾部：所有 smoke test 通过 ✓
```

### 4.3 只读探测 CLI（真实机器）

```powershell
.venv\Scripts\python.exe scripts\probe_targets.py
```

输出（节选，完整见 `tests/runtime/probe_targets_output.txt`）：

```
请求模式: web
[web] installed=True channel=chrome chrome=C:\Program Files\Google\Chrome\Application\chrome.exe chat_url=https://mms.pinduoduo.com/chat-merchant/index.html
[client] installed=True running=True install_path=C:\Program Files (x86)\pinduoduo\PddWorkbench.exe
[client] cdp_endpoint=http://127.0.0.1:9222 configured=True reachable=False target_found=False target_kind=None
[client] devtools_active_port=None cdp_error=CDP 端点不可达: http://127.0.0.1:9222 (URLError: <urlopen error timed out>)
[client] capabilities={"can_observe_chat": false, "can_send": false, "can_import": true, "needs_cdp": true}
[client] import_capabilities={"can_observe_chat": false, "can_send": false, "can_import": true, "needs_cdp": false}
[decision] ok=True resolved=web fallback_used=False reason=显式 web 模式：不探测/不附着客户端 CDP
```

`--mode auto --endpoint 127.0.0.1:1 --timeout 0.3` 实测：`resolved_mode=web`、
`fallback_used=True`、`reason="auto：客户端 CDP 不可达（CDP 端点不可达: http://127.0.0.1:1 ...），回退 web"`。

---

## 5. 真实系统 Chrome CDP 附着实测证据

证据文件：`tests/runtime/evidence/runtime_test_evidence.json → real_chrome_cdp_attach`
（`result: "ok"`，本轮耗时 4.31s）：

| 步骤 | 实际观测 |
|---|---|
| 启动 | 系统 Chrome `159.0.8154.108`（`C:\Program Files\Google\Chrome\Application\chrome.exe`），`--headless=new --remote-debugging-port=0 --user-data-dir=<临时 profile> --host-resolver-rules=MAP mms.pinduoduo.com 127.0.0.1 --no-proxy-server about:blank`，测试自启 PID 2064 |
| 端口发现 | Chrome 自己写 `DevToolsActivePort`，只读解析 CDP 端口 63657（`endpoint=http://127.0.0.1:63657`） |
| 空 profile 探测 | `/json/version` 可达（Browser=Chrome/159.0.8154.108, Protocol-Version=1.3）；`/json/list` 仅 1 个 about:blank 页；`target_found=False` |
| 负向：无目标页 | `CdpAttachedSession.start()` 抛 `CdpTargetNotFoundError`；断言临时 Chrome 仍存活（失败清理不关浏览器） |
| 打开目标页 | 本地线程 HTTP stub 服务（端口 63654），Chrome 访问 `http://mms.pinduoduo.com:63654/web/view/xiaoerweb/index.html` 得到 200（不走公网、不涉及真实登录态） |
| 正向探测 | `probe_client_cdp`：`target_found=True, target_kind="xiaoerweb", pages_count=2, matched_count=1, target_url=http://mms.pinduoduo.com:63654/web/view/xiaoerweb/index.html` |
| 正式附着 | `open_target("client_cdp")` 返回 `mode=client_cdp`、`CdpAttachedSession`、`can_send=True`、`can_observe_chat=True`、`can_import=True`；`page.url` 命中目标页；`page.evaluate("40+2") == 42`；`open_target("auto")` 解析为 `client_cdp` 且 `fallback_used=False` |
| 断开 | `handle.stop()` 后：`chrome_alive=True`、`cdp_reachable_after=True`、`target_found_after=True`（只断开连接，不关闭被附着浏览器、不关页面） |
| 自清理 | `taskkill /PID <本测试启动的 chrome pid> /T /F`；临时 profile 删除；测试后只读核对：`pddbot_cdp_profile` 残留 Chrome 进程 0 个；`PddWorkbench PID 2680` 仍在运行、`pddwebworkbench` 6 个进程不变 |

> 说明：这是对 `connect_over_cdp` 机制与「目标页筛选 / 不误连 / 断开不杀客户端」行为的真实验证；
> 由于离线且不触碰真实登录态，目标页使用同域名 `mms.pinduoduo.com` 的本地 stub 页面，
> **未验证真实 mms 聊天页在 CDP 附着后的 DOM 操作/发送**（那需要已开启调试端口且已登录的真实客户端或浏览器）。

---

## 6. PddWorkbench 客户端真实 CDP 结论与限制

只读证据 `tests/runtime/evidence/workbench_cdp_facts.txt`：

- 进程：`PddWorkbench.exe`（PID 2680，窗口标题「拼多多工作台」）+ 6 个 `pddwebworkbench.exe`；
- 可见的命令行（4 个 pddwebworkbench 子进程：GPU / Storage / 2×Renderer）均**无**
  `--remote-debugging-port`，使用默认 `--user-data-dir="C:\Users\Public\Documents\PDD\PddBrowser104\User Data"`；
  主进程与另外 2 个 pddwebworkbench 命令行不可读（权限），不能仅凭命令行排除；
- `C:\Users\Public\Documents\PDD\PddBrowser104\User Data\DevToolsActivePort` **不存在**；
- `Get-NetTCPConnection -State Listen`：9000–9400 无监听；属于 6 个 pddwebworkbench PID 的 TCP 监听端口为 0 个；
- 因此当前运行实例**未开启 CDP 调试端口**；`probe_targets()` 实测
  `cdp_reachable=False, cdp_target_found=False, supported_modes=["client_import"]`。

背景事实（Captain 已勘察，本次未重复对客户端做启动试验，以免干扰运行中的客户端）：
直接运行 `pddwebworkbench.exe --remote-debugging-port=9333 --user-data-dir=<temp> about:blank`
会立即退出，不能作为启动方式；window 的 UIAutomation 只到 `Chrome Legacy Window`。
因此 **在客户端未改造、未得到官方/经验证方式开启调试端口前，`client_cdp` 不适用于真实
PddWorkbench**；请勿声称已能直接控制客户端。

可行路径（按现状）：

1. **网页版 `web`**：现状默认，Playwright 启动浏览器打开 mms 聊天页（已完成迁移入口/端点统一）；
2. **客户端导入 `client_import`**：现在可用；task-4 的归档/导入链路可直接消费客户端导出文件/剪贴板；
3. **`client_cdp`**：机制已用系统 Chrome 实测；待未来客户端升级支持调试端口、或用户明确使用
   开启了调试端口且已登录 mms 的 Chromium 时，将 `app.target_mode=client_cdp` 并配置
   `app.workbench_cdp_endpoint` 即可附着（仅匹配 `mms.pinduoduo.com` 聊天/xiaoer 页面）。

可选调试命令示例（**仅用于本地验证，不代表 PddWorkbench 支持**）：

```powershell
# 系统 Chrome 独立实例（专用临时 profile，不影响日常 Chrome；实测可被 connect_over_cdp 附着）
& "C:\Program Files\Google\Chrome\Application\chrome.exe" `
  --remote-debugging-port=9222 `
  --user-data-dir="$env:TEMP\pddbot-cdp-profile-demo" `
  https://mms.pinduoduo.com/chat-merchant/index.html
# 然后设置 app.target_mode=client_cdp、app.workbench_cdp_endpoint=http://127.0.0.1:9222
# 注意：该 Chrome 需要先登录 mms；仅用于验证，pddbot 不会自动关闭它。
# PddWorkbench 官方启动参数是否支持调试端口：未验证；已知直接运行 pddwebworkbench.exe 带该参数会立即退出。
```

---

## 7. 已知限制 / 未验证项

1. 真实 PddWorkbench 客户端当前无 CDP 端口（见 §6），`client_cdp` 未能在真实工作台上做端到端验证；
   `probe_targets()` 的能力矩阵如实反映为仅 `client_import` 可用。
2. 真实 mms 聊天页的 CDP 附着后发送/DOM 操作未测（需真实登录态 + 已开启调试端口的浏览器/客户端；
   本次为避免干扰用户登录态/工作台未进行）。`open_target` 的 web 分支仍完全复用旧
   `BrowserSession`（本次未在测试中真正打开 mms，只测了构造/签名与 mock 工厂）。
3. `xiaoerweb_page`、`sync_message_api`、快捷回复/热门问答/商品列表端点为
   `source="static_clue"`（本地静态线索），未在线验证鉴权与签名。
4. `runtime/targets.py` 的 `client_cdp` 只连配置的 `app.workbench_cdp_endpoint`，不会自动改探
   `DevToolsActivePort` 端口；若检测到端口不同，仅在 `client.fallback_hint` 给出提示（避免误连）。
5. 未修改 `bot.py`（task-9 负责接线）；本次未新增任何依赖，未改 `requirements*.txt`。
6. 测试用例 `test_open_target_auto_fallback_and_web_factory_mock` 用 mock 工厂验证 auto→web 回退，
   没有在测试中真实启动 Playwright web 会话（会打开浏览器并等待扫码登录）。

## 8. 证据文件清单

- `tests/runtime/test_run.log` / `test_run.stderr.log`：自测输出与日志
- `tests/runtime/smoke_regression.log`：`llm._smoke_test` 回归输出
- `tests/runtime/probe_targets_output.txt`：真实机器只读探测输出
- `tests/runtime/evidence/runtime_test_evidence.json`：结构化证据（checks 13/13、真实机器 probe、真实 Chrome CDP 附着全过程）
- `tests/runtime/evidence/workbench_cdp_facts.txt`：PddWorkbench 只读 CDP 事实核对
