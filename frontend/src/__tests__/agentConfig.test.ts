import { beforeEach, describe, expect, it } from "vitest";
import {
  AGENT_CONFIG_STORAGE_KEY,
  LLM_PROVIDER_PRESETS,
  getAgentSessionStorageKey,
  loadStoredAgentConfig,
  loadUserAgentSessionId,
  newAgentSessionId,
  saveStoredAgentConfig,
} from "../components/agent/agentConfig";

describe("agentConfig 纯工具函数", () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
  });

  it("未配置时默认回退离线模式与首项提供商预设，保存后可完整还原", () => {
    const def = loadStoredAgentConfig();
    expect(def.mode).toBe("offline");
    expect(def.providerId).toBe(LLM_PROVIDER_PRESETS[0].id);

    saveStoredAgentConfig({
      mode: "online",
      providerId: "deepseek",
      apiKey: "sk-test-123",
      baseUrl: "https://api.deepseek.com/v1",
      model: "deepseek-chat",
    });

    expect(localStorage.getItem(AGENT_CONFIG_STORAGE_KEY)).toBeTruthy();
    const restored = loadStoredAgentConfig();
    expect(restored.mode).toBe("online");
    expect(restored.providerId).toBe("deepseek");
    expect(restored.model).toBe("deepseek-chat");
  });

  it("按用户 ID 严格隔离 sessionStorage 会话 ID，刷新保留同一会话", () => {
    const s1 = loadUserAgentSessionId(101);
    const s1Again = loadUserAgentSessionId(101);
    const s2 = loadUserAgentSessionId(202);

    expect(s1).toBe(s1Again);
    expect(s1).not.toBe(s2);
    expect(sessionStorage.getItem(getAgentSessionStorageKey(101))).toBe(s1);
    expect(newAgentSessionId()).toMatch(/^ag-/);
  });

  it("与 AiAssistantModal 共享 localStorage 时优先尊重 apiBase 更新，不被旧 baseUrl 覆盖", () => {
    saveStoredAgentConfig({
      mode: "online",
      providerId: "deepseek",
      apiKey: "sk-key-1",
      baseUrl: "https://old.example.com/v1",
      model: "deepseek-chat",
    });

    // 模拟 AiAssistantModal 更新 apiBase 后写回
    const existing = JSON.parse(localStorage.getItem(AGENT_CONFIG_STORAGE_KEY) || "{}");
    localStorage.setItem(
      AGENT_CONFIG_STORAGE_KEY,
      JSON.stringify({ ...existing, apiBase: "https://new-proxy.example.com/v1" })
    );

    const loaded = loadStoredAgentConfig();
    expect(loaded.baseUrl).toBe("https://new-proxy.example.com/v1");
  });
});
