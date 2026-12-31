"""轻量级本地语义向量索引与 RAG 检索引擎（基于 jieba + TF-IDF 子线性加权 + L2 归一化向量内积）。

核心特性：
1. 零重型框架依赖（无需 PyTorch/FAISS，内存增量 < 5 MB，纯 CPU 亚毫秒级检索）；
2. 启动时为全部离线结构化知识规则预建 L2 归一化向量矩阵，支持同科硬隔离余弦相似度语义匹配；
3. 支持按用户/租户隔离维度实时构建错题向量空间，为 AI 辅导与 SSE 追问注入历史错题 RAG 上下文。
"""

from abc import ABC, abstractmethod
from collections import OrderedDict
from collections.abc import Callable
from functools import lru_cache
import hashlib
import logging
import math
import re
import threading
import time
from typing import Any

import httpx
import jieba
import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import sign_file_url
from app.core.tenant import get_user_tenant_id
from app.models.question import WrongQuestion
from app.models.user import User
from app.services.knowledge_rules import (
    OFFLINE_KNOWLEDGE_RULES,
    get_covered_subjects,
    get_subject_aliases,
    normalize_subject_name,
    register_rules_reload_hook,
)

logger = logging.getLogger(__name__)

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


def _build_question_hit(row: WrongQuestion, score: float, tenant_id: str | None = None) -> dict[str, Any]:
    """构造统一的错题召回结果字典，实时生成绑定归属的 HMAC 防越权签名图片地址。"""
    tid = tenant_id
    if not tid and getattr(row, "user", None) is not None:
        tid = getattr(row.user, "tenant_id", None)
    return {
        "source_type": "wrong_question",
        "question_id": row.id,
        "subject": row.subject,
        "question_type": row.question_type,
        "stem_text": row.stem_text,
        "stem_preview": row.stem_text[:120],
        "answer_text": row.answer_text,
        "error_reason": row.error_reason,
        "source_img_url": sign_file_url(row.source_img_url, tenant_id=tid, user_id=row.user_id),
        "has_image": bool(row.source_img_url),
        "wrong_count": row.wrong_count,
        "mastery_level": row.mastery_level,
        "tags": [t.name for t in row.tags],
        "score": score,
    }


def _build_corpus_fingerprint(rows: list[WrongQuestion], docs: list[str]) -> str:
    """基于稳定排序后的完整文档内容与图片路径计算 SHA-256 指纹，杜绝等长改写或标签改名命中脏缓存。"""
    h = hashlib.sha256()
    for row, doc in zip(rows, docs):
        h.update(f"{row.id}|{row.source_img_url or ''}|{doc}\n".encode("utf-8", errors="ignore"))
    return h.hexdigest()[:24]


class BaseVectorRetriever(ABC):
    """可插拔向量检索策略抽象基类：统一本地 TF-IDF 轻量检索与在线稠密语义 Embedding 检索契约。"""

    @abstractmethod
    def is_pure_browse_query(self, query: str, subject: str | None = None) -> bool:
        """判断当前查询是否为无实质考点词的纯浏览请求。"""

    @abstractmethod
    def invalidate_kb_index(self) -> None:
        """规则热重载时清空知识规则向量矩阵缓存，下次查询按最新规则重建。"""

    @abstractmethod
    def search_knowledge_rules(
        self,
        query: str,
        subject: str | None = None,
        top_k: int = 3,
    ) -> tuple[list[dict[str, Any]], float]:
        """在结构化知识规则库中按余弦相似度检索最相关考点规则（同学科硬隔离）。"""

    @abstractmethod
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
        """在指定用户的隔离错题库中检索最相关错题。"""

    @abstractmethod
    def stats(self) -> dict[str, Any]:
        """返回检索引擎运行统计信息。"""


class TfidfLocalRetriever(BaseVectorRetriever):
    """线程安全轻量本地 TF-IDF + L2 归一化向量检索器（零重型模型依赖，适配 8GB 纯 CPU 离线运行）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._kb_ready = False
        self._kb_vectorizer: TfidfVectorizer | None = None
        self._kb_matrix: np.ndarray | None = None
        self._kb_meta: list[dict[str, Any]] = []
        self._user_tfidf_cache: OrderedDict[tuple[int, str, str], tuple[TfidfVectorizer, np.ndarray]] = OrderedDict()
        self._user_cache_max_entries = 128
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

    def invalidate_kb_index(self) -> None:
        """规则热重载后失效内存 TF-IDF 矩阵，确保下次检索按最新规则集重建。"""
        with self._lock:
            self._kb_ready = False
            self._kb_vectorizer = None
            self._kb_matrix = None
            self._kb_meta = []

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
        canonical_subj = normalize_subject_name(subject)
        covered_subjects = get_covered_subjects()
        enforce_same_subject = bool(canonical_subj and canonical_subj in covered_subjects)

        with self._lock:
            self._ensure_kb_index_locked()
            t0 = time.perf_counter()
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
        stmt = select(WrongQuestion).where(
            WrongQuestion.user_id == user_id,
            WrongQuestion.deleted_at.is_(None),
        )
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

        owner = db.get(User, user_id)
        owner_tid = get_user_tenant_id(owner) if owner is not None else "default"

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
            browse_hits = [_build_question_hit(row, 1.0, tenant_id=owner_tid) for row in ordered_rows[:top_k]]
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            with self._lock:
                self._total_queries += 1
                self._total_latency_ms += elapsed_ms
            return browse_hits, elapsed_ms

        candidate_rows = sorted(candidate_rows, key=lambda r: r.id)
        docs = [
            f"{r.subject} {r.stem_text} {r.answer_text} {r.note_text} {' '.join(t.name for t in r.tags)}"
            for r in candidate_rows
        ]
        corpus_fp = _build_corpus_fingerprint(candidate_rows, docs)
        scope_key = f"{subject or ''}|img={int(want_images_only)}|ex={exclude_question_id or 0}"
        cache_key = (user_id, scope_key, corpus_fp)

        search_query = " ".join(semantic_tokens) if (enable_intent_routing and semantic_tokens) else query
        try:
            with self._lock:
                cached = self._user_tfidf_cache.get(cache_key)
                if cached is not None:
                    self._user_tfidf_cache.move_to_end(cache_key)
            if cached is not None:
                vec, doc_mat = cached
            else:
                vec = TfidfVectorizer(
                    tokenizer=_tokenize_mixed,
                    token_pattern=None,
                    ngram_range=(1, 2),
                    sublinear_tf=True,
                    norm="l2",
                )
                doc_mat = vec.fit_transform(docs).toarray().astype(np.float32)
                with self._lock:
                    self._user_tfidf_cache[cache_key] = (vec, doc_mat)
                    self._user_tfidf_cache.move_to_end(cache_key)
                    while len(self._user_tfidf_cache) > self._user_cache_max_entries:
                        self._user_tfidf_cache.popitem(last=False)
            q_vec = vec.transform([search_query]).toarray().astype(np.float32)[0]
            scores = doc_mat @ q_vec
        except ValueError:
            scores = np.zeros(len(candidate_rows), dtype=np.float32)

        ranked: list[dict[str, Any]] = []
        for row, score in zip(candidate_rows, scores):
            s_val = float(score)
            if s_val < 0.05:
                continue
            ranked.append(_build_question_hit(row, round(min(s_val, 0.9999), 4), tenant_id=owner_tid))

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
                ranked.append(_build_question_hit(row, 0.15, tenant_id=owner_tid))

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


def _l2_normalize_matrix(vectors: list[list[float]]) -> np.ndarray:
    """将稠密向量列表转为 float32 矩阵并按行执行 L2 归一化，防止零向量除零。"""
    mat = np.asarray(vectors, dtype=np.float32)
    if mat.ndim != 2 or mat.shape[0] == 0 or mat.shape[1] == 0:
        raise ValueError("Embedding 向量矩阵维度无效")
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms = np.where(norms > 1e-12, norms, 1.0)
    return mat / norms


class OpenAICompatibleEmbeddingRetriever(BaseVectorRetriever):
    """可插拔在线稠密语义 Embedding 检索器（兼容 OpenAI /v1/embeddings，上游故障自动无缝回退 TF-IDF）。"""

    def __init__(
        self,
        fallback: TfidfLocalRetriever,
        api_base: str,
        api_key: str,
        model: str = "text-embedding-3-small",
        embed_fn: Callable[[list[str]], list[list[float]]] | None = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._fallback = fallback
        self._api_base = (api_base or "https://api.openai.com/v1").rstrip("/")
        self._api_key = (api_key or "").strip()
        self._model = (model or "text-embedding-3-small").strip()
        self._embed_fn = embed_fn
        self._timeout = timeout_seconds
        self._lock = threading.RLock()
        self._kb_matrix: np.ndarray | None = None
        self._kb_meta: list[dict[str, Any]] = []
        self._user_dense_cache: OrderedDict[tuple[int, str, str], np.ndarray] = OrderedDict()
        self._user_cache_max_entries = 64
        self._total_queries = 0
        self._total_latency_ms = 0.0
        self._fallback_count = 0

    def _embed_texts(self, texts: list[str]) -> np.ndarray:
        if self._embed_fn is not None:
            raw_vecs = self._embed_fn(texts)
            if len(raw_vecs) != len(texts):
                raise ValueError("自定义 embed_fn 返回向量条数与输入不一致")
            return _l2_normalize_matrix(raw_vecs)

        if not self._api_key:
            raise RuntimeError("未配置 EMBEDDING_API_KEY")

        from app.core.ssrf import build_safe_httpx_client, validate_outbound_url

        safe_base = validate_outbound_url(self._api_base, allow_localhost_in_dev=True)
        with build_safe_httpx_client(timeout=self._timeout) as client:
            resp = client.post(
                f"{safe_base}/embeddings",
                headers={"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"},
                json={"model": self._model, "input": texts},
            )
            resp.raise_for_status()
            data = resp.json().get("data") or []
        ordered = sorted(data, key=lambda x: int(x.get("index", 0)))
        vecs = [item["embedding"] for item in ordered]
        if len(vecs) != len(texts):
            raise ValueError("远端 Embedding API 返回向量条数与请求不一致")
        return _l2_normalize_matrix(vecs)

    def is_pure_browse_query(self, query: str, subject: str | None = None) -> bool:
        return self._fallback.is_pure_browse_query(query=query, subject=subject)

    def invalidate_kb_index(self) -> None:
        with self._lock:
            self._kb_matrix = None
            self._kb_meta = []

    def _build_kb_docs_and_meta(self) -> tuple[list[str], list[dict[str, Any]]]:
        docs: list[str] = []
        meta: list[dict[str, Any]] = []
        for rule in OFFLINE_KNOWLEDGE_RULES:
            docs.append(
                " ".join(
                    [
                        rule.subject,
                        rule.title,
                        " ".join(rule.keywords),
                        " ".join(rule.associated_knowledge),
                        rule.best_method_name,
                        rule.best_method_reason,
                    ]
                )
            )
            # 严格对齐 TfidfLocalRetriever.search_knowledge_rules 的返回字典契约
            meta.append(
                {
                    "source_type": "knowledge_rule",
                    "rule_id": rule.rule_id,
                    "subject": rule.subject,
                    "title": rule.title,
                    "best_method": rule.best_method_name,
                    "knowledge": list(rule.associated_knowledge[:4]),
                }
            )
        return docs, meta

    def _get_or_build_kb_snapshot(self) -> tuple[np.ndarray, list[dict[str, Any]]]:
        """双检锁构建知识库向量矩阵，网络 I/O 移至锁外执行避免阻塞并发查询与监控快照。"""
        with self._lock:
            if self._kb_matrix is not None:
                return self._kb_matrix, self._kb_meta
        docs, meta = self._build_kb_docs_and_meta()
        mat = self._embed_texts(docs)
        with self._lock:
            if self._kb_matrix is None:
                self._kb_matrix = mat
                self._kb_meta = meta
            return self._kb_matrix, self._kb_meta

    def search_knowledge_rules(
        self,
        query: str,
        subject: str | None = None,
        top_k: int = 3,
    ) -> tuple[list[dict[str, Any]], float]:
        t0 = time.perf_counter()
        try:
            kb_matrix, kb_meta = self._get_or_build_kb_snapshot()
            # 查询向量化在锁外执行，避免高并发场景下持锁阻塞网络 I/O
            q_mat = self._embed_texts([query or ""])
            if q_mat.shape[1] != kb_matrix.shape[1]:
                raise ValueError("查询向量与索引向量维度不一致")
            scores = (kb_matrix @ q_mat[0]).astype(np.float32)

            canonical_subj = normalize_subject_name(subject)
            covered_subjects = get_covered_subjects()
            enforce_same_subject = bool(canonical_subj and canonical_subj in covered_subjects)

            ranked: list[dict[str, Any]] = []
            for idx, raw_score in enumerate(scores):
                item = kb_meta[idx]
                if enforce_same_subject and item["subject"] != canonical_subj:
                    continue
                score = max(0.0, min(1.0, float(raw_score)))
                if score < MIN_KB_SCORE:
                    continue
                ranked.append({**item, "score": round(score, 4)})
            ranked.sort(key=lambda x: x["score"], reverse=True)
            elapsed = round((time.perf_counter() - t0) * 1000.0, 3)
            with self._lock:
                self._total_queries += 1
                self._total_latency_ms += elapsed
            return ranked[:top_k], elapsed
        except Exception as exc:
            logger.warning("在线 Embedding 检索失败，自动回退至本地 TF-IDF 检索器: %s", exc)
            with self._lock:
                self._fallback_count += 1
            return self._fallback.search_knowledge_rules(query=query, subject=subject, top_k=top_k)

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
        """在指定用户错题库中执行在线稠密语义 Embedding 检索（带语料指纹缓存，异常平滑回退本地 TF-IDF）。"""
        t0 = time.perf_counter()
        stmt = select(WrongQuestion).where(
            WrongQuestion.user_id == user_id,
            WrongQuestion.deleted_at.is_(None),
        )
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

        owner = db.get(User, user_id)
        owner_tid = get_user_tenant_id(owner) if owner is not None else "default"

        if enable_intent_routing and broad_browse and not semantic_tokens:
            ordered_rows = sorted(
                candidate_rows,
                key=lambda r: (r.created_at, r.id) if want_latest else (r.updated_at or r.created_at, r.id),
                reverse=True,
            )
            browse_hits = [_build_question_hit(row, 1.0, tenant_id=owner_tid) for row in ordered_rows[:top_k]]
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            with self._lock:
                self._total_queries += 1
                self._total_latency_ms += elapsed_ms
            return browse_hits, elapsed_ms

        candidate_rows = sorted(candidate_rows, key=lambda r: r.id)
        docs = [
            f"{r.subject} {r.stem_text} {r.answer_text} {r.note_text} {' '.join(t.name for t in r.tags)}"
            for r in candidate_rows
        ]
        corpus_fp = _build_corpus_fingerprint(candidate_rows, docs)
        scope_key = f"{subject or ''}|img={int(want_images_only)}|ex={exclude_question_id or 0}"
        cache_key = (user_id, scope_key, corpus_fp)
        search_query = " ".join(semantic_tokens) if (enable_intent_routing and semantic_tokens) else query

        try:
            with self._lock:
                doc_mat = self._user_dense_cache.get(cache_key)
                if doc_mat is not None:
                    self._user_dense_cache.move_to_end(cache_key)
            if doc_mat is None:
                doc_mat = self._embed_texts(docs)
                with self._lock:
                    self._user_dense_cache[cache_key] = doc_mat
                    self._user_dense_cache.move_to_end(cache_key)
                    while len(self._user_dense_cache) > self._user_cache_max_entries:
                        self._user_dense_cache.popitem(last=False)

            q_mat = self._embed_texts([search_query])
            if q_mat.shape[1] != doc_mat.shape[1]:
                raise ValueError("错题查询向量与索引向量维度不一致")
            scores = (doc_mat @ q_mat[0]).astype(np.float32)

            ranked: list[dict[str, Any]] = []
            for row, raw_score in zip(candidate_rows, scores):
                s_val = max(0.0, min(1.0, float(raw_score)))
                if s_val < 0.05:
                    continue
                ranked.append(_build_question_hit(row, round(min(s_val, 0.9999), 4), tenant_id=owner_tid))

            if enable_intent_routing and not ranked and (subject is not None or broad_browse):
                fallback_rows = sorted(
                    candidate_rows,
                    key=lambda r: (r.created_at, r.id) if want_latest else (r.wrong_count, r.updated_at or r.created_at, r.id),
                    reverse=True,
                )[:top_k]
                for row in fallback_rows:
                    ranked.append(_build_question_hit(row, 0.15, tenant_id=owner_tid))

            ranked.sort(key=lambda x: x["score"], reverse=True)
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            with self._lock:
                self._total_queries += 1
                self._total_latency_ms += elapsed_ms
            return ranked[:top_k], elapsed_ms
        except Exception as exc:
            logger.warning("在线 Embedding 错题检索失败，自动回退至本地 TF-IDF 检索器: %s", exc)
            with self._lock:
                self._fallback_count += 1
            return self._fallback.search_user_questions(
                db=db,
                user_id=user_id,
                query=query,
                subject=subject,
                exclude_question_id=exclude_question_id,
                top_k=top_k,
                enable_intent_routing=enable_intent_routing,
            )

    def stats(self) -> dict[str, Any]:
        with self._lock:
            dim = int(self._kb_matrix.shape[1]) if self._kb_matrix is not None else 0
            avg_ms = round(self._total_latency_ms / self._total_queries, 3) if self._total_queries > 0 else 0.0
            return {
                "engine": "openai_compatible_embedding",
                "model": self._model,
                "indexed_kb_docs": len(self._kb_meta),
                "vector_dim": dim,
                "total_queries": self._total_queries,
                "avg_latency_ms": avg_ms,
                "fallback_count": self._fallback_count,
            }


# 兼容历史类名与单例导出
LocalVectorIndex = TfidfLocalRetriever
local_vector_index = TfidfLocalRetriever()


def compute_persistent_embedding(text: str, dim: int = 256) -> list[float]:
    """基于分词与确定性符号哈希投影生成 L2 归一化固定维度语义向量（零重型模型依赖兜底编码器）。"""
    vec = np.zeros(dim, dtype=np.float32)
    tokens = _tokenize_mixed(text)
    if not tokens:
        return vec.tolist()

    # 1-gram + 2-gram 特征同时投影，兼顾精确词项与局部短语顺序
    features: list[str] = list(tokens)
    for i in range(len(tokens) - 1):
        features.append(f"{tokens[i]}_{tokens[i + 1]}")

    for feat in features:
        digest = hashlib.blake2b(feat.encode("utf-8", errors="ignore"), digest_size=8).digest()
        val = int.from_bytes(digest, "big")
        bucket = val % dim
        sign = 1.0 if ((val >> 32) & 1) == 0 else -1.0
        weight = 1.2 if "_" in feat else 1.0
        vec[bucket] += sign * weight

    norm = float(np.linalg.norm(vec))
    if norm > 1e-12:
        vec /= norm
    return [round(float(x), 6) for x in vec.tolist()]


@lru_cache(maxsize=16)
def _get_projection_matrix(in_dim: int, out_dim: int) -> np.ndarray:
    """生成确定性 Johnson-Lindenstrauss 随机正交近似投影矩阵，将高维稠密句向量无状态压缩至目标表维度并保持余弦几何关系。"""
    rng = np.random.default_rng(seed=(in_dim * 10007 + out_dim * 97) & 0xFFFFFFFF)
    mat = rng.normal(loc=0.0, scale=1.0 / math.sqrt(out_dim), size=(in_dim, out_dim)).astype(np.float32)
    return mat


def _normalize_to_fixed_dim(vec: np.ndarray, dim: int) -> list[float]:
    """将任意维度稠密浮点向量安全投影并 L2 归一化为固定长度列表（供 pgvector vector(256) HNSW 持久化检索）。"""
    arr = np.asarray(vec, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        return [0.0] * dim
    arr = np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0)
    if arr.size > dim:
        proj = _get_projection_matrix(int(arr.size), dim)
        arr = arr @ proj
    elif arr.size < dim:
        padded = np.zeros(dim, dtype=np.float32)
        padded[: arr.size] = arr
        arr = padded
    norm = float(np.linalg.norm(arr))
    if norm > 1e-12:
        arr = arr / norm
    return [round(float(x), 6) for x in arr.tolist()]


class BasePersistentEncoder(ABC):
    """持久化向量编码器统一抽象：屏蔽在线稠密 Embedding、本地 ONNX 稠密模型与哈希兜底差异。"""

    provider_name: str = "hash"
    model_id: str = "hash-blake2b-256"

    @abstractmethod
    def encode(self, text: str) -> list[float]:
        """将单条文本编码为固定长度 L2 归一化向量。"""


class HashProjectionEncoder(BasePersistentEncoder):
    """零外部依赖兜底编码器（仅在未配置在线 Embedding 且未放置本地 ONNX 模型时使用）。"""

    def __init__(self, dim: int = 256) -> None:
        self._dim = dim
        self.provider_name = "hash"
        self.model_id = f"hash-blake2b-{dim}"

    def encode(self, text: str) -> list[float]:
        return compute_persistent_embedding(text, dim=self._dim)


class OpenAiPersistentEncoder(BasePersistentEncoder):
    """在线 OpenAI-Compatible 稠密语义 Embedding 编码器：将真实语义向量落库 pgvector。"""

    def __init__(
        self,
        api_base: str,
        api_key: str,
        model: str = "text-embedding-3-small",
        dim: int = 256,
        timeout_seconds: float = 12.0,
    ) -> None:
        self._api_base = (api_base or "https://api.openai.com/v1").rstrip("/")
        self._api_key = api_key
        self._model = model
        self._dim = dim
        self._timeout = timeout_seconds
        self.provider_name = "openai"
        self.model_id = f"openai:{model}"

    def _request_remote_embeddings(self, texts: list[str]) -> np.ndarray:
        from app.core.ssrf import validate_outbound_base_url

        safe_base = validate_outbound_base_url(self._api_base, purpose="Embedding API base_url")
        url = f"{safe_base}/embeddings"
        headers = {"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"}
        payload: dict[str, Any] = {"model": self._model, "input": texts}
        with httpx.Client(timeout=self._timeout, follow_redirects=False) as client:
            resp = client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
        items = sorted(data.get("data") or [], key=lambda x: int(x.get("index", 0)))
        if len(items) != len(texts):
            raise ValueError("Embedding 接口返回向量条数与输入不匹配")
        return np.asarray([item["embedding"] for item in items], dtype=np.float32)

    def encode(self, text: str) -> list[float]:
        cleaned = (text or "").strip()
        if not cleaned:
            return [0.0] * self._dim
        mat = self._request_remote_embeddings([cleaned])
        return _normalize_to_fixed_dim(mat[0], dim=self._dim)


class OnnxLocalDenseEncoder(BasePersistentEncoder):
    """轻量本地 ONNX 稠密中文语义编码器（零 PyTorch 依赖，支持 bge-small-zh-v1.5 等 BERT/BGE ONNX 模型）。"""

    def __init__(
        self,
        model_dir: Any,
        model_name: str = "bge-small-zh-v1.5",
        dim: int = 256,
        max_length: int = 128,
        session: Any = None,
    ) -> None:
        from pathlib import Path

        self._model_dir = Path(model_dir)
        self._dim = dim
        self._max_length = max_length
        self.provider_name = "onnx"
        self.model_id = f"onnx:{model_name}"
        self._vocab = self._load_vocab(self._model_dir / "vocab.txt")
        self._cls_id = self._vocab.get("[CLS]", 101)
        self._sep_id = self._vocab.get("[SEP]", 102)
        self._unk_id = self._vocab.get("[UNK]", 100)
        self._pad_id = self._vocab.get("[PAD]", 0)
        if session is not None:
            self._session = session
        else:
            import onnxruntime as ort

            onnx_path = self._model_dir / "model.onnx"
            if not onnx_path.is_file():
                raise FileNotFoundError(f"本地 ONNX 语义模型文件不存在: {onnx_path}")
            self._session = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
        self._input_names = {inp.name for inp in self._session.get_inputs()}

    @staticmethod
    def _load_vocab(vocab_path: Any) -> dict[str, int]:
        from pathlib import Path

        p = Path(vocab_path)
        if not p.is_file():
            raise FileNotFoundError(f"本地 ONNX 词表文件不存在: {p}")
        vocab: dict[str, int] = {}
        for idx, line in enumerate(p.read_text(encoding="utf-8").splitlines()):
            tok = line.strip()
            if tok and tok not in vocab:
                vocab[tok] = idx
        return vocab

    def _wordpiece_encode(self, text: str) -> tuple[np.ndarray, np.ndarray]:
        """纯 Python 轻量 BERT/BGE WordPiece 分词器：中文按字切分，英文按最长前缀子词匹配。"""
        ids: list[int] = [self._cls_id]
        lower_text = (text or "").lower()
        buf: list[str] = []

        def _flush_ascii_word() -> None:
            if not buf:
                return
            word = "".join(buf)
            buf.clear()
            start = 0
            while start < len(word):
                end = len(word)
                matched_id: int | None = None
                while start < end:
                    sub = word[start:end] if start == 0 else f"##{word[start:end]}"
                    if sub in self._vocab:
                        matched_id = self._vocab[sub]
                        break
                    end -= 1
                if matched_id is None:
                    ids.append(self._unk_id)
                    break
                ids.append(matched_id)
                start = end

        for ch in lower_text:
            if len(ids) >= self._max_length - 1:
                break
            if ch.isspace():
                _flush_ascii_word()
            elif ("\u4e00" <= ch <= "\u9fff") or (not ch.isalnum()):
                _flush_ascii_word()
                if len(ids) < self._max_length - 1:
                    ids.append(self._vocab.get(ch, self._unk_id))
            else:
                buf.append(ch)
        _flush_ascii_word()
        ids = ids[: self._max_length - 1]
        ids.append(self._sep_id)
        input_ids = np.asarray([ids], dtype=np.int64)
        attention_mask = np.ones_like(input_ids, dtype=np.int64)
        return input_ids, attention_mask

    def encode(self, text: str) -> list[float]:
        cleaned = (text or "").strip()
        if not cleaned:
            return [0.0] * self._dim
        input_ids, attention_mask = self._wordpiece_encode(cleaned)
        feed: dict[str, Any] = {"input_ids": input_ids}
        if "attention_mask" in self._input_names:
            feed["attention_mask"] = attention_mask
        if "token_type_ids" in self._input_names:
            feed["token_type_ids"] = np.zeros_like(input_ids, dtype=np.int64)
        outputs = self._session.run(None, feed)
        hidden = np.asarray(outputs[0], dtype=np.float32)
        if hidden.ndim == 3:
            # attention_mask 加权 mean pooling（兼容 BGE / E5 / MiniLM 常规导出模型）
            mask_f = attention_mask[:, :, None].astype(np.float32)
            pooled = (hidden * mask_f).sum(axis=1) / np.maximum(mask_f.sum(axis=1), 1e-6)
            vec = pooled[0]
        elif hidden.ndim == 2:
            vec = hidden[0]
        else:
            vec = hidden.reshape(-1)
        return _normalize_to_fixed_dim(vec, dim=self._dim)


@lru_cache(maxsize=4)
def _build_cached_persistent_encoder(
    provider: str,
    api_base: str,
    api_key: str,
    api_model: str,
    onnx_dir: str,
    onnx_model_name: str,
    dim: int,
) -> BasePersistentEncoder:
    from pathlib import Path

    if provider in {"auto", "openai"} and api_key:
        return OpenAiPersistentEncoder(api_base=api_base, api_key=api_key, model=api_model, dim=dim)
    if provider in {"auto", "onnx"} and onnx_dir:
        model_path = Path(onnx_dir)
        if (model_path / "model.onnx").is_file() and (model_path / "vocab.txt").is_file():
            try:
                return OnnxLocalDenseEncoder(model_dir=model_path, model_name=onnx_model_name, dim=dim)
            except Exception as exc:
                logger.warning("初始化本地 ONNX 稠密语义编码器失败，将降级至哈希投影: %s", exc)
    return HashProjectionEncoder(dim=dim)


def get_persistent_encoder() -> BasePersistentEncoder:
    """获取当前启用的持久化向量编码器：避免在 auto 模式下隐式复用对话模型 LLM_API_KEY 触发外网阻塞。"""
    from app.models.question_embedding import EMBEDDING_DIM

    settings = get_settings()
    raw_provider = (settings.EMBEDDING_PROVIDER or "auto").strip().lower()
    # 当仅启用本地 TF-IDF 检索且未显式指定外部编码器时，直接走零网络哈希编码，绝不在保存错题时阻塞外网请求
    if raw_provider == "auto" and (settings.RETRIEVER_BACKEND or "tfidf").strip().lower() == "tfidf":
        effective_api_key = ""
        effective_api_base = ""
    elif raw_provider == "openai":
        effective_api_key = settings.EMBEDDING_API_KEY or settings.LLM_API_KEY
        effective_api_base = settings.EMBEDDING_API_BASE or settings.LLM_API_BASE
    else:
        # auto 模式仅采信显式配置的 EMBEDDING_API_KEY，绝不拿纯聊天模型 LLM_API_KEY 盲打 /embeddings
        effective_api_key = settings.EMBEDDING_API_KEY
        effective_api_base = settings.EMBEDDING_API_BASE or settings.LLM_API_BASE

    return _build_cached_persistent_encoder(
        provider=raw_provider,
        api_base=effective_api_base,
        api_key=effective_api_key,
        api_model=settings.EMBEDDING_MODEL,
        onnx_dir=settings.LOCAL_EMBEDDING_ONNX_DIR,
        onnx_model_name=settings.LOCAL_EMBEDDING_MODEL_NAME,
        dim=EMBEDDING_DIM,
    )


def _format_question_embedding_text(question: WrongQuestion) -> str:
    tag_text = " ".join(t.name for t in (question.tags or []))
    return f"{question.subject} {question.stem_text} {question.answer_text} {question.note_text} {tag_text}"


def sync_question_embedding(db: Session, question: WrongQuestion) -> bool:
    """将单道错题语义向量同步写入持久化 question_embeddings 表；返回 True 表示使用目标编码器，False 表示降级哈希。"""
    from sqlalchemy import text as sa_text

    from app.models.question_embedding import EMBEDDING_DIM, QuestionEmbedding

    encoder = get_persistent_encoder()
    text_body = _format_question_embedding_text(question)
    used_primary = True
    try:
        vec = encoder.encode(text_body)
        model_id = encoder.model_id
    except Exception as exc:
        used_primary = False
        logger.warning("稠密语义编码器写入失败（provider=%s），降级哈希投影写库: %s", encoder.provider_name, exc)
        fallback = HashProjectionEncoder(dim=EMBEDDING_DIM)
        vec = fallback.encode(text_body)
        model_id = fallback.model_id

    row = db.get(QuestionEmbedding, question.id)
    if row is None:
        row = QuestionEmbedding(
            question_id=question.id,
            user_id=question.user_id,
            subject=question.subject,
            dim=EMBEDDING_DIM,
            embedding_model=model_id,
        )
        row.set_vector(vec)
        db.add(row)
    else:
        row.user_id = question.user_id
        row.subject = question.subject
        row.embedding_model = model_id
        row.set_vector(vec)
    db.flush()

    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        vec_literal = "[" + ",".join(f"{x:.6f}" for x in vec) + "]"
        try:
            # 使用 SAVEPOINT 保护 PG 双写，异常时仅回滚子事务，避免外层主事务进入 aborted 状态
            with db.begin_nested():
                db.execute(
                    sa_text("UPDATE question_embeddings SET embedding_vec = CAST(:v AS vector) WHERE question_id = :qid"),
                    {"v": vec_literal, "qid": question.id},
                )
        except Exception as exc:
            logger.warning("同步 PostgreSQL pgvector 列失败（已保留 JSON 向量）: %s", exc)
    return used_primary


class PgVectorPersistentRetriever(BaseVectorRetriever):
    """商业级持久化向量检索器：PostgreSQL 使用 pgvector HNSW 原生余弦检索，SQLite 读取持久化向量表。"""

    def __init__(self, fallback: TfidfLocalRetriever) -> None:
        self._fallback = fallback
        self._lock = threading.RLock()
        self._total_queries = 0
        self._total_latency_ms = 0.0

    def is_pure_browse_query(self, query: str, subject: str | None = None) -> bool:
        return self._fallback.is_pure_browse_query(query=query, subject=subject)

    def invalidate_kb_index(self) -> None:
        self._fallback.invalidate_kb_index()

    def search_knowledge_rules(
        self,
        query: str,
        subject: str | None = None,
        top_k: int = 3,
    ) -> tuple[list[dict[str, Any]], float]:
        return self._fallback.search_knowledge_rules(query=query, subject=subject, top_k=top_k)

    def _backfill_missing_embeddings(self, db: Session, user_id: int, subject: str | None) -> None:
        from sqlalchemy import or_
        from sqlalchemy.exc import IntegrityError

        from app.models.question_embedding import QuestionEmbedding

        target_model = get_persistent_encoder().model_id
        stmt = (
            select(WrongQuestion)
            .outerjoin(QuestionEmbedding, QuestionEmbedding.question_id == WrongQuestion.id)
            .where(
                WrongQuestion.user_id == user_id,
                WrongQuestion.deleted_at.is_(None),
                or_(
                    QuestionEmbedding.question_id.is_(None),
                    QuestionEmbedding.embedding_model != target_model,
                ),
            )
        )
        if subject:
            stmt = stmt.where(WrongQuestion.subject.in_(get_subject_aliases(subject)))
        missing = list(db.scalars(stmt).all())
        if not missing:
            return
        for q in missing:
            try:
                with db.begin_nested():
                    used_primary = sync_question_embedding(db, q)
                if not used_primary:
                    # 外部稠密编码器不可用时立即中止本轮剩余回填，避免 N 道错题串行打超时引发风暴
                    logger.warning("外部编码器本轮不可用，提前中止剩余 %s 条错题回填以避免阻塞", len(missing))
                    break
            except IntegrityError:
                # 并发首次检索同一用户时若已被其他请求回填，幂等忽略主键冲突
                continue
        db.commit()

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
        """从持久化 question_embeddings 执行跨实例共享检索（PG 走 pgvector HNSW `<=>`，SQLite 走持久化向量表）。"""
        from sqlalchemy import text as sa_text

        from app.models.question_embedding import EMBEDDING_DIM, QuestionEmbedding

        t0 = time.perf_counter()
        if not (query or "").strip():
            return [], 0.0

        # 纯泛浏览请求沿用语义意图直通，避免按相似度误排最新/带图题
        if enable_intent_routing and self.is_pure_browse_query(query, subject=subject):
            return self._fallback.search_user_questions(
                db=db,
                user_id=user_id,
                query=query,
                subject=subject,
                exclude_question_id=exclude_question_id,
                top_k=top_k,
                enable_intent_routing=True,
            )

        self._backfill_missing_embeddings(db, user_id, subject)

        want_images_only = enable_intent_routing and any(kw in query for kw in _IMAGE_ONLY_KEYWORDS)
        semantic_tokens = (
            _extract_semantic_tokens(query, subject=subject, want_images_only=want_images_only)
            if enable_intent_routing
            else []
        )
        search_query = " ".join(semantic_tokens) if semantic_tokens else query

        encoder = get_persistent_encoder()
        try:
            q_vec_list = encoder.encode(search_query)
        except Exception as exc:
            logger.warning("持久化查询编码失败（provider=%s），降级 TF-IDF 检索: %s", encoder.provider_name, exc)
            return self._fallback.search_user_questions(
                db=db,
                user_id=user_id,
                query=query,
                subject=subject,
                exclude_question_id=exclude_question_id,
                top_k=top_k,
                enable_intent_routing=enable_intent_routing,
            )
        q_vec = np.asarray(q_vec_list, dtype=np.float32)

        owner = db.get(User, user_id)
        owner_tid = get_user_tenant_id(owner) if owner is not None else "default"

        bind = db.get_bind()
        ranked: list[dict[str, Any]] = []

        target_model_id = encoder.model_id
        if bind is not None and bind.dialect.name == "postgresql":
            vec_literal = "[" + ",".join(f"{x:.6f}" for x in q_vec_list) + "]"
            sql_parts = [
                "SELECT qe.question_id, 1.0 - (qe.embedding_vec <=> CAST(:qvec AS vector)) AS sim "
                "FROM question_embeddings qe "
                "JOIN wrong_questions wq ON wq.id = qe.question_id "
                "WHERE qe.user_id = :uid AND wq.deleted_at IS NULL "
                "AND qe.embedding_vec IS NOT NULL AND qe.embedding_model = :emodel"
            ]
            params: dict[str, Any] = {
                "qvec": vec_literal,
                "uid": user_id,
                "emodel": target_model_id,
                "lim": max(top_k * 3, 10),
            }
            if subject:
                aliases = list(get_subject_aliases(subject))
                sql_parts.append("AND qe.subject = ANY(:subjs)")
                params["subjs"] = aliases
            if exclude_question_id is not None:
                sql_parts.append("AND qe.question_id != :exid")
                params["exid"] = exclude_question_id
            if want_images_only:
                sql_parts.append("AND wq.source_img_url IS NOT NULL AND wq.source_img_url != ''")
            sql_parts.append("ORDER BY qe.embedding_vec <=> CAST(:qvec AS vector) ASC LIMIT :lim")
            rows_sim = db.execute(sa_text(" ".join(sql_parts)), params).all()
            if rows_sim:
                hit_ids = [int(r[0]) for r in rows_sim]
                q_map = {q.id: q for q in db.scalars(select(WrongQuestion).where(WrongQuestion.id.in_(hit_ids))).all()}
                for qid, sim in rows_sim:
                    q_obj = q_map.get(int(qid))
                    raw_f = float(sim) if sim is not None else 0.0
                    if not math.isfinite(raw_f):
                        continue
                    score = max(0.0, min(0.9999, raw_f))
                    if q_obj is not None and score >= 0.05:
                        ranked.append(_build_question_hit(q_obj, round(score, 4), tenant_id=owner_tid))
        else:
            stmt = (
                select(QuestionEmbedding, WrongQuestion)
                .join(WrongQuestion, WrongQuestion.id == QuestionEmbedding.question_id)
                .where(
                    QuestionEmbedding.user_id == user_id,
                    QuestionEmbedding.embedding_model == target_model_id,
                    WrongQuestion.deleted_at.is_(None),
                )
            )
            if subject:
                stmt = stmt.where(QuestionEmbedding.subject.in_(get_subject_aliases(subject)))
            if exclude_question_id is not None:
                stmt = stmt.where(QuestionEmbedding.question_id != exclude_question_id)
            if want_images_only:
                stmt = stmt.where(WrongQuestion.source_img_url.is_not(None), WrongQuestion.source_img_url != "")

            pairs = list(db.execute(stmt).all())
            if pairs:
                mat_rows: list[list[float]] = []
                valid_qs: list[WrongQuestion] = []
                for emb_row, q_obj in pairs:
                    v = emb_row.get_vector()
                    if len(v) == EMBEDDING_DIM:
                        mat_rows.append(v)
                        valid_qs.append(q_obj)
                if mat_rows:
                    doc_mat = np.asarray(mat_rows, dtype=np.float32)
                    scores = doc_mat @ q_vec
                    for q_obj, raw_s in zip(valid_qs, scores):
                        s_val = max(0.0, min(0.9999, float(raw_s)))
                        if s_val >= 0.05:
                            ranked.append(_build_question_hit(q_obj, round(s_val, 4), tenant_id=owner_tid))

        if not ranked:
            return self._fallback.search_user_questions(
                db=db,
                user_id=user_id,
                query=query,
                subject=subject,
                exclude_question_id=exclude_question_id,
                top_k=top_k,
                enable_intent_routing=enable_intent_routing,
            )

        ranked.sort(key=lambda x: x["score"], reverse=True)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        with self._lock:
            self._total_queries += 1
            self._total_latency_ms += elapsed_ms
        return ranked[:top_k], elapsed_ms

    def stats(self) -> dict[str, Any]:
        with self._lock:
            avg_ms = round(self._total_latency_ms / self._total_queries, 3) if self._total_queries > 0 else 0.0
            kb_stats = self._fallback.stats()
            encoder = get_persistent_encoder()
            return {
                "engine": "pgvector_persistent",
                "embedding_provider": encoder.provider_name,
                "embedding_model": encoder.model_id,
                "indexed_kb_docs": kb_stats["indexed_kb_docs"],
                "vector_dim": 256,
                "total_queries": self._total_queries,
                "avg_latency_ms": avg_ms,
            }


@lru_cache(maxsize=4)
def _build_cached_retriever(backend: str, api_base: str, api_key: str, model: str) -> BaseVectorRetriever:
    if backend == "pgvector":
        return PgVectorPersistentRetriever(fallback=local_vector_index)
    if backend == "openai_embedding" and api_key:
        return OpenAICompatibleEmbeddingRetriever(
            fallback=local_vector_index,
            api_base=api_base,
            api_key=api_key,
            model=model,
        )
    return local_vector_index


def get_retriever() -> BaseVectorRetriever:
    """检索策略工厂：按当前有效配置自动返回本地 TF-IDF、持久化 pgvector 或在线稠密语义 Embedding 检索器。"""
    settings = get_settings()
    return _build_cached_retriever(
        settings.RETRIEVER_BACKEND,
        settings.EMBEDDING_API_BASE or settings.LLM_API_BASE,
        settings.EMBEDDING_API_KEY or settings.LLM_API_KEY,
        settings.EMBEDDING_MODEL,
    )


def _invalidate_all_retrievers() -> None:
    local_vector_index.invalidate_kb_index()
    try:
        cur = get_retriever()
        if cur is not local_vector_index:
            cur.invalidate_kb_index()
    except Exception:
        pass
    _build_cached_retriever.cache_clear()
    _build_cached_persistent_encoder.cache_clear()


register_rules_reload_hook(_invalidate_all_retrievers)
