/** 三阶段智能复习计划 Workflow 展示与触发面板 */

import React from "react";
import { Alert, Button, Card, Collapse, Empty, Image, InputNumber, Select, Space, Steps, Tag, Typography } from "antd";
import { CheckCircleOutlined, FileImageOutlined, LinkOutlined, ThunderboltOutlined } from "@ant-design/icons";
import { MarkdownKatex } from "../MarkdownKatex";
import { StructuredStem } from "../StructuredStem";
import { SUBJECT_OPTIONS, type StudyPlanWorkflowResponse } from "../../types";

const { Text } = Typography;

export interface AgentWorkflowPanelProps {
  subject: string;
  limit: number;
  loading: boolean;
  result: StudyPlanWorkflowResponse | null;
  onSubjectChange: (v: string) => void;
  onLimitChange: (v: number) => void;
  onRun: () => void;
  onOpenWrongBook: () => void;
}

export const AgentWorkflowPanel: React.FC<AgentWorkflowPanelProps> = ({
  subject,
  limit,
  loading,
  result,
  onSubjectChange,
  onLimitChange,
  onRun,
  onOpenWrongBook,
}) => {
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3 bg-slate-50 p-3 rounded-xl border border-slate-200">
        <Select
          allowClear
          placeholder="全部学科"
          style={{ width: 160 }}
          value={subject || undefined}
          onChange={(v) => onSubjectChange(v || "")}
          options={SUBJECT_OPTIONS.map((s) => ({ label: s, value: s }))}
        />
        <Space>
          <Text type="secondary">规划题数：</Text>
          <InputNumber min={1} max={10} value={limit} onChange={(v) => onLimitChange(Number(v || 5))} />
        </Space>
        <Button type="primary" icon={<ThunderboltOutlined />} loading={loading} onClick={onRun}>
          一键运行 3 阶段复习规划 Workflow
        </Button>
      </div>

      {!result ? (
        <Empty
          description="点击上方按钮串联执行：到期错题召回 → 批量 5 维考点诊断 → 个性化原题图文复习清单"
          className="my-10"
        />
      ) : (
        <div className="space-y-4">
          <Alert
            type="success"
            showIcon
            icon={<CheckCircleOutlined />}
            message={`Workflow ${result.workflow_id} 已完成（总耗时 ${result.total_latency_ms} ms）`}
            description={result.plan_summary}
          />

          <Steps
            size="small"
            current={result.stages.length}
            items={result.stages.map((st) => ({
              title: st.name,
              status: "finish",
              description: `${st.output_summary}（${st.latency_ms} ms）`,
            }))}
          />

          {result.priority_knowledge_points.length > 0 && (
            <div className="flex flex-wrap items-center gap-2">
              <Text strong>今日优先攻克考点：</Text>
              {result.priority_knowledge_points.map((kp) => (
                <Tag key={kp} color="volcano">
                  {kp}
                </Tag>
              ))}
            </div>
          )}

          <Image.PreviewGroup>
            <div className="space-y-3">
              {result.action_items.map((item, idx) => (
                <Card key={item.question_id} size="small" className="bg-slate-50/70 border-slate-200">
                  <div className="flex flex-wrap items-start justify-between gap-2 pb-2 border-b border-slate-100">
                    <Space wrap size={6}>
                      <span className="inline-flex items-center justify-center px-2.5 py-0.5 rounded-full bg-slate-900 text-white text-xs font-semibold">
                        #{idx + 1}
                      </span>
                      <span className="text-[11px] text-slate-400">记录 ID:{item.question_id}</span>
                      <Tag color="blue" className="m-0">
                        {item.subject}
                      </Tag>
                      <Tag color={item.is_due_now ? "red" : "cyan"} className="m-0">
                        {item.is_due_now ? "今日到期" : "即将到期"}
                      </Tag>
                      <Tag color="volcano" className="m-0">
                        错 {item.wrong_count} 次
                      </Tag>
                      <Tag color="gold" className="m-0">
                        预计 {item.estimated_minutes} 分钟
                      </Tag>
                      {item.has_image && item.source_img_url && (
                        <Tag color="cyan" icon={<FileImageOutlined />} className="m-0">
                          原题裁剪图
                        </Tag>
                      )}
                    </Space>
                    <Button size="small" type="link" icon={<LinkOutlined />} onClick={onOpenWrongBook}>
                      去错题本
                    </Button>
                  </div>

                  <div className="mt-2.5 space-y-2.5">
                    {item.has_image && item.source_img_url ? (
                      <div className="rounded-lg border border-slate-200 bg-white p-2.5 flex flex-col items-center">
                        <Image
                          src={item.source_img_url}
                          alt={`复习错题 #${idx + 1}（记录 ID:${item.question_id}）原图`}
                          style={{ maxHeight: 240, objectFit: "contain" }}
                          className="rounded max-w-full"
                        />
                        <div className="mt-1 text-[11px] text-slate-400">原题裁剪图 · 点击放大自测</div>
                      </div>
                    ) : (
                      <div className="rounded-lg border border-slate-200 bg-white p-2.5 text-sm">
                        <StructuredStem stem={item.stem_text || item.stem_preview} />
                      </div>
                    )}

                    <div className="rounded-lg bg-white border border-slate-200/80 p-2.5 text-xs text-slate-700 space-y-1">
                      <div>
                        <Text strong>推荐最优解法：</Text>
                        {item.recommended_method}
                      </div>
                      {item.associated_knowledge.length > 0 && (
                        <div>
                          <Text strong>关联考点：</Text>
                          {item.associated_knowledge.join("、")}
                        </div>
                      )}
                      {item.error_diagnosis && (
                        <div>
                          <Text strong>易错避坑：</Text>
                          {item.error_diagnosis}
                        </div>
                      )}
                    </div>

                    {(item.answer_text || (item.has_image && item.stem_text)) && (
                      <Collapse
                        size="small"
                        ghost
                        items={[
                          {
                            key: "detail",
                            label: <span className="text-xs text-slate-500">展开参考答案与 OCR 题干文字</span>,
                            children: (
                              <div className="space-y-2 text-xs">
                                {item.has_image && item.stem_text && (
                                  <div className="rounded bg-white border border-slate-200 p-2">
                                    <div className="text-slate-400 mb-1">OCR 识别题干：</div>
                                    <StructuredStem stem={item.stem_text} />
                                  </div>
                                )}
                                {item.answer_text && (
                                  <div className="rounded bg-emerald-50/50 border border-emerald-200 p-2">
                                    <div className="text-emerald-700 font-medium mb-1">参考答案与解析：</div>
                                    <MarkdownKatex content={item.answer_text} />
                                  </div>
                                )}
                              </div>
                            ),
                          },
                        ]}
                      />
                    )}
                  </div>
                </Card>
              ))}
            </div>
          </Image.PreviewGroup>
        </div>
      )}
    </div>
  );
};
