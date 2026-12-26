/** 系统性能与高并发监控台：实时展示 QPS、P50/P95/P99 延迟、缓存命中率、OCR 指纹去重、队列积压与进程资源 */

import React, { useCallback, useEffect, useState } from "react";
import { Alert, Button, Card, Col, Progress, Row, Space, Statistic, Switch, Table, Tag, Tooltip } from "antd";
import {
  ApiOutlined,
  CloudServerOutlined,
  DashboardOutlined,
  DatabaseOutlined,
  ReloadOutlined,
  SafetyOutlined,
  ThunderboltOutlined,
} from "@ant-design/icons";
import { systemApi } from "../api/endpoints";
import type { SystemMetrics } from "../types";

function formatUptime(seconds: number): string {
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = seconds % 60;
  if (h > 0) return `${h}h ${m}m ${s}s`;
  if (m > 0) return `${m}m ${s}s`;
  return `${s}s`;
}

export const MetricsPage: React.FC = () => {
  const [metrics, setMetrics] = useState<SystemMetrics | null>(null);
  const [loading, setLoading] = useState(false);
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [lastUpdated, setLastUpdated] = useState<string>("");

  const fetchMetrics = useCallback(async () => {
    setLoading(true);
    try {
      const data = await systemApi.metrics();
      setMetrics(data);
      setLastUpdated(new Date().toLocaleTimeString());
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchMetrics();
  }, [fetchMetrics]);

  useEffect(() => {
    if (!autoRefresh) return;
    const timer = window.setInterval(fetchMetrics, 5000);
    return () => window.clearInterval(timer);
  }, [autoRefresh, fetchMetrics]);

  const queuePercent = metrics
    ? Math.min(100, Math.round((metrics.ocr_queue.active_depth / Math.max(1, metrics.runtime.max_queue_depth)) * 100))
    : 0;

  return (
    <div className="space-y-5">
      {/* 顶部控制栏与架构运行模式说明 */}
      <Card className="shadow-sm border-slate-200" styles={{ body: { padding: "14px 20px" } }}>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2.5">
            <DashboardOutlined className="text-blue-600 text-lg" />
            <span className="font-semibold text-slate-800 text-base">系统高并发与全链路观测台</span>
            {metrics && (
              <>
                <Tag color="blue" className="m-0">
                  模式：{metrics.runtime.app_mode}
                </Tag>
                <Tag color={metrics.runtime.cache_backend === "redis" ? "purple" : "cyan"} className="m-0">
                  缓存：{metrics.cache.backend}
                </Tag>
                <Tag color="geekblue" className="m-0">
                  队列：{metrics.runtime.queue_backend}
                </Tag>
                <Tag color="green" className="m-0">
                  运行时长：{formatUptime(metrics.http.uptime_seconds)}
                </Tag>
              </>
            )}
          </div>

          <Space>
            {lastUpdated && <span className="text-xs text-slate-400">上次采集：{lastUpdated}</span>}
            <Space size={6} className="text-xs text-slate-600">
              <span>每 5 秒自动刷新</span>
              <Switch size="small" checked={autoRefresh} onChange={setAutoRefresh} />
            </Space>
            <Button size="small" icon={<ReloadOutlined />} loading={loading} onClick={fetchMetrics}>
              立即刷新
            </Button>
          </Space>
        </div>
      </Card>

      <Alert
        type="info"
        showIcon
        message="架构亮点：每个 API 响应自动注入 X-Request-ID 与 X-Response-Time-Ms；读接口启用 Cache-Aside 双模式缓存（本地 LRU+TTL / 生产 Redis），写操作精准前缀失效；OCR 流水线内置 SHA-256 内容指纹缓存与队列背压保护（503），敏感接口启用滑动窗口限流（429）。"
      />

      {/* 第一排：HTTP 吞吐与延迟分位数 */}
      <Row gutter={[16, 16]}>
        <Col xs={24} sm={12} lg={6}>
          <Card className="shadow-sm border-slate-200">
            <Statistic
              title="累计 API 请求 / 近 60s 吞吐"
              value={metrics?.http.total_requests ?? 0}
              prefix={<ApiOutlined className="text-blue-600" />}
              suffix={
                <span className="text-xs text-slate-400 ml-1">
                  ({metrics?.http.qps_1m ?? 0} QPS)
                </span>
              }
            />
            <div className="mt-2 text-xs text-slate-500 flex justify-between">
              <span>进行中：{metrics?.http.in_flight_requests ?? 0}</span>
              <span className={(metrics?.http.error_requests ?? 0) > 0 ? "text-red-500" : "text-emerald-600"}>
                5xx 异常：{metrics?.http.error_requests ?? 0}
              </span>
            </div>
          </Card>
        </Col>

        <Col xs={24} sm={12} lg={6}>
          <Card className="shadow-sm border-slate-200">
            <Statistic
              title="接口延迟 P50 / P95"
              value={metrics?.http.latency_ms.p50 ?? 0}
              precision={2}
              prefix={<ThunderboltOutlined className="text-amber-500" />}
              suffix={<span className="text-xs text-slate-500">ms</span>}
            />
            <div className="mt-2 text-xs text-slate-500 flex justify-between">
              <span>P95：{metrics?.http.latency_ms.p95 ?? 0} ms</span>
              <span>P99：{metrics?.http.latency_ms.p99 ?? 0} ms</span>
            </div>
          </Card>
        </Col>

        <Col xs={24} sm={12} lg={6}>
          <Card className="shadow-sm border-slate-200">
            <Statistic
              title="Cache-Aside 缓存命中率"
              value={metrics?.cache.hit_rate_percent ?? 0}
              precision={1}
              prefix={<DatabaseOutlined className="text-emerald-600" />}
              suffix="%"
            />
            <div className="mt-2 text-xs text-slate-500 flex justify-between">
              <span>
                命中 {metrics?.cache.hits ?? 0} / 回源 {metrics?.cache.misses ?? 0}
              </span>
              <span>条目：{metrics?.cache.entries ?? 0}</span>
            </div>
          </Card>
        </Col>

        <Col xs={24} sm={12} lg={6}>
          <Card className="shadow-sm border-slate-200">
            <Statistic
              title="服务进程内存占用 (RSS)"
              value={metrics?.http.process_resources.memory_rss_mb ?? 0}
              precision={1}
              prefix={<CloudServerOutlined className="text-indigo-600" />}
              suffix="MB"
            />
            <div className="mt-2 text-xs text-slate-500 flex justify-between">
              <span>CPU：{metrics?.http.process_resources.cpu_percent ?? 0}%</span>
              <span>线程数：{metrics?.http.process_resources.threads ?? 0}</span>
            </div>
          </Card>
        </Col>
      </Row>

      {/* 第二排：OCR 指纹缓存、异步任务队列与滑动窗口限流 */}
      <Row gutter={[16, 16]}>
        <Col xs={24} lg={8}>
          <Card title="OCR SHA-256 内容指纹缓存" size="small" className="shadow-sm border-slate-200 h-full">
            <div className="space-y-3">
              <div className="flex items-center justify-between text-sm">
                <span className="text-slate-600">重复切片零推理命中率</span>
                <span className="font-bold text-blue-600">
                  {metrics?.http.ocr_fingerprint_cache.hit_rate_percent ?? 0}%
                </span>
              </div>
              <Progress
                percent={metrics?.http.ocr_fingerprint_cache.hit_rate_percent ?? 0}
                strokeColor="#2563eb"
                showInfo={false}
              />
              <div className="grid grid-cols-2 gap-2 text-xs">
                <div className="rounded-lg bg-blue-50 p-2.5">
                  <div className="text-slate-500">指纹命中次数</div>
                  <div className="text-lg font-bold text-blue-700">{metrics?.http.ocr_fingerprint_cache.hits ?? 0}</div>
                </div>
                <div className="rounded-lg bg-slate-50 p-2.5">
                  <div className="text-slate-500">首次推理次数</div>
                  <div className="text-lg font-bold text-slate-700">
                    {metrics?.http.ocr_fingerprint_cache.misses ?? 0}
                  </div>
                </div>
              </div>
              <div className="text-xs text-slate-500">
                同一切题区域与预处理参数计算 SHA-256 指纹，重试或重复提交时直接毫秒级返回，省去 ONNX CPU 推理开销。
              </div>
            </div>
          </Card>
        </Col>

        <Col xs={24} lg={8}>
          <Card title="OCR 异步队列与背压保护" size="small" className="shadow-sm border-slate-200 h-full">
            <div className="space-y-3">
              <div className="flex items-center justify-between text-sm">
                <span className="text-slate-600">
                  当前积压深度 / 背压阈值
                </span>
                <span className="font-bold text-slate-800">
                  {metrics?.ocr_queue.active_depth ?? 0} / {metrics?.runtime.max_queue_depth ?? 50}
                </span>
              </div>
              <Progress
                percent={queuePercent}
                status={queuePercent >= 80 ? "exception" : "active"}
                showInfo={false}
              />
              <div className="grid grid-cols-3 gap-2 text-xs text-center">
                <div className="rounded-lg bg-emerald-50 p-2">
                  <div className="text-slate-500">成功任务</div>
                  <div className="text-base font-bold text-emerald-700">{metrics?.ocr_queue.success ?? 0}</div>
                </div>
                <div className="rounded-lg bg-amber-50 p-2">
                  <div className="text-slate-500">成功率</div>
                  <div className="text-base font-bold text-amber-700">
                    {metrics?.ocr_queue.success_rate_percent ?? 100}%
                  </div>
                </div>
                <div className="rounded-lg bg-slate-50 p-2">
                  <div className="text-slate-500">平均耗时</div>
                  <div className="text-base font-bold text-slate-700">{metrics?.ocr_queue.avg_latency_ms ?? 0}ms</div>
                </div>
              </div>
              <div className="text-xs text-slate-500">
                当待处理任务超过阈值自动触发 503 背压保护，避免高并发图片涌入导致 8GB 单机 OOM。
              </div>
            </div>
          </Card>
        </Col>

        <Col xs={24} lg={8}>
          <Card title="接口防刷与滑动窗口限流" size="small" className="shadow-sm border-slate-200 h-full">
            <div className="space-y-3">
              <div className="flex items-center justify-between">
                <Space>
                  <SafetyOutlined className="text-emerald-600 text-lg" />
                  <span className="text-sm font-medium text-slate-700">滑动窗口限流器</span>
                </Space>
                <Tag color={metrics?.rate_limit.enabled ? "success" : "default"} className="m-0">
                  {metrics?.rate_limit.enabled ? "运行中" : "已关闭"}
                </Tag>
              </div>
              <div className="rounded-xl bg-slate-50 border border-slate-200 p-3 flex items-center justify-between">
                <div>
                  <div className="text-xs text-slate-500">累计拦截超频请求（HTTP 429）</div>
                  <div className="text-2xl font-bold text-slate-800 mt-0.5">
                    {metrics?.rate_limit.blocked_total ?? 0}
                  </div>
                </div>
                <Tooltip title="保护登录、注册、OCR 推理与 AI 辅助接口免受恶意刷接口">
                  <Tag color="volcano">自动防刷</Tag>
                </Tooltip>
              </div>
              <div className="text-xs text-slate-500 leading-relaxed">
                默认阈值：登录 60次/分 · 注册 30次/分 · OCR 提交 40次/分 · AI 辅导 45次/分，超限返回 429 与 Retry-After。
              </div>
            </div>
          </Card>
        </Col>
      </Row>

      {/* 新增：多租户逻辑隔离配额 + 轻量本地向量索引监控 */}
      <Row gutter={[16, 16]}>
        <Col xs={24} lg={12}>
          <Card title="多租户资源隔离与配额监控" size="small" className="shadow-sm border-slate-200 h-full">
            <div className="space-y-2.5 text-xs">
              <div className="flex items-center justify-between">
                <span className="text-slate-500">当前租户命名空间</span>
                <Tag color="purple" className="m-0 font-mono">
                  {metrics?.tenant?.tenant_id ?? "default"}（{metrics?.tenant?.tenant_user_count ?? 1} 用户）
                </Tag>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-slate-500">试卷存储配额已用</span>
                <span className="font-semibold text-slate-800">
                  {metrics?.tenant?.papers_used ?? 0} / {metrics?.tenant?.papers_quota ?? 200} 份
                </span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-slate-500">24 小时 OCR 调用配额</span>
                <span className="font-semibold text-slate-800">
                  {metrics?.tenant?.daily_ocr_used ?? 0} / {metrics?.tenant?.daily_ocr_quota ?? 300} 次
                </span>
              </div>
              <div className="text-slate-500 pt-1">
                租户间实现班级学情聚合隔离、Redis/缓存命名空间隔离及「租户+用户」独立限流防校园网 NAT 误伤。
              </div>
            </div>
          </Card>
        </Col>

        <Col xs={24} lg={12}>
          <Card title="轻量本地向量索引（RAG 语义检索引擎）" size="small" className="shadow-sm border-slate-200 h-full">
            <div className="grid grid-cols-3 gap-2 text-xs text-center mb-2">
              <div className="rounded-lg bg-indigo-50 p-2">
                <div className="text-slate-500">索引知识文档</div>
                <div className="text-base font-bold text-indigo-700">
                  {metrics?.vector_index?.indexed_kb_docs ?? 113} 类
                </div>
              </div>
              <div className="rounded-lg bg-cyan-50 p-2">
                <div className="text-slate-500">特征向量维度</div>
                <div className="text-base font-bold text-cyan-700">{metrics?.vector_index?.vector_dim ?? 0} 维</div>
              </div>
              <div className="rounded-lg bg-emerald-50 p-2">
                <div className="text-slate-500">平均检索耗时</div>
                <div className="text-base font-bold text-emerald-700">
                  {metrics?.vector_index?.avg_latency_ms ?? 0} ms
                </div>
              </div>
            </div>
            <div className="text-xs text-slate-500">
              基于 jieba + 子线性 TF-IDF + L2 归一化内积检索，零重型向量库依赖，累计执行{" "}
              <strong>{metrics?.vector_index?.total_queries ?? 0}</strong> 次低延迟本地 RAG 语义召回。
            </div>
          </Card>
        </Col>
      </Row>

      {/* 第三排：热点路由耗时统计表 */}
      <Card title="Top-10 热点接口延迟分布（最近 200 次采样）" size="small" className="shadow-sm border-slate-200">
        <Table
          size="small"
          rowKey="route"
          pagination={false}
          dataSource={metrics?.http.top_routes ?? []}
          columns={[
            {
              title: "归并路由路径",
              dataIndex: "route",
              render: (v: string) => <code className="text-xs text-blue-700 bg-blue-50 px-2 py-0.5 rounded">{v}</code>,
            },
            {
              title: "调用次数",
              dataIndex: "count",
              width: 120,
              align: "right",
            },
            {
              title: "平均耗时 (ms)",
              dataIndex: "avg_ms",
              width: 140,
              align: "right",
              render: (v: number) => <span className={v > 200 ? "text-amber-600 font-semibold" : "text-slate-700"}>{v} ms</span>,
            },
            {
              title: "P95 延迟 (ms)",
              dataIndex: "p95_ms",
              width: 140,
              align: "right",
              render: (v: number) => (
                <Tag color={v < 50 ? "green" : v < 300 ? "blue" : "orange"} className="m-0">
                  {v} ms
                </Tag>
              ),
            },
          ]}
        />
      </Card>

      {/* 第四排：全链路调用追踪瀑布表（Trace-ID） */}
      <Card title="全链路请求追踪日志（最新 20 条 Trace-ID 采样）" size="small" className="shadow-sm border-slate-200">
        <Table
          size="small"
          rowKey={(r) => `${r.trace_id}-${r.timestamp}`}
          pagination={false}
          dataSource={metrics?.http.recent_traces ?? []}
          columns={[
            { title: "时间", dataIndex: "timestamp", width: 95 },
            {
              title: "Trace-ID",
              dataIndex: "trace_id",
              width: 165,
              render: (v: string) => <code className="text-[11px] text-slate-600">{v}</code>,
            },
            {
              title: "方法",
              dataIndex: "method",
              width: 80,
              render: (m: string) => <Tag color={m === "GET" ? "blue" : m === "POST" ? "purple" : "orange"} className="m-0">{m}</Tag>,
            },
            {
              title: "请求路径",
              dataIndex: "path",
              render: (p: string) => <span className="text-xs font-mono text-slate-700">{p}</span>,
            },
            {
              title: "状态码",
              dataIndex: "status_code",
              width: 90,
              align: "center",
              render: (code: number) => (
                <Tag color={code < 300 ? "success" : code < 500 ? "warning" : "error"} className="m-0">
                  {code}
                </Tag>
              ),
            },
            {
              title: "耗时",
              dataIndex: "latency_ms",
              width: 100,
              align: "right",
              render: (ms: number) => <span className="text-xs font-semibold">{ms} ms</span>,
            },
          ]}
        />
      </Card>
    </div>
  );
};
