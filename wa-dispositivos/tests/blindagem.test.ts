import { initAuthCreds, makeWASocket } from "@whiskeysockets/baileys";
import { afterAll, describe, expect, it } from "vitest";

import {
  BLOQUEADAS,
  CONDICIONAIS,
  EnvioBloqueado,
  OBJETOS_BLOQUEADOS,
  OBJETOS_LIVRES,
  PERMITIDAS,
  TIPOS_RECIBO_LEITURA,
  blindar,
} from "../src/arquivador/blindagem.js";

type Fn = (...args: unknown[]) => unknown;

function socketFalso(): Record<string, unknown> & { chamadas: string[] } {
  const chamadas: string[] = [];
  const reg =
    (nome: string): Fn =>
    (...args) => {
      chamadas.push(`${nome}(${args.length})`);
      return Promise.resolve("ok");
    };
  const s: Record<string, unknown> = { chamadas, ev: { on: () => undefined }, user: { id: "x" }, ws: { send: () => 1 } };
  for (const n of [...BLOQUEADAS, ...CONDICIONAIS, ...PERMITIDAS]) s[n] = reg(n);
  return s as Record<string, unknown> & { chamadas: string[] };
}

describe("blindagem: funções de escrita lançam EnvioBloqueado e contam", () => {
  it("cada função bloqueada lança, não chega ao socket real e é contada", () => {
    const falso = socketFalso();
    const bloqueios: string[] = [];
    const { socket, contagem } = blindar(falso, { aoBloquear: (i) => bloqueios.push(i.funcao) });
    for (const nome of BLOQUEADAS) {
      expect(() => (socket[nome] as Fn)("5500000000002@s.whatsapp.net", { text: "segredo" }), nome).toThrow(EnvioBloqueado);
    }
    expect(falso.chamadas).toEqual([]);
    expect(contagem().total).toBe(BLOQUEADAS.length);
    for (const nome of BLOQUEADAS) expect(contagem().porFuncao[nome], nome).toBe(1);
    expect(bloqueios).toEqual([...BLOQUEADAS]);
  });

  it("o erro identifica a função e nunca carrega o conteúdo da chamada", () => {
    const { socket } = blindar(socketFalso(), {});
    try {
      (socket["sendMessage"] as Fn)("5500000000002@s.whatsapp.net", { text: "conteudo-secreto-123" });
      expect.unreachable();
    } catch (e) {
      expect(e).toBeInstanceOf(EnvioBloqueado);
      const err = e as EnvioBloqueado;
      expect(err.funcao).toBe("sendMessage");
      expect(`${err.message} ${JSON.stringify(err)} ${err.stack ?? ""}`).not.toContain("conteudo-secreto-123");
    }
  });

  it("funções não classificadas (novas) são bloqueadas por padrão", () => {
    const falso = socketFalso();
    falso["funcaoNovaDeEscrita"] = () => 1;
    const { socket, contagem } = blindar(falso, {});
    expect(() => (socket["funcaoNovaDeEscrita"] as Fn)()).toThrow(EnvioBloqueado);
    expect(contagem().porFuncao["funcaoNovaDeEscrita"]).toBe(1);
  });

  it("não deixa trocar função nem vazar a original por descritor ou ws", () => {
    const falso = socketFalso();
    const { socket } = blindar(falso, {});
    expect(() => {
      socket["sendMessage"] = () => 1;
    }).toThrow(EnvioBloqueado);
    expect(() => {
      delete socket["sendMessage"];
    }).toThrow(EnvioBloqueado);
    const desc = Object.getOwnPropertyDescriptor(socket, "sendMessage");
    expect(() => (desc?.value as Fn)("x", {})).toThrow(EnvioBloqueado);
    for (const o of OBJETOS_BLOQUEADOS) expect(() => socket[o], o).toThrow(EnvioBloqueado);
    expect(falso.chamadas).toEqual([]);
  });
});

describe("blindagem: presença e recibos", () => {
  it("presença 'unavailable' passa; qualquer outra lança", () => {
    const falso = socketFalso();
    const { socket, contagem } = blindar(falso, {});
    expect(() => (socket["sendPresenceUpdate"] as Fn)("unavailable")).not.toThrow();
    expect(falso.chamadas).toEqual(["sendPresenceUpdate(1)"]);
    for (const tipo of ["available", "composing", "recording", "paused", undefined]) {
      expect(() => (socket["sendPresenceUpdate"] as Fn)(tipo, "5500000000002@s.whatsapp.net"), String(tipo)).toThrow(
        EnvioBloqueado,
      );
    }
    expect(contagem().porFuncao["sendPresenceUpdate"]).toBe(5);
  });

  it("recibo de entrega passa e recibo de leitura bloqueia (sendReceipt)", () => {
    const falso = socketFalso();
    const { socket, contagem } = blindar(falso, {});
    const jid = "5500000000002@s.whatsapp.net";
    expect(() => (socket["sendReceipt"] as Fn)(jid, undefined, ["A"], undefined)).not.toThrow();
    expect(() => (socket["sendReceipt"] as Fn)(jid, undefined, ["A"], "inactive")).not.toThrow();
    expect(() => (socket["sendReceipt"] as Fn)(jid, undefined, ["A"], "hist_sync")).not.toThrow();
    expect(falso.chamadas).toHaveLength(3);
    for (const tipo of TIPOS_RECIBO_LEITURA) {
      expect(() => (socket["sendReceipt"] as Fn)(jid, undefined, ["A"], tipo), tipo).toThrow(EnvioBloqueado);
    }
    expect(falso.chamadas).toHaveLength(3);
    expect(contagem().porFuncao["sendReceipt"]).toBe(TIPOS_RECIBO_LEITURA.length);
  });

  it("sendReceipts: tipo é o 2º argumento; leitura bloqueia, entrega passa", () => {
    const falso = socketFalso();
    const { socket } = blindar(falso, {});
    const keys = [{ remoteJid: "5500000000002@s.whatsapp.net", id: "A" }];
    expect(() => (socket["sendReceipts"] as Fn)(keys, undefined)).not.toThrow();
    expect(() => (socket["sendReceipts"] as Fn)(keys, "read")).toThrow(EnvioBloqueado);
    expect(() => (socket["sendReceipts"] as Fn)(keys, "read-self")).toThrow(EnvioBloqueado);
    expect(() => (socket["sendReceipts"] as Fn)(keys, "played")).toThrow(EnvioBloqueado);
    expect(falso.chamadas).toEqual(["sendReceipts(2)"]);
  });

  it("tipo de recibo desconhecido é bloqueado (nega por padrão)", () => {
    const { socket } = blindar(socketFalso(), {});
    expect(() => (socket["sendReceipt"] as Fn)("a@s.whatsapp.net", undefined, ["A"], "tipo-novo")).toThrow(EnvioBloqueado);
  });

  it("funções permitidas e propriedades de dados passam direto", () => {
    const falso = socketFalso();
    const { socket, contagem } = blindar(falso, {});
    for (const nome of PERMITIDAS) expect(() => (socket[nome] as Fn)(), nome).not.toThrow();
    expect(socket["user"]).toEqual({ id: "x" });
    expect(socket["ev"]).toBe(falso["ev"]);
    expect(contagem().total).toBe(0);
  });
});

describe("blindagem contra o socket REAL do Baileys fixado (7.0.0-rc13)", () => {
  const socket = makeWASocket({
    auth: { creds: initAuthCreds(), keys: { get: async () => ({}), set: async () => undefined } },
    // porta local fechada: nenhuma conexão com a rede é feita
    waWebSocketUrl: "ws://127.0.0.1:9",
    logger: {
      level: "silent",
      child() {
        return this;
      },
      trace() {},
      debug() {},
      info() {},
      warn() {},
      error() {},
    },
    markOnlineOnConnect: false,
    syncFullHistory: false,
  });

  afterAll(async () => {
    socket.end(undefined);
    await new Promise((r) => setTimeout(r, 50));
  });

  const reais = (): { funcoes: string[]; objetos: string[] } => {
    const chaves = Reflect.ownKeys(socket).filter((k): k is string => typeof k === "string");
    const registro = socket as unknown as Record<string, unknown>;
    return {
      funcoes: chaves.filter((k) => typeof registro[k] === "function").sort(),
      objetos: chaves.filter((k) => typeof registro[k] !== "function").sort(),
    };
  };

  it("toda função do socket está classificada (permitida, condicional ou bloqueada)", () => {
    const classificadas = new Set<string>([...PERMITIDAS, ...CONDICIONAIS, ...BLOQUEADAS]);
    const novas = reais().funcoes.filter((f) => !classificadas.has(f));
    expect(novas, `função(ões) nova(s) no Baileys sem classificação em blindagem.ts: ${novas.join(", ")}`).toEqual([]);
  });

  it("as listas não têm nomes obsoletos nem duplicados", () => {
    const todas = [...PERMITIDAS, ...CONDICIONAIS, ...BLOQUEADAS];
    expect(new Set(todas).size).toBe(todas.length);
    const reaisSet = new Set(reais().funcoes);
    const obsoletas = todas.filter((f) => !reaisSet.has(f));
    expect(obsoletas, `nome(s) que o socket não expõe mais: ${obsoletas.join(", ")}`).toEqual([]);
  });

  it("propriedades que não são função estão classificadas", () => {
    const conhecidas = new Set<string>([...OBJETOS_LIVRES, ...OBJETOS_BLOQUEADOS]);
    const novas = reais().objetos.filter((o) => !conhecidas.has(o));
    expect(novas, `propriedade(s) nova(s) no socket sem classificação: ${novas.join(", ")}`).toEqual([]);
  });

  it("as funções de escrita conhecidas existem no socket real e o wrapper as bloqueia", () => {
    const { socket: blindado, contagem } = blindar(socket, {});
    const registro = blindado as unknown as Record<string, Fn>;
    for (const nome of ["sendMessage", "readMessages", "relayMessage", "chatModify", "groupParticipantsUpdate", "updateProfileName", "updateBlockStatus", "sendNode"]) {
      expect(typeof (socket as unknown as Record<string, unknown>)[nome], nome).toBe("function");
      expect(() => registro[nome]?.("5500000000002@s.whatsapp.net", { text: "x" }), nome).toThrow(EnvioBloqueado);
    }
    expect(() => registro["sendPresenceUpdate"]?.("available")).toThrow(EnvioBloqueado);
    expect(() => registro["sendReceipts"]?.([{ remoteJid: "5500000000002@s.whatsapp.net", id: "A" }], "read")).toThrow(
      EnvioBloqueado,
    );
    expect(contagem().total).toBe(10);
  });
});
