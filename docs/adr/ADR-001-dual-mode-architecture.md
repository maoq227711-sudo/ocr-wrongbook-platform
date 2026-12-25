# ADR-001：采用双模式可切换抽象架构（`APP_MODE=local | docker`）

- **状态**：已采纳（2026-12）
- **决策者**：项目后端架构负责人
- **关联代码**：`backend/app/infra/storage.py`、`backend/app/infra/task_queue.py`、`backend/app/infra/cache.py`、`docker-compose.yml`

## 1. 背景与约束
系统需要同时满足两类截然不同的运行环境：
1. **个人端与离线演示环境**：普通 8GB 内存纯 CPU 笔记本，无独立 GPU、无 Docker/Redis/PostgreSQL 常驻服务，要求零外部依赖秒启且断网稳定运行；
2. **多用户生产与云服务器环境**：需要持久化关系库并发写、独立对象存储、分布式异步任务队列与多实例共享缓存。

## 2. 备选方案对比
| 方案 | 优点 | 缺点 |
| :--- | :--- | :--- |
| **方案 A：仅强绑定 Docker 全家桶** | 生产结构标准 | 8GB 开发机内存直接吃满卡顿，无法离线单机秒启演示 |
| **方案 B：仅写死 SQLite + 本地文件** | 开发极简 | 无法水平扩展，不具备企业级生产部署演进能力 |
| **方案 C：抽象基础设施接口 + 环境变量双模切换（采纳）** | 业务层代码零侵入，单机轻量与生产容器兼得 | 需要前期定义统一抽象基类并保障 SQLite/PostgreSQL 迁移兼容 |

## 3. 最终决策
基于依赖倒置原则抽象 4 个基础设施适配层：
- **数据库层**：统一通过 SQLAlchemy 2.0 + Alembic 管理 7 张表结构（`local` 启用 SQLite `PRAGMA journal_mode=WAL` + `busy_timeout=5000`；`docker` 切 PostgreSQL 16）；
- **存储层（`StorageBackend`）**：`LocalStorageBackend` ↔ `MinioStorageBackend`；
- **异步队列层（`TaskQueue`）**：`LocalThreadQueue`（优雅停机）↔ `CeleryQueue`（Redis Broker）；
- **缓存层（`CacheBackend`）**：手写线程安全 `LocalTTLCache`（`OrderedDict + RLock`）↔ `RedisCacheBackend`（`scan_iter` 分批前缀失效，异常降级回源）。

## 4. 权衡与实测后果
- **收益**：本机 8GB 笔记本单端口托管实测常驻内存仅 **197.8 MB**（ONNX 峰值 240.6 MB）；Cache-Aside 缓存使单进程 20 并发学情看板吞吐由 159 QPS 提升至 **272~303 QPS（最高 1.90×）**、P95 延迟降低 **39%~50.6%**；
- **代价与约束**：Alembic 迁移需严格规避数据库方言差异（如布尔默认值统一用 `sa.false()` 替代 `sa.text("0")`），且多实例水平扩展时必须将 `CACHE_BACKEND` 与 `QUEUE_BACKEND` 切至 Redis/Celery。
