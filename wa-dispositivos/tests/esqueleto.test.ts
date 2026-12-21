import { expect, it } from "vitest";

import { VERSAO } from "../src/index.js";

it("o pacote exporta a versão", () => {
  expect(VERSAO).toBe("0.0.0");
});
