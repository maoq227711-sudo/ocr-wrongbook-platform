/** 登录与注册页：现代双栏 SaaS 风格 + 受环境开关控制的演示账号快捷入口（生产构建默认关闭） */

import React, { useEffect, useRef, useState } from "react";
import { Button, Card, Divider, Form, Input, Modal, Select, Space, Tabs, Tag, message } from "antd";
import { LockOutlined, UserOutlined, ThunderboltOutlined, SafetyCertificateOutlined, FilePdfOutlined, LoginOutlined } from "@ant-design/icons";
import { useNavigate, useSearchParams } from "react-router-dom";
import { authApi } from "../api/endpoints";
import { useAuthStore } from "../stores/authStore";

/** 仅当显式开启 VITE_ENABLE_DEMO_LOGIN=true（或本地开发模式未显式关闭）时渲染演示一键填入面板 */
export function isDemoLoginEnabled(env: { DEV?: boolean; VITE_ENABLE_DEMO_LOGIN?: string } = import.meta.env): boolean {
  if (env.VITE_ENABLE_DEMO_LOGIN === "true") return true;
  if (env.VITE_ENABLE_DEMO_LOGIN === "false") return false;
  return Boolean(env.DEV);
}

export const LoginPage: React.FC = () => {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const setAuth = useAuthStore((s) => s.setAuth);
  const [loginForm] = Form.useForm();
  const [regForm] = Form.useForm();
  const [loading, setLoading] = useState(false);
  const [activeTab, setActiveTab] = useState("login");
  const [oidcInfo, setOidcInfo] = useState<{ enabled: boolean; provider_name: string }>({
    enabled: false,
    provider_name: "企业单点登录（SSO）",
  });
  const [resetOpen, setResetOpen] = useState(false);
  const [resetStep, setResetStep] = useState<"request" | "confirm">("request");
  const [resetUsername, setResetUsername] = useState("");
  const [resetToken, setResetToken] = useState("");
  const [resetNewPwd, setResetNewPwd] = useState("");
  const [resetSubmitting, setResetSubmitting] = useState(false);
  const regRole = Form.useWatch("role", regForm) || "student";

  useEffect(() => {
    authApi
      .oidcConfig()
      .then(setOidcInfo)
      .catch(() => {});
  }, []);

  const oidcConsumedRef = useRef<string | null>(null);
  useEffect(() => {
    const code = searchParams.get("code");
    const state = searchParams.get("state");
    if (!code || !state) return;
    const dedupKey = `${state}:${code}`;
    if (oidcConsumedRef.current === dedupKey) return;
    oidcConsumedRef.current = dedupKey;
    setLoading(true);
    authApi
      .oidcCallback(code, state)
      .then((res) => {
        setAuth(res.access_token, res.user);
        message.success(`SSO 登录成功，欢迎 ${res.user.display_name}`);
        navigate("/", { replace: true });
      })
      .catch(() => {})
      .finally(() => setLoading(false));
  }, [searchParams, setAuth, navigate]);

  const handleOidcLogin = async () => {
    const res = await authApi.oidcAuthorize();
    window.location.href = res.authorize_url;
  };

  const handleRequestReset = async () => {
    if (!resetUsername.trim()) {
      message.warning("请输入用户名");
      return;
    }
    setResetSubmitting(true);
    try {
      const res = await authApi.requestPasswordReset(resetUsername.trim());
      if (res.dev_reset_token) {
        setResetToken(res.dev_reset_token);
        message.success("已生成一次性重置令牌（开发模式自动填入）");
      } else {
        message.success("若账号存在，重置指引已发送，请输入收到的重置令牌");
      }
      setResetStep("confirm");
    } finally {
      setResetSubmitting(false);
    }
  };

  const handleConfirmReset = async () => {
    if (!resetToken.trim() || resetNewPwd.length < 6) {
      message.warning("请填写重置令牌及至少 6 位新密码");
      return;
    }
    setResetSubmitting(true);
    try {
      await authApi.confirmPasswordReset(resetToken.trim(), resetNewPwd);
      message.success("密码重置成功，请使用新密码登录");
      setResetOpen(false);
      setResetStep("request");
      setResetToken("");
      setResetNewPwd("");
    } finally {
      setResetSubmitting(false);
    }
  };

  const handleLogin = async (values: { username: string; password: string }) => {
    setLoading(true);
    try {
      const res = await authApi.login(values.username, values.password);
      setAuth(res.access_token, res.user);
      message.success(`欢迎回来，${res.user.display_name}`);
      navigate("/");
    } finally {
      setLoading(false);
    }
  };

  const handleRegister = async (values: {
    username: string;
    password: string;
    display_name: string;
    role: "student" | "teacher";
    invite_code?: string;
  }) => {
    setLoading(true);
    try {
      await authApi.register(values);
      message.success("注册成功，正在自动登录...");
      const loginRes = await authApi.login(values.username, values.password);
      setAuth(loginRes.access_token, loginRes.user);
      navigate("/");
    } finally {
      setLoading(false);
    }
  };

  const demoLoginVisible = isDemoLoginEnabled();

  const fillDemo = (username: string) => {
    setActiveTab("login");
    loginForm.setFieldsValue({ username, password: "123456" });
  };

  return (
    <div className="min-h-screen bg-gradient-to-br from-slate-900 via-blue-950 to-indigo-950 flex items-center justify-center p-6">
      <div className="max-w-5xl w-full grid grid-cols-1 lg:grid-cols-12 gap-8 items-center">
        {/* 左侧产品能力展示 */}
        <div className="lg:col-span-7 text-white space-y-6 pr-2">
          <Tag color="blue" className="px-3 py-1 text-xs rounded-full border-0">
            纯 CPU 本地离线运行 · RapidOCR + OpenCV + FastAPI + React
          </Tag>
          <h1 className="text-3xl md:text-4xl font-bold leading-tight tracking-tight">
            轻量 OCR 试卷识别与
            <br />
            <span className="text-blue-400">智能错题归集复习平台</span>
          </h1>
          <p className="text-slate-300 text-base leading-relaxed">
            打通「拍照/PDF 上传 → OpenCV 去阴影去红批 → Konva 框选切题 → 异步识别与图文校对 → TF-IDF 查重 → 艾宾浩斯遗忘曲线复习 → A4 复习卷导出」全链路学习闭环。
          </p>

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-4 pt-2">
            <div className="rounded-xl bg-white/10 backdrop-blur border border-white/10 p-4">
              <ThunderboltOutlined className="text-blue-400 text-xl mb-2" />
              <div className="font-semibold text-sm mb-1">毫秒级离线 OCR</div>
              <div className="text-xs text-slate-300">ONNX Runtime 本地推理，普通笔记本流畅运行、答辩断网无忧</div>
            </div>
            <div className="rounded-xl bg-white/10 backdrop-blur border border-white/10 p-4">
              <SafetyCertificateOutlined className="text-emerald-400 text-xl mb-2" />
              <div className="font-semibold text-sm mb-1">智能查重与复习</div>
              <div className="text-xs text-slate-300">TF-IDF 自动合并重复错题，按 1/2/4/7/15 天遗忘曲线调度打卡</div>
            </div>
            <div className="rounded-xl bg-white/10 backdrop-blur border border-white/10 p-4">
              <FilePdfOutlined className="text-amber-400 text-xl mb-2" />
              <div className="font-semibold text-sm mb-1">一键导出 A4 试卷</div>
              <div className="text-xs text-slate-300">支持空白练习卷与含解析讲义 PDF/Word 排版，支持教师高频讲评</div>
            </div>
          </div>
        </div>

        {/* 右侧登录/注册卡片 */}
        <Card className="lg:col-span-5 rounded-2xl shadow-2xl border-0">
          <Tabs
            activeKey={activeTab}
            onChange={setActiveTab}
            centered
            items={[
              {
                key: "login",
                label: "账号登录",
                children: (
                  <>
                    <Form form={loginForm} layout="vertical" onFinish={handleLogin} size="large">
                      <Form.Item name="username" label="用户名" rules={[{ required: true, message: "请输入用户名" }]}>
                        <Input prefix={<UserOutlined />} placeholder="例如 student1" />
                      </Form.Item>
                      <Form.Item name="password" label="密码" rules={[{ required: true, message: "请输入密码" }]}>
                        <Input.Password prefix={<LockOutlined />} placeholder="请输入密码" />
                      </Form.Item>
                      <Button type="primary" htmlType="submit" block loading={loading} className="h-11 font-medium">
                        立即登录工作台
                      </Button>
                    </Form>

                    <div className="mt-3 flex items-center justify-between text-xs">
                      <Button
                        type="link"
                        size="small"
                        className="px-0"
                        onClick={() => {
                          setResetStep("request");
                          setResetOpen(true);
                        }}
                      >
                        忘记密码？
                      </Button>
                      {oidcInfo.enabled && (
                        <Button size="small" icon={<LoginOutlined />} onClick={() => void handleOidcLogin()}>
                          {oidcInfo.provider_name}
                        </Button>
                      )}
                    </div>

                    {oidcInfo.enabled && <Divider className="my-3 text-xs text-slate-400">支持标准 OIDC/PKCE 单点登录</Divider>}

                    {demoLoginVisible && (
                      <div className="mt-5 pt-4 border-t border-slate-100" data-testid="demo-login-panel">
                        <div className="text-xs text-slate-500 mb-2">演示账号一键填入（仅开发/演示环境可见）：</div>
                        <Space wrap>
                          <Button size="small" onClick={() => fillDemo("student1")}>
                            演示学生 (student1)
                          </Button>
                          <Button size="small" onClick={() => fillDemo("teacher1")}>
                            演示教师 (teacher1)
                          </Button>
                          <Button size="small" onClick={() => fillDemo("admin")}>
                            管理员 (admin)
                          </Button>
                        </Space>
                      </div>
                    )}
                  </>
                ),
              },
              {
                key: "register",
                label: "注册新账号",
                children: (
                  <Form form={regForm} layout="vertical" onFinish={handleRegister} size="large" initialValues={{ role: "student" }}>
                    <Form.Item
                      name="username"
                      label="用户名"
                      rules={[{ required: true, min: 3, message: "用户名至少 3 个字符" }]}
                    >
                      <Input prefix={<UserOutlined />} placeholder="字母或数字组合" />
                    </Form.Item>
                    <Form.Item name="display_name" label="姓名/昵称">
                      <Input placeholder="用于页面展示，如张同学" />
                    </Form.Item>
                    <Form.Item name="role" label="身份角色">
                      <Select
                        options={[
                          { label: "学生（错题归集、复习与个人组卷）", value: "student" },
                          { label: "教师（需邀请码，可查看班级高频错题讲评）", value: "teacher" },
                        ]}
                      />
                    </Form.Item>
                    {regRole === "teacher" && (
                      <Form.Item
                        name="invite_code"
                        label="教师邀请码"
                        rules={[{ required: true, message: "注册教师账号必须输入邀请码" }]}
                      >
                        <Input placeholder="请输入管理员发放的教师邀请码" />
                      </Form.Item>
                    )}
                    <Form.Item
                      name="password"
                      label="密码"
                      rules={[{ required: true, min: 6, message: "密码至少 6 位" }]}
                    >
                      <Input.Password prefix={<LockOutlined />} placeholder="至少 6 位字符" />
                    </Form.Item>
                    <Button type="primary" htmlType="submit" block loading={loading} className="h-11 font-medium">
                      注册并登录
                    </Button>
                  </Form>
                ),
              },
            ]}
          />
        </Card>
      </div>

      <Modal
        title="自助找回 / 重置登录密码"
        open={resetOpen}
        onCancel={() => setResetOpen(false)}
        footer={null}
      >
        {resetStep === "request" ? (
          <div className="space-y-4">
            <Input
              prefix={<UserOutlined />}
              placeholder="请输入您的登录用户名"
              value={resetUsername}
              onChange={(e) => setResetUsername(e.target.value)}
            />
            <Button type="primary" block loading={resetSubmitting} onClick={() => void handleRequestReset()}>
              获取一次性重置凭证
            </Button>
          </div>
        ) : (
          <div className="space-y-4">
            <Input
              placeholder="粘贴一次性重置令牌"
              value={resetToken}
              onChange={(e) => setResetToken(e.target.value)}
            />
            <Input.Password
              prefix={<LockOutlined />}
              placeholder="设置新密码（至少 6 位）"
              value={resetNewPwd}
              onChange={(e) => setResetNewPwd(e.target.value)}
            />
            <Button type="primary" block loading={resetSubmitting} onClick={() => void handleConfirmReset()}>
              确认重置密码
            </Button>
          </div>
        )}
      </Modal>
    </div>
  );
};
