import { describe, expect, it } from "vitest";

import {
  MAX_CODIGOS_POR_PARTIDA,
  decidirAposFechamento,
  sessaoIncompleta,
} from "../src/arquivador/pareamento.js";

describe("pareamento: o que fazer quando a conexão fecha", () => {
  it("caso do pedido 004: não registrado + 401 -> limpa a sessão e pede código novo (sem loop de 401)", () => {
    expect(decidirAposFechamento("deslogado", false, 1)).toBe("limpar_e_parear");
  });

  it("não registrado + código expirou (408/outra) -> reconecta para pedir outro", () => {
    expect(decidirAposFechamento("outra", false, 1)).toBe("reconectar");
    expect(decidirAposFechamento("reiniciar", false, 1)).toBe("reconectar");
  });

  it("limite de códigos por partida -> para e aguarda (não fica batendo no WhatsApp)", () => {
    expect(decidirAposFechamento("outra", false, MAX_CODIGOS_POR_PARTIDA)).toBe("parar_aguardando");
    expect(decidirAposFechamento("deslogado", false, MAX_CODIGOS_POR_PARTIDA)).toBe("parar_aguardando");
  });

  it("registrado + 401 (Leon desvinculou o aparelho) -> para e aguarda, nunca apaga sozinho", () => {
    expect(decidirAposFechamento("deslogado", true, 0)).toBe("parar_aguardando");
  });

  it("registrado + queda comum -> reconecta", () => {
    expect(decidirAposFechamento("outra", true, 0)).toBe("reconectar");
    expect(decidirAposFechamento("reiniciar", true, 0)).toBe("reconectar");
    expect(decidirAposFechamento("substituida", true, 0)).toBe("reconectar");
  });

  it("sessão incompleta na partida só quando há creds sem registro", () => {
    expect(sessaoIncompleta(true, false)).toBe(true);
    expect(sessaoIncompleta(true, true)).toBe(false);
    expect(sessaoIncompleta(false, false)).toBe(false);
  });
});
