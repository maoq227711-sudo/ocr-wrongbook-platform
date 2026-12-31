# 路线 A 分阶段实施计划（TDD 先红后绿 + 三阶段独立回归）

**Spec:** [2026-12-31-route-a-hardening-and-real-eval-design.md](../specs/2026-12-31-route-a-hardening-and-real-eval-design.md)

## 阶段 1：修复 4 大核心工程硬伤 + 仓库卫生清理
- [ ] **Task 1.1（TDD）**：编写 `backend/tests/test_route_a_hardening.py` 失败测试，覆盖：
  1. `submit_ocr_tasks` 整页提交时 Web 主线程不调用 `auto_segment_questions`，而是异步下沉 Worker 完成切分与子任务裂变（且 `/ocr/tasks/batch` 自动展开返回裂变子题）；
  2. `pgvector` 持久化表接入真实稠密编码器（Mock OpenAI Embedding API 与本地 ONNX 编码器接口）并正确写入 `embedding_model`、跨同义词语义召回与过期模型自动重算；
  3. `process_ocr_task` 区分业务错误（立刻 `FAILED` 不重试）与瞬时 I/O 错误（触发 Celery `self.retry` / LocalThreadQueue 退避重试并在成功后恢复 `SUCCESS`，耗尽重试后标 `FAILED`），以及 `reclaim_stale_processing_tasks` 回收僵死 `PROCESSING` 任务；
  4. `admin_list_tenants` 与 `admin_list_users` SQL 查询次数恒定（消灭 N+1）。
- [ ] **Task 1.2**：实现迁移 `20261231_0010_embedding_model_metadata.py`、升级 `question_embedding.py`、`config.py`、`vector_index.py`。
- [ ] **Task 1.3**：改造 `ocr.py`、`task_queue.py`、`admin.py` 与前端 `OcrProofreadPage.tsx`（轮询无缝感知裂变子任务）。
- [ ] **Task 1.4**：清理 `backend/tests/.tmp_test_data/` 残留文件并在 `conftest.py` 增加自动清理。
- [ ] **Gate 1（阶段 1 独立回归）**：全量 `pytest --cov=app --cov-fail-under=70`、Alembic `0001→0010` 冷启动迁移、SAST、Bandit、前端 lint/test/build，全绿后提交阶段 1 本地节点。

## 阶段 2：CI 真实生产容器集成测试 + Playwright 核心链路 E2E
- [ ] **Task 2.1**：新增 `backend/tests/test_pg_redis_integration.py`（涵盖真实 PG 9 表 Fail-Closed `FORCE RLS`、`pgvector <=> ` HNSW 语义排序、真实 Redis Lua 原子滑动窗口限流与按租户精准缓存失效）。
- [ ] **Task 2.2**：扩展 `frontend/e2e/smoke.spec.ts` 跑通登录/纯内存刷新续期 → 上传试卷 & OCR 校对入库 → 错题本软删与恢复 → Agent 对话问答 → 管理后台/监控台完整核心链路。
- [ ] **Task 2.3**：更新 `.github/workflows/ci.yml` 增加 `postgres-redis-integration`（真实 `pgvector/pgvector:pg16` + `redis:7-alpine` services）与 `playwright-e2e` 两个阻断 Job。
- [ ] **Gate 2（阶段 2 独立回归）**：本地实跑 Playwright 全链路 E2E（独立临时库与端口）、后端全量 pytest、前端 lint/test/build、CI YAML 合法性校验，全绿后提交阶段 2 本地节点。

## 阶段 3：34 张真实手机拍摄试卷消融实验 + 在线 LLM Agent 评测框架 + 独立总审
- [ ] **Task 3.1**：将 `benchmarks/real_mobile_dataset/` 加入 `.gitignore`，归档 34 张真实原图并精选 30 道跨 5 类场景的真实单题裁剪与 Ground Truth 精标，实现 `benchmarks/run_real_mobile_benchmark.py` 跑完整消融实验并输出脱敏统计报告与对比图。
- [ ] **Task 3.2**：扩展 `benchmarks/eval_agent.py` 支持 `--mode online / compare`（含幻觉/溯源率、越权拦截、P95 延迟与 Token/成本核算），补充协议级 Mock 自动化测试。
- [ ] **Task 3.3**：同步更新 `README.md`（区分合成 50 样张集与真实手机 30 题消融集，更新架构亮点与 CI 矩阵说明）。
- [ ] **Task 3.4（独立分支总审）**：派发独立审查子智能体审查整个路线 A 全量 diff，修清所有发现的问题，完成最终全量新鲜回归并本地提交阶段 3。
