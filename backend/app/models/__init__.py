"""统一导出全部核心业务表 ORM 模型（含独立 tenants 表与 audit_logs 审计表），便于 Alembic 自动识别元数据。"""

from app.infra.database import Base
from app.models.audit_log import AuditLog
from app.models.ocr_task import OcrTask
from app.models.paper import ExamPaper
from app.models.password_reset import PasswordResetToken
from app.models.question import WrongQuestion, question_tags
from app.models.question_embedding import QuestionEmbedding
from app.models.review import ReviewLog
from app.models.tag import KnowledgeTag
from app.models.tenant import Tenant
from app.models.user import User

__all__ = [
    "Base",
    "Tenant",
    "User",
    "AuditLog",
    "PasswordResetToken",
    "ExamPaper",
    "OcrTask",
    "KnowledgeTag",
    "WrongQuestion",
    "QuestionEmbedding",
    "question_tags",
    "ReviewLog",
]
