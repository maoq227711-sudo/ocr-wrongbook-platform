/** 双模式 AI 辅助解题弹窗：支持「离线 113 类知识库」与「用户自定义 API Key（仅填 Key 即用，支持看图解题）」自由切换 */

import React, { useEffect, useRef, useState } from "react";
import { Alert, Button, Card, Divider, Input, Modal, Select, Space, Spin, Tag, message } from "antd";
import {
  ApiOutlined,
  BulbOutlined,
  CheckCircleOutlined,
  DatabaseOutlined,
  MessageOutlined,
  SendOutlined,
  StarFilled,
  ThunderboltOutlined,
} from "@ant-design/icons";
import { questionApi, streamAiChat } from "../api/endpoints";
import type { AiChatMessage, AiSuggestResult } from "../types";
import { MarkdownKatex } from "./MarkdownKatex";

interface AiAssistantModalProps {
  open: boolean;
  onClose: () => void;
  subject: string;
  stemText: string;
  taskId?: number | null;
  questionId?: number | null;
  hasImage?: boolean;
  onApplyResult?: (result: AiSuggestResult, action: "answer" | "note" | "all") => void;
}

interface ProviderPreset {
  id: string;
  label: string;
  apiBase: string;
  defaultModel: string;
  supportsVision: boolean;
  hint: string;
}

const PROVIDER_PRESETS: ProviderPreset[] = [
  {
    id: "gemini",
    label: "Google Gemini（AI Studio 免费 Key · 推荐看图）",
    apiBase: "https://generativelanguage.googleapis.com/v1beta/openai",
    defaultModel: "gemini-2.5-flash",
    supportsVision: true,
    hint: "使用 Google 账号在 aistudio.google.com 免费获取 API Key，支持直接看原图解高数题",
  },
  {
    id: "zhipu",
    label: "智谱 GLM-4V-Flash（免费看图模型）",
    apiBase: "https://open.bigmodel.cn/api/paas/v4",
    defaultModel: "glm-4v-flash",
    supportsVision: true,
    hint: "在 bigmodel.cn 免费注册领取 Key，支持多模态视觉解题",
  },
  {
    id: "deepseek",
    label: "DeepSeek（高性价比推理模型）",
    apiBase: "https://api.deepseek.com/v1",
    defaultModel: "deepseek-chat",
    supportsVision: false,
    hint: "DeepSeek 文本推理极强，会自动基于 OCR 题干生成深度解法分析",
  },
  {
    id: "qwen",
    label: "通义千问 Qwen-VL（阿里云百炼）",
    apiBase: "https://dashscope.aliyuncs.com/compatible-mode/v1",
    defaultModel: "qwen-vl-max",
    supportsVision: true,
    hint: "支持直接看单题高清原图推导数学公式与步骤",
  },
  {
    id: "custom",
    label: "自定义 OpenAI 兼容接口（含本地 Ollama）",
    apiBase: "https://api.openai.com/v1",
    defaultModel: "gpt-4o-mini",
    supportsVision: true,
    hint: "兼容任意遵循 OpenAI /v1/chat/completions 协议的服务",
  },
];

const AI_CONFIG_KEY = "ocr_wrongbook_ai_user_config";

interface StoredAiConfig {
  mode: "offline" | "custom_api";
  providerId: string;
  apiKey: string;
  apiBase: string;
  model: string;
}

function loadAiConfig(): StoredAiConfig {
  try {
    const raw = localStorage.getItem(AI_CONFIG_KEY);
    if (raw) return JSON.parse(raw) as StoredAiConfig;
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

export const AiAssistantModal: React.FC<AiAssistantModalProps> = ({
  open,
  onClose,
  subject,
  stemText,
  taskId,
  questionId,
  hasImage = false,
  onApplyResult,
}) => {
  const [config, setConfig] = useState<StoredAiConfig>(loadAiConfig);
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<AiSuggestResult | null>(null);

  // SSE 流式多轮追问状态
  const [chatHistory, setChatHistory] = useState<AiChatMessage[]>([]);
  const [chatInput, setChatInput] = useState("");
  const [streaming, setStreaming] = useState(false);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    localStorage.setItem(AI_CONFIG_KEY, JSON.stringify(config));
  }, [config]);

  // 每次打开新题目或关闭弹窗时重置结果与中断进行中的流式请求
  useEffect(() => {
    if (open) {
      setResult(null);
      setChatHistory([]);
      setChatInput("");
      setStreaming(false);
    } else {
      abortRef.current?.abort();
      abortRef.current = null;
    }
    return () => {
      abortRef.current?.abort();
    };
  }, [open, taskId, questionId]);

  const activePreset = PROVIDER_PRESETS.find((p) => p.id === config.providerId) || PROVIDER_PRESETS[0];

  const handleProviderChange = (providerId: string) => {
    const preset = PROVIDER_PRESETS.find((p) => p.id === providerId) || PROVIDER_PRESETS[0];
    setConfig((prev) => ({
      ...prev,
      providerId,
      apiBase: preset.apiBase,
      model: preset.defaultModel,
    }));
  };

  const handleAnalyze = async () => {
    const safeStem = stemText.trim() || `${subject}单题截图`;
    if (config.mode === "custom_api" && !config.apiKey.trim()) {
      message.warning("请先粘贴你的 API Key，或切换为左侧「离线知识库模式」");
      return;
    }
    setLoading(true);
    try {
      const res = await questionApi.aiSuggest({
        subject,
        stem_text: safeStem,
        mode: config.mode,
        task_id: taskId ?? undefined,
        question_id: questionId ?? undefined,
        api_key: config.mode === "custom_api" ? config.apiKey.trim() : undefined,
        api_base: config.mode === "custom_api" ? config.apiBase.trim() : undefined,
        model: config.mode === "custom_api" ? config.model.trim() : undefined,
      });
      setResult(res);
      message.success(
        res.mode === "llm"
          ? `在线大模型（${res.used_model || config.model}）分析完成！`
          : `离线知识库命中「${res.matched_rule_title}」`
      );
    } finally {
      setLoading(false);
    }
  };

  const handleSendFollowup = async (presetText?: string) => {
    const qText = (presetText ?? chatInput).trim();
    if (!qText || streaming) return;
    if (config.mode === "custom_api" && !config.apiKey.trim()) {
      message.warning("请先填写你的 API Key，或切换为左侧「离线知识库模式」");
      return;
    }

    const safeStem = stemText.trim() || `${subject}单题截图`;
    const priorHistory = chatHistory;
    setChatInput("");
    setChatHistory([...priorHistory, { role: "user", content: qText }, { role: "assistant", content: "" }]);
    setStreaming(true);

    const controller = new AbortController();
    abortRef.current = controller;

    try {
      await streamAiChat(
        {
          subject,
          stem_text: safeStem,
          question: qText,
          history: priorHistory,
          mode: config.mode,
          task_id: taskId ?? undefined,
          question_id: questionId ?? undefined,
          api_key: config.mode === "custom_api" ? config.apiKey.trim() : undefined,
          api_base: config.mode === "custom_api" ? config.apiBase.trim() : undefined,
          model: config.mode === "custom_api" ? config.model.trim() : undefined,
        },
        {
          onDelta: (chunk) => {
            setChatHistory((prev) => {
              if (prev.length === 0) return prev;
              const copy = [...prev];
              const last = copy[copy.length - 1];
              copy[copy.length - 1] = { ...last, content: last.content + chunk };
              return copy;
            });
          },
          onError: (errMsg) => {
            setChatHistory((prev) => {
              if (prev.length === 0) return prev;
              const copy = [...prev];
              const last = copy[copy.length - 1];
              copy[copy.length - 1] = { ...last, content: last.content || `⚠️ ${errMsg}` };
              return copy;
            });
          },
        },
        controller.signal
      );
    } catch (err) {
      if ((err as Error)?.name !== "AbortError") {
        message.error((err as Error)?.message || "流式追问请求中断");
      }
    } finally {
      setStreaming(false);
      abortRef.current = null;
    }
  };

  return (
    <Modal
      open={open}
      onCancel={onClose}
      width={780}
      footer={null}
      title={
        <Space>
          <BulbOutlined className="text-blue-600" />
          <span>AI 错题思路导航（考点联想 · 可行解法 · 最优策略）</span>
        </Space>
      }
    >
      <div className="space-y-4 pt-1">
        {/* 第一步：双模式选择卡片（离线知识库 vs 自填 API Key） */}
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div
            onClick={() => setConfig((c) => ({ ...c, mode: "offline" }))}
            className={`cursor-pointer rounded-xl border-2 p-3.5 transition-all ${
              config.mode === "offline"
                ? "border-blue-600 bg-blue-50/70 shadow-sm"
                : "border-slate-200 hover:border-slate-300 bg-white"
            }`}
          >
            <div className="flex items-center justify-between mb-1">
              <Space>
                <DatabaseOutlined className="text-blue-600 text-base" />
                <span className="font-semibold text-slate-800 text-sm">本地离线知识库模式</span>
              </Space>
              <Tag color="green" className="m-0 text-[11px]">
                默认 · 零费用
              </Tag>
            </div>
            <div className="text-xs text-slate-500 leading-relaxed">
              内置 8 大学科 113 类高频考点与解法策略图谱（同学科硬隔离），无需联网、无需 API Key，断网也能稳跑。
            </div>
          </div>

          <div
            onClick={() => setConfig((c) => ({ ...c, mode: "custom_api" }))}
            className={`cursor-pointer rounded-xl border-2 p-3.5 transition-all ${
              config.mode === "custom_api"
                ? "border-indigo-600 bg-indigo-50/70 shadow-sm"
                : "border-slate-200 hover:border-slate-300 bg-white"
            }`}
          >
            <div className="flex items-center justify-between mb-1">
              <Space>
                <ApiOutlined className="text-indigo-600 text-base" />
                <span className="font-semibold text-slate-800 text-sm">使用我自己的 API Key</span>
              </Space>
              <Tag color="purple" className="m-0 text-[11px]">
                {hasImage ? "支持看原图解题" : "真 AI 深度推导"}
              </Tag>
            </div>
            <div className="text-xs text-slate-500 leading-relaxed">
              仅需填入你自己的 API Key（仅存本机浏览器），一键直连大模型精准输出多解法对比与完整步骤。
            </div>
          </div>
        </div>

        {/* 若选择自定义 API Key 模式，展示极简配置栏（选平台 + 粘贴 Key 即可） */}
        {config.mode === "custom_api" && (
          <div className="rounded-xl border border-indigo-200 bg-indigo-50/40 p-3.5 space-y-2.5">
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <div className="text-xs text-slate-600 mb-1">选择模型平台（自动配好地址与模型）</div>
                <Select
                  className="w-full"
                  value={config.providerId}
                  onChange={handleProviderChange}
                  options={PROVIDER_PRESETS.map((p) => ({ label: p.label, value: p.id }))}
                />
              </div>
              <div>
                <div className="text-xs text-slate-600 mb-1">粘贴你的 API Key（仅保存在本机浏览器）</div>
                <Input.Password
                  value={config.apiKey}
                  onChange={(e) => setConfig((c) => ({ ...c, apiKey: e.target.value }))}
                  placeholder="例如 AIza... 或 sk-..."
                />
              </div>
            </div>

            <div className="flex items-center justify-between text-xs text-slate-500">
              <span>{activePreset.hint}</span>
              <Button type="link" size="small" className="p-0" onClick={() => setShowAdvanced((v) => !v)}>
                {showAdvanced ? "收起高级参数" : "自定义接口/模型名"}
              </Button>
            </div>

            {showAdvanced && (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-1">
                <Input
                  size="small"
                  addonBefore="Base URL"
                  value={config.apiBase}
                  onChange={(e) => setConfig((c) => ({ ...c, apiBase: e.target.value }))}
                />
                <Input
                  size="small"
                  addonBefore="Model"
                  value={config.model}
                  onChange={(e) => setConfig((c) => ({ ...c, model: e.target.value }))}
                />
              </div>
            )}
          </div>
        )}

        {/* 触发分析按钮 */}
        <Button
          type="primary"
          size="large"
          block
          icon={<ThunderboltOutlined />}
          loading={loading}
          onClick={handleAnalyze}
        >
          {config.mode === "custom_api"
            ? hasImage
              ? "使用我的 API Key 看图智能分析（考点 + 多解法 + 最优路径）"
              : "使用我的 API Key 深度解题分析"
            : "立即运行离线知识库分析（考点联想 + 可用解法 + 最优推荐）"}
        </Button>

        {loading && (
          <div className="py-10 text-center space-y-2">
            <Spin size="large" />
            <div className="text-xs text-slate-500">
              {config.mode === "custom_api"
                ? "正在请求大模型深度拆解本题考点与最优解法，请稍候..."
                : "正在匹配离线题型知识规则图谱..."}
            </div>
          </div>
        )}

        {/* 5 维结构化教学诊断结果卡片 */}
        {result && !loading && (
          <div className="space-y-3.5 max-h-[55vh] overflow-y-auto pr-1">
            <Alert
              type="info"
              showIcon
              message={
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-semibold">{result.matched_rule_title}</span>
                  <Tag color={result.mode === "llm" ? "purple" : "blue"} className="m-0">
                    {result.mode === "llm"
                      ? `在线大模型 · ${result.used_model || ""}${result.used_vision ? "（已看原图）" : ""}`
                      : `离线知识库（内置 ${result.kb_total_rules ?? 113} 类题型）`}
                  </Tag>
                </div>
              }
            />

            {/* 1. 看到这题应该联想到的知识点 */}
            <Card size="small" className="border-slate-200" title="① 看到这题，第一时间应联想到的知识点">
              <Space wrap>
                {result.associated_knowledge.map((kw, i) => (
                  <Tag key={i} color="blue" className="text-xs py-0.5 px-2.5">
                    {kw}
                  </Tag>
                ))}
              </Space>
            </Card>

            {/* 2. 本题最适合/最推荐的最优解法 */}
            <div className="rounded-xl border-2 border-emerald-300 bg-emerald-50/60 p-4 space-y-2">
              <div className="flex items-center gap-2 text-emerald-900 font-bold text-sm">
                <StarFilled className="text-amber-500" />
                <span>② 本题最适合的最优解法：{result.best_method.name}</span>
              </div>
              {result.best_method.reason && (
                <div className="text-xs text-emerald-800 bg-white/70 rounded-lg px-3 py-2 border border-emerald-100">
                  <strong>为什么最推荐：</strong>
                  {result.best_method.reason}
                </div>
              )}
              <div className="text-sm text-slate-800 pt-1">
                <MarkdownKatex content={result.best_method.steps} />
              </div>
            </div>

            {/* 3. 本题可用的全部解法对比 */}
            {result.available_methods.length > 0 && (
              <Card size="small" className="border-slate-200" title="③ 本题所有可行解法对比（拓宽思路）">
                <div className="space-y-2">
                  {result.available_methods.map((m, i) => (
                    <div key={i} className="rounded-lg bg-slate-50 border border-slate-100 px-3 py-2 text-xs">
                      <div className="font-semibold text-slate-800">
                        方法 {i + 1}：{m.name}
                        {m.when_to_use && <span className="font-normal text-slate-500 ml-2">（适用：{m.when_to_use}）</span>}
                      </div>
                      <div className="text-slate-600 mt-1">{m.steps}</div>
                    </div>
                  ))}
                </div>
              </Card>
            )}

            {/* 4 & 5. 易错避坑与举一反三 */}
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div className="rounded-xl bg-amber-50 border border-amber-200 p-3 text-xs text-amber-950">
                <div className="font-semibold text-amber-800 mb-1">④ 高频易错点与审题陷阱</div>
                <div>{result.error_diagnosis}</div>
              </div>
              <div className="rounded-xl bg-indigo-50 border border-indigo-200 p-3 text-xs text-indigo-950">
                <div className="font-semibold text-indigo-800 mb-1">⑤ 举一反三 · 自检口诀</div>
                <div>{result.transfer_tip}</div>
              </div>
            </div>

            {/* 本地语义向量索引 RAG 召回参考源 */}
            {result.rag_references && result.rag_references.knowledge_hits.length > 0 && (
              <div className="rounded-xl bg-slate-50 border border-slate-200 px-3.5 py-2.5 text-xs space-y-1.5">
                <div className="flex items-center justify-between text-slate-600">
                  <span className="font-semibold">🔍 本地向量索引 RAG 召回参考源（L2 归一化余弦检索）</span>
                  <Tag color="cyan" className="m-0 text-[11px]">
                    检索耗时 {result.rag_references.retrieval_ms} ms
                  </Tag>
                </div>
                <Space wrap size={6}>
                  {result.rag_references.knowledge_hits.map((h) => (
                    <Tag key={h.rule_id} color="geekblue" className="m-0 text-[11px]">
                      知识库：{h.title}（{(h.score * 100).toFixed(0)}%）
                    </Tag>
                  ))}
                  {result.rag_references.history_hits.map((h) => (
                    <Tag key={h.question_id} color="purple" className="m-0 text-[11px]">
                      历史错题 #{h.question_id}（相似 {(h.score * 100).toFixed(0)}%）
                    </Tag>
                  ))}
                </Space>
              </div>
            )}

            {/* ⑥ SSE 流式多轮 AI 追问区 */}
            <Card
              size="small"
              className="border-blue-200 bg-slate-50/70"
              title={
                <Space size={6}>
                  <MessageOutlined className="text-blue-600" />
                  <span className="text-xs font-semibold text-slate-800">
                    ⑥ SSE 流式追问 AI 导师（支持实时逐字输出与多轮答疑）
                  </span>
                </Space>
              }
            >
              <div className="space-y-2.5">
                <Space wrap size={6}>
                  {["为什么最推荐这个方法？", "展开更详细的分步推导", "给我考前速记口诀与考点"].map((chip) => (
                    <Button
                      key={chip}
                      size="small"
                      disabled={streaming}
                      onClick={() => handleSendFollowup(chip)}
                    >
                      {chip}
                    </Button>
                  ))}
                </Space>

                {chatHistory.length > 0 && (
                  <div className="space-y-2 max-h-52 overflow-y-auto rounded-lg bg-white border border-slate-200 p-3">
                    {chatHistory.map((m, idx) => (
                      <div
                        key={idx}
                        className={`text-xs rounded-lg px-3 py-2 ${
                          m.role === "user"
                            ? "bg-blue-600 text-white ml-8"
                            : "bg-slate-100 text-slate-800 mr-4"
                        }`}
                      >
                        <div className="font-semibold mb-0.5 opacity-80">
                          {m.role === "user" ? "我的追问" : "AI 导师"}
                        </div>
                        {m.role === "assistant" ? (
                          m.content ? (
                            <MarkdownKatex content={m.content} className="text-xs" />
                          ) : (
                            <span className="text-slate-400">正在流式生成中...</span>
                          )
                        ) : (
                          <div>{m.content}</div>
                        )}
                      </div>
                    ))}
                  </div>
                )}

                <div className="flex gap-2">
                  <Input
                    size="small"
                    value={chatInput}
                    disabled={streaming}
                    onChange={(e) => setChatInput(e.target.value)}
                    onPressEnter={() => handleSendFollowup()}
                    placeholder="还有哪一步没懂？输入问题回车，通过 SSE 实时流式解答..."
                  />
                  <Button
                    size="small"
                    type="primary"
                    icon={<SendOutlined />}
                    loading={streaming}
                    onClick={() => handleSendFollowup()}
                  >
                    追问
                  </Button>
                </div>
              </div>
            </Card>

            {onApplyResult && (
              <>
                <Divider className="my-2" />
                <div className="flex flex-wrap justify-end gap-2">
                  <Button
                    size="small"
                    onClick={() => {
                      onApplyResult(result, "note");
                      message.success("已将易错点诊断写入「错因反思笔记」");
                    }}
                  >
                    仅填入错因笔记
                  </Button>
                  <Button
                    size="small"
                    onClick={() => {
                      onApplyResult(result, "answer");
                      message.success("已将最优解法写入「参考解析」");
                    }}
                  >
                    仅填入参考解析
                  </Button>
                  <Button
                    type="primary"
                    size="small"
                    icon={<CheckCircleOutlined />}
                    onClick={() => {
                      onApplyResult(result, "all");
                      message.success("已一键同步解析、错因笔记与推荐标签！");
                      onClose();
                    }}
                  >
                    一键采纳全部（解析 + 笔记 + 标签）
                  </Button>
                </div>
              </>
            )}
          </div>
        )}
      </div>
    </Modal>
  );
};
