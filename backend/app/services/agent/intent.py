"""离线自然语言意图规划、问候/闲聊拦截与中文单复数精准数量解析。"""

from __future__ import annotations

from functools import lru_cache
import re
from typing import Any

from app.services.knowledge_rules import OFFLINE_KNOWLEDGE_RULES, get_rule_count, register_rules_reload_hook


# ==================== 4. 轻量意图规划与多轮指代消解（供离线模式与评测复用） ====================

SUBJECT_ALIASES: tuple[tuple[str, str], ...] = (
    ("高等数学", "高等数学"),
    ("高数", "高等数学"),
    ("微积分", "高等数学"),
    ("线性代数", "线性代数"),
    ("线代", "线性代数"),
    ("概率论与数理统计", "概率论与数理统计"),
    ("概率论", "概率论与数理统计"),
    ("概率统计", "概率论与数理统计"),
    ("数据结构", "数据结构"),
    ("大学物理", "大学物理"),
    ("大物", "大学物理"),
    ("物理", "大学物理"),
    ("大学英语", "英语"),
    ("英语", "英语"),
    ("计算机网络", "计算机网络"),
    ("计网", "计算机网络"),
    ("操作系统", "操作系统"),
    # 泛指别名放最后，防止“操作系统银行家算法”等跨科术语被“算法”误抢占
    ("算法", "数据结构"),
)

_OS_SUBJECT_RE = re.compile(r"(?<![a-zA-Z])os(?![a-zA-Z])", flags=re.IGNORECASE)

_CN_DIGIT_MAP: dict[str, int] = {
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}

_ORDINAL_STRIP_RE = re.compile(r"第\s*(?:\d+|[一二两三四五六七八九十]+)\s*[道条个题]?")
_ARABIC_COUNT_RE = re.compile(r"(\d+)\s*[道条个题]")
_CN_COUNT_RE = re.compile(
    r"((?:[一二两三四五六七八九]?十[一二两三四五六七八九]?)|[一二两三四五六七八九])\s*[道条个题]"
)
_SINGULAR_REF_RE = re.compile(
    r"(?:那一道|这一道|那一条|这一条|那一题|这一题|那道|这道|那条|这条|那题|这题|"
    r"(?:最新|最近|刚录|新录)(?:的)?(?:那|这)?个(?:错题|题))"
)

_DOMAIN_TASK_KEYWORDS: tuple[str, ...] = (
    "错题", "题目", "原图", "图片", "照片", "带图", "有图", "最新", "最近", "刚录", "新录",
    "全部", "所有", "检索", "搜索", "查找", "查一下", "展示", "显示", "列出", "复习", "到期",
    "艾宾浩斯", "遗忘曲线", "抽查", "今天该学", "该学啥", "该学什么", "同类", "相似", "举一反三",
    "诊断", "考点", "解法", "怎么解", "怎么算", "怎么做", "解题", "讲讲", "解析一下", "讲解一下",
    "做错", "学情", "薄弱", "统计", "错因", "表现", "总览", "概览",
)

_DOMAIN_FORMULA_RE = re.compile(
    r"(?:lim|sin|cos|tan|arctan|arcsin|ln\(|log|dx|dy|dt|∫|∂|∑|√|∞|\^|"
    r"dijkstra|floyd|prim|kruskal|avl|bst|kmp|tcp|udp|http|dns|lru|fifo|osi|cov|mle)",
    flags=re.IGNORECASE,
)

_GREETING_EXACT: frozenset[str] = frozenset(
    {
        "你好", "您好", "你好呀", "你好啊", "你好哈", "嗨", "哈喽", "哈啰",
        "hello", "hi", "hey", "在吗", "在不在", "在么", "有人吗",
        "早上好", "早安", "上午好", "中午好", "下午好", "晚上好", "晚安",
        "兄弟", "兄弟在吗", "哈喽兄弟", "你好兄弟", "测试", "test",
    }
)
_GREETING_RE = re.compile(r"^(?:你好|您好|哈喽|哈啰|嗨|hello|hi|hey|在吗|在不在|早上好|下午好|晚上好)[呀啊哈吗嘛呢哦啦]*$")

_IDENTITY_HELP_KEYWORDS: tuple[str, ...] = (
    "你是谁", "你叫什么", "你是什么", "你能干什么", "你能做什么", "你会什么", "你会干嘛",
    "能干嘛", "能做什么", "有什么功能", "怎么用", "如何使用", "使用说明", "帮助", "help",
    "介绍一下", "介绍自己",
)

_THANKS_BYE_EXACT: frozenset[str] = frozenset(
    {
        "谢谢", "谢谢你", "感谢", "多谢", "辛苦了", "太棒了", "不错", "厉害",
        "好的", "好滴", "好哒", "明白", "了解了", "懂了", "收到",
        "ok", "okay", "嗯", "嗯嗯", "再见", "拜拜", "bye", "byebye", "回见", "88", "886",
    }
)

_CHITCHAT_KEYWORDS: tuple[str, ...] = (
    "天气", "笑话", "讲个故事", "聊聊", "聊天", "无聊", "吃饭", "吃了吗", "睡了吗",
    "早饭", "午饭", "晚饭", "心情", "开心", "难过", "几岁", "多大", "男朋友", "女朋友",
    "夸夸我", "加油", "哈哈", "呵呵", "嘿嘿",
)


@lru_cache(maxsize=1)
def _get_rule_domain_keywords() -> frozenset[str]:
    """收集离线知识规则库中长度 >= 2 的核心学科词（保留兼容导出，热重载时自动清缓存）。"""
    kws: set[str] = set()
    for rule in OFFLINE_KNOWLEDGE_RULES:
        for kw in rule.keywords:
            clean_kw = kw.strip().lower()
            if len(clean_kw) >= 2:
                kws.add(clean_kw)
    return frozenset(kws)


register_rules_reload_hook(_get_rule_domain_keywords.cache_clear)


def _parse_cn_number(token: str) -> int | None:
    """解析 1~99 中文数词（含“十一”“十二”“二十”等复合中文数字）。"""
    t = (token or "").strip()
    if not t:
        return None
    if t in _CN_DIGIT_MAP:
        return _CN_DIGIT_MAP[t]
    if "十" in t:
        parts = t.split("十", 1)
        tens = _CN_DIGIT_MAP.get(parts[0], 1) if parts[0] else 1
        ones = _CN_DIGIT_MAP.get(parts[1], 0) if parts[1] else 0
        return tens * 10 + ones
    return None


def _extract_requested_count(
    text: str,
    default: int,
    min_val: int = 1,
    max_val: int = 10,
    allow_singular_ref: bool = True,
) -> int:
    """从自然语言精准解析用户请求的题目数量（支持阿拉伯数字、中文一~九十九、单数指代，并排除序数误判）。"""
    cleaned = _ORDINAL_STRIP_RE.sub(" ", text or "")
    m_num = _ARABIC_COUNT_RE.search(cleaned)
    if m_num:
        return max(min_val, min(int(m_num.group(1)), max_val))
    m_cn = _CN_COUNT_RE.search(cleaned)
    if m_cn:
        val = _parse_cn_number(m_cn.group(1))
        if val is not None:
            return max(min_val, min(val, max_val))
    if allow_singular_ref and _SINGULAR_REF_RE.search(cleaned):
        return max(min_val, min(1, max_val))
    return default


def _classify_offline_chat_intent(
    query: str,
    entities: dict[str, Any],
) -> tuple[str, str] | None:
    """识别离线模式下的日常问候/身份引导/致谢/闲聊，避免误将日常对话送入错题检索，同时绝不误拦短考点词。"""
    q = (query or "").strip()
    if not q:
        return None
    q_low = q.lower()
    q_norm = re.sub(r"[\s,，.。!！?？~～、；;:：\"'‘’“”()（）]+", "", q_low)

    # 硬护栏：凡包含学科词、业务任务词、多轮指代（且存在历史题）或数学/代码公式特征，绝不拦截为闲聊
    if any(kw in q for kw, _ in SUBJECT_ALIASES) or _OS_SUBJECT_RE.search(q):
        return None
    if any(kw in q for kw in _DOMAIN_TASK_KEYWORDS):
        return None
    if entities.get("last_question_ids") and any(
        w in q for w in ("刚才", "上面", "这道", "这题", "那道", "那题", "第一", "第二", "第三", "它的")
    ):
        return None
    if _DOMAIN_FORMULA_RE.search(q):
        return None

    rule_cnt = get_rule_count()
    # 明确日常问候/身份帮助/致谢/闲聊优先于宽泛规则关键词判定（防止“今天天气比较冷”撞“比较”跳过闲聊）
    if q_norm in _GREETING_EXACT or bool(_GREETING_RE.match(q_norm)):
        return (
            "greeting",
            "你好！我是你的错题学习助手（当前为「离线零 Key 规则模式」，零费用、毫秒级响应）。\n\n"
            "你可以直接这样问我：\n"
            "- **查错题 / 原图卡片**：如「把我错题本里最新的那道错题发给我」「给我最新三道带图错题」\n"
            "- **到期复习召回**：如「今天有哪些到期错题需要复习？」「给我两道到期复习题」\n"
            "- **考点诊断与同类题**：如「帮我诊断刚才第一题的考点和解法」「找第一题的同类题」\n"
            "- **学情薄弱点统计**：如「我有几道错题？」「汇总近 30 天薄弱知识点」\n\n"
            "如需自由开放闲聊或复杂题目逐行推导，可在上方切至「在线大模型模式」并填入 API Key。",
        )

    if any(kw in q_norm for kw in _IDENTITY_HELP_KEYWORDS):
        return (
            "identity_help",
            f"我是轻量 OCR 试卷识别与错题归集平台的 AI 学习助手 Agent，内置 5 项错题与学情工具及 {rule_cnt} 类离线考点规则库：\n"
            "1. **语义与浏览搜题**：按关键词、学科或最新/带图条件直出高清原题卡片；\n"
            "2. **艾宾浩斯到期复习**：精准召回今日到期及即将到期高频错题；\n"
            "3. **5 维考点诊断**：匹配同学科知识规则与最优解法，绝不跨科串味；\n"
            "4. **举一反三同类题**：支持跨轮指代“刚才第一题的同类题”；\n"
            "5. **个人学情总览**：统计错题数、到期数与薄弱知识点分布。\n\n"
            "当前为离线规则路由模式，试着发一句「把我错题本里最新的那道错题发给我」吧！",
        )

    if q_norm in _THANKS_BYE_EXACT:
        return (
            "thanks_bye",
            "不客气！随时需要查错题、找最新原图、抽查到期复习或查看学情薄弱点，直接告诉我即可。",
        )

    if any(kw in q_norm for kw in _CHITCHAT_KEYWORDS):
        return (
            "chitchat",
            "收到！不过当前处于「离线零 Key 规则模式」（本地不运行聊天大模型），我暂时没法自由闲聊，也已帮你拦截了这次消息，不会把它拿去错题库硬搜。\n\n"
            "如果你现在想处理错题，可以直接说：\n"
            "- 「把我错题本里最新的那道错题发给我」\n"
            "- 「今天有哪些到期错题需要复习？」\n"
            "- 「汇总我近 30 天的学情薄弱点」\n\n"
            "如果想和我自由聊天或让 AI 逐行讲解难题，点击上方切换到「在线大模型模式」即可。",
        )

    return None


def _extract_subject(text: str, fallback_subject: str = "") -> str:
    for kw, canonical in SUBJECT_ALIASES:
        if kw in text:
            return canonical
    if _OS_SUBJECT_RE.search(text or ""):
        return "操作系统"
    # 若存在明确跨轮指代词且未重新指定学科，沿用记忆中的上一轮学科
    if fallback_subject and any(w in text for w in ("刚才", "上面", "这道", "第一", "第二", "继续", "它的", "这题", "同类")):
        return fallback_subject
    return ""


def _extract_ordinal_index(text: str) -> int:
    """从自然语言提取序号指代（默认第 1 题 -> 下标 0）。"""
    if any(k in text for k in ("第二", "第2", "2题")):
        return 1
    if any(k in text for k in ("第三", "第3", "3题")):
        return 2
    return 0


def _plan_offline_tool_call(
    query: str,
    entities: dict[str, Any],
) -> tuple[str | None, dict[str, Any], bool]:
    """根据用户提问与会话实体记忆，规划标准 LangChain 工具调用（日常问候/闲聊返回 None 跳过工具）。

    返回：(tool_name_or_none, tool_args, used_memory_reference)
    """
    q = (query or "").strip()

    # 0. 前置问候/身份引导/致谢/闲聊拦截，绝不将日常对话硬塞入错题检索
    chat_hit = _classify_offline_chat_intent(q, entities)
    if chat_hit is not None:
        intent_kind, reply_text = chat_hit
        return None, {"intent": intent_kind, "reply": reply_text}, False

    last_subject = str(entities.get("last_subject") or "")
    last_qids: list[int] = list(entities.get("last_question_ids") or [])
    last_stems: dict[int, str] = dict(entities.get("last_question_stems") or {})
    last_subjects: dict[int, str] = dict(entities.get("last_question_subjects") or {})
    subject = _extract_subject(q, fallback_subject=last_subject)

    # 1. 同类题 / 举一反三（支持显式 ID 或多轮指代“刚才第一题/这道题”，禁用单数指代防“这道题”误截断 top_k=1）
    if any(k in q for k in ("同类题", "相似题", "举一反三", "类似题", "类似错题", "相近的题", "差不多的题")):
        sim_k = _extract_requested_count(q, default=3, min_val=1, max_val=10, allow_singular_ref=False)
        explicit_id = re.search(r"(?:id|ID|编号|题号|错题)\s*[=:：#]?\s*(\d+)", q)
        if explicit_id:
            return "find_similar_wrong_questions", {"question_id": int(explicit_id.group(1)), "top_k": sim_k}, False
        if last_qids:
            idx = min(_extract_ordinal_index(q), len(last_qids) - 1)
            return "find_similar_wrong_questions", {"question_id": int(last_qids[idx]), "top_k": sim_k}, True

    # 2. 学情总览 / 薄弱点雷达 / 错因统计 / 口语问错题数量
    if any(
        k in q
        for k in (
            "学情", "薄弱", "统计", "错因分布", "总体情况", "学习概览", "表现",
            "多少道错题", "有几道错题", "错题总数", "错题数量", "总结一下错题", "错题情况",
        )
    ):
        days_match = re.search(r"(\d+)\s*天", q)
        days = max(7, min(int(days_match.group(1)), 90)) if days_match else 30
        return "get_learning_overview", {"days": days}, False

    # 3. 艾宾浩斯到期复习召回
    if any(
        k in q
        for k in (
            "到期", "今天复习", "今日复习", "待复习", "遗忘曲线", "艾宾浩斯", "抽查",
            "今天该学", "今天该复习", "该复习什么", "复习什么", "要复习",
        )
    ):
        limit = _extract_requested_count(q, default=5, min_val=1, max_val=20)
        return "recall_due_reviews", {"subject": subject, "limit": limit}, bool(subject and subject == last_subject and subject not in q)

    # 4. 考点诊断与最优解法推荐（支持直接贴题干，或指代“诊断刚才那道题/第一题的考点”）
    is_pronoun_ref = any(k in q for k in ("这道", "这题", "那道", "那题", "刚才", "第一", "第二", "它的", "上面"))
    if any(k in q for k in ("诊断", "考点", "怎么解", "解法", "解题思路", "最优方法", "联想到什么", "怎么算", "怎么做")) or (
        any(k in q for k in ("帮我讲讲", "给我讲讲", "讲讲", "解析一下", "讲解一下"))
        and ((is_pronoun_ref and bool(last_qids)) or bool(subject) or len(q) >= 10)
    ):
        if is_pronoun_ref and last_qids:
            idx = min(_extract_ordinal_index(q), len(last_qids) - 1)
            qid = int(last_qids[idx])
            stem = last_stems.get(qid, q)
            subj = last_subjects.get(qid) or subject or "高等数学"
            return "diagnose_question_knowledge", {"subject": subj, "stem_text": stem}, True
        # 直接提取题干诊断
        cleaned_stem = re.sub(
            r"^(请帮我|帮我|给我|麻烦)?(诊断一下|分析一下|解析一下|讲解一下|讲讲|诊断|分析)?(这道|这题|下面这道)?(题的考点|题目|考点和解法)?[：:\s]*",
            "",
            q,
        ).strip()
        return "diagnose_question_knowledge", {"subject": subject or "高等数学", "stem_text": cleaned_stem or q}, False

    # 5. 默认走本地向量 RAG 语义检索错题库与知识规则（精准解析阿拉伯/中文数字与单数指代）
    top_k = _extract_requested_count(q, default=5, min_val=1, max_val=10)
    return "search_wrong_questions", {"query": q, "subject": subject, "top_k": top_k}, bool(subject and subject == last_subject and subject not in q)
