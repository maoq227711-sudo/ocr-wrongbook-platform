"""多租户强隔离 Agent 会话记忆与 Context Window 预算管理（支持 Local 内存与 Redis 跨实例同步）。"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

logger = logging.getLogger(__name__)


# ==================== 3. 多租户强隔离 Agent 会话记忆与 Context Window 预算管理 ====================


def estimate_tokens(text: str) -> int:
    """中英混合轻量 Token 估算器（无需重型词表加载，精确刻画 Context Window 占用趋势）。"""
    if not text:
        return 0
    cjk_cnt = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other_cnt = len(text) - cjk_cnt
    # 中文约 1.4 token/字，英文与符号约 0.35 token/字符
    return max(1, int(round(cjk_cnt * 1.4 + other_cnt * 0.35)))


@dataclass
class AgentSessionMemory:
    """单会话记忆状态：LangChain 对话消息窗口 + Token 预算摘要 + 结构化实体记忆。"""

    session_id: str
    tenant_id: str
    user_id: int
    messages: list[BaseMessage] = field(default_factory=list)
    summary_text: str = ""
    compressed_turns: int = 0
    entities: dict[str, Any] = field(
        default_factory=lambda: {
            "last_subject": "",
            "last_question_ids": [],
            "last_question_stems": {},
            "last_question_subjects": {},
            "last_tool": "",
            "turn_count": 0,
        }
    )
    purged_epochs: dict[int, int] = field(default_factory=dict)
    updated_at: float = field(default_factory=time.time)


def _is_purged_key(key: Any, purged_epochs: dict[int, int], cutoff: int) -> bool:
    """判断错题 ID 或字典键（兼容 int/str）是否被晚于 cutoff 的墓碑屏蔽。"""
    try:
        qid = int(key)
    except (TypeError, ValueError):
        return False
    return purged_epochs.get(qid, 0) > cutoff


class SessionMemoryStore:
    """线程安全、支持 Context Window Token 预算压缩、TTL 淘汰与 Redis 多实例同步的 Agent 记忆存储（严格按 tenant+user+session 隔离）。"""

    def __init__(
        self,
        max_turns: int = 8,
        ttl_seconds: int = 3600,
        max_tokens: int = 1600,
        redis_client: Any = None,
        key_prefix: str = "ocrwb:agent:",
        auto_connect_redis: bool = False,
    ) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[tuple[str, int, str], AgentSessionMemory] = {}
        self._op_seq: int = 0
        self.max_turns = max_turns
        self.ttl_seconds = ttl_seconds
        self.max_tokens = max_tokens
        self._key_prefix = key_prefix
        self._redis = redis_client
        self._auto_connect_redis = auto_connect_redis
        self._redis_init_tried = redis_client is not None

    @property
    def backend_name(self) -> str:
        """返回当前 Agent 会话记忆存储后端标识。"""
        return "redis" if self._get_redis_client() is not None else "local_memory"

    def _get_redis_client(self) -> Any | None:
        if self._redis is not None:
            return self._redis
        if not self._auto_connect_redis or self._redis_init_tried:
            return None
        self._redis_init_tried = True
        try:
            from app.core.config import get_settings

            settings = get_settings()
            if settings.CACHE_BACKEND == "redis":
                import redis

                self._redis = redis.Redis.from_url(
                    settings.CACHE_REDIS_URL,
                    decode_responses=True,
                    socket_connect_timeout=2,
                )
        except Exception as exc:
            logger.warning("初始化 Agent Redis 会话存储失败，回退至本地内存: %s", exc)
            self._redis = None
        return self._redis

    def _redis_session_key(self, tenant_id: str, user_id: int, session_id: str) -> str:
        return f"{self._key_prefix}sess:{tenant_id}:{user_id}:{session_id}"

    def _redis_user_index_key(self, user_id: int) -> str:
        return f"{self._key_prefix}user_sessions:{user_id}"

    @staticmethod
    def _serialize_memory(mem: AgentSessionMemory) -> str:
        payload = {
            "session_id": mem.session_id,
            "tenant_id": mem.tenant_id,
            "user_id": mem.user_id,
            "summary_text": mem.summary_text,
            "compressed_turns": mem.compressed_turns,
            "entities": mem.entities,
            "purged_epochs": {str(k): int(v) for k, v in mem.purged_epochs.items()},
            "updated_at": mem.updated_at,
            "messages": [
                {
                    "role": "user" if isinstance(m, HumanMessage) else "assistant",
                    "content": str(m.content),
                    **(
                        {
                            "display_mode": m.additional_kwargs.get("display_mode"),
                            "question_cards": m.additional_kwargs.get("question_cards") or [],
                        }
                        if isinstance(m, AIMessage) and m.additional_kwargs
                        else {}
                    ),
                }
                for m in mem.messages
            ],
        }
        return json.dumps(payload, ensure_ascii=False)

    @staticmethod
    def _deserialize_memory(raw: str) -> AgentSessionMemory | None:
        try:
            data = json.loads(raw)
        except Exception:
            return None
        msgs: list[BaseMessage] = []
        for item in data.get("messages") or []:
            content = str(item.get("content") or "")
            if item.get("role") == "user":
                msgs.append(HumanMessage(content=content))
            else:
                extra: dict[str, Any] = {}
                if item.get("display_mode"):
                    extra["display_mode"] = item["display_mode"]
                if isinstance(item.get("question_cards"), list):
                    extra["question_cards"] = item["question_cards"]
                msgs.append(AIMessage(content=content, additional_kwargs=extra))
        purged_raw = data.get("purged_epochs") or {}
        purged_epochs: dict[int, int] = {}
        for k, v in purged_raw.items():
            try:
                purged_epochs[int(k)] = int(v)
            except (TypeError, ValueError):
                continue
        entities = data.get("entities") or {}
        entities.setdefault("last_subject", "")
        entities.setdefault("last_question_ids", [])
        entities.setdefault("last_question_stems", {})
        entities.setdefault("last_question_subjects", {})
        entities.setdefault("last_tool", "")
        entities.setdefault("turn_count", 0)
        return AgentSessionMemory(
            session_id=str(data.get("session_id") or ""),
            tenant_id=str(data.get("tenant_id") or "default"),
            user_id=int(data.get("user_id") or 0),
            messages=msgs,
            summary_text=str(data.get("summary_text") or ""),
            compressed_turns=int(data.get("compressed_turns") or 0),
            entities=entities,
            purged_epochs=purged_epochs,
            updated_at=float(data.get("updated_at") or time.time()),
        )

    def _load_from_redis_locked(self, tenant_id: str, user_id: int, session_id: str) -> AgentSessionMemory | None:
        r = self._get_redis_client()
        if r is None:
            return None
        try:
            raw = r.get(self._redis_session_key(tenant_id, user_id, session_id))
            if not raw:
                return None
            mem = self._deserialize_memory(raw)
            if mem is not None:
                self._sessions[(tenant_id, user_id, session_id)] = mem
                if mem.purged_epochs:
                    self._op_seq = max(self._op_seq, max(mem.purged_epochs.values()))
            return mem
        except Exception as exc:
            logger.warning("从 Redis 读取 Agent 会话失败，使用本地状态: %s", exc)
            return None

    def _save_to_redis_locked(self, mem: AgentSessionMemory) -> None:
        r = self._get_redis_client()
        if r is None:
            return
        try:
            skey = self._redis_session_key(mem.tenant_id, mem.user_id, mem.session_id)
            r.setex(skey, max(60, int(self.ttl_seconds)), self._serialize_memory(mem))
            ukey = self._redis_user_index_key(mem.user_id)
            r.sadd(ukey, f"{mem.tenant_id}|{mem.session_id}")
            r.expire(ukey, max(60, int(self.ttl_seconds)))
        except Exception as exc:
            logger.warning("写入 Agent 会话至 Redis 失败（忽略不影响主链路）: %s", exc)

    def _delete_from_redis_locked(self, tenant_id: str, user_id: int, session_id: str) -> bool:
        r = self._get_redis_client()
        if r is None:
            return False
        try:
            deleted = int(r.delete(self._redis_session_key(tenant_id, user_id, session_id)))
            r.srem(self._redis_user_index_key(user_id), f"{tenant_id}|{session_id}")
            return deleted > 0
        except Exception as exc:
            logger.warning("从 Redis 删除 Agent 会话失败: %s", exc)
            return False

    def _redis_seq_key(self) -> str:
        return f"{self._key_prefix}op_seq"

    def _next_op_seq_locked(self) -> int:
        """生成全局单调递增操作序号：Redis 模式下使用原子 INCR 杜绝跨 Worker 墓碑序号倒挂。"""
        r = self._get_redis_client()
        if r is not None and hasattr(r, "incr"):
            try:
                seq = int(r.incr(self._redis_seq_key()))
                self._op_seq = max(self._op_seq, seq)
                return seq
            except Exception as exc:
                logger.warning("Redis 生成全局 op_seq 失败，回退本地递增: %s", exc)
        self._op_seq += 1
        return self._op_seq

    def current_seq(self) -> int:
        """线程安全地返回当前单调递增操作序号快照（Redis 模式下优先读取跨 Worker 全局序号）。"""
        with self._lock:
            r = self._get_redis_client()
            if r is not None:
                try:
                    raw = r.get(self._redis_seq_key())
                    if raw is not None:
                        self._op_seq = max(self._op_seq, int(raw))
                except Exception:
                    pass
            return self._op_seq

    def _evict_expired_locked(self) -> None:
        now = time.time()
        expired = [k for k, v in self._sessions.items() if now - v.updated_at > self.ttl_seconds]
        for k in expired:
            del self._sessions[k]

    def _calc_memory_tokens_locked(self, mem: AgentSessionMemory) -> int:
        total = estimate_tokens(mem.summary_text) if mem.summary_text else 0
        for m in mem.messages:
            total += estimate_tokens(str(m.content))
        return total

    def _compact_if_needed_locked(self, mem: AgentSessionMemory) -> None:
        """超轮次或超 Context Window Token 预算时，自动将最旧轮次折叠压缩进滚动摘要。"""
        max_msgs = self.max_turns * 2
        while len(mem.messages) > 2 and (
            len(mem.messages) > max_msgs or self._calc_memory_tokens_locked(mem) > self.max_tokens
        ):
            old_u = mem.messages.pop(0)
            old_a = mem.messages.pop(0) if mem.messages else None
            u_snip = str(old_u.content).replace("\n", " ")[:36]
            a_snip = str(old_a.content).replace("\n", " ")[:48] if old_a else ""
            piece = f"问:{u_snip} -> 答:{a_snip}"
            merged = f"{mem.summary_text}；{piece}" if mem.summary_text else piece
            # 限制摘要长度，避免摘要自身撑爆 Token 预算
            mem.summary_text = merged[-260:]
            mem.compressed_turns += 1

    def get_or_create(self, tenant_id: str, user_id: int, session_id: str) -> AgentSessionMemory:
        key = (tenant_id, user_id, session_id)
        with self._lock:
            self._evict_expired_locked()
            remote = self._load_from_redis_locked(tenant_id, user_id, session_id)
            mem = remote if remote is not None else self._sessions.get(key)
            if mem is None:
                mem = AgentSessionMemory(session_id=session_id, tenant_id=tenant_id, user_id=user_id)
                self._sessions[key] = mem
            mem.updated_at = time.time()
            return mem

    def append_turn(
        self,
        tenant_id: str,
        user_id: int,
        session_id: str,
        user_msg: HumanMessage,
        ai_msg: AIMessage,
        entity_updates: dict[str, Any] | None = None,
        request_seq: int | None = None,
    ) -> dict[str, Any]:
        """追加一轮对话消息并触发 Context Window 预算检查与自动摘要压缩，同步更新结构化实体记忆。"""
        cutoff = 0 if request_seq is None else request_seq
        with self._lock:
            self._evict_expired_locked()
            key = (tenant_id, user_id, session_id)
            remote = self._load_from_redis_locked(tenant_id, user_id, session_id)
            mem = remote if remote is not None else self._sessions.get(key)
            if mem is None:
                mem = AgentSessionMemory(session_id=session_id, tenant_id=tenant_id, user_id=user_id)
                self._sessions[key] = mem
            # 序号作用域墓碑防线同步过滤当轮 ai_msg 携带的已删除错题卡片
            if mem.purged_epochs and isinstance(ai_msg.additional_kwargs, dict):
                raw_cards = ai_msg.additional_kwargs.get("question_cards")
                if isinstance(raw_cards, list) and raw_cards:
                    kept_cards = [
                        c for c in raw_cards
                        if not _is_purged_key(c.get("question_id"), mem.purged_epochs, cutoff)
                    ]
                    if len(kept_cards) != len(raw_cards):
                        ai_msg.additional_kwargs["question_cards"] = kept_cards
                        if not kept_cards and ai_msg.additional_kwargs.get("display_mode") == "cards_only":
                            ai_msg.additional_kwargs["display_mode"] = "text_only"
            mem.messages.extend([user_msg, ai_msg])
            self._compact_if_needed_locked(mem)
            mem.entities["turn_count"] = int(mem.entities.get("turn_count", 0)) + 1
            if entity_updates:
                purged = mem.purged_epochs
                accepted_qids: set[int] = set()
                for k, v in entity_updates.items():
                    if v is None or v == "":
                        continue
                    # 序号作用域墓碑防线：仅过滤在本轮开始后被 purge_question 抹除的错题，放行删后新建复用 ID 的新实体
                    if purged and k == "last_question_ids" and isinstance(v, list):
                        kept_ids: list[Any] = []
                        for x in v:
                            if _is_purged_key(x, purged, cutoff):
                                continue
                            kept_ids.append(x)
                            try:
                                accepted_qids.add(int(x))
                            except (TypeError, ValueError):
                                pass
                        v = kept_ids
                    elif purged and k in ("last_question_stems", "last_question_subjects") and isinstance(v, dict):
                        kept_map: dict[Any, Any] = {}
                        for ek, ev in v.items():
                            if _is_purged_key(ek, purged, cutoff):
                                continue
                            kept_map[ek] = ev
                            try:
                                accepted_qids.add(int(ek))
                            except (TypeError, ValueError):
                                pass
                        v = kept_map
                    mem.entities[k] = v
                # 清理已通过校验并被新实体覆盖的过期墓碑键，避免字典持续膨胀
                if purged and accepted_qids:
                    for qid in accepted_qids:
                        if purged.get(qid, 0) <= cutoff:
                            purged.pop(qid, None)
            mem.updated_at = time.time()
            self._save_to_redis_locked(mem)
            return self._snapshot_locked(mem)

    def get_snapshot(self, tenant_id: str, user_id: int, session_id: str) -> dict[str, Any]:
        """导出可序列化的会话记忆与 Context Window 预算快照，供观测接口与前端展示。"""
        with self._lock:
            self._evict_expired_locked()
            remote = self._load_from_redis_locked(tenant_id, user_id, session_id)
            mem = remote if remote is not None else self._sessions.get((tenant_id, user_id, session_id))
            if mem is None:
                return {
                    "session_id": session_id,
                    "exists": False,
                    "turn_count": 0,
                    "entities": {},
                    "history": [],
                    "context_window": {
                        "used_tokens": 0,
                        "max_tokens": self.max_tokens,
                        "utilization_pct": 0.0,
                        "compressed_turns": 0,
                        "summary_text": "",
                        "boundary_strategy": "sliding_window_with_auto_summary",
                    },
                }
            return self._snapshot_locked(mem)

    def clear(self, tenant_id: str, user_id: int, session_id: str) -> bool:
        with self._lock:
            local_existed = self._sessions.pop((tenant_id, user_id, session_id), None) is not None
            remote_existed = self._delete_from_redis_locked(tenant_id, user_id, session_id)
            return local_existed or remote_existed

    def purge_question(self, user_id: int, question_id: int) -> int:
        """线程安全地从指定用户的全部会话记忆中彻底抹除已删除错题（含跨实例 Redis 同步），返回受影响会话数。"""
        qid = int(question_id)
        qid_str = str(qid)
        # 精确匹配 [ID=N]、独立无方括号 ID=N 与 #N（防止误伤 ID=N0、MYID=N、#N0 等）
        marker_re = re.compile(rf"(?:\[ID={qid}\]|(?<![A-Za-z0-9_])ID={qid}(?!\d)|#{qid}(?!\d))")
        affected = 0

        with self._lock:
            self._evict_expired_locked()
            # Redis 模式下先按用户会话索引拉取所有活跃会话，确保跨 Worker 会话全部同步抹除
            r = self._get_redis_client()
            if r is not None:
                try:
                    members = r.smembers(self._redis_user_index_key(user_id)) or set()
                    for item in members:
                        if "|" not in str(item):
                            continue
                        tid, sid = str(item).split("|", 1)
                        self._load_from_redis_locked(tid, user_id, sid)
                except Exception as exc:
                    logger.warning("扫描 Redis 用户会话索引失败: %s", exc)

            seq = self._next_op_seq_locked()
            for (_, uid, _), mem in self._sessions.items():
                if uid != user_id:
                    continue

                # 无条件登记带单调操作序号的墓碑，拦阻并发 run() 在锁外执行工具后通过 append_turn 回写复活
                mem.purged_epochs[qid] = seq
                changed = False
                deleted_stem_prefixes: list[str] = []

                # 1. 从 last_question_ids 中剔除目标错题（兼容 int 与 str）
                last_ids = mem.entities.get("last_question_ids")
                if isinstance(last_ids, list) and last_ids:
                    new_ids = [x for x in last_ids if str(x) != qid_str]
                    if len(new_ids) != len(last_ids):
                        mem.entities["last_question_ids"] = new_ids
                        changed = True

                # 2. 从 last_question_stems 与 last_question_subjects 同步删键（兼容 int 与 str）
                stems = mem.entities.get("last_question_stems")
                if isinstance(stems, dict):
                    for key in (qid, qid_str):
                        if key in stems:
                            raw_stem = str(stems.pop(key) or "").replace("\n", " ").strip()
                            if len(raw_stem) >= 6:
                                deleted_stem_prefixes.append(raw_stem[:16])
                            changed = True

                subjects = mem.entities.get("last_question_subjects")
                if isinstance(subjects, dict):
                    for key in (qid, qid_str):
                        if key in subjects:
                            subjects.pop(key, None)
                            changed = True

                # 3. 过滤移除含目标编号标记的历史消息（优先按 Human/AI 成对移除保持结构安全）
                if mem.messages:
                    new_messages: list[BaseMessage] = []
                    msg_removed = False
                    idx = 0
                    msgs = mem.messages
                    while idx < len(msgs):
                        cur = msgs[idx]
                        if (
                            isinstance(cur, HumanMessage)
                            and idx + 1 < len(msgs)
                            and isinstance(msgs[idx + 1], AIMessage)
                        ):
                            nxt = msgs[idx + 1]
                            if marker_re.search(str(cur.content)) or marker_re.search(str(nxt.content)):
                                msg_removed = True
                            else:
                                new_messages.append(cur)
                                new_messages.append(nxt)
                            idx += 2
                            continue
                        if marker_re.search(str(cur.content)):
                            msg_removed = True
                        else:
                            new_messages.append(cur)
                        idx += 1
                    if msg_removed:
                        mem.messages = new_messages
                        changed = True

                # 3.5 同步剔除历史 AIMessage.additional_kwargs 中残留的已删除错题卡片（防刷新复活）
                for msg in mem.messages:
                    if isinstance(msg, AIMessage) and isinstance(msg.additional_kwargs, dict):
                        cards = msg.additional_kwargs.get("question_cards")
                        if isinstance(cards, list) and cards:
                            kept_cards = [c for c in cards if str(c.get("question_id")) != qid_str]
                            if len(kept_cards) != len(cards):
                                msg.additional_kwargs["question_cards"] = kept_cards
                                if not kept_cards and msg.additional_kwargs.get("display_mode") == "cards_only":
                                    msg.additional_kwargs["display_mode"] = "text_only"
                                changed = True

                # 4. 剔除摘要中提及目标编号或被删题干前缀的片段
                if mem.summary_text:
                    segments = [seg.strip() for seg in mem.summary_text.split("；") if seg.strip()]
                    kept_segments: list[str] = []
                    summary_changed = False
                    for seg in segments:
                        if marker_re.search(seg) or any(prefix in seg for prefix in deleted_stem_prefixes):
                            summary_changed = True
                        else:
                            kept_segments.append(seg)
                    if summary_changed:
                        mem.summary_text = "；".join(kept_segments)
                        changed = True

                if changed:
                    mem.updated_at = time.time()
                    affected += 1
                self._save_to_redis_locked(mem)

        return affected

    def _snapshot_locked(self, mem: AgentSessionMemory) -> dict[str, Any]:
        from app.core.security import sign_file_url

        used_tokens = self._calc_memory_tokens_locked(mem)
        util_pct = round(min(100.0, (used_tokens / max(1, self.max_tokens)) * 100.0), 1)

        history_out: list[dict[str, Any]] = []
        for m in mem.messages:
            item: dict[str, Any] = {
                "role": "user" if isinstance(m, HumanMessage) else "assistant",
                "content": str(m.content),
            }
            if isinstance(m, AIMessage) and isinstance(m.additional_kwargs, dict):
                raw_cards = m.additional_kwargs.get("question_cards") or []
                d_mode = m.additional_kwargs.get("display_mode")
                if d_mode or raw_cards:
                    resigned_cards: list[dict[str, Any]] = []
                    for c in raw_cards:
                        if not isinstance(c, dict):
                            continue
                        card_copy = dict(c)
                        if card_copy.get("source_img_url"):
                            card_copy["source_img_url"] = sign_file_url(
                                str(card_copy["source_img_url"]),
                                tenant_id=mem.tenant_id,
                                user_id=mem.user_id,
                            )
                        resigned_cards.append(card_copy)
                    item["display_mode"] = d_mode
                    item["question_cards"] = resigned_cards
            history_out.append(item)

        return {
            "session_id": mem.session_id,
            "exists": True,
            "turn_count": int(mem.entities.get("turn_count", 0)),
            "entities": {
                "last_subject": mem.entities.get("last_subject", ""),
                "last_question_ids": list(mem.entities.get("last_question_ids", [])),
                "last_tool": mem.entities.get("last_tool", ""),
            },
            "context_window": {
                "used_tokens": used_tokens,
                "max_tokens": self.max_tokens,
                "utilization_pct": util_pct,
                "compressed_turns": mem.compressed_turns,
                "summary_text": mem.summary_text,
                "boundary_strategy": "sliding_window_with_auto_summary",
            },
            "history": history_out,
            "updated_at": datetime.fromtimestamp(mem.updated_at, tz=timezone.utc).isoformat(),
        }
