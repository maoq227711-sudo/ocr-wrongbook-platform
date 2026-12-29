/** 前端根应用、全局错误边界（ErrorBoundary）、路由级懒加载（React.lazy）与角色受保护路由配置 */

import React, { Suspense, lazy, useEffect } from "react";
import { Button, ConfigProvider, Result, Spin } from "antd";
import zhCN from "antd/locale/zh_CN";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { AppLayout } from "./components/AppLayout";
import { useAuthStore } from "./stores/authStore";

// 全部业务页面按路由级懒加载分包，显著降低首屏主包体积
const LoginPage = lazy(() => import("./pages/LoginPage").then((m) => ({ default: m.LoginPage })));
const DashboardPage = lazy(() => import("./pages/DashboardPage").then((m) => ({ default: m.DashboardPage })));
const PaperUploadCropPage = lazy(() =>
  import("./pages/PaperUploadCropPage").then((m) => ({ default: m.PaperUploadCropPage }))
);
const OcrProofreadPage = lazy(() =>
  import("./pages/OcrProofreadPage").then((m) => ({ default: m.OcrProofreadPage }))
);
const WrongBookPage = lazy(() => import("./pages/WrongBookPage").then((m) => ({ default: m.WrongBookPage })));
const TodayReviewPage = lazy(() =>
  import("./pages/TodayReviewPage").then((m) => ({ default: m.TodayReviewPage }))
);
const ExportBasketPage = lazy(() =>
  import("./pages/ExportBasketPage").then((m) => ({ default: m.ExportBasketPage }))
);
const TagManagePage = lazy(() => import("./pages/TagManagePage").then((m) => ({ default: m.TagManagePage })));
const AgentWorkbenchPage = lazy(() =>
  import("./pages/AgentWorkbenchPage").then((m) => ({ default: m.AgentWorkbenchPage }))
);
const MetricsPage = lazy(() => import("./pages/MetricsPage").then((m) => ({ default: m.MetricsPage })));
const AdminConsolePage = lazy(() =>
  import("./pages/AdminConsolePage").then((m) => ({ default: m.AdminConsolePage }))
);

const RouteLoadingFallback: React.FC = () => (
  <div className="min-h-[320px] flex items-center justify-center">
    <Spin size="large" tip="正在加载页面模块..." />
  </div>
);

interface ErrorBoundaryState {
  hasError: boolean;
  errorMessage: string;
}

class AppErrorBoundary extends React.Component<{ children: React.ReactNode }, ErrorBoundaryState> {
  constructor(props: { children: React.ReactNode }) {
    super(props);
    this.state = { hasError: false, errorMessage: "" };
  }

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { hasError: true, errorMessage: error.message || "页面渲染发生异常" };
  }

  render() {
    if (this.state.hasError) {
      return (
        <div className="min-h-screen flex items-center justify-center bg-slate-50 p-6">
          <Result
            status="error"
            title="页面发生意外异常"
            subTitle={this.state.errorMessage}
            extra={
              <Button type="primary" onClick={() => window.location.reload()}>
                刷新恢复工作台
              </Button>
            }
          />
        </div>
      );
    }
    return this.props.children;
  }
}

const ProtectedRoute: React.FC<{ children: React.ReactElement }> = ({ children }) => {
  const token = useAuthStore((s) => s.token);
  const initialized = useAuthStore((s) => s.initialized);
  const bootstrapSession = useAuthStore((s) => s.bootstrapSession);

  useEffect(() => {
    if (!token && !initialized) {
      void bootstrapSession();
    }
  }, [token, initialized, bootstrapSession]);

  if (!token && !initialized) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-slate-50">
        <Spin size="large" tip="正在安全恢复会话..." />
      </div>
    );
  }
  if (!token) {
    return <Navigate to="/login" replace />;
  }
  return children;
};

const AdminRoute: React.FC<{ children: React.ReactElement }> = ({ children }) => {
  const user = useAuthStore((s) => s.user);
  // Fail-Closed：用户信息未就绪或非管理员角色一律重定向回首页
  if (!user || user.role !== "admin") {
    return <Navigate to="/" replace />;
  }
  return children;
};

export const App: React.FC = () => {
  return (
    <ConfigProvider
      locale={zhCN}
      theme={{
        token: {
          colorPrimary: "#2563eb",
          borderRadius: 10,
          fontFamily: '"Inter", "PingFang SC", "Microsoft YaHei", sans-serif',
        },
      }}
    >
      <AppErrorBoundary>
        <BrowserRouter>
          <Suspense fallback={<RouteLoadingFallback />}>
            <Routes>
              <Route path="/login" element={<LoginPage />} />
              <Route
                path="/"
                element={
                  <ProtectedRoute>
                    <AppLayout />
                  </ProtectedRoute>
                }
              >
                <Route index element={<DashboardPage />} />
                <Route path="upload" element={<PaperUploadCropPage />} />
                <Route path="proofread" element={<OcrProofreadPage />} />
                <Route path="wrongbook" element={<WrongBookPage />} />
                <Route path="review" element={<TodayReviewPage />} />
                <Route path="export" element={<ExportBasketPage />} />
                <Route path="tags" element={<TagManagePage />} />
                <Route path="agent" element={<AgentWorkbenchPage />} />
                <Route
                  path="metrics"
                  element={
                    <AdminRoute>
                      <MetricsPage />
                    </AdminRoute>
                  }
                />
                <Route
                  path="admin"
                  element={
                    <AdminRoute>
                      <AdminConsolePage />
                    </AdminRoute>
                  }
                />
              </Route>
              <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          </Suspense>
        </BrowserRouter>
      </AppErrorBoundary>
    </ConfigProvider>
  );
};

export default App;
