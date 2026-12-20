# 聊天记录固定导出入口 — 实现与验证记录

日期：2026-12-20（Asia/Shanghai）

## 需求

固定一个“导出聊天记录”功能，自动探测可用来源并导出；即使当前 0 条记录也必须有明确反馈，不要求用户先准备聊天记录。

## 实现

- 新增 `knowledge/chat_export.py`：`export_chat_records()` 固定入口；每次调用生成唯一目录：
  - `chat_exports/<YYYYMMDD-HHMMSS>[_n]/messages.jsonl`（0 条时为 0 字节）
  - `report.json`（状态、来源计数、探测结果、空记录原因、导入结果、feedback）
- 自动探测来源：
  1. pddbot `chat_message` 会话库；
  2. WBChat `message.db` 若为明文 SQLite（只读）；
  3. PddWorkbench `message.db-mmbak` / `session.db-mmbak`（DBbackup v2：16 字节头 + zlib + `0x81` + u16le 长度 + SQL 语句帧）；
  4. SQLCipher 加密库只记录为“加密/未读取”，不加载、不解密。
- 有记录时默认调用既有 `import_raw_bytes` → 不可变归档 + 脱敏 + 配对 + 知识库导入；重复内容走已有去重。
- 导出默认根：
  - 生产：`DATA_DIR/chat_exports`（持久数据目录，不写 `_MEI*`）；
  - 隔离测试：优先 `CHAT_EXPORT_DIR`/`KNOWLEDGE_EXPORT_DIR`，或 `KNOWLEDGE_RAW_DIR` 同级的 `chat_exports`。
- 服务层：`knowledge/service.py::export_chat_records` + `KnowledgeService.export_chat_records`。
- GUI：知识库页导入区新增“导出聊天记录”按钮（后台线程），结果反馈显示在导入输出框；成功后刷新统计。
- 测试：`tests/knowledge/test_chat_export.py` 6 个单元测试；`tests/ui/test_knowledge_page.py` 增加 5 个 UI 检查。
- 文档：`packaging/README.md` 顶部新增本次增量构建说明。

## 当前真实数据下的结果

- pddbot `chat_message`：0 条。
- WBChat：1 个 SQLCipher 加密库（未读取/未解密）；明文 `message.db-mmbak` 301 条语句（101 张表 + 200 个索引），**0 条 INSERT**；`session.db-mmbak` 3 张表结构，0 条 INSERT。
- 导出结果：`status=empty`、0 条、空 `messages.jsonl` + `report.json`，feedback 给出上述原因；不报错，不生成假记录。
- 工作台当前界面仍显示“聊天功能未开启”；真实聊天库的 SQLCipher 加密和解锁通道限制未改变。

## 验证结果

| 项目 | 结果 |
|---|---|
| `tests.knowledge.test_chat_export` | 6/6 OK |
| `python -m unittest discover -s tests\knowledge -t .` | 96/96 OK |
| `tests\ui\test_knowledge_page.py`（offscreen） | PASS 137/137 |
| 新测试覆盖 | 空导出包+反馈、pddbot 导出+知识库导入、明文 mmbak 含 INSERT 解析（含加密库跳过）、仅表结构反馈、坏备份不阻塞其他来源、截断帧报错 |
| 新 EXE | `dist\pddbot.exe` 101,259,345 bytes；sha256 `cd639b9bf2393c992080cf7a2f00188b0a6d122c4140c62438dd5cc92da98851`；构建 136.1 s |
| EXE 内模块检查 | PyInstaller archive 中存在 `knowledge.chat_export` |
| EXE 启动 | 重新启动成功（窗口正常响应，日志无 Traceback/ERROR） |
| `tests\packaging\e2e_exe.py` | 67/69；功能项与启动/重启/默认目录/归档持久化均 PASS；2 项失败（A3/E5）只检查 `dist\` 洁癖，原因是 10:28 直接运行旧 `dist\pddbot.exe` 已产生 `dist\db\logs\captures`，非功能失败 |

## 限制

- SQLCipher 加密的 `message.db` 不读取、不解密；本次实现能导出的工作台来源仅限**明文 SQLite 或明文 `-mmbak` 备份中含 INSERT 的消息行**。若后续启用聊天后聊天记录只存在于加密库且备份仍只有表结构，固定入口会如实报告 0 条及原因，不会自动破解。
- mmbak 的 `sender` 角色映射为启发式（buyer/self 字符串、1=user/2=mall_cs/3=system），尚无真实消息样本可对照；后续拿到样本可只改 `_role_from_sender`。
- `messages.jsonl` 仅包含可读文本；空文本/纯系统消息跳过并在报告中计数（不生成假内容）。
- 工作台 `-mmbak` 备份由工作台自身 DBbackup 组件产生，本功能只读已有备份；不主动触发工作台备份。
- 本次未修改 SQLCipher 密钥、CDP、客户端登录态或工作台文件；相关限制见上一条“当前真实数据下的结果”。
