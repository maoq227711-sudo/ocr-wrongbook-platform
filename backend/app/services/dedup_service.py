"""错题文本规范化清洗与查重服务（jieba 分词 + TF-IDF 余弦相似度 + 字符序列兜底）。"""

import difflib
import re

import jieba
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import sign_file_url
from app.core.tenant import get_user_tenant_id
from app.models.question import WrongQuestion
from app.models.user import User

# 关闭 jieba 冗余控制台日志
jieba.setLogLevel(20)


def normalize_stem(text: str) -> str:
    """仅去除明确的开头题号（如 '1.'、'（2）'、'[3]'）与标点空白，避免误删 '3x+5=0' 等数学表达式首数字。"""
    if not text:
        return ""
    cleaned = re.sub(r"^\s*(?:[\(（\[]\d+[\)）\]]|\d+[\.、．])\s*", "", text.strip())
    cleaned = re.sub(r"[^\w\u4e00-\u9fff]+", "", cleaned)
    return cleaned.lower()


def _tokenize_cn_en(text: str) -> str:
    """对中英文混合题干进行分词并空格拼接，供 TF-IDF 向量化。"""
    tokens = [tok.strip() for tok in jieba.lcut(text) if tok.strip()]
    return " ".join(tokens)


def find_similar_questions(
    db: Session,
    user_id: int,
    subject: str,
    stem_text: str,
    exclude_question_id: int | None = None,
    threshold: float = 0.85,
    top_k: int = 5,
) -> list[dict]:
    """查询同用户同科目下与当前题干相似度达到阈值的历史错题列表。"""
    norm_query = normalize_stem(stem_text)
    if len(norm_query) < 4:
        return []

    stmt = select(WrongQuestion).where(
        WrongQuestion.user_id == user_id,
        WrongQuestion.subject == subject.strip(),
        WrongQuestion.deleted_at.is_(None),
    )
    if exclude_question_id is not None:
        stmt = stmt.where(WrongQuestion.id != exclude_question_id)

    candidates = list(db.scalars(stmt).all())
    if not candidates:
        return []

    # 准备 TF-IDF 语料：第 0 条为待查题干，其余为候选历史错题
    cand_norms = [c.normalized_stem or normalize_stem(c.stem_text) for c in candidates]
    corpus = [_tokenize_cn_en(norm_query), *[_tokenize_cn_en(n) for n in cand_norms]]

    tfidf_scores: list[float] = [0.0] * len(candidates)
    try:
        vectorizer = TfidfVectorizer(token_pattern=r"(?u)\b\w+\b")
        matrix = vectorizer.fit_transform(corpus)
        sims = cosine_similarity(matrix[0:1], matrix[1:]).flatten()
        tfidf_scores = [float(s) for s in sims]
    except ValueError:
        # 极端短文本导致空词表时回退纯字符序列比对
        tfidf_scores = [0.0] * len(candidates)

    owner = db.get(User, user_id)
    owner_tid = get_user_tenant_id(owner) if owner is not None else "default"
    matches: list[dict] = []
    for idx, cand in enumerate(candidates):
        cand_norm = cand_norms[idx]
        if not cand_norm:
            continue
        seq_ratio = difflib.SequenceMatcher(None, norm_query, cand_norm).ratio()
        # 兼顾语义词项重合（TF-IDF）与字序重合（SequenceMatcher），避免语料极小时漏判
        score = max(tfidf_scores[idx], seq_ratio)
        if score >= threshold:
            matches.append(
                {
                    "id": cand.id,
                    "subject": cand.subject,
                    "question_type": cand.question_type,
                    "stem_text": cand.stem_text,
                    "answer_text": cand.answer_text,
                    "error_reason": cand.error_reason,
                    "source_img_url": sign_file_url(
                        cand.source_img_url,
                        tenant_id=owner_tid,
                        user_id=cand.user_id,
                    ),
                    "has_image": bool(cand.source_img_url),
                    "wrong_count": cand.wrong_count,
                    "mastery_level": cand.mastery_level,
                    "tags": [t.name for t in cand.tags],
                    "similarity": round(float(score), 4),
                }
            )

    matches.sort(key=lambda item: item["similarity"], reverse=True)
    return matches[:top_k]
