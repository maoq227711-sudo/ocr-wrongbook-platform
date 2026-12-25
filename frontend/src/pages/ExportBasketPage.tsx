/** 组卷篮排序与 A4 PDF / Word 复习卷一键导出页面 */

import React, { useState } from "react";
import { Button, Card, Empty, Input, Radio, Space, Switch, Tag, message } from "antd";
import {
  ArrowDownOutlined,
  ArrowUpOutlined,
  ClearOutlined,
  DeleteOutlined,
  DownloadOutlined,
  FilePdfOutlined,
  FileWordOutlined,
} from "@ant-design/icons";
import { useNavigate } from "react-router-dom";
import { exportApi } from "../api/endpoints";
import { MarkdownKatex } from "../components/MarkdownKatex";
import { useBasketStore } from "../stores/basketStore";

export const ExportBasketPage: React.FC = () => {
  const navigate = useNavigate();
  const { items, removeItem, moveItem, clear } = useBasketStore();

  const [title, setTitle] = useState("个性化错题强化复习卷");
  const [format, setFormat] = useState<"pdf" | "docx">("pdf");
  const [includeAnswer, setIncludeAnswer] = useState(true);
  const [includeNote, setIncludeNote] = useState(true);
  const [includeImage, setIncludeImage] = useState(true);
  const [exporting, setExporting] = useState(false);
  const [lastDownloadUrl, setLastDownloadUrl] = useState<string | null>(null);
  const [lastFilename, setLastFilename] = useState<string>("");

  const handleExport = async () => {
    if (items.length === 0) {
      message.warning("组卷篮为空，请先前往错题本或教师看板勾选错题");
      return;
    }
    setExporting(true);
    try {
      const res = await exportApi.paper({
        title: title.trim() || "个性化错题复习卷",
        question_ids: items.map((i) => i.id),
        format,
        include_answer: includeAnswer,
        include_note: includeNote,
        include_image: includeImage,
      });
      setLastDownloadUrl(res.download_url);
      setLastFilename(res.filename);
      message.success(`成功生成 ${res.question_count} 题复习卷，正在开始下载...`);

      // 自动触发浏览器文件下载
      const a = document.createElement("a");
      a.href = res.download_url;
      a.download = res.filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
    } finally {
      setExporting(false);
    }
  };

  return (
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
      {/* 左侧：组卷篮题目列表与顺序调整 */}
      <Card
        className="lg:col-span-8 shadow-sm border-slate-200"
        title={`组卷篮待导出题目（共 ${items.length} 题）`}
        extra={
          <Space>
            <Button size="small" onClick={() => navigate("/wrongbook")}>
              继续挑题
            </Button>
            <Button size="small" danger icon={<ClearOutlined />} disabled={items.length === 0} onClick={clear}>
              清空组卷篮
            </Button>
          </Space>
        }
      >
        {items.length === 0 ? (
          <Empty description="组卷篮还是空的，快去错题本勾选薄弱题加入吧">
            <Button type="primary" onClick={() => navigate("/wrongbook")}>
              前往错题本选集
            </Button>
          </Empty>
        ) : (
          <div className="space-y-3">
            {items.map((item, idx) => (
              <div
                key={item.id}
                className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 flex items-start justify-between gap-4"
              >
                <div className="flex-1 min-w-0">
                  <Space size={6} className="mb-2">
                    <Tag color="blue" className="font-mono">
                      第 {idx + 1} 题
                    </Tag>
                    <Tag>{item.subject}</Tag>
                    <Tag color="volcano">错 {item.wrong_count} 次</Tag>
                    {item.tags.map((t) => (
                      <Tag key={t} color="geekblue">
                        # {t}
                      </Tag>
                    ))}
                  </Space>
                  <div className="text-sm">
                    <MarkdownKatex content={item.stem_text} />
                  </div>
                </div>

                <Space direction="vertical" size="small">
                  <Button
                    size="small"
                    icon={<ArrowUpOutlined />}
                    disabled={idx === 0}
                    onClick={() => moveItem(idx, "up")}
                  />
                  <Button
                    size="small"
                    icon={<ArrowDownOutlined />}
                    disabled={idx === items.length - 1}
                    onClick={() => moveItem(idx, "down")}
                  />
                  <Button size="small" danger icon={<DeleteOutlined />} onClick={() => removeItem(item.id)} />
                </Space>
              </div>
            ))}
          </div>
        )}
      </Card>

      {/* 右侧：排版与导出参数面板 */}
      <Card className="lg:col-span-4 shadow-sm border-slate-200 h-fit" title="试卷排版与导出配置">
        <div className="space-y-4">
          <div>
            <div className="text-xs text-slate-500 mb-1">导出试卷标题</div>
            <Input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="如：高数考前冲刺错题卷" />
          </div>

          <div>
            <div className="text-xs text-slate-500 mb-2">导出文件格式</div>
            <Radio.Group value={format} onChange={(e) => setFormat(e.target.value)} className="w-full grid grid-cols-2 gap-2">
              <Radio.Button value="pdf" className="text-center">
                <FilePdfOutlined className="mr-1 text-rose-500" />
                A4 PDF
              </Radio.Button>
              <Radio.Button value="docx" className="text-center">
                <FileWordOutlined className="mr-1 text-blue-600" />
                Word 讲义
              </Radio.Button>
            </Radio.Group>
          </div>

          <div className="space-y-3 rounded-lg bg-slate-50 p-3 border border-slate-100 text-sm">
            <div className="flex items-center justify-between">
              <span>包含参考答案与解析</span>
              <Switch checked={includeAnswer} onChange={setIncludeAnswer} />
            </div>
            <div className="flex items-center justify-between">
              <span>包含个人错因反思笔记</span>
              <Switch checked={includeNote} onChange={setIncludeNote} />
            </div>
            <div className="flex items-center justify-between">
              <span>嵌入原始单题裁剪截图</span>
              <Switch checked={includeImage} onChange={setIncludeImage} />
            </div>
          </div>

          <Button
            type="primary"
            size="large"
            block
            icon={<DownloadOutlined />}
            loading={exporting}
            disabled={items.length === 0}
            onClick={handleExport}
          >
            一键生成并下载复习卷
          </Button>

          {lastDownloadUrl && (
            <div className="rounded-lg bg-emerald-50 border border-emerald-200 p-3 text-xs text-emerald-800">
              <div>最近导出：{lastFilename}</div>
              <a href={lastDownloadUrl} className="text-blue-600 underline mt-1 inline-block">
                若浏览器未自动下载，点击此处重新保存
              </a>
            </div>
          )}
        </div>
      </Card>
    </div>
  );
};
