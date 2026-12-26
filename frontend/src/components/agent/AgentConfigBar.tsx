/** AI Agent 双模推理引擎切换条与自备 API Key 配置面板 */

import React from "react";
import { Button, Card, Col, Input, Row, Segmented, Select, Space, Tag, Typography } from "antd";
import { CloudOutlined, DatabaseOutlined, KeyOutlined, SettingOutlined } from "@ant-design/icons";
import { LLM_PROVIDER_PRESETS, type StoredAgentConfig } from "./agentConfig";

const { Text } = Typography;

export interface AgentConfigBarProps {
  agentMode: "offline" | "online";
  aiConfig: StoredAgentConfig;
  showKeyPanel: boolean;
  onModeChange: (nextMode: "offline" | "online") => void;
  onToggleKeyPanel: () => void;
  onPresetChange: (presetId: string) => void;
  onConfigChange: (patch: Partial<StoredAgentConfig>) => void;
}

export const AgentConfigBar: React.FC<AgentConfigBarProps> = ({
  agentMode,
  aiConfig,
  showKeyPanel,
  onModeChange,
  onToggleKeyPanel,
  onPresetChange,
  onConfigChange,
}) => {
  return (
    <Card size="small" className="shadow-sm border-slate-200">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Space wrap size={10}>
          <Text strong className="text-xs text-slate-700">
            Agent 推理引擎：
          </Text>
          <Segmented
            size="small"
            value={agentMode}
            onChange={(v) => onModeChange(v as "offline" | "online")}
            options={[
              {
                label: (
                  <Space size={4}>
                    <DatabaseOutlined />
                    <span>离线零 Key 模式（本地向量 RAG + 真实错题库）</span>
                  </Space>
                ),
                value: "offline",
              },
              {
                label: (
                  <Space size={4}>
                    <CloudOutlined />
                    <span>在线大模型模式（自备 API Key · ReAct 多步编排）</span>
                  </Space>
                ),
                value: "online",
              },
            ]}
          />
        </Space>

        <Space size={8}>
          {agentMode === "online" ? (
            <Tag color={aiConfig.apiKey.trim() ? "green" : "orange"} className="m-0">
              {aiConfig.apiKey.trim() ? `已就绪 · ${aiConfig.model}` : "待配置 API Key"}
            </Tag>
          ) : (
            <Tag color="blue" className="m-0">
              零费用 · 毫秒级本地确定性路由
            </Tag>
          )}
          <Button size="small" icon={<SettingOutlined />} onClick={onToggleKeyPanel}>
            {showKeyPanel ? "收起模型配置" : "配置 API Key"}
          </Button>
        </Space>
      </div>

      {showKeyPanel && (
        <div className="mt-3 pt-3 border-t border-slate-100 space-y-2.5 bg-slate-50/70 p-3 rounded-lg">
          <div className="text-xs text-slate-500 flex items-center gap-1.5">
            <KeyOutlined className="text-blue-600" />
            <span>
              与单题 AI 解题弹窗共享本地浏览器配置，API Key 仅保存在本机 <code>localStorage</code>，绝不写入服务端数据库。
            </span>
          </div>
          <Row gutter={[10, 10]}>
            <Col xs={24} md={8}>
              <Select
                className="w-full"
                size="small"
                value={aiConfig.providerId}
                onChange={onPresetChange}
                options={LLM_PROVIDER_PRESETS.map((p) => ({ label: p.label, value: p.id }))}
              />
            </Col>
            <Col xs={24} md={8}>
              <Input.Password
                size="small"
                value={aiConfig.apiKey}
                onChange={(e) =>
                  onConfigChange({
                    mode: e.target.value.trim() ? "online" : "offline",
                    apiKey: e.target.value,
                  })
                }
                placeholder="粘贴你的 API Key（如 sk-... / AIza...）"
              />
            </Col>
            <Col xs={24} md={4}>
              <Input
                size="small"
                value={aiConfig.model}
                onChange={(e) => onConfigChange({ model: e.target.value })}
                placeholder="模型名称"
              />
            </Col>
            <Col xs={24} md={4}>
              <Input
                size="small"
                value={aiConfig.baseUrl}
                onChange={(e) => onConfigChange({ baseUrl: e.target.value })}
                placeholder="OpenAI 兼容 Base URL"
              />
            </Col>
          </Row>
        </div>
      )}
    </Card>
  );
};
