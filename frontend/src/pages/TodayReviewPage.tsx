/** 艾宾浩斯遗忘曲线今日复习打卡页面（1/2/4/7/15/30天动态调度） */

import React, { useEffect, useState } from "react";
import { Button, Card, Empty, Image, Progress, Rate, Result, Space, Spin, Steps, Tag, message } from "antd";
import { CheckOutlined, CloseOutlined, EyeOutlined, ReloadOutlined } from "@ant-design/icons";
import { reviewApi } from "../api/endpoints";
import { MarkdownKatex } from "../components/MarkdownKatex";
import { StructuredStem } from "../components/StructuredStem";
import type { WrongQuestion } from "../types";
import { ERROR_REASON_LABELS, QUESTION_TYPE_LABELS } from "../types";

export const TodayReviewPage: React.FC = () => {
  const [loading, setLoading] = useState(true);
  const [dueItems, setDueItems] = useState<WrongQuestion[]>([]);
  const [upcomingItems, setUpcomingItems] = useState<WrongQuestion[]>([]);
  const [stagesDays, setStagesDays] = useState<number[]>([1, 2, 4, 7, 15, 30]);
  const [todayDone, setTodayDone] = useState(0);

  const [revealed, setRevealed] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  const loadQueue = async () => {
    setLoading(true);
    try {
      const res = await reviewApi.today(undefined, true);
      setDueItems(res.items);
      setUpcomingItems(res.upcoming_items || []);
      setStagesDays(res.stages_days);
      setTodayDone(res.today_done_count);
      setRevealed(false);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadQueue();
  }, []);

  const current = dueItems[0] || null;
  const totalToday = todayDone + dueItems.length;
  const percent = totalToday > 0 ? Math.round((todayDone / totalToday) * 100) : 100;

  const handlePunch = async (result: "pass" | "fail") => {
    if (!current) return;
    setSubmitting(true);
    try {
      const res = await reviewApi.submit(current.id, result);
      if (result === "pass") {
        message.success(`已掌握！下次复习将在 ${res.next_interval_days} 天后推送`);
      } else {
        message.warning(`已重置周期并记录错次，${res.next_interval_days} 天后再次巩固`);
      }
      setDueItems((prev) => prev.slice(1));
      setTodayDone((d) => d + 1);
      setRevealed(false);
    } finally {
      setSubmitting(false);
    }
  };

  if (loading) {
    return (
      <div className="py-24 text-center space-y-3">
        <Spin size="large" />
        <div className="text-sm text-slate-500">正在计算今日艾宾浩斯到期复习队列...</div>
      </div>
    );
  }

  return (
    <div className="max-w-4xl mx-auto space-y-6">
      {/* 顶部艾宾浩斯周期进度概览 */}
      <Card className="shadow-sm border-slate-200">
        <div className="flex flex-wrap items-center justify-between gap-4 mb-4">
          <div>
            <h2 className="text-lg font-bold text-slate-800 m-0">艾宾浩斯遗忘曲线 · 今日复习队列</h2>
            <div className="text-xs text-slate-500 mt-1">
              系统按「{stagesDays.join("天 → ")}天」科学记忆节点自动调度复习计划
            </div>
          </div>
          <Space>
            <Tag color="blue">今日已完成 {todayDone} 题</Tag>
            <Tag color={dueItems.length > 0 ? "orange" : "green"}>剩余待复习 {dueItems.length} 题</Tag>
            <Button size="small" icon={<ReloadOutlined />} onClick={loadQueue}>
              刷新队列
            </Button>
          </Space>
        </div>
        <Progress percent={percent} status={dueItems.length === 0 ? "success" : "active"} />
      </Card>

      {/* 当前沉浸式复习卡片 */}
      {current ? (
        <Card className="shadow-md border-slate-200">
          <div className="flex flex-wrap items-center justify-between gap-2 pb-4 mb-4 border-b border-slate-100">
            <Space wrap>
              <Tag color="blue">{current.subject}</Tag>
              <Tag>{QUESTION_TYPE_LABELS[current.question_type] || current.question_type}</Tag>
              <Tag color="volcano">历史错误 {current.wrong_count} 次</Tag>
              {current.tags.map((t) => (
                <Tag key={t.id} color="geekblue">
                  # {t.name}
                </Tag>
              ))}
            </Space>
            <Rate disabled value={current.mastery_level} />
          </div>

          {/* 记忆曲线当前所处阶段可视化 */}
          <div className="mb-5 px-2">
            <Steps
              size="small"
              current={current.review_stage}
              items={stagesDays.map((d, idx) => ({
                title: `阶段 ${idx + 1}`,
                description: `${d} 天`,
              }))}
            />
          </div>

          <div className="rounded-xl bg-slate-50 border border-slate-200 p-5 mb-5">
            <div className="text-xs font-semibold text-slate-400 mb-3">
              {current.source_img_url ? "原题裁剪高清截图（点击可放大）" : "题目内容"}
            </div>
            {current.source_img_url ? (
              <div className="flex justify-center bg-white rounded-lg border border-slate-200 p-3">
                <Image
                  src={current.source_img_url}
                  alt="原题截图"
                  style={{ maxHeight: 420, objectFit: "contain" }}
                />
              </div>
            ) : (
              <StructuredStem stem={current.stem_text} />
            )}
          </div>

          {!revealed ? (
            <div className="text-center py-4">
              <Button type="primary" size="large" icon={<EyeOutlined />} onClick={() => setRevealed(true)}>
                先自行思考作答，点击展开参考解析
              </Button>
            </div>
          ) : (
            <div className="space-y-4">
              <div className="rounded-xl bg-emerald-50 border border-emerald-200 p-4">
                <div className="text-xs font-semibold text-emerald-700 mb-1.5">参考答案与解析</div>
                <MarkdownKatex content={current.answer_text || "暂无参考解析"} />
              </div>

              <div className="rounded-xl bg-amber-50 border border-amber-200 p-4 text-sm text-amber-950">
                <div className="text-xs font-semibold text-amber-700 mb-1">
                  历史错因（{ERROR_REASON_LABELS[current.error_reason] || current.error_reason}）与笔记
                </div>
                <MarkdownKatex content={current.note_text || "无补充笔记"} className="text-amber-950" />
              </div>

              <div className="flex flex-wrap justify-center gap-4 pt-3">
                <Button
                  danger
                  size="large"
                  icon={<CloseOutlined />}
                  loading={submitting}
                  onClick={() => handlePunch("fail")}
                  className="min-w-[180px]"
                >
                  仍不会（明天重来）
                </Button>
                <Button
                  type="primary"
                  size="large"
                  icon={<CheckOutlined />}
                  loading={submitting}
                  onClick={() => handlePunch("pass")}
                  className="min-w-[180px] bg-emerald-600 hover:bg-emerald-500"
                >
                  已掌握（推进下一周期）
                </Button>
              </div>
            </div>
          )}
        </Card>
      ) : (
        <Card className="shadow-sm border-slate-200">
          <Result
            status="success"
            title="太棒了！今日到期错题已全部复习完成"
            subTitle="系统会根据艾宾浩斯遗忘曲线在下次最佳记忆节点自动推送复习提醒。"
          />
        </Card>
      )}

      {/* 即将到期预览 */}
      {upcomingItems.length > 0 && (
        <Card title="近期排期预览（尚未到期）" className="shadow-sm border-slate-200">
          <div className="space-y-2">
            {upcomingItems.slice(0, 5).map((item) => (
              <div
                key={item.id}
                className="flex items-center justify-between rounded-lg bg-slate-50 px-3 py-2 text-xs border border-slate-100"
              >
                <div className="truncate max-w-xl text-slate-700">
                  <Tag color="blue" className="mr-2">
                    {item.subject}
                  </Tag>
                  {item.stem_text}
                </div>
                <span className="font-mono text-slate-400 shrink-0 ml-3">
                  下次复习：{item.next_review_at.slice(0, 10)}
                </span>
              </div>
            ))}
          </div>
        </Card>
      )}
    </div>
  );
};
