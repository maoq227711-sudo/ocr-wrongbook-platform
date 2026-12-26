/** 右侧观测栏：Context Window Token 预算监控与 Agent 工具动态注册中心 */

import React from "react";
import { Badge, Button, Card, Progress, Segmented, Tag, Typography } from "antd";
import { ApiOutlined, DeleteOutlined, ReloadOutlined } from "@ant-design/icons";
import type { AgentMemorySnapshot, AgentToolSpec } from "../../types";
import { CATEGORY_LABELS } from "./agentConfig";

const { Text, Paragraph } = Typography;

export interface AgentSidebarPanelProps {
  sessionId: string;
  memory: AgentMemorySnapshot | null;
  tools: AgentToolSpec[];
  categoryFilter: string;
  loadingTools: boolean;
  disabledActions: boolean;
  onCategoryChange: (cat: string) => void;
  onReloadTools: () => void;
  onClearMemory: () => void;
}

export const AgentSidebarPanel: React.FC<AgentSidebarPanelProps> = ({
  sessionId,
  memory,
  tools,
  categoryFilter,
  loadingTools,
  disabledActions,
  onCategoryChange,
  onReloadTools,
  onClearMemory,
}) => {
  const ctx = memory?.context_window;

  return (
    <div className="space-y-4">
      <Card
        size="small"
        title="Context Window 与会话记忆"
        extra={
          <Button
            size="small"
            danger
            type="text"
            icon={<DeleteOutlined />}
            disabled={disabledActions}
            onClick={onClearMemory}
          >
            清空
          </Button>
        }
        className="shadow-sm"
      >
        <div className="space-y-2.5 text-xs">
          <div className="flex justify-between">
            <Text type="secondary">会话 ID</Text>
            <Text code>{sessionId}</Text>
          </div>
          <div className="flex justify-between">
            <Text type="secondary">Token 预算占用</Text>
            <Text strong>
              {ctx?.used_tokens ?? 0} / {ctx?.max_tokens ?? 1600} tokens
            </Text>
          </div>
          <Progress
            percent={ctx?.utilization_pct ?? 0}
            size="small"
            status={(ctx?.utilization_pct ?? 0) > 85 ? "exception" : "active"}
          />
          <div className="flex justify-between">
            <Text type="secondary">已累计轮次 / 自动压缩轮次</Text>
            <Text>
              {memory?.turn_count ?? 0} 轮 / 已压缩 {ctx?.compressed_turns ?? 0} 轮
            </Text>
          </div>
          <div className="flex justify-between">
            <Text type="secondary">记忆实体（最近学科）</Text>
            <Tag color="blue" className="m-0">
              {memory?.entities?.last_subject || "未锁定"}
            </Tag>
          </div>
          {ctx?.summary_text && (
            <Paragraph className="bg-amber-50 border border-amber-200 rounded p-2 text-xs mb-0">
              <Text strong>滚动压缩摘要：</Text>
              {ctx.summary_text}
            </Paragraph>
          )}
        </div>
      </Card>

      <Card
        size="small"
        title={
          <span>
            <ApiOutlined /> Agent 工具动态注册中心
          </span>
        }
        extra={
          <Button
            size="small"
            type="text"
            icon={<ReloadOutlined />}
            loading={loadingTools}
            onClick={onReloadTools}
          />
        }
        className="shadow-sm"
      >
        <Segmented
          block
          size="small"
          className="mb-3"
          value={categoryFilter}
          onChange={(v) => onCategoryChange(String(v))}
          options={[
            { label: "全部", value: "all" },
            { label: "检索", value: "retrieval" },
            { label: "复习", value: "memory_review" },
            { label: "诊断", value: "reasoning" },
            { label: "学情", value: "analytics" },
          ]}
        />
        <div className="space-y-2 max-h-[340px] overflow-y-auto">
          {tools.map((t) => {
            const cat = CATEGORY_LABELS[t.category] || { text: t.category, color: "default" };
            return (
              <div key={t.name} className="p-2.5 rounded-lg border border-slate-200 bg-slate-50/60">
                <div className="flex items-center justify-between gap-1">
                  <Text strong className="text-xs truncate">
                    {t.name}
                  </Text>
                  <Tag color={cat.color} className="m-0 text-[11px]">
                    {cat.text}
                  </Tag>
                </div>
                <div className="text-[11px] text-slate-500 mt-1">{t.description}</div>
                <div className="flex items-center justify-between text-[11px] text-slate-400 mt-1.5">
                  <span>调用：{t.telemetry.calls} 次</span>
                  <span>
                    <Badge status="processing" /> 平均 {t.telemetry.avg_latency_ms} ms
                  </span>
                </div>
              </div>
            );
          })}
        </div>
      </Card>
    </div>
  );
};
