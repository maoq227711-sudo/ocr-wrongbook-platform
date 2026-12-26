/** 左右分栏单题图文校对台：以裁剪单题高清原图为主视觉，重点预留参考解析与错因笔记区，OCR 文本可折叠校对 */

import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Card,
  Collapse,
  Divider,
  Input,
  Modal,
  Rate,
  Segmented,
  Select,
  Space,
  Switch,
  Tag,
  TreeSelect,
  message,
} from "antd";
import {
  BulbOutlined,
  CheckCircleOutlined,
  ExclamationCircleOutlined,
  MergeCellsOutlined,
  SearchOutlined,
  ZoomInOutlined,
  ZoomOutOutlined,
} from "@ant-design/icons";
import { questionApi, tagApi } from "../api/endpoints";
import type {
  ErrorReason,
  OcrTask,
  QuestionType,
  SimilarQuestion,
  TagTreeNode,
  WrongQuestion,
} from "../types";
import { ERROR_REASON_LABELS, QUESTION_TYPE_LABELS, SUBJECT_OPTIONS } from "../types";
import { AiAssistantModal } from "./AiAssistantModal";
import { MarkdownKatex } from "./MarkdownKatex";

interface ReviewProofreadPaneProps {
  task: OcrTask;
  taskLabel?: string;
  defaultSubject: string;
  onSaved: (saved: WrongQuestion, mode: "created" | "merged") => void;
}

function toTreeSelectData(
  nodes: TagTreeNode[]
): Array<{ title: string; value: number; children?: ReturnType<typeof toTreeSelectData> }> {
  return nodes.map((n) => ({
    title: n.name,
    value: n.id,
    children: n.children?.length ? toTreeSelectData(n.children) : undefined,
  }));
}

export const ReviewProofreadPane: React.FC<ReviewProofreadPaneProps> = ({
  task,
  taskLabel,
  defaultSubject,
  onSaved,
}) => {
  const [viewMode, setViewMode] = useState<"cropped" | "preprocessed">("cropped");
  const [zoom, setZoom] = useState<number>(100);
  const [showOverlay, setShowOverlay] = useState<boolean>(false);

  const [subject, setSubject] = useState<string>(defaultSubject || "高等数学");
  const [questionType, setQuestionType] = useState<QuestionType>("calculation");
  const [stemText, setStemText] = useState<string>("");
  const [answerText, setAnswerText] = useState<string>("");
  const [errorReason, setErrorReason] = useState<ErrorReason>("concept_unclear");
  const [noteText, setNoteText] = useState<string>("");
  const [masteryLevel, setMasteryLevel] = useState<number>(1);
  const [tagIds, setTagIds] = useState<number[]>([]);

  const [tagTree, setTagTree] = useState<TagTreeNode[]>([]);
  const [aiModalOpen, setAiModalOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [dupModalOpen, setDupModalOpen] = useState(false);
  const [similarList, setSimilarList] = useState<SimilarQuestion[]>([]);

  // 切换独立单题任务时完整重置表单，防止上一题内容残留
  useEffect(() => {
    const detected = (task.raw_ocr_json?.text || "").trim();
    setStemText(detected);
    // 根据是否含 A. B. 选项自动预判题型
    setQuestionType(/[A-D][\.、．]/.test(detected) ? "single_choice" : "calculation");
    setErrorReason("concept_unclear");
    setMasteryLevel(1);
    setTagIds([]);
    setAnswerText("");
    setNoteText("");
    setSimilarList([]);
  }, [task.id, task.raw_ocr_json?.text]);

  useEffect(() => {
    if (defaultSubject) setSubject(defaultSubject);
  }, [defaultSubject]);

  useEffect(() => {
    tagApi
      .listTree(subject)
      .then((res) => setTagTree(res))
      .catch(() => setTagTree([]));
  }, [subject]);

  const lines = task.raw_ocr_json?.lines || [];
  const lowConfLines = lines.filter((l) => l.low_confidence);
  const imgSize = task.raw_ocr_json?.image_size;
  const activeImgUrl =
    viewMode === "preprocessed" && task.preprocessed_img_url
      ? task.preprocessed_img_url
      : task.cropped_img_url || "";

  const handleApplyAiResult = (
    res: import("../types").AiSuggestResult,
    action: "answer" | "note" | "all"
  ) => {
    if (action === "answer" || action === "all") {
      setAnswerText(res.answer_suggestion);
    }
    if (action === "note" || action === "all") {
      setNoteText((prev) => (prev.trim() ? `${prev}\n${res.error_diagnosis}` : res.error_diagnosis));
    }
    if (action === "all" && res.recommended_tag_ids.length > 0) {
      setTagIds((prev) => Array.from(new Set([...prev, ...res.recommended_tag_ids])));
    }
  };

  const handleCheckDuplicate = async () => {
    if (!stemText.trim()) return;
    const res = await questionApi.checkDuplicate(subject, stemText);
    setSimilarList(res.similar_questions);
    if (res.has_duplicate) {
      setDupModalOpen(true);
    } else {
      message.success("查重通过，未发现重复错题");
    }
  };

  const handleSave = async (ignoreDuplicate = false) => {
    const finalStem = stemText.trim() || `${taskLabel || "单题截图"}（详见裁剪原图）`;
    setSaving(true);
    try {
      const res = await questionApi.create({
        task_id: task.id,
        subject,
        question_type: questionType,
        stem_text: finalStem,
        answer_text: answerText,
        error_reason: errorReason,
        note_text: noteText,
        mastery_level: masteryLevel,
        tag_ids: tagIds,
        ignore_duplicate: ignoreDuplicate,
      });

      if (!res.created && res.duplicate_warning) {
        setSimilarList(res.similar_questions);
        setDupModalOpen(true);
        return;
      }

      if (res.question) {
        setDupModalOpen(false);
        message.success("该题已连同高清原图归集进错题本");
        onSaved(res.question, "created");
      }
    } finally {
      setSaving(false);
    }
  };

  const handleMergeExisting = async (existingId: number) => {
    setSaving(true);
    try {
      const updated = await questionApi.incrementWrong(existingId, {
        error_reason: errorReason,
        note_text: noteText || "OCR 校对台查重命中合并",
      });
      setDupModalOpen(false);
      message.success(`已合并至历史错题 #${existingId}，错误频次累加为 ${updated.wrong_count} 次`);
      onSaved(updated, "merged");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
      {/* 左侧主视觉：裁剪后的单题高清原图 + OpenCV 预处理对比图 */}
      <Card
        className="lg:col-span-6 shadow-sm border-slate-200"
        title={
          <div className="flex flex-wrap items-center justify-between gap-2">
            <Space>
              <Tag color="blue" className="m-0 font-semibold">
                {taskLabel || `任务 #${task.id}`}
              </Tag>
              <span className="font-semibold text-slate-800">独立单题裁剪原图</span>
            </Space>
            <Segmented
              size="small"
              value={viewMode}
              onChange={(v) => setViewMode(v as "cropped" | "preprocessed")}
              options={[
                { label: "高清裁剪原图", value: "cropped" },
                { label: "去阴影/去红批后", value: "preprocessed" },
              ]}
            />
          </div>
        }
        extra={
          <Space size="small">
            <Button size="small" icon={<ZoomOutOutlined />} onClick={() => setZoom((z) => Math.max(60, z - 20))} />
            <span className="text-xs font-mono text-slate-500 w-10 text-center">{zoom}%</span>
            <Button size="small" icon={<ZoomInOutlined />} onClick={() => setZoom((z) => Math.min(200, z + 20))} />
          </Space>
        }
      >
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-600">
          <Space>
            <span>叠加 OCR 识别框</span>
            <Switch
              size="small"
              checked={showOverlay}
              onChange={(checked) => {
                setShowOverlay(checked);
                if (checked && viewMode === "cropped") {
                  setViewMode("preprocessed");
                }
              }}
            />
          </Space>
          <Space size={4}>
            <Tag color="blue" className="m-0 font-mono">
              预处理 {task.preprocess_ms ?? 0}ms
            </Tag>
            <Tag color="geekblue" className="m-0 font-mono">
              OCR {task.ocr_ms ?? 0}ms
            </Tag>
            <Tag color={(task.avg_confidence ?? 0) >= 0.85 ? "green" : "orange"} className="m-0 font-mono">
              置信度 {((task.avg_confidence ?? 0) * 100).toFixed(1)}%
            </Tag>
          </Space>
        </div>

        <div className="overflow-auto max-h-[520px] rounded-xl border border-slate-200 bg-slate-100/80 p-3 flex justify-center">
          {activeImgUrl ? (
            <div className="relative inline-block" style={{ width: `${zoom}%`, minWidth: "260px" }}>
              <img
                src={activeImgUrl}
                alt="单题裁剪图"
                className="w-full h-auto block rounded-lg shadow-sm bg-white border border-slate-200"
              />
              {showOverlay && viewMode === "preprocessed" && imgSize && lines.length > 0 && (
                <svg
                  className="absolute inset-0 w-full h-full pointer-events-none"
                  viewBox={`0 0 ${imgSize.width} ${imgSize.height}`}
                  preserveAspectRatio="none"
                >
                  {lines.map((line, idx) => {
                    const pts = line.box.map((p) => `${p[0]},${p[1]}`).join(" ");
                    return (
                      <polygon
                        key={idx}
                        points={pts}
                        fill={line.low_confidence ? "rgba(234, 179, 8, 0.24)" : "rgba(37, 99, 235, 0.08)"}
                        stroke={line.low_confidence ? "#ca8a04" : "#2563eb"}
                        strokeWidth={2}
                        strokeDasharray={line.low_confidence ? "6 4" : undefined}
                      />
                    );
                  })}
                </svg>
              )}
            </div>
          ) : (
            <div className="py-16 text-slate-400">暂无裁剪图像</div>
          )}
        </div>

        <div className="mt-3 text-xs text-slate-500">
          入库后，错题本和复习卡片将优先以左侧这张高清裁剪原图直接呈现，无需费力阅读纯文本。
        </div>
      </Card>

      {/* 右侧：分类打标、参考解析、错因笔记（重点突出）+ 可折叠 OCR 文本校对 */}
      <Card
        className="lg:col-span-6 shadow-sm border-slate-200"
        title={<span className="font-semibold text-slate-800">单题归集、参考解析与错因笔记</span>}
        extra={
          <Space>
            <Button size="small" icon={<SearchOutlined />} onClick={handleCheckDuplicate}>
              查重
            </Button>
            <Button size="small" type="primary" ghost icon={<BulbOutlined />} onClick={() => setAiModalOpen(true)}>
              AI 辅助解题
            </Button>
          </Space>
        }
      >
        {task.raw_ocr_json?.formula_notice && (
          <Alert type="info" showIcon className="mb-3" message={task.raw_ocr_json.formula_notice} />
        )}

        <div className="grid grid-cols-1 md:grid-cols-3 gap-3 mb-3">
          <div>
            <div className="text-xs text-slate-500 mb-1">所属学科</div>
            <Select
              className="w-full"
              value={subject}
              onChange={(nextSubject) => {
                setSubject(nextSubject);
                setTagIds([]);
              }}
              options={SUBJECT_OPTIONS.map((s) => ({ label: s, value: s }))}
            />
          </div>
          <div>
            <div className="text-xs text-slate-500 mb-1">题型分类</div>
            <Select
              className="w-full"
              value={questionType}
              onChange={(v) => setQuestionType(v as QuestionType)}
              options={Object.entries(QUESTION_TYPE_LABELS).map(([k, v]) => ({ label: v, value: k }))}
            />
          </div>
          <div>
            <div className="text-xs text-slate-500 mb-1">核心错因</div>
            <Select
              className="w-full"
              value={errorReason}
              onChange={(v) => setErrorReason(v as ErrorReason)}
              options={Object.entries(ERROR_REASON_LABELS).map(([k, v]) => ({ label: v, value: k }))}
            />
          </div>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-3 mb-4">
          <div>
            <div className="text-xs text-slate-500 mb-1">知识点标签（支持树形多选）</div>
            <TreeSelect
              className="w-full"
              treeData={toTreeSelectData(tagTree)}
              value={tagIds}
              onChange={(vals) => setTagIds(vals as number[])}
              treeCheckable
              showCheckedStrategy={TreeSelect.SHOW_ALL}
              placeholder="选择所属章节与知识点"
              allowClear
            />
          </div>
          <div>
            <div className="text-xs text-slate-500 mb-1">当前掌握程度（1~5星）</div>
            <div className="h-8 flex items-center">
              <Rate allowClear={false} value={masteryLevel} onChange={setMasteryLevel} />
            </div>
          </div>
        </div>

        {/* 重点预留：参考答案解析 & 个人错因反思笔记 */}
        <div className="space-y-3 mb-4">
          <div className="rounded-xl border border-emerald-200 bg-emerald-50/40 p-3">
            <div className="text-xs font-semibold text-emerald-800 mb-1.5">
              参考答案与解题步骤（支持 Markdown 与 $LaTeX$ 公式，可留空稍后在错题本补写）
            </div>
            <Input.TextArea
              rows={3}
              value={answerText}
              onChange={(e) => setAnswerText(e.target.value)}
              placeholder="输入标准答案、关键推导步骤或易错公式..."
            />
          </div>

          <div className="rounded-xl border border-amber-200 bg-amber-50/40 p-3">
            <div className="text-xs font-semibold text-amber-800 mb-1.5">个人错因反思笔记</div>
            <Input.TextArea
              rows={3}
              value={noteText}
              onChange={(e) => setNoteText(e.target.value)}
              placeholder="记录为什么做错、下次审题或计算时的避坑要点..."
            />
          </div>
        </div>

        {/* OCR 识别文本校对与置信度详情（默认折叠，避免复杂公式纯文本造成视觉疲劳） */}
        <Collapse
          size="small"
          className="mb-4 bg-slate-50"
          items={[
            {
              key: "ocr_text",
              label: (
                <div className="flex items-center justify-between w-full pr-2">
                  <span className="text-xs font-medium text-slate-700">
                    OCR 识别检索文本（仅用于全文搜索与查重，点击展开微调）
                  </span>
                  {lowConfLines.length > 0 ? (
                    <Tag color="warning" icon={<ExclamationCircleOutlined />} className="m-0 text-[11px]">
                      {lowConfLines.length} 行置信度偏低
                    </Tag>
                  ) : (
                    <Tag color="success" icon={<CheckCircleOutlined />} className="m-0 text-[11px]">
                      识别稳定
                    </Tag>
                  )}
                </div>
              ),
              children: (
                <div className="space-y-3">
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                    <div>
                      <div className="text-[11px] text-slate-500 mb-1">本单题 OCR 文本（可修改）</div>
                      <Input.TextArea
                        rows={5}
                        value={stemText}
                        onChange={(e) => setStemText(e.target.value)}
                        className="font-mono text-xs"
                      />
                    </div>
                    <div>
                      <div className="text-[11px] text-slate-500 mb-1">KaTeX 渲染预览</div>
                      <div className="h-[116px] overflow-y-auto rounded border border-slate-200 bg-white p-2.5 text-xs">
                        <MarkdownKatex content={stemText} />
                      </div>
                    </div>
                  </div>

                  {lines.length > 0 && (
                    <div className="max-h-32 overflow-y-auto space-y-1">
                      {lines.map((line, i) => (
                        <div
                          key={i}
                          className={`px-2 py-1 rounded text-xs flex items-start justify-between gap-2 ${
                            line.low_confidence
                              ? "low-conf-line text-amber-950"
                              : "bg-white text-slate-600 border border-slate-100"
                          }`}
                        >
                          <span className="break-all">{line.text}</span>
                          <span className="font-mono shrink-0 text-[11px] opacity-80">
                            {(line.confidence * 100).toFixed(0)}%
                          </span>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              ),
            },
          ]}
        />

        <Divider className="my-3" />
        <div className="flex justify-end">
          <Button
            type="primary"
            size="large"
            loading={saving}
            icon={<CheckCircleOutlined />}
            onClick={() => handleSave(false)}
          >
            保存本题至错题本（自动跳下一题）
          </Button>
        </div>
      </Card>

      {/* 双模式 AI 辅助解题弹窗（离线 113 类知识库 / 自填 API Key 看图解题） */}
      <AiAssistantModal
        open={aiModalOpen}
        onClose={() => setAiModalOpen(false)}
        subject={subject}
        stemText={stemText}
        taskId={task.id}
        hasImage={Boolean(task.cropped_img_url)}
        onApplyResult={handleApplyAiResult}
      />

      {/* TF-IDF 查重预警弹窗 */}
      <Modal
        title="检测到高度相似的历史错题（TF-IDF 查重预警）"
        open={dupModalOpen}
        onCancel={() => setDupModalOpen(false)}
        width={680}
        footer={[
          <Button key="cancel" onClick={() => setDupModalOpen(false)}>
            返回修改
          </Button>,
          <Button key="force" type="default" loading={saving} onClick={() => handleSave(true)}>
            仍作为全新错题入库
          </Button>,
        ]}
      >
        <Alert
          type="warning"
          showIcon
          className="mb-4"
          message="推荐合并累加历史错题频次，以触发系统重点高频提醒并避免题库冗余。"
        />
        <div className="space-y-3 max-h-80 overflow-y-auto">
          {similarList.map((sim) => (
            <div key={sim.id} className="rounded-lg border border-amber-200 bg-amber-50/50 p-3">
              <div className="flex items-center justify-between mb-2">
                <Space>
                  <Tag color="volcano">相似度 {(sim.similarity * 100).toFixed(1)}%</Tag>
                  <Tag color="blue">错题 #{sim.id}</Tag>
                  <span className="text-xs text-slate-500">历史已错 {sim.wrong_count} 次</span>
                </Space>
                <Button
                  type="primary"
                  size="small"
                  icon={<MergeCellsOutlined />}
                  loading={saving}
                  onClick={() => handleMergeExisting(sim.id)}
                >
                  合并并累加错次
                </Button>
              </div>
              <div className="text-sm text-slate-700">
                <MarkdownKatex content={sim.stem_text} />
              </div>
            </div>
          ))}
        </div>
      </Modal>
    </div>
  );
};
