"""树形知识点标签管理路由（/api/v1/tags）：按租户严格隔离，区分平台只读模板与租户自定义标签。"""

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.response import BusinessException, ERR_CONFLICT, ERR_FORBIDDEN, ERR_NOT_FOUND, ERR_VALIDATION, ok
from app.core.security import get_current_user, require_roles
from app.core.tenant import get_user_tenant_id
from app.infra.cache import get_cache, invalidate_tags_cache
from app.infra.database import get_db
from app.models.tag import KnowledgeTag
from app.models.user import User
from app.schemas.tag import TagCreateRequest, TagOut, TagTreeNode
from app.services.audit_service import record_audit_log

router = APIRouter(prefix="/tags", tags=["知识点标签"])


def _build_tag_tree(tags: list[KnowledgeTag]) -> list[dict]:
    """将扁平标签记录组装为树形层级结构。"""
    node_map: dict[int, TagTreeNode] = {
        tag.id: TagTreeNode(
            id=tag.id,
            tenant_id=tag.tenant_id,
            subject=tag.subject,
            name=tag.name,
            parent_id=tag.parent_id,
            children=[],
        )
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


@router.get("", summary="获取当前租户可见的树形知识点标签列表（含平台只读模板）")
def list_tags(
    subject: str | None = Query(default=None, description="按学科筛选"),
    flat: bool = Query(default=False, description="是否返回扁平数组"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """按租户命名空间返回平台公共模板（tenant_id IS NULL）与本租户自定义标签（接入租户隔离缓存）。"""
    tenant_scope = "ADMIN" if current_user.role == "admin" else get_user_tenant_id(current_user)
    cache = get_cache()
    cache_key = f"tags:{tenant_scope}:{(subject or 'ALL').strip()}:{int(flat)}"
    cached = cache.get_json(cache_key)
    if cached is not None:
        return ok(cached)

    stmt = select(KnowledgeTag).order_by(KnowledgeTag.subject.asc(), KnowledgeTag.id.asc())
    if current_user.role != "admin":
        stmt = stmt.where(
            or_(KnowledgeTag.tenant_id.is_(None), KnowledgeTag.tenant_id == tenant_scope)
        )
    if subject:
        stmt = stmt.where(KnowledgeTag.subject == subject.strip())
    tags = list(db.scalars(stmt).all())
    payload = [TagOut.model_validate(t).model_dump(mode="json") for t in tags] if flat else _build_tag_tree(tags)
    cache.set_json(cache_key, payload, ttl_seconds=300)
    return ok(payload)


@router.post("", summary="创建知识点标签（教师创建本租户标签，管理员可建平台只读模板）")
def create_tag(
    payload: TagCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("teacher", "admin")),
) -> dict:
    """创建学科下的一级或二级知识点标签；禁止普通学生越权创建全局或租户标签。"""
    subject = payload.subject.strip()
    name = payload.name.strip()

    if current_user.role == "admin" and payload.is_global_template:
        target_tenant_id: str | None = None
    else:
        target_tenant_id = get_user_tenant_id(current_user)

    if payload.parent_id is not None:
        parent = db.get(KnowledgeTag, payload.parent_id)
        if parent is None:
            raise BusinessException("指定的父级知识点标签不存在", code=ERR_NOT_FOUND, http_status=404)
        # 严格校验父标签租户可见性：租户教师不得挂载到其他租户的父标签下
        if current_user.role != "admin" and parent.tenant_id not in {None, target_tenant_id}:
            raise BusinessException("无权在其他租户的标签下创建子标签", code=ERR_FORBIDDEN, http_status=403)
        if target_tenant_id is None and parent.tenant_id is not None:
            raise BusinessException("平台只读模板子标签的父级也必须为平台模板", code=ERR_VALIDATION, http_status=400)
        if parent.subject != subject:
            raise BusinessException("子标签与父标签所属学科必须一致", code=ERR_VALIDATION, http_status=400)
        if parent.parent_id is not None:
            raise BusinessException("知识点标签最多支持两级（章节 → 细分知识点）", code=ERR_VALIDATION, http_status=400)

    dup_stmt = select(KnowledgeTag).where(
        KnowledgeTag.subject == subject,
        KnowledgeTag.name == name,
        KnowledgeTag.parent_id == payload.parent_id,
    )
    if target_tenant_id is None:
        dup_stmt = dup_stmt.where(KnowledgeTag.tenant_id.is_(None))
    else:
        dup_stmt = dup_stmt.where(KnowledgeTag.tenant_id == target_tenant_id)
    if db.scalar(dup_stmt) is not None:
        raise BusinessException("同层级下已存在同名知识点标签", code=ERR_CONFLICT, http_status=409)

    tag = KnowledgeTag(tenant_id=target_tenant_id, subject=subject, name=name, parent_id=payload.parent_id)
    db.add(tag)
    try:
        db.flush()
        record_audit_log(
            db,
            actor=current_user,
            action="tag.create",
            resource_type="knowledge_tag",
            resource_id=tag.id,
            tenant_id=target_tenant_id or "platform",
            detail={"subject": subject, "name": name, "is_global_template": target_tenant_id is None},
            request=request,
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise BusinessException("同层级下已存在同名知识点标签", code=ERR_CONFLICT, http_status=409) from exc
    db.refresh(tag)
    invalidate_tags_cache(tenant_id=target_tenant_id)
    return ok(TagOut.model_validate(tag).model_dump(mode="json"), message="标签创建成功")


@router.delete("/{tag_id}", summary="删除知识点标签（教师仅可删本租户标签，管理员可删任意标签）")
def delete_tag(
    tag_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("teacher", "admin")),
) -> dict:
    """删除知识点标签及其子标签：严禁跨租户删除，且禁止非管理员删除平台公共只读模板。"""
    tag = db.get(KnowledgeTag, tag_id)
    if tag is None:
        raise BusinessException("标签不存在", code=ERR_NOT_FOUND, http_status=404)

    if current_user.role != "admin":
        if tag.tenant_id is None:
            raise BusinessException("平台公共知识点模板仅限管理员删除", code=ERR_FORBIDDEN, http_status=403)
        if tag.tenant_id != get_user_tenant_id(current_user):
            raise BusinessException("禁止删除其他租户的知识点标签", code=ERR_FORBIDDEN, http_status=403)

    tag_tid = tag.tenant_id
    tag_name = tag.name
    tag_subject = tag.subject
    db.delete(tag)
    record_audit_log(
        db,
        actor=current_user,
        action="tag.delete",
        resource_type="knowledge_tag",
        resource_id=tag_id,
        tenant_id=tag_tid or "platform",
        detail={"subject": tag_subject, "name": tag_name},
        request=request,
    )
    db.commit()
    invalidate_tags_cache(tenant_id=tag_tid)
    return ok({"deleted_id": tag_id}, message="标签已删除")
