/** 全量 22 个后端 RESTful API 强类型封装 */

import { bumpAuthSessionEpoch, getAccessToken, http, refreshAccessTokenOnce, setAccessToken, unwrap } from "./client";
import type {
  AdminTenantItem,
  AdminUserItem,
  AgentChatResponse,
  AgentMemorySnapshot,
  AgentToolSpec,
  AiChatMessage,
  AiSuggestResult,
  AnalyticsOverview,
  AuditLogItem,
  AutoSegmentResult,
  ClassTopErrorItem,
  CropBox,
  ErrorReason,
  ExamPaper,
  HealthInfo,
  OcrTask,
  PreprocessOptions,
  QuestionType,
  SimilarQuestion,
  StudyPlanWorkflowResponse,
  SystemMetrics,
  TagItem,
  TagTreeNode,
  UserInfo,
  WrongQuestion,
} from "../types";

export const systemApi = {
  health: () => unwrap<HealthInfo>(http.get("/health")),
  metrics: () => unwrap<SystemMetrics>(http.get("/metrics/system")),
};

export const authApi = {
  login: (username: string, password: string) =>
    unwrap<{ access_token: string; token_type: string; expires_in?: number; user: UserInfo }>(
      http.post("/auth/login", { username, password })
    ),
  refresh: () =>
    unwrap<{ access_token: string; token_type: string; expires_in?: number; user: UserInfo }>(
      http.post("/auth/refresh", {})
    ),
  logout: () => unwrap<{ logged_out: boolean }>(http.post("/auth/logout", {})),
  register: (payload: {
    username: string;
    password: string;
    display_name: string;
    role: "student" | "teacher";
    invite_code?: string;
  }) => unwrap<UserInfo>(http.post("/auth/register", payload)),
  me: () => unwrap<UserInfo>(http.get("/auth/me")),
  requestPasswordReset: (username: string) =>
    unwrap<{ accepted: boolean; expires_in_seconds: number; dev_reset_token?: string }>(
      http.post("/auth/password-reset/request", { username })
    ),
  confirmPasswordReset: (token: string, new_password: string) =>
    unwrap<{ reset: boolean }>(http.post("/auth/password-reset/confirm", { token, new_password })),
  oidcConfig: () => unwrap<{ enabled: boolean; provider_name: string }>(http.get("/auth/oidc/config")),
  oidcAuthorize: () => unwrap<{ authorize_url: string; state: string }>(http.get("/auth/oidc/authorize")),
  oidcCallback: (code: string, state: string) =>
    unwrap<{ access_token: string; token_type: string; expires_in?: number; user: UserInfo }>(
      http.post("/auth/oidc/callback", { code, state })
    ),
};

export const tagApi = {
  listTree: (subject?: string) =>
    unwrap<TagTreeNode[]>(http.get("/tags", { params: { subject: subject || undefined } })),
  listFlat: (subject?: string) =>
    unwrap<TagItem[]>(http.get("/tags", { params: { subject: subject || undefined, flat: true } })),
  create: (payload: { subject: string; name: string; parent_id?: number | null; is_global_template?: boolean }) =>
    unwrap<TagItem>(http.post("/tags", payload)),
  remove: (tagId: number) => unwrap<{ deleted_id: number }>(http.delete(`/tags/${tagId}`)),
};

export const adminApi = {
  listTenants: (params?: { keyword?: string; is_active?: boolean }) =>
    unwrap<{ items: AdminTenantItem[]; total: number }>(http.get("/admin/tenants", { params })),
  createTenant: (payload: {
    id: string;
    name: string;
    max_papers_per_user?: number;
    daily_ocr_quota?: number;
    max_active_ocr_tasks?: number;
    teacher_invite_code?: string;
    allow_public_register?: boolean;
    is_active?: boolean;
  }) => unwrap<AdminTenantItem>(http.post("/admin/tenants", payload)),
  updateTenant: (
    tenantId: string,
    payload: Partial<{
      name: string;
      max_papers_per_user: number;
      daily_ocr_quota: number;
      max_active_ocr_tasks: number;
      teacher_invite_code: string;
      allow_public_register: boolean;
      is_active: boolean;
    }>
  ) => unwrap<AdminTenantItem>(http.patch(`/admin/tenants/${encodeURIComponent(tenantId)}`, payload)),
  listUsers: (params?: { tenant_id?: string; role?: string; keyword?: string; page?: number; page_size?: number }) =>
    unwrap<{ items: AdminUserItem[]; total: number; page: number; page_size: number }>(
      http.get("/admin/users", { params })
    ),
  updateUser: (
    userId: number,
    payload: Partial<{
      display_name: string;
      role: "student" | "teacher" | "admin";
      tenant_id: string;
      is_active: boolean;
      new_password: string;
    }>
  ) => unwrap<AdminUserItem>(http.patch(`/admin/users/${userId}`, payload)),
  listAuditLogs: (params?: { tenant_id?: string; action?: string; page?: number; page_size?: number }) =>
    unwrap<{ items: AuditLogItem[]; total: number; page: number; page_size: number }>(
      http.get("/admin/audit-logs", { params })
    ),
};

export const paperApi = {
  upload: (file: File, subject: string, title: string) => {
    const form = new FormData();
    form.append("file", file);
    form.append("subject", subject);
    form.append("title", title);
    return unwrap<ExamPaper>(
      http.post("/papers/upload", form, {
        headers: { "Content-Type": "multipart/form-data" },
        timeout: 60000,
      })
    );
  },
  list: (params?: { subject?: string; page?: number; page_size?: number }) =>
    unwrap<{ items: ExamPaper[]; total: number; page: number; page_size: number }>(
      http.get("/papers", { params })
    ),
  detail: (paperId: number) => unwrap<ExamPaper>(http.get(`/papers/${paperId}`)),
  autoSegment: (paperId: number, pageNo: number, preprocessOptions: PreprocessOptions) =>
    unwrap<AutoSegmentResult>(
      http.post(
        `/papers/${paperId}/auto-segment`,
        { page_no: pageNo, preprocess_options: preprocessOptions },
        { timeout: 60000 }
      )
    ),
  remove: (paperId: number) => unwrap<{ deleted_id: number }>(http.delete(`/papers/${paperId}`)),
};

export const ocrApi = {
  submit: (payload: {
    paper_id: number;
    page_no: number;
    boxes: Array<{ x: number; y: number; w: number; h: number; label?: string }>;
    preprocess_options: PreprocessOptions;
    enable_formula: boolean;
    auto_split_if_fullpage?: boolean;
  }) =>
    unwrap<{ task_ids: number[]; auto_split_applied?: boolean; tasks: OcrTask[] }>(
      http.post("/ocr/submit", payload, { timeout: 60000 })
    ),
  getTask: (taskId: number) => unwrap<OcrTask>(http.get(`/ocr/tasks/${taskId}`)),
  getBatch: (ids: number[]) =>
    unwrap<{ tasks: OcrTask[] }>(http.get("/ocr/tasks/batch", { params: { ids: ids.join(",") } })),
  retry: (taskId: number) => unwrap<OcrTask>(http.post(`/ocr/tasks/${taskId}/retry`)),
  splitTask: (taskId: number) =>
    unwrap<{ task_ids: number[]; tasks: OcrTask[] }>(
      http.post(`/ocr/tasks/${taskId}/split`, undefined, { timeout: 60000 })
    ),
};

export const questionApi = {
  checkDuplicate: (subject: string, stem_text: string, exclude_question_id?: number) =>
    unwrap<{ has_duplicate: boolean; similar_questions: SimilarQuestion[] }>(
      http.post("/questions/check-duplicate", { subject, stem_text, exclude_question_id })
    ),
  aiSuggest: (payload: {
    subject: string;
    stem_text: string;
    mode?: "offline" | "custom_api" | "auto";
    task_id?: number | null;
    question_id?: number | null;
    api_key?: string;
    api_base?: string;
    model?: string;
  }) => unwrap<AiSuggestResult>(http.post("/questions/ai-suggest", payload, { timeout: 60000 })),
  create: (payload: {
    task_id?: number | null;
    subject: string;
    question_type: QuestionType;
    stem_text: string;
    answer_text: string;
    error_reason: ErrorReason;
    note_text: string;
    source_img_url?: string | null;
    mastery_level: number;
    tag_ids: number[];
    ignore_duplicate?: boolean;
  }) =>
    unwrap<{
      created: boolean;
      duplicate_warning: boolean;
      question: WrongQuestion | null;
      similar_questions: SimilarQuestion[];
    }>(http.post("/questions", payload)),
  list: (params?: {
    subject?: string;
    tag_id?: number;
    question_type?: QuestionType;
    error_reason?: ErrorReason;
    mastery_level?: number;
    keyword?: string;
    sort_by?: "created_at" | "wrong_count" | "mastery_level";
    page?: number;
    page_size?: number;
  }) =>
    unwrap<{ items: WrongQuestion[]; total: number; page: number; page_size: number }>(
      http.get("/questions", { params })
    ),
  detail: (questionId: number) => unwrap<WrongQuestion>(http.get(`/questions/${questionId}`)),
  similar: (questionId: number, top_k = 3) =>
    unwrap<{ items: SimilarQuestion[] }>(http.get(`/questions/${questionId}/similar`, { params: { top_k } })),
  update: (
    questionId: number,
    payload: Partial<{
      subject: string;
      question_type: QuestionType;
      stem_text: string;
      answer_text: string;
      error_reason: ErrorReason;
      note_text: string;
      mastery_level: number;
      tag_ids: number[];
    }>
  ) => unwrap<WrongQuestion>(http.put(`/questions/${questionId}`, payload)),
  incrementWrong: (questionId: number, payload: { error_reason?: ErrorReason; note_text?: string }) =>
    unwrap<WrongQuestion>(http.post(`/questions/${questionId}/increment-wrong`, payload)),
  uploadImage: (questionId: number, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return unwrap<WrongQuestion>(
      http.post(`/questions/${questionId}/image`, form, {
        headers: { "Content-Type": "multipart/form-data" },
        timeout: 60000,
      })
    );
  },
  remove: (questionId: number, permanent = false) =>
    unwrap<{ deleted_id: number; soft_deleted?: boolean }>(
      http.delete(`/questions/${questionId}`, { params: { permanent } })
    ),
  trash: (params?: { page?: number; page_size?: number }) =>
    unwrap<{ items: Array<WrongQuestion & { deleted_at?: string | null }>; total: number; page: number; page_size: number }>(
      http.get("/questions/trash", { params })
    ),
  restore: (questionId: number) => unwrap<WrongQuestion>(http.post(`/questions/${questionId}/restore`)),
};

export const reviewApi = {
  today: (subject?: string, includeUpcoming = true) =>
    unwrap<{
      due_count: number;
      today_done_count: number;
      stages_days: number[];
      items: WrongQuestion[];
      upcoming_items?: WrongQuestion[];
    }>(http.get("/reviews/today", { params: { subject: subject || undefined, include_upcoming: includeUpcoming } })),
  submit: (question_id: number, result: "pass" | "fail") =>
    unwrap<{ question: WrongQuestion; next_interval_days: number }>(
      http.post("/reviews/submit", { question_id, result })
    ),
};

export const exportApi = {
  paper: (payload: {
    title: string;
    question_ids: number[];
    format: "pdf" | "docx";
    include_answer: boolean;
    include_note: boolean;
    include_image: boolean;
  }) =>
    unwrap<{
      filename: string;
      stored_name: string;
      format: string;
      question_count: number;
      download_url: string;
    }>(http.post("/exports/paper", payload)),
};

export const analyticsApi = {
  overview: (days = 30) => unwrap<AnalyticsOverview>(http.get("/analytics/overview", { params: { days } })),
  classTopErrors: (subject?: string, limit = 20) =>
    unwrap<{ total_records: number; items: ClassTopErrorItem[]; question_ids: number[] }>(
      http.get("/analytics/class-top-errors", { params: { subject: subject || undefined, limit } })
    ),
};

export const agentApi = {
  registry: (category?: string) =>
    unwrap<{ framework: string; tool_count: number; tools: AgentToolSpec[] }>(
      http.get("/agent/registry", { params: { category: category || undefined } })
    ),
  chat: (payload: {
    query: string;
    session_id?: string;
    mode?: "offline" | "online";
    api_key?: string;
    base_url?: string;
    model?: string;
  }) => unwrap<AgentChatResponse>(http.post("/agent/chat", payload)),
  getMemory: (sessionId: string) =>
    unwrap<AgentMemorySnapshot>(http.get(`/agent/sessions/${encodeURIComponent(sessionId)}/memory`)),
  clearMemory: (sessionId: string) =>
    unwrap<{ session_id: string; cleared: boolean }>(
      http.delete(`/agent/sessions/${encodeURIComponent(sessionId)}/memory`)
    ),
  runStudyPlanWorkflow: (payload: { subject?: string; limit?: number }) =>
    unwrap<StudyPlanWorkflowResponse>(http.post("/agent/workflows/study-plan", payload)),
};

/** 基于原生 Fetch + ReadableStream 解析后端 SSE 流式追问响应 */
export async function streamAiChat(
  payload: {
    subject: string;
    stem_text: string;
    question: string;
    history: AiChatMessage[];
    mode: "offline" | "custom_api" | "auto";
    task_id?: number | null;
    question_id?: number | null;
    api_key?: string;
    api_base?: string;
    model?: string;
  },
  callbacks: {
    onDelta: (chunk: string) => void;
    onError?: (errMsg: string) => void;
    onDone?: (mode?: string) => void;
  },
  signal?: AbortSignal
): Promise<void> {
  const doFetch = (tok: string | null) =>
    fetch("/api/v1/questions/ai-chat/stream", {
      method: "POST",
      credentials: "include",
      headers: {
        "Content-Type": "application/json",
        ...(tok ? { Authorization: `Bearer ${tok}` } : {}),
      },
      body: JSON.stringify(payload),
      signal,
    });

  let res = await doFetch(getAccessToken());
  if (res.status === 401) {
    const freshToken = await refreshAccessTokenOnce();
    if (freshToken) {
      res = await doFetch(freshToken);
    } else {
      bumpAuthSessionEpoch();
      setAccessToken(null);
      if (typeof window !== "undefined" && !window.location.pathname.startsWith("/login")) {
        window.location.href = "/login";
      }
    }
  }

  if (!res.ok) {
    let errText = `请求失败 (${res.status})`;
    try {
      const body = (await res.json()) as { message?: string };
      if (body?.message) errText = body.message;
    } catch {
      // 忽略非 JSON 错误体
    }
    throw new Error(errText);
  }

  const reader = res.body?.getReader();
  if (!reader) {
    throw new Error("浏览器不支持流式响应读取");
  }

  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split("\n\n");
    buffer = parts.pop() || "";

    for (const part of parts) {
      const lines = part.split("\n");
      for (const rawLine of lines) {
        const line = rawLine.trim();
        if (!line.startsWith("data:")) continue;
        const jsonStr = line.slice(5).trim();
        if (!jsonStr) continue;
        try {
          const evt = JSON.parse(jsonStr) as { delta?: string; error?: string; done?: boolean; mode?: string };
          if (evt.delta) callbacks.onDelta(evt.delta);
          if (evt.error) callbacks.onError?.(evt.error);
          if (evt.done) callbacks.onDone?.(evt.mode);
        } catch {
          // 忽略无法解析的片段
        }
      }
    }
  }
}

export type { CropBox };
