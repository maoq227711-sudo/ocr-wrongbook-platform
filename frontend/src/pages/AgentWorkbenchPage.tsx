/** AI Agent 智能工作台：LangChain 工具动态发现、多轮记忆与 Context Window 预算、三阶段学习复习 Workflow */

import React, { useCallback, useEffect, useState } from "react";
import {
  Alert,
  Badge,
  Button,
  Card,
  Col,
  Empty,
  Input,
  InputNumber,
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
  CheckCircleOutlined,
  DeleteOutlined,
  NodeIndexOutlined,
  ReloadOutlined,
  RobotOutlined,
  SendOutlined,
  ThunderboltOutlined,
} from "@ant-design/icons";
import { agentApi } from "../api/endpoints";
import {
  SUBJECT_OPTIONS,
  type AgentChatResponse,
  type AgentMemorySnapshot,
  type AgentToolSpec,
  type StudyPlanWorkflowResponse,
} from "../types";

const { Text, Paragraph } = Typography;

interface ChatBubble {
  id: string;
  role: "user" | "assistant";
  content: string;
  meta?: AgentChatResponse;
}

const QUICK_PROMPTS = [
  "帮我检索高等数学里洛必达法则相关错题",
  "把刚才第一题的同类题找出来",
  "帮我诊断一下刚才这道题的考点和最优解法",
  "今天有哪些到期错题需要按艾宾浩斯曲线复习？",
  "汇总我近 30 天的学情薄弱知识点",
];

const CATEGORY_LABELS: Record<string, { text: string; color: string }> = {
  retrieval: { text: "语义检索", color: "blue" },
  memory_review: { text: "遗忘召回", color: "cyan" },
  reasoning: { text: "考点诊断", color: "purple" },
  analytics: { text: "学情统计", color: "green" },
};

export const AgentWorkbenchPage: React.FC = () => {
  const [sessionId] = useState<string>(() => `web-agent-${Date.now().toString(36)}`);
  const [tools, setTools] = useState<AgentToolSpec[]>([]);
  const [categoryFilter, setCategoryFilter] = useState<string>("all");
  const [loadingTools, setLoadingTools] = useState(false);

  const [memory, setMemory] = useState<AgentMemorySnapshot | null>(null);
  const [bubbles, setBubbles] = useState<ChatBubble[]>([]);
  const [query, setQuery] = useState("");
  const [sending, setSending] = useState(false);

  // 复习计划 Workflow 状态
  const [wfSubject, setWfSubject] = useState<string>("");
  const [wfLimit, setWfLimit] = useState<number>(5);
  const [wfLoading, setWfLoading] = useState(false);
  const [wfResult, setWfResult] = useState<StudyPlanWorkflowResponse | null>(null);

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

  const loadMemory = useCallback(async () => {
    try {
      const snap = await agentApi.getMemory(sessionId);
      setMemory(snap);
    } catch {
      // 初始空会话忽略错误
    }
  }, [sessionId]);

  useEffect(() => {
    loadRegistry(categoryFilter);
  }, [categoryFilter, loadRegistry]);

  useEffect(() => {
    loadMemory();
  }, [loadMemory]);

  const handleSend = async (customText?: string) => {
    const clean = (customText ?? query).trim();
    if (!clean || sending) return;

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
        mode: "offline",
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

  const handleClearMemory = async () => {
    try {
      await agentApi.clearMemory(sessionId);
      setBubbles([]);
      await loadMemory();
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
        message="LangChain AI Agent 全栈工作台（v1.2.0）"
        description="基于 LangChain Core + 标准 MCP 双模单源引擎，实时展示工具动态注册发现、多租户隔离记忆、Context Window Token 预算压缩及 3 阶段复习规划 Workflow。"
      />

      <Row gutter={[16, 16]}>
        {/* 左侧主交互区：多轮 Agent 对话 + 一键 3 阶段复习 Workflow */}
        <Col xs={24} lg={16}>
          <Card className="shadow-sm">
            <Tabs
              defaultActiveKey="chat"
              items={[
                {
                  key: "chat",
                  label: (
                    <span>
                      <RobotOutlined /> 多轮 Agent 错题对话（Tool Use + 记忆）
                    </span>
                  ),
                  children: (
                    <div className="space-y-4">
                      <div>
                        <Text type="secondary" className="text-xs block mb-2">
                          快捷场景测试（按顺序点击可体验跨轮指代消解：“先检索高数错题 → 再找第一题同类题 → 再诊断这道题考点”）：
                        </Text>
                        <Space wrap size={[6, 6]}>
                          {QUICK_PROMPTS.map((p) => (
                            <Button key={p} size="small" onClick={() => handleSend(p)} disabled={sending}>
                              {p}
                            </Button>
                          ))}
                        </Space>
                      </div>

                      <div className="bg-slate-50 rounded-xl border border-slate-200 p-4 min-h-[340px] max-h-[460px] overflow-y-auto space-y-3">
                        {bubbles.length === 0 ? (
                          <Empty
                            description="输入自然语言提问或点击上方快捷场景，实时观测 LangChain Tool Calling 与多轮记忆"
                            className="my-12"
                          />
                        ) : (
                          bubbles.map((b) => (
                            <div
                              key={b.id}
                              className={`flex flex-col ${b.role === "user" ? "items-end" : "items-start"}`}
                            >
                              <div
                                className={`max-w-[92%] rounded-xl px-4 py-2.5 text-sm whitespace-pre-wrap ${
                                  b.role === "user"
                                    ? "bg-blue-600 text-white"
                                    : "bg-white border border-slate-200 text-slate-800 shadow-xs"
                                }`}
                              >
                                {b.content}
                              </div>

                              {b.meta && (
                                <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-xs">
                                  <Tag color="geekblue" className="m-0">
                                    Trace: {b.meta.trace_id}
                                  </Tag>
                                  {b.meta.steps.map((s) => (
                                    <Tag
                                      key={`${b.id}-${s.step}`}
                                      color={s.ok ? "success" : "error"}
                                      className="m-0"
                                    >
                                      Tool: {s.tool} ({s.latency_ms} ms)
                                    </Tag>
                                  ))}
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
                          ))
                        )}
                      </div>

                      <Space.Compact className="w-full">
                        <Input
                          value={query}
                          onChange={(e) => setQuery(e.target.value)}
                          onPressEnter={() => handleSend()}
                          placeholder="例如：帮我查一下高等数学极限相关错题，或者问“把刚才第一题的同类题找出来”"
                          disabled={sending}
                        />
                        <Button
                          type="primary"
                          icon={<SendOutlined />}
                          loading={sending}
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
                      <NodeIndexOutlined /> 三阶段智能复习 Workflow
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
                          <InputNumber min={1} max={10} value={wfLimit} onChange={(v) => setWfLimit(Number(v || 5))} />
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
                          description="点击上方按钮串联执行：到期错题召回 → 批量 5 维考点诊断 → 个性化复习计划合成"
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

                          <div className="space-y-2.5">
                            {wfResult.action_items.map((item, idx) => (
                              <Card key={item.question_id} size="small" className="bg-slate-50/70">
                                <div className="flex items-start justify-between gap-2">
                                  <div className="font-medium text-slate-800">
                                    {idx + 1}. [{item.subject}] {item.stem_preview}
                                  </div>
                                  <Space size={4} className="shrink-0">
                                    <Tag color={item.is_due_now ? "red" : "blue"}>
                                      {item.is_due_now ? "今日到期" : "即将到期"}
                                    </Tag>
                                    <Tag color="gold">预计 {item.estimated_minutes} 分钟</Tag>
                                  </Space>
                                </div>
                                <div className="mt-2 text-xs text-slate-600 space-y-1">
                                  <div>
                                    <Text strong>推荐最优解法：</Text>
                                    {item.recommended_method}
                                  </div>
                                  {item.error_diagnosis && (
                                    <div>
                                      <Text strong>易错避坑：</Text>
                                      {item.error_diagnosis}
                                    </div>
                                  )}
                                </div>
                              </Card>
                            ))}
                          </div>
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
              <Button size="small" danger type="text" icon={<DeleteOutlined />} onClick={handleClearMemory}>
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
