import { describe, expect, it } from "vitest";
import { isDemoLoginEnabled } from "../pages/LoginPage";

describe("演示一键登录环境开关守卫（P0）", () => {
  it("生产构建默认隐藏演示账号面板（不暴露明文密码一键登录）", () => {
    expect(isDemoLoginEnabled({ DEV: false })).toBe(false);
    expect(isDemoLoginEnabled({ DEV: false, VITE_ENABLE_DEMO_LOGIN: "" })).toBe(false);
    expect(isDemoLoginEnabled({ DEV: false, VITE_ENABLE_DEMO_LOGIN: "false" })).toBe(false);
  });

  it("显式配置 VITE_ENABLE_DEMO_LOGIN=true 时开放演示面板，显式 false 时即使开发模式也隐藏", () => {
    expect(isDemoLoginEnabled({ DEV: false, VITE_ENABLE_DEMO_LOGIN: "true" })).toBe(true);
    expect(isDemoLoginEnabled({ DEV: true, VITE_ENABLE_DEMO_LOGIN: "false" })).toBe(false);
    expect(isDemoLoginEnabled({ DEV: true })).toBe(true);
  });
});
