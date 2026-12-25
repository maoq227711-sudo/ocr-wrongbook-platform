"""错题归集、查重、AI 辅助诊断、艾宾浩斯复习与试卷导出 Pydantic Schema。"""

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.tag import TagOut

QuestionTypeLiteral = Literal["single_choice", "multi_choice", "fill_blank", "short_answer", "calculation"]
ErrorReasonLiteral = Literal["concept_unclear", "calculation_error", "misread_question", "time_insufficient", "other"]


class DuplicateCheckRequest(BaseModel):
    """错题入库前实时查重入参。"""

    subject: str = Field(..., min_length=1, max_length=64)
    stem_text: str = Field(..., min_length=1)
    exclude_question_id: Optional[int] = None


class AiSuggestRequest(BaseModel):
    """AI 错题解析与知识点推荐入参（支持离线知识库模式与自定义 API Key 多模态看图模式）。"""

    subject: str = Field(..., min_length=1, max_length=64)
    stem_text: str = Field(..., min_length=1)
    mode: Literal["offline", "custom_api", "auto"] = Field(default="offline", description="运行模式：offline 离线知识库 | custom_api 用户自填 Key")
    task_id: Optional[int] = Field(default=None, description="可选 OCR 任务 ID，用于多模态视觉模型直读单题裁剪原图")
    question_id: Optional[int] = Field(default=None, description="可选错题 ID，用于错题本内直接调用多模态看图解题")
    api_key: Optional[str] = Field(default=None, max_length=256, description="用户自定义 API Key（仅本次请求透传，绝不落库）")
    api_base: Optional[str] = Field(default=None, max_length=256, description="OpenAI 兼容接口地址")
    model: Optional[str] = Field(default=None, max_length=128, description="模型名称")


class AiChatMessage(BaseModel):
    """多轮追问历史消息条目。"""

    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1, max_length=4000)


class AiChatStreamRequest(BaseModel):
    """SSE 流式多轮 AI 追问入参。"""

    subject: str = Field(..., min_length=1, max_length=64)
    stem_text: str = Field(..., min_length=1)
    question: str = Field(..., min_length=1, max_length=1000, description="学生本次追问内容")
    history: list[AiChatMessage] = Field(default_factory=list, max_length=12)
    mode: Literal["offline", "custom_api", "auto"] = "offline"
    task_id: Optional[int] = None
    question_id: Optional[int] = None
    api_key: Optional[str] = Field(default=None, max_length=256)
    api_base: Optional[str] = Field(default=None, max_length=256)
    model: Optional[str] = Field(default=None, max_length=128)


class QuestionCreateRequest(BaseModel):
    """新建结构化错题入参。"""

    task_id: Optional[int] = None
    subject: str = Field(..., min_length=1, max_length=64)
    question_type: QuestionTypeLiteral = "single_choice"
    stem_text: str = Field(..., min_length=1)
    answer_text: str = ""
    error_reason: ErrorReasonLiteral = "concept_unclear"
    note_text: str = ""
    source_img_url: Optional[str] = None
    mastery_level: int = Field(default=1, ge=1, le=5)
    tag_ids: list[int] = Field(default_factory=list)
    ignore_duplicate: bool = Field(default=False, description="是否忽略查重提示强制入库")


class QuestionUpdateRequest(BaseModel):
    """编辑已有错题入参（部分更新）。"""

    subject: Optional[str] = Field(default=None, min_length=1, max_length=64)
    question_type: Optional[QuestionTypeLiteral] = None
    stem_text: Optional[str] = Field(default=None, min_length=1)
    answer_text: Optional[str] = None
    error_reason: Optional[ErrorReasonLiteral] = None
    note_text: Optional[str] = None
    mastery_level: Optional[int] = Field(default=None, ge=1, le=5)
    tag_ids: Optional[list[int]] = None


class IncrementWrongRequest(BaseModel):
    """命中相似错题后累加历史错次并补充笔记入参。"""

    error_reason: Optional[ErrorReasonLiteral] = None
    note_text: Optional[str] = None


class QuestionOut(BaseModel):
    """错题详情响应结构。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    task_id: Optional[int] = None
    subject: str
    question_type: str
    stem_text: str
    answer_text: str
    error_reason: str
    note_text: str
    source_img_url: Optional[str] = None
    mastery_level: int
    wrong_count: int
    review_stage: int
    next_review_at: datetime
    created_at: datetime
    updated_at: datetime
    tags: list[TagOut] = Field(default_factory=list)


class ReviewSubmitRequest(BaseModel):
    """艾宾浩斯复习打卡提交入参。"""

    question_id: int = Field(..., ge=1)
    result: Literal["pass", "fail"]


class ExportPaperRequest(BaseModel):
    """自定义组卷导出 PDF/Word 入参。"""

    title: str = Field(default="个性化错题复习卷", min_length=1, max_length=120)
    question_ids: list[int] = Field(..., min_length=1, max_length=100)
    format: Literal["pdf", "docx"] = "pdf"
    include_answer: bool = True
    include_note: bool = True
    include_image: bool = True
