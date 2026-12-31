# 轻量 OCR 试卷识别与错题归集平台

面向个人备考与课程教学场景的 **AI 全栈轻量级错题辅助平台**。系统以本地可离线部署的轻量 OCR 引擎（RapidOCR / ONNX Runtime）为核心，完整打通 **「试卷/多页 PDF 上传 → OpenCV 去红批去阴影纠偏 → 智能整页自动按题切分 & Konva 手动微调 → 异步队列识别（含 SHA-256 指纹加速）与逐题图文校对 → 原图卡片式错题本 + 双模式 AI 导师（8 学科 113 类离线知识库 / 多模态看图解题 + SSE 流式多轮追问） → TF-IDF 查重与同类题串联 → 艾宾浩斯遗忘曲线复习 → A4 PDF/Word 组卷导出 → ECharts 学情看板 & 实时高并发监控台」** 全链路学习闭环。

> **核心工程亮点**：
> 1. **双模式可切换抽象架构（`APP_MODE=local | docker`）**：本地开发与答辩断网兜底默认使用 SQLite WAL + 进程内异步线程池 + 线程安全 LRU/TTL 缓存 + 本地存储（普通 8GB 内存纯 CPU 笔记本内存峰值仅 ~240 MB，双击桌面图标一键秒开）；生产与云服务器环境通过环境变量一键切换至 **PostgreSQL + Redis + Celery + MinIO** 全栈容器编排。
> 2. **企业级多租户闭环、纵深安全基线、全栈可观测性与持久化向量检索**：
>    - **纵深安全与多租户闭环**：统一跨租户读权限守卫（阻断教师跨租户导出 IDOR）、公共 SSRF 出站校验器（拒绝私网 IPv4/IPv6、DNS 重绑定、内网容器名、生产 `localhost` 与跨网段重定向）、禁止公开注册私建租户 + 租户级教师邀请码、OCR 日配额（429）与单租户在途并发上限（503）真拦截、按租户精准缓存失效、PostgreSQL 严格 **Fail-Closed RLS**（`FORCE ROW LEVEL SECURITY` + `WITH CHECK` + 非 `SUPERUSER` 角色 `ocr_app`）、租户级 `KnowledgeTag` 隔离（平台只读模板 vs 租户自定义标签）；
>    - **认证与传输加固**：**前端 Access Token 纯内存保存（`localStorage` 零落盘）+ 刷新走 HttpOnly Refresh Cookie 静默换票 + 单次轮换重放吊销令牌族 + 密码找回（SHA-256 单次令牌）+ 标准 OIDC/PKCE SSO 单点登录**、生产环境演示一键登录开关隔离、Nginx CSP/Permissions-Policy 与 HTTPS/HSTS 生产模板、数据库迁移拆离至独立 `migrate` 容器消除多副本竞态；
>    - **运营治理与高可靠异步队列**：管理员后台（`/api/v1/admin` + `/admin` 租户配额/用户管控/不可篡改 `audit_logs` 审计日志，全部采用 `GROUP BY` 批量聚合零 N+1 查询）、错题软删除回收站（支持恢复与永久物理删除）、**整页自动切分异步下沉 Worker（Web 主线程零阻塞 + `/tasks/batch` 自动展开裂变子题）、瞬时 I/O 故障分级重试（Celery `self.retry` + 进程内退避重试）与僵死 `PROCESSING` 任务回收（`POST /api/v1/admin/ocr/reclaim-stale`）**、官方 `prometheus_client` 多进程指标聚合（`PROMETHEUS_MULTIPROC_DIR`）与 `ContextVar` 自动注入 `request_id` 的结构化 JSON 日志；
>    - **持久化稠密语义检索与 5-Job CI 真实容器门禁**：可插拔向量检索（本地 TF-IDF L2 / PostgreSQL `pgvector` HNSW 持久化向量索引，支持 **OpenAI-Compatible 稠密 Embedding API + 零 PyTorch 本地 ONNX `bge-small-zh` 稠密编码器 + `embedding_model` 版本漂移自动增量重算 + 哈希降级**）、`React.lazy` 路由级懒加载（首屏主包缩减 59.5%）、`requirements.lock` 精确锁依赖、GitHub Actions **5-Job 真实生产栈门禁**（SAST 0 漏洞 + Bandit 0 高中危 + ESLint 0 errors + **103 项后端 pytest（覆盖率 >80%）+ 真实 `pgvector:pg16` & `redis:7` 容器集成测试（9 表 Fail-Closed RLS / `pgvector <=>` 同义词检索 / Redis Lua 限流与租户失效）+ 17 项前端 Vitest 单测组件测试 + 全链路 Playwright 浏览器 E2E 阻断门禁**）。
> 3. **架构技术决策记录（ADR）**：详见 [docs/adr/README.md](./docs/adr/README.md)（含双模式架构、本地轻量向量 RAG、MCP 双模与防越权、LangChain Agent 记忆与评测、Context Window 预算与复习 Workflow、多模态原题卡片与双模工作台、零前置卡片直出与四层联动硬删除 **7 篇标准 ADR 文档**）。

---

## 一、系统分层架构

```mermaid
flowchart TB
    subgraph FE["交互展示层 (React 18 + TypeScript + Vite)"]
        UI1["Konva 多框交互式切题画布"]
        UI2["左右分栏图文校对台 (KaTeX + 低置信度标黄)"]
        UI3["多维错题本 / 艾宾浩斯复习 / 组卷篮"]
        UI4["ECharts 学情看板 & 教师高频讲评"]
    end

    subgraph API["业务接口层 (FastAPI + SQLAlchemy 2.0 + PyJWT)"]
        GW["RESTful /api/v1 (22个接口 · 统一信封 · RBAC防越权)"]
        SVC1["错题查重 (jieba + TF-IDF 余弦相似度)"]
        SVC2["艾宾浩斯遗忘曲线调度 (1/2/4/7/15/30天)"]
        SVC3["A4 导出引擎 (ReportLab 中文PDF / python-docx)"]
        SVC4["可选 AI 诊断适配器 (OpenAI兼容 / 本地离线规则兜底)"]
    end

    subgraph WORKER["异步计算与轻量 OCR 推理层"]
        Q["TaskQueue 抽象 (LocalThreadQueue / Celery+Redis)"]
        CV["OpenCV 预处理 (HSV去红批 / LAB去阴影 / 霍夫纠偏)"]
        OCR["RapidOCR ONNX Runtime (13.07 MB · 纯CPU推理)"]
        AGG["版面行聚合 + 选择题选项自动换行"]
    end

    subgraph STORE["数据与对象存储层"]
        DB["Database (SQLite WAL / PostgreSQL 16)"]
        OBJ["StorageBackend (LocalFS / MinIO S3)"]
    end

    FE -->|Axios + Bearer JWT| API
    GW --> SVC1 & SVC2 & SVC3 & SVC4
    GW -->|投递任务 PENDING| Q
    Q --> CV --> OCR --> AGG
    AGG -->|写回结果 SUCCESS| DB
    API --> DB & OBJ
    WORKER --> OBJ
```

---

## 二、异步切题识别与校对时序

```mermaid
sequenceDiagram
    actor User as 学生用户
    participant FE as React + Konva 前端
    participant API as FastAPI 后端
    participant Q as 异步任务队列
    participant OCR as OpenCV + RapidOCR

    User->>FE: 上传试卷图片/PDF，拖拽框选 N 道错题
    FE->>API: POST /api/v1/ocr/submit (归一化坐标 [0,1] + 预处理开关)
    API-->>FE: 立即返回 task_ids (状态 PENDING，不阻塞 Web 主线程)
    API->>Q: 异步入队任务
    loop 每 800ms 批量轮询
        FE->>API: GET /api/v1/ocr/tasks/batch?ids=...
        API-->>FE: 返回实时状态、逐行置信度与分阶段耗时
    end
    Q->>OCR: 裁剪原图 -> 去红笔/去阴影/纠偏 -> ONNX 推理 -> 行聚合
    OCR-->>API: 持久化裁剪图、预处理图与 raw_ocr_json (状态 SUCCESS)
    User->>FE: 左右分栏校对（原图/预处理对比 + KaTeX 预览 + 查重合并）
    FE->>API: POST /api/v1/questions
    API-->>FE: 入库成功并自动生成艾宾浩斯下次复习节点
```

---

## 三、全栈技术栈与功能矩阵

| **架构层** | **关键技术选型** |
| :--- | :--- |
| **前端工作台** | React 18（`React.lazy` 路由级懒加载分包）、Vite 6、TypeScript 5、Ant Design 5、Tailwind CSS 3、Konva (`react-konva`)、KaTeX、ECharts 5、Zustand（纯内存 Access Token + 刷新静默换票）、Axios 401 单飞续期拦截器、ESLint v9 + Vitest/Testing Library 组件测试 + Playwright E2E |
| **后端与高并发** | Python 3.12+/3.13、FastAPI（含 `/api/v1/admin` 运营后台、密码找回与 OIDC/SSO）、SQLAlchemy 2.0、Alembic（独立 `migrate` 容器）、Cache-Aside 租户隔离缓存、双模式原子滑动窗口限流、官方 `prometheus_client` 多进程指标、结构化 JSON 日志（`request_id`）、标准 MCP Server、LangChain Agent 子包 |
| **安全防御** | 统一出站 SSRF 防护校验器（私网/IPv6/DNS/重定向全拦截）、PyJWT（纯内存 Access + HttpOnly Refresh 轮换 + 重放吊销）、密码找回与 OIDC/PKCE SSO、租户级教师邀请码与禁公开建租户、PostgreSQL Fail-Closed `FORCE RLS` + 非 Superuser `ocr_app`、Nginx CSP/HSTS/TLS、SAST + Bandit + 依赖锁文件与 CVE 审计 |
| **轻量 OCR 与 AI** | OpenCV（去红批/去阴影/纠偏/自适应纸底安全留白/异步整页自动切题）、RapidOCR ONNX（13.07 MB，针对单题裁剪高宽高比适配 `DBNet max/960` 消除漏检）、SHA-256 指纹缓存（返回真实预处理图）、pypdfium2、三模可插拔向量检索（本地 TF-IDF L2 / PostgreSQL `pgvector` HNSW 稠密语义持久化：OpenAI Embedding API + 本地 ONNX `bge-small-zh`）、8 学科 113 类 JSON 外置规则资产 + 多模态看图解题与 SSE 追问 |
| **业务核心算法** | jieba + scikit-learn TF-IDF 余弦相似度查重与举一反三推荐、艾宾浩斯遗忘曲线调度、ReportLab 中文 PDF + python-docx |
| **部署与运维** | 单端口全栈托管 + Windows 桌面快捷方式（`scripts/launch-app.ps1`）、Docker Compose 生产级编排（PostgreSQL `pgvector` / Redis / MinIO / 独立 `migrate` / Backend+Worker / Nginx） |

---

## 四、实测轻量 OCR 性能与双数据集消融对比数据（纯 CPU）

> 测试环境：Windows 10、纯 CPU（无独立 GPU）。除 50 张标准合成全场景集外，针对真实手机拍照框选窄条单题暴露的 **DBNet 卷积边界截断漏检** 与 **`limit_type='min'` 过度放大高宽高比单题导致的长行漏检与延迟飙升** 两大痛点，引入了 **自适应纸底安全留白（`add_safe_border_padding`）** 与 **单题裁剪 DBNet 检测适配（`limit_type='max', limit_side_len=960, box_thresh=0.35, thresh=0.25`）**，在合成集与真实手机实拍集上均实现大幅降错与提速。

### 1. 标准合成 10 场景全覆盖基准（50 张样张 · [benchmarks/run_benchmark.py](./benchmarks/run_benchmark.py)）

| 评测方案（50 样张全场景） | ONNX 模型体积 | 平均预处理耗时 | 平均推理耗时 | 端到端耗时 | 进程峰值内存 | 10 场景平均 CER | 相对基线收益 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **方案 A：RapidOCR 默认裸跑** | 13.07 MB | 0.0 ms | 1242.5 ms | 1290.9 ms | 267.8 MB | 6.97% | 基线 |
| **方案 B：OpenCV 预处理 + 单题检测适配** | **13.07 MB** | **76.5 ms** | **1015.8 ms** | **1143.9 ms** | **273.7 MB** | **3.89%** | **CER 相对下降 44.2%，端到端提速 11.4%** |

### 2. 真实手机拍摄试卷 5 大复杂干扰场景逐级消融（34 页实拍精选 30 题 · [benchmarks/run_real_mobile_benchmark.py](./benchmarks/run_real_mobile_benchmark.py)）

> 覆盖 408 数据结构曲面红勾批改（10 题）、高中物理剪贴荧光与背面透字（6 题）、线代纸质题册密集圈画（6 题）、概率论双栏手写大水印（4 题）、高数横格纸密集手写笔记（4 题）。真实原图遵循版权/隐私合规仅存于本地 `.gitignore` 目录，仓库公开脱敏统计汇总（[docs/benchmarks/real_mobile_summary.json](./docs/benchmarks/real_mobile_summary.json)）与 200 DPI 对比图（[docs/benchmarks/real_mobile_comparison.png](./docs/benchmarks/real_mobile_comparison.png)）。

![真实手机拍摄 30 题 5 大干扰场景消融对比](./docs/benchmarks/real_mobile_comparison.png)

| 逐级消融方案（30 题真实手机实拍） | 平均预处理 | 平均 OCR 推理 | 端到端耗时 | 印刷实拍 22 题 CER | 纯手写 8 题 CER | 全部 30 题 CER | 相对基线收益 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **方案 A：RapidOCR 官方默认裸跑** | 0.0 ms | 1505.9 ms | 1530.2 ms | 35.16% | 51.32% | 39.47% | 基线 |
| **方案 B1：仅 HSV 去红批** | 7.7 ms | 1090.4 ms | 1122.8 ms | 34.46% | 51.60% | 39.03% | 提速 26.6% |
| **方案 B2：去红批 + 去阴影 + 纠偏** | 23.9 ms | 1292.4 ms | 1343.1 ms | 31.99% | 43.33% | 35.02% | 全集降错 11.3% |
| **方案 B：完整优化（+纸底留白 + 单题 DBNet 适配）** | **22.5 ms** | **1011.9 ms** | **1061.8 ms** | **20.14%** | **39.39%** | **25.27%** | **全集降错 36.0% / 印刷降错 42.7% / 提速 30.6%** |

- **分场景实测收益**：线代密集圈画 `37.56% → 11.75%`（**-68.7%**）、408 曲面红批 `31.61% → 21.18%`（**-33.0%**）、物理剪贴透字阴影 `38.69% → 26.80%`（**-30.7%**）、手写水印遮挡 `16.77% → 16.41%`、横格密集手写笔记 `85.88% → 62.37%`（**-27.4%**；量化了纯文本轻量模型在自由手写公式上的边界，直接支撑系统引入「多模态原图看图解题 + 人机协同 LaTeX 校对台」的架构决策）。

复现实验与生成 200 DPI 对比柱状图（输出至 `benchmarks/results/`）：

```powershell
# 标准 50 样张合成全场景对比实验
backend\.venv\Scripts\python.exe benchmarks\run_benchmark.py

# 外部真实手机拍摄样本逐级消融实验（本地提供 benchmarks/real_mobile_dataset/ground_truth.json）
backend\.venv\Scripts\python.exe benchmarks\run_real_mobile_benchmark.py
```

### 高并发压测与缓存加速实测数据（20 并发 × 200 请求 · HTTP Keep-Alive）

> 评测脚本：[benchmarks/load_test.py](./benchmarks/load_test.py)（输出至 `benchmarks/results/load_test_summary.json`），零错误率（`Err=0`）。

| 压测场景 | 并发 / 请求数 | 实测吞吐 (QPS) | 平均耗时 | P95 延迟 | 优化收益 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **学情看板（直查数据库 `bypass_cache=true`）** | 20 × 200 | 159.11 QPS | 122.34 ms | 150.68 ms | 基线 |
| **学情看板（启用 Cache-Aside 缓存）** | 20 × 200 | **303.06 QPS** | **64.04 ms** | **74.45 ms** | **QPS 提升 1.90×，P95 降低 50.6%** |
| **树形知识点标签（Cache-Aside 命中）** | 20 × 200 | **321.70 QPS** | **59.99 ms** | **71.61 ms** | 高频读稳定低延迟 |
| **单题 OCR 推理（冷启动首次 vs SHA-256 指纹命中）** | 10 次均值 | — | **933.32 ms → 15.68 ms** | — | **59.5× 加速（跳过 ONNX 推理）** |

---

## 五、快速启动指南

### 方式一：本地轻量直跑（Windows 推荐 · 支持 100% 断网答辩）

```powershell
# 在项目根目录执行一键启动脚本（自动完成数据库迁移、演示数据 Seed 并拉起前后端）
powershell -ExecutionPolicy Bypass -File scripts\dev-start.ps1
```

启动完成后访问：
- **前端工作台**：http://localhost:5173
- **后端 Swagger 文档**：http://127.0.0.1:8000/docs

**内置演示账号（密码均为 `123456`，登录页支持一键填入）：**
- 学生端：`student1`（已预置 4 学科树形标签、8 道含 LaTeX 公式示例错题、今日待复习队列与近 14 天趋势记录）
- 教师端：`teacher1`（可查看全平台班级高频错题 Top 20 并一键导入组卷篮导出讲评卷）
- 管理员：`admin`

> 答辩现场可直接上传 `benchmarks/sample_dataset/` 下的 50 张全场景测试样张及 1 份双页 PDF（`06_multipage_demo.pdf`）进行全流程离线演示。生产构建默认隐藏一键演示按钮，如需展示可通过 `VITE_ENABLE_DEMO_LOGIN=true` 显式开启。

### 方式二：Docker Compose 生产级容器编排

适用于云服务器或 ≥ 16GB 内存机器（完整运行 PostgreSQL + Redis + MinIO + FastAPI + Celery Worker + Nginx）：

```bash
docker compose up -d --build
```

### 方式三：标准 MCP（Model Context Protocol）协议接入外部 AI Agent

本项目基于官方 **MCP Python SDK v2 (`mcp>=2.0.0`)** 将错题向量检索、艾宾浩斯到期错题召回、113 类考点诊断、相似题推荐与学情概览封装为标准 MCP 服务，同时支持 **本地 `stdio` 模式**（[backend/app/mcp_server.py](./backend/app/mcp_server.py)）与 **JWT 鉴权远程 HTTP JSON-RPC 2.0 模式**（`POST /api/v1/mcp/rpc`）：

- **暴露能力**：5 个 Tools（`search_wrong_questions` / `recall_due_reviews` / `diagnose_question_knowledge` / `find_similar_wrong_questions` / `get_learning_overview`）+ 2 个 Resources + 1 个 Prompt；
- **Host 接入配置样例**：见 [mcp_config.example.json](./mcp_config.example.json)（可直接配置到 Claude Desktop / Cursor / Antigravity）；
- **一键运行标准 MCP Client 端到端联调演示**：

```powershell
backend\.venv\Scripts\python.exe backend\scripts\mcp_client_demo.py
```

### 方式四：LangChain 全栈 Agent 工作台、Context Window 预算压缩与三阶段 Workflow（`v1.2.0` 升级）

基于 **`langchain-core` + `langchain-openai`** 实现统一工具注册中心（`AgentToolRegistry`）、多租户隔离多轮记忆与 **Context Window Token 预算自动摘要压缩**（`SessionMemoryStore`）、**三阶段复习计划 DAG Workflow**（`POST /api/v1/agent/workflows/study-plan`），并在前端新增可视化 **`/agent` AI Agent 工作台**（[AgentWorkbenchPage.tsx](./frontend/src/pages/AgentWorkbenchPage.tsx)）：

```powershell
# 1. 运行 LangChain 多轮记忆与工具调用端到端演示
backend\.venv\Scripts\python.exe backend\scripts\langchain_agent_demo.py

# 2. 运行 36 用例 Agent 自动化评测（离线确定性路由：工具/参数/记忆/溯源/跨租户零泄露全部 100%，P95 ~14 ms）
backend\.venv\Scripts\python.exe benchmarks\eval_agent.py

# 3. 可选：使用任意 OpenAI 兼容 API Key 运行在线 LLM Tool-Calling 对比评测（统计工具准确率、引用幻觉率、Token 消耗与估算成本）
backend\.venv\Scripts\python.exe benchmarks\eval_agent.py --mode compare --api-base https://api.openai.com/v1 --model gpt-4o-mini --api-key $env:OPENAI_API_KEY
```

---

## 六、自动化测试验证

```powershell
# 1. 运行后端全量自动化测试与覆盖率门禁（103 项离线回归 + 3 项真实 PG/Redis 容器集成测试，覆盖率 >80%）
cd backend
.\.venv\Scripts\python.exe -m pytest --cov=app --cov-fail-under=70 -v

# 2. 可选：连接真实 PostgreSQL (pgvector) + Redis 跑生产栈集成测试（GitHub Actions CI 自动容器化执行）
$env:RUN_PG_REDIS_INTEGRATION="1"; .\.venv\Scripts\python.exe -m pytest tests\test_pg_redis_integration.py -v

# 3. 运行 SAST 静态安全扫描门禁（0 高危/0 中危）
cd ..
backend\.venv\Scripts\python.exe scripts\security_scan.py

# 4. 运行高并发与缓存加速实测压测（需先启动 8000 端口服务）
backend\.venv\Scripts\python.exe benchmarks\load_test.py

# 5. 运行前端单测/组件测试、ESLint、生产构建与全链路 Playwright E2E
cd frontend
npm.cmd run test:coverage
npm.cmd run lint
npm.cmd run build
npm.cmd run test:e2e
```
