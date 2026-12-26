/** 统一 Axios HTTP 客户端：自动注入 JWT 令牌、解包统一响应信封与拦截 401/错误提示 */

import axios, { AxiosError } from "axios";
import { message } from "antd";
import type { ApiEnvelope } from "../types";

export const AUTH_TOKEN_KEY = "ocr_wrongbook_token";
export const AUTH_USER_KEY = "ocr_wrongbook_user";

const API_ERROR_NOTIFIED_FLAG = "__apiErrorNotified";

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
});

http.interceptors.request.use((config) => {
  const token = localStorage.getItem(AUTH_TOKEN_KEY);
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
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
  (error: AxiosError<ApiEnvelope<null>>) => {
    const status = error.response?.status;
    const serverMsg = error.response?.data?.message;

    if (status === 401) {
      localStorage.removeItem(AUTH_TOKEN_KEY);
      localStorage.removeItem(AUTH_USER_KEY);
      localStorage.removeItem("ocr_wrongbook_basket");
      if (!window.location.pathname.startsWith("/login")) {
        message.warning(serverMsg || "登录已过期，请重新登录");
        window.location.href = "/login";
      }
    } else if (status === 403) {
      message.error(serverMsg || "当前账号权限不足");
    } else {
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
