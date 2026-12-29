"""幂等演示数据初始化脚本（seed.py）：预置演示账号、学科树形知识点与示例错题。"""

import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

# 确保可直接通过 `python scripts/seed.py` 运行
BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlalchemy import select  # noqa: E402

from app.core.security import hash_password  # noqa: E402
from app.core.tenant import pg_worker_bypass_context  # noqa: E402
from app.core.time_utils import utcnow_naive  # noqa: E402
from app.infra.database import SessionLocal  # noqa: E402
from app.models import Base, KnowledgeTag, ReviewLog, User, WrongQuestion  # noqa: E402
from app.infra.database import engine  # noqa: E402


def _normalize_stem(text: str) -> str:
    """与查重服务一致的轻量题干清洗函数，用于初始化预置错题。"""
    cleaned = re.sub(r"^\s*[\(（]?\d+[\)）\.、．]?\s*", "", text)
    cleaned = re.sub(r"[^\w\u4e00-\u9fff]+", "", cleaned)
    return cleaned.lower()


def seed_all() -> None:
    """幂等写入演示账号、学科树形标签、示例错题与近 14 天复习记录。"""
    Base.metadata.create_all(bind=engine)

    with SessionLocal() as db, pg_worker_bypass_context(db):
        # 1. 演示账号（学生 / 教师 / 管理员）
        demo_users = [
            ("student1", "123456", "林晓明（演示学生）", "student"),
            ("teacher1", "123456", "王建国（演示教师）", "teacher"),
            ("admin", "123456", "系统管理员", "admin"),
        ]
        user_map: dict[str, User] = {}
        for username, pwd, display_name, role in demo_users:
            user = db.scalar(select(User).where(User.username == username))
            if user is None:
                user = User(
                    username=username,
                    password_hash=hash_password(pwd),
                    display_name=display_name,
                    role=role,
                )
                db.add(user)
                db.flush()
            user_map[username] = user

        # 2. 学科与树形知识点标签
        tag_hierarchy: dict[str, dict[str, list[str]]] = {
            "高等数学": {
                "极限与连续": ["洛必达法则", "等价无穷小替换"],
                "导数与微分": ["隐函数求导", "中值定理"],
                "不定积分": ["分部积分法", "换元积分法"],
            },
            "大学物理": {
                "力学": ["动量守恒", "刚体转动"],
                "电磁学": ["高斯定理", "法拉第电磁感应"],
            },
            "数据结构": {
                "线性表": ["链表反转", "栈与队列"],
                "二叉树": ["前中后序遍历", "平衡二叉树"],
                "图论": ["最短路径 Dijkstra", "拓扑排序"],
            },
            "英语": {
                "阅读理解": ["推理判断题", "词义猜测题"],
                "完形填空": ["固定搭配", "逻辑衔接"],
            },
        }

        tag_lookup: dict[tuple[str, str], KnowledgeTag] = {}
        for subject, chapters in tag_hierarchy.items():
            for chapter_name, leaf_names in chapters.items():
                parent = db.scalar(
                    select(KnowledgeTag).where(
                        KnowledgeTag.subject == subject,
                        KnowledgeTag.name == chapter_name,
                        KnowledgeTag.parent_id.is_(None),
                    )
                )
                if parent is None:
                    parent = KnowledgeTag(subject=subject, name=chapter_name, parent_id=None)
                    db.add(parent)
                    db.flush()
                tag_lookup[(subject, chapter_name)] = parent

                for leaf_name in leaf_names:
                    leaf = db.scalar(
                        select(KnowledgeTag).where(
                            KnowledgeTag.subject == subject,
                            KnowledgeTag.name == leaf_name,
                            KnowledgeTag.parent_id == parent.id,
                        )
                    )
                    if leaf is None:
                        leaf = KnowledgeTag(subject=subject, name=leaf_name, parent_id=parent.id)
                        db.add(leaf)
                        db.flush()
                    tag_lookup[(subject, leaf_name)] = leaf

        # 3. 为演示学生 student1 预置 8 道涵盖多学科与 LaTeX 公式的示例错题（幂等检查）
        student = user_map["student1"]
        existing_count = len(db.scalars(select(WrongQuestion).where(WrongQuestion.user_id == student.id)).all())
        if existing_count == 0:
            now = utcnow_naive()
            sample_questions = [
                {
                    "subject": "高等数学",
                    "question_type": "calculation",
                    "stem_text": "求极限：$\\lim_{x \\to 0} \\frac{\\sin x - x}{x^3}$。",
                    "answer_text": "使用洛必达法则两次（或泰勒展开 $\\sin x = x - \\frac{x^3}{6} + o(x^3)$），可得极限值为 $-\\frac{1}{6}$。",
                    "error_reason": "concept_unclear",
                    "note_text": "注意加减法中不能随意直接做等价无穷小替换，优先用泰勒展开！",
                    "tags": ["极限与连续", "洛必达法则"],
                    "mastery_level": 2,
                    "wrong_count": 3,
                    "review_stage": 1,
                    "next_review_at": now - timedelta(hours=3),
                    "created_offset_days": 12,
                },
                {
                    "subject": "高等数学",
                    "question_type": "calculation",
                    "stem_text": "计算不定积分：$\\int x e^x \\, dx$。",
                    "answer_text": "令 $u=x, dv=e^x dx$，由分部积分公式得 $xe^x - \\int e^x dx = (x-1)e^x + C$。",
                    "error_reason": "calculation_error",
                    "note_text": "最后漏写积分常数 $C$，且分部积分负号容易算反。",
                    "tags": ["不定积分", "分部积分法"],
                    "mastery_level": 3,
                    "wrong_count": 2,
                    "review_stage": 2,
                    "next_review_at": now - timedelta(hours=1),
                    "created_offset_days": 9,
                },
                {
                    "subject": "数据结构",
                    "question_type": "single_choice",
                    "stem_text": "若一棵非空二叉树的前序遍历序列与中序遍历序列完全相同，则该二叉树满足：\nA. 所有节点均无左孩子\nB. 所有节点均无右孩子\nC. 是一棵完全二叉树\nD. 根节点无右子树",
                    "answer_text": "正确答案：A。前序为“根左右”，中序为“左根右”，两者完全一致说明任意节点均不存在左子树。",
                    "error_reason": "misread_question",
                    "note_text": "审题把前序和后序看混了，画 3 个节点手推最稳妥。",
                    "tags": ["二叉树", "前中后序遍历"],
                    "mastery_level": 2,
                    "wrong_count": 4,
                    "review_stage": 0,
                    "next_review_at": now - timedelta(minutes=30),
                    "created_offset_days": 7,
                },
                {
                    "subject": "数据结构",
                    "question_type": "single_choice",
                    "stem_text": "关于 Dijkstra 单源最短路径算法，下列说法错误的是：\nA. 采用贪心思想逐次确定最短路径顶点\nB. 使用最小堆优化后时间复杂度为 $O((V+E)\\log V)$\nC. 可以直接处理带负权边的有向图\nD. 不适用于存在负权环的图",
                    "answer_text": "正确答案：C。Dijkstra 要求所有边权非负，带负权边应改用 Bellman-Ford 或 SPFA 算法。",
                    "error_reason": "concept_unclear",
                    "note_text": "切记：Dijkstra 不能处理负权边！",
                    "tags": ["图论", "最短路径 Dijkstra"],
                    "mastery_level": 4,
                    "wrong_count": 1,
                    "review_stage": 3,
                    "next_review_at": now + timedelta(days=3),
                    "created_offset_days": 6,
                },
                {
                    "subject": "大学物理",
                    "question_type": "calculation",
                    "stem_text": "一质量为 $m$、半径为 $R$ 的均匀实心圆盘绕通过圆心且垂直盘面的固定轴转动，其转动惯量 $J$ 为多少？",
                    "answer_text": "$J = \\frac{1}{2} m R^2$。",
                    "error_reason": "concept_unclear",
                    "note_text": "总把圆盘（$\\frac{1}{2}mR^2$）和细圆环（$mR^2$）、实心球（$\\frac{2}{5}mR^2$）记混。",
                    "tags": ["力学", "刚体转动"],
                    "mastery_level": 3,
                    "wrong_count": 2,
                    "review_stage": 2,
                    "next_review_at": now + timedelta(days=2),
                    "created_offset_days": 5,
                },
                {
                    "subject": "大学物理",
                    "question_type": "short_answer",
                    "stem_text": "简述静电学中高斯定理 $\\oint_S \\vec{E} \\cdot d\\vec{S} = \\frac{1}{\\varepsilon_0} \\sum q_{\\text{内}}$ 中电场强度 $\\vec{E}$ 的贡献来源。",
                    "answer_text": "高斯面上的电场强度 $\\vec{E}$ 由高斯面内、外所有电荷共同产生，但电通量仅与高斯面内包围电荷代数和有关。",
                    "error_reason": "concept_unclear",
                    "note_text": "概念高频坑：通量只看面内电荷，场强看面内+面外全部电荷。",
                    "tags": ["电磁学", "高斯定理"],
                    "mastery_level": 2,
                    "wrong_count": 3,
                    "review_stage": 1,
                    "next_review_at": now - timedelta(hours=5),
                    "created_offset_days": 4,
                },
                {
                    "subject": "英语",
                    "question_type": "single_choice",
                    "stem_text": "The newly released lightweight OCR engine runs smoothly on ordinary laptops, ____ makes offline deployment practical for students.\nA. that\nB. which\nC. what\nD. where",
                    "answer_text": "正确答案：B。非限制性定语从句指代前面整个主句内容，只能用 which，不能用 that。",
                    "error_reason": "time_insufficient",
                    "note_text": "逗号后非限制性定语从句排除 that。",
                    "tags": ["完形填空", "逻辑衔接"],
                    "mastery_level": 4,
                    "wrong_count": 1,
                    "review_stage": 3,
                    "next_review_at": now + timedelta(days=5),
                    "created_offset_days": 3,
                },
                {
                    "subject": "高等数学",
                    "question_type": "calculation",
                    "stem_text": "设函数 $y = y(x)$ 由方程 $x^2 + y^2 = \\sin(xy)$ 确定，求隐函数导数 $\\frac{dy}{dx}$。",
                    "answer_text": "两边对 $x$ 求导得 $2x + 2y y' = \\cos(xy)(y + x y')$，整理得 $\\frac{dy}{dx} = \\frac{y\\cos(xy) - 2x}{2y - x\\cos(xy)}$。",
                    "error_reason": "calculation_error",
                    "note_text": "对 $\\sin(xy)$ 求导时忘记对乘积 $xy$ 用乘法求导法则。",
                    "tags": ["导数与微分", "隐函数求导"],
                    "mastery_level": 1,
                    "wrong_count": 2,
                    "review_stage": 0,
                    "next_review_at": now + timedelta(days=1),
                    "created_offset_days": 1,
                },
            ]

            created_questions: list[WrongQuestion] = []
            for item in sample_questions:
                created_at = now - timedelta(days=item["created_offset_days"])
                q = WrongQuestion(
                    user_id=student.id,
                    subject=item["subject"],
                    question_type=item["question_type"],
                    stem_text=item["stem_text"],
                    normalized_stem=_normalize_stem(item["stem_text"]),
                    answer_text=item["answer_text"],
                    error_reason=item["error_reason"],
                    note_text=item["note_text"],
                    mastery_level=item["mastery_level"],
                    wrong_count=item["wrong_count"],
                    review_stage=item["review_stage"],
                    next_review_at=item["next_review_at"],
                    created_at=created_at,
                    updated_at=created_at,
                )
                for tag_name in item["tags"]:
                    tag_obj = tag_lookup.get((item["subject"], tag_name))
                    if tag_obj is not None:
                        q.tags.append(tag_obj)
                db.add(q)
                created_questions.append(q)
            db.flush()

            # 补充若干历史复习打卡日志，让 30 天趋势看板开箱即饱满
            log_offsets = [
                (0, "fail", 0, 10),
                (0, "pass", 1, 6),
                (1, "pass", 1, 8),
                (1, "pass", 2, 4),
                (2, "fail", 0, 5),
                (3, "pass", 2, 4),
                (3, "pass", 3, 2),
                (4, "pass", 2, 3),
                (5, "fail", 0, 2),
                (6, "pass", 3, 1),
            ]
            for q_idx, result, stage, days_ago in log_offsets:
                db.add(
                    ReviewLog(
                        user_id=student.id,
                        question_id=created_questions[q_idx].id,
                        result=result,
                        review_stage=stage,
                        reviewed_at=now - timedelta(days=days_ago),
                    )
                )

        db.commit()
    print("SEED_COMPLETED_OK")


if __name__ == "__main__":
    seed_all()
