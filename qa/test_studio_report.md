# 整套系统模拟 + 商品问答管理器 + 测试样例（v2.3.0）验证记录

日期：2026-12-20

## 本次交付

1. **模拟会话 = 整套工作流沙箱**
   - 每条模拟消息复制主库到临时 SQLite 沙箱（清空工单/聊天/动作日志/会话状态，并清除敏感设置副本），
     真实调用生产 `knowledge.pipeline.run_pipeline(..., simulation=True, origin=该来源, use_llm=False)`；
   - 完整经过：事件规范化 → 测试模式旁路（仅模拟）→ 来源检索 → 商品识别/跨商品边界 →
     30+ 规则策略 → arbiter 动态边界（离线 fallback）→ 快通道 → RAG/商品知识 → 工具授权 →
     输出校验 → 模拟发送回执 → handoff 工单 → 飞书通知 payload → action_log；
   - 发送/飞书均为注入模拟回调：记录消息/通知正文，**不真实发送、不访问网络、不调用 DeepSeek**；
   - 工单（`handoff_ticket`，open）、飞书标题/正文、发送回执、动作日志都在界面“最近一步明细”展示；
   - 沙箱在单次消息结束后清理，主库的 `chat_message` / `action_log` / `handoff_ticket` 不新增记录；
   - 退款等非 allow 边界同样产出沙箱工单与飞书通知；跨商品边界现在在管线内直接硬转人工并出单。

2. **模拟拼多多真实商品信息，但固定测试标签**
   - 4 个测试商品改为更接近商家后台/商品页的标题与快照字段：
     - 汉源红花椒 250g 特级红花椒 香辛料调味；
     - 青花椒 200g 鲜麻清香 凉拌蘸料专用；
     - 全麦吐司面包 400g 早餐切片 整箱装；
     - 家用空气炸锅 4.5L 大容量 无油多功能；
   - 平台商品ID、店铺、售价/拼单价、库存、销量、SKU 规格、发货、评分存入
     `attributes`，`status=reference`（只做展示，不注入 LLM 事实）；
   - UI 商品管理器新增选中商品详情区展示以上快照信息；
   - 所有样例商品/问答/会话仍为 `data_origin=test`、`source=builtin:test_sample`；
   - **只有登录账号/平台同步来源的商品可为真实**：约定 source 以
     `platform_account:` / `pdd_account:` / `platform_sync:` 开头；
     管理器改标真实会由服务层校验拒绝示例/测试商品及测试问答；账号来源商品可正常标为真实。

3. **商品问答管理器 & 模拟台**
   - 商品/问答逐项加载、按商品/来源/加载状态过滤、批量标记、问答计数；
   - 模拟台可选测试/真实来源、绑定商品、逐条/整段回放示例会话；
   - 严格意图过滤覆盖管线/bot/runner/arbiter：不会拿同商品不同意图的问答硬答；
   - 真实客户链路只加载 `origin=real & loaded=1 & approved`。

   **独立窗口（v2.3.0）**：商品问答管理与模拟会话不再嵌入问答页标签；通过主窗口侧边栏
   「🧪 模拟会话」或问答页右上角按钮打开独立的非模态窗口 `StudioWindow`
   （`gui/pages/studio_window.py`）。关闭仅隐藏，再次打开复用并刷新；问答页恢复
   「分类语料库 / 知识库 / 标准问答（旧）」3 个标签。窗口标题为
   `pddbot — 商品问答管理 · 模拟会话（整套系统沙箱）`。

4. **数据与迁移**
   - `product_profile` / `corpus_entry` 的 `data_origin`、`loaded` 旧库自动迁移；
   - 语料包 JSON/JSONL/CSV 导入导出保留两字段。

## 测试结果

| 项目 | 结果 |
|---|---|
| `python -m unittest discover -s tests\knowledge -t .` | 104/104 OK |
| `python -m unittest discover -s tests\workflow -t .` | 50/50 OK |
| `tests\ui\test_knowledge_page.py`（offscreen） | 140/140 PASS |
| `python -m unittest tests.ui.test_test_studio` | 2/2 OK |
| `tests\ui\test_theme.py`（native） | 43/43 PASS；对比度 265/265 |
| `tests\runtime\test_targets.py` | 13/13 PASS |
| `python -m unittest tests.runtime.test_hidden_subprocess` | 4/4 OK |

新增/加强的测试覆盖：样例安装幂等/真实-测试隔离/加载开关/跨商品不召回/同商品不跨意图/
真实标签来源限制/语料包往返、任务工单+飞书+回执+动作日志由模拟沙箱真实产出且主库不被写入、
UI 商品快照详情/改标真实被拒绝/跨商品工单与飞书展示。

## EXE（v2.3.0）

- `dist\pddbot.exe`：`101,326,614` bytes（96.63 MB）
- sha256：`77c261d758da29179653a8f24bdf226c07233f5bd196ee762bdfc2f652fbd827`
- 构建时间：2026-12-20 13:52:05；PyInstaller 6.22.3 / Python 3.11.18；onefile + windowed
- 归档确认：`knowledge.simulator`、`knowledge.sample_data`、`knowledge.handoff`、`gui.pages.test_studio`、
  `gui.pages.studio_window`
- 启动验证：主窗口正常，控制台/任务列表黑框 0；运行后无 Traceback/ERROR
- 当前 `dist\db\pddbot.db` 与 `db\pddbot.db` 已重置为新的 4 个测试商品（模拟平台快照）、
  17 条自然口径测试问答、4 组示例聊天（`test_samples/test_chats.jsonl`）

## 边界与限制

- 模拟整体在本地临时沙箱完成；没有登录/同步拼多多账号，因此当前真实标签下没有商品。
  后续接登录账号时，请把同步商品 source 设置为 `platform_account:<账号>` 等前缀，才允许标为真实；
- 沙箱的发送/飞书都是模拟回调，不验证真实通道可达性/凭据；真实通道仍在正式发送/通知配置里验证；
- 模拟中 LLM 固定禁用，使用确定性 arbiter fallback 与规则/语料生成候选；真实 LLM 质量需配置 Key 后实测；
- 测试样例是流程夹具，不是实际店铺商品/订单；真实商品和聊天请从登录账号数据导入/审核后再上线。
