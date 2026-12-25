/** ECharts 学情统计看板（个人趋势/薄弱雷达/错因分布 + 教师端全班高频错题 Top 20 一键组卷） */

import React, { useEffect, useMemo, useState } from "react";
import { Button, Card, Empty, Segmented, Space, Spin, Table, Tabs, Tag, message } from "antd";
import type { ColumnsType } from "antd/es/table";
import {
  BookOutlined,
  CheckCircleOutlined,
  ClockCircleOutlined,
  FileAddOutlined,
  FireOutlined,
  PrinterOutlined,
  TrophyOutlined,
} from "@ant-design/icons";
import type * as echarts from "echarts";
import { useNavigate } from "react-router-dom";
import { analyticsApi } from "../api/endpoints";
import { EChartBox } from "../components/EChartBox";
import { MarkdownKatex } from "../components/MarkdownKatex";
import { useAuthStore } from "../stores/authStore";
import { useBasketStore } from "../stores/basketStore";
import type { AnalyticsOverview, ClassTopErrorItem } from "../types";
import { QUESTION_TYPE_LABELS } from "../types";

export const DashboardPage: React.FC = () => {
  const navigate = useNavigate();
  const user = useAuthStore((s) => s.user);
  const addManyToBasket = useBasketStore((s) => s.addMany);

  const [days, setDays] = useState<number>(30);
  const [loading, setLoading] = useState(true);
  const [overview, setOverview] = useState<AnalyticsOverview | null>(null);
  const [classTop, setClassTop] = useState<ClassTopErrorItem[]>([]);
  const [classLoading, setClassLoading] = useState(false);

  const isTeacherOrAdmin = user?.role === "teacher" || user?.role === "admin";

  useEffect(() => {
    let active = true;
    setLoading(true);
    analyticsApi
      .overview(days)
      .then((res) => {
        if (active) setOverview(res);
      })
      .catch(() => {
        if (active) setOverview(null);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [days]);

  useEffect(() => {
    if (!isTeacherOrAdmin) return;
    let active = true;
    setClassLoading(true);
    analyticsApi
      .classTopErrors(undefined, 20)
      .then((res) => {
        if (active) setClassTop(res.items);
      })
      .catch(() => {
        if (active) setClassTop([]);
      })
      .finally(() => {
        if (active) setClassLoading(false);
      });
    return () => {
      active = false;
    };
  }, [isTeacherOrAdmin]);

  const trendOption = useMemo<echarts.EChartsOption>(() => {
    const list = overview?.daily_trend || [];
    return {
      tooltip: { trigger: "axis" },
      legend: { data: ["新增错题", "复习打卡", "打卡掌握"], bottom: 0 },
      grid: { top: 24, left: 36, right: 20, bottom: 38 },
      xAxis: {
        type: "category",
        data: list.map((d) => d.date.slice(5)),
        axisLine: { lineStyle: { color: "#cbd5e1" } },
      },
      yAxis: {
        type: "value",
        minInterval: 1,
        splitLine: { lineStyle: { color: "#f1f5f9" } },
      },
      series: [
        {
          name: "新增错题",
          type: "bar",
          barMaxWidth: 16,
          itemStyle: { color: "#3b82f6", borderRadius: [4, 4, 0, 0] },
          data: list.map((d) => d.added_count),
        },
        {
          name: "复习打卡",
          type: "line",
          smooth: true,
          itemStyle: { color: "#8b5cf6" },
          data: list.map((d) => d.reviewed_count),
        },
        {
          name: "打卡掌握",
          type: "line",
          smooth: true,
          itemStyle: { color: "#10b981" },
          areaStyle: { color: "rgba(16, 185, 129, 0.12)" },
          data: list.map((d) => d.pass_count),
        },
      ],
    };
  }, [overview]);

  const radarOption = useMemo<echarts.EChartsOption>(() => {
    const items = overview?.knowledge_radar || [];
    const maxScore = Math.max(10, ...items.map((i) => i.weakness_score));
    return {
      tooltip: {},
      radar: {
        radius: "66%",
        indicator:
          items.length >= 3
            ? items.map((i) => ({ name: `${i.name}`, max: Math.ceil(maxScore * 1.15) }))
            : [
                { name: "暂无足够知识点", max: 10 },
                { name: "请归集错题", max: 10 },
                { name: "绑定标签", max: 10 },
              ],
      },
      series: [
        {
          type: "radar",
          data: [
            {
              value: items.length >= 3 ? items.map((i) => i.weakness_score) : [0, 0, 0],
              name: "知识点薄弱指数",
              areaStyle: { color: "rgba(37, 99, 235, 0.22)" },
              lineStyle: { color: "#2563eb", width: 2 },
              itemStyle: { color: "#2563eb" },
            },
          ],
        },
      ],
    };
  }, [overview]);

  const reasonOption = useMemo<echarts.EChartsOption>(() => {
    const list = overview?.error_reason_distribution || [];
    return {
      tooltip: { trigger: "item", formatter: "{b}: {c} 题 ({d}%)" },
      legend: { bottom: 0 },
      series: [
        {
          name: "错因分布",
          type: "pie",
          radius: ["45%", "72%"],
          center: ["50%", "44%"],
          itemStyle: { borderRadius: 6, borderColor: "#fff", borderWidth: 2 },
          data: list.map((r) => ({ name: r.label, value: r.count })),
        },
      ],
    };
  }, [overview]);

  const handleImportTopToBasket = (rows: ClassTopErrorItem[]) => {
    if (rows.length === 0) return;
    addManyToBasket(
      rows.map((r) => ({
        id: r.question_id,
        subject: r.subject,
        question_type: r.question_type,
        stem_text: r.stem_text,
        wrong_count: r.total_wrong_count,
        tags: r.tags,
      }))
    );
    message.success(`已将 ${rows.length} 道高频错题加入组卷篮`);
    navigate("/export");
  };

  const teacherColumns: ColumnsType<ClassTopErrorItem> = [
    {
      title: "学科",
      dataIndex: "subject",
      width: 100,
      render: (v: string) => <Tag color="blue">{v}</Tag>,
    },
    {
      title: "题型",
      dataIndex: "question_type",
      width: 90,
      render: (v: keyof typeof QUESTION_TYPE_LABELS) => QUESTION_TYPE_LABELS[v] || v,
    },
    {
      title: "高频错题题干",
      dataIndex: "stem_text",
      render: (v: string) => (
        <div className="max-w-xl line-clamp-2 text-sm">
          <MarkdownKatex content={v} />
        </div>
      ),
    },
    {
      title: "累计错次",
      dataIndex: "total_wrong_count",
      width: 100,
      render: (v: number) => <Tag color="volcano">{v} 次</Tag>,
    },
    {
      title: "涉及人数",
      dataIndex: "student_count",
      width: 95,
      render: (v: number) => `${v} 人`,
    },
    {
      title: "平均掌握度",
      dataIndex: "avg_mastery",
      width: 100,
      render: (v: number) => `${v} ★`,
    },
  ];

  const personalView = loading ? (
    <div className="py-24 text-center">
      <Spin size="large" />
    </div>
  ) : !overview ? (
    <Empty description="暂无学情数据" />
  ) : (
    <div className="space-y-6">
      {/* 顶部 4 张 KPI 核心指标卡 */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
        <Card className="shadow-sm border-slate-200 hover:shadow transition-shadow">
          <div className="flex items-center justify-between">
            <div>
              <div className="text-xs text-slate-500">累计归集错题</div>
              <div className="text-3xl font-bold text-slate-800 mt-1">{overview.summary.total_questions}</div>
            </div>
            <div className="w-11 h-11 rounded-xl bg-blue-50 text-blue-600 flex items-center justify-center text-xl">
              <BookOutlined />
            </div>
          </div>
          <div className="mt-3">
            <Button type="link" size="small" className="p-0" icon={<FileAddOutlined />} onClick={() => navigate("/upload")}>
              去拍题/上传新试卷 →
            </Button>
          </div>
        </Card>

        <Card className="shadow-sm border-slate-200 hover:shadow transition-shadow">
          <div className="flex items-center justify-between">
            <div>
              <div className="text-xs text-slate-500">今日到期复习</div>
              <div className="text-3xl font-bold text-amber-600 mt-1">{overview.summary.today_due_count}</div>
            </div>
            <div className="w-11 h-11 rounded-xl bg-amber-50 text-amber-600 flex items-center justify-center text-xl">
              <ClockCircleOutlined />
            </div>
          </div>
          <div className="mt-3">
            <Button type="link" size="small" className="p-0" onClick={() => navigate("/review")}>
              立即开始艾宾浩斯打卡 →
            </Button>
          </div>
        </Card>

        <Card className="shadow-sm border-slate-200 hover:shadow transition-shadow">
          <div className="flex items-center justify-between">
            <div>
              <div className="text-xs text-slate-500">已掌握错题（≥4星）</div>
              <div className="text-3xl font-bold text-emerald-600 mt-1">{overview.summary.mastered_count}</div>
            </div>
            <div className="w-11 h-11 rounded-xl bg-emerald-50 text-emerald-600 flex items-center justify-center text-xl">
              <CheckCircleOutlined />
            </div>
          </div>
          <div className="mt-3 text-xs text-slate-500">平均掌握星级：{overview.summary.avg_mastery} / 5.0</div>
        </Card>

        <Card className="shadow-sm border-slate-200 hover:shadow transition-shadow">
          <div className="flex items-center justify-between">
            <div>
              <div className="text-xs text-slate-500">近 {days} 天复习打卡</div>
              <div className="text-3xl font-bold text-indigo-600 mt-1">{overview.summary.total_reviews}</div>
            </div>
            <div className="w-11 h-11 rounded-xl bg-indigo-50 text-indigo-600 flex items-center justify-center text-xl">
              <TrophyOutlined />
            </div>
          </div>
          <div className="mt-3 text-xs text-slate-500">坚持周期打卡可显著降低遗忘率</div>
        </Card>
      </div>

      {/* 30 天趋势图 */}
      <Card
        className="shadow-sm border-slate-200"
        title="错题归集与艾宾浩斯复习趋势"
        extra={
          <Segmented
            size="small"
            value={days}
            onChange={(v) => setDays(Number(v))}
            options={[
              { label: "近 14 天", value: 14 },
              { label: "近 30 天", value: 30 },
            ]}
          />
        }
      >
        <EChartBox option={trendOption} height={300} />
      </Card>

      {/* 薄弱知识点雷达 + 错因分布饼图 */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
        <Card className="lg:col-span-7 shadow-sm border-slate-200" title="薄弱知识点雷达图（薄弱指数越高越需巩固）">
          {overview.knowledge_radar.length >= 3 ? (
            <EChartBox option={radarOption} height={320} />
          ) : overview.knowledge_radar.length > 0 ? (
            <div className="space-y-3 py-4">
              <div className="text-xs text-slate-500">当前已绑定 {overview.knowledge_radar.length} 个知识点（满 3 个知识点自动升级为多维雷达图）：</div>
              {overview.knowledge_radar.map((item) => (
                <div key={`${item.subject}_${item.name}`} className="rounded-lg border border-slate-100 bg-slate-50 px-4 py-3 flex items-center justify-between">
                  <div>
                    <Tag color="blue">{item.subject}</Tag>
                    <span className="font-medium text-slate-800">{item.name}</span>
                  </div>
                  <Space>
                    <Tag color="volcano">薄弱指数 {item.weakness_score}</Tag>
                    <span className="text-xs text-slate-500">错 {item.wrong_total} 次 · 均星 {item.avg_mastery}</span>
                  </Space>
                </div>
              ))}
            </div>
          ) : (
            <Empty description="为错题绑定知识点标签后自动生成雷达图" />
          )}
        </Card>

        <Card className="lg:col-span-5 shadow-sm border-slate-200" title="错因分类占比分析">
          {overview.error_reason_distribution.length > 0 ? (
            <EChartBox option={reasonOption} height={320} />
          ) : (
            <Empty description="暂无错因分布数据" />
          )}
        </Card>
      </div>
    </div>
  );

  if (!isTeacherOrAdmin) {
    return personalView;
  }

  return (
    <Tabs
      defaultActiveKey={user?.role === "teacher" ? "teacher" : "personal"}
      items={[
        { key: "personal", label: "个人学情看板", children: personalView },
        {
          key: "teacher",
          label: (
            <span>
              <FireOutlined className="mr-1 text-rose-500" />
              班级高频错题 Top 20（教师讲评）
            </span>
          ),
          children: (
            <Card
              className="shadow-sm border-slate-200"
              title="全平台学生高频错题排行"
              extra={
                <Space>
                  <Button
                    type="primary"
                    icon={<PrinterOutlined />}
                    disabled={classTop.length === 0}
                    onClick={() => handleImportTopToBasket(classTop)}
                  >
                    一键全部加入组卷篮（导出讲评卷）
                  </Button>
                </Space>
              }
            >
              <Table
                rowKey="question_id"
                loading={classLoading}
                columns={teacherColumns}
                dataSource={classTop}
                pagination={false}
              />
            </Card>
          ),
        },
      ]}
    />
  );
};
