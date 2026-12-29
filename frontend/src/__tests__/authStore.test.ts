import { beforeEach, describe, expect, it } from "vitest";
import { useAuthStore } from "../stores/authStore";
import { useBasketStore } from "../stores/basketStore";
import { AUTH_TOKEN_KEY, AUTH_USER_KEY, getAccessToken } from "../api/client";
import type { UserInfo } from "../types";

const USER_A: UserInfo = {
  id: 101,
  username: "student_a",
  display_name: "学生A",
  role: "student",
  created_at: "2026-12-27T00:00:00Z",
};

const USER_B: UserInfo = {
  id: 202,
  username: "student_b",
  display_name: "学生B",
  role: "student",
  created_at: "2026-12-27T00:00:00Z",
};

describe("useAuthStore", () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
    useBasketStore.getState().clear();
    useAuthStore.setState({ token: null, user: null });
  });

  it("切换账号时清空上一用户的组卷篮与 Agent 会话缓存，防止跨账号串话", () => {
    useAuthStore.getState().setAuth("tok_a", USER_A);
    useBasketStore.getState().addItem({
      id: 1,
      subject: "高等数学",
      question_type: "calculation",
      stem_text: "求极限",
      wrong_count: 1,
      tags: ["极限"],
    });
    sessionStorage.setItem("ocr_wrongbook_agent_session_101", "sess_user_a");

    useAuthStore.getState().setAuth("tok_b", USER_B);

    // P2 安全基线：Access Token 必须纯内存保存，localStorage 零落盘
    expect(localStorage.getItem(AUTH_TOKEN_KEY)).toBeNull();
    expect(getAccessToken()).toBe("tok_b");
    expect(useAuthStore.getState().token).toBe("tok_b");
    expect(useAuthStore.getState().user?.id).toBe(202);
    expect(useBasketStore.getState().items).toHaveLength(0);
    expect(sessionStorage.getItem("ocr_wrongbook_agent_session_101")).toBeNull();
  });

  it("退出登录清理本地令牌、用户信息、组卷篮与 Agent 会话标识", () => {
    useAuthStore.getState().setAuth("tok_a", USER_A);
    sessionStorage.setItem("ocr_wrongbook_agent_session_101", "sess_user_a");

    useAuthStore.getState().logout();

    expect(localStorage.getItem(AUTH_TOKEN_KEY)).toBeNull();
    expect(localStorage.getItem(AUTH_USER_KEY)).toBeNull();
    expect(sessionStorage.getItem(AUTH_USER_KEY)).toBeNull();
    expect(getAccessToken()).toBeNull();
    expect(sessionStorage.getItem("ocr_wrongbook_agent_session_101")).toBeNull();
    expect(useAuthStore.getState().token).toBeNull();
    expect(useAuthStore.getState().user).toBeNull();
  });
});
