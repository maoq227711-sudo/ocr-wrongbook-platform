import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    globals: true,
    include: ["src/**/*.{test,spec}.{ts,tsx}"],
    exclude: ["e2e/**", "node_modules/**"],
    coverage: {
      provider: "v8",
      reporter: ["text", "json-summary"],
      include: ["src/api/**", "src/stores/**", "src/components/AppLayout.tsx", "src/pages/LoginPage.tsx", "src/pages/TagManagePage.tsx", "src/pages/AdminConsolePage.tsx"],
    },
  },
});
