import { describe, expect, it } from "vitest";

import { ehEncaminhada } from "../src/arquivador/normalizar.js";
import type { GrupoWA, MensagemWA } from "../src/arquivador/normalizar.js";
import {
  eventoParticipantes,
  eventosDeAtualizacao,
  eventosDeMensagem,
  identificadoresDosMembros,
  type EventoVerificador,
} from "../src/mensageiro/eventos.js";
import { RoteadorEventos } from "../src/mensageiro/roteador.js";
import { ANA, EU, GRUPO, TS, privada } from "./fixtures.js";
import { GRUPO_APROVACOES, canario, logCaptura, socketBlindado } from "./mensageiro-util.js";

const ctx = { grupo: GRUPO_APROVACOES, agora: () => TS * 1000 };

function noGrupo(message: object | null, extra: Partial<MensagemWA> = {}, id = "3EB0CCCC0001"): MensagemWA {
  return {
    key: { remoteJid: GRUPO_APROVACOES, fromMe: false, id, participant: `${ANA.lid.replace("@lid", "")}:12@lid`, participantAlt: ANA.jid },
    message,
    messageTimestamp: TS,
    ...extra,
  };
}

const texto = (t: string, info: object = {}): object => ({ extendedTextMessage: { text: t, contextInfo: info } });

describe("eventos do grupo de aprovações no formato do verificador", () => {
  it("mensagem de texto: campos do contrato, participante sem sufixo de aparelho, citada", () => {
    const [ev, ...resto] = eventosDeMensagem(noGrupo(texto("ok", { stanzaId: "PREVIA01" })), ctx);
    expect(resto).toEqual([]);
    expect(ev).toEqual({
      tipo: "mensagem",
      remoteJid: GRUPO_APROVACOES,
      participant: ANA.lid,
      participant_alt: ANA.jid,
      fromMe: false,
      isForwarded: false,
      stanzaId_citada: "PREVIA01",
      msg_id: "3EB0CCCC0001",
      texto: "ok",
      ts: TS,
    });
  });

  it("encaminhada (isForwarded ou forwardingScore) é marcada; fromMe também", () => {
    const a = eventosDeMensagem(noGrupo(texto("ok", { isForwarded: true })), ctx)[0];
    const b = eventosDeMensagem(noGrupo(texto("ok", { forwardingScore: 2 })), ctx)[0];
    const c = eventosDeMensagem(noGrupo({ conversation: "ok" }), ctx)[0];
    expect([a?.isForwarded, b?.isForwarded, c?.isForwarded]).toEqual([true, true, false]);
    const meu = noGrupo(texto("x"));
    meu.key.fromMe = true;
    expect(eventosDeMensagem(meu, ctx)[0]?.fromMe).toBe(true);
    expect(ehEncaminhada({ ephemeralMessage: { message: texto("x", { isForwarded: true }) } })).toBe(true);
    expect(ehEncaminhada(null)).toBe(false);
  });

  it("outros chats (privado, outro grupo) e mídia não geram evento", () => {
    expect(eventosDeMensagem(privada(texto("ok")), ctx)).toEqual([]);
    const outro = noGrupo(texto("ok"));
    outro.key.remoteJid = GRUPO;
    expect(eventosDeMensagem(outro, ctx)).toEqual([]);
    expect(eventosDeMensagem(noGrupo({ imageMessage: { caption: "ok" } }), ctx)).toEqual([]);
    expect(eventosDeMensagem(noGrupo({ stickerMessage: {} }), ctx)).toEqual([]);
  });

  it("edição e apagada por protocolMessage e por messages.update", () => {
    const edicao = eventosDeMensagem(
      noGrupo({ protocolMessage: { type: 14, key: { id: "PREVIA01" }, editedMessage: { conversation: "novo" } } }),
      ctx,
    );
    expect(edicao).toHaveLength(1);
    expect(edicao[0]).toMatchObject({ tipo: "edicao", msg_id: "PREVIA01", texto: null, remoteJid: GRUPO_APROVACOES });
    const apagada = eventosDeMensagem(noGrupo({ protocolMessage: { type: 0, key: { id: "PREVIA01" } } }), ctx);
    expect(apagada[0]).toMatchObject({ tipo: "apagada", msg_id: "PREVIA01", texto: null, ts: TS });

    const chave = { remoteJid: GRUPO_APROVACOES, id: "PREVIA02", fromMe: true };
    expect(eventosDeAtualizacao({ key: chave, update: { messageStubType: 1 } }, ctx)[0]).toMatchObject({
      tipo: "apagada",
      msg_id: "PREVIA02",
      fromMe: true,
    });
    const ed = eventosDeAtualizacao(
      { key: chave, update: { message: { editedMessage: { message: { conversation: "x" } } }, messageTimestamp: TS } },
      ctx,
    );
    expect(ed[0]).toMatchObject({ tipo: "edicao", msg_id: "PREVIA02", texto: null });
    expect(eventosDeAtualizacao({ key: { ...chave, remoteJid: GRUPO }, update: { messageStubType: 1 } }, ctx)).toEqual([]);
    expect(eventosDeAtualizacao({ key: chave, update: { status: 3 } }, ctx)).toEqual([]);
  });

  it("participantes: ids de número e LID, sem sufixo, sem repetição", () => {
    const meta: GrupoWA = {
      id: GRUPO_APROVACOES,
      participants: [
        { id: ANA.lid, phoneNumber: ANA.jid },
        { id: `${EU.jid.replace("@s.whatsapp.net", "")}:3@s.whatsapp.net` },
        { id: ANA.jid },
      ],
    };
    expect(identificadoresDosMembros(meta)).toEqual([ANA.jid, ANA.lid, EU.jid].sort());
    expect(eventoParticipantes(ctx, ["a@lid"], true)).toMatchObject({ tipo: "participantes", parcial: true, ts: TS });
    expect(eventoParticipantes(ctx, ["a@lid"], false)).not.toHaveProperty("parcial");
  });
});

describe("roteador: só o grupo de aprovações passa", () => {
  function montar(opc: { grupo?: GrupoWA | null; falha?: boolean } = {}) {
    const eventos: EventoVerificador[] = [];
    const cap = logCaptura();
    const s = socketBlindado();
    const roteador = new RoteadorEventos({
      grupo: GRUPO_APROVACOES,
      destino: { enviarEvento: (e) => eventos.push(e) },
      log: cap.log,
      agora: () => TS * 1000,
      resolverGrupo: async (jid) => {
        await (s.socket["groupMetadata"] as (j: string) => Promise<unknown>)(jid);
        if (opc.falha) throw new Error("sem rede");
        return opc.grupo === undefined ? { id: jid, participants: [{ id: ANA.lid }] } : opc.grupo;
      },
    });
    return { eventos, cap, s, roteador };
  }

  it("descarta tudo de outros chats e o que não é `notify`, sem chamar o socket", () => {
    const { eventos, s, roteador } = montar();
    const outro = noGrupo(texto("ok"));
    outro.key.remoteJid = GRUPO;
    roteador.mensagens([privada(texto("oi")), outro, privada({ imageMessage: { url: "x" } })], "notify");
    roteador.mensagens([noGrupo(texto("ok"))], "append");
    roteador.atualizacoes([{ key: { remoteJid: GRUPO, id: "A" }, update: { messageStubType: 1 } }]);
    expect(eventos).toEqual([]);
    expect(roteador.descartados).toBe(5);
    expect(s.chamadas).toEqual([]);
  });

  it("repassa a mensagem do grupo e nunca escreve, marca lido nem usa presença", async () => {
    const { eventos, s, roteador } = montar();
    roteador.mensagens([noGrupo(texto("ok", { stanzaId: "P1" }))], "notify");
    await roteador.participantes({ id: GRUPO_APROVACOES, action: "add", participants: [{ id: ANA.lid }] });
    expect(eventos.map((e) => e.tipo)).toEqual(["mensagem", "participantes"]);
    expect(s.chamadas).toEqual(["groupMetadata"]); // única chamada ao socket: consulta
    expect(s.contagem().total).toBe(0);
    expect(s.enviadas).toEqual([]);
  });

  it("participantes: outro grupo ignorado; consulta falha + 'add' vira alerta parcial; 'remove' não alerta", async () => {
    const outro = montar();
    await outro.roteador.participantes({ id: GRUPO, action: "add", participants: [ANA.lid] });
    expect(outro.eventos).toEqual([]);

    const falha = montar({ falha: true });
    await falha.roteador.participantes({ id: GRUPO_APROVACOES, action: "add", participants: [{ id: `${ANA.lid.replace("@lid", "")}:4@lid` }] });
    expect(falha.eventos).toHaveLength(1);
    expect(falha.eventos[0]).toMatchObject({ tipo: "participantes", parcial: true, participantes: [ANA.lid] });

    const saida = montar({ falha: true });
    await saida.roteador.participantes({ id: GRUPO_APROVACOES, action: "remove", participants: [ANA.lid] });
    expect(saida.eventos).toEqual([]);
  });

  it("o texto das mensagens (canário) não aparece nos logs", async () => {
    const { cap, roteador, eventos } = montar();
    const segredo = canario();
    roteador.mensagens([noGrupo(texto(segredo))], "notify");
    roteador.mensagens([privada(texto(segredo))], "notify");
    await roteador.participantes({ id: GRUPO_APROVACOES, action: "add", participants: [ANA.lid] });
    expect(eventos[0]?.texto).toBe(segredo); // vai ao verificador...
    expect(cap.tudo()).not.toContain(segredo); // ...e só a ele
  });
});
