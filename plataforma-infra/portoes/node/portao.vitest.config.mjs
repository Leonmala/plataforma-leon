// Config de testes aplicada pela regressão (protegida por HASH_PORTOES). O vitest.config da pasta é ignorado.
import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    include: ["tests/**/*.test.ts"],
    allowOnly: false,
    passWithNoTests: false,
    watch: false,
  },
});
