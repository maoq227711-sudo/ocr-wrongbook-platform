"""试卷上传与 OCR 异步识别任务相关 Pydantic Schema。"""

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator


class PaperPageInfo(BaseModel):
    """试卷拆页单页元数据。"""

    page_no: int
    img_url: str
    width: int
    height: int


class PaperOut(BaseModel):
    """试卷响应结构。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    title: str
    subject: str
    file_url: str
    file_type: str
    page_count: int
    pages_json: list[dict[str, Any]]
    status: str
    created_at: datetime


class CropBoxInput(BaseModel):
    """前端传入的 [0, 1] 归一化框选坐标（可选携带自动识别出的题号标签）。"""

    x: float = Field(..., ge=0.0, le=0.99)
    y: float = Field(..., ge=0.0, le=0.99)
    w: float = Field(..., gt=0.0, le=1.0)
    h: float = Field(..., gt=0.0, le=1.0)
    label: Optional[str] = Field(default=None, max_length=32, description="题目编号或标签，如 第 8 题")

    @model_validator(mode="after")
    def validate_bounds(self) -> "CropBoxInput":
        if self.x + self.w > 1.001 or self.y + self.h > 1.001:
            raise ValueError("归一化裁剪框边界超出 [0, 1] 范围")
        return self


class PreprocessOptionsInput(BaseModel):
    """OpenCV 图像预处理可插拔开关。"""

    remove_red: bool = Field(default=True, description="是否开启 HSV 去除红笔批注")
    deshadow: bool = Field(default=True, description="是否开启 LAB 光照去阴影增强")
    deskew: bool = Field(default=True, description="是否开启小角度倾斜纠偏")
    max_side: int = Field(default=1600, ge=600, le=3200, description="最长边归一化像素上限")


class AutoSegmentRequest(BaseModel):
    """整页智能按题自动切分入参。"""

    page_no: int = Field(default=1, ge=1)
    preprocess_options: PreprocessOptionsInput = Field(default_factory=PreprocessOptionsInput)


class OcrSubmitRequest(BaseModel):
    """批量提交切题异步识别任务入参。"""

    paper_id: int = Field(..., ge=1)
    page_no: int = Field(default=1, ge=1)
    boxes: list[CropBoxInput] = Field(..., min_length=1, max_length=20)
    preprocess_options: PreprocessOptionsInput = Field(default_factory=PreprocessOptionsInput)
    enable_formula: bool = Field(default=False, description="是否启用可选数学公式增强识别")
    auto_split_if_fullpage: bool = Field(
        default=True,
        description="当提交单个近似整页的大选框时，后端是否自动按题号拆分为多道独立单题任务",
    )


class OcrTaskOut(BaseModel):
    """OCR 识别任务详细状态与结果输出。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    paper_id: int
    page_no: int
    crop_box_json: dict[str, Any]
    preprocess_options_json: dict[str, Any]
    formula_enabled: bool
    cropped_img_url: Optional[str] = None
    preprocessed_img_url: Optional[str] = None
    raw_ocr_json: Optional[dict[str, Any]] = None
    avg_confidence: Optional[float] = None
    status: str
    error_message: Optional[str] = None
    preprocess_ms: Optional[int] = None
    ocr_ms: Optional[int] = None
    latency_ms: Optional[int] = None
    created_at: datetime
    updated_at: datetime
