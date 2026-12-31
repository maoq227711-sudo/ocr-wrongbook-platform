# 路线 A：真实容器 CI、四大核心工程硬伤修复与真实样本评测设计文档

> **背景与目标**：在 `v2.0.0` 企业级多租户与安全闭环基础上，集中攻克面试官与毕设答辩最易深挖的 6 项短板——整页自动切分阻塞 Web 线程、`pgvector` 持久化表未接入真实稠密语义 Embedding、Celery 重试被吞掉且缺僵死任务回收、管理端 N+1 查询、CI 缺失真实 PostgreSQL (`pgvector` + RLS) / Redis / Playwright 集成门禁，以及缺乏真实手机拍摄试卷消融数据与在线 LLM Tool-Calling 评测框架。

## 一、总体原则与约束
1. **向后兼容 `APP_MODE=local`**：本地开发与离线演示仍保持 SQLite + 本地线程池 + 本地缓存零外部依赖开箱即用。
2. **数据隐私与版权红线**：用户提供的 34 张真实手机拍摄试卷照片（含水印/教辅实拍）仅存于本地 `benchmarks/real_mobile_dataset/` 并加入 `.gitignore`，严禁入库或推送公开 GitHub；公开仓库仅保留可复现消融脚本与脱敏统计报告。
3. **诚信评测底线**：在线 LLM Agent 评测完整实现 `--mode online` 引擎并用协议级 Mock 验证框架正确性，不伪造任何未实跑的在线模型成绩。

## 二、分模块架构设计

### 2.1 整页自动切分异步化（消除 Web 线程阻塞）
- **现状痛点**：`backend/app/api/v1/ocr.py` 的 `submit_ocr_tasks` 在 HTTP 主线程内同步执行 `auto_segment_questions`（触发整页 RapidOCR 并争抢 `_INFER_LOCK`）。
- **目标架构**：
  1. `submit_ocr_tasks` 检测到单框近似整页（`w >= 0.78 and h >= 0.72`）且 `auto_split_if_fullpage=True` 时，**不再在 HTTP 线程内调用 OCR/切分**，而是在租户配额锁下创建 1 条 `PENDING` 初始任务，在 `crop_box_json` 中标记 `"auto_split_pending": True`，立即入队并返回（响应耗时毫秒级）。
  2. `process_ocr_task` 在后台 Worker 读取到 `auto_split_pending=True` 时异步执行 `auto_segment_questions`：
     - 若检出 `>= 2` 题：在 `acquire_tenant_quota_lock(owner_tid)` 下校验租户剩余日配额与在途队列上限，原地将当前任务更新为第 1 题坐标（清除 `auto_split_pending` 并记录 `split_child_ids`），为其余题目创建新 `OcrTask`（记录 `parent_task_id`）并入队，当前 Worker 紧接着完成第 1 题识别；
     - 若仅检出 1 题或自动切分失败：清除 `auto_split_pending` 并退回整页原框继续 OCR。
  3. `/api/v1/ocr/tasks/batch` 自动向下展开返回已裂变的 `split_child_ids` 任务，[OcrProofreadPage.tsx](../../../frontend/src/pages/OcrProofreadPage.tsx) 轮询时无缝展示全部新裂变子题。

### 2.2 `pgvector` 持久化表打通稠密语义 Embedding
- **数据模型升级（迁移 `20261231_0010`）**：为 `question_embeddings` 新增 `embedding_model VARCHAR(128) NOT NULL DEFAULT 'hash-blake2b-256'` 字段，用于识别编码器版本并自动增量重算过期向量。
- **三模统一持久化编码器（`PersistentEmbeddingEncoder`）**：
  1. `openai`：走经 SSRF 校验的 OpenAI-Compatible `/embeddings` 接口（支持 Matryoshka `dimensions=256`，否则使用确定性正交随机投影 + L2 归一化至 256 维），直接落库 `question_embeddings`（PG 双写 `embedding_vec` 走 HNSW `<=>`）。
  2. `onnx`：轻量本地稠密中文编码器（直接复用已安装的 `onnxruntime` + 轻量内置 WordPiece 分词，零 PyTorch 依赖），加载 `LOCAL_EMBEDDING_ONNX_DIR` 下的 `model.onnx` + `vocab.txt` 生成稠密句向量落库 `pgvector`。
  3. `hash`：零依赖兜底特征哈希（仅在 `EMBEDDING_PROVIDER="auto"` 且无在线 Key/无本地 ONNX 模型时降级），在 `/metrics/system` 和 `stats()` 中显式暴露 `embedding_provider` 与 `embedding_model`。

### 2.3 Celery / Worker 瞬时故障重试策略与僵死任务回收
- **错误分级**：
  - 不可重试业务错误（`ValueError`、`KeyError`、`TypeError`、图像解码失败等）：立即清理孤儿对象并标 `FAILED`。
  - 可重试瞬时 I/O / 存储 / 网络 / 数据库故障（`OSError`、`TimeoutError`、`ConnectionError`、SQLAlchemy `OperationalError`/`DisconnectionError`、`RetryableOcrTaskError`）：清理孤儿对象，若尚未耗尽重试次数则回置 `PENDING` 并向上抛出 `RetryableOcrTaskError`。
- **双队列重试落地**：
  - `_celery_ocr_task(bind=True, max_retries=2)` 捕获 `RetryableOcrTaskError` 调用 `raise self.retry(exc=exc, countdown=3 * (2 ** self.request.retries))`，仅耗尽重试后标 `FAILED`；
  - `LocalThreadQueue` 内置轻量指数退避重试循环（单测可配置 `retry_delay_seconds=0`）。
- **僵死任务回收**：提供 `reclaim_stale_processing_tasks(stale_after_seconds=300)` 将超时卡死的 `PROCESSING` 任务重置回 `PENDING` 并重新入队，同时提供管理员手动巡检端点 `/api/v1/admin/ocr/reclaim-stale`。

### 2.4 管理端消除 N+1 查询与临时测试目录自清理
- `admin_list_tenants` 与 `admin_list_users` 均改用 `GROUP BY` 批量聚合查询（恒定 3~4 条 SQL，不随行数线性增长），新增 SQLAlchemy 引擎查询计数回归断言。
- 清理 `backend/tests/.tmp_test_data/` 残留文件，并在 `backend/tests/conftest.py` 结束会话时自动清理 `storage/` 临时文件。

### 2.5 真实生产容器栈 CI + Playwright 全链路 E2E
- 新增 `backend/tests/test_pg_redis_integration.py`（环境变量 `RUN_PG_REDIS_INTEGRATION=1` 启用）：在真实 `pgvector/pgvector:pg16` + `redis:7-alpine` 上端到端验证 `postgres_init_app_role.sh` + `migrate.py` 9 表 `FORCE RLS` 强校验、非 Superuser `ocr_app` Fail-Closed 读写隔离、真实 `pgvector <=> ` HNSW 语义排序、真实 Redis `EVALSHA` Lua 限流与租户级缓存失效。
- 扩展 `frontend/e2e/smoke.spec.ts` 覆盖：登录与纯内存刷新续期 → 试卷上传/OCR 校对入库 → 错题本软删与回收站恢复 → Agent 对话问答 → 管理后台/监控台。
- `.github/workflows/ci.yml` 新增 `postgres-redis-integration` 与 `playwright-e2e` 两个阻断 Job。

### 2.6 真实手机拍摄试卷消融实验与在线 LLM Agent Eval 框架
- 新增 `benchmarks/run_real_mobile_benchmark.py`，对本地 `benchmarks/real_mobile_dataset/` 中从 34 张真实照片裁剪精标的 30 道跨学科真题跑「RapidOCR 裸跑 vs OpenCV 去红批/去阴影/纠偏 + RapidOCR」消融实验，按 5 大真实场景输出详细 CER 与对比图，结果摘要写入 `README.md`。
- 扩展 `benchmarks/eval_agent.py` 支持 `--mode offline | online | compare`，新增在线 LLM Tool-Calling 评测器（工具准确率、参数准确率、幻觉/未溯源率、越权零泄露、P95 延迟、Prompt/Completion Token 与估算成本统计）及协议级 Mock 自动化回归测试。
