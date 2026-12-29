"""LangChain 多工具 Agent 编排、工具动态注册发现与多轮会话记忆 API（/api/v1/agent）。"""

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.rate_limit import enforce_rate_limit
from app.core.response import BusinessException, ERR_VALIDATION, ok
from app.core.security import get_current_user
from app.core.ssrf import validate_outbound_url
from app.core.tenant import get_user_tenant_id
from app.infra.database import get_db
from app.models.user import User
from app.services.langchain_agent import agent_memory_store, agent_tool_registry, wrongbook_agent

router = APIRouter(prefix="/agent", tags=["LangChain Agent 编排"])


class AgentChatRequest(BaseModel):
    """LangChain Agent 多轮对话编排请求体。"""

    query: str = Field(..., min_length=1, max_length=2000, description="用户自然语言提问")
    session_id: str | None = Field(default=None, max_length=64, description="会话 ID，用于保持多轮上下文记忆")
    mode: str = Field(default="offline", pattern="^(offline|online)$", description="运行模式：offline 或 online")
    api_key: str | None = Field(default=None, max_length=256, description="联网模式下用户自备 LLM API Key（仅当次使用不入库）")
    base_url: str | None = Field(default=None, max_length=256, description="OpenAI 兼容接口地址")
    model: str | None = Field(default=None, max_length=100, description="模型名称")


class StudyPlanWorkflowRequest(BaseModel):
    """三阶段个性化学习复习 Workflow 入参。"""

    subject: str = Field(default="", max_length=64, description="可选学科过滤")
    limit: int = Field(default=5, ge=1, le=10, description="本次规划纳入的最大错题数")


@router.get("/registry", summary="动态发现 Agent 工具注册中心与实时调用遥测")
def discover_agent_tools(
    category: str | None = Query(default=None, description="按能力分类过滤：retrieval / memory_review / reasoning / analytics"),
    tag: str | None = Query(default=None, description="按能力标签过滤：rag / tfidf / ebbinghaus 等"),
    _current_user: User = Depends(get_current_user),
) -> dict:
    """暴露标准 LangChain StructuredTool 注册清单、Schema 与调用耗时统计。"""
    tools = agent_tool_registry.discover(category=category, tag=tag)
    return ok(
        {
            "framework": "langchain-core",
            "tool_count": len(tools),
            "tools": tools,
        }
    )


@router.post("/chat", summary="调用 LangChain 多工具 Agent 执行多轮错题检索与推理编排")
def chat_with_agent(
    payload: AgentChatRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """支持离线零 Key 确定性 ReAct 与联网 ChatOpenAI.bind_tools() 双模编排，自动维护租户隔离记忆。"""
    enforce_rate_limit(
        request,
        "agent_chat",
        limit=60,
        window_seconds=60,
        tenant_id=get_user_tenant_id(current_user),
        user_id=current_user.id,
    )
    if payload.mode == "online" and payload.base_url and payload.base_url.strip():
        try:
            validate_outbound_url(payload.base_url, allow_localhost_in_dev=True)
        except ValueError as exc:
            raise BusinessException(f"外部模型接口地址未通过安全校验：{exc}", code=ERR_VALIDATION, http_status=400) from exc

    result = wrongbook_agent.run(
        db=db,
        user=current_user,
        query=payload.query,
        session_id=payload.session_id,
        mode=payload.mode,
        api_key=payload.api_key,
        base_url=payload.base_url,
        model=payload.model,
    )
    return ok(result)


@router.get("/sessions/{session_id}/memory", summary="查询当前用户指定 Agent 会话记忆与实体上下文")
def get_agent_session_memory(
    session_id: str,
    current_user: User = Depends(get_current_user),
) -> dict:
    """严格按 (tenant_id, user_id, session_id) 隔离读取记忆，防止跨用户上下文串话。"""
    snap = agent_memory_store.get_snapshot(
        tenant_id=get_user_tenant_id(current_user),
        user_id=current_user.id,
        session_id=session_id,
    )
    return ok(snap)


@router.delete("/sessions/{session_id}/memory", summary="清空当前用户指定 Agent 会话记忆")
def clear_agent_session_memory(
    session_id: str,
    current_user: User = Depends(get_current_user),
) -> dict:
    """重置指定会话的历史对话窗口与实体记忆。"""
    cleared = agent_memory_store.clear(
        tenant_id=get_user_tenant_id(current_user),
        user_id=current_user.id,
        session_id=session_id,
    )
    return ok({"session_id": session_id, "cleared": cleared})


@router.post("/workflows/study-plan", summary="执行三阶段个性化复习计划 Agent Workflow")
def run_study_plan_workflow(
    payload: StudyPlanWorkflowRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """串联「到期错题召回 -> 批量考点诊断 -> 学情综合复习方案」三阶段 DAG 工作流并返回全链路耗时。"""
    enforce_rate_limit(
        request,
        "agent_workflow",
        limit=30,
        window_seconds=60,
        tenant_id=get_user_tenant_id(current_user),
        user_id=current_user.id,
    )
    result = wrongbook_agent.run_study_plan_workflow(
        db=db,
        user=current_user,
        subject=payload.subject,
        limit=payload.limit,
    )
    return ok(result)
