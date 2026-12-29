import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { AppLayout } from "../components/AppLayout";
import { AdminConsolePage } from "../pages/AdminConsolePage";
import { LoginPage } from "../pages/LoginPage";
import { TagManagePage } from "../pages/TagManagePage";
import { useAuthStore } from "../stores/authStore";
import { adminApi, authApi, systemApi, tagApi } from "../api/endpoints";

beforeAll(() => {
  Object.defineProperty(window, "matchMedia", {
    writable: true,
    value: (query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    }),
  });
  class ResizeObserverStub {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  globalThis.ResizeObserver = ResizeObserverStub as unknown as typeof ResizeObserver;
});

beforeEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
  useAuthStore.setState({ token: null, user: null });
});

afterEach(() => {
  cleanup();
});

describe("核心页面与权限组件渲染测试（P1）", () => {
  it("LoginPage 正常渲染登录与注册选项卡及表单入口", () => {
    render(
      <MemoryRouter>
        <LoginPage />
      </MemoryRouter>
    );
    expect(screen.getByText("账号登录")).toBeInTheDocument();
    expect(screen.getByText("注册新账号")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /立即登录工作台/ })).toBeInTheDocument();
  });

  it("AppLayout 对普通学生隐藏系统性能监控与运营管理后台，对管理员完整展示", async () => {
    vi.spyOn(systemApi, "health").mockResolvedValue({
      app_name: "OCR平台",
      mode: "local",
      storage_backend: "local",
      queue_backend: "local",
      db_ok: true,
      ocr_ready: true,
      formula_ocr_available: false,
      llm_helper_enabled: false,
    });
    const studentUser = {
      id: 1,
      username: "stu_comp",
      display_name: "组件学生",
      role: "student" as const,
      tenant_id: "default",
      created_at: "2026-12-29T00:00:00Z",
    };
    vi.spyOn(authApi, "me").mockResolvedValue(studentUser);
    useAuthStore.setState({ token: "tok", user: studentUser });

    const { rerender } = render(
      <MemoryRouter>
        <AppLayout />
      </MemoryRouter>
    );
    await waitFor(() => expect(screen.getByText("我的错题本")).toBeInTheDocument());
    expect(screen.queryByText("系统性能监控")).not.toBeInTheDocument();
    expect(screen.queryByText("运营管理后台")).not.toBeInTheDocument();

    const adminUser = {
      ...studentUser,
      id: 2,
      username: "admin_comp",
      display_name: "系统管理员",
      role: "admin" as const,
    };
    vi.spyOn(authApi, "me").mockResolvedValue(adminUser);
    useAuthStore.setState({ token: "tok_adm", user: adminUser });

    rerender(
      <MemoryRouter>
        <AppLayout />
      </MemoryRouter>
    );
    await waitFor(() => expect(screen.getByText("系统性能监控")).toBeInTheDocument());
    expect(screen.getByText("运营管理后台")).toBeInTheDocument();
  });

  it("TagManagePage 对学生渲染只读提示，并区分展示平台模板与租户自定义徽标", async () => {
    useAuthStore.setState({
      token: "tok_stu",
      user: {
        id: 10,
        username: "stu_tag",
        display_name: "测试学生",
        role: "student",
        tenant_id: "school_1",
        created_at: "2026-12-29T00:00:00Z",
      },
    });
    vi.spyOn(tagApi, "listTree").mockResolvedValue([
      { id: 1, tenant_id: null, subject: "高等数学", name: "极限与连续", parent_id: null, children: [] },
      { id: 2, tenant_id: "school_1", subject: "高等数学", name: "本校压轴专题", parent_id: null, children: [] },
    ]);

    render(
      <MemoryRouter>
        <TagManagePage />
      </MemoryRouter>
    );

    await waitFor(() => expect(screen.getByText("只读视图")).toBeInTheDocument());
    expect(screen.getByText("平台模板")).toBeInTheDocument();
    expect(screen.getByText("租户自定义")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /添加知识点/ })).not.toBeInTheDocument();
  });

  it("AdminConsolePage 渲染租户配额表、用户管理与审计日志选项卡", async () => {
    vi.spyOn(adminApi, "listTenants").mockResolvedValue({
      total: 1,
      items: [
        {
          id: "default",
          name: "默认租户",
          max_papers_per_user: 200,
          daily_ocr_quota: 300,
          max_active_ocr_tasks: 20,
          has_teacher_invite_code: true,
          teacher_invite_code: "T-2026",
          allow_public_register: true,
          is_active: true,
          user_count: 3,
          active_ocr_tasks: 0,
          created_at: "2026-12-29T00:00:00Z",
        },
      ],
    });
    vi.spyOn(adminApi, "listUsers").mockResolvedValue({ total: 0, page: 1, page_size: 50, items: [] });
    vi.spyOn(adminApi, "listAuditLogs").mockResolvedValue({ total: 0, page: 1, page_size: 50, items: [] });

    render(
      <MemoryRouter>
        <AdminConsolePage />
      </MemoryRouter>
    );

    await waitFor(() => expect(screen.getByText("平台多租户治理与运营审计后台")).toBeInTheDocument());
    expect(screen.getByText("默认租户")).toBeInTheDocument();
    expect(screen.getByText("已设专属码")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /新建租户/ })).toBeInTheDocument();
  });
});
