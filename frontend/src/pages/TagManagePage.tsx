/** 学科与树形知识点标签管理页面 */

import React, { useEffect, useState } from "react";
import { Button, Card, Empty, Input, Popconfirm, Select, Space, Tag, Tree, message } from "antd";
import type { DataNode } from "antd/es/tree";
import { DeleteOutlined, PlusOutlined } from "@ant-design/icons";
import { tagApi } from "../api/endpoints";
import { useAuthStore } from "../stores/authStore";
import type { TagTreeNode } from "../types";
import { SUBJECT_OPTIONS } from "../types";

export const TagManagePage: React.FC = () => {
  const user = useAuthStore((s) => s.user);
  const canDelete = user?.role === "teacher" || user?.role === "admin";

  const [subject, setSubject] = useState<string>("高等数学");
  const [treeNodes, setTreeNodes] = useState<TagTreeNode[]>([]);
  const [newTagName, setNewTagName] = useState("");
  const [parentId, setParentId] = useState<number | undefined>(undefined);
  const [creating, setCreating] = useState(false);

  const fetchTree = async () => {
    const res = await tagApi.listTree(subject);
    setTreeNodes(res);
  };

  useEffect(() => {
    setParentId(undefined);
    fetchTree().catch(() => {});
  }, [subject]);

  const handleCreate = async () => {
    if (!newTagName.trim()) {
      message.warning("请输入知识点名称");
      return;
    }
    setCreating(true);
    try {
      await tagApi.create({
        subject,
        name: newTagName.trim(),
        parent_id: parentId ?? null,
      });
      message.success("知识点标签已创建");
      setNewTagName("");
      await fetchTree();
    } finally {
      setCreating(false);
    }
  };

  const handleDelete = async (id: number) => {
    await tagApi.remove(id);
    if (parentId === id) setParentId(undefined);
    message.success("标签已删除");
    await fetchTree();
  };

  const renderTreeData = (nodes: TagTreeNode[]): DataNode[] =>
    nodes.map((node) => ({
      key: node.id,
      title: (
        <div className="flex items-center justify-between gap-4 pr-2">
          <Space>
            <span className="font-medium text-slate-800">{node.name}</span>
            {node.parent_id === null && (
              <Tag color="blue" className="text-[11px] m-0">
                一级章节
              </Tag>
            )}
          </Space>
          {canDelete && (
            <Popconfirm title="删除该标签将级联移除其子标签，确认继续？" onConfirm={() => handleDelete(node.id)}>
              <Button
                type="text"
                size="small"
                danger
                icon={<DeleteOutlined />}
                onClick={(e) => e.stopPropagation()}
              />
            </Popconfirm>
          )}
        </div>
      ),
      children: node.children?.length ? renderTreeData(node.children) : undefined,
    }));

  return (
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
      <Card className="lg:col-span-5 shadow-sm border-slate-200 h-fit" title="新增学科知识点标签">
        <div className="space-y-4">
          <div>
            <div className="text-xs text-slate-500 mb-1">所属学科</div>
            <Select
              className="w-full"
              value={subject}
              onChange={setSubject}
              options={SUBJECT_OPTIONS.map((s) => ({ label: s, value: s }))}
            />
          </div>

          <div>
            <div className="text-xs text-slate-500 mb-1">父级章节（留空则创建为一级章节）</div>
            <Select
              allowClear
              className="w-full"
              placeholder="作为一级章节创建"
              value={parentId}
              onChange={(v) => setParentId(v as number | undefined)}
              options={treeNodes.map((n) => ({ label: n.name, value: n.id }))}
            />
          </div>

          <div>
            <div className="text-xs text-slate-500 mb-1">知识点名称</div>
            <Input
              value={newTagName}
              onChange={(e) => setNewTagName(e.target.value)}
              placeholder="例如：泰勒公式展开"
              onPressEnter={handleCreate}
            />
          </div>

          <Button type="primary" block icon={<PlusOutlined />} loading={creating} onClick={handleCreate}>
            添加知识点
          </Button>
        </div>
      </Card>

      <Card className="lg:col-span-7 shadow-sm border-slate-200" title={`【${subject}】树形知识点体系`}>
        {treeNodes.length === 0 ? (
          <Empty description="该学科暂无知识点标签，请在左侧新增" />
        ) : (
          <Tree key={subject} defaultExpandAll blockNode selectable={false} treeData={renderTreeData(treeNodes)} />
        )}
      </Card>
    </div>
  );
};
