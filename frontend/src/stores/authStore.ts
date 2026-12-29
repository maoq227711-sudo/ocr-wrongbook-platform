/** 全局登录态与角色状态管理（纯内存 Access Token + HttpOnly Refresh Cookie 静默恢复会话） */

import { create } from "zustand";
import {
  AUTH_TOKEN_KEY,
  AUTH_USER_KEY,
  bumpAuthSessionEpoch,
  refreshAccessTokenOnce,
  registerAuthSyncHandlers,
  setAccessToken,
} from "../api/client";
import { useBasketStore } from "./basketStore";
import type { UserInfo } from "../types";

interface AuthState {
  token: string | null;
  user: UserInfo | null;
  initialized: boolean;
  setAuth: (token: string, user: UserInfo) => void;
  setUser: (user: UserInfo) => void;
  bootstrapSession: () => Promise<boolean>;
  logout: () => void;
}

function readCachedUser(): UserInfo | null {
  try {
    const raw = sessionStorage.getItem(AUTH_USER_KEY);
    return raw ? (JSON.parse(raw) as UserInfo) : null;
  } catch {
    return null;
  }
}

export const useAuthStore = create<AuthState>((set, get) => ({
  token: null,
  user: readCachedUser(),
  initialized: false,
  setAuth: (token, user) => {
    const prevUserId = get().user?.id;
    // 无条件递增会话代次，阻断空态在途 refresh 或切号前在途响应覆盖刚建立的新会话
    bumpAuthSessionEpoch();
    if (prevUserId && prevUserId !== user.id) {
      useBasketStore.getState().clear();
      try {
        sessionStorage.removeItem(`ocr_wrongbook_agent_session_${prevUserId}`);
      } catch {
        // 忽略浏览器存储访问异常
      }
    }
    setAccessToken(token);
    try {
      sessionStorage.setItem(AUTH_USER_KEY, JSON.stringify(user));
      localStorage.removeItem(AUTH_TOKEN_KEY);
      localStorage.removeItem(AUTH_USER_KEY);
    } catch {
      // 忽略存储异常
    }
    set({ token, user, initialized: true });
  },
  setUser: (user) => {
    try {
      sessionStorage.setItem(AUTH_USER_KEY, JSON.stringify(user));
    } catch {
      // 忽略存储异常
    }
    set({ user });
  },
  bootstrapSession: async () => {
    if (get().token) {
      if (!get().initialized) set({ initialized: true });
      return true;
    }
    const freshToken = await refreshAccessTokenOnce();
    if (freshToken) {
      set({ token: freshToken, initialized: true });
      return true;
    }
    set({ token: null, user: null, initialized: true });
    return false;
  },
  logout: () => {
    bumpAuthSessionEpoch();
    setAccessToken(null);
    const prevUserId = get().user?.id;
    try {
      localStorage.removeItem(AUTH_TOKEN_KEY);
      localStorage.removeItem(AUTH_USER_KEY);
      sessionStorage.removeItem(AUTH_USER_KEY);
      sessionStorage.removeItem(`ocr_wrongbook_agent_session_${prevUserId ?? "anon"}`);
      sessionStorage.removeItem("ocr_wrongbook_agent_session_anon");
    } catch {
      // 忽略浏览器存储访问异常
    }
    useBasketStore.getState().clear();
    set({ token: null, user: null, initialized: true });
  },
}));

// 注册 Axios 续期/失效回调，保证内存 Zustand store 与纯内存令牌变量始终严格同步
registerAuthSyncHandlers({
  onTokenRefreshed: (token, user) => {
    setAccessToken(token);
    useAuthStore.setState((prev) => ({
      token,
      user: user ?? prev.user,
      initialized: true,
    }));
  },
  onSessionExpired: () => {
    useAuthStore.getState().logout();
  },
});
