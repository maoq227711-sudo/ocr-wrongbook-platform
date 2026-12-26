/** 全局登录态与角色状态管理（Zustand + localStorage 持久化 + Axios 续期双向同步） */

import { create } from "zustand";
import { AUTH_TOKEN_KEY, AUTH_USER_KEY, bumpAuthSessionEpoch, registerAuthSyncHandlers } from "../api/client";
import { useBasketStore } from "./basketStore";
import type { UserInfo } from "../types";

interface AuthState {
  token: string | null;
  user: UserInfo | null;
  setAuth: (token: string, user: UserInfo) => void;
  setUser: (user: UserInfo) => void;
  logout: () => void;
}

function readStoredUser(): UserInfo | null {
  try {
    const raw = localStorage.getItem(AUTH_USER_KEY);
    return raw ? (JSON.parse(raw) as UserInfo) : null;
  } catch {
    return null;
  }
}

export const useAuthStore = create<AuthState>((set, get) => ({
  token: localStorage.getItem(AUTH_TOKEN_KEY),
  user: readStoredUser(),
  setAuth: (token, user) => {
    const prevUserId = get().user?.id;
    // 切换账号时递增会话代次并强制清空上一用户的组卷篮与 Agent 会话缓存，防止跨账号泄露题干或串话
    if (prevUserId && prevUserId !== user.id) {
      bumpAuthSessionEpoch();
      useBasketStore.getState().clear();
      try {
        sessionStorage.removeItem(`ocr_wrongbook_agent_session_${prevUserId}`);
      } catch {
        // 忽略浏览器存储访问异常
      }
    }
    localStorage.setItem(AUTH_TOKEN_KEY, token);
    localStorage.setItem(AUTH_USER_KEY, JSON.stringify(user));
    set({ token, user });
  },
  setUser: (user) => {
    localStorage.setItem(AUTH_USER_KEY, JSON.stringify(user));
    set({ user });
  },
  logout: () => {
    bumpAuthSessionEpoch();
    const prevUserId = get().user?.id;
    localStorage.removeItem(AUTH_TOKEN_KEY);
    localStorage.removeItem(AUTH_USER_KEY);
    try {
      sessionStorage.removeItem(`ocr_wrongbook_agent_session_${prevUserId ?? "anon"}`);
      sessionStorage.removeItem("ocr_wrongbook_agent_session_anon");
    } catch {
      // 忽略浏览器存储访问异常
    }
    useBasketStore.getState().clear();
    set({ token: null, user: null });
  },
}));

// 注册 Axios 续期/失效回调，保证内存 Zustand store 与 localStorage 始终严格同步
registerAuthSyncHandlers({
  onTokenRefreshed: (token, user) => {
    useAuthStore.setState((prev) => ({
      token,
      user: user ?? prev.user,
    }));
  },
  onSessionExpired: () => {
    useAuthStore.getState().logout();
  },
});
