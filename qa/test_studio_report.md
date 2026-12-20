# 商品问答管理器 + 测试样例 + 模拟会话（v2.1.0）验证记录

日期：2026-12-20

## 交付内容

1. **商品问答管理器**（问答页第 4 个标签「商品问答管理 · 模拟会话」）
   - 商品表和问答表都支持逐项勾选「加载」；
   - 每项显示「真实 / 测试」标签，可按标签、加载状态、商品过滤；
   - 支持批量加载/取消、标为真实/标为测试；
   - 问答计数显示各商品「已加载且已通过 / 总数」；
   - 原有完整编辑仍在「商品」页 /「分类语料库」标签。

2. **内置测试样例**（`knowledge/sample_data.py`）
   - 4 个测试商品：汉源红花椒 250g、青花椒 200g、全麦吐司 400g、空气炸锅 4.5L；
   - 17 条对应测试问答（覆盖保存、产地、规格、麻度/风味、配料、保质期、过敏原、功率、材质、保修等）；
   - 4 组示例会话（含正常问答 + 跨商品提问 + 退款/过敏原等边界消息）；
   - 统一 `data_origin=test`、`loaded=1`、`status=approved`，source=`builtin:test_sample`；
   - 幂等安装/重置，不会覆盖同名真实商品；
   - 示例聊天写出 `<数据目录>/test_samples/test_chats.jsonl`；
   - 已安装到当前 `db/pddbot.db` 与 `dist/db/pddbot.db`（各 4 商品、17 问答）。

3. **真实/测试隔离**
   - 真实客户链路（bot 旧路径、workflow v2、LLM runner、arbiter、fastlane）检索固定 `origin=real, loaded_only=True`；
   - 真实来源看不到测试商品/测试问答；测试来源看不到真实数据（除非该数据被显式标为 test）；
   - 模拟会话可显式选「测试数据 / 真实数据」；选了不属于当前来源的商品会被拒绝，不回退到其它商品。

4. **商品不串边界**
   - 绑定商品（模拟会话选定 / 订单 goods_id）优先于文本识别；
   - 文本明显提到其它商品时 `cross_product=True`：不返回任何商品/全店问答，动作 `handoff`，提示确认商品或转人工；
   - 商品级文本候选不再使用共享类别词（避免同类别两个商品被“花椒”误判为歧义）；
   - 同商品但意图不匹配的低证据条目，模拟会话不会拿来作答（没有该意图的已加载问答时返回未匹配）；
   - 未加载/未审核商品被绑定时直接拒绝，不降级到其它商品。

5. **模拟会话**
   - 不做真实发送、不调用 LLM、不写 `chat_message` / `action_log`；
   - 展示：识别来源/置信度/候选、跨商品边界、policy、arbiter、fastlane、RAG 条目与来源、拟回复；
   - 支持「填入下一条买家消息」「回放整段示例会话」；
   - 当前回复使用确定性离线逻辑（arbiter 强制 `use_llm=False`），用于规则与流程验证。

6. **兼容性**
   - `product_profile` / `corpus_entry` 新增 `data_origin`、`loaded`；旧库自动 ALTER 迁移，默认 `real`/`1`；
   - 语料包 JSON/JSONL/CSV 导出与导入保留两个字段；
   - 原有 API 均保持兼容（新增参数默认值不改变旧调用）。

## 测试结果

| 项目 | 结果 |
|---|---|
| `python -m unittest discover -s tests\knowledge -t .` | 103/103 OK |
| `python -m unittest discover -s tests\workflow -t .` | 50/50 OK |
| `tests\ui\test_knowledge_page.py`（offscreen） | 137/137 PASS |
| `python -m unittest tests.ui.test_test_studio` | 2/2 OK |
| `tests\ui\test_theme.py`（native） | 43/43 PASS；对比度 265/265 |
| `tests\runtime\test_targets.py` | 13/13 PASS |
| `python -m unittest tests.runtime.test_hidden_subprocess` | 4/4 OK |

新增知识库测试（7 项）覆盖：样例安装幂等与测试标签、真实/测试隔离、加载开关、绑定商品跨品拒绝、
同商品不跨商品 RAG、同商品不同意图不乱答、模拟不写库、语料包往返保留标签/加载状态。
新增 UI 测试覆盖：安装样例后表格/筛选/计数、模拟正常问答、跨商品提示、示例会话回放、模拟不写库。

## EXE

- `dist\pddbot.exe`：`101,311,395` bytes，sha256 `4a681e80b5ade31ce13970694bba0bb7485e17c19e0539d72f3a727750c9c7fb`
- 构建时间：2026-12-20 12:41:16，PyInstaller 6.22.3 / Python 3.11.18，onefile + windowed
- PyInstaller 归档内确认存在：`gui.pages.test_studio`、`knowledge.sample_data`、`knowledge.simulator`
- 启动验证：主窗口正常出现，控制台/任务列表弹窗 0；应用随后保持运行

## 已知限制

- 模拟会话为确定性离线模式，不调用真实 DeepSeek；真实 LLM 输出质量/边界仍以实际配置 Key 后测试为准。
- 只有「真实 + 已加载 + 已通过」的商品/问答进入真实客户链路；测试样例在真实链路不可见（这是有意隔离）。
- 商品级候选与换品检测使用商品自身标题/别名/关键词；如果真实平台商品命名高度重叠，系统会倾向歧义/澄清而不是猜测。
- 当前示例的测试问答为人工编写的流程夹具，不代表真实店铺商品；正式使用请导入平台真实商品与已审核问答并在管理器中切换标签/加载状态。
