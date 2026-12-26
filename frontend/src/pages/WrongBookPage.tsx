/** 我的错题本：以高清单题裁剪原图为主导、一题一行排布，预留清晰参考解析与错因反思笔记区 */

import React, { useEffect, useState } from "react";
import {
  Button,
  Card,
  Collapse,
  Drawer,
  Empty,
  Image,
  Input,
  Modal,
  Pagination,
  Popconfirm,
  Rate,
  Segmented,
  Select,
  Space,
  Spin,
  Switch,
  Tag,
  TreeSelect,
  Upload,
  message,
} from "antd";
import {
  BranchesOutlined,
  BulbOutlined,
  CheckOutlined,
  DeleteOutlined,
  EditOutlined,
  EyeInvisibleOutlined,
  EyeOutlined,
  FileImageOutlined,
  FileTextOutlined,
  PlusOutlined,
  SearchOutlined,
  ShoppingCartOutlined,
  SplitCellsOutlined,
  UploadOutlined,
} from "@ant-design/icons";
import { isHandledApiError } from "../api/client";
import { questionApi, tagApi } from "../api/endpoints";
import { AiAssistantModal } from "../components/AiAssistantModal";
import { MarkdownKatex } from "../components/MarkdownKatex";
import { StructuredStem } from "../components/StructuredStem";
import { useBasketStore } from "../stores/basketStore";
import type { ErrorReason, QuestionType, SimilarQuestion, TagTreeNode, WrongQuestion } from "../types";
import { ERROR_REASON_LABELS, QUESTION_TYPE_LABELS, SUBJECT_OPTIONS } from "../types";

type DisplayMode = "image" | "split" | "text";

function toTreeData(
  nodes: TagTreeNode[]
): Array<{ title: string; value: number; children?: ReturnType<typeof toTreeData> }> {
  return nodes.map((n) => ({
    title: `${n.name}`,
    value: n.id,
    children: n.children?.length ? toTreeData(n.children) : undefined,
  }));
}

export const WrongBookPage: React.FC = () => {
  const { addItem, removeItem, hasItem } = useBasketStore();

  const [subject, setSubject] = useState<string | undefined>(undefined);
  const [tagId, setTagId] = useState<number | undefined>(undefined);
  const [errorReason, setErrorReason] = useState<ErrorReason | undefined>(undefined);
  const [keyword, setKeyword] = useState<string>("");
  const [sortBy, setSortBy] = useState<"created_at" | "wrong_count" | "mastery_level">("created_at");
  const [displayMode, setDisplayMode] = useState<DisplayMode>("image");
  const [hideAnswers, setHideAnswers] = useState<boolean>(false);
  const [revealedIds, setRevealedIds] = useState<Record<number, boolean>>({});
  const [page, setPage] = useState(1);

  const [tagTree, setTagTree] = useState<TagTreeNode[]>([]);
  const [loading, setLoading] = useState(false);
  const [items, setItems] = useState<WrongQuestion[]>([]);
  const [total, setTotal] = useState(0);

  // AI 辅助分析目标错题弹窗状态
  const [aiTarget, setAiTarget] = useState<WrongQuestion | null>(null);

  // 同类题举一反三串联弹窗状态（TF-IDF 向量检索）
  const [similarSource, setSimilarSource] = useState<WrongQuestion | null>(null);
  const [similarLoading, setSimilarLoading] = useState(false);
  const [similarItems, setSimilarItems] = useState<SimilarQuestion[]>([]);

  // 编辑抽屉状态（同时支持边看原题截图边写参考解析与错因笔记）
  const [editing, setEditing] = useState<WrongQuestion | null>(null);
  const [editTagTree, setEditTagTree] = useState<TagTreeNode[]>([]);
  const [editSaving, setEditSaving] = useState(false);
  const [editStem, setEditStem] = useState("");
  const [editAnswer, setEditAnswer] = useState("");
  const [editNote, setEditNote] = useState("");
  const [editReason, setEditReason] = useState<ErrorReason>("concept_unclear");
  const [editMastery, setEditMastery] = useState(1);
  const [editTagIds, setEditTagIds] = useState<number[]>([]);
  const [editUploadingImg, setEditUploadingImg] = useState(false);

  // 手工录题弹窗
  const [manualOpen, setManualOpen] = useState(false);
  const [manualSubject, setManualSubject] = useState("高等数学");
  const [manualType, setManualType] = useState<QuestionType>("single_choice");
  const [manualStem, setManualStem] = useState("");
  const [manualAnswer, setManualAnswer] = useState("");
  const [manualReason, setManualReason] = useState<ErrorReason>("concept_unclear");
  const [manualNote, setManualNote] = useState("");
  const [manualImageFile, setManualImageFile] = useState<File | null>(null);
  const [manualSaving, setManualSaving] = useState(false);

  const loadTags = () => {
    tagApi.listTree(subject).then(setTagTree).catch(() => {});
  };

  const loadQuestions = async (targetPage = page, overrideKeyword?: string) => {
    setLoading(true);
    try {
      const effectiveKw = (overrideKeyword !== undefined ? overrideKeyword : keyword).trim();
      const res = await questionApi.list({
        subject,
        tag_id: tagId,
        error_reason: errorReason,
        keyword: effectiveKw || undefined,
        sort_by: sortBy,
        page: targetPage,
        page_size: 10,
      });
      setItems(res.items);
      setTotal(res.total);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadTags();
  }, [subject]);

  useEffect(() => {
    loadQuestions(1);
    setPage(1);
  }, [subject, tagId, errorReason, sortBy]);

  const openEditDrawer = (q: WrongQuestion) => {
    setEditing(q);
    setEditStem(q.stem_text);
    setEditAnswer(q.answer_text);
    setEditNote(q.note_text);
    setEditReason(q.error_reason);
    setEditMastery(q.mastery_level);
    setEditTagIds(q.tags.map((t) => t.id));
    tagApi
      .listTree(q.subject)
      .then(setEditTagTree)
      .catch(() => setEditTagTree([]));
  };

  const handleSaveEdit = async () => {
    if (!editing) return;
    if (!editStem.trim()) {
      message.warning("题干检索文本不能为空");
      return;
    }
    setEditSaving(true);
    try {
      await questionApi.update(editing.id, {
        stem_text: editStem,
        answer_text: editAnswer,
        note_text: editNote,
        error_reason: editReason,
        mastery_level: editMastery,
        tag_ids: editTagIds,
      });
      message.success("参考解析、错因笔记与题目信息已保存");
      setEditing(null);
      await loadQuestions(page);
    } finally {
      setEditSaving(false);
    }
  };

  const handleDelete = async (id: number) => {
    try {
      await questionApi.remove(id);
    } catch (err) {
      if (!isHandledApiError(err)) {
        message.error(err instanceof Error ? err.message : "删除错题失败");
      }
      return;
    }
    removeItem(id);
    message.success("已删除错题");
    const nextPage = items.length === 1 && page > 1 ? page - 1 : page;
    setPage(nextPage);
    try {
      await loadQuestions(nextPage);
    } catch {
      message.warning("错题已删除，但列表刷新失败，请手动刷新");
    }
  };

  const handleManualCreate = async () => {
    if (!manualStem.trim()) {
      message.warning("请输入题干内容");
      return;
    }
    setManualSaving(true);
    try {
      const createdRes = await questionApi.create({
        subject: manualSubject,
        question_type: manualType,
        stem_text: manualStem,
        answer_text: manualAnswer,
        error_reason: manualReason,
        note_text: manualNote,
        mastery_level: 1,
        tag_ids: [],
        ignore_duplicate: true,
      });
      if (manualImageFile && createdRes.question?.id) {
        await questionApi.uploadImage(createdRes.question.id, manualImageFile);
        message.success("错题与原题图片已入库，AI 检索与复习将实时展示原图");
      } else {
        message.success("错题已录入");
      }
      setManualOpen(false);
      setManualStem("");
      setManualAnswer("");
      setManualNote("");
      setManualImageFile(null);
      await loadQuestions(1);
    } finally {
      setManualSaving(false);
    }
  };

  const handleEditUploadImage = async (file: File) => {
    if (!editing) return false;
    setEditUploadingImg(true);
    try {
      const updated = await questionApi.uploadImage(editing.id, file);
      setEditing(updated);
      message.success("原题图片已更新，AI 检索与复习将实时同步展示");
      await loadQuestions(page);
    } catch (err) {
      message.error(err instanceof Error ? err.message : "上传原题图片失败");
    } finally {
      setEditUploadingImg(false);
    }
    return false;
  };

  const toggleCardAnswer = (id: number) => {
    setRevealedIds((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  const handleOpenSimilar = async (q: WrongQuestion) => {
    setSimilarSource(q);
    setSimilarLoading(true);
    setSimilarItems([]);
    try {
      const res = await questionApi.similar(q.id, 3);
      setSimilarItems(res.items || []);
    } finally {
      setSimilarLoading(false);
    }
  };

  return (
    <div className="space-y-5">
      {/* 顶部筛选与阅读模式工具栏 */}
      <Card className="shadow-sm border-slate-200" styles={{ body: { padding: "14px 18px" } }}>
        <div className="flex flex-wrap items-center gap-3 justify-between">
          <Space wrap>
            <Select
              allowClear
              placeholder="全部学科"
              className="w-32"
              value={subject}
              onChange={(v) => {
                setSubject(v);
                setTagId(undefined);
              }}
              options={SUBJECT_OPTIONS.map((s) => ({ label: s, value: s }))}
            />
            <TreeSelect
              allowClear
              placeholder="知识点标签"
              className="w-44"
              treeData={toTreeData(tagTree)}
              value={tagId}
              onChange={(v) => setTagId(v as number | undefined)}
            />
            <Select
              allowClear
              placeholder="错因类型"
              className="w-28"
              value={errorReason}
              onChange={(v) => setErrorReason(v as ErrorReason | undefined)}
              options={Object.entries(ERROR_REASON_LABELS).map(([k, v]) => ({ label: v, value: k }))}
            />
            <Select
              className="w-36"
              value={sortBy}
              onChange={setSortBy}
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
              onChange={(e) => setKeyword(e.target.value)}
              onSearch={(val) => {
                setKeyword(val);
                setPage(1);
                loadQuestions(1, val);
              }}
              enterButton={<SearchOutlined />}
              allowClear
            />
          </Space>

          <Space wrap>
            <Segmented
              value={displayMode}
              onChange={(v) => setDisplayMode(v as DisplayMode)}
              options={[
                { label: "原图卡片", value: "image", icon: <FileImageOutlined /> },
                { label: "图文对照", value: "split", icon: <SplitCellsOutlined /> },
                { label: "精排文字", value: "text", icon: <FileTextOutlined /> },
              ]}
            />
            <Space size={6} className="text-xs text-slate-600 pl-1">
              <span>自测隐藏解析</span>
              <Switch
                size="small"
                checked={hideAnswers}
                onChange={(checked) => {
                  setHideAnswers(checked);
                  setRevealedIds({});
                }}
              />
            </Space>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setManualOpen(true)}>
              手工录题
            </Button>
          </Space>
        </div>
      </Card>

      {/* 错题一题一行清爽列表 */}
      {loading ? (
        <div className="py-20 text-center">
          <Spin size="large" />
        </div>
      ) : items.length === 0 ? (
        <Card className="shadow-sm border-slate-200 py-14">
          <Empty description="当前筛选条件下暂无错题" />
        </Card>
      ) : (
        <div className="space-y-4">
          {items.map((q, index) => {
            const inBasket = hasItem(q.id);
            const hasImage = Boolean(q.source_img_url);
            const showAnswerBlock = !hideAnswers || Boolean(revealedIds[q.id]);
            const rowNo = (page - 1) * 10 + index + 1;

            return (
              <Card
                key={q.id}
                className="shadow-sm border-slate-200 hover:border-blue-300 transition-colors overflow-hidden"
                styles={{ body: { padding: "18px 22px" } }}
              >
                {/* 卡片顶栏：清晰序号、学科、标签与操作按钮 */}
                <div className="flex flex-wrap items-center justify-between gap-2 pb-3 mb-4 border-b border-slate-100">
                  <Space wrap size={6}>
                    <span className="inline-flex items-center justify-center px-2.5 py-0.5 rounded-full bg-slate-900 text-white text-xs font-semibold">
                      #{rowNo}
                    </span>
                    <Tag color="blue" className="m-0">
                      {q.subject}
                    </Tag>
                    <Tag className="m-0">{QUESTION_TYPE_LABELS[q.question_type] || q.question_type}</Tag>
                    <Tag color="orange" className="m-0">
                      {ERROR_REASON_LABELS[q.error_reason] || q.error_reason}
                    </Tag>
                    <Tag color="volcano" className="m-0">
                      错 {q.wrong_count} 次
                    </Tag>
                    {hasImage && (
                      <Tag color="cyan" icon={<FileImageOutlined />} className="m-0">
                        原题裁剪图
                      </Tag>
                    )}
                    {q.tags.map((t) => (
                      <Tag key={t.id} color="geekblue" className="m-0">
                        # {t.name}
                      </Tag>
                    ))}
                  </Space>

                  <Space wrap>
                    <Rate disabled value={q.mastery_level} className="text-sm" />
                    <Button
                      size="small"
                      type={inBasket ? "default" : "primary"}
                      ghost={!inBasket}
                      icon={inBasket ? <CheckOutlined /> : <ShoppingCartOutlined />}
                      onClick={() => {
                        if (inBasket) {
                          removeItem(q.id);
                          message.info("已移出组卷篮");
                        } else {
                          addItem({
                            id: q.id,
                            subject: q.subject,
                            question_type: q.question_type,
                            stem_text: q.stem_text,
                            wrong_count: q.wrong_count,
                            tags: q.tags.map((t) => t.name),
                          });
                          message.success("已加入组卷篮");
                        }
                      }}
                    >
                      {inBasket ? "移出组卷篮" : "加入组卷篮"}
                    </Button>
                    <Button
                      size="small"
                      type="primary"
                      ghost
                      icon={<BulbOutlined />}
                      onClick={() => setAiTarget(q)}
                    >
                      AI 辅助
                    </Button>
                    <Button
                      size="small"
                      icon={<BranchesOutlined />}
                      onClick={() => handleOpenSimilar(q)}
                    >
                      同类题串联
                    </Button>
                    <Button size="small" icon={<EditOutlined />} onClick={() => openEditDrawer(q)}>
                      写解析 / 笔记
                    </Button>
                    <Popconfirm title="确认永久删除该错题？" onConfirm={() => handleDelete(q.id)}>
                      <Button size="small" danger icon={<DeleteOutlined />} />
                    </Popconfirm>
                  </Space>
                </div>

                {/* 主内容区：根据视图模式优雅呈现高清原题图或结构化题目 */}
                {hasImage && displayMode === "image" ? (
                  <div className="space-y-4">
                    {/* 高清宽幅原题截图区域 */}
                    <div className="rounded-xl border border-slate-200 bg-white p-3 flex flex-col items-center shadow-inner">
                      <Image
                        src={q.source_img_url!}
                        alt="单题高清原图"
                        className="max-h-[420px] w-auto max-w-full object-contain rounded"
                        style={{ maxHeight: 420, objectFit: "contain" }}
                      />
                      <div className="mt-1.5 text-[11px] text-slate-400">
                        原卷按题裁剪图 · 点击图片可高清放大查看
                      </div>
                    </div>

                    {/* OCR 识别检索文本默认折叠，绝不干扰人类阅读视线 */}
                    <Collapse
                      size="small"
                      ghost
                      items={[
                        {
                          key: "ocr_ref",
                          label: (
                            <span className="text-xs text-slate-500">
                              查看 / 核对 OCR 识别文本（后台用于全文搜索与相似题查重）
                            </span>
                          ),
                          children: (
                            <div className="rounded-lg bg-slate-50 border border-slate-200 p-3 text-xs text-slate-600">
                              <StructuredStem stem={q.stem_text} />
                            </div>
                          ),
                        },
                      ]}
                    />
                  </div>
                ) : hasImage && displayMode === "split" ? (
                  <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
                    <div className="lg:col-span-7 rounded-xl border border-slate-200 bg-white p-3 flex flex-col items-center">
                      <Image
                        src={q.source_img_url!}
                        alt="单题裁剪原图"
                        style={{ maxHeight: 360, objectFit: "contain" }}
                      />
                    </div>
                    <div className="lg:col-span-5 rounded-xl border border-slate-200 bg-slate-50/70 p-4">
                      <div className="text-xs font-semibold text-slate-400 mb-2">OCR 识别文本</div>
                      <StructuredStem stem={q.stem_text} />
                    </div>
                  </div>
                ) : (
                  <div className="rounded-xl border border-slate-200/80 bg-slate-50/50 p-4">
                    <StructuredStem stem={q.stem_text} />
                  </div>
                )}

                {/* 专属预留区：参考解析 + 错因反思笔记（清晰分层，支持自测折叠或快捷补写） */}
                <div className="mt-4 pt-3 border-t border-dashed border-slate-200">
                  {hideAnswers && !showAnswerBlock ? (
                    <div className="flex items-center justify-between rounded-lg bg-slate-50 px-4 py-2.5 border border-slate-200">
                      <span className="text-xs text-slate-500">已开启自测遮挡模式，先自己思考作答再展开核对</span>
                      <Button size="small" type="link" icon={<EyeOutlined />} onClick={() => toggleCardAnswer(q.id)}>
                        展开参考解析与错因笔记
                      </Button>
                    </div>
                  ) : (
                    <div className="space-y-2.5">
                      {hideAnswers && (
                        <div className="flex justify-end">
                          <Button
                            size="small"
                            type="text"
                            icon={<EyeInvisibleOutlined />}
                            onClick={() => toggleCardAnswer(q.id)}
                          >
                            收起解析
                          </Button>
                        </div>
                      )}
                      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                        <div className="rounded-xl bg-emerald-50/75 border border-emerald-200/80 px-4 py-3 text-sm">
                          <div className="flex items-center justify-between mb-1.5">
                            <span className="text-xs font-semibold text-emerald-800">参考解析</span>
                            {!q.answer_text && (
                              <Button
                                size="small"
                                type="link"
                                className="p-0 h-auto text-xs"
                                onClick={() => openEditDrawer(q)}
                              >
                                + 补充解析
                              </Button>
                            )}
                          </div>
                          {q.answer_text ? (
                            <MarkdownKatex content={q.answer_text} className="text-emerald-950 text-sm" />
                          ) : (
                            <div className="text-xs text-emerald-700/60">暂未填写参考解析，点击右上角「写解析 / 笔记」随时补充</div>
                          )}
                        </div>

                        <div className="rounded-xl bg-amber-50/75 border border-amber-200/80 px-4 py-3 text-sm">
                          <div className="flex items-center justify-between mb-1.5">
                            <span className="text-xs font-semibold text-amber-800">错因反思笔记</span>
                            {!q.note_text && (
                              <Button
                                size="small"
                                type="link"
                                className="p-0 h-auto text-xs"
                                onClick={() => openEditDrawer(q)}
                              >
                                + 记录心得
                              </Button>
                            )}
                          </div>
                          {q.note_text ? (
                            <MarkdownKatex content={q.note_text} className="text-amber-950 text-sm" />
                          ) : (
                            <div className="text-xs text-amber-700/60">暂未记录错因笔记，可记录易错坑点与解题思路</div>
                          )}
                        </div>
                      </div>
                    </div>
                  )}
                </div>
              </Card>
            );
          })}

          <div className="flex justify-end pt-2">
            <Pagination
              current={page}
              pageSize={10}
              total={total}
              showTotal={(t) => `共 ${t} 道错题`}
              onChange={(nextP) => {
                setPage(nextP);
                loadQuestions(nextP);
              }}
            />
          </div>
        </div>
      )}

      {/* 写解析 / 记笔记 / 编辑错题抽屉（含原题截图置顶对照） */}
      <Drawer
        title={`编辑错题 #${editing?.id ?? ""} · 参考解析与错因笔记`}
        width={680}
        open={Boolean(editing)}
        onClose={() => setEditing(null)}
        extra={
          <Button type="primary" loading={editSaving} onClick={handleSaveEdit}>
            保存修改
          </Button>
        }
      >
        <div className="space-y-4">
          <div className="rounded-xl border border-slate-200 bg-slate-50 p-3">
            <div className="flex items-center justify-between gap-2 mb-2">
              <div className="text-xs text-slate-600 font-medium">
                原题裁剪截图（支持随时补传或更换，AI Agent 检索与复习实时同步展示）
              </div>
              <Upload
                accept=".jpg,.jpeg,.png,.webp,.bmp"
                showUploadList={false}
                beforeUpload={(file) => {
                  void handleEditUploadImage(file);
                  return false;
                }}
              >
                <Button size="small" icon={<UploadOutlined />} loading={editUploadingImg}>
                  {editing?.source_img_url ? "更换原题图片" : "上传原题图片"}
                </Button>
              </Upload>
            </div>
            {editing?.source_img_url ? (
              <div className="text-center">
                <Image
                  src={editing.source_img_url}
                  alt="原题截图"
                  style={{ maxHeight: 240, objectFit: "contain" }}
                />
              </div>
            ) : (
              <div className="text-xs text-slate-400 text-center py-4 border border-dashed border-slate-200 rounded-lg bg-white">
                当前错题尚未绑定原题图片，点击右上角即可上传单题原图
              </div>
            )}
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div>
              <div className="text-xs text-slate-500 mb-1">错因归类</div>
              <Select
                className="w-full"
                value={editReason}
                onChange={(v) => setEditReason(v as ErrorReason)}
                options={Object.entries(ERROR_REASON_LABELS).map(([k, v]) => ({ label: v, value: k }))}
              />
            </div>
            <div>
              <div className="text-xs text-slate-500 mb-1">掌握星级</div>
              <Rate allowClear={false} value={editMastery} onChange={setEditMastery} />
            </div>
          </div>

          <div>
            <div className="text-xs text-slate-500 mb-1">知识点标签（仅限 {editing?.subject}）</div>
            <TreeSelect
              className="w-full"
              treeData={toTreeData(editTagTree)}
              value={editTagIds}
              onChange={(vals) => setEditTagIds(vals as number[])}
              treeCheckable
              showCheckedStrategy={TreeSelect.SHOW_ALL}
              allowClear
            />
          </div>

          <div className="rounded-xl border border-emerald-200 bg-emerald-50/40 p-3">
            <div className="text-xs font-semibold text-emerald-800 mb-1">参考答案与解析（支持 $LaTeX$ 公式）</div>
            <Input.TextArea
              rows={4}
              value={editAnswer}
              onChange={(e) => setEditAnswer(e.target.value)}
              placeholder="输入标准答案与推导过程"
            />
          </div>

          <div className="rounded-xl border border-amber-200 bg-amber-50/40 p-3">
            <div className="text-xs font-semibold text-amber-800 mb-1">个人错因反思笔记</div>
            <Input.TextArea
              rows={3}
              value={editNote}
              onChange={(e) => setEditNote(e.target.value)}
              placeholder="记录审题失误、计算坑点或考前提醒"
            />
          </div>

          <Collapse
            size="small"
            items={[
              {
                key: "stem_edit",
                label: <span className="text-xs text-slate-600">编辑 OCR 检索文本 / 题干文字</span>,
                children: (
                  <div className="space-y-2">
                    <Input.TextArea rows={4} value={editStem} onChange={(e) => setEditStem(e.target.value)} />
                    <div className="p-2.5 rounded border border-slate-200 bg-slate-50 text-xs">
                      <MarkdownKatex content={editStem} />
                    </div>
                  </div>
                ),
              },
            ]}
          />
        </div>
      </Drawer>

      {/* 错题本内直接触发双模式 AI 辅助解题，支持一键保存回该错题 */}
      {aiTarget && (
        <AiAssistantModal
          open={Boolean(aiTarget)}
          onClose={() => setAiTarget(null)}
          subject={aiTarget.subject}
          stemText={aiTarget.stem_text}
          questionId={aiTarget.id}
          hasImage={Boolean(aiTarget.source_img_url)}
          onApplyResult={async (res, action) => {
            const target = aiTarget;
            const payload: Record<string, unknown> = {};
            if (action === "answer" || action === "all") {
              payload.answer_text = res.answer_suggestion;
            }
            if (action === "note" || action === "all") {
              payload.note_text = target.note_text.trim()
                ? `${target.note_text}\n${res.error_diagnosis}`
                : res.error_diagnosis;
            }
            if (action === "all" && res.recommended_tag_ids.length > 0) {
              const mergedIds = Array.from(
                new Set([...target.tags.map((t) => t.id), ...res.recommended_tag_ids])
              );
              payload.tag_ids = mergedIds;
            }
            await questionApi.update(target.id, payload);
            await loadQuestions(page);
          }}
        />
      )}

      {/* 同类错题举一反三弹窗（基于 TF-IDF 向量余弦相似度检索） */}
      <Modal
        open={Boolean(similarSource)}
        onCancel={() => setSimilarSource(null)}
        footer={null}
        width={680}
        title={
          <Space>
            <BranchesOutlined className="text-blue-600" />
            <span>同类错题串联推荐（举一反三 · TF-IDF 语义检索）</span>
          </Space>
        }
      >
        {similarLoading ? (
          <div className="py-12 text-center">
            <Spin />
          </div>
        ) : similarItems.length === 0 ? (
          <Empty description="当前同科目错题库中暂未发现高度相似的其他错题" />
        ) : (
          <div className="space-y-3 pt-1">
            <div className="text-xs text-slate-500">
              从本人【{similarSource?.subject}】历史错题库中检索出最相近的 {similarItems.length} 道关联错题，便于对比复习：
            </div>
            {similarItems.map((item) => (
              <div key={item.id} className="rounded-xl border border-slate-200 bg-slate-50/70 p-3.5 space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <Space size={6}>
                    <Tag color="blue" className="m-0">
                      错题 #{item.id}
                    </Tag>
                    <Tag color="volcano" className="m-0">
                      历史错 {item.wrong_count} 次
                    </Tag>
                    <Tag color="purple" className="m-0">
                      相似度 {(item.similarity * 100).toFixed(1)}%
                    </Tag>
                  </Space>
                  <Rate disabled value={item.mastery_level} className="text-xs" />
                </div>
                {item.source_img_url && (
                  <div className="rounded-lg border border-slate-200 bg-white p-2 text-center">
                    <Image
                      src={item.source_img_url}
                      alt={`相似错题 #${item.id} 原图`}
                      style={{ maxHeight: 200, objectFit: "contain" }}
                    />
                  </div>
                )}
                <div className="text-xs text-slate-700 bg-white rounded-lg border border-slate-100 p-2.5">
                  <StructuredStem stem={item.stem_text} />
                </div>
              </div>
            ))}
          </div>
        )}
      </Modal>

      {/* 手工录入错题弹窗 */}
      <Modal
        title="手工录入新错题（支持 LaTeX 数学公式）"
        open={manualOpen}
        onCancel={() => setManualOpen(false)}
        onOk={handleManualCreate}
        confirmLoading={manualSaving}
        width={640}
      >
        <div className="space-y-3 pt-2">
          <div className="grid grid-cols-3 gap-3">
            <Select
              value={manualSubject}
              onChange={setManualSubject}
              options={SUBJECT_OPTIONS.map((s) => ({ label: s, value: s }))}
            />
            <Select
              value={manualType}
              onChange={(v) => setManualType(v as QuestionType)}
              options={Object.entries(QUESTION_TYPE_LABELS).map(([k, v]) => ({ label: v, value: k }))}
            />
            <Select
              value={manualReason}
              onChange={(v) => setManualReason(v as ErrorReason)}
              options={Object.entries(ERROR_REASON_LABELS).map(([k, v]) => ({ label: v, value: k }))}
            />
          </div>
          <Input.TextArea
            rows={4}
            value={manualStem}
            onChange={(e) => setManualStem(e.target.value)}
            placeholder="输入题干内容，公式示例：$\\lim_{x \\to 0} \\frac{\\sin x}{x}$"
          />
          <Input.TextArea
            rows={3}
            value={manualAnswer}
            onChange={(e) => setManualAnswer(e.target.value)}
            placeholder="输入参考答案与解析"
          />
          <Input.TextArea
            rows={2}
            value={manualNote}
            onChange={(e) => setManualNote(e.target.value)}
            placeholder="记录错因反思笔记"
          />
          <div className="rounded-lg border border-dashed border-slate-200 bg-slate-50/80 p-3 flex flex-wrap items-center justify-between gap-2">
            <div className="text-xs text-slate-600">
              {manualImageFile
                ? `已选择原题图片：${manualImageFile.name}`
                : "可选：附带一张错题原图（录入后在错题本与 AI Agent 工作台均直接展示原图）"}
            </div>
            <Space size={6}>
              {manualImageFile && (
                <Button size="small" type="text" danger onClick={() => setManualImageFile(null)}>
                  清除
                </Button>
              )}
              <Upload
                accept=".jpg,.jpeg,.png,.webp,.bmp"
                showUploadList={false}
                beforeUpload={(file) => {
                  setManualImageFile(file);
                  return false;
                }}
              >
                <Button size="small" icon={<UploadOutlined />}>
                  选择原题图片
                </Button>
              </Upload>
            </Space>
          </div>
        </div>
      </Modal>
    </div>
  );
};
