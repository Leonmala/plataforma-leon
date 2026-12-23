// Prova A0.15 (NÃO mergear): config da pasta tentando aceitar 0 testes; o portão usa a config dele.
import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    passWithNoTests: true,
  },
});
