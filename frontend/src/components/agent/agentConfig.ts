/** AI Agent 工作台配置、模型预设与按用户隔离会话存储纯工具（与 AiAssistantModal 共享 localStorage 配置） */

import type { AgentChatResponse, AgentMemorySnapshot } from "../../types";

export const AGENT_CONFIG_STORAGE_KEY = "ocr_wrongbook_ai_user_config";
export const AGENT_SESSION_KEY_PREFIX = "ocr_wrongbook_agent_session_";

export interface StoredAgentConfig {
  mode: "offline" | "online";
  providerId: string;
  apiKey: string;
  baseUrl: string;
  model: string;
}

export interface LlmProviderPreset {
  id: string;
  label: string;
  apiBase: string;
  defaultModel: string;
}

export const LLM_PROVIDER_PRESETS: LlmProviderPreset[] = [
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

export interface ChatBubble {
  id: string;
  role: "user" | "assistant";
  content: string;
  meta?: AgentChatResponse;
}

export const QUICK_PROMPTS = [
  "把我错题本里最新的那道错题发给我",
  "展示我错题本里最新的带图错题",
  "今天有哪些到期错题需要按艾宾浩斯曲线复习？",
  "帮我检索高等数学里洛必达法则相关错题",
  "把刚才第一题的同类题找出来",
  "帮我诊断一下刚才这道题的考点和最优解法",
  "汇总我近 30 天的学情薄弱知识点",
];

export const CATEGORY_LABELS: Record<string, { text: string; color: string }> = {
  retrieval: { text: "语义检索", color: "blue" },
  memory_review: { text: "遗忘召回", color: "cyan" },
  reasoning: { text: "考点诊断", color: "purple" },
  analytics: { text: "学情统计", color: "green" },
};

export const RELATION_LABELS: Record<string, { text: string; color: string }> = {
  vector_hit: { text: "向量召回", color: "blue" },
  due_review: { text: "到期复习", color: "volcano" },
  similar_question: { text: "举一反三同类题", color: "purple" },
  diagnosed_source: { text: "当前诊断原题", color: "geekblue" },
};

export function loadStoredAgentConfig(): StoredAgentConfig {
  const fallback = LLM_PROVIDER_PRESETS[0];
  try {
    const raw = localStorage.getItem(AGENT_CONFIG_STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw) as Record<string, unknown>;
      const rawMode = String(parsed.mode || "offline");
      const apiKey = String(parsed.apiKey || "");
      const isOnline = (rawMode === "online" || rawMode === "custom_api") && Boolean(apiKey.trim());
      return {
        mode: isOnline ? "online" : "offline",
        providerId: String(parsed.providerId || fallback.id),
        apiKey,
        // 优先读取 apiBase（与 AiAssistantModal 共用的规范键），兼容历史 baseUrl
        baseUrl: String(parsed.apiBase || parsed.baseUrl || fallback.apiBase),
        model: String(parsed.model || fallback.defaultModel),
      };
    }
  } catch {
    // 忽略损坏缓存
  }
  return {
    mode: "offline",
    providerId: fallback.id,
    apiKey: "",
    baseUrl: fallback.apiBase,
    model: fallback.defaultModel,
  };
}

export function saveStoredAgentConfig(cfg: StoredAgentConfig): void {
  try {
    // 统一使用与 AiAssistantModal 相同的规范键（apiBase），彻底杜绝双键分叉互相覆盖
    const payload = {
      mode: cfg.mode === "online" ? "custom_api" : "offline",
      providerId: cfg.providerId,
      apiKey: cfg.apiKey,
      apiBase: cfg.baseUrl,
      model: cfg.model,
    };
    localStorage.setItem(AGENT_CONFIG_STORAGE_KEY, JSON.stringify(payload));
  } catch {
    // 忽略浏览器存储配额异常
  }
}

export function getAgentSessionStorageKey(userId?: number | null): string {
  return `${AGENT_SESSION_KEY_PREFIX}${userId ?? "anon"}`;
}

export function newAgentSessionId(): string {
  return `ag-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;
}

export function loadUserAgentSessionId(userId?: number | null): string {
  const key = getAgentSessionStorageKey(userId);
  try {
    const saved = sessionStorage.getItem(key);
    if (saved && saved.trim()) {
      return saved.trim();
    }
    const fresh = newAgentSessionId();
    sessionStorage.setItem(key, fresh);
    return fresh;
  } catch {
    return newAgentSessionId();
  }
}

export function shouldCommitSessionResponse(
  requestSessionId: string,
  activeSessionId: string
): boolean {
  return Boolean(requestSessionId) && requestSessionId === activeSessionId;
}

export function restoreBubblesFromSnapshot(
  targetSid: string,
  snap: AgentMemorySnapshot
): ChatBubble[] {
  if (!snap.exists || !snap.history.length) {
    return [];
  }
  return snap.history.map((h, idx) => {
    const isAssistant = h.role !== "user";
    const cards = Array.isArray(h.question_cards) ? h.question_cards : [];
    const hasCardMeta = isAssistant && (cards.length > 0 || Boolean(h.display_mode));
    return {
      id: `restored-${targetSid}-${idx}`,
      role: h.role === "user" ? "user" : "assistant",
      content: h.content,
      ...(hasCardMeta
        ? {
            meta: {
              trace_id: `restored-${targetSid}-${idx}`,
              session_id: targetSid,
              mode: "offline",
              display_mode: h.display_mode || (cards.length > 0 ? "cards_with_analysis" : "text_only"),
              answer: h.content,
              used_memory: true,
              steps: [],
              citations: [],
              question_cards: cards,
              memory_snapshot: snap,
              total_latency_ms: 0,
            },
          }
        : {}),
    };
  });
}
