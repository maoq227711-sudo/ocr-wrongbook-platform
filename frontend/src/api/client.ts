/** 统一 Axios HTTP 客户端：纯内存 Access Token（防 XSS 窃取）、401 单飞静默换票与 authStore 同步 */

import axios, { AxiosError, AxiosHeaders, type InternalAxiosRequestConfig } from "axios";
import { message } from "antd";
import type { ApiEnvelope, UserInfo } from "../types";

export const AUTH_TOKEN_KEY = "ocr_wrongbook_token";
export const AUTH_USER_KEY = "ocr_wrongbook_user";

const API_ERROR_NOTIFIED_FLAG = "__apiErrorNotified";

interface RetryableRequestConfig extends InternalAxiosRequestConfig {
  _retry?: boolean;
}

interface RefreshPayload {
  access_token: string;
  token_type: string;
  expires_in?: number;
  user?: UserInfo;
}

interface AuthSyncHandlers {
  onTokenRefreshed: (token: string, user?: UserInfo) => void;
  onSessionExpired: () => void;
}

// Access Token 仅保存于 JS 运行时内存，严禁写入 localStorage，刷新页面通过 HttpOnly Refresh Cookie 静默换票
let memoryAccessToken: string | null = null;
let authSyncHandlers: AuthSyncHandlers | null = null;
// 会话代次版本号：登出或切号时递增，阻断在途 /auth/refresh 响应回写已登出用户的令牌（防登出复活）
let authSessionEpoch = 0;

// 主动清理旧版本可能遗留在 localStorage 中的明文 Access Token
try {
  if (typeof localStorage !== "undefined") {
    localStorage.removeItem(AUTH_TOKEN_KEY);
  }
} catch {
  // 忽略无存储环境
}

export function getAccessToken(): string | null {
  return memoryAccessToken;
}

export function setAccessToken(token: string | null): void {
  memoryAccessToken = token;
  try {
    if (typeof localStorage !== "undefined") {
      localStorage.removeItem(AUTH_TOKEN_KEY);
    }
  } catch {
    // 忽略无存储环境
  }
}

export function registerAuthSyncHandlers(handlers: AuthSyncHandlers): void {
  authSyncHandlers = handlers;
}

export function bumpAuthSessionEpoch(): number {
  authSessionEpoch += 1;
  return authSessionEpoch;
}

function markErrorNotified(err: unknown): void {
  if (err && typeof err === "object") {
    (err as Record<string, unknown>)[API_ERROR_NOTIFIED_FLAG] = true;
  }
}

/** 判断错误是否已由 Axios 响应拦截器统一弹窗提示过，避免调用处重复弹框 */
export function isHandledApiError(err: unknown): boolean {
  return (
    axios.isAxiosError(err) ||
    Boolean(err && typeof err === "object" && (err as Record<string, unknown>)[API_ERROR_NOTIFIED_FLAG])
  );
}

export const http = axios.create({
  baseURL: "/api/v1",
  timeout: 30000,
  withCredentials: true,
});

// 单飞刷新 Promise：同一时刻多个并发请求返回 401 时合并为一次 /auth/refresh，防止 Refresh Token 并发轮换误触发重放吊销
let inflightRefreshPromise: Promise<string | null> | null = null;

export async function refreshAccessTokenOnce(): Promise<string | null> {
  if (!inflightRefreshPromise) {
    const startEpoch = authSessionEpoch;
    inflightRefreshPromise = http
      .post<ApiEnvelope<RefreshPayload>>("/auth/refresh", {})
      .then((res) => {
        // 若刷新在途期间用户执行了退出/切号，则丢弃该过期刷新结果，防止“登出复活”
        if (authSessionEpoch !== startEpoch) {
          return null;
        }
        const nextToken = res.data?.data?.access_token || null;
        const nextUser = res.data?.data?.user;
        if (nextToken) {
          setAccessToken(nextToken);
          if (nextUser) {
            try {
              sessionStorage.setItem(AUTH_USER_KEY, JSON.stringify(nextUser));
            } catch {
              // 忽略存储异常
            }
          }
          authSyncHandlers?.onTokenRefreshed(nextToken, nextUser);
        }
        return nextToken;
      })
      .catch(() => null)
      .finally(() => {
        inflightRefreshPromise = null;
      });
  }
  return inflightRefreshPromise;
}

function clearLocalAuthAndRedirect(serverMsg?: string): void {
  bumpAuthSessionEpoch();
  setAccessToken(null);
  if (authSyncHandlers) {
    authSyncHandlers.onSessionExpired();
  } else {
    try {
      localStorage.removeItem(AUTH_TOKEN_KEY);
      localStorage.removeItem(AUTH_USER_KEY);
      localStorage.removeItem("ocr_wrongbook_basket");
      sessionStorage.removeItem(AUTH_USER_KEY);
    } catch {
      // 忽略存储异常
    }
  }
  if (!window.location.pathname.startsWith("/login")) {
    message.warning(serverMsg || "登录已过期，请重新登录");
    window.location.href = "/login";
  }
}

http.interceptors.request.use((config) => {
  const reqUrl = String(config.url || "");
  // /auth/refresh 依赖 HttpOnly Refresh Cookie，无需注入可能已过期或被撤销的旧 Access Token
  if (!reqUrl.includes("/auth/refresh")) {
    const token = getAccessToken();
    if (token) {
      const headers = AxiosHeaders.from(config.headers);
      headers.set("Authorization", `Bearer ${token}`);
      config.headers = headers;
    }
  }
  return config;
});

http.interceptors.response.use(
  (response) => {
    const body = response.data as ApiEnvelope<unknown>;
    if (body && typeof body.code === "number" && body.code !== 0) {
      message.error(body.message || "请求失败");
      const err = new Error(body.message || "业务处理失败");
      markErrorNotified(err);
      return Promise.reject(err);
    }
    return response;
  },
  async (error: AxiosError<ApiEnvelope<null>>) => {
    const status = error.response?.status;
    const serverMsg = error.response?.data?.message;
    const originalConfig = error.config as RetryableRequestConfig | undefined;
    const reqUrl = String(originalConfig?.url || "");
    const isAuthEndpoint =
      reqUrl.includes("/auth/login") ||
      reqUrl.includes("/auth/register") ||
      reqUrl.includes("/auth/refresh") ||
      reqUrl.includes("/auth/logout") ||
      reqUrl.includes("/auth/password-reset") ||
      reqUrl.includes("/auth/oidc");

    if (status === 401 && originalConfig && !originalConfig._retry && !isAuthEndpoint) {
      originalConfig._retry = true;
      const freshToken = await refreshAccessTokenOnce();
      if (freshToken) {
        const headers = AxiosHeaders.from(originalConfig.headers);
        headers.set("Authorization", `Bearer ${freshToken}`);
        originalConfig.headers = headers;
        return http.request(originalConfig);
      }
      clearLocalAuthAndRedirect(serverMsg);
      markErrorNotified(error);
      return Promise.reject(error);
    }

    if (status === 401 && !isAuthEndpoint) {
      clearLocalAuthAndRedirect(serverMsg);
    } else if (status === 403) {
      message.error(serverMsg || "当前账号权限不足");
    } else if (!reqUrl.includes("/auth/refresh")) {
      message.error(serverMsg || error.message || "网络异常，请检查后端服务是否已启动");
    }
    markErrorNotified(error);
    return Promise.reject(error);
  }
);

export async function unwrap<T>(promise: Promise<{ data: ApiEnvelope<T> }>): Promise<T> {
  const res = await promise;
  return res.data.data;
}
