"""离线知识规则数据模型定义（供基础规则集与扩展规则集共享，避免循环导入）。"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class SolutionMethod:
    """单种可行解题方法描述。"""

    name: str
    when_to_use: str
    steps: str


@dataclass(frozen=True)
class KnowledgeMethodRule:
    """高频题型推理规则：将题干特征映射到联想知识点、可行方法集与最优推荐策略。"""

    rule_id: str
    subject: str
    title: str
    keywords: tuple[str, ...]
    strong_patterns: tuple[str, ...] = field(default_factory=tuple)
    associated_knowledge: tuple[str, ...] = field(default_factory=tuple)
    available_methods: tuple[SolutionMethod, ...] = field(default_factory=tuple)
    best_method_name: str = ""
    best_method_reason: str = ""
    best_method_steps: str = ""
    error_diagnosis: str = ""
    tag_hints: tuple[str, ...] = field(default_factory=tuple)
