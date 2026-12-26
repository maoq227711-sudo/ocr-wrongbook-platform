/** 错题本顶部多维筛选、视图模式切换与手工录题工具栏 */

import React from "react";
import { Button, Card, Input, Segmented, Select, Space, Switch, TreeSelect } from "antd";
import {
  FileImageOutlined,
  FileTextOutlined,
  PlusOutlined,
  SearchOutlined,
  SplitCellsOutlined,
} from "@ant-design/icons";
import {
  ERROR_REASON_LABELS,
  SUBJECT_OPTIONS,
  type ErrorReason,
  type TagTreeNode,
} from "../../types";

export type DisplayMode = "image" | "split" | "text";

export function toTreeData(
  nodes: TagTreeNode[]
): Array<{ title: string; value: number; children?: ReturnType<typeof toTreeData> }> {
  return nodes.map((n) => ({
    title: `${n.name}`,
    value: n.id,
    children: n.children?.length ? toTreeData(n.children) : undefined,
  }));
}

export interface WrongBookFilterBarProps {
  subject: string | undefined;
  tagId: number | undefined;
  tagTree: TagTreeNode[];
  errorReason: ErrorReason | undefined;
  sortBy: "created_at" | "wrong_count" | "mastery_level";
  keyword: string;
  displayMode: DisplayMode;
  hideAnswers: boolean;
  onSubjectChange: (v: string | undefined) => void;
  onTagIdChange: (v: number | undefined) => void;
  onErrorReasonChange: (v: ErrorReason | undefined) => void;
  onSortByChange: (v: "created_at" | "wrong_count" | "mastery_level") => void;
  onKeywordChange: (v: string) => void;
  onSearch: (val: string) => void;
  onDisplayModeChange: (v: DisplayMode) => void;
  onHideAnswersChange: (checked: boolean) => void;
  onOpenManualCreate: () => void;
}

export const WrongBookFilterBar: React.FC<WrongBookFilterBarProps> = ({
  subject,
  tagId,
  tagTree,
  errorReason,
  sortBy,
  keyword,
  displayMode,
  hideAnswers,
  onSubjectChange,
  onTagIdChange,
  onErrorReasonChange,
  onSortByChange,
  onKeywordChange,
  onSearch,
  onDisplayModeChange,
  onHideAnswersChange,
  onOpenManualCreate,
}) => {
  return (
    <Card className="shadow-sm border-slate-200" styles={{ body: { padding: "14px 18px" } }}>
      <div className="flex flex-wrap items-center gap-3 justify-between">
        <Space wrap>
          <Select
            allowClear
            placeholder="全部学科"
            className="w-32"
            value={subject}
            onChange={(v) => {
              onSubjectChange(v);
              onTagIdChange(undefined);
            }}
            options={SUBJECT_OPTIONS.map((s) => ({ label: s, value: s }))}
          />
          <TreeSelect
            allowClear
            placeholder="知识点标签"
            className="w-44"
            treeData={toTreeData(tagTree)}
            value={tagId}
            onChange={(v) => onTagIdChange(v as number | undefined)}
          />
          <Select
            allowClear
            placeholder="错因类型"
            className="w-28"
            value={errorReason}
            onChange={(v) => onErrorReasonChange(v as ErrorReason | undefined)}
            options={Object.entries(ERROR_REASON_LABELS).map(([k, v]) => ({ label: v, value: k }))}
          />
          <Select
            className="w-36"
            value={sortBy}
            onChange={onSortByChange}
            options={[
              { label: "按录入时间最新", value: "created_at" },
              { label: "按错误次数最多", value: "wrong_count" },
              { label: "按最不熟练优先", value: "mastery_level" },
            ]}
          />
          <Input.Search
            placeholder="搜题干、解析或笔记"
            className="w-52"
            value={keyword}
            onChange={(e) => onKeywordChange(e.target.value)}
            onSearch={onSearch}
            enterButton={<SearchOutlined />}
            allowClear
          />
        </Space>

        <Space wrap>
          <Segmented
            value={displayMode}
            onChange={(v) => onDisplayModeChange(v as DisplayMode)}
            options={[
              { label: "原图卡片", value: "image", icon: <FileImageOutlined /> },
              { label: "图文对照", value: "split", icon: <SplitCellsOutlined /> },
              { label: "精排文字", value: "text", icon: <FileTextOutlined /> },
            ]}
          />
          <Space size={6} className="text-xs text-slate-600 pl-1">
            <span>自测隐藏解析</span>
            <Switch size="small" checked={hideAnswers} onChange={onHideAnswersChange} />
          </Space>
          <Button type="primary" icon={<PlusOutlined />} onClick={onOpenManualCreate}>
            手工录题
          </Button>
        </Space>
      </div>
    </Card>
  );
};
