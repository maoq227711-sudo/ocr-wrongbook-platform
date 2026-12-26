# 轻量 OCR 试卷识别与错题归集平台

面向个人备考与课程教学场景的 **AI 全栈轻量级错题辅助平台**。系统以本地可离线部署的轻量 OCR 引擎（RapidOCR / ONNX Runtime）为核心，完整打通 **「试卷/多页 PDF 上传 → OpenCV 去红批去阴影纠偏 → 智能整页自动按题切分 & Konva 手动微调 → 异步队列识别（含 SHA-256 指纹加速）与逐题图文校对 → 原图卡片式错题本 + 双模式 AI 导师（8 学科 113 类离线知识库 / 多模态看图解题 + SSE 流式多轮追问） → TF-IDF 查重与同类题串联 → 艾宾浩斯遗忘曲线复习 → A4 PDF/Word 组卷导出 → ECharts 学情看板 & 实时高并发监控台」** 全链路学习闭环。

> **核心工程亮点**：
> 1. **双模式可切换抽象架构（`APP_MODE=local | docker`）**：本地开发与答辩断网兜底默认使用 SQLite WAL + 进程内异步线程池 + 线程安全 LRU/TTL 缓存 + 本地存储（普通 8GB 内存纯 CPU 笔记本内存峰值仅 ~240 MB，双击桌面图标一键秒开）；生产与云服务器环境通过环境变量一键切换至 **PostgreSQL + Redis + Celery + MinIO** 全栈容器编排。
> 2. **生产级分布式扩展、纵深安全基线、独立多租户实体、可插拔检索与模块化全栈 Agent 工作台**：内置 Cache-Aside 读写加速、OCR SHA-256 内容指纹缓存（**59.5× 加速**）、双模式分布式滑动窗口限流（Local LRU 防泄漏 / Redis `EVALSHA` 原子 Lua + 受信任代理白名单防 XFF 伪造）、多实例 Redis Agent 会话同步（含全局单调 `op_seq` 墓碑）、标准 Prometheus 0.0.4 `/metrics` 指标端点（自动归并 404 防高基数 OOM）、**独立 `tenants` 租户实体表与外键约束（支持动态配额、停用全链路阻断及可选 PostgreSQL RLS）**、生产弱密钥启动 Fail-Fast 熔断、**短效 Access Token + HttpOnly Refresh Token 单次轮换（重放自动吊销令牌族）+ 独立服务端登出黑名单 + 原子防爆破锁定 + 前端 Axios 401 单飞自动续期**、独立文件签名密钥与租户/用户归属绑定、**可插拔向量检索抽象（默认零依赖 TF-IDF L2 / 可选 OpenAI-Compatible Embedding 稠密语义检索与故障平滑回退）**、**113 类 8 学科外置 JSON 规则资产（Pydantic Schema 校验 + 热重载联动失效）**、**标准 MCP Server（官方 SDK v2，stdio + JWT HTTP JSON-RPC 双模）**、**模块化 LangChain Agent 子包（`services/agent/` 5 模块 + 前端 `components/agent/` & `components/wrongbook/` 组件化拆分）**、非 root 多 Worker Docker 容器、GitHub Actions 全栈门禁（SAST 100 源文件 0 漏洞 + Bandit 0 高中危 + pip-audit + ESLint 0 errors + **66 项后端 pytest + 9 项前端 Vitest 单元测试**）。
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
| **前端工作台** | React 18、Vite 6、TypeScript 5、Ant Design 5、Tailwind CSS 3、Konva (`react-konva`)、KaTeX、ECharts 5、Zustand、Axios 401 单飞续期拦截器、ESLint v9 + Vitest 单元测试 |
| **后端与高并发** | Python 3.13、FastAPI（47 个 REST/SSE/MCP/Agent/Workflow/Prometheus 接口）、SQLAlchemy 2.0、Alembic、Cache-Aside 双模式缓存（Local LRU+TTL / Redis）、双模式原子滑动窗口限流（Local LRU / Redis Lua）、标准 Prometheus 0.0.4 `/metrics`、标准 MCP Server（官方 SDK v2）、LangChain Core 多模态 Agent（Redis 跨实例记忆同步） |
| **安全防御** | PyJWT（短效 Access + HttpOnly Refresh 单次轮换 + 重放吊销令牌族）、独立认证黑名单与原子防爆破锁定、生产弱密钥启动熔断、独立密钥 HMAC-SHA256 租户/用户绑定文件签名、bcrypt（72B UTF-8 守卫）、RBAC 权限隔离、PDF 防内联 XSS (`nosniff` + `attachment`)、SAST + Bandit + pip-audit / npm audit |
| **轻量 OCR 与 AI** | OpenCV（去红批/去阴影/纠偏/墨迹投影自动切题）、RapidOCR ONNX（13.07 MB）、SHA-256 OCR 指纹缓存、pypdfium2、可插拔检索策略（本地 TF-IDF L2 / 在线 Embedding API）、8 学科 113 类 JSON 外置规则资产（同科硬隔离 + 热重载）+ OpenAI 兼容多模态看图解题与 SSE 追问 |
| **业务核心算法** | jieba + scikit-learn TF-IDF 余弦相似度查重与举一反三推荐、艾宾浩斯遗忘曲线调度、ReportLab 中文 PDF + python-docx |
| **部署与运维** | 单端口全栈托管 + Windows 桌面快捷方式（`scripts/launch-app.ps1`）、Docker Compose 5 容器编排（PostgreSQL / Redis / MinIO / Backend+Worker / Nginx） |

---

## 四、实测轻量 OCR 性能与消融对比数据（纯 CPU）

> 测试环境：Windows 10、AMD Ryzen 5 5500U（纯 CPU 4 线程，无独立 GPU）、8GB 内存；评测脚本：[benchmarks/run_benchmark.py](./benchmarks/run_benchmark.py)（覆盖清晰印刷、台灯阴影、6.5°斜拍倾斜、红笔阅卷批注干扰、中英混排 5 类黄金测试样张）。

| 评测方案 | ONNX 模型体积 | 平均预处理耗时 | 平均推理耗时 | 进程峰值内存 | 全场景平均 CER | 红笔批改干扰场景 CER |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **方案 A：RapidOCR 默认裸跑** | 13.07 MB | 0.0 ms | 1193.2 ms | 232.4 MB | 4.48% | 19.48% |
| **方案 B：OpenCV 预处理 + RapidOCR** | **13.07 MB** | **77.4 ms** | **1218.2 ms** | **240.2 MB** | **1.16%（相对下降 74.1%）** | **2.60%（相对下降 86.7%）** |

复现实验与生成 200 DPI 对比柱状图（输出至 `benchmarks/results/`）：

```powershell
backend\.venv\Scripts\python.exe benchmarks\run_benchmark.py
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

> 答辩现场可直接上传 `benchmarks/sample_dataset/` 下的 5 张黄金测试样张及 1 份双页 PDF（`06_multipage_demo.pdf`）进行全流程离线演示。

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

# 2. 运行 10 用例 Agent 自动化评测（工具选择/参数提取/多轮记忆/溯源 100%，稳态 P95 ~25 ms）
backend\.venv\Scripts\python.exe benchmarks\eval_agent.py
```

---

## 六、自动化测试验证

```powershell
# 1. 运行后端全量自动化测试（46 项：鉴权 RBAC、6 项安全回归、5 场景 OCR、全页切题、缓存一致性、429 限流、SSE 流式追问、MCP 双模联调、LangChain Agent 路由/数量解析/跨科硬隔离/113 类规则库/四层硬删除/记忆压缩/三阶段 Workflow/评测与防越权、导出）
cd backend
.\.venv\Scripts\pytest.exe -v

# 2. 运行 SAST 静态安全扫描门禁（80 个前后端源文件 0 高危/0 中危）
cd ..
backend\.venv\Scripts\python.exe scripts\security_scan.py

# 3. 运行高并发与缓存加速实测压测（需先启动 8000 端口服务）
backend\.venv\Scripts\python.exe benchmarks\load_test.py

# 4. 运行前端 TypeScript 严格类型检查与生产构建
cd frontend
npm.cmd run build
```
