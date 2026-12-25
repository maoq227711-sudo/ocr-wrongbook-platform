"""树形知识点标签管理路由（/api/v1/tags）。"""

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.response import BusinessException, ERR_CONFLICT, ERR_NOT_FOUND, ERR_VALIDATION, ok
from app.core.security import get_current_user, require_roles
from app.infra.cache import get_cache, invalidate_tags_cache
from app.infra.database import get_db
from app.models.tag import KnowledgeTag
from app.models.user import User
from app.schemas.tag import TagCreateRequest, TagOut, TagTreeNode

router = APIRouter(prefix="/tags", tags=["知识点标签"])


def _build_tag_tree(tags: list[KnowledgeTag]) -> list[dict]:
    """将扁平标签记录组装为树形层级结构。"""
    node_map: dict[int, TagTreeNode] = {
        tag.id: TagTreeNode(id=tag.id, subject=tag.subject, name=tag.name, parent_id=tag.parent_id, children=[])
        for tag in tags
    }
    roots: list[TagTreeNode] = []
    for tag in tags:
        node = node_map[tag.id]
        if tag.parent_id is not None and tag.parent_id in node_map:
            node_map[tag.parent_id].children.append(node)
        else:
            roots.append(node)
    return [r.model_dump(mode="json") for r in roots]


@router.get("", summary="获取树形知识点标签列表")
def list_tags(
    subject: str | None = Query(default=None, description="按学科筛选"),
    flat: bool = Query(default=False, description="是否返回扁平数组"),
    db: Session = Depends(get_db),
    _current_user: User = Depends(get_current_user),
) -> dict:
    """查询全部或指定学科的知识点标签（接入 Cache-Aside 缓存）。"""
    cache = get_cache()
    cache_key = f"tags:{(subject or 'ALL').strip()}:{int(flat)}"
    cached = cache.get_json(cache_key)
    if cached is not None:
        return ok(cached)

    stmt = select(KnowledgeTag).order_by(KnowledgeTag.subject.asc(), KnowledgeTag.id.asc())
    if subject:
        stmt = stmt.where(KnowledgeTag.subject == subject.strip())
    tags = list(db.scalars(stmt).all())
    payload = [TagOut.model_validate(t).model_dump(mode="json") for t in tags] if flat else _build_tag_tree(tags)
    cache.set_json(cache_key, payload, ttl_seconds=300)
    return ok(payload)


@router.post("", summary="创建知识点标签")
def create_tag(
    payload: TagCreateRequest,
    db: Session = Depends(get_db),
    _current_user: User = Depends(get_current_user),
) -> dict:
    """创建学科下的一级或二级知识点标签。"""
    subject = payload.subject.strip()
    name = payload.name.strip()

    if payload.parent_id is not None:
        parent = db.get(KnowledgeTag, payload.parent_id)
        if parent is None:
            raise BusinessException("指定的父级知识点标签不存在", code=ERR_NOT_FOUND, http_status=404)
        if parent.subject != subject:
            raise BusinessException("子标签与父标签所属学科必须一致", code=ERR_VALIDATION, http_status=400)
        if parent.parent_id is not None:
            raise BusinessException("知识点标签最多支持两级（章节 → 细分知识点）", code=ERR_VALIDATION, http_status=400)

    dup = db.scalar(
        select(KnowledgeTag).where(
            KnowledgeTag.subject == subject,
            KnowledgeTag.name == name,
            KnowledgeTag.parent_id == payload.parent_id,
        )
    )
    if dup is not None:
        raise BusinessException("同层级下已存在同名知识点标签", code=ERR_CONFLICT, http_status=409)

    tag = KnowledgeTag(subject=subject, name=name, parent_id=payload.parent_id)
    db.add(tag)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise BusinessException("同层级下已存在同名知识点标签", code=ERR_CONFLICT, http_status=409) from exc
    db.refresh(tag)
    invalidate_tags_cache()
    return ok(TagOut.model_validate(tag).model_dump(mode="json"), message="标签创建成功")


@router.delete("/{tag_id}", summary="删除知识点标签（教师/管理员）")
def delete_tag(
    tag_id: int,
    db: Session = Depends(get_db),
    _current_user: User = Depends(require_roles("teacher", "admin")),
) -> dict:
    """删除知识点标签及其子标签（仅教师与管理员可操作）。"""
    tag = db.get(KnowledgeTag, tag_id)
    if tag is None:
        raise BusinessException("标签不存在", code=ERR_NOT_FOUND, http_status=404)
    db.delete(tag)
    db.commit()
    invalidate_tags_cache()
    return ok({"deleted_id": tag_id}, message="标签已删除")
