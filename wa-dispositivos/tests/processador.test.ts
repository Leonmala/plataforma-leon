import { mkdtempSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { FiltroExclusao } from "../src/arquivador/exclusao.js";
import { ClienteIngest } from "../src/arquivador/ingest.js";
import type { Logger } from "../src/arquivador/log.js";
import { Processador } from "../src/arquivador/processador.js";
import type { EventoIngest } from "../src/arquivador/tipos.js";
import { SincronizadorGrupos } from "../src/arquivador/grupos.js";
import { ANA, BIA, EU, GRUPO, GRUPO_APROVACOES, grupo, privada } from "./fixtures.js";
import { validarEvento } from "./validador-contrato.js";

const SEGREDO = "TEXTO-SECRETO-DA-MENSAGEM";

function logFalso() {
  const registros: unknown[] = [];
  const mk = () => (obj: unknown, msg?: string) => {
    registros.push({ obj, msg });
  };
  const log: Logger = { debug: mk(), info: mk(), warn: mk(), error: mk() };
  return { log, texto: () => JSON.stringify(registros) };
}

describe("Processador + filtro de exclusão + ingest", () => {
  let dir = "";
  let chamadasHttp = 0;
  const corpos: Array<{ eventos: EventoIngest[] }> = [];
  const clientes: ClienteIngest[] = [];

  beforeEach(() => {
    dir = mkdtempSync(join(tmpdir(), "proc-"));
    writeFileSync(join(dir, "token"), "tok\n");
    chamadasHttp = 0;
    corpos.length = 0;
  });
  afterEach(async () => {
    for (const c of clientes.splice(0)) await c.parar();
    rmSync(dir, { recursive: true, force: true });
  });

  function montar(opts: { resolver?: (jid: string) => Promise<{ id: string; subject: string; participants: [] } | null> } = {}) {
    const l = logFalso();
    const fetchFalso = (async (_u: string | URL | Request, init?: RequestInit) => {
      chamadasHttp++;
      if (typeof init?.body === "string") corpos.push(JSON.parse(init.body) as { eventos: EventoIngest[] });
      return new Response(JSON.stringify({ aceitos: 1, ignorados: 0 }), { status: 200 });
    }) as typeof fetch;
    const ingest = new ClienteIngest({
      baseUrl: "http://broker.invalido:8701",
      tokenFile: join(dir, "token"),
      filaDir: join(dir, "fila"),
      log: l.log,
      fetch: fetchFalso,
      agendar: false,
    });
    clientes.push(ingest);
    const filtro = new FiltroExclusao();
    const proc = new Processador({
      filtro,
      destino: ingest,
      log: l.log,
      eu: () => EU,
      resolverGrupo: opts.resolver,
    });
    return { proc, filtro, ingest, ...l };
  }

  const arquivosFila = () => {
    try {
      return readdirSync(join(dir, "fila")).filter((n) => n.endsWith(".jsonl"));
    } catch {
      return [];
    }
  };
  const todosEventos = () => corpos.flatMap((c) => c.eventos);

  it("conversa excluída: 0 eventos enfileirados, 0 arquivos em disco e 0 chamadas HTTP", async () => {
    const { proc, filtro, ingest } = montar();
    filtro.atualizar({ jids: [ANA.jid], nomes: [] });
    await proc.mensagens(
      [
        privada({ conversation: SEGREDO }),
        privada({ conversation: SEGREDO }, { key: { remoteJid: ANA.jid, fromMe: true, id: "ME" } }),
        privada({ protocolMessage: { type: 0, key: { remoteJid: ANA.jid, id: "ALVO" } } }, {}, "REV"),
      ],
      "tempo_real",
    );
    await proc.atualizacoes([
      { key: { remoteJid: ANA.jid, id: "ALVO" }, update: { message: { editedMessage: { message: { conversation: SEGREDO } } } } },
    ]);
    await ingest.flush();
    expect(chamadasHttp).toBe(0);
    expect(arquivosFila()).toEqual([]);
    expect(proc.estatisticas().excluidos).toBe(4);
    expect(proc.estatisticas().enfileirados).toBe(0);
  });

  it("conversa privada excluída por número, chegando via LID com remoteJidAlt: descartada", async () => {
    const { proc, filtro, ingest } = montar();
    filtro.atualizar({ jids: [ANA.jid], nomes: [] });
    await proc.mensagens(
      [privada({ conversation: SEGREDO }, { key: { remoteJid: ANA.lid, remoteJidAlt: ANA.jid, id: "L1" } })],
      "tempo_real",
    );
    await ingest.flush();
    expect(chamadasHttp).toBe(0);
    expect(arquivosFila()).toEqual([]);
  });

  it("grupo 'Aprovações' (nome) nunca é gravado, nem seus metadados/membros", async () => {
    const { proc, filtro, ingest } = montar({
      resolver: async (jid) => (jid === GRUPO_APROVACOES ? { id: jid, subject: "APROVAÇÕES", participants: [] } : null),
    });
    filtro.atualizar({ jids: [], nomes: [] });
    await proc.mensagens(
      [grupo({ conversation: SEGREDO }, { key: { remoteJid: GRUPO_APROVACOES, id: "A1", participant: ANA.lid, participantAlt: ANA.jid } })],
      "tempo_real",
    );
    await proc.grupo({
      id: GRUPO_APROVACOES,
      subject: "Aprovações",
      participants: [{ id: ANA.lid, phoneNumber: ANA.jid }],
    });
    await ingest.flush();
    expect(chamadasHttp).toBe(0);
    expect(arquivosFila()).toEqual([]);
    expect(proc.estatisticas().excluidos).toBeGreaterThanOrEqual(2);
  });

  it("conversa permitida passa: gera mensagem válida, uma vez só chat/pessoa", async () => {
    const { proc, filtro, ingest } = montar();
    filtro.atualizar({ jids: [], nomes: [] });
    await proc.mensagens([privada({ conversation: "um" }, {}, "M1"), privada({ conversation: "dois" }, {}, "M2")], "tempo_real");
    await ingest.flush();
    const evs = todosEventos();
    expect(evs.filter((e) => e.tipo === "mensagem")).toHaveLength(2);
    expect(evs.filter((e) => e.tipo === "chat")).toHaveLength(1);
    expect(evs.filter((e) => e.tipo === "pessoa")).toHaveLength(1);
    for (const e of evs) expect(validarEvento(e)).toEqual([]);
  });

  it("antes de conhecer a lista de exclusões nada sai; depois da lista, o que é permitido sai e o excluído não", async () => {
    const { proc, filtro, ingest } = montar();
    await proc.mensagens([privada({ conversation: "a" }, {}, "M1"), privada({ conversation: SEGREDO }, { key: { remoteJid: BIA.jid, id: "M2", fromMe: false } })], "tempo_real");
    await ingest.flush();
    expect(chamadasHttp).toBe(0);
    expect(proc.estatisticas().pendentes).toBe(2);
    filtro.atualizar({ jids: [BIA.jid], nomes: [] });
    await proc.liberarPendentes();
    await ingest.flush();
    const msgs = todosEventos().filter((e) => e.tipo === "mensagem");
    expect(msgs).toHaveLength(1);
    expect(JSON.stringify(todosEventos())).not.toContain(SEGREDO);
    expect(proc.estatisticas().pendentes).toBe(0);
  });

  it("grupo de nome desconhecido e que não resolve fica retido até o nome chegar", async () => {
    let disponivel = false;
    const { proc, filtro, ingest } = montar({
      resolver: async (jid) => (disponivel ? { id: jid, subject: "Aprovações", participants: [] } : null),
    });
    filtro.atualizar({ jids: [], nomes: [] });
    await proc.mensagens([grupo({ conversation: SEGREDO })], "tempo_real");
    await ingest.flush();
    expect(chamadasHttp).toBe(0);
    expect(proc.estatisticas().pendentes).toBe(1);
    disponivel = true;
    await proc.liberarPendentes();
    await ingest.flush();
    // o nome revelou ser "Aprovações": descartado, nunca enviado
    expect(chamadasHttp).toBe(0);
    expect(proc.estatisticas().pendentes).toBe(0);
    expect(proc.estatisticas().excluidos).toBe(1);
  });

  it("grupo permitido com nome resolvido sob demanda: envia chat, membros e a mensagem", async () => {
    const { proc, filtro, ingest } = montar({
      resolver: async (jid) => ({ id: jid, subject: "Power Communication", participants: [] }),
    });
    filtro.atualizar({ jids: [], nomes: [] });
    await proc.mensagens([grupo({ conversation: "oi grupo" })], "tempo_real");
    await ingest.flush();
    const evs = todosEventos();
    expect(evs).toContainEqual({ tipo: "chat", chat_jid: GRUPO, nome: "Power Communication", grupo: true });
    expect(evs.some((e) => e.tipo === "mensagem" && e.chat_jid === GRUPO)).toBe(true);
    for (const e of evs) expect(validarEvento(e)).toEqual([]);
  });

  it("pessoa excluída (esquecida): mensagens dela em grupos, pessoa e membro não saem", async () => {
    const { proc, filtro, ingest } = montar();
    filtro.atualizar({ jids: [ANA.jid, ANA.lid], nomes: [] });
    filtro.registrarNome(GRUPO, "Power Communication");
    await proc.mensagens([grupo({ conversation: SEGREDO }), grupo({ conversation: "da Bia" }, { key: { remoteJid: GRUPO, id: "B1", participant: BIA.lid, participantAlt: BIA.jid } })], "tempo_real");
    await proc.grupo({
      id: GRUPO,
      subject: "Power Communication",
      participants: [
        { id: ANA.lid, phoneNumber: ANA.jid },
        { id: BIA.lid, phoneNumber: BIA.jid },
      ],
    });
    await ingest.flush();
    const t = JSON.stringify(todosEventos());
    expect(t).not.toContain(SEGREDO);
    expect(t).not.toContain(ANA.numero);
    expect(t).not.toContain(ANA.lid);
    expect(t).toContain("da Bia");
    const membros = todosEventos().find((e) => e.tipo === "membros");
    expect(membros?.tipo === "membros" ? membros.membros : []).toHaveLength(1);
  });

  it("histórico: nomes de chats do pacote alimentam o filtro antes das mensagens; origem=historico", async () => {
    const { proc, filtro, ingest } = montar();
    filtro.atualizar({ jids: [], nomes: [] });
    await proc.historico({
      chats: [
        { id: GRUPO_APROVACOES, name: "Aprovações" },
        { id: GRUPO, name: "Power Communication" },
      ],
      contacts: [{ id: BIA.lid, phoneNumber: BIA.jid, name: "Bia" }],
      messages: [
        grupo({ conversation: SEGREDO }, { key: { remoteJid: GRUPO_APROVACOES, id: "H1", participant: ANA.lid } }),
        grupo({ conversation: "antigo" }, { key: { remoteJid: GRUPO, id: "H2", participant: ANA.lid, participantAlt: ANA.jid } }),
      ],
      lidPnMappings: [{ lid: ANA.lid, pn: ANA.jid }],
    });
    await ingest.flush();
    const evs = todosEventos();
    expect(JSON.stringify(evs)).not.toContain(SEGREDO);
    const msgs = evs.filter((e) => e.tipo === "mensagem");
    expect(msgs).toHaveLength(1);
    expect(msgs[0]).toMatchObject({ msg_id: "H2", origem: "historico" });
    expect(evs).toContainEqual({ tipo: "pessoa", numero: BIA.numero, lid: BIA.lid, nome: "Bia" });
    expect(evs).toContainEqual({ tipo: "pessoa", numero: ANA.numero, lid: ANA.lid, nome: null });
    for (const e of evs) expect(validarEvento(e)).toEqual([]);
  });

  it("logs do processador nunca contêm texto de mensagem", async () => {
    const { proc, filtro, ingest, texto } = montar();
    filtro.atualizar({ jids: [ANA.jid], nomes: [] });
    await proc.mensagens([privada({ conversation: SEGREDO })], "tempo_real");
    await ingest.flush();
    expect(texto()).not.toContain(SEGREDO);
    expect(texto()).not.toContain(ANA.numero);
  });
});

describe("SincronizadorGrupos (só consultas)", () => {
  it("na conexão: groupFetchAllParticipating -> chat + membros; em groups.update -> groupMetadata", async () => {
    const enviados: EventoIngest[] = [];
    const l = logFalso();
    const filtro = new FiltroExclusao();
    filtro.atualizar({ jids: [], nomes: [] });
    const proc = new Processador({ filtro, destino: { enfileirar: (e) => void enviados.push(e) }, log: l.log, eu: () => EU });
    const consultas: string[] = [];
    const sock = {
      groupFetchAllParticipating: async () => {
        consultas.push("fetchAll");
        return {
          [GRUPO]: { id: GRUPO, subject: "Power Communication", participants: [{ id: ANA.lid, phoneNumber: ANA.jid, admin: "admin" as const }] },
          [GRUPO_APROVACOES]: { id: GRUPO_APROVACOES, subject: "Aprovações", participants: [{ id: BIA.lid }] },
        };
      },
      groupMetadata: async (jid: string) => {
        consultas.push(`meta:${jid}`);
        return { id: jid, subject: "Power Communication 2", participants: [{ id: BIA.lid, phoneNumber: BIA.jid }] };
      },
    };
    const sync = new SincronizadorGrupos({ sock, proc, log: l.log, atrasoMs: 0 });
    await sync.sincronizarTodos();
    expect(consultas).toEqual(["fetchAll"]);
    expect(enviados.filter((e) => e.tipo === "chat")).toEqual([
      { tipo: "chat", chat_jid: GRUPO, nome: "Power Communication", grupo: true },
    ]);
    const membros = enviados.find((e) => e.tipo === "membros");
    expect(membros).toMatchObject({ chat_jid: GRUPO, membros: [{ jid: ANA.lid, numero: ANA.numero, lid: ANA.lid, admin: true }] });
    expect(enviados.some((e) => "chat_jid" in e && e.chat_jid === GRUPO_APROVACOES)).toBe(false);

    enviados.length = 0;
    await sync.sincronizarUm(GRUPO);
    expect(consultas.at(-1)).toBe(`meta:${GRUPO}`);
    expect(enviados.find((e) => e.tipo === "chat")).toMatchObject({ nome: "Power Communication 2" });
    await sync.aoAtualizarGrupos([{ id: GRUPO }, { id: ANA.jid }, {}]);
    await sync.aoMudarParticipantes({ id: GRUPO });
    await sync.esperarOciosa();
    expect(consultas.filter((c) => c.startsWith("meta:"))).toHaveLength(3);
  });

  it("falha em groupMetadata não derruba nem escreve nada", async () => {
    const l = logFalso();
    const filtro = new FiltroExclusao();
    const proc = new Processador({ filtro, destino: { enfileirar: () => undefined }, log: l.log, eu: () => EU });
    const sync = new SincronizadorGrupos({
      sock: {
        groupFetchAllParticipating: async () => {
          throw new Error("rate-overlimit");
        },
        groupMetadata: async () => {
          throw new Error("forbidden");
        },
      },
      proc,
      log: l.log,
      atrasoMs: 0,
    });
    await expect(sync.sincronizarTodos()).resolves.toBeUndefined();
    await expect(sync.sincronizarUm(GRUPO)).resolves.toBeUndefined();
  });
});
