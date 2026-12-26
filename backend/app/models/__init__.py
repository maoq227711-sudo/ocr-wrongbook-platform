"""统一导出全部 8 张业务表 ORM 模型（含独立 tenants 租户实体表），便于 Alembic 自动识别元数据。"""

from app.infra.database import Base
from app.models.ocr_task import OcrTask
from app.models.paper import ExamPaper
from app.models.question import WrongQuestion, question_tags
from app.models.review import ReviewLog
from app.models.tag import KnowledgeTag
from app.models.tenant import Tenant
from app.models.user import User

__all__ = [
    "Base",
    "Tenant",
    "User",
    "ExamPaper",
    "OcrTask",
    "KnowledgeTag",
    "WrongQuestion",
    "question_tags",
    "ReviewLog",
]
