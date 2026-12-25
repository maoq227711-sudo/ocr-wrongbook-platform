# 轻量 OCR 毕业论文对比实验指南

本目录用于采集真实、可复现的轻量 OCR 评测数据，直接支撑毕业论文“系统测试与实验分析”章节及全栈简历量化指标。

## 快速运行

在项目根目录执行：

```powershell
backend\.venv\Scripts\python.exe scripts\generate_demo_papers.py
backend\.venv\Scripts\python.exe benchmarks\run_benchmark.py
```

运行完成后将自动在 `benchmarks/results/` 生成：
- `summary.csv`：方案 A（裸跑 RapidOCR）与方案 B（OpenCV 预处理 + RapidOCR）的模型体积、CPU 耗时、内存峰值与平均 CER 汇总表。
- `detail.csv`：每个场景样张的逐图耗时、置信度与 CER 明细。
- `comparison.png`：高清 200 DPI 中文对比柱状图，可直接插入毕业论文与答辩 PPT。

## 扩充真实手机拍照测试集（推荐论文阶段执行）

将 50～100 张手机实拍试卷错题图放入 `benchmarks/sample_dataset/`，并在 `ground_truth.json` 按相同 JSON 结构补充 `filename`、`scenario`、`subject` 与 `expected_text`，重新运行 `run_benchmark.py` 即可得到大样本实测论文数据。
