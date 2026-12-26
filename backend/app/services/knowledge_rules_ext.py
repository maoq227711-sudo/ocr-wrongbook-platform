"""离线扩展知识规则兼容门面：v1.6.0 起全部 113 条规则已外置至 app/data/knowledge_rules_113.json。"""

from app.services.knowledge_rules import OFFLINE_KNOWLEDGE_RULES, register_rules_reload_hook
from app.services.knowledge_rules_types import KnowledgeMethodRule

# 兼容历史导入（第 40~113 条为扩展 74 类规则，热重载时自动同步刷新）
EXTRA_OFFLINE_KNOWLEDGE_RULES: list[KnowledgeMethodRule] = list(OFFLINE_KNOWLEDGE_RULES[39:])


def _sync_extra_rules() -> None:
    EXTRA_OFFLINE_KNOWLEDGE_RULES[:] = list(OFFLINE_KNOWLEDGE_RULES[39:])


register_rules_reload_hook(_sync_extra_rules)
