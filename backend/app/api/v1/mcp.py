"""标准 MCP（Model Context Protocol）JSON-RPC 2.0 远程 HTTP 路由（/api/v1/mcp）。

严格通过 Bearer JWT 鉴权并强制按当前登录用户隔离数据范围（零 IDOR 风险），
同时与本地 stdio MCP Server（backend/app/mcp_server.py）共享同一套只读检索与召回业务引擎。
"""

import json
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.rate_limit import enforce_rate_limit
from app.core.response import ok
from app.core.security import get_current_user
from app.core.tenant import get_user_tenant_id
from app.infra.database import get_db
from app.mcp_server import (
    MCP_PROTOCOL_VERSION,
    build_knowledge_rules_summary,
    build_system_status_resource,
    build_tutor_prompt_text,
    execute_mcp_diagnose_question,
    execute_mcp_find_similar,
    execute_mcp_learning_overview,
    execute_mcp_recall_due_reviews,
    execute_mcp_search_questions,
)
from app.services.knowledge_rules import (
    OFFLINE_KNOWLEDGE_RULES,
    get_covered_subjects,
    get_rule_count,
)
from app.models.user import User

router = APIRouter(prefix="/mcp", tags=["MCP 协议服务"])

_RULE_COUNT = get_rule_count()
_SUBJECT_COUNT = len(get_covered_subjects())

MCP_TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "name": "search_wrong_questions",
        "description": f"基于本地 L2 归一化向量索引语义检索当前用户错题库与 {_RULE_COUNT} 类知识规则库（亚毫秒级 RAG 召回）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "自然语言问题或考点关键词"},
                "subject": {"type": "string", "description": "可选学科过滤（如 高等数学 / 数据结构）", "default": ""},
                "top_k": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
            },
            "required": ["query"],
        },
    },
    {
        "name": "recall_due_reviews",
        "description": "按艾宾浩斯遗忘曲线召回当前用户今日到期（及即将到期）待复习错题列表",
        "inputSchema": {
            "type": "object",
            "properties": {
                "subject": {"type": "string", "default": ""},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
            },
        },
    },
    {
        "name": "diagnose_question_knowledge",
        "description": f"结合 {_RULE_COUNT} 类离线知识规则库与本地向量 RAG，对题目进行 5 维考点与最优解法诊断",
        "inputSchema": {
            "type": "object",
            "properties": {
                "subject": {"type": "string", "description": "学科名称"},
                "stem_text": {"type": "string", "description": "题目题干文本"},
            },
            "required": ["subject", "stem_text"],
        },
    },
    {
        "name": "find_similar_wrong_questions",
        "description": "基于 TF-IDF 余弦相似度在本人同科目错题库中检索 Top-K 举一反三相似错题",
        "inputSchema": {
            "type": "object",
            "properties": {
                "question_id": {"type": "integer", "description": "源错题 ID"},
                "top_k": {"type": "integer", "minimum": 1, "maximum": 10, "default": 3},
            },
            "required": ["question_id"],
        },
    },
    {
        "name": "get_learning_overview",
        "description": "获取当前用户学情统计、薄弱知识点雷达与错因分布",
        "inputSchema": {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "minimum": 7, "maximum": 90, "default": 30},
            },
        },
    },
]

MCP_RESOURCES_SCHEMA: list[dict[str, Any]] = [
    {
        "uri": "wrongbook://knowledge-rules/summary",
        "name": "knowledge_rules_summary",
        "description": f"平台内置 {_SUBJECT_COUNT} 大学科 {_RULE_COUNT} 类高频题型考点-解法知识规则目录",
        "mimeType": "application/json",
    },
    {
        "uri": "wrongbook://system/status",
        "name": "system_status",
        "description": "错题平台运行模式、缓存后端与本地向量索引状态快照",
        "mimeType": "application/json",
    },
]

MCP_PROMPTS_SCHEMA: list[dict[str, Any]] = [
    {
        "name": "tutor_wrong_question",
        "description": "标准苏格拉底式错题辅导提示词模板",
        "arguments": [
            {"name": "subject", "description": "学科名称", "required": True},
            {"name": "stem_text", "description": "错题题干文本", "required": True},
        ],
    }
]


class JsonRpcRequest(BaseModel):
    """标准 JSON-RPC 2.0 请求帧。"""

    jsonrpc: str = Field(default="2.0")
    id: int | str | None = Field(default=1)
    method: str = Field(..., min_length=1, max_length=128)
    params: dict[str, Any] = Field(default_factory=dict)


def _rpc_ok(req_id: int | str | None, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_err(req_id: int | str | None, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


@router.get("/manifest", summary="获取平台 MCP Server 能力清单（Tools / Resources / Prompts）")
def get_mcp_manifest(_current_user: User = Depends(get_current_user)) -> dict:
    """便于前端或外部 Agent 快速查看当前服务暴露的全部 MCP 能力。"""
    return ok(
        {
            "server_name": "ocr-wrongbook-mcp",
            "protocol_version": MCP_PROTOCOL_VERSION,
            "transports": ["stdio", "http-jsonrpc"],
            "tools": MCP_TOOLS_SCHEMA,
            "resources": MCP_RESOURCES_SCHEMA,
            "prompts": MCP_PROMPTS_SCHEMA,
        }
    )


@router.post("/rpc", summary="标准 MCP JSON-RPC 2.0 远程调用入口（严格 JWT 用户隔离）")
def handle_mcp_jsonrpc(
    payload: JsonRpcRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """支持 initialize / tools/list / tools/call / resources/list / resources/read / prompts/list / prompts/get。"""
    enforce_rate_limit(
        request,
        "mcp_rpc",
        limit=90,
        window_seconds=60,
        tenant_id=get_user_tenant_id(current_user),
        user_id=current_user.id,
    )

    method = payload.method.strip()
    params = payload.params or {}

    if method == "initialize":
        return _rpc_ok(
            payload.id,
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
                "serverInfo": {"name": "ocr-wrongbook-mcp", "version": "1.0.0"},
            },
        )

    if method == "tools/list":
        return _rpc_ok(payload.id, {"tools": MCP_TOOLS_SCHEMA})

    if method == "tools/call":
        tool_name = str(params.get("name") or "").strip()
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        try:
            if tool_name == "search_wrong_questions":
                data = execute_mcp_search_questions(
                    db,
                    current_user,
                    query=str(args.get("query") or ""),
                    subject=str(args.get("subject") or ""),
                    top_k=int(args.get("top_k", 5)),
                )
            elif tool_name == "recall_due_reviews":
                data = execute_mcp_recall_due_reviews(
                    db,
                    current_user,
                    subject=str(args.get("subject") or ""),
                    limit=int(args.get("limit", 5)),
                )
            elif tool_name == "diagnose_question_knowledge":
                data = execute_mcp_diagnose_question(
                    db,
                    current_user,
                    subject=str(args.get("subject") or ""),
                    stem_text=str(args.get("stem_text") or ""),
                )
            elif tool_name == "find_similar_wrong_questions":
                if "question_id" not in args:
                    raise ValueError("缺少必填参数 question_id")
                data = execute_mcp_find_similar(
                    db,
                    current_user,
                    question_id=int(args["question_id"]),
                    top_k=int(args.get("top_k", 3)),
                )
            elif tool_name == "get_learning_overview":
                data = execute_mcp_learning_overview(
                    db,
                    current_user,
                    days=int(args.get("days", 30)),
                )
            else:
                return _rpc_err(payload.id, -32601, f"未知的 MCP 工具：{tool_name}")

            return _rpc_ok(
                payload.id,
                {
                    "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
                    "structuredContent": data,
                    "isError": False,
                },
            )
        except (ValueError, TypeError) as exc:
            return _rpc_err(payload.id, -32602, f"工具参数错误：{exc}")

    if method == "resources/list":
        return _rpc_ok(payload.id, {"resources": MCP_RESOURCES_SCHEMA})

    if method == "resources/read":
        uri = str(params.get("uri") or "").strip()
        if uri == "wrongbook://knowledge-rules/summary":
            body = json.dumps(build_knowledge_rules_summary(), ensure_ascii=False)
        elif uri == "wrongbook://system/status":
            body = json.dumps(build_system_status_resource(), ensure_ascii=False)
        else:
            return _rpc_err(payload.id, -32602, f"未知的 MCP Resource URI：{uri}")
        return _rpc_ok(
            payload.id,
            {"contents": [{"uri": uri, "mimeType": "application/json", "text": body}]},
        )

    if method == "prompts/list":
        return _rpc_ok(payload.id, {"prompts": MCP_PROMPTS_SCHEMA})

    if method == "prompts/get":
        p_name = str(params.get("name") or "").strip()
        p_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        if p_name != "tutor_wrong_question":
            return _rpc_err(payload.id, -32602, f"未知的 MCP Prompt：{p_name}")
        prompt_text = build_tutor_prompt_text(
            subject=str(p_args.get("subject") or "高等数学"),
            stem_text=str(p_args.get("stem_text") or ""),
        )
        return _rpc_ok(
            payload.id,
            {
                "description": "标准苏格拉底式错题辅导提示词模板",
                "messages": [{"role": "user", "content": {"type": "text", "text": prompt_text}}],
            },
        )

    return _rpc_err(payload.id, -32601, f"不支持的 MCP JSON-RPC 方法：{method}")
