/** 主工作台布局：侧边导航、身份徽标、离线引擎状态与全局组卷篮入口 */

import React, { useEffect, useState } from "react";
import { Badge, Button, Layout, Menu, Tag, Tooltip } from "antd";
import {
  BarChartOutlined,
  BookOutlined,
  CheckSquareOutlined,
  DashboardOutlined,
  FileAddOutlined,
  FileSearchOutlined,
  LogoutOutlined,
  PrinterOutlined,
  RobotOutlined,
  SettingOutlined,
  TagsOutlined,
} from "@ant-design/icons";
import { Outlet, useLocation, useNavigate } from "react-router-dom";
import { authApi, systemApi } from "../api/endpoints";
import { useAuthStore } from "../stores/authStore";
import { useBasketStore } from "../stores/basketStore";
import type { HealthInfo } from "../types";

const { Sider, Header, Content } = Layout;

const ROLE_LABELS: Record<string, { text: string; color: string }> = {
  student: { text: "学生端", color: "blue" },
  teacher: { text: "教师端", color: "purple" },
  admin: { text: "管理员", color: "gold" },
};

export const AppLayout: React.FC = () => {
  const navigate = useNavigate();
  const location = useLocation();
  const { user, setUser, logout } = useAuthStore();
  const basketCount = useBasketStore((s) => s.items.length);
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [collapsed, setCollapsed] = useState(false);

  useEffect(() => {
    systemApi.health().then(setHealth).catch(() => {});
    authApi.me().then(setUser).catch(() => {});
  }, [setUser]);

  const menuItems = [
    { key: "/", icon: <BarChartOutlined />, label: "学情统计看板" },
    { key: "/upload", icon: <FileAddOutlined />, label: "试卷上传与切题" },
    { key: "/proofread", icon: <FileSearchOutlined />, label: "OCR 图文校对台" },
    { key: "/wrongbook", icon: <BookOutlined />, label: "我的错题本" },
    { key: "/review", icon: <CheckSquareOutlined />, label: "艾宾浩斯今日复习" },
    {
      key: "/export",
      icon: <PrinterOutlined />,
      label: (
        <span className="flex items-center justify-between pr-2">
          <span>组卷篮与导出</span>
          {basketCount > 0 && <Badge count={basketCount} size="small" />}
        </span>
      ),
    },
    { key: "/tags", icon: <TagsOutlined />, label: "知识点标签管理" },
    { key: "/agent", icon: <RobotOutlined />, label: "AI Agent 工作台" },
    ...(user?.role === "admin"
      ? [
          { key: "/metrics", icon: <DashboardOutlined />, label: "系统性能监控" },
          { key: "/admin", icon: <SettingOutlined />, label: "运营管理后台" },
        ]
      : []),
  ];

  const roleMeta = ROLE_LABELS[user?.role || "student"] || ROLE_LABELS.student;

  return (
    <Layout className="min-h-screen">
      <Sider
        collapsible
        collapsed={collapsed}
        onCollapse={setCollapsed}
        width={232}
        theme="light"
        className="border-r border-slate-200 shadow-sm sticky top-0 h-screen overflow-y-auto shrink-0"
      >
        <div className="h-16 flex items-center gap-2.5 px-4 border-b border-slate-100">
          <div className="w-9 h-9 rounded-xl bg-gradient-to-br from-blue-600 to-indigo-600 text-white font-bold flex items-center justify-center shadow-sm shrink-0">
            OCR
          </div>
          {!collapsed && (
            <div className="leading-tight overflow-hidden">
              <div className="font-bold text-slate-800 text-sm truncate">轻智错题工作台</div>
              <div className="text-[11px] text-slate-400 truncate">RapidOCR 离线引擎</div>
            </div>
          )}
        </div>

        <Menu
          mode="inline"
          selectedKeys={[location.pathname]}
          items={menuItems}
          onClick={({ key }) => navigate(key)}
          className="border-r-0 pt-2"
        />
      </Sider>

      <Layout className="bg-slate-50">
        <Header className="bg-white/95 backdrop-blur border-b border-slate-200 px-6 h-16 leading-normal flex items-center justify-between gap-4 sticky top-0 z-20">
          <div className="flex items-center gap-3 min-w-0">
            <h1 className="text-base font-semibold text-slate-800 m-0 truncate">
              轻量 OCR 试卷识别与错题归集平台
            </h1>
            {health && (
              <Tooltip
                title={`运行模式：${health.mode} | 存储：${health.storage_backend} | 队列：${health.queue_backend} | 缓存：${health.cache_backend || "local"}`}
              >
                <Tag color={health.ocr_ready ? "success" : "warning"} className="m-0 text-xs shrink-0">
                  {health.ocr_ready ? "ONNX 离线引擎就绪" : "OCR 加载中"}
                </Tag>
              </Tooltip>
            )}
          </div>

          <div className="flex items-center gap-3 shrink-0">
            <Badge count={basketCount} size="small">
              <Button size="small" icon={<PrinterOutlined />} onClick={() => navigate("/export")}>
                组卷篮
              </Button>
            </Badge>

            <div className="flex items-center gap-2 pl-3 border-l border-slate-200 whitespace-nowrap">
              <Tag color={roleMeta.color} className="m-0">
                {roleMeta.text}
              </Tag>
              <span className="text-sm font-medium text-slate-700 whitespace-nowrap">{user?.display_name || user?.username}</span>
              <Button
                type="text"
                size="small"
                icon={<LogoutOutlined />}
                onClick={async () => {
                  try {
                    await authApi.logout();
                  } catch {
                    // 即使后端不可达也强制清理本地态并回登录页
                  } finally {
                    logout();
                    navigate("/login");
                  }
                }}
              >
                退出
              </Button>
            </div>
          </div>
        </Header>

        <Content className="p-6 max-w-[1440px] w-full mx-auto">
          <Outlet />
        </Content>
      </Layout>
    </Layout>
  );
};
