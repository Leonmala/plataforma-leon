import { describe, expect, it } from "vitest";

import {
  atrasoReconexaoMs,
  classificarDesconexao,
  codigoDeDesconexao,
  deveIgnorarJid,
  formatarCodigoPareamento,
} from "../src/arquivador/conexao.js";
import { ConfigInvalida, lerConfig } from "../src/arquivador/config.js";
import { logSilencioso, mascarar } from "../src/arquivador/log.js";

describe("lerConfig", () => {
  it("padrões do deploy", () => {
    expect(lerConfig({})).toMatchObject({
      brokerUrl: "http://broker:8701",
      tokenFile: "/dados/ingest-token",
      sessaoDir: "/dados/sessao",
      filaDir: "/dados/fila",
      parearNumero: null,
      proxy: null,
      waVersion: null,
      intervaloExclusoesMs: 300_000,
    });
  });

  it("lê variáveis, normaliza o número de pareamento e a barra final da URL", () => {
    const c = lerConfig({
      BROKER_INGEST_URL: "http://broker:8701/",
      INGEST_TOKEN_FILE: "/x/token",
      SESSAO_DIR: "/x/sessao",
      FILA_DIR: "/x/fila",
      PAREAR_NUMERO: "+55 (00) 00000-0001",
      HTTPS_PROXY: "http://egress:3128",
      WA_VERSION: "2,3000,1234567890",
    });
    expect(c).toMatchObject({
      brokerUrl: "http://broker:8701",
      tokenFile: "/x/token",
      parearNumero: "5500000000001",
      proxy: "http://egress:3128",
      waVersion: [2, 3000, 1234567890],
    });
    expect(lerConfig({ https_proxy: "http://egress:3128" }).proxy).toBe("http://egress:3128");
  });

  it("valores inválidos falham com mensagem clara (sem ecoar o valor)", () => {
    expect(() => lerConfig({ BROKER_INGEST_URL: "ftp://x" })).toThrow(ConfigInvalida);
    expect(() => lerConfig({ BROKER_INGEST_URL: "não é url" })).toThrow(ConfigInvalida);
    expect(() => lerConfig({ PAREAR_NUMERO: "abc" })).toThrow(ConfigInvalida);
    expect(() => lerConfig({ PAREAR_NUMERO: "123" })).toThrow(ConfigInvalida);
    expect(() => lerConfig({ HTTPS_PROXY: "???" })).toThrow(ConfigInvalida);
    expect(() => lerConfig({ WA_VERSION: "2,3000" })).toThrow(ConfigInvalida);
    try {
      lerConfig({ PAREAR_NUMERO: "5500000000001x" });
    } catch (e) {
      expect((e as Error).message).not.toContain("5500000000001");
    }
  });
});

describe("conexão", () => {
  it("classifica desconexões: 401 deslogado sai; 515 reinicia; resto reconecta", () => {
    expect(classificarDesconexao(401)).toBe("deslogado");
    expect(classificarDesconexao(515)).toBe("reiniciar");
    expect(classificarDesconexao(440)).toBe("substituida");
    expect(classificarDesconexao(408)).toBe("outra");
    expect(classificarDesconexao(undefined)).toBe("outra");
  });

  it("lê o statusCode do erro Boom de lastDisconnect", () => {
    expect(codigoDeDesconexao({ error: { output: { statusCode: 401 } } })).toBe(401);
    expect(codigoDeDesconexao({ error: new Error("x") })).toBeUndefined();
    expect(codigoDeDesconexao(undefined)).toBeUndefined();
    expect(codigoDeDesconexao(null)).toBeUndefined();
  });

  it("backoff de reconexão cresce e tem teto", () => {
    expect([1, 2, 3, 4, 5, 6, 7, 20].map(atrasoReconexaoMs)).toEqual([2000, 4000, 8000, 16000, 32000, 60000, 60000, 60000]);
    expect(atrasoReconexaoMs(0)).toBe(2000);
  });

  it("formata o código de pareamento como XXXX-XXXX", () => {
    expect(formatarCodigoPareamento("abcd1234")).toBe("ABCD-1234");
    expect(formatarCodigoPareamento("ABCD-1234")).toBe("ABCD-1234");
    expect(formatarCodigoPareamento("ABC")).toBe("ABC");
  });

  it("ignora status, listas de transmissão e newsletters", () => {
    expect(deveIgnorarJid("status@broadcast")).toBe(true);
    expect(deveIgnorarJid("123@broadcast")).toBe(true);
    expect(deveIgnorarJid("120363000000000009@newsletter")).toBe(true);
    expect(deveIgnorarJid("5500000000002@s.whatsapp.net")).toBe(false);
    expect(deveIgnorarJid("120363000000000001@g.us")).toBe(false);
    expect(deveIgnorarJid(undefined)).toBe(false);
  });

  it("mascarar mantém só os 2 últimos dígitos", () => {
    expect(mascarar("5500000000002@s.whatsapp.net")).toBe("***02");
    expect(mascarar(null)).toBe("-");
    expect(typeof logSilencioso.info).toBe("function");
  });
});
