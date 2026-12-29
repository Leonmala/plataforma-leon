import { describe, expect, it } from "vitest";

import { AllowlistEnvio, BLOQUEADAS, EnvioBloqueado, blindar } from "../src/arquivador/blindagem.js";
import { DESTINO_PN, GRUPO_APROVACOES, OUTRO_GRUPO, canario, socketBlindado, socketFalso } from "./mensageiro-util.js";

describe("blindagem: envio só pela allowlist dinâmica", () => {
  it("sem allowlist (o arquivador) sendMessage continua bloqueada, mesmo com argumentos corretos", () => {
    const falso = socketFalso();
    const { socket, contagem } = blindar(falso.bruto, {});
    const envio = socket["sendMessage"] as (...a: unknown[]) => unknown;
    expect(() => envio(GRUPO_APROVACOES, { text: "oi", linkPreview: null })).toThrow(EnvioBloqueado);
    expect(falso.enviadas).toEqual([]);
    expect(contagem().porFuncao["sendMessage"]).toBe(1);
  });

  it("com allowlist, destino não aberto é bloqueado e nada chega ao socket", () => {
    const s = socketBlindado();
    expect(() => s.socket["sendMessage"]?.(GRUPO_APROVACOES, { text: "oi", linkPreview: null })).toThrow(EnvioBloqueado);
    expect(s.enviadas).toEqual([]);
  });

  it("destino aberto passa só enquanto a permissão existe; outro destino segue bloqueado", async () => {
    const s = socketBlindado();
    const fechar = s.controle.permitir(GRUPO_APROVACOES);
    await s.socket["sendMessage"]?.(GRUPO_APROVACOES, { text: "oi", linkPreview: null });
    expect(s.enviadas).toHaveLength(1);
    expect(() => s.socket["sendMessage"]?.(OUTRO_GRUPO, { text: "oi", linkPreview: null })).toThrow(EnvioBloqueado);
    expect(() => s.socket["sendMessage"]?.(DESTINO_PN, { text: "oi", linkPreview: null })).toThrow(EnvioBloqueado);
    fechar();
    fechar(); // fechar duas vezes não abre nem fecha nada a mais
    expect(() => s.socket["sendMessage"]?.(GRUPO_APROVACOES, { text: "oi", linkPreview: null })).toThrow(EnvioBloqueado);
    expect(s.enviadas).toHaveLength(1);
  });

  it("duas permissões do mesmo destino se contam", () => {
    const c = new AllowlistEnvio();
    const a = c.permitir(DESTINO_PN);
    const b = c.permitir(DESTINO_PN);
    a();
    expect(c.permite(DESTINO_PN)).toBe(true);
    b();
    expect(c.permite(DESTINO_PN)).toBe(false);
    expect(c.permite(undefined)).toBe(false);
  });

  it("só texto puro com linkPreview null e sem 3º argumento", () => {
    const s = socketBlindado();
    s.controle.permitir(DESTINO_PN);
    const envio = s.socket["sendMessage"] as (...a: unknown[]) => unknown;
    const invalidos: unknown[][] = [
      [DESTINO_PN, { text: "oi" }], // sem linkPreview:null -> o Baileys buscaria a URL
      [DESTINO_PN, { text: "oi", linkPreview: undefined }],
      [DESTINO_PN, { text: "https://exemplo.invalido", linkPreview: {} }],
      [DESTINO_PN, { text: "oi", linkPreview: null, mentions: [DESTINO_PN] }],
      [DESTINO_PN, { image: { url: "x" }, caption: "oi" }],
      [DESTINO_PN, { text: "", linkPreview: null }],
      [DESTINO_PN, { text: 5, linkPreview: null }],
      [DESTINO_PN, { delete: { remoteJid: DESTINO_PN, id: "A" } }],
      [DESTINO_PN, { react: { text: "x", key: {} } }],
      [DESTINO_PN, "texto solto"],
      [DESTINO_PN, null],
      [DESTINO_PN, { text: "oi", linkPreview: null }, { quoted: {} }],
      [DESTINO_PN],
      [],
      [{ toString: () => DESTINO_PN }, { text: "oi", linkPreview: null }],
    ];
    for (const args of invalidos) expect(() => envio(...args), JSON.stringify(args)).toThrow(EnvioBloqueado);
    expect(s.enviadas).toEqual([]);
    expect(() => envio(DESTINO_PN, { text: "oi", linkPreview: null })).not.toThrow();
    expect(s.enviadas).toHaveLength(1);
  });

  it("não executa getter do conteúdo (nada de valor trocado depois da checagem)", () => {
    const s = socketBlindado();
    s.controle.permitir(DESTINO_PN);
    let lido = 0;
    const conteudo = {
      get text(): string {
        lido += 1;
        return "oi";
      },
      linkPreview: null,
    };
    expect(() => s.socket["sendMessage"]?.(DESTINO_PN, conteudo)).toThrow(EnvioBloqueado);
    expect(lido).toBe(0);
    expect(s.enviadas).toEqual([]);
  });

  it("as demais funções de escrita continuam bloqueadas com a allowlist ligada e o destino aberto", () => {
    const s = socketBlindado();
    s.controle.permitir(DESTINO_PN);
    s.controle.permitir(GRUPO_APROVACOES);
    const outras = BLOQUEADAS.filter((n) => n !== "sendMessage");
    for (const nome of outras) {
      expect(() => s.socket[nome]?.(DESTINO_PN, { text: "x", linkPreview: null }), nome).toThrow(EnvioBloqueado);
    }
    for (const tipo of ["available", "composing"]) {
      expect(() => s.socket["sendPresenceUpdate"]?.(tipo, GRUPO_APROVACOES), tipo).toThrow(EnvioBloqueado);
    }
    for (const tipo of ["read", "read-self", "played"]) {
      expect(() => s.socket["sendReceipt"]?.(GRUPO_APROVACOES, undefined, ["A"], tipo), tipo).toThrow(EnvioBloqueado);
    }
    expect(() => s.socket["ws"]).toThrow(EnvioBloqueado);
    expect(s.chamadas).toEqual([]);
    expect(s.contagem().total).toBe(outras.length + 2 + 3 + 1);
  });

  it("o erro de bloqueio nunca carrega o texto", () => {
    const s = socketBlindado();
    const segredo = canario();
    try {
      s.socket["sendMessage"]?.(DESTINO_PN, { text: segredo, linkPreview: null });
      expect.unreachable();
    } catch (e) {
      const err = e as EnvioBloqueado;
      expect(err).toBeInstanceOf(EnvioBloqueado);
      expect(`${err.message} ${JSON.stringify(err)} ${err.stack ?? ""}`).not.toContain(segredo);
    }
  });
});
