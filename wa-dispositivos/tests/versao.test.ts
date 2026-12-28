import { describe, expect, it } from "vitest";
import type { Agent } from "node:http";

import { URL_SW, buscarVersaoWa, extrairVersao, type BaixarTexto } from "../src/arquivador/versao.js";

describe("versão do WhatsApp Web", () => {
  it("extrai a client_revision do sw.js (com e sem aspas escapadas)", () => {
    expect(extrairVersao('self.x={"client_revision":1031234567,"y":1}')).toEqual([2, 3000, 1031234567]);
    expect(extrairVersao('{\\"client_revision\\": 1031234568}')).toEqual([2, 3000, 1031234568]);
  });

  it("sem client_revision -> null", () => {
    expect(extrairVersao("console.log('nada')")).toBeNull();
    expect(extrairVersao("")).toBeNull();
  });

  it("consulta o sw.js usando o agente do proxy recebido", async () => {
    const agente = { marca: "proxy" } as unknown as Agent;
    const chamadas: { url: string; agent: Agent | undefined }[] = [];
    const baixar: BaixarTexto = (url, agent) => {
      chamadas.push({ url, agent });
      return Promise.resolve('"client_revision":1030000001');
    };
    await expect(buscarVersaoWa(agente, baixar)).resolves.toEqual([2, 3000, 1030000001]);
    expect(chamadas).toEqual([{ url: URL_SW, agent: agente }]);
  });

  it("falha de rede propaga (main registra aviso)", async () => {
    const baixar: BaixarTexto = () => Promise.reject(new Error("HTTP 403"));
    await expect(buscarVersaoWa(undefined, baixar)).rejects.toThrow("HTTP 403");
  });
});
