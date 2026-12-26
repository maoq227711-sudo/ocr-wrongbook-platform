"""模块化 LangChain Agent 子包：按职责拆分为 registry / memory / intent / renderer / orchestrator。"""

from app.services.agent.intent import (
    SUBJECT_ALIASES,
    _classify_offline_chat_intent,
    _extract_ordinal_index,
    _extract_requested_count,
    _extract_subject,
    _get_rule_domain_keywords,
    _parse_cn_number,
    _plan_offline_tool_call,
)
from app.services.agent.memory import (
    AgentSessionMemory,
    SessionMemoryStore,
    _is_purged_key,
    estimate_tokens,
)
from app.services.agent.orchestrator import (
    WrongbookLangChainAgent,
    agent_memory_store,
    agent_tool_registry,
    wrongbook_agent,
)
from app.services.agent.registry import (
    AgentToolMeta,
    AgentToolRegistry,
    DiagnoseQuestionArgs,
    FindSimilarArgs,
    LearningOverviewArgs,
    RecallDueReviewsArgs,
    SearchQuestionsArgs,
)
from app.services.agent.renderer import (
    CARD_ONLY_TOOLS,
    _collect_card_refs_from_tool,
    _extract_entities_from_tool_result,
    _hydrate_question_cards,
    _render_grounded_answer,
    _resolve_display_mode,
)

__all__ = [
    "SearchQuestionsArgs",
    "RecallDueReviewsArgs",
    "DiagnoseQuestionArgs",
    "FindSimilarArgs",
    "LearningOverviewArgs",
    "AgentToolMeta",
    "AgentToolRegistry",
    "estimate_tokens",
    "AgentSessionMemory",
    "SessionMemoryStore",
    "SUBJECT_ALIASES",
    "CARD_ONLY_TOOLS",
    "WrongbookLangChainAgent",
    "agent_tool_registry",
    "agent_memory_store",
    "wrongbook_agent",
    "_is_purged_key",
    "_get_rule_domain_keywords",
    "_parse_cn_number",
    "_extract_requested_count",
    "_classify_offline_chat_intent",
    "_extract_subject",
    "_extract_ordinal_index",
    "_plan_offline_tool_call",
    "_extract_entities_from_tool_result",
    "_collect_card_refs_from_tool",
    "_hydrate_question_cards",
    "_render_grounded_answer",
    "_resolve_display_mode",
]
