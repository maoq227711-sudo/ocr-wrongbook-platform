import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect, test } from "@playwright/test";

const CURRENT_DIR = path.dirname(fileURLToPath(import.meta.url));
const STUDENT_USER = process.env.E2E_STUDENT_USER || "student1";
const STUDENT_PASS = process.env.E2E_STUDENT_PASS || "123456";
const ADMIN_USER = process.env.E2E_ADMIN_USER || "admin";
const ADMIN_PASS = process.env.E2E_ADMIN_PASS || "123456";
const SAMPLE_PAPER_PATH = path.resolve(CURRENT_DIR, "../../benchmarks/sample_dataset/01_clear_math.png");

test("全链路核心业务 E2E：纯内存认证刷新 → 试卷上传与异步 OCR 校对入库 → AI Agent 问答 → 错题本回收站 → 管理与监控台", async ({
  page,
}) => {
  const pageErrors: string[] = [];
  page.on("pageerror", (err) => pageErrors.push(err.message));

  // 1. 学生端登录与 P2 纯内存 Token + 刷新静默换票校验
  await page.goto("/login");
  await expect(page.getByText("账号登录")).toBeVisible();

  await page.getByPlaceholder("例如 student1").fill(STUDENT_USER);
  await page.getByPlaceholder("请输入密码").fill(STUDENT_PASS);
  await page.getByRole("button", { name: /立即登录工作台/ }).click();

  await page.waitForURL((url) => !url.pathname.startsWith("/login"), { timeout: 15_000 });
  await expect(page.getByText("学情统计看板")).toBeVisible();

  // Access Token 必须纯内存保存，localStorage 不得落盘明文 Token
  const lsToken = await page.evaluate(() => window.localStorage.getItem("ocr_wrongbook_token"));
  expect(lsToken).toBeNull();

  // 整页刷新后通过 HttpOnly Refresh Cookie 静默恢复会话，不掉回 /login
  await page.reload();
  await expect(page.getByText("学情统计看板")).toBeVisible({ timeout: 15_000 });

  // 2. 核心链路：试卷上传 → 整页单框异步拆题识别 → OCR 图文校对台入库
  await page.getByText("试卷上传与切题").click();
  await expect(page.getByText("1. 上传试卷图片或 PDF")).toBeVisible();

  await page.locator('input[type="file"]').setInputFiles(SAMPLE_PAPER_PATH);
  await expect(page.getByRole("button", { name: /整页单框/ })).toBeVisible({ timeout: 15_000 });
  await page.getByRole("button", { name: /整页单框/ }).click();
  await page.getByRole("button", { name: /提交异步识别/ }).click();

  await page.waitForURL(/\/proofread/, { timeout: 15_000 });
  // 等待异步 Worker 完成整页自动切分与 RapidOCR 推理（出现「保存本题至错题本」按钮）
  const saveQuestionBtn = page.getByRole("button", { name: /保存本题至错题本/ });
  await expect(saveQuestionBtn).toBeVisible({ timeout: 45_000 });
  await saveQuestionBtn.click();

  // 若触发 TF-IDF 相似题查重预警，点击「仍作为全新错题入库」完成入库闭环
  const forceSaveBtn = page.getByRole("button", { name: /仍作为全新错题入库/ });
  try {
    await forceSaveBtn.waitFor({ state: "visible", timeout: 2_500 });
    await forceSaveBtn.click();
  } catch {
    // 未触发查重预警时已直接入库
  }
  await expect(page.getByRole("button", { name: /去错题本查看已入库/ })).toBeVisible({ timeout: 15_000 });

  // 3. 核心链路：AI Agent 工作台多轮问答与原图卡片溯源验证
  await page.getByText("AI Agent 工作台", { exact: true }).click();
  const agentInput = page.locator("input[placeholder*='离线规则模式'], input[placeholder*='在线大模型模式']").first();
  await expect(agentInput).toBeVisible({ timeout: 15_000 });
  await agentInput.fill("把我错题本里最新的那道错题发给我");
  await page.getByRole("button", { name: /发送执行/ }).click();
  await expect(page.getByText(/Trace:/).first()).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText(/HMAC 限时防越权签名/).first()).toBeVisible({ timeout: 15_000 });

  // 4. 错题本与软删除回收站抽屉
  await page.getByText("我的错题本", { exact: true }).click();
  await expect(page.getByRole("button", { name: /错题回收站/ })).toBeVisible({ timeout: 15_000 });
  await page.getByRole("button", { name: /错题回收站/ }).click();
  await expect(page.getByText("错题软删除回收站")).toBeVisible();
  await page.keyboard.press("Escape");

  // 5. 退出并切换管理员登录，验收知识点标签、运营管理后台与系统性能监控台
  await page.getByRole("button", { name: /退出/ }).click();
  await page.waitForURL(/\/login/, { timeout: 15_000 });

  await page.getByPlaceholder("例如 student1").fill(ADMIN_USER);
  await page.getByPlaceholder("请输入密码").fill(ADMIN_PASS);
  await page.getByRole("button", { name: /立即登录工作台/ }).click();
  await page.waitForURL((url) => !url.pathname.startsWith("/login"), { timeout: 15_000 });

  await page.getByText("知识点标签管理", { exact: true }).click();
  await expect(page.getByText("学科筛选与知识点维护")).toBeVisible();

  await page.getByText("运营管理后台", { exact: true }).click();
  await expect(page.getByText("平台多租户治理与运营审计后台")).toBeVisible();

  await page.getByText("系统性能监控", { exact: true }).click();
  await expect(page.getByText("系统高并发与全链路观测台")).toBeVisible();

  expect(pageErrors).toEqual([]);
});
