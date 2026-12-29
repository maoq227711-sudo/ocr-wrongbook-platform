import { beforeEach, describe, expect, it, vi } from "vitest";
import type { AxiosAdapter, InternalAxiosRequestConfig } from "axios";

vi.mock("antd", () => ({
  message: {
    error: vi.fn(),
    warning: vi.fn(),
    success: vi.fn(),
  },
}));

import { AUTH_TOKEN_KEY, getAccessToken, http } from "../api/client";
import { useAuthStore } from "../stores/authStore";

function make401Error(config: InternalAxiosRequestConfig, msg = "登录凭证已过期") {
  return Object.assign(new Error("Unauthorized"), {
    isAxiosError: true,
    config,
    response: {
      status: 401,
      statusText: "Unauthorized",
      headers: {},
      config,
      data: { code: 40101, message: msg, data: null },
    },
  });
}

describe("Axios 401 单飞自动续期拦截器", () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
    useAuthStore.getState().setAuth("expired_access_token", {
      id: 1,
      username: "student1",
      display_name: "学生1",
      role: "student",
      created_at: "2026-12-27",
    });
  });

  it("并发多个请求同时收到 401 时只触发一次 /auth/refresh、同步 authStore 并重放请求", async () => {
    let refreshCalls = 0;

    const adapter: AxiosAdapter = async (config: InternalAxiosRequestConfig) => {
      const url = config.url || "";
      const auth = String(config.headers?.Authorization || "");

      if (url.includes("/auth/refresh")) {
        refreshCalls += 1;
        // 刷新请求不应携带已过期的旧 Access Token
        expect(auth).toBe("");
        return {
          status: 200,
          statusText: "OK",
          headers: {},
          config,
          data: {
            code: 0,
            message: "ok",
            data: {
              access_token: "fresh_access_token",
              token_type: "bearer",
              expires_in: 1800,
              user: { id: 1, username: "student1", display_name: "学生1", role: "student", created_at: "2026-12-27" },
            },
          },
        };
      }

      if (auth === "Bearer expired_access_token") {
        throw make401Error(config);
      }

      return {
        status: 200,
        statusText: "OK",
        headers: {},
        config,
        data: { code: 0, message: "ok", data: { path: url, token: auth } },
      };
    };

    expect(http.defaults.withCredentials).toBe(true);

    const prevAdapter = http.defaults.adapter;
    http.defaults.adapter = adapter;
    try {
      const [r1, r2] = await Promise.all([http.get("/questions"), http.get("/tags")]);
      expect(refreshCalls).toBe(1);
      // Access Token 必须仅存于内存，严禁写入 localStorage（防 XSS 窃取）
      expect(localStorage.getItem(AUTH_TOKEN_KEY)).toBeNull();
      expect(getAccessToken()).toBe("fresh_access_token");
      expect(useAuthStore.getState().token).toBe("fresh_access_token");
      expect(r1.data.data.token).toBe("Bearer fresh_access_token");
      expect(r2.data.data.token).toBe("Bearer fresh_access_token");
    } finally {
      http.defaults.adapter = prevAdapter;
    }
  });

  it("刷新失败时同步清空 authStore 与 localStorage 且不会对 /auth/login 触发递归刷新", async () => {
    let refreshCalls = 0;
    const adapter: AxiosAdapter = async (config: InternalAxiosRequestConfig) => {
      const url = config.url || "";
      if (url.includes("/auth/refresh")) {
        refreshCalls += 1;
        throw make401Error(config, "刷新凭证已失效");
      }
      throw make401Error(config);
    };

    const prevAdapter = http.defaults.adapter;
    http.defaults.adapter = adapter;
    try {
      await expect(http.post("/auth/login", { username: "a", password: "b" })).rejects.toBeTruthy();
      expect(refreshCalls).toBe(0);

      await expect(http.get("/questions")).rejects.toBeTruthy();
      expect(refreshCalls).toBe(1);
      expect(localStorage.getItem(AUTH_TOKEN_KEY)).toBeNull();
      expect(getAccessToken()).toBeNull();
      expect(useAuthStore.getState().token).toBeNull();
      expect(useAuthStore.getState().user).toBeNull();
    } finally {
      http.defaults.adapter = prevAdapter;
    }
  });

  it("刷新请求在途期间用户主动登出时，丢弃过期刷新结果，防止登出复活", async () => {
    let releaseRefresh!: () => void;
    const refreshGate = new Promise<void>((resolve) => {
      releaseRefresh = resolve;
    });

    const adapter: AxiosAdapter = async (config: InternalAxiosRequestConfig) => {
      const url = config.url || "";
      if (url.includes("/auth/refresh")) {
        await refreshGate;
        return {
          status: 200,
          statusText: "OK",
          headers: {},
          config,
          data: {
            code: 0,
            message: "ok",
            data: {
              access_token: "zombie_token_should_not_persist",
              token_type: "bearer",
            },
          },
        };
      }
      throw make401Error(config);
    };

    const prevAdapter = http.defaults.adapter;
    http.defaults.adapter = adapter;
    try {
      const pendingReq = http.get("/questions");
      // 等微任务让 /auth/refresh 发出后，模拟用户点击退出登录
      await Promise.resolve();
      await Promise.resolve();
      useAuthStore.getState().logout();
      releaseRefresh();

      await expect(pendingReq).rejects.toBeTruthy();
      expect(localStorage.getItem(AUTH_TOKEN_KEY)).toBeNull();
      expect(useAuthStore.getState().token).toBeNull();
    } finally {
      http.defaults.adapter = prevAdapter;
    }
  });
});
