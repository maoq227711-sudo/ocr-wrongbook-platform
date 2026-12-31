"""Phase 2 自动化测试：OpenCV 预处理、RapidOCR 行聚合、多页 PDF 拆页、异步识别状态机与越权拦截。"""

import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.services.ocr_pipeline import run_ocr_on_bytes
from tests.conftest import register_and_login

DATASET_DIR = Path(__file__).resolve().parents[2] / "benchmarks" / "sample_dataset"


def test_ocr_pipeline_on_five_golden_scenarios() -> None:
    """使用 5 张黄金测试样张直接验证预处理与 RapidOCR 端到端流水线。"""
    expected_keywords = {
        "01_clear_math.png": ["可导", "连续"],
        "02_shadow_ds.png": ["生成树", "有序"],
        "03_tilted_physics.png": ["动量", "守恒"],
        "04_red_annotation.png": ["快速排序", "复杂度"],
        "05_mixed_english_cn.png": ["OCR", "offline"],
    }

    for fname, keywords in expected_keywords.items():
        img_path = DATASET_DIR / fname
        assert img_path.exists(), f"缺少黄金测试样张: {img_path}"

        result = run_ocr_on_bytes(
            page_img_bytes=img_path.read_bytes(),
            crop_box={"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0},
            preprocess_options={"remove_red": True, "deshadow": True, "deskew": True},
            enable_formula=False,
        )

        text = result.raw_ocr_json["text"]
        assert text, f"{fname} 识别结果不应为空"
        assert result.avg_confidence > 0.5, f"{fname} 平均置信度异常过低: {result.avg_confidence}"
        assert result.latency_ms >= result.ocr_ms >= 0
        assert len(result.raw_ocr_json["lines"]) >= 3

        matched = [kw for kw in keywords if kw.lower() in text.lower()]
        assert len(matched) >= 1, f"{fname} 未命中预期关键词 {keywords}，实际识别文本:\n{text}"


def test_paper_upload_multipage_pdf_and_async_ocr_flow(client: TestClient) -> None:
    """验证图片上传、多框异步 OCR 轮询、结果文件预览、多页 PDF 拆页及跨用户 403 越权防护。"""
    stu1_headers = register_and_login(client, "ocr_stu1", role="student")
    stu2_headers = register_and_login(client, "ocr_stu2", role="student")

    # 1. 上传红笔干扰样张
    img_path = DATASET_DIR / "04_red_annotation.png"
    with img_path.open("rb") as f:
        upload_resp = client.post(
            "/api/v1/papers/upload",
            headers=stu1_headers,
            data={"title": "数据结构红批试卷", "subject": "数据结构"},
            files={"file": ("04_red_annotation.png", f, "image/png")},
        )
    assert upload_resp.status_code == 200, upload_resp.text
    paper = upload_resp.json()["data"]
    paper_id = paper["id"]
    assert paper["page_count"] == 1

    # 2. 学生2 尝试越权查看学生1的试卷 -> 403
    forbid_paper = client.get(f"/api/v1/papers/{paper_id}", headers=stu2_headers)
    assert forbid_paper.status_code == 403

    # 3. 批量提交 2 个归一化切题框至异步 OCR 队列
    submit_resp = client.post(
        "/api/v1/ocr/submit",
        headers=stu1_headers,
        json={
            "paper_id": paper_id,
            "page_no": 1,
            "boxes": [
                {"x": 0.04, "y": 0.14, "w": 0.90, "h": 0.34},
                {"x": 0.04, "y": 0.48, "w": 0.90, "h": 0.25},
            ],
            "preprocess_options": {"remove_red": True, "deshadow": True, "deskew": False},
            "enable_formula": False,
        },
    )
    assert submit_resp.status_code == 200, submit_resp.text
    task_ids = submit_resp.json()["data"]["task_ids"]
    assert len(task_ids) == 2

    # 4. 学生2 尝试越权轮询学生1的任务 -> 403
    forbid_task = client.get(f"/api/v1/ocr/tasks/{task_ids[0]}", headers=stu2_headers)
    assert forbid_task.status_code == 403

    # 5. 批量轮询直至 2 个任务全部进入终态 SUCCESS
    ids_param = ",".join(str(i) for i in task_ids)
    final_tasks = []
    deadline = time.time() + 30.0
    while time.time() < deadline:
        batch_resp = client.get("/api/v1/ocr/tasks/batch", params={"ids": ids_param}, headers=stu1_headers)
        assert batch_resp.status_code == 200
        final_tasks = batch_resp.json()["data"]["tasks"]
        if all(t["status"] in {"SUCCESS", "FAILED"} for t in final_tasks):
            break
        time.sleep(0.25)

    assert len(final_tasks) == 2
    for t in final_tasks:
        assert t["status"] == "SUCCESS", f"任务失败: {t.get('error_message')}"
        assert t["raw_ocr_json"]["text"]
        assert t["cropped_img_url"]
        assert t["preprocessed_img_url"]
        # 验证裁剪原图可正常通过文件接口下载
        img_res = client.get(t["cropped_img_url"])
        assert img_res.status_code == 200
        assert len(img_res.content) > 100

    # 6. 验证多页 PDF 自动拆页
    pdf_path = DATASET_DIR / "06_multipage_demo.pdf"
    with pdf_path.open("rb") as f:
        pdf_resp = client.post(
            "/api/v1/papers/upload",
            headers=stu1_headers,
            data={"title": "高等数学双页测试卷", "subject": "高等数学"},
            files={"file": ("06_multipage_demo.pdf", f, "application/pdf")},
        )
    assert pdf_resp.status_code == 200, pdf_resp.text
    pdf_data = pdf_resp.json()["data"]
    assert pdf_data["file_type"] == "pdf"
    assert pdf_data["page_count"] == 2
    assert len(pdf_data["pages_json"]) == 2


def test_auto_segment_and_fullpage_auto_split(client: TestClient) -> None:
    """验证整页自动按题切分接口、全页单框提交自动拆题及校对台多题拆分能力。"""
    stu_headers = register_and_login(client, "seg_stu1", role="student")
    img_path = DATASET_DIR / "01_clear_math.png"
    with img_path.open("rb") as f:
        up = client.post(
            "/api/v1/papers/upload",
            headers=stu_headers,
            data={"title": "高数双题自动切分测试卷", "subject": "高等数学"},
            files={"file": ("01_clear_math.png", f, "image/png")},
        )
    assert up.status_code == 200
    paper_id = up.json()["data"]["id"]

    # 1. 直接调用整页自动按题切分接口 -> 应精准切出 2 道独立题目
    seg_resp = client.post(
        f"/api/v1/papers/{paper_id}/auto-segment",
        headers=stu_headers,
        json={"page_no": 1},
    )
    assert seg_resp.status_code == 200, seg_resp.text
    seg_data = seg_resp.json()["data"]
    assert seg_data["question_count"] == 2
    assert len(seg_data["boxes"]) == 2
    assert "第 1 题" in seg_data["boxes"][0]["label"]
    assert "第 2 题" in seg_data["boxes"][1]["label"]

    # 2. 前端提交 1 个全页大选框时，Web 主线程零阻塞立即返回 auto_split_pending=True，由异步 Worker 后台自动拆成 2 道单题
    submit_full = client.post(
        "/api/v1/ocr/submit",
        headers=stu_headers,
        json={
            "paper_id": paper_id,
            "page_no": 1,
            "boxes": [{"x": 0.02, "y": 0.02, "w": 0.96, "h": 0.96}],
            "auto_split_if_fullpage": True,
        },
    )
    assert submit_full.status_code == 200, submit_full.text
    sub_data = submit_full.json()["data"]
    assert sub_data["auto_split_pending"] is True
    assert len(sub_data["task_ids"]) == 1
    parent_tid = sub_data["task_ids"][0]

    # 轮询 /ocr/tasks/batch，等待后台异步 Worker 完成整页自动切分与 2 道单题识别
    expanded_tasks = []
    for _ in range(80):
        batch = client.get(f"/api/v1/ocr/tasks/batch?ids={parent_tid}", headers=stu_headers)
        assert batch.status_code == 200, batch.text
        expanded_tasks = batch.json()["data"]["tasks"]
        if len(expanded_tasks) == 2 and all(t["status"] == "SUCCESS" for t in expanded_tasks):
            break
        time.sleep(0.25)
    assert len(expanded_tasks) == 2, f"异步 Worker 应自动展开 2 道独立单题，当前状态: {expanded_tasks}"
    assert all(t["status"] == "SUCCESS" for t in expanded_tasks)

