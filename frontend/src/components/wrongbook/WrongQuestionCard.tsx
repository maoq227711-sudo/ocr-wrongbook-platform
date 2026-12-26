/** 单道错题图文展示卡片：支持原图卡片/图文对照/精排文字三视图、自测遮挡、组卷篮与快捷操作 */

import React from "react";
import { Button, Card, Collapse, Image, Popconfirm, Rate, Space, Tag } from "antd";
import {
  BranchesOutlined,
  BulbOutlined,
  CheckOutlined,
  DeleteOutlined,
  EditOutlined,
  EyeInvisibleOutlined,
  EyeOutlined,
  FileImageOutlined,
  ShoppingCartOutlined,
} from "@ant-design/icons";
import { MarkdownKatex } from "../MarkdownKatex";
import { StructuredStem } from "../StructuredStem";
import {
  ERROR_REASON_LABELS,
  QUESTION_TYPE_LABELS,
  type WrongQuestion,
} from "../../types";
import type { DisplayMode } from "./WrongBookFilterBar";

export interface WrongQuestionCardProps {
  question: WrongQuestion;
  rowNo: number;
  displayMode: DisplayMode;
  inBasket: boolean;
  hideAnswers: boolean;
  revealed: boolean;
  onToggleBasket: (q: WrongQuestion) => void;
  onOpenAi: (q: WrongQuestion) => void;
  onOpenSimilar: (q: WrongQuestion) => void;
  onOpenEdit: (q: WrongQuestion) => void;
  onDelete: (id: number) => void;
  onToggleAnswer: (id: number) => void;
}

export const WrongQuestionCard: React.FC<WrongQuestionCardProps> = ({
  question: q,
  rowNo,
  displayMode,
  inBasket,
  hideAnswers,
  revealed,
  onToggleBasket,
  onOpenAi,
  onOpenSimilar,
  onOpenEdit,
  onDelete,
  onToggleAnswer,
}) => {
  const hasImage = Boolean(q.source_img_url);
  const showAnswerBlock = !hideAnswers || revealed;

  return (
    <Card
      className="shadow-sm border-slate-200 hover:border-blue-300 transition-colors overflow-hidden"
      styles={{ body: { padding: "18px 22px" } }}
    >
      <div className="flex flex-wrap items-center justify-between gap-2 pb-3 mb-4 border-b border-slate-100">
        <Space wrap size={6}>
          <span className="inline-flex items-center justify-center px-2.5 py-0.5 rounded-full bg-slate-900 text-white text-xs font-semibold">
            #{rowNo}
          </span>
          <Tag color="blue" className="m-0">
            {q.subject}
          </Tag>
          <Tag className="m-0">{QUESTION_TYPE_LABELS[q.question_type] || q.question_type}</Tag>
          <Tag color="orange" className="m-0">
            {ERROR_REASON_LABELS[q.error_reason] || q.error_reason}
          </Tag>
          <Tag color="volcano" className="m-0">
            错 {q.wrong_count} 次
          </Tag>
          {hasImage && (
            <Tag color="cyan" icon={<FileImageOutlined />} className="m-0">
              原题裁剪图
            </Tag>
          )}
          {q.tags.map((t) => (
            <Tag key={t.id} color="geekblue" className="m-0">
              # {t.name}
            </Tag>
          ))}
        </Space>

        <Space wrap>
          <Rate disabled value={q.mastery_level} className="text-sm" />
          <Button
            size="small"
            type={inBasket ? "default" : "primary"}
            ghost={!inBasket}
            icon={inBasket ? <CheckOutlined /> : <ShoppingCartOutlined />}
            onClick={() => onToggleBasket(q)}
          >
            {inBasket ? "移出组卷篮" : "加入组卷篮"}
          </Button>
          <Button size="small" type="primary" ghost icon={<BulbOutlined />} onClick={() => onOpenAi(q)}>
            AI 辅助
          </Button>
          <Button size="small" icon={<BranchesOutlined />} onClick={() => onOpenSimilar(q)}>
            同类题串联
          </Button>
          <Button size="small" icon={<EditOutlined />} onClick={() => onOpenEdit(q)}>
            写解析 / 笔记
          </Button>
          <Popconfirm title="确认永久删除该错题？" onConfirm={() => onDelete(q.id)}>
            <Button size="small" danger icon={<DeleteOutlined />} />
          </Popconfirm>
        </Space>
      </div>

      {hasImage && displayMode === "image" ? (
        <div className="space-y-4">
          <div className="rounded-xl border border-slate-200 bg-white p-3 flex flex-col items-center shadow-inner">
            <Image
              src={q.source_img_url!}
              alt="单题高清原图"
              className="max-h-[420px] w-auto max-w-full object-contain rounded"
              style={{ maxHeight: 420, objectFit: "contain" }}
            />
            <div className="mt-1.5 text-[11px] text-slate-400">
              原卷按题裁剪图 · 点击图片可高清放大查看
            </div>
          </div>

          <Collapse
            size="small"
            ghost
            items={[
              {
                key: "ocr_ref",
                label: (
                  <span className="text-xs text-slate-500">
                    查看 / 核对 OCR 识别文本（后台用于全文搜索与相似题查重）
                  </span>
                ),
                children: (
                  <div className="rounded-lg bg-slate-50 border border-slate-200 p-3 text-xs text-slate-600">
                    <StructuredStem stem={q.stem_text} />
                  </div>
                ),
              },
            ]}
          />
        </div>
      ) : hasImage && displayMode === "split" ? (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
          <div className="lg:col-span-7 rounded-xl border border-slate-200 bg-white p-3 flex flex-col items-center">
            <Image src={q.source_img_url!} alt="单题裁剪原图" style={{ maxHeight: 360, objectFit: "contain" }} />
          </div>
          <div className="lg:col-span-5 rounded-xl border border-slate-200 bg-slate-50/70 p-4">
            <div className="text-xs font-semibold text-slate-400 mb-2">OCR 识别文本</div>
            <StructuredStem stem={q.stem_text} />
          </div>
        </div>
      ) : (
        <div className="rounded-xl border border-slate-200/80 bg-slate-50/50 p-4">
          <StructuredStem stem={q.stem_text} />
        </div>
      )}

      <div className="mt-4 pt-3 border-t border-dashed border-slate-200">
        {hideAnswers && !showAnswerBlock ? (
          <div className="flex items-center justify-between rounded-lg bg-slate-50 px-4 py-2.5 border border-slate-200">
            <span className="text-xs text-slate-500">已开启自测遮挡模式，先自己思考作答再展开核对</span>
            <Button size="small" type="link" icon={<EyeOutlined />} onClick={() => onToggleAnswer(q.id)}>
              展开参考解析与错因笔记
            </Button>
          </div>
        ) : (
          <div className="space-y-2.5">
            {hideAnswers && (
              <div className="flex justify-end">
                <Button
                  size="small"
                  type="text"
                  icon={<EyeInvisibleOutlined />}
                  onClick={() => onToggleAnswer(q.id)}
                >
                  收起解析
                </Button>
              </div>
            )}
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              <div className="rounded-xl bg-emerald-50/75 border border-emerald-200/80 px-4 py-3 text-sm">
                <div className="flex items-center justify-between mb-1.5">
                  <span className="text-xs font-semibold text-emerald-800">参考解析</span>
                  {!q.answer_text && (
                    <Button size="small" type="link" className="p-0 h-auto text-xs" onClick={() => onOpenEdit(q)}>
                      + 补充解析
                    </Button>
                  )}
                </div>
                {q.answer_text ? (
                  <MarkdownKatex content={q.answer_text} className="text-emerald-950 text-sm" />
                ) : (
                  <div className="text-xs text-emerald-700/60">
                    暂未填写参考解析，点击右上角「写解析 / 笔记」随时补充
                  </div>
                )}
              </div>

              <div className="rounded-xl bg-amber-50/75 border border-amber-200/80 px-4 py-3 text-sm">
                <div className="flex items-center justify-between mb-1.5">
                  <span className="text-xs font-semibold text-amber-800">错因反思笔记</span>
                  {!q.note_text && (
                    <Button size="small" type="link" className="p-0 h-auto text-xs" onClick={() => onOpenEdit(q)}>
                      + 记录心得
                    </Button>
                  )}
                </div>
                {q.note_text ? (
                  <MarkdownKatex content={q.note_text} className="text-amber-950 text-sm" />
                ) : (
                  <div className="text-xs text-amber-700/60">
                    暂未记录错因笔记，可记录易错坑点与解题思路
                  </div>
                )}
              </div>
            </div>
          </div>
        )}
      </div>
    </Card>
  );
};
