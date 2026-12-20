"""pddbot 知识库与电商边界引擎（离线可运行，不依赖 GUI）

模块：
    workbench  PddWorkbench 只读适配 + API 线索发现（不尝试解密 WBChat 加密库）
    archive    原始聊天不可变归档（raw_chats/**，append-only）
    importer   JSON/JSONL/TXT/CSV/chat-list 解析（解析结果即脱敏）
    sanitize   隐私脱敏、噪声判定、客户↔人工客服配对
    corpus     类别/商品/意图识别、按层级检索、嵌套语料包导入导出、注入块拼装
    generator  草稿生成（商品知识 / 语料剧本 / 缺口冲突；离线确定性 fallback）
    policy     边界引擎（allow/review/escalate/block，硬约束不由 LLM 覆盖）
    service    GUI/CLI/runner 复用的服务层（全部返回 dict）
"""
from __future__ import annotations

__version__ = "2.0.0"

__all__ = ["__version__"]
