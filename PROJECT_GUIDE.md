# 轻量 OCR 试卷识别与错题归集平台 —— AI 全流程工程落地优化规划书（PROJECT_GUIDE）

> **文档定位**：本文件是在原始文档 [轻量OCR试卷识别与错题归集平台_项目全流程规划方案.docx](./轻量OCR试卷识别与错题归集平台_项目全流程规划方案.docx) 基础上，结合**本机真实硬件环境**与 **AI 工程化连续开发规范**深度优化后的**唯一工程执行蓝图（Single Source of Truth）**。
>
> **使用原则**：
> 1. 原始 `.docx` 保持不动，供开题报告、毕业论文与答辩参考；所有代码实现、接口字段、目录结构和验收标准均以本文档为准。
> 2. 任何新对话开始编码前，**必须先完整读取本文档**，严格按第 7 章的 `Phase 0 ~ Phase 6` 顺序推进，禁止擅自更换技术栈或偏离接口契约。

---

## 1. 本机环境基线与核心优化决策

### 1.1 本机硬件与工具实测基线（2026-12-17）

| 检测项 | 本机实测结果 | 工程影响与应对策略 |
| :--- | :--- | :--- |
| 操作系统 | Windows 10 专业版（10.0.19045） | 避开 Celery 原生不支持 Windows、WeasyPrint 依赖 GTK3 的大坑 |
| CPU / 核显 | AMD Ryzen 5 5500U（6核12线程，核显） | 纯 CPU 推理，RapidOCR ONNX 线程数默认设为 `4`（防占满卡顿） |
| 可用内存 | **7.4 GB** | **严禁本机强开 Docker Desktop + 5 容器跑开发**（WSL2 内存会直接撑爆） |
| Python | 3.13.7、3.14.2（已装） | 部分 ML/OCR 依赖在 3.13/3.14 可能缺预编译 wheel；Phase 0 优先检测或通过 `winget` 安装 **Python 3.11/3.12** 建独立 `.venv` |
| Node.js / Git | **未安装**（本机有 `winget`） | Phase 0 通过 `winget` 一键安装 Node.js 20 LTS 与 Git |
| Docker / PG / Redis | **未安装** | 本地开发与答辩默认走「本地轻量直跑模式」；同时完整交付 `docker-compose.yml` 用于论文与云服务器部署 |

### 1.2 相比原方案的 6 项核心工程优化

1. **双模式可切换架构（本地零依赖直跑 + Docker 生产编排）**：
   - 通过环境变量 `APP_MODE=local | docker` 与接口抽象层（`db` / `storage` / `queue`），做到**同一套业务代码两套运行态**。
   - 本地模式用 **SQLite + 进程内异步线程池队列 + 本地文件存储**，内存占用 < 400 MB、Windows 零依赖秒启、天然 100% 断网答辩兜底。
   - 生产/容器模式一键切换 **PostgreSQL + Redis + Celery + MinIO**，完整保留毕业论文架构深度与简历技术栈。
2. **锁定唯一技术栈**：彻底消除原方案中 `React/Vue`、`AntD/shadcn`、`Cropper/Konva`、`SimHash/TF-IDF`、`轮询/SSE` 等多选歧义，防止 AI 跨会话写法不一致。
3. **补全数据库隐性刚需字段**：为多页 PDF 切题、防越权校验、单题原图留存、OCR 分阶段耗时统计（论文实验刚需）补齐关键字段。
4. **补全全栈 RESTful API 契约（22 个端点）**：补齐注册/用户信息、试卷列表/删除、批量任务轮询、预查重、错题改删、标签树 CRUD、教师班级高频错题统计接口。
5. **PDF 中文排版零乱码方案**：放弃 WeasyPrint，改用纯 Python 零系统依赖的 **ReportLab** 自动加载 Windows 系统自带中文字体（`msyh.ttc` / `simsun.ttc`）或内置开源字体。
6. **重构为 AI 可执行 7 阶段剧本（Phase 0 ~ Phase 6）**：每个阶段绑定明确的交付文件、自动化验收命令（`pytest` / `tsc` / `vite build`）与 Git 回滚点。

---

## 2. 锁定全栈技术栈与业务范围边界

### 2.1 唯一锁定技术栈

| 架构层 | 锁定选型 | 关键说明 |
| :--- | :--- | :--- |
| 前端框架 | **React 18 + Vite 5 + TypeScript 5** | 严格开启 TypeScript 类型检查（`tsc --noEmit`） |
| UI 与样式 | **Ant Design 5 + Tailwind CSS 3** | 后台导航、表单、上传、表格用 AntD；布局与细节用 Tailwind |
| 框选切题画布 | **Konva.js + react-konva** | 支持在一张试卷上拖拽绘制多个带编号矩形框、微调边界、删除并归一化为 `[0, 1]` 坐标 |
| 公式与图表 | **KaTeX + ECharts 5** | 题干/解析支持 `$...$` 行内与 `$$...$$` 块级公式实时预览；看板展示 30 天趋势/雷达图/错因饼图 |
| 后端框架 | **Python FastAPI + Uvicorn** | 自动生成 `/docs` Swagger 接口文档；统一同步 Session 写法以兼容 SQLite 与 PostgreSQL |
| ORM 与迁移 | **SQLAlchemy 2.0 + Alembic + Pydantic v2** | 所有模型字段使用 SQLite/PG 兼容类型（JSON 存结构化字段） |
| 身份鉴权 | **PyJWT + passlib[bcrypt]** | Bearer Token（默认有效期 24 小时），支持 `student` / `teacher` / `admin` 三角色 |
| 图像处理与 OCR | **opencv-python-headless + rapidocr-onnxruntime + pypdfium2** | 纯 CPU 离线推理，无 GUI 依赖；支持图片（JPG/PNG）与多页 PDF 拆页 |
| 可选公式增强 | **Pix2Text（独立可插拔插件）** | 默认关闭（`ENABLE_FORMULA_OCR=false`），勾选且本机已装模型时调用，未安装时优雅降级并提示 |
| 文本查重 | **jieba + scikit-learn（TF-IDF + 余弦相似度）** | 同用户同科目入库前清洗题干并比对，阈值 `>= 0.85` 触发相似预警 |
| 文档导出 | **ReportLab（A4 PDF）+ python-docx（Word）** | 支持“空白练习卷”与“含答案解析讲义”两种模式，含页眉、题号与防截断分页 |
| 异步任务与存储 | **Local：`ThreadPoolExecutor(2)` + 本地目录**；**Docker：`Celery + Redis + MinIO`** | 统一状态机：`PENDING -> PROCESSING -> SUCCESS / FAILED`，前端轮询 `GET /api/v1/ocr/tasks/batch` |

### 2.2 范围边界（MVP 必做 + 进阶纳入 + 明确不做）

- **全量落地项（Phase 1 ~ Phase 5 全部完成）**：
  1. 多角色注册/登录/鉴权（学生、教师、管理员）+ 严格防越权校验。
  2. 试卷上传（JPG/PNG/多页 PDF 自动拆页）、OpenCV 预处理（去阴影、纠偏、去红笔批注）、Konva 多框交互式切题。
  3. 轻量 OCR 异步队列识别、行聚合与选择题选项自动换行排版、左右分栏图文对照校对台（低置信度 `< 0.80` 标黄预警 + KaTeX 公式实时渲染）。
  4. 错题库多维筛选（学科、树形知识点标签、题型、错因、掌握度、全文关键词）、TF-IDF 查重与一键合并累加错次。
  5. 艾宾浩斯遗忘曲线调度（1/2/4/7/15 天）与今日复习打卡流。
  6. 组卷篮拖拽排序 + A4 PDF / Word 一键导出（空白卷/解析卷）。
  7. ECharts 学情统计看板 + 教师账号“高频错题 Top 20 讲评卷导出”。
  8. 论文对比实验基准脚本（`benchmarks/`）+ Docker Compose 部署配置 + 断网一键启动脚本。
- **可选插件项**：Pix2Text 复杂公式自动转 LaTeX（保留后端接口开关与前端勾选项，模型体积较大按需安装，未安装时降级走普通 OCR + 手动 KaTeX 编辑）。
- **明确不做项**：社交社区/评论区、商业支付/会员系统、外部题库爬虫、移动端原生 App。

---

## 3. 精确项目目录结构（Monorepo）

```text
轻量OCR试卷识别与错题归集平台/
├── PROJECT_GUIDE.md                    # 本文档（唯一工程执行蓝图）
├── 轻量OCR试卷识别与错题归集平台_项目全流程规划方案.docx  # 原始规划书（只读留存）
├── .gitignore
├── .env.example                        # 环境变量模板（含 local/docker 模式配置）
├── docker-compose.yml                  # 生产/论文 5 容器编排（PG/Redis/MinIO/Backend+Worker/Frontend）
├── scripts/
│   ├── dev-start.ps1                   # Windows 本地一键启动前后端脚本（答辩断网兜底）
│   └── generate_demo_papers.py         # 生成 5 张“黄金测试试卷图”（清晰/阴影/倾斜/红批/公式）
├── data/                               # 运行期本地数据目录（已写入 .gitignore）
│   ├── app.db                          # Local 模式 SQLite 数据库
│   └── storage/                        # Local 模式对象存储（papers / crops / exports）
├── backend/
│   ├── pyproject.toml / requirements.txt
│   ├── alembic.ini
│   ├── alembic/versions/
│   ├── Dockerfile
│   ├── scripts/seed.py                 # 预置演示账号、学科树形标签与示例错题
│   ├── app/
│   │   ├── main.py                     # FastAPI 应用入口、CORS、异常处理、路由挂载
│   │   ├── core/
│   │   │   ├── config.py               # Pydantic Settings 配置（APP_MODE、DB、OCR 参数等）
│   │   │   ├── security.py             # JWT 生成解析、bcrypt 密码哈希、角色依赖注入
│   │   │   └── response.py             # 统一响应信封与业务异常码定义
│   │   ├── infra/
│   │   │   ├── database.py             # SQLAlchemy Engine / SessionLocal（兼容 SQLite & PG）
│   │   │   ├── storage.py              # StorageBackend 抽象 + LocalStorage + MinIOStorage
│   │   │   └── task_queue.py           # TaskQueue 抽象 + LocalThreadQueue + CeleryQueue
│   │   ├── models/                     # 7 张表 ORM 模型（user, paper, ocr_task, question, tag, review）
│   │   ├── schemas/                    # Pydantic 请求/响应 Schema
│   │   ├── services/
│   │   │   ├── image_preprocess.py     # OpenCV 预处理（去阴影、纠偏、HSV 去红笔、归一化）
│   │   │   ├── ocr_pipeline.py         # RapidOCR 推理 + 行聚合/选项排版 + 可选 Pix2Text
│   │   │   ├── dedup_service.py        # 题干清洗 + jieba/TF-IDF 余弦相似度查重
│   │   │   ├── review_service.py       # 艾宾浩斯遗忘曲线调度算法
│   │   │   ├── export_service.py       # ReportLab PDF（中文字体绑定）与 python-docx 导出
│   │   │   └── analytics_service.py    # 个人学情趋势/雷达/错因 + 教师班级高频错题统计
│   │   └── api/v1/
│   │       ├── router.py               # v1 总路由
│   │       ├── auth.py
│   │       ├── papers.py
│   │       ├── ocr.py
│   │       ├── questions.py
│   │       ├── tags.py
│   │       ├── reviews.py
│   │       ├── exports.py
│   │       ├── analytics.py
│   │       └── files.py                # 本地存储受控文件访问与下载接口
│   └── tests/                          # pytest 单元与集成测试套件
├── frontend/
│   ├── package.json
│   ├── tsconfig.json
│   ├── vite.config.ts                  # /api 反向代理到 http://127.0.0.1:8000
│   ├── tailwind.config.js
│   ├── Dockerfile
│   ├── nginx.conf
│   └── src/
│       ├── main.tsx / App.tsx
│       ├── api/                        # Axios 封装（JWT 拦截、统一解包）与按模块 API 方法
│       ├── types/                      # 与后端 Schema 严格对齐的 TS 类型
│       ├── stores/                     # Zustand 状态（authStore、paperBasketStore 组卷篮）
│       ├── components/
│       │   ├── AppLayout.tsx           # 左侧菜单导航 + 顶栏用户信息 + 组卷篮徽标
│       │   ├── CropCanvas.tsx          # Konva 交互式多框切题画布（归一化坐标换算）
│       │   ├── MarkdownKatex.tsx       # Markdown + KaTeX 公式安全渲染组件
│       │   └── ReviewProofreadPane.tsx # 左右分栏图文对照校对台（缩放/框选高亮/低置信度标黄）
│       └── pages/
│           ├── LoginPage.tsx           # 登录与注册页（内置演示账号一键填充按钮）
│           ├── DashboardPage.tsx       # ECharts 学情看板 + 今日待复习入口 + 教师高频错题页签
│           ├── PaperUploadCropPage.tsx # 试卷上传、多页切换、预处理参数开关、框选批量提交
│           ├── OcrProofreadPage.tsx    # 任务队列进度条 + 左右分栏图文校对 + 查重提示入库
│           ├── WrongBookPage.tsx       # 多维检索错题本 + 详情抽屉 + 一键加入组卷篮
│           ├── TodayReviewPage.tsx     # 艾宾浩斯今日待复习沉浸式刷题打卡
│           ├── ExportBasketPage.tsx    # 组卷篮拖拽排序 + PDF/Word 导出配置与下载
│           └── TagManagePage.tsx       # 学科与树形知识点标签管理
└── benchmarks/
    ├── README.md                       # 毕业论文实验操作说明
    ├── run_benchmark.py                # 自动评测 CER、耗时、峰值内存、模型体积，输出 CSV + 图表
    └── sample_dataset/                 # 样例测试图与 ground_truth.json
```

---

## 4. 数据库表结构精确契约（7 张核心表）

> 所有主键统一使用自增整数 `Integer`（SQLite/PG 通用），时间戳统一 `DateTime(timezone=False)` 存 UTC/本地标准时间，JSON 字段使用 `SQLAlchemy.JSON`。

### 4.1 表结构清单

1. **`users`（用户与角色表）**
   - `id` (PK), `username` (String(64), unique, index), `password_hash` (String(255)), `display_name` (String(64)), `role` (String(16): `student` | `teacher` | `admin`, default `student`), `created_at` (DateTime)

2. **`exam_papers`（原始试卷记录表）**
   - `id` (PK), `user_id` (FK -> `users.id`, index), `title` (String(200)), `subject` (String(64), index), `file_url` (String(500)), `file_type` (String(16): `image` | `pdf`), `page_count` (Integer, default 1), `pages_json` (JSON: `[{"page_no": 1, "img_url": "...", "width": 1200, "height": 1600}]`), `status` (String(16): `READY` | `FAILED`), `created_at` (DateTime)
   - 索引：`(user_id, created_at)`

3. **`ocr_tasks`（OCR 异步识别任务表）**
   - `id` (PK), `user_id` (FK -> `users.id`, index，防越权), `paper_id` (FK -> `exam_papers.id`, ondelete CASCADE, index), `page_no` (Integer, default 1), `crop_box_json` (JSON: `{"x": 0.1, "y": 0.2, "w": 0.8, "h": 0.25}`), `preprocess_options_json` (JSON: `{"deshadow": true, "deskew": true, "remove_red": true}`), `formula_enabled` (Boolean, default False), `cropped_img_url` (String(500), nullable), `preprocessed_img_url` (String(500), nullable), `raw_ocr_json` (JSON: `{"text": "...", "lines": [{"text": "...", "confidence": 0.92, "box": [...], "low_confidence": false}]}`), `avg_confidence` (Float, nullable), `status` (String(16): `PENDING` | `PROCESSING` | `SUCCESS` | `FAILED`, index), `error_message` (Text, nullable), `preprocess_ms` (Integer, nullable), `ocr_ms` (Integer, nullable), `latency_ms` (Integer, nullable), `created_at` (DateTime), `updated_at` (DateTime)

4. **`wrong_questions`（错题核心主表）**
   - `id` (PK), `user_id` (FK -> `users.id`, index), `task_id` (FK -> `ocr_tasks.id`, nullable, ondelete SET NULL), `subject` (String(64), index), `question_type` (String(32): `single_choice` | `multi_choice` | `fill_blank` | `short_answer` | `calculation`, default `single_choice`), `stem_text` (Text), `normalized_stem` (Text，清洗后纯文本用于检索与查重), `answer_text` (Text, default `""`), `error_reason` (String(64): `concept_unclear` | `calculation_error` | `misread_question` | `time_insufficient` | `other`, default `concept_unclear`), `note_text` (Text, default `""`), `source_img_url` (String(500), nullable), `mastery_level` (Integer: 1~5, default 1), `wrong_count` (Integer, default 1), `review_stage` (Integer: 0~5, default 0), `next_review_at` (DateTime, index), `created_at` (DateTime), `updated_at` (DateTime)
   - 索引：`(user_id, subject)`, `(user_id, next_review_at)`

5. **`knowledge_tags`（树形知识点标签字典表）**
   - `id` (PK), `subject` (String(64), index), `name` (String(64)), `parent_id` (FK -> `knowledge_tags.id`, nullable, ondelete CASCADE)
   - 唯一约束：`UniqueConstraint("subject", "name", "parent_id")`

6. **`question_tags`（错题与标签多对多关联表）**
   - `question_id` (PK, FK -> `wrong_questions.id`, ondelete CASCADE)
   - `tag_id` (PK, FK -> `knowledge_tags.id`, ondelete CASCADE)

7. **`review_logs`（复习打卡与组卷导出日志表）**
   - `id` (PK), `user_id` (FK -> `users.id`, index), `question_id` (FK -> `wrong_questions.id`, ondelete CASCADE), `result` (String(16): `pass` | `fail`), `review_stage` (Integer), `reviewed_at` (DateTime, index)
   - 索引：`(user_id, reviewed_at)`

### 4.2 预置演示数据规范（`backend/scripts/seed.py`，幂等可重复运行）

- 账号：`student1` / `123456`（学生）、`teacher1` / `123456`（教师）、`admin` / `123456`（管理员）。
- 学科与树形标签：高等数学（极限与连续、导数与微分、不定积分）、大学物理（力学、电磁学）、数据结构（线性表、二叉树、图论）、英语（阅读理解、完形填空）。
- 示例错题：为 `student1` 预置 8 道涵盖不同学科、错因、掌握度及 LaTeX 公式的错题（其中 3 道设为“今日待复习”），确保首次打开看板与复习页即有丰富数据。

---

## 5. RESTful API 完整接口契约（`/api/v1`）

### 5.1 统一协议约定

- **成功响应**：`{"code": 0, "message": "ok", "data": <object | array | null>}`
- **失败响应**：`{"code": <业务错误码>, "message": "<中文可读提示>", "data": null}`
  - `40001` 参数校验错误 / `40101` 未登录或 Token 过期 / `40301` 权限不足或越权访问 / `40401` 资源不存在 / `41301` 文件体积或格式超限 / `50001` 服务端内部错误。
- **鉴权头**：除 `/auth/login`、`/auth/register`、`/health` 及带签名/公开图片预览外，均需 `Authorization: Bearer <access_token>`。
- **数据隔离铁律**：所有 `student` 角色接口查询/修改/删除 `exam_papers`、`ocr_tasks`、`wrong_questions` 时，必须强制校验 `record.user_id == current_user.id`，否则返回 HTTP 403 (`code: 40301`)。

### 5.2 全量 22 个核心端点清单

| 模块 | 方法与路径 | 核心请求参数 | 核心返回 `data` |
| :--- | :--- | :--- | :--- |
| 健康 | `GET /api/v1/health` | 无 | `mode`, `db_ok`, `ocr_ready`, `formula_ocr_available` |
| 认证 | `POST /api/v1/auth/register` | `username, password, display_name, role(默认student)` | `user` |
| 认证 | `POST /api/v1/auth/login` | `username, password` | `access_token, token_type, user` |
| 认证 | `GET /api/v1/auth/me` | Token | `id, username, display_name, role` |
| 试卷 | `POST /api/v1/papers/upload` | `multipart/form-data`: `file`(JPG/PNG/PDF, <=20MB), `title`, `subject` | `paper_id, page_count, pages[{page_no, img_url, width, height}]` |
| 试卷 | `GET /api/v1/papers` | `subject?, page, page_size` | `items, total` |
| 试卷 | `GET /api/v1/papers/{id}` | 路径参数 | 试卷详情及拆页列表与关联 OCR 任务 |
| 试卷 | `DELETE /api/v1/papers/{id}` | 路径参数 | 删除结果（级联清理任务与文件） |
| OCR | `POST /api/v1/ocr/submit` | `paper_id, page_no, boxes[{x,y,w,h}], preprocess_options, enable_formula` | `tasks[{id, status}]`（初始 `PENDING`） |
| OCR | `GET /api/v1/ocr/tasks/{id}` | 路径参数 | 任务状态、裁剪图/预处理图 URL、识别文本、`lines`（含置信度与标黄标记）、耗时 |
| OCR | `GET /api/v1/ocr/tasks/batch` | `ids=1,2,3`（逗号分隔） | 批量任务状态列表（供前端单次轮询） |
| OCR | `POST /api/v1/ocr/tasks/{id}/retry` | 路径参数 | 重新入队后的任务状态 |
| 错题 | `POST /api/v1/questions/check-duplicate` | `subject, stem_text` | `has_duplicate, similar_questions[{id, stem_text, similarity, wrong_count}]` |
| 错题 | `POST /api/v1/questions` | `task_id?, subject, question_type, stem_text, answer_text, error_reason, note_text, tag_ids[], source_img_url?, ignore_duplicate?` | `question, similar_questions[]`（相似度 >= 0.85 且未忽略时返回预警） |
| 错题 | `GET /api/v1/questions` | `subject?, tag_id?, question_type?, error_reason?, mastery_level?, keyword?, page, page_size` | `items, total` |
| 错题 | `PUT /api/v1/questions/{id}` | 可编辑字段 + `tag_ids[]` | 更新后的 `question` |
| 错题 | `DELETE /api/v1/questions/{id}` | 路径参数 | 删除结果 |
| 错题 | `POST /api/v1/questions/{id}/increment-wrong` | `error_reason?, note_text?` | 累加 `wrong_count` 并重置 `review_stage=0` 后的错题 |
| 标签 | `GET /api/v1/tags` | `subject?` | 树形标签列表 `[{id, subject, name, parent_id, children[]}]` |
| 标签 | `POST /api/v1/tags` | `subject, name, parent_id?` | 新建标签 |
| 复习 | `GET /api/v1/reviews/today` | `subject?` | 今日到期复习错题队列（`next_review_at <= now`）及统计数 |
| 复习 | `POST /api/v1/reviews/submit` | `question_id, result("pass"|"fail")` | 更新后的 `mastery_level, review_stage, next_review_at, wrong_count` |
| 导出 | `POST /api/v1/exports/paper` | `title, question_ids[], format("pdf"|"docx"), include_answer, include_note, include_image` | `download_url, filename, question_count` |
| 看板 | `GET /api/v1/analytics/overview` | `days(默认30)` | 总错题数、今日待复习数、30天新增/复习趋势、知识点雷达图、错因分布 |
| 教师 | `GET /api/v1/analytics/class-top-errors` | `subject?, limit(默认20)`（仅 `teacher`/`admin`） | 聚合全平台高频错题 Top N 及对应 `question_ids`（支持一键组卷讲评） |
| 文件 | `GET /api/v1/files/{category}/{filename}` | 路径参数 | 返回图片或导出 PDF/Word 二进制流（严格防路径穿越 `..`） |

---

## 6. 核心算法与论文实验实现规范

### 6.1 轻量 OCR 5 阶段可插拔流水线（`backend/app/services/ocr_pipeline.py`）

1. **坐标还原与裁剪**：按归一化坐标 `(x, y, w, h)` 映射回原图像素坐标并做边界钳位（`clamp`），保存裁剪原图 `cropped_img_url`。
2. **OpenCV 图像预处理**（每步带开关，记录 `preprocess_ms`）：
   - 分辨率归一化：若长边 > `1600px`，等比缩放至 `1600px` 控耗时。
   - **HSV 去除红色手写批注**（`remove_red=True`）：将 BGR 转 HSV，提取低/高色相红色掩码（`H∈[0,10]∪[160,180]`, `S>=60`, `V>=50`），膨胀 1~2px 后用局部背景中值/白底修复，保留黑色印刷文字。
   - **光照去阴影增强**（`deshadow=True`）：基于背景估计除法（`GaussianBlur / medianBlur` 提取光照背景并做 `img / bg * 255` 归一化）+ CLAHE 局部对比度增强。
   - **轻度倾斜纠偏**（`deskew=True`）：利用最小外接矩形/霍夫直线检测 `-15° ~ +15°` 范围内倾斜角并仿射校正。
3. **RapidOCR（ONNX Runtime）三段式推理**（记录 `ocr_ms`）：
   - 单例懒加载 `RapidOCR(intra_op_num_threads=4)`，避免每次任务重复加载模型耗费内存。
   - 输出每行文本框坐标 `box`、文本 `text`、置信度 `confidence`，自动标注 `low_confidence = (confidence < 0.80)`。
4. **版面行聚合与选项排版**：
   - 计算所有文本框中位高度 `median_h`，将 Y 中心距 `<= 0.6 * median_h` 的框归入同一行并按 X 升序拼接。
   - 正则识别选项标记（`(?<!\n)\s*([A-D][\.、．])`）自动换行，清洗孤立多余空格，提升选择题排版可读性。
5. **按需公式增强（可选）**：当 `enable_formula=True` 且环境已安装 `pix2text` 时调用公式识别转写 LaTeX；未安装时保持 RapidOCR 结果并在结果元信息中返回提示，不报错崩溃。

### 6.2 错题查重与艾宾浩斯遗忘曲线

- **文本查重（`dedup_service.py`）**：
  - 清洗函数 `normalize_stem(text)`：去掉开头题号（如 `12.`、`（3）`）、所有中英文标点与空白字符，转小写。
  - 相似度计算：使用 `jieba.lcut` 分词 + `TfidfVectorizer` 计算与当前用户同科目所有历史错题的余弦相似度；若历史题数量极少或词项稀疏，补充 `difflib.SequenceMatcher` 字符相似度兜底（取两者较大值），阈值 `>= 0.85` 判定为疑似重复。
- **艾宾浩斯调度（`review_service.py`）**：
  - 阶段间隔表：`STAGES_DAYS = [1, 2, 4, 7, 15, 30]`。
  - 新错题入库：`review_stage = 0`, `next_review_at = now + 1 day`（同时支持立即加入今日测试或按规则到期）。
  - 打卡 `pass`：`review_stage = min(stage + 1, 5)`，`mastery_level = min(mastery + 1, 5)`，`next_review_at = now + STAGES_DAYS[new_stage]`。
  - 打卡 `fail`：`review_stage = 0`，`mastery_level = max(mastery - 1, 1)`，`wrong_count += 1`，`next_review_at = now + 1 day`。

### 6.3 面向毕业论文的自动化对比实验（`benchmarks/run_benchmark.py`）

- 评测 3 组对照配置：
  - **方案 A**：RapidOCR 裸跑（关闭预处理）
  - **方案 B**：OpenCV 预处理（去阴影 + 去红笔 + 纠偏）+ RapidOCR
  - **方案 C**：预处理 + RapidOCR + 可选公式增强（或高分辨率模式，若已装 Pix2Text）
- 自动输出指标（写入 `benchmarks/results/summary.csv` 并用 `matplotlib` 生成对比柱状图 `benchmarks/results/comparison.png`）：
  - 模型体积（MB）
  - 单题平均处理耗时（ms，拆分为预处理耗时 + 推理耗时）
  - 进程内存峰值占用（MB，通过 `psutil` 真实采集）
  - 字符错误率 CER（%）：基于标准 Levenshtein 编辑距离与 `ground_truth.json` 逐字比对计算。

---

## 7. AI 分阶段工程执行剧本（Phase 0 ~ Phase 6）

> **执行铁律**：AI 必须严格按顺序执行，**每个 Phase 的验收命令全部退出码为 0 后，立即 `git commit` 再进入下一个 Phase**。禁止跨阶段堆积未验证代码。

### Phase 0：本机环境补齐与仓库骨架初始化
- **核心任务**：
  1. 检测并安装缺失依赖：通过 `winget` 安装 **Node.js 20 LTS** 与 **Git**；测试 Python 3.13 下 `rapidocr-onnxruntime`、`opencv-python-headless`、`pypdfium2` 是否有预编译 wheel，若无则安装 **Python 3.11** 并创建 `backend/.venv`。
  2. 创建 Monorepo 目录树、`.gitignore`、`.env.example`、初始化 `git init` 并提交基线。
- **硬性验收命令**：
  - `node -v` (>= 20)、`npm -v`、`git --version`
  - `backend\.venv\Scripts\python.exe -c "import fastapi, sqlalchemy, cv2, rapidocr_onnxruntime, pypdfium2, reportlab, docx, jieba, sklearn; print('ALL_DEPS_OK')"`

### Phase 1：后端基础骨架、7 张数据表与多角色鉴权
- **核心任务**：
  1. 完成 `core/config.py`, `core/security.py`, `core/response.py`, `infra/database.py`, `infra/storage.py`。
  2. 编写全部 7 张表 SQLAlchemy ORM 模型、Alembic 初始迁移脚本、`scripts/seed.py` 演示数据脚本。
  3. 实现 `/health`、`/auth/{register,login,me}`、`/tags` 接口与角色/防越权依赖。
- **硬性验收命令**：
  - `alembic upgrade head` 与 `python scripts/seed.py`（连续执行两次验证幂等）
  - `pytest tests/test_auth_and_tags.py`（覆盖注册、登录、Token 失效 401、角色越权 403、标签树返回）

### Phase 2：OpenCV 预处理 + RapidOCR 异步队列与试卷切题后端
- **核心任务**：
  1. 实现 `services/image_preprocess.py`、`services/ocr_pipeline.py`、`infra/task_queue.py`（含 `LocalThreadQueue` 与 `CeleryQueue` 适配器）。
  2. 实现 `/papers/*`（含 JPG/PNG/PDF 拆页）、`/ocr/*`（提交、单查、批量轮询、重试）、`/files/*` 接口。
  3. 编写 `scripts/generate_demo_papers.py` 生成 5 张覆盖“清晰/阴影/倾斜/红批/公式”的黄金测试试卷图。
- **硬性验收命令**：
  - `pytest tests/test_ocr_pipeline.py`（实测 5 张黄金测试图预处理与识别成功，输出结构化 `lines`、置信度、耗时且不阻塞主线程）

### Phase 3：错题归集、查重、艾宾浩斯复习、PDF/Word 导出与看板后端
- **核心任务**：
  1. 实现 `dedup_service.py`、`review_service.py`、`export_service.py`（绑定中文字体）、`analytics_service.py`。
  2. 实现 `/questions/*`、`/reviews/*`、`/exports/paper`、`/analytics/*` 全部剩余接口。
  3. 编写完整后端集成测试（覆盖全链路业务、跨用户越权防护 403、查重命中 >= 0.85、PDF/Word 字节头与非空校验）。
- **硬性验收命令**：
  - `pytest -v`（后端全部用例 100% 通过）

### Phase 4：前端架构、鉴权与「上传 + Konva 框选切题 + 图文校对台」
- **核心任务**：
  1. 初始化 Vite + React 18 + TS + Tailwind + Ant Design 5 + Konva + KaTeX + Zustand + Axios。
  2. 实现登录/注册页（附演示账号一键填入）、主布局框架、试卷上传与多页切换、`CropCanvas.tsx` 多框归一化框选、批量提交异步识别。
  3. 实现 `ReviewProofreadPane.tsx` 左右分栏校对台（左侧原图缩放+框叠加、右侧 Markdown+KaTeX 实时预览、低置信度 `< 0.80` 标黄预警、查重弹窗提示合并或新建）。
- **硬性验收命令**：
  - `npx tsc --noEmit` 与 `npm run build` 零报错
  - 启动前后端联调验证：上传测试试卷 → 框选 2 题 → 异步识别 → 校对入库全链路通畅

### Phase 5：前端「错题本 + 今日复习 + 组卷篮导出 + ECharts 看板 + 教师端」
- **核心任务**：
  1. 实现 `WrongBookPage`（多维筛选、编辑、删除、加入组卷篮）、`TodayReviewPage`（艾宾浩斯打卡流）、`ExportBasketPage`（排序、勾选空白/解析/附原图、下载 PDF/Word）。
  2. 实现 `DashboardPage`（ECharts 30天趋势图、知识点雷达图、错因饼图；教师登录展示“班级高频错题 Top 20”并支持一键导入组卷篮）与 `TagManagePage`。
- **硬性验收命令**：
  - `npx tsc --noEmit` 与 `npm run build` 零报错
  - 端到端界面走查（学生端全闭环 + 教师端高频错题导出 + PDF 打开验证中文排版清晰无乱码）

### Phase 6：论文对比实验套件、Docker 生产编排与答辩断网一键启动
- **核心任务**：
  1. 实现 `benchmarks/run_benchmark.py`，对黄金测试集运行 A/B 方案实测，生成真实 CER/耗时/内存对比表与柱状图。
  2. 编写生产级 `backend/Dockerfile`、`frontend/Dockerfile`、`frontend/nginx.conf`、`docker-compose.yml`（5 容器编排）。
  3. 编写 Windows 一键启动脚本 `scripts/dev-start.ps1` 与 `README.md`（含断网答辩检查清单与演示步骤）。
- **硬性验收命令**：
  - 运行 `python benchmarks/run_benchmark.py` 生成非空 CSV 与 PNG 图表
  - 运行 `scripts/dev-start.ps1` 一键拉起前后端并通过健康检查与全量回归测试

---

## 8. AI 全栈工程师简历级工程标准（硬性质量红线）

> **背景约束**：本项目不仅是本科毕业设计，更是用户求职 **AI 全栈工程师** 的首个核心简历作品，**严禁按“应付课设的粗糙原型”标准实现**，必须达到可直接开源上 GitHub、经得起面试官代码走查的准生产工程质量：

1. **架构与代码质量**：
   - 后端严格分层（`api -> services -> infra -> models`），禁止在路由层堆砌业务逻辑；所有入参/出参经过 Pydantic v2 强校验；完整中文注释覆盖核心算法与状态机。
   - 前端 TypeScript 严格类型对齐（禁止滥用 `any`），统一 API 错误拦截、Loading 骨架屏/加载态、空状态引导与二次确认交互，UI 视觉达到现代 SaaS 工作台水准，杜绝“简陋课设感”。
   - 必须保持干净规范的 Git 分阶段提交记录（`feat:` / `test:` / `docs:`），并具备覆盖正常流、OCR 边界与防越权安全的 `pytest` 自动化测试。
2. **可量化的硬核数据（支撑简历 STAR 写法）**：
   - 通过 `benchmarks/run_benchmark.py` 产出真实、可复现的 CPU 单题耗时（ms）、内存峰值（MB）与预处理前后 CER 对比数据及图表，确保简历上的每一个数字都真实可查。
3. **AI 全栈能力延伸（可选可插拔 LLM 辅助口）**：
   - 在保持「100% 离线无网络可完整运行」底线的前提下，后端预留轻量可插拔的 `services/ai_helper.py`（标准 OpenAI 兼容协议，默认关闭 `ENABLE_LLM_HELPER=false`）：配置 Key 后可一键触发 **AI 错题解析生成、错因归纳与知识点标签推荐**；未配置时优雅走本地规则，不影响任何核心与答辩功能。
4. **简历级项目文档**：
   - 根目录交付完整 `README.md`，包含项目背景、Mermaid 分层架构图与异步时序图、功能截图占位说明、实测性能对比表、本地一键启动与 Docker 部署说明，方便直接作为 GitHub 作品集链接写入简历。

---

## 9. 后续新窗口「一键开工」提示词模板

当你额度恢复或新开对话窗口准备正式开发时，直接发送下面任一句即可（推荐配合 `Auto` 或 `Turbo` 模式及 `/goal` 命令）：

- **分阶段稳妥推进（最省额度、最推荐）**：
  > 请先阅读根目录的 `PROJECT_GUIDE.md`，严格按照里面的规范执行 **Phase 0 和 Phase 1**。每完成一个 Phase 必须运行对应的验收命令并确认全绿，然后进行 `git commit`，完成后向我汇报结果。
- **全流程自动推进**：
  > `/goal` 请先完整阅读根目录的 `PROJECT_GUIDE.md`，严格按照 Phase 0 到 Phase 6 的顺序完成整个「轻量 OCR 试卷识别与错题归集平台」的全栈开发、测试验证、实验脚本和一键启动脚本，每个阶段必须通过验收命令并 `git commit`。
