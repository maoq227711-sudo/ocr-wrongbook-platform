/** AI Agent 智能工作台主容器：编排多轮多模态对话、三阶段复习工作流与会话记忆同步 */

import React, { useCallback, useEffect, useRef, useState } from "react";
import { Alert, Button, Card, Col, Empty, Image, Input, Row, Space, Tabs, Tag, Typography, message } from "antd";
import { FileImageOutlined, NodeIndexOutlined, RobotOutlined, SendOutlined } from "@ant-design/icons";
import { useNavigate } from "react-router-dom";
import { isHandledApiError } from "../api/client";
import { agentApi, questionApi } from "../api/endpoints";
import { MarkdownKatex } from "../components/MarkdownKatex";
import { AgentConfigBar } from "../components/agent/AgentConfigBar";
import { AgentQuestionCardView } from "../components/agent/AgentQuestionCards";
import { AgentSidebarPanel } from "../components/agent/AgentSidebarPanel";
import { AgentWorkflowPanel } from "../components/agent/AgentWorkflowPanel";
import {
  LLM_PROVIDER_PRESETS,
  QUICK_PROMPTS,
  getAgentSessionStorageKey,
  loadStoredAgentConfig,
  loadUserAgentSessionId,
  newAgentSessionId,
  restoreBubblesFromSnapshot,
  saveStoredAgentConfig,
  shouldCommitSessionResponse,
  type ChatBubble,
  type StoredAgentConfig,
} from "../components/agent/agentConfig";
import { useAuthStore } from "../stores/authStore";
import { useBasketStore } from "../stores/basketStore";
import type {
  AgentMemorySnapshot,
  AgentQuestionCard,
  AgentToolSpec,
  StudyPlanWorkflowResponse,
} from "../types";

const { Text } = Typography;

export const AgentWorkbenchPage: React.FC = () => {
  const navigate = useNavigate();
  const currentUserId = useAuthStore((s) => s.user?.id);
  const basketItems = useBasketStore((s) => s.items);
  const addBasketItem = useBasketStore((s) => s.addItem);
  const removeBasketItem = useBasketStore((s) => s.removeItem);

  const [sessionId, setSessionId] = useState<string>(() =>
    loadUserAgentSessionId(useAuthStore.getState().user?.id)
  );
  const activeSessionIdRef = useRef<string>(sessionId);
  const [tools, setTools] = useState<AgentToolSpec[]>([]);
  const [categoryFilter, setCategoryFilter] = useState<string>("all");
  const [loadingTools, setLoadingTools] = useState(false);

  const [aiConfig, setAiConfig] = useState<StoredAgentConfig>(loadStoredAgentConfig);
  const [agentMode, setAgentMode] = useState<"offline" | "online">(() => {
    const cfg = loadStoredAgentConfig();
    return cfg.mode === "online" && Boolean(cfg.apiKey.trim()) ? "online" : "offline";
  });
  const [showKeyPanel, setShowKeyPanel] = useState<boolean>(false);
  const configHydratedRef = useRef<boolean>(false);

  const [memory, setMemory] = useState<AgentMemorySnapshot | null>(null);
  const [bubbles, setBubbles] = useState<ChatBubble[]>([]);
  const [query, setQuery] = useState("");
  const [sending, setSending] = useState(false);
  const [deletingCardId, setDeletingCardId] = useState<number | null>(null);

  const [wfSubject, setWfSubject] = useState<string>("");
  const [wfLimit, setWfLimit] = useState<number>(5);
  const [wfLoading, setWfLoading] = useState(false);
  const [wfResult, setWfResult] = useState<StudyPlanWorkflowResponse | null>(null);

  useEffect(() => {
    const nextSid = loadUserAgentSessionId(currentUserId);
    if (activeSessionIdRef.current !== nextSid) {
      activeSessionIdRef.current = nextSid;
      setSending(false);
      setSessionId(nextSid);
      setBubbles([]);
      setMemory(null);
      setWfResult(null);
    }
  }, [currentUserId]);

  useEffect(() => {
    if (!configHydratedRef.current) {
      configHydratedRef.current = true;
      return;
    }
    saveStoredAgentConfig(aiConfig);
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
        if (isCancelled?.() || activeSessionIdRef.current !== targetSid) {
          return;
        }
        setMemory(snap);
        if (hydrateBubbles && snap.exists && snap.history.length > 0) {
          setBubbles((prev) => {
            if (prev.length > 0) return prev;
            return restoreBubblesFromSnapshot(targetSid, snap);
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
    setAiConfig((prev) => ({ ...prev, mode: nextMode }));
    if (nextMode === "online" && !aiConfig.apiKey.trim()) {
      setShowKeyPanel(true);
      message.info("请先填入你自己的 OpenAI 兼容 API Key（仅存本机浏览器，不入库）");
    }
  };

  const handlePresetChange = (presetId: string) => {
    const preset = LLM_PROVIDER_PRESETS.find((p) => p.id === presetId) || LLM_PROVIDER_PRESETS[0];
    setAiConfig((prev) => ({
      ...prev,
      providerId: preset.id,
      baseUrl: preset.apiBase,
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

    const requestSid = activeSessionIdRef.current;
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
        session_id: requestSid,
        mode: agentMode,
        ...(agentMode === "online"
          ? {
              api_key: aiConfig.apiKey.trim(),
              base_url: aiConfig.baseUrl.trim() || undefined,
              model: aiConfig.model.trim() || undefined,
            }
          : {}),
      });
      // 防会话切换/新建竞态：若响应返回时已切到新会话，丢弃过期响应不污染当前界面
      if (!shouldCommitSessionResponse(requestSid, activeSessionIdRef.current)) {
        return;
      }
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
      loadRegistry(categoryFilter);
    } catch (err) {
      if (shouldCommitSessionResponse(requestSid, activeSessionIdRef.current)) {
        message.error(err instanceof Error ? err.message : "Agent 对话调用失败");
      }
    } finally {
      if (shouldCommitSessionResponse(requestSid, activeSessionIdRef.current)) {
        setSending(false);
      }
    }
  };

  const handleDeleteCard = async (card: AgentQuestionCard) => {
    setDeletingCardId(card.question_id);
    try {
      await questionApi.remove(card.question_id);
      useBasketStore.getState().removeItem(card.question_id);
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
      setWfResult((prev) => {
        if (!prev) return prev;
        const nextActionItems = prev.action_items.filter((it) => it.question_id !== card.question_id);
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
      const nextSid = newAgentSessionId();
      activeSessionIdRef.current = nextSid;
      setSending(false);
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

  const busy = sending || deletingCardId !== null;

  return (
    <div className="space-y-4">
      <Alert
        type="info"
        showIcon
        icon={<RobotOutlined />}
        message="LangChain AI Agent 多模态全栈工作台"
        description="支持「零 Key 离线确定性规划」与「自备 API Key 在线 ChatOpenAI.bind_tools()」双模切换；命中错题时零前置纯文本直出高清原题图片卡片，并支持卡片右上角四层联动硬删除与会话记忆实时同步。"
      />

      <AgentConfigBar
        agentMode={agentMode}
        aiConfig={aiConfig}
        showKeyPanel={showKeyPanel}
        onModeChange={handleModeChange}
        onToggleKeyPanel={() => setShowKeyPanel((v) => !v)}
        onPresetChange={handlePresetChange}
        onConfigChange={(patch) => {
          setAiConfig((prev) => {
            const next = { ...prev, ...patch };
            if (patch.mode && patch.mode !== agentMode) {
              setAgentMode(patch.mode);
            }
            return next;
          });
        }}
      />

      <Row gutter={[16, 16]}>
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
                            <Button key={p} size="small" onClick={() => handleSend(p)} disabled={busy}>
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
                              ? b.meta?.display_mode || (cards.length > 0 ? "cards_with_analysis" : "text_only")
                              : "text_only";
                            const showCards = !isUser && cards.length > 0;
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
                              <div className={`${showTextBubble && !cardsOnTop ? "mt-2.5 " : ""}w-full space-y-2.5`}>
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
                                        disabled={busy}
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
                              <div key={b.id} className={`flex flex-col ${isUser ? "items-end" : "items-start"}`}>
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
                                    <Tag color={b.meta.mode === "online" ? "green" : "blue"} className="m-0">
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
                          disabled={busy}
                        />
                        <Button
                          type="primary"
                          icon={<SendOutlined />}
                          loading={sending}
                          disabled={busy}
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
                    <AgentWorkflowPanel
                      subject={wfSubject}
                      limit={wfLimit}
                      loading={wfLoading}
                      result={wfResult}
                      onSubjectChange={setWfSubject}
                      onLimitChange={setWfLimit}
                      onRun={handleRunWorkflow}
                      onOpenWrongBook={() => navigate("/wrongbook")}
                    />
                  ),
                },
              ]}
            />
          </Card>
        </Col>

        <Col xs={24} lg={8}>
          <AgentSidebarPanel
            sessionId={sessionId}
            memory={memory}
            tools={tools}
            categoryFilter={categoryFilter}
            loadingTools={loadingTools}
            disabledActions={busy}
            onCategoryChange={setCategoryFilter}
            onReloadTools={() => loadRegistry(categoryFilter)}
            onClearMemory={handleClearMemory}
          />
        </Col>
      </Row>
    </div>
  );
};
