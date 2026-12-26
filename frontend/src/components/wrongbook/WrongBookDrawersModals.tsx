/** 错题本配套交互浮层：编辑错题与原图补传抽屉、同类题串联弹窗、手工录题弹窗 */

import React from "react";
import { Button, Collapse, Drawer, Empty, Image, Input, Modal, Rate, Select, Space, Spin, Tag, TreeSelect, Upload } from "antd";
import { BranchesOutlined, UploadOutlined } from "@ant-design/icons";
import { MarkdownKatex } from "../MarkdownKatex";
import { StructuredStem } from "../StructuredStem";
import {
  ERROR_REASON_LABELS,
  QUESTION_TYPE_LABELS,
  SUBJECT_OPTIONS,
  type ErrorReason,
  type QuestionType,
  type SimilarQuestion,
  type TagTreeNode,
  type WrongQuestion,
} from "../../types";
import { toTreeData } from "./WrongBookFilterBar";

export interface EditQuestionDrawerProps {
  editing: WrongQuestion | null;
  editTagTree: TagTreeNode[];
  editSaving: boolean;
  editUploadingImg: boolean;
  editStem: string;
  editAnswer: string;
  editNote: string;
  editReason: ErrorReason;
  editMastery: number;
  editTagIds: number[];
  onClose: () => void;
  onSave: () => void;
  onUploadImage: (file: File) => void;
  onStemChange: (v: string) => void;
  onAnswerChange: (v: string) => void;
  onNoteChange: (v: string) => void;
  onReasonChange: (v: ErrorReason) => void;
  onMasteryChange: (v: number) => void;
  onTagIdsChange: (vals: number[]) => void;
}

export const EditQuestionDrawer: React.FC<EditQuestionDrawerProps> = ({
  editing,
  editTagTree,
  editSaving,
  editUploadingImg,
  editStem,
  editAnswer,
  editNote,
  editReason,
  editMastery,
  editTagIds,
  onClose,
  onSave,
  onUploadImage,
  onStemChange,
  onAnswerChange,
  onNoteChange,
  onReasonChange,
  onMasteryChange,
  onTagIdsChange,
}) => (
  <Drawer
    title={`编辑错题 #${editing?.id ?? ""} · 参考解析与错因笔记`}
    width={680}
    open={Boolean(editing)}
    onClose={onClose}
    extra={
      <Button type="primary" loading={editSaving} onClick={onSave}>
        保存修改
      </Button>
    }
  >
    <div className="space-y-4">
      <div className="rounded-xl border border-slate-200 bg-slate-50 p-3">
        <div className="flex items-center justify-between gap-2 mb-2">
          <div className="text-xs text-slate-600 font-medium">
            原题裁剪截图（支持随时补传或更换，AI Agent 检索与复习实时同步展示）
          </div>
          <Upload
            accept=".jpg,.jpeg,.png,.webp,.bmp"
            showUploadList={false}
            beforeUpload={(file) => {
              onUploadImage(file);
              return false;
            }}
          >
            <Button size="small" icon={<UploadOutlined />} loading={editUploadingImg}>
              {editing?.source_img_url ? "更换原题图片" : "上传原题图片"}
            </Button>
          </Upload>
        </div>
        {editing?.source_img_url ? (
          <div className="text-center">
            <Image src={editing.source_img_url} alt="原题截图" style={{ maxHeight: 240, objectFit: "contain" }} />
          </div>
        ) : (
          <div className="text-xs text-slate-400 text-center py-4 border border-dashed border-slate-200 rounded-lg bg-white">
            当前错题尚未绑定原题图片，点击右上角即可上传单题原图
          </div>
        )}
      </div>

      <div className="grid grid-cols-2 gap-3">
        <div>
          <div className="text-xs text-slate-500 mb-1">错因归类</div>
          <Select
            className="w-full"
            value={editReason}
            onChange={(v) => onReasonChange(v as ErrorReason)}
            options={Object.entries(ERROR_REASON_LABELS).map(([k, v]) => ({ label: v, value: k }))}
          />
        </div>
        <div>
          <div className="text-xs text-slate-500 mb-1">掌握星级</div>
          <Rate allowClear={false} value={editMastery} onChange={onMasteryChange} />
        </div>
      </div>

      <div>
        <div className="text-xs text-slate-500 mb-1">知识点标签（仅限 {editing?.subject}）</div>
        <TreeSelect
          className="w-full"
          treeData={toTreeData(editTagTree)}
          value={editTagIds}
          onChange={(vals) => onTagIdsChange(vals as number[])}
          treeCheckable
          showCheckedStrategy={TreeSelect.SHOW_ALL}
          allowClear
        />
      </div>

      <div className="rounded-xl border border-emerald-200 bg-emerald-50/40 p-3">
        <div className="text-xs font-semibold text-emerald-800 mb-1">参考答案与解析（支持 $LaTeX$ 公式）</div>
        <Input.TextArea
          rows={4}
          value={editAnswer}
          onChange={(e) => onAnswerChange(e.target.value)}
          placeholder="输入标准答案与推导过程"
        />
      </div>

      <div className="rounded-xl border border-amber-200 bg-amber-50/40 p-3">
        <div className="text-xs font-semibold text-amber-800 mb-1">个人错因反思笔记</div>
        <Input.TextArea
          rows={3}
          value={editNote}
          onChange={(e) => onNoteChange(e.target.value)}
          placeholder="记录审题失误、计算坑点或考前提醒"
        />
      </div>

      <Collapse
        size="small"
        items={[
          {
            key: "stem_edit",
            label: <span className="text-xs text-slate-600">编辑 OCR 检索文本 / 题干文字</span>,
            children: (
              <div className="space-y-2">
                <Input.TextArea rows={4} value={editStem} onChange={(e) => onStemChange(e.target.value)} />
                <div className="p-2.5 rounded border border-slate-200 bg-slate-50 text-xs">
                  <MarkdownKatex content={editStem} />
                </div>
              </div>
            ),
          },
        ]}
      />
    </div>
  </Drawer>
);

export interface SimilarQuestionsModalProps {
  source: WrongQuestion | null;
  loading: boolean;
  items: SimilarQuestion[];
  onClose: () => void;
}

export const SimilarQuestionsModal: React.FC<SimilarQuestionsModalProps> = ({
  source,
  loading,
  items,
  onClose,
}) => (
  <Modal
    open={Boolean(source)}
    onCancel={onClose}
    footer={null}
    width={680}
    title={
      <Space>
        <BranchesOutlined className="text-blue-600" />
        <span>同类错题串联推荐（举一反三 · TF-IDF 语义检索）</span>
      </Space>
    }
  >
    {loading ? (
      <div className="py-12 text-center">
        <Spin />
      </div>
    ) : items.length === 0 ? (
      <Empty description="当前同科目错题库中暂未发现高度相似的其他错题" />
    ) : (
      <div className="space-y-3 pt-1">
        <div className="text-xs text-slate-500">
          从本人【{source?.subject}】历史错题库中检索出最相近的 {items.length} 道关联错题，便于对比复习：
        </div>
        {items.map((item) => (
          <div key={item.id} className="rounded-xl border border-slate-200 bg-slate-50/70 p-3.5 space-y-2">
            <div className="flex items-center justify-between gap-2">
              <Space size={6}>
                <Tag color="blue" className="m-0">
                  错题 #{item.id}
                </Tag>
                <Tag color="volcano" className="m-0">
                  历史错 {item.wrong_count} 次
                </Tag>
                <Tag color="purple" className="m-0">
                  相似度 {(item.similarity * 100).toFixed(1)}%
                </Tag>
              </Space>
              <Rate disabled value={item.mastery_level} className="text-xs" />
            </div>
            {item.source_img_url && (
              <div className="rounded-lg border border-slate-200 bg-white p-2 text-center">
                <Image
                  src={item.source_img_url}
                  alt={`相似错题 #${item.id} 原图`}
                  style={{ maxHeight: 200, objectFit: "contain" }}
                />
              </div>
            )}
            <div className="text-xs text-slate-700 bg-white rounded-lg border border-slate-100 p-2.5">
              <StructuredStem stem={item.stem_text} />
            </div>
          </div>
        ))}
      </div>
    )}
  </Modal>
);

export interface ManualCreateModalProps {
  open: boolean;
  saving: boolean;
  subject: string;
  questionType: QuestionType;
  reason: ErrorReason;
  stem: string;
  answer: string;
  note: string;
  imageFile: File | null;
  onCancel: () => void;
  onOk: () => void;
  onSubjectChange: (v: string) => void;
  onTypeChange: (v: QuestionType) => void;
  onReasonChange: (v: ErrorReason) => void;
  onStemChange: (v: string) => void;
  onAnswerChange: (v: string) => void;
  onNoteChange: (v: string) => void;
  onImageFileChange: (f: File | null) => void;
}

export const ManualCreateModal: React.FC<ManualCreateModalProps> = ({
  open,
  saving,
  subject,
  questionType,
  reason,
  stem,
  answer,
  note,
  imageFile,
  onCancel,
  onOk,
  onSubjectChange,
  onTypeChange,
  onReasonChange,
  onStemChange,
  onAnswerChange,
  onNoteChange,
  onImageFileChange,
}) => (
  <Modal
    title="手工录入新错题（支持 LaTeX 数学公式）"
    open={open}
    onCancel={onCancel}
    onOk={onOk}
    confirmLoading={saving}
    width={640}
  >
    <div className="space-y-3 pt-2">
      <div className="grid grid-cols-3 gap-3">
        <Select
          value={subject}
          onChange={onSubjectChange}
          options={SUBJECT_OPTIONS.map((s) => ({ label: s, value: s }))}
        />
        <Select
          value={questionType}
          onChange={(v) => onTypeChange(v as QuestionType)}
          options={Object.entries(QUESTION_TYPE_LABELS).map(([k, v]) => ({ label: v, value: k }))}
        />
        <Select
          value={reason}
          onChange={(v) => onReasonChange(v as ErrorReason)}
          options={Object.entries(ERROR_REASON_LABELS).map(([k, v]) => ({ label: v, value: k }))}
        />
      </div>
      <Input.TextArea
        rows={4}
        value={stem}
        onChange={(e) => onStemChange(e.target.value)}
        placeholder="输入题干内容，公式示例：$\\lim_{x \\to 0} \\frac{\\sin x}{x}$"
      />
      <Input.TextArea
        rows={3}
        value={answer}
        onChange={(e) => onAnswerChange(e.target.value)}
        placeholder="输入参考答案与解析"
      />
      <Input.TextArea
        rows={2}
        value={note}
        onChange={(e) => onNoteChange(e.target.value)}
        placeholder="记录错因反思笔记"
      />
      <div className="rounded-lg border border-dashed border-slate-200 bg-slate-50/80 p-3 flex flex-wrap items-center justify-between gap-2">
        <div className="text-xs text-slate-600">
          {imageFile
            ? `已选择原题图片：${imageFile.name}`
            : "可选：附带一张错题原图（录入后在错题本与 AI Agent 工作台均直接展示原图）"}
        </div>
        <Space size={6}>
          {imageFile && (
            <Button size="small" type="text" danger onClick={() => onImageFileChange(null)}>
              清除
            </Button>
          )}
          <Upload
            accept=".jpg,.jpeg,.png,.webp,.bmp"
            showUploadList={false}
            beforeUpload={(file) => {
              onImageFileChange(file);
              return false;
            }}
          >
            <Button size="small" icon={<UploadOutlined />}>
              选择原题图片
            </Button>
          </Upload>
        </Space>
      </div>
    </div>
  </Modal>
);
