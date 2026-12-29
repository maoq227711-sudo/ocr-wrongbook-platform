/** 我的错题本主容器：管理筛选查询、分页状态、组卷篮联动与编辑/录题/AI 辅助浮层编排 */

import React, { useCallback, useEffect, useState } from "react";
import { Button, Card, Drawer, Empty, List, Pagination, Popconfirm, Space, Spin, Tag, message } from "antd";
import { DeleteOutlined, RestOutlined, RollbackOutlined } from "@ant-design/icons";
import { isHandledApiError } from "../api/client";
import { questionApi, tagApi } from "../api/endpoints";
import { AiAssistantModal } from "../components/AiAssistantModal";
import {
  EditQuestionDrawer,
  ManualCreateModal,
  SimilarQuestionsModal,
} from "../components/wrongbook/WrongBookDrawersModals";
import { WrongBookFilterBar, type DisplayMode } from "../components/wrongbook/WrongBookFilterBar";
import { WrongQuestionCard } from "../components/wrongbook/WrongQuestionCard";
import { useBasketStore } from "../stores/basketStore";
import type { ErrorReason, QuestionType, SimilarQuestion, TagTreeNode, WrongQuestion } from "../types";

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

  const [aiTarget, setAiTarget] = useState<WrongQuestion | null>(null);

  const [similarSource, setSimilarSource] = useState<WrongQuestion | null>(null);
  const [similarLoading, setSimilarLoading] = useState(false);
  const [similarItems, setSimilarItems] = useState<SimilarQuestion[]>([]);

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

  const [manualOpen, setManualOpen] = useState(false);
  const [manualSubject, setManualSubject] = useState("高等数学");
  const [manualType, setManualType] = useState<QuestionType>("single_choice");
  const [manualStem, setManualStem] = useState("");
  const [manualAnswer, setManualAnswer] = useState("");
  const [manualReason, setManualReason] = useState<ErrorReason>("concept_unclear");
  const [manualNote, setManualNote] = useState("");
  const [manualImageFile, setManualImageFile] = useState<File | null>(null);
  const [manualSaving, setManualSaving] = useState(false);

  const [trashOpen, setTrashOpen] = useState(false);
  const [trashLoading, setTrashLoading] = useState(false);
  const [trashItems, setTrashItems] = useState<Array<WrongQuestion & { deleted_at?: string | null }>>([]);

  const loadTrash = useCallback(async () => {
    setTrashLoading(true);
    try {
      const res = await questionApi.trash({ page: 1, page_size: 50 });
      setTrashItems(res.items);
    } finally {
      setTrashLoading(false);
    }
  }, []);

  const handleRestore = async (id: number) => {
    await questionApi.restore(id);
    message.success("错题已恢复至错题本");
    await Promise.all([loadTrash(), loadQuestions(page, keyword)]);
  };

  const handlePermanentDelete = async (id: number) => {
    await questionApi.remove(id, true);
    message.success("错题已彻底物理删除");
    await loadTrash();
  };

  const loadQuestions = useCallback(
    async (targetPage: number, effectiveKw: string) => {
      setLoading(true);
      try {
        const res = await questionApi.list({
          subject,
          tag_id: tagId,
          error_reason: errorReason,
          keyword: effectiveKw.trim() || undefined,
          sort_by: sortBy,
          page: targetPage,
          page_size: 10,
        });
        setItems(res.items);
        setTotal(res.total);
      } finally {
        setLoading(false);
      }
    },
    [subject, tagId, errorReason, sortBy]
  );

  useEffect(() => {
    tagApi.listTree(subject).then(setTagTree).catch(() => {});
  }, [subject]);

  useEffect(() => {
    setPage(1);
    void loadQuestions(1, keyword);
    // 关键词仅在显式点击搜索/回车时触发，避免输入过程中频繁发请求
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loadQuestions]);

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
      await loadQuestions(page, keyword);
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
      await loadQuestions(nextPage, keyword);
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
      setPage(1);
      await loadQuestions(1, keyword);
    } finally {
      setManualSaving(false);
    }
  };

  const handleEditUploadImage = async (file: File) => {
    if (!editing) return;
    setEditUploadingImg(true);
    try {
      const updated = await questionApi.uploadImage(editing.id, file);
      setEditing(updated);
      message.success("原题图片已更新，AI 检索与复习将实时同步展示");
      await loadQuestions(page, keyword);
    } catch (err) {
      message.error(err instanceof Error ? err.message : "上传原题图片失败");
    } finally {
      setEditUploadingImg(false);
    }
  };

  const handleToggleBasket = (q: WrongQuestion) => {
    if (hasItem(q.id)) {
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
      <div className="flex justify-end">
        <Button
          size="small"
          icon={<RestOutlined />}
          onClick={() => {
            setTrashOpen(true);
            void loadTrash();
          }}
        >
          错题回收站
        </Button>
      </div>
      <WrongBookFilterBar
        subject={subject}
        tagId={tagId}
        tagTree={tagTree}
        errorReason={errorReason}
        sortBy={sortBy}
        keyword={keyword}
        displayMode={displayMode}
        hideAnswers={hideAnswers}
        onSubjectChange={setSubject}
        onTagIdChange={setTagId}
        onErrorReasonChange={setErrorReason}
        onSortByChange={setSortBy}
        onKeywordChange={setKeyword}
        onSearch={(val) => {
          setKeyword(val);
          setPage(1);
          void loadQuestions(1, val);
        }}
        onDisplayModeChange={setDisplayMode}
        onHideAnswersChange={(checked) => {
          setHideAnswers(checked);
          setRevealedIds({});
        }}
        onOpenManualCreate={() => setManualOpen(true)}
      />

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
          {items.map((q, index) => (
            <WrongQuestionCard
              key={q.id}
              question={q}
              rowNo={(page - 1) * 10 + index + 1}
              displayMode={displayMode}
              inBasket={hasItem(q.id)}
              hideAnswers={hideAnswers}
              revealed={Boolean(revealedIds[q.id])}
              onToggleBasket={handleToggleBasket}
              onOpenAi={setAiTarget}
              onOpenSimilar={handleOpenSimilar}
              onOpenEdit={openEditDrawer}
              onDelete={handleDelete}
              onToggleAnswer={(id) => setRevealedIds((prev) => ({ ...prev, [id]: !prev[id] }))}
            />
          ))}

          <div className="flex justify-end pt-2">
            <Pagination
              current={page}
              pageSize={10}
              total={total}
              showTotal={(t) => `共 ${t} 道错题`}
              onChange={(nextP) => {
                setPage(nextP);
                void loadQuestions(nextP, keyword);
              }}
            />
          </div>
        </div>
      )}

      <EditQuestionDrawer
        editing={editing}
        editTagTree={editTagTree}
        editSaving={editSaving}
        editUploadingImg={editUploadingImg}
        editStem={editStem}
        editAnswer={editAnswer}
        editNote={editNote}
        editReason={editReason}
        editMastery={editMastery}
        editTagIds={editTagIds}
        onClose={() => setEditing(null)}
        onSave={handleSaveEdit}
        onUploadImage={(file) => void handleEditUploadImage(file)}
        onStemChange={setEditStem}
        onAnswerChange={setEditAnswer}
        onNoteChange={setEditNote}
        onReasonChange={setEditReason}
        onMasteryChange={setEditMastery}
        onTagIdsChange={setEditTagIds}
      />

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
              payload.tag_ids = Array.from(
                new Set([...target.tags.map((t) => t.id), ...res.recommended_tag_ids])
              );
            }
            await questionApi.update(target.id, payload);
            await loadQuestions(page, keyword);
          }}
        />
      )}

      <SimilarQuestionsModal
        source={similarSource}
        loading={similarLoading}
        items={similarItems}
        onClose={() => setSimilarSource(null)}
      />

      <ManualCreateModal
        open={manualOpen}
        saving={manualSaving}
        subject={manualSubject}
        questionType={manualType}
        reason={manualReason}
        stem={manualStem}
        answer={manualAnswer}
        note={manualNote}
        imageFile={manualImageFile}
        onCancel={() => setManualOpen(false)}
        onOk={handleManualCreate}
        onSubjectChange={setManualSubject}
        onTypeChange={setManualType}
        onReasonChange={setManualReason}
        onStemChange={setManualStem}
        onAnswerChange={setManualAnswer}
        onNoteChange={setManualNote}
        onImageFileChange={setManualImageFile}
      />

      <Drawer
        title="错题软删除回收站"
        width={560}
        open={trashOpen}
        onClose={() => setTrashOpen(false)}
      >
        <Spin spinning={trashLoading}>
          {trashItems.length === 0 ? (
            <Empty description="回收站为空" />
          ) : (
            <List
              dataSource={trashItems}
              renderItem={(item) => (
                <List.Item
                  actions={[
                    <Button
                      key="restore"
                      size="small"
                      type="link"
                      icon={<RollbackOutlined />}
                      onClick={() => void handleRestore(item.id)}
                    >
                      恢复
                    </Button>,
                    <Popconfirm
                      key="perm"
                      title="彻底删除后不可恢复并清理独占原图，确认继续？"
                      onConfirm={() => void handlePermanentDelete(item.id)}
                    >
                      <Button size="small" type="link" danger icon={<DeleteOutlined />}>
                        永久删除
                      </Button>
                    </Popconfirm>,
                  ]}
                >
                  <List.Item.Meta
                    title={
                      <Space>
                        <Tag color="blue">{item.subject}</Tag>
                        <span className="text-sm">{item.stem_text.slice(0, 60)}</span>
                      </Space>
                    }
                    description={`删除时间：${item.deleted_at || "-"}`}
                  />
                </List.Item>
              )}
            />
          )}
        </Spin>
      </Drawer>
    </div>
  );
};
