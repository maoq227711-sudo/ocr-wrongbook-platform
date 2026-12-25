# ADR-002：采用本地 L2 归一化向量索引实现轻量 RAG 替代重型向量数据库

- **状态**：已采纳（2026-12）
- **决策者**：项目后端与 AI 工程负责人
- **关联代码**：`backend/app/services/vector_index.py`、`backend/app/services/ai_helper.py`、`benchmarks/load_test.py`

## 1. 背景与问题
在错题 AI 辅导与自然语言搜题场景下，系统需要快速召回最相关的考点规则（6 学科 39 类）及用户历史相似错题作为 RAG 上下文。如果直接引入 `PyTorch + Sentence-Transformers + Milvus/FAISS`，存在三个现实痛点：
1. 镜像与依赖体积暴增数 GB，超出 8GB 纯 CPU 开发机承载上限；
2. 模型冷启动耗时数秒至十余秒，影响离线秒启体验；
3. 数学题干包含大量符号与专有公式词，纯通用稠密 Embedding 容易忽略精确符号特征。

## 2. 备选方案对比
| 方案 | 检索延迟 | 内存增量 | 适用规模 |
| :--- | :---: | :---: | :--- |
| **方案 A：PyTorch BGE + Milvus** | 20~80 ms | 1.5~4 GB | 百万级跨语义语料 |
| **方案 B：数据库 `LIKE` 模糊匹配** | 5~20 ms | 0 MB | 仅精确子串，召回极差 |
| **方案 C：jieba + 子线性 TF-IDF + L2 归一化 NumPy 内积（采纳）** | **< 1 ms** | **< 5 MB** | 学科知识库 + 单用户千级错题 |

## 3. 最终决策
实现线程安全 `LocalVectorIndex`：
- 使用中英数公式混合分词器 `_tokenize_mixed` 保留数学算子与中文术语；
- 通过 `TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True, norm="l2")` 预计算 L2 归一化 `float32` 向量矩阵；
- 检索阶段执行单次矩阵点乘 `matrix @ q_vec` 即得精确余弦相似度，叠加同科目加权排序，按 `user_id` 严格隔离用户错题检索范围。

## 4. 实测验证与演进路径
- **实测结果**：100 次检索压测热态 **P95 仅 0.55 ms、P99 仅 0.61 ms**，内存增量 < 5 MB，完全满足 SLO 性能回归门禁（`P95 < 25 ms`）；
- **未来演进**：当平台演进至百万级全校共享题库且需要跨同义词深层语义召回时，仅需保留 `LocalVectorIndex` 外部契约，底层平滑升级为 **PostgreSQL `pgvector`（HNSW 索引）+ ONNX 量化版 BGE + BM25/向量 RRF 混合重排**。
