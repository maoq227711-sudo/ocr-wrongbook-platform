/** 管理员运营治理后台：租户配额与邀请码管控、用户启停/角色/重置密码与全链路操作审计日志 */

import React, { useCallback, useEffect, useState } from "react";
import {
  Button,
  Card,
  Form,
  Input,
  InputNumber,
  Modal,
  Select,
  Space,
  Switch,
  Table,
  Tabs,
  Tag,
  message,
} from "antd";
import {
  AuditOutlined,
  KeyOutlined,
  PlusOutlined,
  ReloadOutlined,
  TeamOutlined,
  UserOutlined,
} from "@ant-design/icons";
import { adminApi } from "../api/endpoints";
import type { AdminTenantItem, AdminUserItem, AuditLogItem } from "../types";

export const AdminConsolePage: React.FC = () => {
  const [tenants, setTenants] = useState<AdminTenantItem[]>([]);
  const [users, setUsers] = useState<AdminUserItem[]>([]);
  const [auditLogs, setAuditLogs] = useState<AuditLogItem[]>([]);
  const [loading, setLoading] = useState(false);

  const [createOpen, setCreateOpen] = useState(false);
  const [editTenant, setEditTenant] = useState<AdminTenantItem | null>(null);
  const [resetTarget, setResetTarget] = useState<AdminUserItem | null>(null);
  const [newPassword, setNewPassword] = useState("");
  const [tenantForm] = Form.useForm();
  const [editTenantForm] = Form.useForm();

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [tRes, uRes, aRes] = await Promise.all([
        adminApi.listTenants(),
        adminApi.listUsers({ page: 1, page_size: 50 }),
        adminApi.listAuditLogs({ page: 1, page_size: 50 }),
      ]);
      setTenants(tRes.items);
      setUsers(uRes.items);
      setAuditLogs(aRes.items);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleCreateTenant = async () => {
    const values = await tenantForm.validateFields();
    await adminApi.createTenant(values);
    message.success("租户已创建");
    setCreateOpen(false);
    tenantForm.resetFields();
    await loadAll();
  };

  const handleSaveTenantEdit = async () => {
    if (!editTenant) return;
    const values = await editTenantForm.validateFields();
    await adminApi.updateTenant(editTenant.id, values);
    message.success("租户配置已更新");
    setEditTenant(null);
    await loadAll();
  };

  const handleToggleTenantActive = async (record: AdminTenantItem, checked: boolean) => {
    await adminApi.updateTenant(record.id, { is_active: checked });
    message.success(checked ? `租户 ${record.id} 已启用` : `租户 ${record.id} 已停用`);
    await loadAll();
  };

  const handleToggleUserActive = async (record: AdminUserItem, checked: boolean) => {
    await adminApi.updateUser(record.id, { is_active: checked });
    message.success(checked ? `用户 ${record.username} 已恢复启用` : `用户 ${record.username} 已禁用`);
    await loadAll();
  };

  const handleRoleChange = async (record: AdminUserItem, role: "student" | "teacher" | "admin") => {
    await adminApi.updateUser(record.id, { role });
    message.success(`已调整 ${record.username} 角色为 ${role}`);
    await loadAll();
  };

  const handleResetPassword = async () => {
    if (!resetTarget || newPassword.trim().length < 6) {
      message.warning("新密码长度至少 6 位");
      return;
    }
    await adminApi.updateUser(resetTarget.id, { new_password: newPassword.trim() });
    message.success(`已重置 ${resetTarget.username} 的登录密码`);
    setResetTarget(null);
    setNewPassword("");
    await loadAll();
  };

  return (
    <div className="space-y-4">
      <Card
        className="shadow-sm border-slate-200"
        title="平台多租户治理与运营审计后台"
        extra={
          <Space>
            <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void loadAll()}>
              刷新数据
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
              新建租户
            </Button>
          </Space>
        }
      >
        <Tabs
          items={[
            {
              key: "tenants",
              label: (
                <span>
                  <TeamOutlined /> 租户与配额 ({tenants.length})
                </span>
              ),
              children: (
                <Table
                  rowKey="id"
                  loading={loading}
                  dataSource={tenants}
                  pagination={false}
                  scroll={{ x: 960 }}
                  columns={[
                    { title: "租户 ID", dataIndex: "id", render: (v: string) => <Tag color="blue">{v}</Tag> },
                    { title: "机构名称", dataIndex: "name" },
                    { title: "用户数", dataIndex: "user_count", width: 90 },
                    {
                      title: "配额（试卷 / 日OCR / 在途上限）",
                      render: (_: unknown, r: AdminTenantItem) => (
                        <span className="text-xs text-slate-600">
                          {r.max_papers_per_user} 份 / {r.daily_ocr_quota} 题 / {r.max_active_ocr_tasks} 并发
                        </span>
                      ),
                    },
                    {
                      title: "教师邀请码",
                      render: (_: unknown, r: AdminTenantItem) =>
                        r.has_teacher_invite_code ? (
                          <Tag color="green">已设专属码</Tag>
                        ) : (
                          <Tag color="default">未单独配置</Tag>
                        ),
                    },
                    {
                      title: "公开注册",
                      dataIndex: "allow_public_register",
                      render: (v: boolean) => (v ? <Tag color="cyan">开放</Tag> : <Tag color="orange">关闭</Tag>),
                    },
                    {
                      title: "启停状态",
                      render: (_: unknown, r: AdminTenantItem) => (
                        <Switch
                          size="small"
                          disabled={r.id === "default"}
                          checked={r.is_active}
                          onChange={(checked) => void handleToggleTenantActive(r, checked)}
                        />
                      ),
                    },
                    {
                      title: "操作",
                      render: (_: unknown, r: AdminTenantItem) => (
                        <Button
                          size="small"
                          onClick={() => {
                            setEditTenant(r);
                            editTenantForm.setFieldsValue(r);
                          }}
                        >
                          调整配额/邀请码
                        </Button>
                      ),
                    },
                  ]}
                />
              ),
            },
            {
              key: "users",
              label: (
                <span>
                  <UserOutlined /> 用户与权限 ({users.length})
                </span>
              ),
              children: (
                <Table
                  rowKey="id"
                  loading={loading}
                  dataSource={users}
                  pagination={{ pageSize: 12 }}
                  scroll={{ x: 900 }}
                  columns={[
                    { title: "ID", dataIndex: "id", width: 70 },
                    { title: "用户名", dataIndex: "username" },
                    { title: "昵称", dataIndex: "display_name" },
                    { title: "租户", dataIndex: "tenant_id", render: (v: string) => <Tag>{v}</Tag> },
                    {
                      title: "角色",
                      render: (_: unknown, r: AdminUserItem) => (
                        <Select
                          size="small"
                          value={r.role}
                          style={{ width: 100 }}
                          onChange={(val) => void handleRoleChange(r, val)}
                          options={[
                            { label: "学生", value: "student" },
                            { label: "教师", value: "teacher" },
                            { label: "管理员", value: "admin" },
                          ]}
                        />
                      ),
                    },
                    {
                      title: "资产",
                      render: (_: unknown, r: AdminUserItem) => (
                        <span className="text-xs text-slate-500">
                          {r.paper_count} 卷 / {r.question_count} 题
                        </span>
                      ),
                    },
                    {
                      title: "账号状态",
                      render: (_: unknown, r: AdminUserItem) => (
                        <Switch
                          size="small"
                          checked={r.is_active}
                          onChange={(checked) => void handleToggleUserActive(r, checked)}
                        />
                      ),
                    },
                    {
                      title: "安全操作",
                      render: (_: unknown, r: AdminUserItem) => (
                        <Button size="small" icon={<KeyOutlined />} onClick={() => setResetTarget(r)}>
                          重置密码
                        </Button>
                      ),
                    },
                  ]}
                />
              ),
            },
            {
              key: "audit",
              label: (
                <span>
                  <AuditOutlined /> 操作审计日志 ({auditLogs.length})
                </span>
              ),
              children: (
                <Table
                  rowKey="id"
                  loading={loading}
                  dataSource={auditLogs}
                  pagination={{ pageSize: 15 }}
                  scroll={{ x: 960 }}
                  columns={[
                    { title: "时间", dataIndex: "created_at", width: 180 },
                    { title: "操作人", dataIndex: "actor_username", width: 120 },
                    { title: "租户", dataIndex: "tenant_id", width: 120, render: (v: string) => <Tag>{v}</Tag> },
                    { title: "动作", dataIndex: "action", width: 140, render: (v: string) => <Tag color="geekblue">{v}</Tag> },
                    {
                      title: "资源",
                      render: (_: unknown, r: AuditLogItem) => `${r.resource_type}:${r.resource_id}`,
                      width: 160,
                    },
                    { title: "Request-ID", dataIndex: "request_id", width: 150 },
                    {
                      title: "变更详情",
                      dataIndex: "detail",
                      render: (v: Record<string, unknown>) => (
                        <code className="text-xs text-slate-600">{JSON.stringify(v)}</code>
                      ),
                    },
                  ]}
                />
              ),
            },
          ]}
        />
      </Card>

      <Modal
        title="新建独立租户"
        open={createOpen}
        onCancel={() => setCreateOpen(false)}
        onOk={() => void handleCreateTenant()}
        okText="创建"
      >
        <Form
          form={tenantForm}
          layout="vertical"
          initialValues={{
            max_papers_per_user: 200,
            daily_ocr_quota: 300,
            max_active_ocr_tasks: 20,
            allow_public_register: true,
          }}
        >
          <Form.Item name="id" label="租户标识（仅字母/数字/-/_）" rules={[{ required: true }]}>
            <Input placeholder="例如 school_no1" />
          </Form.Item>
          <Form.Item name="name" label="学校 / 机构名称" rules={[{ required: true }]}>
            <Input placeholder="例如 第一中学高三数学组" />
          </Form.Item>
          <Form.Item name="teacher_invite_code" label="租户专属教师邀请码">
            <Input placeholder="例如 SCH1-TEA-2026" />
          </Form.Item>
          <Space className="w-full" size="middle">
            <Form.Item name="max_papers_per_user" label="单人试卷上限">
              <InputNumber min={1} max={10000} />
            </Form.Item>
            <Form.Item name="daily_ocr_quota" label="单人24h OCR配额">
              <InputNumber min={1} max={100000} />
            </Form.Item>
            <Form.Item name="max_active_ocr_tasks" label="租户在途并发上限">
              <InputNumber min={1} max={500} />
            </Form.Item>
          </Space>
          <Form.Item name="allow_public_register" label="允许公开自助注册" valuePropName="checked">
            <Switch />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title={editTenant ? `调整租户配置：${editTenant.id}` : "调整租户配置"}
        open={Boolean(editTenant)}
        onCancel={() => setEditTenant(null)}
        onOk={() => void handleSaveTenantEdit()}
        okText="保存"
      >
        <Form form={editTenantForm} layout="vertical">
          <Form.Item name="name" label="名称" rules={[{ required: true }]}>
            <Input />
          </Form.Item>
          <Form.Item name="teacher_invite_code" label="租户专属教师邀请码（留空则清空）">
            <Input />
          </Form.Item>
          <Space>
            <Form.Item name="max_papers_per_user" label="单人试卷上限">
              <InputNumber min={1} max={10000} />
            </Form.Item>
            <Form.Item name="daily_ocr_quota" label="日 OCR 配额">
              <InputNumber min={1} max={100000} />
            </Form.Item>
            <Form.Item name="max_active_ocr_tasks" label="在途并发上限">
              <InputNumber min={1} max={500} />
            </Form.Item>
          </Space>
          <Form.Item name="allow_public_register" label="允许公开注册" valuePropName="checked">
            <Switch />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title={resetTarget ? `重置用户密码：${resetTarget.username}` : "重置密码"}
        open={Boolean(resetTarget)}
        onCancel={() => {
          setResetTarget(null);
          setNewPassword("");
        }}
        onOk={() => void handleResetPassword()}
        okText="确认重置"
      >
        <Input.Password
          value={newPassword}
          onChange={(e) => setNewPassword(e.target.value)}
          placeholder="请输入至少 6 位新密码"
        />
      </Modal>
    </div>
  );
};

export default AdminConsolePage;
