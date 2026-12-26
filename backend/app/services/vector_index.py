"""轻量级本地语义向量索引与 RAG 检索引擎（基于 jieba + TF-IDF 子线性加权 + L2 归一化向量内积）。

核心特性：
1. 零重型框架依赖（无需 PyTorch/FAISS，内存增量 < 5 MB，纯 CPU 亚毫秒级检索）；
2. 启动时为全部离线结构化知识规则预建 L2 归一化向量矩阵，支持同科硬隔离余弦相似度语义匹配；
3. 支持按用户/租户隔离维度实时构建错题向量空间，为 AI 辅导与 SSE 追问注入历史错题 RAG 上下文。
"""

import re
import threading
import time
from typing import Any

import jieba
import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import sign_file_url
from app.models.question import WrongQuestion
from app.services.knowledge_rules import (
    OFFLINE_KNOWLEDGE_RULES,
    get_covered_subjects,
    get_subject_aliases,
    normalize_subject_name,
)

# 知识规则向量检索最低余弦相似度阈值，杜绝低分噪声跨科误召回
MIN_KB_SCORE = 0.12
_COUNT_MEASURE_STRIP_RE = re.compile(r"(?:[一二两三四五六七八九十\d]+|那|这|哪|几)\s*[道条个题]")

_TOKEN_CLEAN_RE = re.compile(r"[^\w\u4e00-\u9fff+\-*/=^()|]+")

# 高频中文纯语法虚词停用词（避开“上/下/中/有/与/和/过/在”等学科复合术语核心区分字，以及英文算子、数学符号与单字变量/数字）
_CN_STOPWORDS: frozenset[str] = frozenset(
    {
        "的", "了", "着", "吗", "呢", "吧", "呀", "啊",
        "我", "你", "他", "它", "里", "是", "就", "也",
        "都", "很", "一下", "一些", "这些", "那些",
    }
)

# 泛浏览/指令词集合：用于区分“无实质考点的纯浏览请求”与真实语义搜题请求（不含单字“图/带/有”，避免削弱图论等语义查询）
_BROWSE_INTENT_TOKENS: frozenset[str] = frozenset(
    {
        "展示", "显示", "查看", "看看", "看", "列出", "找出", "查找", "检索",
        "发", "发给", "发过来", "过来", "给", "帮", "帮我", "请", "把", "找", "想",
        "目前", "当前", "最新", "最近", "刚录", "新录", "录", "录入",
        "全部", "所有", "错题本", "错题", "本", "题目",
        "带图", "有图", "图片", "原图", "照片",
        "相关", "几道", "几条", "道", "条", "个", "中", "一下",
    }
)

# 学科别名词元（与 langchain_agent.SUBJECT_ALIASES 保持一致，避免跨模块循环导入）
_SUBJECT_ALIAS_TOKENS: dict[str, frozenset[str]] = {
    "高等数学": frozenset({"高等数学", "高数", "微积分"}),
    "线性代数": frozenset({"线性代数", "线代"}),
    "概率论": frozenset({"概率论", "概率统计", "概率论与数理统计"}),
    "概率论与数理统计": frozenset({"概率论", "概率统计", "概率论与数理统计"}),
    "数据结构": frozenset({"数据结构", "算法"}),
    "大学物理": frozenset({"大学物理", "大物", "物理"}),
    "英语": frozenset({"英语", "大学英语"}),
    "计算机网络": frozenset({"计算机网络", "计网"}),
    "操作系统": frozenset({"操作系统"}),
}

_IMAGE_ONLY_KEYWORDS: tuple[str, ...] = ("带图", "有图", "原图", "图片", "照片")
_LATEST_KEYWORDS: tuple[str, ...] = ("最新", "最近", "刚录", "新录")
_BROAD_BROWSE_KEYWORDS: tuple[str, ...] = (
    "展示", "显示", "看看", "列出", "所有错题", "全部错题",
    "我的错题", "最新错题", "最新", "最近", "刚录", "新录",
    "错题本", "带图", "原图", "图片",
)


def _tokenize_mixed(text: str) -> list[str]:
    """中英数公式混合分词器：过滤中文虚词停用词，同时保留学科术语、数学英文算子、符号骨架与单字变量/数字。"""
    cleaned = _TOKEN_CLEAN_RE.sub(" ", (text or "").lower())
    tokens: list[str] = []
    for tok in jieba.lcut(cleaned):
        t = tok.strip()
        if t and t not in _CN_STOPWORDS:
            tokens.append(t)
    return tokens


def _extract_semantic_tokens(
    query: str,
    subject: str | None = None,
    want_images_only: bool = False,
) -> list[str]:
    """剔除泛浏览指令词、纯数字与学科自身重叠词，提取真正具有检索价值的考点语义词。"""
    subject_tokens: set[str] = set()
    if subject:
        subj_clean = subject.strip()
        canonical_subj = normalize_subject_name(subj_clean)
        subject_tokens.update(_tokenize_mixed(subj_clean))
        subject_tokens.update(_tokenize_mixed(canonical_subj))
        subject_tokens.update(_SUBJECT_ALIAS_TOKENS.get(subj_clean, frozenset()))
        subject_tokens.update(_SUBJECT_ALIAS_TOKENS.get(canonical_subj, frozenset()))

    # 隔离“错题本”边界并剔除数量/单数指代量词短语（如“那道/三道/一道/5道”），不影响“一阶/二叉树”等术语
    query_spaced = _COUNT_MEASURE_STRIP_RE.sub(" ", (query or "").replace("错题本", " 错题本 "))
    # 仅在明确要求带图/原图时才剔除单字“图/带/有”，避免削弱“二叉树与图”等图论查询
    image_only_tokens = {"图", "带", "有"} if want_images_only else set()

    semantic: list[str] = []
    for tok in _tokenize_mixed(query_spaced):
        if tok in _BROWSE_INTENT_TOKENS or tok in image_only_tokens:
            continue
        if tok.isdigit():
            continue
        if tok in subject_tokens:
            continue
        semantic.append(tok)
    return semantic


def _build_question_hit(row: WrongQuestion, score: float) -> dict[str, Any]:
    """构造统一的错题召回结果字典，实时生成 HMAC 防越权签名图片地址。"""
    return {
        "source_type": "wrong_question",
        "question_id": row.id,
        "subject": row.subject,
        "question_type": row.question_type,
        "stem_text": row.stem_text,
        "stem_preview": row.stem_text[:120],
        "answer_text": row.answer_text,
        "error_reason": row.error_reason,
        "source_img_url": sign_file_url(row.source_img_url),
        "has_image": bool(row.source_img_url),
        "wrong_count": row.wrong_count,
        "mastery_level": row.mastery_level,
        "tags": [t.name for t in row.tags],
        "score": score,
    }


class LocalVectorIndex:
    """线程安全轻量本地语义向量检索器（面向知识规则库与用户错题库）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._kb_ready = False
        self._kb_vectorizer: TfidfVectorizer | None = None
        self._kb_matrix: np.ndarray | None = None
        self._kb_meta: list[dict[str, Any]] = []
        self._total_queries = 0
        self._total_latency_ms = 0.0

    def _ensure_kb_index_locked(self) -> None:
        if self._kb_ready:
            return
        corpus: list[str] = []
        meta: list[dict[str, Any]] = []
        for rule in OFFLINE_KNOWLEDGE_RULES:
            doc = " ".join(
                [
                    rule.subject,
                    rule.title,
                    " ".join(rule.keywords),
                    " ".join(rule.associated_knowledge),
                    rule.best_method_name,
                    rule.best_method_reason,
                    rule.error_diagnosis,
                    " ".join(rule.tag_hints),
                ]
            )
            corpus.append(doc)
            meta.append(
                {
                    "rule_id": rule.rule_id,
                    "subject": rule.subject,
                    "title": rule.title,
                    "best_method": rule.best_method_name,
                    "knowledge": list(rule.associated_knowledge),
                }
            )

        vec = TfidfVectorizer(
            tokenizer=_tokenize_mixed,
            token_pattern=None,
            ngram_range=(1, 2),
            sublinear_tf=True,
            norm="l2",
        )
        mat = vec.fit_transform(corpus).toarray().astype(np.float32)
        self._kb_vectorizer = vec
        self._kb_matrix = mat
        self._kb_meta = meta
        self._kb_ready = True

    def is_pure_browse_query(self, query: str, subject: str | None = None) -> bool:
        """判断查询是否属于无实质考点词的纯泛浏览请求（用于跳过无关知识规则附带展示）。"""
        clean_q = (query or "").strip()
        if not clean_q:
            return False
        want_images_only = any(kw in clean_q for kw in _IMAGE_ONLY_KEYWORDS)
        broad_browse = want_images_only or any(kw in clean_q for kw in _BROAD_BROWSE_KEYWORDS)
        if not broad_browse:
            return False
        semantic_tokens = _extract_semantic_tokens(
            clean_q, subject=subject, want_images_only=want_images_only
        )
        return len(semantic_tokens) == 0

    def search_knowledge_rules(
        self,
        query: str,
        subject: str | None = None,
        top_k: int = 3,
    ) -> tuple[list[dict[str, Any]], float]:
        """在本地结构化知识规则向量空间执行余弦内积检索（同科硬隔离 + MIN_KB_SCORE 过滤），返回 (Top-K 结果, 耗时 ms)。"""
        t0 = time.perf_counter()
        canonical_subj = normalize_subject_name(subject)
        covered_subjects = get_covered_subjects()
        enforce_same_subject = bool(canonical_subj and canonical_subj in covered_subjects)

        with self._lock:
            self._ensure_kb_index_locked()
            assert self._kb_vectorizer is not None and self._kb_matrix is not None
            q_vec = self._kb_vectorizer.transform([query or ""]).toarray().astype(np.float32)[0]
            scores = self._kb_matrix @ q_vec

            results: list[dict[str, Any]] = []
            for idx, score in enumerate(scores):
                item = self._kb_meta[idx]
                # 指定已覆盖学科时执行硬隔离，彻底杜绝跨学科误召回（如高数串出大学物理/英语）
                if enforce_same_subject and item["subject"] != canonical_subj:
                    continue
                s_val = float(score)
                if s_val < MIN_KB_SCORE:
                    continue
                results.append(
                    {
                        "source_type": "knowledge_rule",
                        "rule_id": item["rule_id"],
                        "subject": item["subject"],
                        "title": item["title"],
                        "best_method": item["best_method"],
                        "knowledge": item["knowledge"][:4],
                        "score": round(min(s_val, 0.9999), 4),
                    }
                )
            results.sort(key=lambda x: x["score"], reverse=True)
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            self._total_queries += 1
            self._total_latency_ms += elapsed_ms
            return results[:top_k], elapsed_ms

    def search_user_questions(
        self,
        db: Session,
        user_id: int,
        query: str,
        subject: str | None = None,
        exclude_question_id: int | None = None,
        top_k: int = 3,
        enable_intent_routing: bool = True,
    ) -> tuple[list[dict[str, Any]], float]:
        """在指定用户的隔离错题向量空间中执行实时语义检索，支撑 RAG 上下文注入与自然语言搜题。

        enable_intent_routing=False 时禁用泛浏览/带图过滤与兜底，仅执行纯 TF-IDF L2 语义相似度检索
        （适用于诊断接口传入题目 stem_text 召回历史错题，避免题干含“图片”等词误触发浏览意图）。
        """
        t0 = time.perf_counter()
        stmt = select(WrongQuestion).where(WrongQuestion.user_id == user_id)
        if subject:
            aliases = get_subject_aliases(subject)
            stmt = stmt.where(WrongQuestion.subject.in_(aliases))
        rows = list(db.scalars(stmt).all())
        if exclude_question_id is not None:
            rows = [r for r in rows if r.id != exclude_question_id]

        if not rows or not (query or "").strip():
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            with self._lock:
                self._total_queries += 1
                self._total_latency_ms += elapsed_ms
            return [], elapsed_ms

        if enable_intent_routing:
            want_images_only = any(kw in query for kw in _IMAGE_ONLY_KEYWORDS)
            want_latest = any(kw in query for kw in _LATEST_KEYWORDS)
            broad_browse = want_images_only or any(kw in query for kw in _BROAD_BROWSE_KEYWORDS)
            semantic_tokens = _extract_semantic_tokens(
                query, subject=subject, want_images_only=want_images_only
            )
            # 明确要求带图/原图时仅在有图错题范围内检索或浏览，绝不用纯文字题凑数
            candidate_rows = [r for r in rows if r.source_img_url] if want_images_only else rows
        else:
            want_images_only = False
            want_latest = False
            broad_browse = False
            semantic_tokens = []
            candidate_rows = rows

        if not candidate_rows:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            with self._lock:
                self._total_queries += 1
                self._total_latency_ms += elapsed_ms
            return [], elapsed_ms

        # 纯泛浏览意图（无实质考点语义词）：直接跳过 TF-IDF，避免被停用词或指令词截胡
        if enable_intent_routing and broad_browse and not semantic_tokens:
            if want_latest:
                ordered_rows = sorted(
                    candidate_rows,
                    key=lambda r: (r.created_at, r.id),
                    reverse=True,
                )
            else:
                ordered_rows = sorted(
                    candidate_rows,
                    key=lambda r: (r.updated_at or r.created_at, r.id),
                    reverse=True,
                )
            browse_hits = [_build_question_hit(row, 1.0) for row in ordered_rows[:top_k]]
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            with self._lock:
                self._total_queries += 1
                self._total_latency_ms += elapsed_ms
            return browse_hits, elapsed_ms

        docs = [
            f"{r.subject} {r.stem_text} {r.answer_text} {r.note_text} {' '.join(t.name for t in r.tags)}"
            for r in candidate_rows
        ]
        search_query = " ".join(semantic_tokens) if (enable_intent_routing and semantic_tokens) else query
        try:
            vec = TfidfVectorizer(
                tokenizer=_tokenize_mixed,
                token_pattern=None,
                ngram_range=(1, 2),
                sublinear_tf=True,
                norm="l2",
            )
            doc_mat = vec.fit_transform(docs).toarray().astype(np.float32)
            q_vec = vec.transform([search_query]).toarray().astype(np.float32)[0]
            scores = doc_mat @ q_vec
        except ValueError:
            scores = np.zeros(len(candidate_rows), dtype=np.float32)

        ranked: list[dict[str, Any]] = []
        for row, score in zip(candidate_rows, scores):
            s_val = float(score)
            if s_val < 0.05:
                continue
            ranked.append(_build_question_hit(row, round(min(s_val, 0.9999), 4)))

        # 若用户明确按学科浏览或泛查个人错题/原图且词面未命中阈值，则按最新或高频+最新实时兜底召回本人错题
        if enable_intent_routing and not ranked and (subject is not None or broad_browse):
            if want_latest:
                fallback_rows = sorted(
                    candidate_rows,
                    key=lambda r: (r.created_at, r.id),
                    reverse=True,
                )[:top_k]
            else:
                fallback_rows = sorted(
                    candidate_rows,
                    key=lambda r: (r.wrong_count, r.updated_at or r.created_at, r.id),
                    reverse=True,
                )[:top_k]
            for row in fallback_rows:
                ranked.append(_build_question_hit(row, 0.15))

        ranked.sort(key=lambda x: x["score"], reverse=True)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        with self._lock:
            self._total_queries += 1
            self._total_latency_ms += elapsed_ms
        return ranked[:top_k], elapsed_ms

    def stats(self) -> dict[str, Any]:
        """返回本地向量索引运行指标（用于监控台展示）。"""
        with self._lock:
            self._ensure_kb_index_locked()
            dim = int(self._kb_matrix.shape[1]) if self._kb_matrix is not None else 0
            avg_ms = round(self._total_latency_ms / self._total_queries, 3) if self._total_queries > 0 else 0.0
            return {
                "engine": "local_tfidf_l2_vector",
                "indexed_kb_docs": len(self._kb_meta),
                "vector_dim": dim,
                "total_queries": self._total_queries,
                "avg_latency_ms": avg_ms,
            }


local_vector_index = LocalVectorIndex()
