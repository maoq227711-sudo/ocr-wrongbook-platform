/** 全栈严格对齐的 TypeScript 数据模型定义 */

export type UserRole = "student" | "teacher" | "admin";

export interface UserInfo {
  id: number;
  username: string;
  display_name: string;
  role: UserRole;
  tenant_id?: string;
  is_active?: boolean;
  created_at: string;
}

export interface AdminTenantItem {
  id: string;
  name: string;
  max_papers_per_user: number;
  daily_ocr_quota: number;
  max_active_ocr_tasks: number;
  has_teacher_invite_code: boolean;
  teacher_invite_code: string;
  allow_public_register: boolean;
  is_active: boolean;
  user_count: number;
  active_ocr_tasks: number;
  created_at: string | null;
}

export interface AdminUserItem {
  id: number;
  username: string;
  display_name: string;
  role: UserRole;
  tenant_id: string;
  is_active: boolean;
  paper_count: number;
  question_count: number;
  created_at: string | null;
}

export interface AuditLogItem {
  id: number;
  actor_user_id: number | null;
  actor_username: string;
  actor_role: string;
  tenant_id: string;
  action: string;
  resource_type: string;
  resource_id: string;
  detail: Record<string, unknown>;
  ip_address: string;
  request_id: string;
  created_at: string | null;
}

export interface ApiEnvelope<T> {
  code: number;
  message: string;
  data: T;
}

export interface HealthInfo {
  app_name: string;
  mode: string;
  storage_backend: string;
  queue_backend: string;
  cache_backend?: string;
  db_ok: boolean;
  ocr_ready: boolean;
  formula_ocr_available: boolean;
  llm_helper_enabled: boolean;
}

export interface TagItem {
  id: number;
  tenant_id?: string | null;
  subject: string;
  name: string;
  parent_id: number | null;
}

export interface TagTreeNode extends TagItem {
  children: TagTreeNode[];
}

export interface PaperPageInfo {
  page_no: number;
  img_url: string;
  width: number;
  height: number;
}

export interface ExamPaper {
  id: number;
  user_id: number;
  title: string;
  subject: string;
  file_url: string;
  file_type: "image" | "pdf";
  page_count: number;
  pages_json: PaperPageInfo[];
  status: string;
  created_at: string;
  tasks?: OcrTask[];
}

export interface CropBox {
  id?: string;
  x: number;
  y: number;
  w: number;
  h: number;
  label?: string;
  preview_text?: string;
}

export interface AutoSegmentResult {
  strategy: string;
  question_count: number;
  boxes: CropBox[];
}

export interface PreprocessOptions {
  remove_red: boolean;
  deshadow: boolean;
  deskew: boolean;
  max_side?: number;
}

export interface OcrLineRecord {
  text: string;
  confidence: number;
  min_confidence?: number;
  box: number[][];
  low_confidence: boolean;
}

export interface RawOcrPayload {
  text: string;
  lines: OcrLineRecord[];
  image_size?: { width: number; height: number };
  formula_notice?: string | null;
}

export type OcrTaskStatus = "PENDING" | "PROCESSING" | "SUCCESS" | "FAILED";

export interface OcrTask {
  id: number;
  user_id: number;
  paper_id: number;
  page_no: number;
  crop_box_json: CropBox;
  preprocess_options_json: PreprocessOptions;
  formula_enabled: boolean;
  cropped_img_url: string | null;
  preprocessed_img_url: string | null;
  raw_ocr_json: RawOcrPayload | null;
  avg_confidence: number | null;
  status: OcrTaskStatus;
  error_message: string | null;
  preprocess_ms: number | null;
  ocr_ms: number | null;
  latency_ms: number | null;
  created_at: string;
  updated_at: string;
}

export type QuestionType =
  | "single_choice"
  | "multi_choice"
  | "fill_blank"
  | "short_answer"
  | "calculation";

export type ErrorReason =
  | "concept_unclear"
  | "calculation_error"
  | "misread_question"
  | "time_insufficient"
  | "other";

export interface WrongQuestion {
  id: number;
  user_id: number;
  task_id: number | null;
  subject: string;
  question_type: QuestionType;
  stem_text: string;
  answer_text: string;
  error_reason: ErrorReason;
  note_text: string;
  source_img_url: string | null;
  mastery_level: number;
  wrong_count: number;
  review_stage: number;
  next_review_at: string;
  created_at: string;
  updated_at: string;
  tags: TagItem[];
}

export interface SimilarQuestion {
  id: number;
  subject: string;
  question_type?: QuestionType;
  stem_text: string;
  answer_text?: string;
  error_reason?: ErrorReason;
  source_img_url?: string | null;
  has_image?: boolean;
  tags?: string[];
  wrong_count: number;
  mastery_level: number;
  similarity: number;
}

export interface AiMethodItem {
  name: string;
  when_to_use: string;
  steps: string;
}

export interface AiSuggestResult {
  mode: "llm" | "offline_rule";
  matched_rule_title: string;
  associated_knowledge: string[];
  available_methods: AiMethodItem[];
  best_method: {
    name: string;
    reason: string;
    steps: string;
  };
  error_diagnosis: string;
  transfer_tip: string;
  answer_suggestion: string;
  recommended_tag_ids: number[];
  kb_total_rules?: number;
  used_model?: string;
  used_vision?: boolean;
  rag_references?: {
    engine: string;
    retrieval_ms: number;
    knowledge_hits: Array<{
      rule_id: string;
      subject: string;
      title: string;
      best_method: string;
      score: number;
    }>;
    history_hits: Array<{
      question_id: number;
      subject: string;
      stem_preview: string;
      wrong_count: number;
      score: number;
    }>;
  };
}

export interface AnalyticsOverview {
  summary: {
    total_questions: number;
    today_due_count: number;
    mastered_count: number;
    total_reviews: number;
    avg_mastery: number;
  };
  daily_trend: Array<{
    date: string;
    added_count: number;
    reviewed_count: number;
    pass_count: number;
  }>;
  knowledge_radar: Array<{
    subject: string;
    name: string;
    question_count: number;
    wrong_total: number;
    avg_mastery: number;
    weakness_score: number;
  }>;
  error_reason_distribution: Array<{
    code: string;
    label: string;
    count: number;
  }>;
  subject_distribution: Array<{
    subject: string;
    count: number;
    wrong_total: number;
    avg_mastery: number;
  }>;
}

export interface ClassTopErrorItem {
  question_id: number;
  subject: string;
  question_type: QuestionType;
  stem_text: string;
  answer_text: string;
  tags: string[];
  total_wrong_count: number;
  student_count: number;
  avg_mastery: number;
}

export interface AiChatMessage {
  role: "user" | "assistant";
  content: string;
  display_mode?: "cards_only" | "cards_with_analysis" | "text_only";
  question_cards?: AgentQuestionCard[];
}

export interface AgentToolSpec {
  name: string;
  category: string;
  version: string;
  description: string;
  tags: string[];
  mcp_mirror: string;
  telemetry: {
    calls: number;
    errors: number;
    avg_latency_ms: number;
  };
}

export interface AgentContextWindow {
  used_tokens: number;
  max_tokens: number;
  utilization_pct: number;
  compressed_turns: number;
  summary_text: string;
  boundary_strategy: string;
}

export interface AgentMemorySnapshot {
  session_id: string;
  exists: boolean;
  turn_count: number;
  entities: {
    last_subject?: string;
    last_question_ids?: number[];
    last_tool?: string;
  };
  context_window?: AgentContextWindow;
  history: AiChatMessage[];
  updated_at?: string;
}

export interface AgentStepTrace {
  step: number;
  tool: string;
  args: Record<string, unknown>;
  ok: boolean;
  error?: string;
  latency_ms: number;
  used_memory_ref?: boolean;
}

export interface AgentQuestionCard {
  question_id: number;
  subject: string;
  question_type: QuestionType;
  stem_text: string;
  stem_preview: string;
  answer_text: string;
  error_reason: ErrorReason;
  wrong_count: number;
  mastery_level: number;
  tags: string[];
  source_img_url: string | null;
  has_image: boolean;
  is_due_now: boolean;
  score?: number | null;
  similarity?: number | null;
  relation: "vector_hit" | "due_review" | "similar_question" | "diagnosed_source" | string;
}

export interface AgentChatResponse {
  trace_id: string;
  session_id: string;
  mode: "offline" | "online";
  display_mode?: "cards_only" | "cards_with_analysis" | "text_only";
  answer: string;
  used_memory: boolean;
  steps: AgentStepTrace[];
  citations: Array<Record<string, unknown>>;
  question_cards?: AgentQuestionCard[];
  memory_snapshot: AgentMemorySnapshot;
  total_latency_ms: number;
}

export interface StudyPlanWorkflowResponse {
  workflow_id: string;
  workflow_name: string;
  user: string;
  tenant_id: string;
  subject_filter: string;
  plan_summary: string;
  estimated_minutes: number;
  priority_knowledge_points: string[];
  action_items: Array<{
    question_id: number;
    subject: string;
    question_type?: QuestionType;
    stem_text?: string;
    stem_preview: string;
    answer_text?: string;
    source_img_url?: string | null;
    has_image?: boolean;
    is_due_now: boolean;
    wrong_count: number;
    mastery_level?: number;
    tags?: string[];
    associated_knowledge: string[];
    recommended_method: string;
    error_diagnosis: string;
    estimated_minutes: number;
  }>;
  stages: Array<{
    stage: number;
    name: string;
    tool: string;
    status: string;
    latency_ms: number;
    output_summary: string;
  }>;
  citations: Array<Record<string, unknown>>;
  total_latency_ms: number;
}

export interface SystemMetrics {
  runtime: {
    app_mode: string;
    cache_backend: string;
    queue_backend: string;
    storage_backend: string;
    max_queue_depth: number;
  };
  http: {
    uptime_seconds: number;
    total_requests: number;
    error_requests: number;
    in_flight_requests: number;
    requests_last_60s: number;
    qps_1m: number;
    latency_ms: {
      avg: number;
      p50: number;
      p95: number;
      p99: number;
    };
    ocr_fingerprint_cache: {
      hits: number;
      misses: number;
      hit_rate_percent: number;
    };
    process_resources: {
      memory_rss_mb: number;
      cpu_percent: number;
      threads: number;
    };
    top_routes: Array<{
      route: string;
      count: number;
      avg_ms: number;
      p95_ms: number;
    }>;
    recent_traces?: Array<{
      trace_id: string;
      method: string;
      path: string;
      status_code: number;
      latency_ms: number;
      timestamp: string;
    }>;
  };
  cache: {
    backend: string;
    entries: number;
    max_entries: number;
    hits: number;
    misses: number;
    evictions: number;
    hit_rate_percent: number;
  };
  tenant?: {
    tenant_id: string;
    tenant_user_count: number;
    isolation_mode: string;
    papers_used: number;
    papers_quota: number;
    daily_ocr_used: number;
    daily_ocr_quota: number;
  };
  vector_index?: {
    engine: string;
    indexed_kb_docs: number;
    vector_dim: number;
    total_queries: number;
    avg_latency_ms: number;
  };
  rate_limit: {
    enabled: boolean;
    blocked_total: number;
  };
  ocr_queue: {
    pending: number;
    processing: number;
    active_depth: number;
    success: number;
    failed: number;
    success_rate_percent: number;
    avg_latency_ms: number;
  };
}

export const SUBJECT_OPTIONS = [
  "高等数学",
  "数据结构",
  "大学物理",
  "英语",
  "线性代数",
  "概率论与数理统计",
  "计算机网络",
  "操作系统",
];

export const QUESTION_TYPE_LABELS: Record<QuestionType, string> = {
  single_choice: "单选题",
  multi_choice: "多选题",
  fill_blank: "填空题",
  short_answer: "简答题",
  calculation: "计算题",
};

export const ERROR_REASON_LABELS: Record<ErrorReason, string> = {
  concept_unclear: "概念不清",
  calculation_error: "计算失误",
  misread_question: "审题偏差",
  time_insufficient: "时间不足",
  other: "其他原因",
};
