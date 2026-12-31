"""LangChain Core 双模 Agent 编排引擎（联网 ReAct + 离线确定性规划 + 三阶段复习规划 Workflow）。"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.tenant import get_user_tenant_id
from app.mcp_server import (
    execute_mcp_diagnose_question,
    execute_mcp_learning_overview,
    execute_mcp_recall_due_reviews,
)
from app.models.question import WrongQuestion
from app.models.user import User
from app.services.agent.intent import _extract_ordinal_index, _plan_offline_tool_call
from app.services.agent.memory import AgentSessionMemory, SessionMemoryStore
from app.services.agent.registry import AgentToolRegistry
from app.services.agent.renderer import (
    _collect_card_refs_from_tool,
    _extract_entities_from_tool_result,
    _hydrate_question_cards,
    _render_grounded_answer,
    _resolve_display_mode,
)


# ==================== 5. 主 Agent 编排执行器（双模：LangChain LLM / 离线 ReAct） ====================


class WrongbookLangChainAgent:
    """基于 LangChain Core 的双模错题学习 Agent（工具注册发现 + 多轮记忆 + 全链路 Trace）。"""

    SYSTEM_PROMPT = (
        "你是轻量 OCR 错题平台的 AI 学习导师 Agent。"
        "当用户仅进行日常打招呼、闲聊、致谢或询问你的功能时，直接用亲切简洁的中文自然回复，不要无故调用错题检索工具。"
        "回答用户关于错题检索、到期复习、考点诊断、同类题举一反三或学情统计的问题时，"
        "必须优先调用已注册的 LangChain 工具获取真实数据库与 RAG 数据，严禁编造不存在的错题 ID 或统计数字。"
        "当用户明确指定题目数量（如“最新那道”代表 1 道、“最新三道”代表 3 道）时，必须准确传递对应的 top_k 或 limit 参数。"
        "系统会自动把你调用工具命中的错题渲染为带原题裁剪图片的多模态卡片展示在前端，你只需聚焦清晰总结与解题思路，无需重复输出原始图片链接。"
    )

    def __init__(
        self,
        registry: AgentToolRegistry | None = None,
        memory_store: SessionMemoryStore | None = None,
    ) -> None:
        self.registry = registry or agent_tool_registry
        self.memory_store = memory_store or agent_memory_store

    def _prune_stale_memory_entities(self, db: Session, user: User, mem: AgentSessionMemory) -> None:
        """纵深防线：规划前二次回表校验实体记忆中的错题 ID 实存性，剔除已删幽灵错题。"""
        with self.memory_store._lock:
            raw_ids = list(mem.entities.get("last_question_ids") or [])
        if not raw_ids:
            return

        candidate_ids: list[int] = []
        for item in raw_ids:
            try:
                candidate_ids.append(int(item))
            except (TypeError, ValueError):
                continue
        candidate_set = set(candidate_ids)

        if candidate_ids:
            stmt = select(WrongQuestion.id).where(
                WrongQuestion.id.in_(candidate_ids),
                WrongQuestion.deleted_at.is_(None),
            )
            if user.role != "admin":
                stmt = stmt.where(WrongQuestion.user_id == user.id)
            alive_ids = {int(row_id) for row_id in db.scalars(stmt).all()}
        else:
            alive_ids = set()

        stale_ids = candidate_set - alive_ids
        stale_strs = {str(qid) for qid in stale_ids}

        # 仅剔除本次确认已不存在的 ID，避免误删并发查库期间新写入的实体
        with self.memory_store._lock:
            cur_ids = list(mem.entities.get("last_question_ids") or [])
            if cur_ids:
                filtered_ids: list[Any] = []
                for item in cur_ids:
                    try:
                        qid_val = int(item)
                    except (TypeError, ValueError):
                        continue
                    if qid_val in stale_ids:
                        continue
                    filtered_ids.append(item)
                mem.entities["last_question_ids"] = filtered_ids

            if stale_ids:
                stems = mem.entities.get("last_question_stems")
                if isinstance(stems, dict):
                    for qid in stale_ids:
                        stems.pop(qid, None)
                    for qid_s in stale_strs:
                        stems.pop(qid_s, None)
                subjects = mem.entities.get("last_question_subjects")
                if isinstance(subjects, dict):
                    for qid in stale_ids:
                        subjects.pop(qid, None)
                    for qid_s in stale_strs:
                        subjects.pop(qid_s, None)

    def run(
        self,
        db: Session,
        user: User,
        query: str,
        session_id: str | None = None,
        mode: str = "offline",
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        llm_override: Any | None = None,
        max_steps: int = 4,
    ) -> dict[str, Any]:
        """执行一轮 LangChain Tool-Calling Agent 推理与记忆持久化，返回完整可观测 Trace。"""
        clean_q = (query or "").strip()
        if not clean_q:
            raise ValueError("提问内容 query 不能为空")

        t0 = time.perf_counter()
        trace_id = f"ag-{uuid.uuid4().hex[:12]}"
        tenant_id = get_user_tenant_id(user)
        sid = (session_id or "").strip() or f"sess-{uuid.uuid4().hex[:10]}"

        mem = self.memory_store.get_or_create(tenant_id, user.id, sid)
        # 在首次读取会话快照与查库前记录单调操作序号，供结尾 append_turn 精确区分并发删题与后续复用 ID 的新题
        start_seq = self.memory_store.current_seq()
        # 纵深防线：在使用实体上下文规划前，剔除数据库中已被物理删除的幽灵错题
        self._prune_stale_memory_entities(db, user, mem)
        with self.memory_store._lock:
            history_snapshot = list(mem.messages)
            summary_snapshot = mem.summary_text
            entities_snapshot: dict[str, Any] = {
                **mem.entities,
                "last_question_ids": list(mem.entities.get("last_question_ids") or []),
                "last_question_stems": dict(mem.entities.get("last_question_stems") or {}),
                "last_question_subjects": dict(mem.entities.get("last_question_subjects") or {}),
            }
        lc_tools = self.registry.build_langchain_tools(db, user)
        tool_map: dict[str, BaseTool] = {t.name: t for t in lc_tools}

        steps: list[dict[str, Any]] = []
        citations: list[dict[str, Any]] = []
        card_refs: list[dict[str, Any]] = []
        entity_updates: dict[str, Any] = {}
        token_usage: dict[str, int] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        used_memory = False
        actual_mode = "offline"

        use_online = (mode == "online" and bool(api_key)) or (llm_override is not None)
        if use_online:
            actual_mode = "online"
            answer, steps, citations, card_refs, entity_updates, token_usage = self._run_online_llm_loop(
                query=clean_q,
                history=history_snapshot,
                summary_text=summary_snapshot,
                prev_entities=entities_snapshot,
                lc_tools=lc_tools,
                tool_map=tool_map,
                api_key=api_key,
                base_url=base_url,
                model=model,
                llm_override=llm_override,
                max_steps=max_steps,
            )
            used_memory = len(history_snapshot) > 0 or bool(summary_snapshot)
        else:
            tool_name, tool_args, used_memory = _plan_offline_tool_call(clean_q, entities_snapshot)
            if tool_name is None:
                answer = str(tool_args.get("reply") or "你好！请问需要查找哪道错题或查看复习计划？")
            else:
                tool = tool_map[tool_name]
                step_t0 = time.perf_counter()
                ok_flag = True
                err_msg = ""
                parsed: dict[str, Any] = {}
                try:
                    raw_json = tool.invoke(tool_args)
                    parsed = json.loads(raw_json) if isinstance(raw_json, str) else dict(raw_json)
                except Exception as exc:
                    ok_flag = False
                    err_msg = str(exc)
                step_ms = round((time.perf_counter() - step_t0) * 1000.0, 3)
                self.registry.record_execution(tool_name, step_ms, ok_flag)

                steps.append(
                    {
                        "step": 1,
                        "tool": tool_name,
                        "args": tool_args,
                        "ok": ok_flag,
                        "error": err_msg,
                        "latency_ms": step_ms,
                        "used_memory_ref": used_memory,
                    }
                )
                if ok_flag:
                    entity_updates = _extract_entities_from_tool_result(tool_name, tool_args, parsed, entities_snapshot)
                    answer, citations = _render_grounded_answer(tool_name, parsed, used_memory)
                    diag_ref_qid: int | None = None
                    if tool_name == "diagnose_question_knowledge" and used_memory:
                        prev_qids = list(entities_snapshot.get("last_question_ids") or [])
                        if prev_qids:
                            idx = min(_extract_ordinal_index(clean_q), len(prev_qids) - 1)
                            diag_ref_qid = int(prev_qids[idx])
                    card_refs = _collect_card_refs_from_tool(tool_name, parsed, fallback_qid=diag_ref_qid)
                else:
                    answer = f"调用工具 `{tool_name}` 时遇到问题：{err_msg}"

        question_cards = _hydrate_question_cards(db, user, card_refs)
        display_mode = _resolve_display_mode(actual_mode, steps, question_cards)

        mem_snapshot = self.memory_store.append_turn(
            tenant_id=tenant_id,
            user_id=user.id,
            session_id=sid,
            user_msg=HumanMessage(content=clean_q),
            ai_msg=AIMessage(
                content=answer,
                additional_kwargs={
                    "display_mode": display_mode,
                    "question_cards": question_cards,
                },
            ),
            entity_updates=entity_updates,
            request_seq=start_seq,
        )
        total_ms = round((time.perf_counter() - t0) * 1000.0, 3)

        return {
            "trace_id": trace_id,
            "session_id": sid,
            "mode": actual_mode,
            "display_mode": display_mode,
            "answer": answer,
            "used_memory": used_memory,
            "steps": steps,
            "citations": citations,
            "question_cards": question_cards,
            "memory_snapshot": mem_snapshot,
            "token_usage": token_usage,
            "total_latency_ms": total_ms,
        }

    @staticmethod
    def _extract_token_usage(ai_msg: Any) -> tuple[int, int, int]:
        """从 LangChain AIMessage 提取单步 (prompt_tokens, completion_tokens, total_tokens)。"""
        meta = getattr(ai_msg, "usage_metadata", None)
        if isinstance(meta, dict) and meta:
            p = int(meta.get("input_tokens") or meta.get("prompt_tokens") or 0)
            c = int(meta.get("output_tokens") or meta.get("completion_tokens") or 0)
            t = int(meta.get("total_tokens") or (p + c))
            if p > 0 or c > 0 or t > 0:
                return max(0, p), max(0, c), max(0, t)

        resp_meta = getattr(ai_msg, "response_metadata", None)
        if isinstance(resp_meta, dict):
            tu = resp_meta.get("token_usage") or resp_meta.get("usage")
            if isinstance(tu, dict):
                p = int(tu.get("prompt_tokens") or tu.get("input_tokens") or 0)
                c = int(tu.get("completion_tokens") or tu.get("output_tokens") or 0)
                t = int(tu.get("total_tokens") or (p + c))
                return max(0, p), max(0, c), max(0, t)
        return 0, 0, 0

    def _run_online_llm_loop(
        self,
        query: str,
        history: list[BaseMessage],
        summary_text: str,
        prev_entities: dict[str, Any],
        lc_tools: list[BaseTool],
        tool_map: dict[str, BaseTool],
        api_key: str | None,
        base_url: str | None,
        model: str | None,
        llm_override: Any | None,
        max_steps: int,
    ) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], dict[str, int]]:
        """联网模式：通过 ChatOpenAI.bind_tools() 驱动标准 LangChain 多步 ReAct 工具调用循环。"""
        managed_http_client: Any | None = None
        if llm_override is not None:
            llm_with_tools = llm_override.bind_tools(lc_tools) if hasattr(llm_override, "bind_tools") else llm_override
        else:
            from langchain_openai import ChatOpenAI

            from app.core.ssrf import build_safe_httpx_client, validate_outbound_url

            managed_http_client = build_safe_httpx_client(timeout=45.0)
            client_kwargs: dict[str, Any] = {
                "api_key": api_key,
                "model": (model or "gpt-4o-mini").strip(),
                "temperature": 0.2,
                "timeout": 45,
                "http_client": managed_http_client,
            }
            if base_url and base_url.strip():
                try:
                    client_kwargs["base_url"] = validate_outbound_url(base_url, allow_localhost_in_dev=True)
                except Exception:
                    managed_http_client.close()
                    raise
            llm_with_tools = ChatOpenAI(**client_kwargs).bind_tools(lc_tools)

        sys_prompt = self.SYSTEM_PROMPT
        if summary_text:
            sys_prompt = f"{sys_prompt}\n\n【历史对话压缩摘要】\n{summary_text}"
        messages: list[BaseMessage] = [SystemMessage(content=sys_prompt)]
        messages.extend(history)
        messages.append(HumanMessage(content=query))

        steps: list[dict[str, Any]] = []
        citations: list[dict[str, Any]] = []
        card_refs: list[dict[str, Any]] = []
        entity_updates: dict[str, Any] = {}
        token_usage: dict[str, int] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        final_answer = ""

        try:
            for step_idx in range(1, max(1, max_steps) + 1):
                ai_msg = llm_with_tools.invoke(messages)
                p_tok, c_tok, t_tok = self._extract_token_usage(ai_msg)
                token_usage["prompt_tokens"] += p_tok
                token_usage["completion_tokens"] += c_tok
                token_usage["total_tokens"] += t_tok
                messages.append(ai_msg)
                tool_calls = getattr(ai_msg, "tool_calls", None) or []
                if not tool_calls:
                    final_answer = str(ai_msg.content or "").strip()
                    break

                for tc in tool_calls:
                    t_name = str(tc.get("name") or "")
                    t_args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                    tc_id = str(tc.get("id") or f"call_{step_idx}_{uuid.uuid4().hex[:6]}")
                    tool = tool_map.get(t_name)
                    st0 = time.perf_counter()
                    ok_flag = True
                    err_msg = ""
                    tool_output = ""
                    if tool is None:
                        ok_flag = False
                        err_msg = f"未注册的工具：{t_name}"
                        tool_output = json.dumps({"error": err_msg}, ensure_ascii=False)
                    else:
                        try:
                            tool_output = str(tool.invoke(t_args))
                            parsed = json.loads(tool_output)
                            entity_updates.update(
                                _extract_entities_from_tool_result(t_name, t_args, parsed, prev_entities)
                            )
                            _, step_cites = _render_grounded_answer(t_name, parsed, used_memory=False)
                            citations.extend(step_cites)
                            card_refs.extend(_collect_card_refs_from_tool(t_name, parsed))
                        except Exception as exc:
                            ok_flag = False
                            err_msg = str(exc)
                            tool_output = json.dumps({"error": err_msg}, ensure_ascii=False)
                    step_ms = round((time.perf_counter() - st0) * 1000.0, 3)
                    self.registry.record_execution(t_name, step_ms, ok_flag)
                    steps.append(
                        {
                            "step": len(steps) + 1,
                            "tool": t_name,
                            "args": t_args,
                            "ok": ok_flag,
                            "error": err_msg,
                            "latency_ms": step_ms,
                        }
                    )
                    messages.append(ToolMessage(content=tool_output, tool_call_id=tc_id, name=t_name))
        finally:
            if managed_http_client is not None:
                try:
                    managed_http_client.close()
                except Exception:
                    pass

        if not final_answer:
            final_answer = "已完成工具检索与多步编排，请查看关联错题与溯源引用。"
        return final_answer, steps, citations, card_refs, entity_updates, token_usage

    def run_study_plan_workflow(
        self,
        db: Session,
        user: User,
        subject: str = "",
        limit: int = 5,
    ) -> dict[str, Any]:
        """执行 3 阶段教育复习 Workflow（到期错题召回 -> 批量考点诊断 -> 个性化复习计划合成）。"""
        t0 = time.perf_counter()
        workflow_id = f"wf-{uuid.uuid4().hex[:12]}"
        safe_limit = max(1, min(int(limit), 10))
        stages: list[dict[str, Any]] = []
        citations: list[dict[str, Any]] = []

        # Stage 1：按艾宾浩斯曲线召回到期与高频待复习错题
        s1_t0 = time.perf_counter()
        recalled = execute_mcp_recall_due_reviews(db, user, subject=subject, limit=safe_limit)
        s1_ms = round((time.perf_counter() - s1_t0) * 1000.0, 3)
        self.registry.record_execution("recall_due_reviews", s1_ms, True)
        recalled_items = recalled.get("recalled_items", [])
        stages.append(
            {
                "stage": 1,
                "name": "艾宾浩斯到期错题召回",
                "tool": "recall_due_reviews",
                "status": "completed",
                "latency_ms": s1_ms,
                "output_summary": f"召回 {len(recalled_items)} 道错题（当前已到期 {recalled.get('due_count', 0)} 道）",
            }
        )

        # Stage 2：对召回错题逐题调用离线知识规则库 + 本地向量 RAG 提炼考点与最优解法
        s2_t0 = time.perf_counter()
        action_items: list[dict[str, Any]] = []
        kp_freq: dict[str, int] = {}
        for item in recalled_items:
            diag = execute_mcp_diagnose_question(
                db,
                user,
                subject=str(item.get("subject") or "高等数学"),
                stem_text=str(item.get("stem_text") or ""),
            )
            kps = list(diag.get("associated_knowledge") or [])
            for kp in kps:
                kp_freq[kp] = kp_freq.get(kp, 0) + 1
            best = diag.get("best_method") or {}
            action_items.append(
                {
                    "question_id": item["question_id"],
                    "subject": item["subject"],
                    "question_type": item.get("question_type", "calculation"),
                    "stem_text": str(item.get("stem_text") or ""),
                    "stem_preview": str(item.get("stem_text") or "")[:90],
                    "answer_text": str(item.get("answer_text") or ""),
                    "source_img_url": item.get("source_img_url"),
                    "has_image": bool(item.get("source_img_url")),
                    "is_due_now": bool(item.get("is_due_now")),
                    "wrong_count": int(item.get("wrong_count", 1)),
                    "mastery_level": int(item.get("mastery_level", 1)),
                    "tags": list(item.get("tags") or []),
                    "associated_knowledge": kps[:3],
                    "recommended_method": str(best.get("name") or "分步拆解法"),
                    "error_diagnosis": str(diag.get("error_diagnosis") or ""),
                    "estimated_minutes": 6 if int(item.get("wrong_count", 1)) >= 2 else 4,
                }
            )
            citations.append(
                {
                    "type": "workflow_question",
                    "id": item["question_id"],
                    "subject": item["subject"],
                    "has_image": bool(item.get("source_img_url")),
                }
            )
        s2_ms = round((time.perf_counter() - s2_t0) * 1000.0, 3)
        self.registry.record_execution("diagnose_question_knowledge", s2_ms, True)
        stages.append(
            {
                "stage": 2,
                "name": "批量考点诊断与最优解法匹配",
                "tool": "diagnose_question_knowledge",
                "status": "completed",
                "latency_ms": s2_ms,
                "output_summary": f"完成 {len(action_items)} 道题的 5 维诊断，提炼出 {len(kp_freq)} 个关联考点",
            }
        )

        # Stage 3：结合 30 天学情看板合成今日个性化复习方案
        s3_t0 = time.perf_counter()
        overview = execute_mcp_learning_overview(db, user, days=30)
        s3_ms = round((time.perf_counter() - s3_t0) * 1000.0, 3)
        self.registry.record_execution("get_learning_overview", s3_ms, True)

        top_kps = [k for k, _ in sorted(kp_freq.items(), key=lambda x: x[1], reverse=True)[:4]]
        total_minutes = sum(int(x["estimated_minutes"]) for x in action_items)
        summary_block = overview.get("summary") or {}
        if action_items:
            plan_summary = (
                f"今日建议专注复习 {len(action_items)} 道优先错题（预计耗时 {total_minutes} 分钟），"
                f"重点攻克：{'、'.join(top_kps) if top_kps else '综合题型巩固'}。"
                f"当前错题本共 {summary_block.get('total_questions', 0)} 题，"
                f"今日到期 {summary_block.get('today_due_count', 0)} 题。"
            )
        else:
            plan_summary = "当前筛选学科下暂无待复习错题，可先上传新试卷或放宽学科筛选条件。"

        stages.append(
            {
                "stage": 3,
                "name": "学情聚合与个性化计划合成",
                "tool": "get_learning_overview",
                "status": "completed",
                "latency_ms": s3_ms,
                "output_summary": f"生成 {len(action_items)} 项复习清单（预计 {total_minutes} 分钟）",
            }
        )

        total_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return {
            "workflow_id": workflow_id,
            "workflow_name": "smart_daily_study_plan",
            "user": user.username,
            "tenant_id": get_user_tenant_id(user),
            "subject_filter": subject.strip() or "ALL",
            "plan_summary": plan_summary,
            "estimated_minutes": total_minutes,
            "priority_knowledge_points": top_kps,
            "action_items": action_items,
            "stages": stages,
            "citations": citations,
            "total_latency_ms": total_ms,
        }


# 全局单例：供 FastAPI 路由、CLI Demo 与自动化评测套件共享
agent_tool_registry = AgentToolRegistry()
agent_memory_store = SessionMemoryStore(max_turns=8, ttl_seconds=3600, max_tokens=1600, auto_connect_redis=True)
wrongbook_agent = WrongbookLangChainAgent(
    registry=agent_tool_registry,
    memory_store=agent_memory_store,
)
