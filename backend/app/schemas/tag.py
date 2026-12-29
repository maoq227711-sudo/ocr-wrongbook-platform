"""树形知识点标签 Pydantic Schema。"""

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class TagCreateRequest(BaseModel):
    """创建知识点标签入参（教师创建本租户自定义标签，管理员可选创建平台只读模板）。"""

    subject: str = Field(..., min_length=1, max_length=64, description="所属学科")
    name: str = Field(..., min_length=1, max_length=64, description="标签名称")
    parent_id: Optional[int] = Field(default=None, description="父级标签 ID，为空表示一级章节")
    is_global_template: bool = Field(default=False, description="是否创建为平台级只读模板（仅管理员生效）")


class TagOut(BaseModel):
    """平铺标签输出。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    tenant_id: Optional[str] = None
    subject: str
    name: str
    parent_id: Optional[int] = None


class TagTreeNode(TagOut):
    """树形嵌套知识点标签节点。"""

    children: list["TagTreeNode"] = Field(default_factory=list)
