/** OCR 逐题异步识别队列与图文校对台：支持独立单题切换、大框自动拆题与一键批量归集错题本 */

import React, { useEffect, useMemo, useState } from "react";
import { Alert, Button, Card, Empty, Progress, Space, Spin, Tag, Tooltip, message } from "antd";
import {
  ArrowLeftOutlined,
  CheckCircleOutlined,
  CloudUploadOutlined,
  ReloadOutlined,
  ScissorOutlined,
  SyncOutlined,
} from "@ant-design/icons";
import { useNavigate, useSearchParams } from "react-router-dom";
import { ocrApi, paperApi, questionApi } from "../api/endpoints";
import { ReviewProofreadPane } from "../components/ReviewProofreadPane";
import type { OcrTask } from "../types";

const STATUS_META: Record<string, { label: string; color: string }> = {
  PENDING: { label: "排队中", color: "default" },
  PROCESSING: { label: "切图识别中", color: "processing" },
  SUCCESS: { label: "已完成", color: "success" },
  FAILED: { label: "失败", color: "error" },
};

function getTaskLabel(task: OcrTask, index: number): string {
  return task.crop_box_json?.label || `题 #${index + 1}`;
}

export const OcrProofreadPage: React.FC = () => {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const taskIdsParam = searchParams.get("taskIds") || "";
  const subjectParam = searchParams.get("subject") || "高等数学";

  const [tasks, setTasks] = useState<OcrTask[]>([]);
  const [resolvedSubject, setResolvedSubject] = useState<string>(subjectParam);
  const [activeTaskId, setActiveTaskId] = useState<number | null>(null);
  const [savedTaskIds, setSavedTaskIds] = useState<Record<number, number>>({});
  const [loadingInitial, setLoadingInitial] = useState(true);
  const [splitting, setSplitting] = useState(false);
  const [batchSaving, setBatchSaving] = useState(false);

  const parsedTaskIds = useMemo(
    () =>
      taskIdsParam
        .split(",")
        .map((x) => Number(x.trim()))
        .filter((n) => Number.isFinite(n) && n > 0),
    [taskIdsParam]
  );

  // 若未带 taskIds 参数，自动加载用户最近一份试卷的 OCR 任务列表方便续校
  useEffect(() => {
    let active = true;
    const bootstrap = async () => {
      setLoadingInitial(true);
      try {
        if (parsedTaskIds.length > 0) {
          setResolvedSubject(subjectParam);
          const res = await ocrApi.getBatch(parsedTaskIds);
          if (!active) return;
          setTasks(res.tasks);
          if (res.tasks.length > 0) setActiveTaskId(res.tasks[0].id);
        } else {
          const papersRes = await paperApi.list({ page: 1, page_size: 5 });
          for (const p of papersRes.items) {
            const detail = await paperApi.detail(p.id);
            if (detail.tasks && detail.tasks.length > 0) {
              if (!active) return;
              setResolvedSubject(detail.subject || "高等数学");
              setTasks(detail.tasks);
              setActiveTaskId(detail.tasks[0].id);
              break;
            }
          }
        }
      } finally {
        if (active) setLoadingInitial(false);
      }
    };
    bootstrap();
    return () => {
      active = false;
    };
  }, [parsedTaskIds, subjectParam]);

  // 存在未完成任务时每 800ms 批量轮询直至全部终态
  const hasRunning = tasks.some((t) => t.status === "PENDING" || t.status === "PROCESSING");
  const taskIdsKey = useMemo(() => tasks.map((t) => t.id).join(","), [tasks]);

  useEffect(() => {
    if (!hasRunning || !taskIdsKey) return;
    const ids = taskIdsKey.split(",").map(Number);
    let cancelled = false;
    let inFlight = false;

    const timer = window.setInterval(async () => {
      if (inFlight || cancelled) return;
      inFlight = true;
      try {
        const res = await ocrApi.getBatch(ids);
        if (!cancelled) setTasks(res.tasks);
      } catch {
        // 静默等待下次轮询
      } finally {
        inFlight = false;
      }
    }, 800);

    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [hasRunning, taskIdsKey]);

  const handleRetry = async (taskId: number) => {
    const updated = await ocrApi.retry(taskId);
    setTasks((prev) => prev.map((t) => (t.id === taskId ? updated : t)));
    message.info("已重新加入异步识别队列");
  };

  // 将仍包含多道题的大框任务按题拆分为多道独立单题任务
  const handleSplitActiveTask = async (taskId: number) => {
    setSplitting(true);
    try {
      const res = await ocrApi.splitTask(taskId);
      const nextTasks = tasks.flatMap((t) => (t.id === taskId ? res.tasks : [t]));
      setTasks(nextTasks);
      if (res.tasks.length > 0) {
        setActiveTaskId(res.tasks[0].id);
      }
      setSearchParams({
        taskIds: nextTasks.map((t) => t.id).join(","),
        subject: resolvedSubject,
      });
      message.success(`已拆分为 ${res.tasks.length} 道独立单题，正在分别裁剪原图并识别`);
    } finally {
      setSplitting(false);
    }
  };

  // 一键将全部已完成且未入库的单题批量归集至错题本（保留各自独立原题截图）
  const unsavedReadyTasks = tasks.filter((t) => t.status === "SUCCESS" && !savedTaskIds[t.id]);

  const handleBatchSaveAll = async () => {
    if (unsavedReadyTasks.length === 0) return;
    setBatchSaving(true);
    let createdCount = 0;
    const newlySaved: Record<number, number> = {};
    try {
      for (let i = 0; i < unsavedReadyTasks.length; i++) {
        const t = unsavedReadyTasks[i];
        const fallbackLabel = t.crop_box_json?.label || `扫描错题 #${t.id}`;
        const rawStem = (t.raw_ocr_json?.text || "").trim() || `${fallbackLabel}（详见原题截图）`;
        const res = await questionApi.create({
          task_id: t.id,
          subject: resolvedSubject,
          question_type: "calculation",
          stem_text: rawStem,
          answer_text: "",
          error_reason: "concept_unclear",
          note_text: "",
          mastery_level: 1,
          tag_ids: [],
          ignore_duplicate: true,
        });
        if (res.question) {
          newlySaved[t.id] = res.question.id;
          createdCount += 1;
        }
      }
      setSavedTaskIds((prev) => ({ ...prev, ...newlySaved }));
      message.success(`已将 ${createdCount} 道独立错题连同高清原题截图归集进错题本！`);
    } finally {
      setBatchSaving(false);
    }
  };

  const activeTask = tasks.find((t) => t.id === activeTaskId) || tasks[0] || null;
  const activeIndex = activeTask ? tasks.findIndex((t) => t.id === activeTask.id) : 0;
  const doneCount = tasks.filter((t) => t.status === "SUCCESS" || t.status === "FAILED").length;
  const progressPercent = tasks.length > 0 ? Math.round((doneCount / tasks.length) * 100) : 0;

  if (loadingInitial) {
    return (
      <div className="py-24 text-center space-y-3">
        <Spin size="large" />
        <div className="text-sm text-slate-500">正在加载逐题切图与 OCR 任务...</div>
      </div>
    );
  }

  if (tasks.length === 0) {
    return (
      <Card className="shadow-sm border-slate-200 py-12">
        <Empty description="当前暂无待校对的切题任务">
          <Button type="primary" onClick={() => navigate("/upload")}>
            前往上传试卷并自动切题
          </Button>
        </Empty>
      </Card>
    );
  }

  return (
    <div className="space-y-5">
      {/* 顶部独立单题队列切换条 */}
      <Card className="shadow-sm border-slate-200" styles={{ body: { padding: "14px 20px" } }}>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <Space wrap>
            <Button icon={<ArrowLeftOutlined />} onClick={() => navigate("/upload")}>
              返回切题
            </Button>
            <span className="font-semibold text-slate-800">逐题校对队列（共 {tasks.length} 题）</span>
            <Progress
              percent={progressPercent}
              size="small"
              className="w-32 m-0"
              status={hasRunning ? "active" : "normal"}
            />
          </Space>

          <Space wrap>
            {activeTask && activeTask.status === "SUCCESS" && (
              <Tooltip title="若当前截图仍包含多道未分开的题，点此按题号自动拆成多道独立单题">
                <Button
                  size="small"
                  icon={<ScissorOutlined />}
                  loading={splitting}
                  onClick={() => handleSplitActiveTask(activeTask.id)}
                >
                  拆分当前多题图
                </Button>
              </Tooltip>
            )}
            {unsavedReadyTasks.length >= 2 && (
              <Button
                type="primary"
                size="small"
                icon={<CloudUploadOutlined />}
                loading={batchSaving}
                onClick={handleBatchSaveAll}
              >
                一键将剩余 {unsavedReadyTasks.length} 题全部入库
              </Button>
            )}
            {Object.keys(savedTaskIds).length > 0 && (
              <Button size="small" type="link" onClick={() => navigate("/wrongbook")}>
                去错题本查看已入库 ({Object.keys(savedTaskIds).length}) →
              </Button>
            )}
          </Space>
        </div>

        {/* 单题芯片栏 */}
        <div className="mt-3 pt-3 border-t border-slate-100 flex flex-wrap items-center gap-2">
          {tasks.map((t, idx) => {
            const meta = STATUS_META[t.status] || STATUS_META.PENDING;
            const isSaved = Boolean(savedTaskIds[t.id]);
            const label = getTaskLabel(t, idx);
            return (
              <Button
                key={t.id}
                size="small"
                type={activeTask?.id === t.id ? "primary" : "default"}
                onClick={() => setActiveTaskId(t.id)}
              >
                <span>{label}</span>
                <Tag
                  color={isSaved ? "green" : meta.color}
                  icon={
                    t.status === "PROCESSING" ? (
                      <SyncOutlined spin />
                    ) : isSaved ? (
                      <CheckCircleOutlined />
                    ) : undefined
                  }
                  className="ml-1.5 mr-0 text-[11px]"
                >
                  {isSaved ? "已入库" : meta.label}
                </Tag>
              </Button>
            );
          })}
        </div>
      </Card>

      {/* 当前独立单题校对台 */}
      {activeTask && activeTask.status === "SUCCESS" ? (
        <ReviewProofreadPane
          task={activeTask}
          taskLabel={getTaskLabel(activeTask, activeIndex)}
          defaultSubject={resolvedSubject}
          onSaved={(saved) => {
            setSavedTaskIds((prev) => ({ ...prev, [activeTask.id]: saved.id }));
            const nextUnsaved = tasks.find(
              (t) => t.id !== activeTask.id && t.status === "SUCCESS" && !savedTaskIds[t.id]
            );
            if (nextUnsaved) {
              setActiveTaskId(nextUnsaved.id);
            }
          }}
        />
      ) : activeTask && activeTask.status === "FAILED" ? (
        <Alert
          type="error"
          showIcon
          message={`任务 #${activeTask.id} 识别失败`}
          description={activeTask.error_message || "未知识别异常"}
          action={
            <Button size="small" icon={<ReloadOutlined />} onClick={() => handleRetry(activeTask.id)}>
              重新识别
            </Button>
          }
        />
      ) : (
        <Card className="shadow-sm border-slate-200 py-16 text-center">
          <Spin size="large" />
          <div className="mt-4 text-slate-600 font-medium">
            RapidOCR 轻量引擎正在后台裁剪独立单题原图并执行识别，请稍候...
          </div>
          <div className="text-xs text-slate-400 mt-1">异步队列不阻塞主站，页面会自动轮询刷新</div>
        </Card>
      )}
    </div>
  );
};
