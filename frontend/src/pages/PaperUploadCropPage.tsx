/** 试卷上传、多页 PDF 切换与 Konva 交互式框选切题工作台 */

import React, { useEffect, useState } from "react";
import {
  Button,
  Card,
  Empty,
  Input,
  List,
  Popconfirm,
  Select,
  Space,
  Switch,
  Tag,
  Upload,
  message,
} from "antd";
import type { UploadProps } from "antd";
import {
  DeleteOutlined,
  InboxOutlined,
  RocketOutlined,
  FilePdfOutlined,
  FileImageOutlined,
} from "@ant-design/icons";
import { useNavigate } from "react-router-dom";
import { ocrApi, paperApi } from "../api/endpoints";
import { CropCanvas } from "../components/CropCanvas";
import type { CropBox, ExamPaper, PreprocessOptions } from "../types";
import { SUBJECT_OPTIONS } from "../types";

const { Dragger } = Upload;

export const PaperUploadCropPage: React.FC = () => {
  const navigate = useNavigate();

  const [subject, setSubject] = useState<string>("高等数学");
  const [title, setTitle] = useState<string>("");
  const [uploading, setUploading] = useState(false);

  const [papers, setPapers] = useState<ExamPaper[]>([]);
  const [activePaper, setActivePaper] = useState<ExamPaper | null>(null);
  const [activePageNo, setActivePageNo] = useState<number>(1);
  const [boxes, setBoxes] = useState<CropBox[]>([]);

  const [preprocessOpts, setPreprocessOpts] = useState<PreprocessOptions>({
    remove_red: true,
    deshadow: true,
    deskew: true,
  });
  const [enableFormula, setEnableFormula] = useState(false);
  const [segmenting, setSegmenting] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  const fetchPapers = async (selectId?: number, removedId?: number) => {
    const res = await paperApi.list({ page: 1, page_size: 20 });
    setPapers(res.items);
    if (selectId) {
      const target = res.items.find((p) => p.id === selectId);
      if (target) {
        setActivePaper(target);
        setActivePageNo(1);
        setBoxes([]);
      }
    } else if ((!activePaper || activePaper.id === removedId) && res.items.length > 0) {
      setActivePaper(res.items[0]);
      setActivePageNo(1);
      setBoxes([]);
    } else if (res.items.length === 0) {
      setActivePaper(null);
      setBoxes([]);
    }
  };

  useEffect(() => {
    fetchPapers().catch(() => {});
  }, []);

  const uploadProps: UploadProps = {
    name: "file",
    multiple: false,
    showUploadList: false,
    accept: ".jpg,.jpeg,.png,.webp,.pdf",
    customRequest: async (options) => {
      const file = options.file as File;
      setUploading(true);
      try {
        const paper = await paperApi.upload(file, subject, title.trim() || file.name.replace(/\.[^.]+$/, ""));
        message.success(`上传成功（共 ${paper.page_count} 页），请在右侧画布框选错题`);
        setTitle("");
        await fetchPapers(paper.id);
        options.onSuccess?.(paper);
      } catch (err) {
        options.onError?.(err as Error);
      } finally {
        setUploading(false);
      }
    },
  };

  const handleDeletePaper = async (paperId: number) => {
    await paperApi.remove(paperId);
    message.success("已删除试卷");
    await fetchPapers(undefined, paperId);
  };

  const handleAutoSegment = async () => {
    if (!activePaper) return;
    setSegmenting(true);
    try {
      const res = await paperApi.autoSegment(activePaper.id, activePageNo, preprocessOpts);
      const stamped: CropBox[] = res.boxes.map((b, idx) => ({
        ...b,
        id: `auto_${Date.now()}_${idx}`,
      }));
      setBoxes(stamped);
      if (stamped.length > 1) {
        message.success(`已自动按题切分出 ${stamped.length} 道独立题目！可微调框选或点 × 剔除已做对的题`);
      } else {
        message.info("当前页检测到 1 道题，你也可以直接用鼠标拖拽补充切题框");
      }
    } finally {
      setSegmenting(false);
    }
  };

  const handleSubmitOcr = async () => {
    if (!activePaper) return;
    if (boxes.length === 0) {
      message.warning("请先点击「全页自动按题切分」或手动框选至少 1 道错题");
      return;
    }
    setSubmitting(true);
    try {
      const res = await ocrApi.submit({
        paper_id: activePaper.id,
        page_no: activePageNo,
        boxes: boxes.map(({ x, y, w, h, label }) => ({ x, y, w, h, label })),
        preprocess_options: preprocessOpts,
        enable_formula: enableFormula,
        auto_split_if_fullpage: true,
      });
      if (res.auto_split_applied) {
        message.success(`检测到整页多题，已自动按题拆分为 ${res.task_ids.length} 道独立单题并进入逐题校对台`);
      } else {
        message.success(`已投递 ${res.task_ids.length} 道独立单题至异步识别队列，正在进入校对台...`);
      }
      const params = new URLSearchParams({
        taskIds: res.task_ids.join(","),
        subject: activePaper.subject,
      });
      navigate(`/proofread?${params.toString()}`);
    } finally {
      setSubmitting(false);
    }
  };

  const currentPage = activePaper?.pages_json.find((p) => p.page_no === activePageNo) || activePaper?.pages_json[0];

  return (
    <div className="grid grid-cols-1 xl:grid-cols-12 gap-6">
      {/* 左侧栏：上传配置 + 历史试卷列表 */}
      <div className="xl:col-span-4 space-y-5">
        <Card title="1. 上传试卷图片或 PDF" className="shadow-sm border-slate-200">
          <div className="space-y-3 mb-4">
            <div>
              <div className="text-xs text-slate-500 mb-1">试卷学科</div>
              <Select
                className="w-full"
                value={subject}
                onChange={setSubject}
                options={SUBJECT_OPTIONS.map((s) => ({ label: s, value: s }))}
              />
            </div>
            <div>
              <div className="text-xs text-slate-500 mb-1">试卷标题（选填）</div>
              <Input
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder="默认取上传文件名，如：高数期中模拟卷"
              />
            </div>
          </div>

          <Dragger {...uploadProps} disabled={uploading}>
            <p className="ant-upload-drag-icon">
              <InboxOutlined className="text-blue-600" />
            </p>
            <p className="ant-upload-text text-sm font-medium">点击或拖拽试卷文件到此处</p>
            <p className="ant-upload-hint text-xs">
              支持 JPG / PNG / WEBP 及多页 PDF（自动高清拆页，单文件最大 20MB）
            </p>
          </Dragger>
        </Card>

        <Card title={`历史试卷（${papers.length}）`} className="shadow-sm border-slate-200">
          {papers.length === 0 ? (
            <Empty description="暂未上传试卷" image={Empty.PRESENTED_IMAGE_SIMPLE} />
          ) : (
            <List
              size="small"
              dataSource={papers}
              className="max-h-[340px] overflow-y-auto"
              renderItem={(item) => {
                const isSelected = activePaper?.id === item.id;
                return (
                  <List.Item
                    onClick={() => {
                      setActivePaper(item);
                      setActivePageNo(1);
                      setBoxes([]);
                    }}
                    className={`cursor-pointer rounded-lg px-3 transition-colors ${
                      isSelected ? "bg-blue-50 border border-blue-200" : "hover:bg-slate-50"
                    }`}
                    actions={[
                      <Popconfirm
                        key="del"
                        title="确认删除此试卷及关联切题任务？"
                        onConfirm={(e) => {
                          e?.stopPropagation();
                          handleDeletePaper(item.id);
                        }}
                      >
                        <Button
                          type="text"
                          size="small"
                          danger
                          icon={<DeleteOutlined />}
                          onClick={(e) => e.stopPropagation()}
                        />
                      </Popconfirm>,
                    ]}
                  >
                    <List.Item.Meta
                      avatar={
                        item.file_type === "pdf" ? (
                          <FilePdfOutlined className="text-rose-500 text-lg mt-1" />
                        ) : (
                          <FileImageOutlined className="text-blue-500 text-lg mt-1" />
                        )
                      }
                      title={<span className="text-sm font-medium text-slate-800">{item.title}</span>}
                      description={
                        <Space size={4} className="text-xs">
                          <Tag color="blue" className="m-0">
                            {item.subject}
                          </Tag>
                          <span className="text-slate-400">{item.page_count} 页</span>
                        </Space>
                      }
                    />
                  </List.Item>
                );
              }}
            />
          )}
        </Card>
      </div>

      {/* 右侧主画布：预处理选项 + Konva 多框切题 + 批量提交 */}
      <div className="xl:col-span-8 space-y-5">
        <Card
          className="shadow-sm border-slate-200"
          title={
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span>2. 交互式框选切题与预处理配置</span>
              {activePaper && activePaper.page_count > 1 && (
                <Space size="small">
                  <span className="text-xs text-slate-500">PDF 页码切换：</span>
                  {activePaper.pages_json.map((p) => (
                    <Button
                      key={p.page_no}
                      size="small"
                      type={activePageNo === p.page_no ? "primary" : "default"}
                      onClick={() => {
                        setActivePageNo(p.page_no);
                        setBoxes([]);
                      }}
                    >
                      第 {p.page_no} 页
                    </Button>
                  ))}
                </Space>
              )}
            </div>
          }
          extra={
            <Button
              type="primary"
              icon={<RocketOutlined />}
              loading={submitting}
              disabled={!activePaper || boxes.length === 0}
              onClick={handleSubmitOcr}
            >
              提交异步识别（{boxes.length} 题）
            </Button>
          }
        >
          {/* OpenCV 预处理算法开关栏 */}
          <div className="mb-4 flex flex-wrap items-center gap-x-6 gap-y-2 rounded-lg bg-blue-50/60 border border-blue-100 px-4 py-2.5 text-xs text-slate-700">
            <span className="font-semibold text-blue-900">OpenCV 预处理流水线：</span>
            <Space size={6}>
              <Switch
                size="small"
                checked={preprocessOpts.remove_red}
                onChange={(v) => setPreprocessOpts((o) => ({ ...o, remove_red: v }))}
              />
              <span>HSV 去红笔批注</span>
            </Space>
            <Space size={6}>
              <Switch
                size="small"
                checked={preprocessOpts.deshadow}
                onChange={(v) => setPreprocessOpts((o) => ({ ...o, deshadow: v }))}
              />
              <span>LAB 光照去阴影</span>
            </Space>
            <Space size={6}>
              <Switch
                size="small"
                checked={preprocessOpts.deskew}
                onChange={(v) => setPreprocessOpts((o) => ({ ...o, deskew: v }))}
              />
              <span>霍夫倾斜纠偏</span>
            </Space>
            <Space size={6}>
              <Switch size="small" checked={enableFormula} onChange={setEnableFormula} />
              <span>含数学公式增强（可选插件）</span>
            </Space>
          </div>

          {currentPage ? (
            <CropCanvas
              imageUrl={currentPage.img_url}
              boxes={boxes}
              onChange={setBoxes}
              onAutoSegment={handleAutoSegment}
              segmenting={segmenting}
            />
          ) : (
            <div className="py-24">
              <Empty description="请先在左侧上传一张试卷图片或 PDF，即可开始框选切题" />
            </div>
          )}
        </Card>
      </div>
    </div>
  );
};
