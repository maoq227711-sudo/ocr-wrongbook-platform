import { expect, test } from "@playwright/test";

const ADMIN_USER = process.env.E2E_ADMIN_USER || "admin";
const ADMIN_PASS = process.env.E2E_ADMIN_PASS || "123456";

test("核心主链路 E2E 冒烟：登录 → 看板 → 错题本与回收站 → 知识点标签 → 运营管理后台 → 性能监控台", async ({
  page,
}) => {
  const pageErrors: string[] = [];
  page.on("pageerror", (err) => pageErrors.push(err.message));

  await page.goto("/login");
  await expect(page.getByText("账号登录")).toBeVisible();

  await page.getByPlaceholder("例如 student1").fill(ADMIN_USER);
  await page.getByPlaceholder("请输入密码").fill(ADMIN_PASS);
  await page.getByRole("button", { name: /立即登录工作台/ }).click();

  await page.waitForURL((url) => !url.pathname.startsWith("/login"), { timeout: 15_000 });
  await expect(page.getByText("学情统计看板")).toBeVisible();

  // P2 安全校验：Access Token 必须纯内存保存，localStorage 不得落盘明文 Token
  const lsToken = await page.evaluate(() => window.localStorage.getItem("ocr_wrongbook_token"));
  expect(lsToken).toBeNull();

  // P2 刷新静默换票：整页刷新后通过 HttpOnly Refresh Cookie 自动恢复会话，不掉回 /login
  await page.reload();
  await expect(page.getByText("学情统计看板")).toBeVisible({ timeout: 15_000 });

  // 1. 错题本与回收站抽屉
  await page.getByText("我的错题本").click();
  await expect(page.getByRole("button", { name: /错题回收站/ })).toBeVisible();
  await page.getByRole("button", { name: /错题回收站/ }).click();
  await expect(page.getByText("错题软删除回收站")).toBeVisible();
  await page.keyboard.press("Escape");

  // 2. 知识点标签管理
  await page.getByText("知识点标签管理").click();
  await expect(page.getByText("学科筛选与知识点维护")).toBeVisible();

  // 3. 管理员专属：运营管理后台
  await page.getByText("运营管理后台").click();
  await expect(page.getByText("平台多租户治理与运营审计后台")).toBeVisible();

  // 4. 管理员专属：系统性能监控
  await page.getByText("系统性能监控").click();
  await expect(page.getByText("系统高并发与全链路观测台")).toBeVisible();

  expect(pageErrors).toEqual([]);
});
