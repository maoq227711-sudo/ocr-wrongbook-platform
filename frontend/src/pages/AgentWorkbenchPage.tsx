/** AI Agent 智能工作台（v1.4.0）：零前置纯文本原题卡片直出、卡片就地硬删除、离线/自备 Key 在线双模切换、Context Window 预算与三阶段复习 Workflow */

import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Alert,
  Badge,
  Button,
  Card,
  Col,
  Collapse,
  Empty,
  Image,
  Input,
  InputNumber,
  Popconfirm,
  Progress,
  Row,
  Segmented,
  Select,
  Space,
  Steps,
  Tabs,
  Tag,
  Typography,
  message,
} from "antd";
import {
  ApiOutlined,
  BranchesOutlined,
  BulbOutlined,
  CheckCircleOutlined,
  CheckOutlined,
  CloudOutlined,
  DatabaseOutlined,
  DeleteOutlined,
  FileImageOutlined,
  KeyOutlined,
  LinkOutlined,
  NodeIndexOutlined,
  ReloadOutlined,
  RobotOutlined,
  SendOutlined,
  SettingOutlined,
  ShoppingCartOutlined,
  ThunderboltOutlined,
} from "@ant-design/icons";
import { useNavigate } from "react-router-dom";
import { isHandledApiError } from "../api/client";
import { agentApi, questionApi } from "../api/endpoints";
import { MarkdownKatex } from "../components/MarkdownKatex";
import { StructuredStem } from "../components/StructuredStem";
import { useAuthStore } from "../stores/authStore";
import { useBasketStore } from "../stores/basketStore";
import {
  ERROR_REASON_LABELS,
  QUESTION_TYPE_LABELS,
  SUBJECT_OPTIONS,
  type AgentChatResponse,
  type AgentMemorySnapshot,
  type AgentQuestionCard,
  type AgentToolSpec,
  type StudyPlanWorkflowResponse,
} from "../types";

const { Text, Paragraph } = Typography;

// 与 AiAssistantModal 共用同一份浏览器本地 AI Key 配置（绝不上传持久化到服务端数据库）
const AI_CONFIG_KEY = "ocr_wrongbook_ai_user_config";

interface StoredAiConfig {
  mode: "offline" | "custom_api";
  providerId: string;
  apiKey: string;
  apiBase: string;
  model: string;
}

interface ProviderPreset {
  id: string;
  label: string;
  apiBase: string;
  defaultModel: string;
}

const PROVIDER_PRESETS: ProviderPreset[] = [
  {
    id: "gemini",
    label: "Google Gemini（AI Studio 免费 Key）",
    apiBase: "https://generativelanguage.googleapis.com/v1beta/openai",
    defaultModel: "gemini-2.5-flash",
  },
  {
    id: "zhipu",
    label: "智谱 GLM-4V-Flash",
    apiBase: "https://open.bigmodel.cn/api/paas/v4",
    defaultModel: "glm-4v-flash",
  },
  {
    id: "deepseek",
    label: "DeepSeek",
    apiBase: "https://api.deepseek.com/v1",
    defaultModel: "deepseek-chat",
  },
  {
    id: "qwen",
    label: "通义千问（阿里云百炼）",
    apiBase: "https://dashscope.aliyuncs.com/compatible-mode/v1",
    defaultModel: "qwen-plus",
  },
  {
    id: "custom",
    label: "自定义 OpenAI 兼容接口（含本地 Ollama）",
    apiBase: "https://api.openai.com/v1",
    defaultModel: "gpt-4o-mini",
  },
];

function loadSharedAiConfig(): StoredAiConfig {
  try {
    const raw = localStorage.getItem(AI_CONFIG_KEY);
    if (raw) {
      const parsed = JSON.parse(raw) as Partial<StoredAiConfig>;
      return {
        mode: parsed.mode === "custom_api" ? "custom_api" : "offline",
        providerId: parsed.providerId || "gemini",
        apiKey: parsed.apiKey || "",
        apiBase: parsed.apiBase || PROVIDER_PRESETS[0].apiBase,
        model: parsed.model || PROVIDER_PRESETS[0].defaultModel,
      };
    }
  } catch {
    // 忽略损坏缓存
  }
  return {
    mode: "offline",
    providerId: "gemini",
    apiKey: "",
    apiBase: PROVIDER_PRESETS[0].apiBase,
    model: PROVIDER_PRESETS[0].defaultModel,
  };
}

interface ChatBubble {
  id: string;
  role: "user" | "assistant";
  content: string;
  meta?: AgentChatResponse;
}

const AGENT_SESSION_KEY_PREFIX = "ocr_wrongbook_agent_session_";

function getAgentSessionStorageKey(userId?: number | null): string {
  return `${AGENT_SESSION_KEY_PREFIX}${userId ?? "anon"}`;
}

function createFreshSessionId(): string {
  return `web-agent-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;
}

function loadOrCreateSessionId(userId?: number | null): string {
  const key = getAgentSessionStorageKey(userId);
  try {
    const saved = sessionStorage.getItem(key);
    if (saved && saved.trim()) {
      return saved.trim();
    }
    const fresh = createFreshSessionId();
    sessionStorage.setItem(key, fresh);
    return fresh;
  } catch {
    return createFreshSessionId();
  }
}

const QUICK_PROMPTS = [
  "把我错题本里最新的那道错题发给我",
  "展示我错题本里最新的带图错题",
  "今天有哪些到期错题需要按艾宾浩斯曲线复习？",
  "帮我检索高等数学里洛必达法则相关错题",
  "把刚才第一题的同类题找出来",
  "帮我诊断一下刚才这道题的考点和最优解法",
  "汇总我近 30 天的学情薄弱知识点",
];

const CATEGORY_LABELS: Record<string, { text: string; color: string }> = {
  retrieval: { text: "语义检索", color: "blue" },
  memory_review: { text: "遗忘召回", color: "cyan" },
  reasoning: { text: "考点诊断", color: "purple" },
  analytics: { text: "学情统计", color: "green" },
};

const RELATION_LABELS: Record<string, { text: string; color: string }> = {
  vector_hit: { text: "向量召回", color: "blue" },
  due_review: { text: "到期复习", color: "volcano" },
  similar_question: { text: "举一反三同类题", color: "purple" },
  diagnosed_source: { text: "当前诊断原题", color: "geekblue" },
};

interface AgentQuestionCardViewProps {
  card: AgentQuestionCard;
  displayIndex: number;
  inBasket: boolean;
  onToggleBasket: (card: AgentQuestionCard) => void;
  onFindSimilar: (card: AgentQuestionCard) => void;
  onDiagnose: (card: AgentQuestionCard) => void;
  onOpenWrongBook: () => void;
  onDelete: (card: AgentQuestionCard) => void;
  disabled?: boolean;
  deleting?: boolean;
}

/** 单道多模态原题图文卡片：默认优先展示高清错题原图，点击可全屏放大，折叠附带 OCR 题干与参考解析 */
const AgentQuestionCardView: React.FC<AgentQuestionCardViewProps> = ({
  card,
  displayIndex,
  inBasket,
  onToggleBasket,
  onFindSimilar,
  onDiagnose,
  onOpenWrongBook,
  onDelete,
  disabled,
  deleting,
}) => {
  const rel = RELATION_LABELS[card.relation] || { text: "关联错题", color: "default" };
  const scoreBadge =
    typeof card.similarity === "number"
      ? `相似度 ${(card.similarity * 100).toFixed(1)}%`
      : typeof card.score === "number"
      ? `相关度 ${(card.score * 100).toFixed(1)}%`
      : null;

  return (
    <div className="rounded-xl border border-slate-200 bg-white p-3.5 shadow-xs hover:border-blue-300 transition-colors space-y-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-slate-100">
        <Space wrap size={[6, 6]}>
          <span className="inline-flex items-center justify-center px-2.5 py-0.5 rounded-full bg-slate-900 text-white text-xs font-semibold">
            #{displayIndex}
          </span>
          <span className="text-[11px] text-slate-400">记录 ID:{card.question_id}</span>
          <Tag color="blue" className="m-0">
            {card.subject}
          </Tag>
          <Tag color={rel.color} className="m-0">
            {rel.text}
          </Tag>
          <Tag className="m-0">{QUESTION_TYPE_LABELS[card.question_type] || card.question_type}</Tag>
          <Tag color="volcano" className="m-0">
            错 {card.wrong_count} 次
          </Tag>
          {card.is_due_now && (
            <Tag color="red" className="m-0">
              今日待复习
            </Tag>
          )}
          {scoreBadge && (
            <Tag color="purple" className="m-0">
              {scoreBadge}
            </Tag>
          )}
          {card.has_image && card.source_img_url ? (
            <Tag color="cyan" icon={<FileImageOutlined />} className="m-0">
              原题裁剪图
            </Tag>
          ) : (
            <Tag className="m-0">纯文字题</Tag>
          )}
        </Space>

        <Space wrap size={4}>
          <Button
            size="small"
            type={inBasket ? "primary" : "text"}
            ghost={inBasket}
            icon={inBasket ? <CheckOutlined /> : <ShoppingCartOutlined />}
            disabled={disabled}
            onClick={() => onToggleBasket(card)}
          >
            {inBasket ? "已在组卷篮" : "加入组卷篮"}
          </Button>
          <Button
            size="small"
            type="text"
            icon={<BranchesOutlined />}
            disabled={disabled}
            onClick={() => onFindSimilar(card)}
          >
            找同类题
          </Button>
          <Button
            size="small"
            type="text"
            icon={<BulbOutlined />}
            disabled={disabled}
            onClick={() => onDiagnose(card)}
          >
            考点诊断
          </Button>
          <Button size="small" type="link" icon={<LinkOutlined />} onClick={onOpenWrongBook}>
            错题本
          </Button>
          <Popconfirm
            title="确认永久删除该错题？"
            description="将联动删除数据库记录、独占原图并同步清理会话记忆。"
            okText="确认删除"
            okButtonProps={{ danger: true }}
            cancelText="取消"
            disabled={disabled || deleting}
            onConfirm={() => onDelete(card)}
          >
            <Button
              size="small"
              danger
              type="text"
              icon={<DeleteOutlined />}
              disabled={disabled}
              loading={deleting}
            >
              删除
            </Button>
          </Popconfirm>
        </Space>
      </div>

      {/* 主体：有原题图直接优先渲染高清裁剪图（支持点击放大预览）；无原图时渲染精排题干 */}
      {card.has_image && card.source_img_url ? (
        <div className="space-y-2">
          <div className="rounded-lg border border-slate-200 bg-slate-50/60 p-2.5 flex flex-col items-center">
            <Image
              src={card.source_img_url}
              alt={`错题 #${displayIndex}（记录 ID:${card.question_id}）原题图片`}
              style={{ maxHeight: 260, objectFit: "contain" }}
              className="rounded max-w-full"
            />
            <div className="mt-1 text-[11px] text-slate-400">
              来自我的错题本高清原图（HMAC 限时防越权签名 · 点击图片可放大查看）
            </div>
          </div>
          <Collapse
            size="small"
            ghost
            items={[
              {
                key: "ocr_and_answer",
                label: (
                  <span className="text-xs text-slate-500">
                    展开 OCR 识别题干 / 参考解析（错因：{ERROR_REASON_LABELS[card.error_reason] || card.error_reason}）
                  </span>
                ),
                children: (
                  <div className="space-y-2 text-xs">
                    <div className="rounded-lg border border-slate-200 bg-slate-50 p-2.5">
                      <div className="font-medium text-slate-500 mb-1">OCR 识别题干：</div>
                      <StructuredStem stem={card.stem_text} />
                    </div>
                    {card.answer_text && (
                      <div className="rounded-lg border border-emerald-200 bg-emerald-50/50 p-2.5">
                        <div className="font-medium text-emerald-700 mb-1">参考答案与解析：</div>
                        <MarkdownKatex content={card.answer_text} />
                      </div>
                    )}
                  </div>
                ),
              },
            ]}
          />
        </div>
      ) : (
        <div className="space-y-2">
          <div className="rounded-lg border border-slate-200/80 bg-slate-50/70 p-3 text-sm">
            <StructuredStem stem={card.stem_text} />
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500">
            <span>
              该题为纯文字录入，暂未绑定原题图片（可在「我的错题本 → 写解析/笔记」中补传原图，补传后 AI 检索将自动展示图片）。
            </span>
          </div>
          {card.answer_text && (
            <Collapse
              size="small"
              ghost
              items={[
                {
                  key: "answer",
                  label: <span className="text-xs text-emerald-700">展开参考答案与解析</span>,
                  children: (
                    <div className="rounded-lg border border-emerald-200 bg-emerald-50/50 p-2.5 text-xs">
                      <MarkdownKatex content={card.answer_text} />
                    </div>
                  ),
                },
              ]}
            />
          )}
        </div>
      )}

      {card.tags && card.tags.length > 0 && (
        <div className="flex flex-wrap items-center gap-1 pt-0.5">
          {card.tags.map((tg) => (
            <Tag key={tg} className="m-0 text-[11px]">
              #{tg}
            </Tag>
          ))}
        </div>
      )}
    </div>
  );
};

export const AgentWorkbenchPage: React.FC = () => {
  const navigate = useNavigate();
  const currentUserId = useAuthStore((s) => s.user?.id);
  const basketItems = useBasketStore((s) => s.items);
  const addBasketItem = useBasketStore((s) => s.addItem);
  const removeBasketItem = useBasketStore((s) => s.removeItem);

  const [sessionId, setSessionId] = useState<string>(() =>
    loadOrCreateSessionId(useAuthStore.getState().user?.id)
  );
  const activeSessionIdRef = useRef<string>(sessionId);
  const [tools, setTools] = useState<AgentToolSpec[]>([]);
  const [categoryFilter, setCategoryFilter] = useState<string>("all");
  const [loadingTools, setLoadingTools] = useState(false);

  // 双模切换配置（与 AiAssistantModal 共享 localStorage，Key 仅存本地浏览器不落库）
  const [aiConfig, setAiConfig] = useState<StoredAiConfig>(loadSharedAiConfig);
  const [agentMode, setAgentMode] = useState<"offline" | "online">(() => {
    const cfg = loadSharedAiConfig();
    return cfg.mode === "custom_api" && Boolean(cfg.apiKey.trim()) ? "online" : "offline";
  });
  const [showKeyPanel, setShowKeyPanel] = useState<boolean>(false);

  const [memory, setMemory] = useState<AgentMemorySnapshot | null>(null);
  const [bubbles, setBubbles] = useState<ChatBubble[]>([]);
  const [query, setQuery] = useState("");
  const [sending, setSending] = useState(false);
  const [deletingCardId, setDeletingCardId] = useState<number | null>(null);

  // 复习计划 Workflow 状态
  const [wfSubject, setWfSubject] = useState<string>("");
  const [wfLimit, setWfLimit] = useState<number>(5);
  const [wfLoading, setWfLoading] = useState(false);
  const [wfResult, setWfResult] = useState<StudyPlanWorkflowResponse | null>(null);

  // 登录用户切换时平级切换对应隔离会话 ID 并清空本地气泡，避免在 updater 内触发副作用
  useEffect(() => {
    const nextSid = loadOrCreateSessionId(currentUserId);
    if (activeSessionIdRef.current !== nextSid) {
      activeSessionIdRef.current = nextSid;
      setSessionId(nextSid);
      setBubbles([]);
      setMemory(null);
      setWfResult(null);
    }
  }, [currentUserId]);

  useEffect(() => {
    try {
      localStorage.setItem(AI_CONFIG_KEY, JSON.stringify(aiConfig));
    } catch {
      // 忽略存储配额异常
    }
  }, [aiConfig]);

  const loadRegistry = useCallback(async (cat: string) => {
    setLoadingTools(true);
    try {
      const data = await agentApi.registry(cat === "all" ? undefined : cat);
      setTools(data.tools || []);
    } catch (err) {
      message.error(err instanceof Error ? err.message : "加载 Agent 工具注册中心失败");
    } finally {
      setLoadingTools(false);
    }
  }, []);

  const loadMemory = useCallback(
    async (hydrateBubbles = false, isCancelled?: () => boolean) => {
      const targetSid = sessionId;
      try {
        const snap = await agentApi.getMemory(targetSid);
        // 丢弃已取消或过期的异步响应，防止清空记忆或切换账号后旧历史回显
        if (isCancelled?.() || activeSessionIdRef.current !== targetSid) {
          return;
        }
        setMemory(snap);
        if (hydrateBubbles && snap.exists && snap.history.length > 0) {
          setBubbles((prev) => {
            if (prev.length > 0) return prev;
            return snap.history.map((h, idx) => ({
              id: `restored-${targetSid}-${idx}`,
              role: h.role === "user" ? "user" : "assistant",
              content: h.content,
            }));
          });
        }
      } catch {
        // 初始空会话忽略错误
      }
    },
    [sessionId]
  );

  useEffect(() => {
    loadRegistry(categoryFilter);
  }, [categoryFilter, loadRegistry]);

  useEffect(() => {
    let cancelled = false;
    loadMemory(true, () => cancelled);
    return () => {
      cancelled = true;
    };
  }, [loadMemory]);

  const handleModeChange = (nextMode: "offline" | "online") => {
    setAgentMode(nextMode);
    if (nextMode === "online" && !aiConfig.apiKey.trim()) {
      setShowKeyPanel(true);
      message.info("请先填入你自己的 OpenAI 兼容 API Key（仅存本机浏览器，不入库）");
    }
  };

  const handlePresetChange = (presetId: string) => {
    const preset = PROVIDER_PRESETS.find((p) => p.id === presetId) || PROVIDER_PRESETS[0];
    setAiConfig((prev) => ({
      ...prev,
      providerId: preset.id,
      apiBase: preset.apiBase,
      model: preset.defaultModel,
    }));
  };

  const handleSend = async (customText?: string) => {
    const clean = (customText ?? query).trim();
    if (!clean || sending || deletingCardId !== null) return;

    if (agentMode === "online" && !aiConfig.apiKey.trim()) {
      setShowKeyPanel(true);
      message.warning("在线大模型模式需要填写有效 API Key，或切回「离线零 Key」模式直接检索错题");
      return;
    }

    const userBubble: ChatBubble = {
      id: `u-${Date.now()}`,
      role: "user",
      content: clean,
    };
    setBubbles((prev) => [...prev, userBubble]);
    if (!customText) setQuery("");
    setSending(true);
    try {
      const res = await agentApi.chat({
        query: clean,
        session_id: sessionId,
        mode: agentMode,
        ...(agentMode === "online"
          ? {
              api_key: aiConfig.apiKey.trim(),
              base_url: aiConfig.apiBase.trim() || undefined,
              model: aiConfig.model.trim() || undefined,
            }
          : {}),
      });
      setBubbles((prev) => [
        ...prev,
        {
          id: res.trace_id,
          role: "assistant",
          content: res.answer,
          meta: res,
        },
      ]);
      setMemory(res.memory_snapshot);
      // 刷新工具遥测计数
      loadRegistry(categoryFilter);
    } catch (err) {
      message.error(err instanceof Error ? err.message : "Agent 对话调用失败");
    } finally {
      setSending(false);
    }
  };

  const handleDeleteCard = async (card: AgentQuestionCard) => {
    setDeletingCardId(card.question_id);
    try {
      await questionApi.remove(card.question_id);
      // 同步从全局组卷篮移出已删错题，保证顶部徽标与导出页实时一致
      useBasketStore.getState().removeItem(card.question_id);
      // 从全部历史气泡彻底移除同一错题卡片
      setBubbles((prev) =>
        prev.map((b) => {
          if (b.role !== "assistant" || !b.meta?.question_cards?.length) {
            return b;
          }
          const prevCards = b.meta.question_cards;
          if (!prevCards.some((c) => c.question_id === card.question_id)) {
            return b;
          }
          const nextCards = prevCards.filter((c) => c.question_id !== card.question_id);
          const prevMode =
            b.meta.display_mode || (prevCards.length > 0 ? "cards_with_analysis" : "text_only");
          const isEmptiedCardsOnly = nextCards.length === 0 && prevMode === "cards_only";
          return {
            ...b,
            content: isEmptiedCardsOnly ? "已删除该批召回错题" : b.content,
            meta: {
              ...b.meta,
              question_cards: nextCards,
              display_mode: isEmptiedCardsOnly ? "text_only" : b.meta.display_mode,
            },
          };
        })
      );
      // 同步清理已生成的复习计划 Workflow 结果中的已删题并重算预计耗时
      setWfResult((prev) => {
        if (!prev) return prev;
        const nextActionItems = prev.action_items.filter(
          (it) => it.question_id !== card.question_id
        );
        const nextCitations = prev.citations.filter(
          (c) => c.question_id !== card.question_id && c.id !== card.question_id
        );
        if (
          nextActionItems.length === prev.action_items.length &&
          nextCitations.length === prev.citations.length
        ) {
          return prev;
        }
        const nextEstimatedMinutes = nextActionItems.reduce(
          (sum, it) => sum + (Number(it.estimated_minutes) || 0),
          0
        );
        return {
          ...prev,
          action_items: nextActionItems,
          citations: nextCitations,
          estimated_minutes: nextEstimatedMinutes,
        };
      });
      await loadMemory();
      message.success("已彻底删除错题并同步清理记忆");
    } catch (err) {
      if (!isHandledApiError(err)) {
        message.error(err instanceof Error ? err.message : "删除错题失败");
      }
    } finally {
      setDeletingCardId(null);
    }
  };

  const handleToggleBasket = (card: AgentQuestionCard) => {
    const exists = basketItems.some((it) => it.id === card.question_id);
    if (exists) {
      removeBasketItem(card.question_id);
      message.info(`已将错题（记录 ID:${card.question_id}）移出组卷篮`);
    } else {
      addBasketItem({
        id: card.question_id,
        subject: card.subject,
        question_type: card.question_type,
        stem_text: card.stem_text,
        wrong_count: card.wrong_count,
        tags: card.tags || [],
      });
      message.success("已加入组卷篮，可随时前往「组卷导出」生成 PDF 试卷");
    }
  };

  const handleClearMemory = async () => {
    try {
      await agentApi.clearMemory(sessionId);
      const nextSid = createFreshSessionId();
      activeSessionIdRef.current = nextSid;
      try {
        sessionStorage.setItem(getAgentSessionStorageKey(currentUserId), nextSid);
      } catch {
        // 忽略存储异常
      }
      setBubbles([]);
      setMemory(null);
      setSessionId(nextSid);
      message.success("已清空当前会话多轮记忆与实体上下文");
    } catch (err) {
      message.error(err instanceof Error ? err.message : "清空记忆失败");
    }
  };

  const handleRunWorkflow = async () => {
    setWfLoading(true);
    try {
      const res = await agentApi.runStudyPlanWorkflow({
        subject: wfSubject || "",
        limit: wfLimit,
      });
      setWfResult(res);
      loadRegistry(categoryFilter);
      message.success(`3 阶段学习规划 Workflow 执行完成（耗时 ${res.total_latency_ms} ms）`);
    } catch (err) {
      message.error(err instanceof Error ? err.message : "执行复习计划 Workflow 失败");
    } finally {
      setWfLoading(false);
    }
  };

  const ctx = memory?.context_window;

  return (
    <div className="space-y-4">
      <Alert
        type="info"
        showIcon
        icon={<RobotOutlined />}
        message="LangChain AI Agent 多模态全栈工作台（v1.4.0）"
        description="支持「零 Key 离线确定性规划」与「自备 API Key 在线 ChatOpenAI.bind_tools()」双模切换；命中错题时零前置纯文本直出高清原题图片卡片（诊断/分析模式下卡片置顶、解析紧随其下），并支持卡片右上角四层联动硬删除与会话记忆实时同步。"
      />

      {/* 双模推理引擎切换与 API Key 配置条 */}
      <Card size="small" className="shadow-sm border-slate-200">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <Space wrap size={10}>
            <Text strong className="text-xs text-slate-700">
              Agent 推理引擎：
            </Text>
            <Segmented
              size="small"
              value={agentMode}
              onChange={(v) => handleModeChange(v as "offline" | "online")}
              options={[
                {
                  label: (
                    <Space size={4}>
                      <DatabaseOutlined />
                      <span>离线零 Key 模式（本地向量 RAG + 真实错题库）</span>
                    </Space>
                  ),
                  value: "offline",
                },
                {
                  label: (
                    <Space size={4}>
                      <CloudOutlined />
                      <span>在线大模型模式（自备 API Key · ReAct 多步编排）</span>
                    </Space>
                  ),
                  value: "online",
                },
              ]}
            />
          </Space>

          <Space size={8}>
            {agentMode === "online" ? (
              <Tag color={aiConfig.apiKey.trim() ? "green" : "orange"} className="m-0">
                {aiConfig.apiKey.trim() ? `已就绪 · ${aiConfig.model}` : "待配置 API Key"}
              </Tag>
            ) : (
              <Tag color="blue" className="m-0">
                零费用 · 毫秒级本地确定性路由
              </Tag>
            )}
            <Button
              size="small"
              icon={<SettingOutlined />}
              onClick={() => setShowKeyPanel((v) => !v)}
            >
              {showKeyPanel ? "收起模型配置" : "配置 API Key"}
            </Button>
          </Space>
        </div>

        {showKeyPanel && (
          <div className="mt-3 pt-3 border-t border-slate-100 space-y-2.5 bg-slate-50/70 p-3 rounded-lg">
            <div className="text-xs text-slate-500 flex items-center gap-1.5">
              <KeyOutlined className="text-blue-600" />
              <span>
                与单题 AI 解题弹窗共享本地浏览器配置，API Key 仅保存在本机 <code>localStorage</code>，绝不写入服务端数据库。
              </span>
            </div>
            <Row gutter={[10, 10]}>
              <Col xs={24} md={8}>
                <Select
                  className="w-full"
                  size="small"
                  value={aiConfig.providerId}
                  onChange={handlePresetChange}
                  options={PROVIDER_PRESETS.map((p) => ({ label: p.label, value: p.id }))}
                />
              </Col>
              <Col xs={24} md={8}>
                <Input.Password
                  size="small"
                  value={aiConfig.apiKey}
                  onChange={(e) =>
                    setAiConfig((prev) => ({
                      ...prev,
                      mode: e.target.value.trim() ? "custom_api" : "offline",
                      apiKey: e.target.value,
                    }))
                  }
                  placeholder="粘贴你的 API Key（如 sk-... / AIza...）"
                />
              </Col>
              <Col xs={24} md={4}>
                <Input
                  size="small"
                  value={aiConfig.model}
                  onChange={(e) => setAiConfig((prev) => ({ ...prev, model: e.target.value }))}
                  placeholder="模型名称"
                />
              </Col>
              <Col xs={24} md={4}>
                <Input
                  size="small"
                  value={aiConfig.apiBase}
                  onChange={(e) => setAiConfig((prev) => ({ ...prev, apiBase: e.target.value }))}
                  placeholder="OpenAI 兼容 Base URL"
                />
              </Col>
            </Row>
          </div>
        )}
      </Card>

      <Row gutter={[16, 16]}>
        {/* 左侧主交互区：多轮多模态图文 Agent 对话 + 一键 3 阶段图文复习 Workflow */}
        <Col xs={24} lg={16}>
          <Card className="shadow-sm">
            <Tabs
              defaultActiveKey="chat"
              items={[
                {
                  key: "chat",
                  label: (
                    <span>
                      <RobotOutlined /> 多模态 Agent 错题对话（原图卡片 + 记忆）
                    </span>
                  ),
                  children: (
                    <div className="space-y-4">
                      <div>
                        <Text type="secondary" className="text-xs block mb-2">
                          快捷场景体验（支持直接召回错题本原图卡片，以及跨轮指代“先检索错题 → 再找第一题同类题 → 再诊断考点”）：
                        </Text>
                        <Space wrap size={[6, 6]}>
                          {QUICK_PROMPTS.map((p) => (
                            <Button
                              key={p}
                              size="small"
                              onClick={() => handleSend(p)}
                              disabled={sending || deletingCardId !== null}
                            >
                              {p}
                            </Button>
                          ))}
                        </Space>
                      </div>

                      <div className="bg-slate-50 rounded-xl border border-slate-200 p-4 min-h-[380px] max-h-[640px] overflow-y-auto space-y-4">
                        {bubbles.length === 0 ? (
                          <Empty
                            description="输入自然语言提问或点击上方快捷场景，直接召回带原题图片的多模态错题卡片"
                            className="my-12"
                          />
                        ) : (
                          bubbles.map((b) => {
                            const isUser = b.role === "user";
                            const cards = !isUser ? b.meta?.question_cards || [] : [];
                            const mode = !isUser
                              ? b.meta?.display_mode ||
                                (cards.length > 0 ? "cards_with_analysis" : "text_only")
                              : "text_only";
                            const showCards = !isUser && cards.length > 0;
                            // 方案 1：cards_only 且命中错题卡片时完全跳过前置纯文本气泡，直接渲染原题图片卡片流
                            const showTextBubble = isUser || !showCards || mode !== "cards_only";
                            const cardsOnTop = !isUser && showCards && mode === "cards_with_analysis";

                            const textBubble = showTextBubble ? (
                              <div
                                className={`max-w-[95%] rounded-xl px-4 py-2.5 text-sm ${
                                  isUser
                                    ? "bg-blue-600 text-white whitespace-pre-wrap"
                                    : "bg-white border border-slate-200 text-slate-800 shadow-xs"
                                } ${cardsOnTop ? "mt-2.5" : ""}`}
                              >
                                {isUser ? (
                                  b.content
                                ) : (
                                  <MarkdownKatex content={b.content} className="leading-relaxed" />
                                )}
                              </div>
                            ) : null;

                            const cardsBlock = showCards ? (
                              <div
                                className={`${
                                  showTextBubble && !cardsOnTop ? "mt-2.5 " : ""
                                }w-full space-y-2.5`}
                              >
                                <div className="flex items-center justify-between text-xs text-slate-500 px-0.5">
                                  <Space size={6}>
                                    <FileImageOutlined className="text-blue-600" />
                                    <Text strong className="text-xs text-slate-700">
                                      已实时同步错题本原题卡片（{cards.length} 道，含{" "}
                                      {cards.filter((c) => c.has_image).length} 道原图）
                                    </Text>
                                  </Space>
                                </div>
                                <Image.PreviewGroup>
                                  <div className="space-y-2.5">
                                    {cards.map((card, idx) => (
                                      <AgentQuestionCardView
                                        key={`${b.id}-q-${card.question_id}`}
                                        card={card}
                                        displayIndex={idx + 1}
                                        inBasket={basketItems.some((it) => it.id === card.question_id)}
                                        disabled={sending || deletingCardId !== null}
                                        deleting={deletingCardId === card.question_id}
                                        onToggleBasket={handleToggleBasket}
                                        onFindSimilar={(c) =>
                                          handleSend(`帮我找错题 #${c.question_id} 的同类题举一反三`)
                                        }
                                        onDiagnose={(c) =>
                                          handleSend(
                                            `帮我诊断这道${c.subject}错题的考点和最优解法：${c.stem_preview}`
                                          )
                                        }
                                        onOpenWrongBook={() => navigate("/wrongbook")}
                                        onDelete={(c) => handleDeleteCard(c)}
                                      />
                                    ))}
                                  </div>
                                </Image.PreviewGroup>
                              </div>
                            ) : null;

                            return (
                              <div
                                key={b.id}
                                className={`flex flex-col ${isUser ? "items-end" : "items-start"}`}
                              >
                                {cardsOnTop ? (
                                  <>
                                    {cardsBlock}
                                    {textBubble}
                                  </>
                                ) : (
                                  <>
                                    {textBubble}
                                    {cardsBlock}
                                  </>
                                )}

                                {b.meta && (
                                  <div className="mt-2 flex flex-wrap items-center gap-1.5 text-xs">
                                    <Tag
                                      color={b.meta.mode === "online" ? "green" : "blue"}
                                      className="m-0"
                                    >
                                      {b.meta.mode === "online" ? "在线 LLM 模式" : "离线零 Key 模式"}
                                    </Tag>
                                    <Tag color="geekblue" className="m-0">
                                      Trace: {b.meta.trace_id}
                                    </Tag>
                                    {b.meta.steps.length > 0 ? (
                                      b.meta.steps.map((s) => (
                                        <Tag
                                          key={`${b.id}-${s.step}`}
                                          color={s.ok ? "success" : "error"}
                                          className="m-0"
                                        >
                                          Tool: {s.tool} ({s.latency_ms} ms)
                                        </Tag>
                                      ))
                                    ) : (
                                      <Tag color="cyan" className="m-0">
                                        {b.meta.mode === "online" ? "大模型直接对话" : "离线对话引导（未触发搜题）"}
                                      </Tag>
                                    )}
                                    {b.meta.used_memory && (
                                      <Tag color="purple" className="m-0">
                                        命中多轮指代记忆
                                      </Tag>
                                    )}
                                    <Tag color="default" className="m-0">
                                      溯源引用: {b.meta.citations.length} 项
                                    </Tag>
                                    <Text type="secondary">总耗时 {b.meta.total_latency_ms} ms</Text>
                                  </div>
                                )}
                              </div>
                            );
                          })
                        )}
                      </div>

                      <Space.Compact className="w-full">
                        <Input
                          value={query}
                          onChange={(e) => setQuery(e.target.value)}
                          onPressEnter={() => handleSend()}
                          placeholder={
                            agentMode === "online"
                              ? "在线大模型模式（支持自由对话 + 自动调错题工具）：可任意提问、追问或检索错题..."
                              : "离线规则模式（零 Key）：可打招呼，或输入如“把我错题本里最新的那道错题发给我”“最新三道错题”"
                          }
                          disabled={sending || deletingCardId !== null}
                        />
                        <Button
                          type="primary"
                          icon={<SendOutlined />}
                          loading={sending}
                          disabled={sending || deletingCardId !== null}
                          onClick={() => handleSend()}
                        >
                          发送执行
                        </Button>
                      </Space.Compact>
                    </div>
                  ),
                },
                {
                  key: "workflow",
                  label: (
                    <span>
                      <NodeIndexOutlined /> 三阶段智能复习 Workflow（带原图卡片）
                    </span>
                  ),
                  children: (
                    <div className="space-y-4">
                      <div className="flex flex-wrap items-center gap-3 bg-slate-50 p-3 rounded-xl border border-slate-200">
                        <Select
                          allowClear
                          placeholder="全部学科"
                          style={{ width: 160 }}
                          value={wfSubject || undefined}
                          onChange={(v) => setWfSubject(v || "")}
                          options={SUBJECT_OPTIONS.map((s) => ({ label: s, value: s }))}
                        />
                        <Space>
                          <Text type="secondary">规划题数：</Text>
                          <InputNumber
                            min={1}
                            max={10}
                            value={wfLimit}
                            onChange={(v) => setWfLimit(Number(v || 5))}
                          />
                        </Space>
                        <Button
                          type="primary"
                          icon={<ThunderboltOutlined />}
                          loading={wfLoading}
                          onClick={handleRunWorkflow}
                        >
                          一键运行 3 阶段复习规划 Workflow
                        </Button>
                      </div>

                      {!wfResult ? (
                        <Empty
                          description="点击上方按钮串联执行：到期错题召回 → 批量 5 维考点诊断 → 个性化原题图文复习清单"
                          className="my-10"
                        />
                      ) : (
                        <div className="space-y-4">
                          <Alert
                            type="success"
                            showIcon
                            icon={<CheckCircleOutlined />}
                            message={`Workflow ${wfResult.workflow_id} 已完成（总耗时 ${wfResult.total_latency_ms} ms）`}
                            description={wfResult.plan_summary}
                          />

                          <Steps
                            size="small"
                            current={wfResult.stages.length}
                            items={wfResult.stages.map((st) => ({
                              title: st.name,
                              status: "finish",
                              description: `${st.output_summary}（${st.latency_ms} ms）`,
                            }))}
                          />

                          {wfResult.priority_knowledge_points.length > 0 && (
                            <div className="flex flex-wrap items-center gap-2">
                              <Text strong>今日优先攻克考点：</Text>
                              {wfResult.priority_knowledge_points.map((kp) => (
                                <Tag key={kp} color="volcano">
                                  {kp}
                                </Tag>
                              ))}
                            </div>
                          )}

                          <Image.PreviewGroup>
                            <div className="space-y-3">
                              {wfResult.action_items.map((item, idx) => (
                                <Card
                                  key={item.question_id}
                                  size="small"
                                  className="bg-slate-50/70 border-slate-200"
                                >
                                  <div className="flex flex-wrap items-start justify-between gap-2 pb-2 border-b border-slate-100">
                                    <Space wrap size={6}>
                                      <span className="inline-flex items-center justify-center px-2.5 py-0.5 rounded-full bg-slate-900 text-white text-xs font-semibold">
                                        #{idx + 1}
                                      </span>
                                      <span className="text-[11px] text-slate-400">
                                        记录 ID:{item.question_id}
                                      </span>
                                      <Tag color="blue" className="m-0">
                                        {item.subject}
                                      </Tag>
                                      <Tag color={item.is_due_now ? "red" : "cyan"} className="m-0">
                                        {item.is_due_now ? "今日到期" : "即将到期"}
                                      </Tag>
                                      <Tag color="volcano" className="m-0">
                                        错 {item.wrong_count} 次
                                      </Tag>
                                      <Tag color="gold" className="m-0">
                                        预计 {item.estimated_minutes} 分钟
                                      </Tag>
                                      {item.has_image && item.source_img_url && (
                                        <Tag color="cyan" icon={<FileImageOutlined />} className="m-0">
                                          原题裁剪图
                                        </Tag>
                                      )}
                                    </Space>
                                    <Button
                                      size="small"
                                      type="link"
                                      icon={<LinkOutlined />}
                                      onClick={() => navigate("/wrongbook")}
                                    >
                                      去错题本
                                    </Button>
                                  </div>

                                  {/* 若该错题有原题图片，优先展示高清原图；否则展示结构化题干 */}
                                  <div className="mt-2.5 space-y-2.5">
                                    {item.has_image && item.source_img_url ? (
                                      <div className="rounded-lg border border-slate-200 bg-white p-2.5 flex flex-col items-center">
                                        <Image
                                          src={item.source_img_url}
                                          alt={`复习错题 #${idx + 1}（记录 ID:${item.question_id}）原图`}
                                          style={{ maxHeight: 240, objectFit: "contain" }}
                                          className="rounded max-w-full"
                                        />
                                        <div className="mt-1 text-[11px] text-slate-400">
                                          原题裁剪图 · 点击放大自测
                                        </div>
                                      </div>
                                    ) : (
                                      <div className="rounded-lg border border-slate-200 bg-white p-2.5 text-sm">
                                        <StructuredStem stem={item.stem_text || item.stem_preview} />
                                      </div>
                                    )}

                                    <div className="rounded-lg bg-white border border-slate-200/80 p-2.5 text-xs text-slate-700 space-y-1">
                                      <div>
                                        <Text strong>推荐最优解法：</Text>
                                        {item.recommended_method}
                                      </div>
                                      {item.associated_knowledge.length > 0 && (
                                        <div>
                                          <Text strong>关联考点：</Text>
                                          {item.associated_knowledge.join("、")}
                                        </div>
                                      )}
                                      {item.error_diagnosis && (
                                        <div>
                                          <Text strong>易错避坑：</Text>
                                          {item.error_diagnosis}
                                        </div>
                                      )}
                                    </div>

                                    {(item.answer_text || (item.has_image && item.stem_text)) && (
                                      <Collapse
                                        size="small"
                                        ghost
                                        items={[
                                          {
                                            key: "detail",
                                            label: (
                                              <span className="text-xs text-slate-500">
                                                展开参考答案与 OCR 题干文字
                                              </span>
                                            ),
                                            children: (
                                              <div className="space-y-2 text-xs">
                                                {item.has_image && item.stem_text && (
                                                  <div className="rounded bg-white border border-slate-200 p-2">
                                                    <div className="text-slate-400 mb-1">OCR 识别题干：</div>
                                                    <StructuredStem stem={item.stem_text} />
                                                  </div>
                                                )}
                                                {item.answer_text && (
                                                  <div className="rounded bg-emerald-50/50 border border-emerald-200 p-2">
                                                    <div className="text-emerald-700 font-medium mb-1">
                                                      参考答案与解析：
                                                    </div>
                                                    <MarkdownKatex content={item.answer_text} />
                                                  </div>
                                                )}
                                              </div>
                                            ),
                                          },
                                        ]}
                                      />
                                    )}
                                  </div>
                                </Card>
                              ))}
                            </div>
                          </Image.PreviewGroup>
                        </div>
                      )}
                    </div>
                  ),
                },
              ]}
            />
          </Card>
        </Col>

        {/* 右侧观测区：Context Window Token 预算 + 工具注册中心遥测 */}
        <Col xs={24} lg={8} className="space-y-4">
          <Card
            size="small"
            title="Context Window 与会话记忆"
            extra={
              <Button
                size="small"
                danger
                type="text"
                icon={<DeleteOutlined />}
                disabled={sending || deletingCardId !== null}
                onClick={handleClearMemory}
              >
                清空
              </Button>
            }
            className="shadow-sm"
          >
            <div className="space-y-2.5 text-xs">
              <div className="flex justify-between">
                <Text type="secondary">会话 ID</Text>
                <Text code>{sessionId}</Text>
              </div>
              <div className="flex justify-between">
                <Text type="secondary">Token 预算占用</Text>
                <Text strong>
                  {ctx?.used_tokens ?? 0} / {ctx?.max_tokens ?? 1600} tokens
                </Text>
              </div>
              <Progress
                percent={ctx?.utilization_pct ?? 0}
                size="small"
                status={(ctx?.utilization_pct ?? 0) > 85 ? "exception" : "active"}
              />
              <div className="flex justify-between">
                <Text type="secondary">已累计轮次 / 自动压缩轮次</Text>
                <Text>
                  {memory?.turn_count ?? 0} 轮 / 已压缩 {ctx?.compressed_turns ?? 0} 轮
                </Text>
              </div>
              <div className="flex justify-between">
                <Text type="secondary">记忆实体（最近学科）</Text>
                <Tag color="blue" className="m-0">
                  {memory?.entities?.last_subject || "未锁定"}
                </Tag>
              </div>
              {ctx?.summary_text && (
                <Paragraph className="bg-amber-50 border border-amber-200 rounded p-2 text-xs mb-0">
                  <Text strong>滚动压缩摘要：</Text>
                  {ctx.summary_text}
                </Paragraph>
              )}
            </div>
          </Card>

          <Card
            size="small"
            title={
              <span>
                <ApiOutlined /> Agent 工具动态注册中心
              </span>
            }
            extra={
              <Button
                size="small"
                type="text"
                icon={<ReloadOutlined />}
                loading={loadingTools}
                onClick={() => loadRegistry(categoryFilter)}
              />
            }
            className="shadow-sm"
          >
            <Segmented
              block
              size="small"
              className="mb-3"
              value={categoryFilter}
              onChange={(v) => setCategoryFilter(String(v))}
              options={[
                { label: "全部", value: "all" },
                { label: "检索", value: "retrieval" },
                { label: "复习", value: "memory_review" },
                { label: "诊断", value: "reasoning" },
                { label: "学情", value: "analytics" },
              ]}
            />
            <div className="space-y-2 max-h-[340px] overflow-y-auto">
              {tools.map((t) => {
                const cat = CATEGORY_LABELS[t.category] || { text: t.category, color: "default" };
                return (
                  <div key={t.name} className="p-2.5 rounded-lg border border-slate-200 bg-slate-50/60">
                    <div className="flex items-center justify-between gap-1">
                      <Text strong className="text-xs truncate">
                        {t.name}
                      </Text>
                      <Tag color={cat.color} className="m-0 text-[11px]">
                        {cat.text}
                      </Tag>
                    </div>
                    <div className="text-[11px] text-slate-500 mt-1">{t.description}</div>
                    <div className="flex items-center justify-between text-[11px] text-slate-400 mt-1.5">
                      <span>调用：{t.telemetry.calls} 次</span>
                      <span>
                        <Badge status="processing" /> 平均 {t.telemetry.avg_latency_ms} ms
                      </span>
                    </div>
                  </div>
                );
              })}
            </div>
          </Card>
        </Col>
      </Row>
    </div>
  );
};
