import { fileURLToPath } from "node:url";
import { defineConfig } from "vitest/config";

export default defineConfig({
  resolve: {
    // the same "@/…" as tsconfig.json's paths
    alias: { "@": fileURLToPath(new URL("./", import.meta.url)) },
  },
  test: {
    setupFiles: ["./tests/setup-env.ts"],
    exclude: ["temp/**", "node_modules/**", ".next/**"],
  },
});
