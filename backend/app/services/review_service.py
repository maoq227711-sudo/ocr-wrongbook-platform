"""艾宾浩斯遗忘曲线复习调度算法（1 / 2 / 4 / 7 / 15 / 30 天阶梯间隔）。"""

from datetime import datetime, timedelta

from app.core.time_utils import utcnow_naive
from app.models.question import WrongQuestion
from app.models.review import ReviewLog

# 艾宾浩斯遗忘曲线复习间隔（单位：天）
EBBINGHAUS_STAGES_DAYS = [1, 2, 4, 7, 15, 30]


def apply_review_result(
    question: WrongQuestion,
    user_id: int,
    result: str,
    now: datetime | None = None,
) -> ReviewLog:
    """根据本次复习结果（pass/fail）更新错题掌握度、阶段及下次复习时间，并生成打卡日志。"""
    current_time = now or utcnow_naive()

    if result == "pass":
        new_stage = min(question.review_stage + 1, len(EBBINGHAUS_STAGES_DAYS) - 1)
        question.review_stage = new_stage
        question.mastery_level = min(question.mastery_level + 1, 5)
        question.next_review_at = current_time + timedelta(days=EBBINGHAUS_STAGES_DAYS[new_stage])
    else:
        # 仍未掌握：重置复习阶段至第 0 档，降低掌握星级并累加错误次数
        question.review_stage = 0
        question.mastery_level = max(question.mastery_level - 1, 1)
        question.wrong_count += 1
        question.next_review_at = current_time + timedelta(days=EBBINGHAUS_STAGES_DAYS[0])

    question.updated_at = current_time

    return ReviewLog(
        user_id=user_id,
        question_id=question.id,
        result=result,
        review_stage=question.review_stage,
        reviewed_at=current_time,
    )
