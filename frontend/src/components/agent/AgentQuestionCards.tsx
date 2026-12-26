/** 单道多模态原题图文卡片：优先展示高清错题原图，支持组卷篮切换、同类题检索、考点诊断与就地硬删除 */

import React from "react";
import { Button, Collapse, Image, Popconfirm, Space, Tag } from "antd";
import {
  BranchesOutlined,
  BulbOutlined,
  CheckOutlined,
  DeleteOutlined,
  FileImageOutlined,
  LinkOutlined,
  ShoppingCartOutlined,
} from "@ant-design/icons";
import { MarkdownKatex } from "../MarkdownKatex";
import { StructuredStem } from "../StructuredStem";
import {
  ERROR_REASON_LABELS,
  QUESTION_TYPE_LABELS,
  type AgentQuestionCard,
} from "../../types";
import { RELATION_LABELS } from "./agentConfig";

export interface AgentQuestionCardViewProps {
  card: AgentQuestionCard;
  displayIndex: number;
  inBasket: boolean;
  onToggleBasket: (card: AgentQuestionCard) => void;
  onFindSimilar: (card: AgentQuestionCard) => void;
  onDiagnose: (card: AgentQuestionCard) => void;
  onOpenWrongBook: () => void;
  onDelete: (card: AgentQuestionCard) => void;
  disabled?: boolean;
  deleting?: boolean;
}

export const AgentQuestionCardView: React.FC<AgentQuestionCardViewProps> = ({
  card,
  displayIndex,
  inBasket,
  onToggleBasket,
  onFindSimilar,
  onDiagnose,
  onOpenWrongBook,
  onDelete,
  disabled,
  deleting,
}) => {
  const rel = RELATION_LABELS[card.relation] || { text: "关联错题", color: "default" };
  const scoreBadge =
    typeof card.similarity === "number"
      ? `相似度 ${(card.similarity * 100).toFixed(1)}%`
      : typeof card.score === "number"
      ? `相关度 ${(card.score * 100).toFixed(1)}%`
      : null;

  return (
    <div className="rounded-xl border border-slate-200 bg-white p-3.5 shadow-xs hover:border-blue-300 transition-colors space-y-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-slate-100">
        <Space wrap size={[6, 6]}>
          <span className="inline-flex items-center justify-center px-2.5 py-0.5 rounded-full bg-slate-900 text-white text-xs font-semibold">
            #{displayIndex}
          </span>
          <span className="text-[11px] text-slate-400">记录 ID:{card.question_id}</span>
          <Tag color="blue" className="m-0">
            {card.subject}
          </Tag>
          <Tag color={rel.color} className="m-0">
            {rel.text}
          </Tag>
          <Tag className="m-0">{QUESTION_TYPE_LABELS[card.question_type] || card.question_type}</Tag>
          <Tag color="volcano" className="m-0">
            错 {card.wrong_count} 次
          </Tag>
          {card.is_due_now && (
            <Tag color="red" className="m-0">
              今日待复习
            </Tag>
          )}
          {scoreBadge && (
            <Tag color="purple" className="m-0">
              {scoreBadge}
            </Tag>
          )}
          {card.has_image && card.source_img_url ? (
            <Tag color="cyan" icon={<FileImageOutlined />} className="m-0">
              原题裁剪图
            </Tag>
          ) : (
            <Tag className="m-0">纯文字题</Tag>
          )}
        </Space>

        <Space wrap size={4}>
          <Button
            size="small"
            type={inBasket ? "primary" : "text"}
            ghost={inBasket}
            icon={inBasket ? <CheckOutlined /> : <ShoppingCartOutlined />}
            disabled={disabled}
            onClick={() => onToggleBasket(card)}
          >
            {inBasket ? "已在组卷篮" : "加入组卷篮"}
          </Button>
          <Button
            size="small"
            type="text"
            icon={<BranchesOutlined />}
            disabled={disabled}
            onClick={() => onFindSimilar(card)}
          >
            找同类题
          </Button>
          <Button
            size="small"
            type="text"
            icon={<BulbOutlined />}
            disabled={disabled}
            onClick={() => onDiagnose(card)}
          >
            考点诊断
          </Button>
          <Button size="small" type="link" icon={<LinkOutlined />} onClick={onOpenWrongBook}>
            错题本
          </Button>
          <Popconfirm
            title="确认永久删除该错题？"
            description="将联动删除数据库记录、独占原图并同步清理会话记忆。"
            okText="确认删除"
            okButtonProps={{ danger: true }}
            cancelText="取消"
            disabled={disabled || deleting}
            onConfirm={() => onDelete(card)}
          >
            <Button
              size="small"
              danger
              type="text"
              icon={<DeleteOutlined />}
              disabled={disabled}
              loading={deleting}
            >
              删除
            </Button>
          </Popconfirm>
        </Space>
      </div>

      {card.has_image && card.source_img_url ? (
        <div className="space-y-2">
          <div className="rounded-lg border border-slate-200 bg-slate-50/60 p-2.5 flex flex-col items-center">
            <Image
              src={card.source_img_url}
              alt={`错题 #${displayIndex}（记录 ID:${card.question_id}）原题图片`}
              style={{ maxHeight: 260, objectFit: "contain" }}
              className="rounded max-w-full"
            />
            <div className="mt-1 text-[11px] text-slate-400">
              来自我的错题本高清原图（HMAC 限时防越权签名 · 点击图片可放大查看）
            </div>
          </div>
          <Collapse
            size="small"
            ghost
            items={[
              {
                key: "ocr_and_answer",
                label: (
                  <span className="text-xs text-slate-500">
                    展开 OCR 识别题干 / 参考解析（错因：{ERROR_REASON_LABELS[card.error_reason] || card.error_reason}）
                  </span>
                ),
                children: (
                  <div className="space-y-2 text-xs">
                    <div className="rounded-lg border border-slate-200 bg-slate-50 p-2.5">
                      <div className="font-medium text-slate-500 mb-1">OCR 识别题干：</div>
                      <StructuredStem stem={card.stem_text} />
                    </div>
                    {card.answer_text && (
                      <div className="rounded-lg border border-emerald-200 bg-emerald-50/50 p-2.5">
                        <div className="font-medium text-emerald-700 mb-1">参考答案与解析：</div>
                        <MarkdownKatex content={card.answer_text} />
                      </div>
                    )}
                  </div>
                ),
              },
            ]}
          />
        </div>
      ) : (
        <div className="space-y-2">
          <div className="rounded-lg border border-slate-200/80 bg-slate-50/70 p-3 text-sm">
            <StructuredStem stem={card.stem_text} />
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500">
            <span>
              该题为纯文字录入，暂未绑定原题图片（可在「我的错题本 → 写解析/笔记」中补传原图，补传后 AI 检索将自动展示图片）。
            </span>
          </div>
          {card.answer_text && (
            <Collapse
              size="small"
              ghost
              items={[
                {
                  key: "answer",
                  label: <span className="text-xs text-emerald-700">展开参考答案与解析</span>,
                  children: (
                    <div className="rounded-lg border border-emerald-200 bg-emerald-50/50 p-2.5 text-xs">
                      <MarkdownKatex content={card.answer_text} />
                    </div>
                  ),
                },
              ]}
            />
          )}
        </div>
      )}

      {card.tags && card.tags.length > 0 && (
        <div className="flex flex-wrap items-center gap-1 pt-0.5">
          {card.tags.map((tg) => (
            <Tag key={tg} className="m-0 text-[11px]">
              #{tg}
            </Tag>
          ))}
        </div>
      )}
    </div>
  );
};
