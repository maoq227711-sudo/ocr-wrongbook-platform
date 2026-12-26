/** 前端根应用、全局错误边界（ErrorBoundary）与受保护路由配置 */

import React from "react";
import { Button, ConfigProvider, Result } from "antd";
import zhCN from "antd/locale/zh_CN";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { AppLayout } from "./components/AppLayout";
import { AgentWorkbenchPage } from "./pages/AgentWorkbenchPage";
import { DashboardPage } from "./pages/DashboardPage";
import { ExportBasketPage } from "./pages/ExportBasketPage";
import { LoginPage } from "./pages/LoginPage";
import { MetricsPage } from "./pages/MetricsPage";
import { OcrProofreadPage } from "./pages/OcrProofreadPage";
import { PaperUploadCropPage } from "./pages/PaperUploadCropPage";
import { TagManagePage } from "./pages/TagManagePage";
import { TodayReviewPage } from "./pages/TodayReviewPage";
import { WrongBookPage } from "./pages/WrongBookPage";
import { useAuthStore } from "./stores/authStore";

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
  if (!token) {
    return <Navigate to="/login" replace />;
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
              <Route path="metrics" element={<MetricsPage />} />
            </Route>
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </BrowserRouter>
      </AppErrorBoundary>
    </ConfigProvider>
  );
};

export default App;
