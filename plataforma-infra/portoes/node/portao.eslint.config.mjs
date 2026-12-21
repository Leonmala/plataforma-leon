// Config de lint aplicada pela regressão a TODAS as pastas Node (protegida por HASH_PORTOES).
// É copiada para a pasta só durante a regressão; o eslint.config.js da pasta é ignorado pelo portão.
import js from "@eslint/js";
import tseslint from "typescript-eslint";

export default tseslint.config(js.configs.recommended, ...tseslint.configs.recommended, {
  ignores: ["node_modules/", "dist/", "portao.*"],
});
