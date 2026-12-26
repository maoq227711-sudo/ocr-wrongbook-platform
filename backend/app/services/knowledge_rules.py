"""离线结构化「考点—解法—最优策略」知识规则库加载器（8 大学科 113 类高频题型，数据已外置为 JSON 资产）。"""

from collections.abc import Callable
from functools import lru_cache
import json
from pathlib import Path
import re

from pydantic import BaseModel, Field, ValidationError

from app.services.knowledge_rules_types import KnowledgeMethodRule, SolutionMethod

DEFAULT_RULES_JSON_PATH = Path(__file__).resolve().parents[1] / "data" / "knowledge_rules_113.json"


class _SolutionMethodSchema(BaseModel):
    name: str = Field(..., min_length=1)
    when_to_use: str = Field(..., min_length=1)
    steps: str = Field(..., min_length=1)


class _KnowledgeRuleSchema(BaseModel):
    rule_id: str = Field(..., min_length=1)
    subject: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    keywords: list[str] = Field(..., min_length=1)
    strong_patterns: list[str] = Field(default_factory=list)
    associated_knowledge: list[str] = Field(default_factory=list)
    available_methods: list[_SolutionMethodSchema] = Field(default_factory=list)
    best_method_name: str = ""
    best_method_reason: str = ""
    best_method_steps: str = ""
    error_diagnosis: str = ""
    tag_hints: list[str] = Field(default_factory=list)


class _KnowledgeRulesAssetSchema(BaseModel):
    schema_version: str = Field(default="1.0", min_length=1)
    rules: list[_KnowledgeRuleSchema] = Field(..., min_length=1)


def load_knowledge_rules(path: Path | None = None) -> tuple[KnowledgeMethodRule, ...]:
    """从外置 JSON 资产加载并严格校验知识规则集（校验必填字段、正则合法性与 rule_id 唯一性）。"""
    target = path or DEFAULT_RULES_JSON_PATH
    if not target.is_file():
        raise ValueError(f"知识规则资产文件不存在: {target}")

    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        parsed = _KnowledgeRulesAssetSchema.model_validate(raw)
    except (json.JSONDecodeError, ValidationError) as exc:
        raise ValueError(f"知识规则 JSON 资产校验失败 ({target.name}): {exc}") from exc

    seen_ids: set[str] = set()
    loaded: list[KnowledgeMethodRule] = []
    for item in parsed.rules:
        if item.rule_id in seen_ids:
            raise ValueError(f"知识规则资产存在重复的 rule_id: {item.rule_id}")
        seen_ids.add(item.rule_id)
        for pat in item.strong_patterns:
            try:
                re.compile(pat)
            except re.error as exc:
                raise ValueError(f"规则 {item.rule_id} 包含无效正则表达式 {pat!r}: {exc}") from exc
        loaded.append(
            KnowledgeMethodRule(
                rule_id=item.rule_id,
                subject=item.subject,
                title=item.title,
                keywords=tuple(item.keywords),
                strong_patterns=tuple(item.strong_patterns),
                associated_knowledge=tuple(item.associated_knowledge),
                available_methods=tuple(
                    SolutionMethod(name=m.name, when_to_use=m.when_to_use, steps=m.steps)
                    for m in item.available_methods
                ),
                best_method_name=item.best_method_name,
                best_method_reason=item.best_method_reason,
                best_method_steps=item.best_method_steps,
                error_diagnosis=item.error_diagnosis,
                tag_hints=tuple(item.tag_hints),
            )
        )
    return tuple(loaded)


# 模块加载时从外置 JSON 资产初始化 8 学科 113 类知识规则（保持原 list 导出兼容全部调用方）
OFFLINE_KNOWLEDGE_RULES: list[KnowledgeMethodRule] = list(load_knowledge_rules())
_RELOAD_HOOKS: list[Callable[[], None]] = []


def register_rules_reload_hook(hook: Callable[[], None]) -> None:
    """注册规则热重载失效回调（供向量检索索引、扩展规则与意图缓存同步失效）。"""
    if hook not in _RELOAD_HOOKS:
        _RELOAD_HOOKS.append(hook)


def reload_knowledge_rules(path: Path | None = None) -> tuple[KnowledgeMethodRule, ...]:
    """热重载外置 JSON 知识规则资产并联动清理全部下游缓存与向量索引。"""
    fresh = load_knowledge_rules(path)
    OFFLINE_KNOWLEDGE_RULES[:] = list(fresh)
    get_covered_subjects.cache_clear()
    for hook in list(_RELOAD_HOOKS):
        try:
            hook()
        except Exception:
            pass
    return fresh


SUBJECT_CANONICAL_MAP: dict[str, str] = {
    "高等数学": "高等数学",
    "高数": "高等数学",
    "微积分": "高等数学",
    "线性代数": "线性代数",
    "线代": "线性代数",
    "概率论": "概率论与数理统计",
    "概率统计": "概率论与数理统计",
    "概率论与数理统计": "概率论与数理统计",
    "数据结构": "数据结构",
    "算法": "数据结构",
    "大学物理": "大学物理",
    "大物": "大学物理",
    "物理": "大学物理",
    "英语": "英语",
    "大学英语": "英语",
    "计算机网络": "计算机网络",
    "计网": "计算机网络",
    "操作系统": "操作系统",
    "os": "操作系统",
}


def normalize_subject_name(subject: str | None) -> str:
    """将常见学科简称规范化为知识规则库标准学科名，确保跨模块硬过滤一致。"""
    raw = (subject or "").strip()
    if not raw:
        return ""
    return SUBJECT_CANONICAL_MAP.get(raw) or SUBJECT_CANONICAL_MAP.get(raw.lower()) or raw


def get_subject_aliases(subject: str | None) -> tuple[str, ...]:
    """返回指定学科对应的标准名及全部同义简称集合，供数据库 IN 过滤避免简称漏召回。"""
    raw = (subject or "").strip()
    if not raw:
        return ()
    canonical = normalize_subject_name(raw)
    aliases: list[str] = [canonical]
    for alias, target in SUBJECT_CANONICAL_MAP.items():
        if target == canonical and alias not in aliases:
            aliases.append(alias)
    if raw not in aliases:
        aliases.append(raw)
    return tuple(aliases)


@lru_cache(maxsize=1)
def get_covered_subjects() -> frozenset[str]:
    """返回离线知识规则库当前已覆盖的标准学科集合。"""
    return frozenset(r.subject for r in OFFLINE_KNOWLEDGE_RULES)


def get_rule_count() -> int:
    """返回离线知识规则库总规则条数。"""
    return len(OFFLINE_KNOWLEDGE_RULES)
