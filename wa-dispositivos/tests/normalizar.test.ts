import { describe, expect, it } from "vitest";

import {
  canonizarJid,
  normalizarAtualizacao,
  normalizarContato,
  normalizarGrupo,
  normalizarMensagem,
} from "../src/arquivador/normalizar.js";
import type { EventoIngest, EventoMensagem } from "../src/arquivador/tipos.js";
import { ANA, BIA, EU, GRUPO, TS, grupo, privada } from "./fixtures.js";
import { validarEvento } from "./validador-contrato.js";

const ctx = { origem: "tempo_real" as const, eu: EU };

function msgDe(evs: EventoIngest[]): EventoMensagem {
  const m = evs.find((e): e is EventoMensagem => e.tipo === "mensagem");
  if (!m) throw new Error("sem evento mensagem");
  return m;
}

function todosValidos(evs: EventoIngest[]): void {
  for (const e of evs) expect(validarEvento(e), JSON.stringify(e)).toEqual([]);
}

describe("canonizarJid", () => {
  it("remove sufixo de dispositivo e converte @c.us", () => {
    expect(canonizarJid("5500000000002:12@s.whatsapp.net")).toBe(ANA.jid);
    expect(canonizarJid("5500000000002@c.us")).toBe(ANA.jid);
    expect(canonizarJid("100000000000002:3@lid")).toBe(ANA.lid);
    expect(canonizarJid("120363000000000001@g.us")).toBe("120363000000000001@g.us");
    expect(canonizarJid("")).toBeNull();
    expect(canonizarJid(undefined)).toBeNull();
    expect(canonizarJid("sem-arroba")).toBeNull();
  });
});

describe("normalizarMensagem: texto e tipos", () => {
  it("conversation em conversa privada por número", () => {
    const evs = normalizarMensagem(privada({ conversation: "oi" }), ctx);
    expect(msgDe(evs)).toEqual({
      tipo: "mensagem",
      msg_id: "3EB0AAAA0001",
      chat_jid: ANA.jid,
      de_mim: false,
      ts: TS,
      remetente: { jid: ANA.jid, numero: ANA.numero, lid: null, nome: "Ana" },
      tipo_msg: "texto",
      texto: "oi",
      citada_id: null,
      origem: "tempo_real",
    });
    todosValidos(evs);
  });

  it("extendedTextMessage com citação", () => {
    const evs = normalizarMensagem(
      privada({ extendedTextMessage: { text: "respondendo", contextInfo: { stanzaId: "3EB0CITADA" } } }),
      ctx,
    );
    const m = msgDe(evs);
    expect(m.texto).toBe("respondendo");
    expect(m.tipo_msg).toBe("texto");
    expect(m.citada_id).toBe("3EB0CITADA");
    todosValidos(evs);
  });

  it("legenda de imagem, vídeo e documento conta como texto", () => {
    const img = msgDe(normalizarMensagem(privada({ imageMessage: { caption: "foto legal", mimetype: "image/jpeg" } }), ctx));
    expect(img).toMatchObject({ tipo_msg: "imagem", texto: "foto legal" });
    const vid = msgDe(normalizarMensagem(privada({ videoMessage: { caption: "clipe" } }), ctx));
    expect(vid).toMatchObject({ tipo_msg: "video", texto: "clipe" });
    const doc = msgDe(normalizarMensagem(privada({ documentMessage: { caption: "contrato", fileName: "a.pdf" } }), ctx));
    expect(doc).toMatchObject({ tipo_msg: "documento", texto: "contrato" });
  });

  it("documentWithCaptionMessage (wrapper) é desembrulhado", () => {
    const m = msgDe(
      normalizarMensagem(
        privada({ documentWithCaptionMessage: { message: { documentMessage: { caption: "proposta" } } } }),
        ctx,
      ),
    );
    expect(m).toMatchObject({ tipo_msg: "documento", texto: "proposta" });
  });

  it("mídia sem legenda -> texto null e tipo correto", () => {
    const casos: Array<[object, string]> = [
      [{ imageMessage: { mimetype: "image/jpeg" } }, "imagem"],
      [{ audioMessage: { ptt: true } }, "audio"],
      [{ videoMessage: {} }, "video"],
      [{ documentMessage: { fileName: "x.pdf" } }, "documento"],
      [{ stickerMessage: {} }, "figurinha"],
      [{ contactMessage: { displayName: "Fulano" } }, "contato"],
      [{ locationMessage: { degreesLatitude: 1, degreesLongitude: 2 } }, "localizacao"],
      [{ liveLocationMessage: { degreesLatitude: 1, degreesLongitude: 2 } }, "localizacao"],
    ];
    for (const [conteudo, tipo] of casos) {
      const evs = normalizarMensagem(privada(conteudo), ctx);
      const m = msgDe(evs);
      expect(m.tipo_msg).toBe(tipo);
      expect(m.texto).toBeNull();
      todosValidos(evs);
    }
  });

  it("enquete é tipo enquete; mensagem desconhecida vira outro", () => {
    expect(msgDe(normalizarMensagem(privada({ pollCreationMessageV3: { name: "Almoço?" } }), ctx)).tipo_msg).toBe("enquete");
    const outro = msgDe(normalizarMensagem(privada({ templateMessage: {} }), ctx));
    expect(outro).toMatchObject({ tipo_msg: "outro", texto: null });
  });

  it("ephemeral e viewOnce (V1, V2, V2Extension) são desembrulhados", () => {
    const eph = msgDe(
      normalizarMensagem(privada({ ephemeralMessage: { message: { extendedTextMessage: { text: "some em 24h" } } } }), ctx),
    );
    expect(eph).toMatchObject({ tipo_msg: "texto", texto: "some em 24h" });
    for (const w of ["viewOnceMessage", "viewOnceMessageV2", "viewOnceMessageV2Extension"]) {
      const m = msgDe(normalizarMensagem(privada({ [w]: { message: { imageMessage: { caption: "uma vez" } } } }), ctx));
      expect(m, w).toMatchObject({ tipo_msg: "imagem", texto: "uma vez" });
    }
    const dupla = msgDe(
      normalizarMensagem(
        privada({ ephemeralMessage: { message: { viewOnceMessage: { message: { videoMessage: { caption: "x" } } } } } }),
        ctx,
      ),
    );
    expect(dupla).toMatchObject({ tipo_msg: "video", texto: "x" });
  });

  it("origem histórico é propagada", () => {
    expect(msgDe(normalizarMensagem(privada({ conversation: "a" }), { ...ctx, origem: "historico" })).origem).toBe("historico");
  });

  it("messageTimestamp como Long, string ou número vira segundos inteiros", () => {
    const long = { low: TS, high: 0, unsigned: false };
    expect(msgDe(normalizarMensagem(privada({ conversation: "a" }, { messageTimestamp: long }), ctx)).ts).toBe(TS);
    expect(msgDe(normalizarMensagem(privada({ conversation: "a" }, { messageTimestamp: String(TS) }), ctx)).ts).toBe(TS);
    expect(
      msgDe(
        normalizarMensagem(privada({ conversation: "a" }, { messageTimestamp: { toNumber: () => TS } }), ctx),
      ).ts,
    ).toBe(TS);
  });

  it("sem timestamp usa o relógio injetado (segundos)", () => {
    const m = msgDe(
      normalizarMensagem(privada({ conversation: "a" }, { messageTimestamp: null }), { ...ctx, agora: () => TS * 1000 + 999 }),
    );
    expect(m.ts).toBe(TS);
  });
});

describe("normalizarMensagem: remetente, LID/PN e de_mim", () => {
  it("grupo com participant LID + participantAlt PN", () => {
    const evs = normalizarMensagem(grupo({ conversation: "bom dia" }), ctx);
    const m = msgDe(evs);
    expect(m.chat_jid).toBe(GRUPO);
    expect(m.remetente).toEqual({ jid: ANA.lid, numero: ANA.numero, lid: ANA.lid, nome: "Ana" });
    expect(m.de_mim).toBe(false);
    // liga número <-> LID para o broker
    expect(evs).toContainEqual({ tipo: "pessoa", numero: ANA.numero, lid: ANA.lid, nome: "Ana" });
    todosValidos(evs);
  });

  it("grupo com participant PN e participantAlt LID", () => {
    const m = msgDe(
      normalizarMensagem(
        grupo(
          { conversation: "oi" },
          { key: { remoteJid: GRUPO, id: "G2", fromMe: false, participant: BIA.jid, participantAlt: BIA.lid } },
        ),
        ctx,
      ),
    );
    expect(m.remetente).toMatchObject({ jid: BIA.jid, numero: BIA.numero, lid: BIA.lid });
  });

  it("grupo com participant LID sem Alt: numero null", () => {
    const m = msgDe(
      normalizarMensagem(
        grupo({ conversation: "oi" }, { key: { remoteJid: GRUPO, id: "G3", fromMe: false, participant: BIA.lid } }),
        ctx,
      ),
    );
    expect(m.remetente).toMatchObject({ jid: BIA.lid, numero: null, lid: BIA.lid });
  });

  it("sufixo de dispositivo no participant é removido", () => {
    const m = msgDe(
      normalizarMensagem(
        grupo(
          { conversation: "oi" },
          { key: { remoteJid: GRUPO, id: "G4", participant: "5500000000003:7@s.whatsapp.net" } },
        ),
        ctx,
      ),
    );
    expect(m.remetente.jid).toBe(BIA.jid);
    expect(m.remetente.numero).toBe(BIA.numero);
  });

  it("privado via LID com remoteJidAlt traz número e LID", () => {
    const evs = normalizarMensagem(
      privada({ conversation: "oi" }, { key: { remoteJid: ANA.lid, remoteJidAlt: ANA.jid, fromMe: false, id: "P1" } }),
      ctx,
    );
    const m = msgDe(evs);
    expect(m.chat_jid).toBe(ANA.lid);
    expect(m.remetente).toEqual({ jid: ANA.lid, numero: ANA.numero, lid: ANA.lid, nome: "Ana" });
    expect(evs).toContainEqual({ tipo: "pessoa", numero: ANA.numero, lid: ANA.lid, nome: "Ana" });
    expect(evs).toContainEqual({ tipo: "chat", chat_jid: ANA.lid, nome: "Ana", grupo: false });
    todosValidos(evs);
  });

  it("senderPn (Baileys 7 antigo) também é aceito", () => {
    const m = msgDe(
      normalizarMensagem(
        privada({ conversation: "oi" }, { key: { remoteJid: ANA.lid, senderPn: ANA.jid, id: "P2" } }),
        ctx,
      ),
    );
    expect(m.remetente.numero).toBe(ANA.numero);
  });

  it("fromMe: de_mim true e remetente é o dono (ctx.eu); nunca usa pushName", () => {
    const evs = normalizarMensagem(
      privada({ conversation: "enviei" }, { key: { remoteJid: ANA.jid, fromMe: true, id: "ME1" }, pushName: "Leon" }),
      ctx,
    );
    const m = msgDe(evs);
    expect(m.de_mim).toBe(true);
    expect(m.chat_jid).toBe(ANA.jid);
    expect(m.remetente).toEqual({ jid: EU.jid, numero: "5500000000001", lid: EU.lid, nome: null });
    // sem nome do interlocutor, não emite chat com nome
    expect(evs.some((e) => e.tipo === "chat")).toBe(false);
    todosValidos(evs);
  });

  it("fromMe em grupo", () => {
    const m = msgDe(
      normalizarMensagem(
        grupo({ conversation: "eu" }, { key: { remoteJid: GRUPO, fromMe: true, id: "ME2" } }),
        ctx,
      ),
    );
    expect(m.de_mim).toBe(true);
    expect(m.remetente).toMatchObject({ numero: "5500000000001", lid: EU.lid });
  });

  it("fromMe sem ctx.eu: remetente com nulls (válido pelo contrato)", () => {
    const evs = normalizarMensagem(
      privada({ conversation: "x" }, { key: { remoteJid: ANA.jid, fromMe: true, id: "ME3" } }),
      { origem: "tempo_real" },
    );
    expect(msgDe(evs).remetente).toEqual({ jid: null, numero: null, lid: null, nome: null });
    todosValidos(evs);
  });
});

describe("normalizarMensagem: edição, apagada e itens ignorados", () => {
  it("protocolMessage MESSAGE_EDIT -> edicao", () => {
    const evs = normalizarMensagem(
      privada(
        {
          protocolMessage: {
            type: 14,
            key: { remoteJid: ANA.jid, id: "3EB0ORIG", fromMe: false },
            editedMessage: { conversation: "texto corrigido" },
            timestampMs: String((TS + 60) * 1000),
          },
        },
        {},
        "3EB0EDIT",
      ),
      ctx,
    );
    expect(evs).toEqual([
      { tipo: "edicao", msg_id: "3EB0ORIG", chat_jid: ANA.jid, texto: "texto corrigido", ts: TS + 60 },
    ]);
    todosValidos(evs);
  });

  it("protocolMessage REVOKE -> apagada (privado e grupo)", () => {
    const priv = normalizarMensagem(
      privada({ protocolMessage: { type: 0, key: { remoteJid: ANA.jid, id: "3EB0APAGAR" } } }),
      ctx,
    );
    expect(priv).toEqual([{ tipo: "apagada", msg_id: "3EB0APAGAR", chat_jid: ANA.jid }]);
    const grp = normalizarMensagem(
      grupo({ protocolMessage: { type: "REVOKE", key: { remoteJid: GRUPO, id: "3EB0G" } } }),
      ctx,
    );
    expect(grp).toEqual([{ tipo: "apagada", msg_id: "3EB0G", chat_jid: GRUPO }]);
    todosValidos([...priv, ...grp]);
  });

  it("editedMessage embrulhado em messages.update -> edicao", () => {
    const evs = normalizarAtualizacao(
      {
        key: { remoteJid: GRUPO, id: "3EB0ORIG", fromMe: false, participant: ANA.lid },
        update: {
          message: { editedMessage: { message: { conversation: "novo" } } },
          messageTimestamp: TS + 5,
        },
      },
      ctx,
    );
    expect(evs).toEqual([{ tipo: "edicao", msg_id: "3EB0ORIG", chat_jid: GRUPO, texto: "novo", ts: TS + 5 }]);
    todosValidos(evs);
  });

  it("messages.update com stub REVOKE -> apagada; outras atualizações são ignoradas", () => {
    const apagada = normalizarAtualizacao(
      { key: { remoteJid: ANA.jid, id: "X1" }, update: { message: null, messageStubType: 1 } },
      ctx,
    );
    expect(apagada).toEqual([{ tipo: "apagada", msg_id: "X1", chat_jid: ANA.jid }]);
    expect(normalizarAtualizacao({ key: { remoteJid: ANA.jid, id: "X2" }, update: { status: 3 } }, ctx)).toEqual([]);
  });

  it("reações, mensagens sem conteúdo, stubs e broadcast não geram evento", () => {
    expect(normalizarMensagem(privada({ reactionMessage: { text: "👍" } }), ctx)).toEqual([]);
    expect(normalizarMensagem(privada({ pollUpdateMessage: {} }), ctx)).toEqual([]);
    expect(normalizarMensagem(privada({ senderKeyDistributionMessage: {} }), ctx)).toEqual([]);
    expect(normalizarMensagem(privada(null), ctx)).toEqual([]);
    expect(normalizarMensagem(privada({ protocolMessage: { type: 5 } }), ctx)).toEqual([]);
    expect(
      normalizarMensagem(privada({ conversation: "x" }, { key: { remoteJid: "status@broadcast", id: "S1" } }), ctx),
    ).toEqual([]);
    expect(
      normalizarMensagem(privada({ conversation: "x" }, { key: { remoteJid: "1@newsletter", id: "N1" } }), ctx),
    ).toEqual([]);
    expect(normalizarMensagem(privada({ conversation: "x" }, { key: { id: "SEMJID" } }), ctx)).toEqual([]);
    expect(normalizarMensagem(privada({ conversation: "x" }, { key: { remoteJid: ANA.jid } }), ctx)).toEqual([]);
  });
});

describe("normalizarContato e normalizarGrupo", () => {
  it("contato com id LID e phoneNumber vira pessoa", () => {
    const evs = normalizarContato({ id: ANA.lid, phoneNumber: ANA.jid, name: "Ana Souza", notify: "Ana" });
    expect(evs).toEqual([{ tipo: "pessoa", numero: ANA.numero, lid: ANA.lid, nome: "Ana Souza" }]);
    todosValidos(evs);
  });

  it("contato só com notify; grupos e sem identificador são ignorados", () => {
    expect(normalizarContato({ id: ANA.jid, notify: "Ana" })).toEqual([
      { tipo: "pessoa", numero: ANA.numero, lid: null, nome: "Ana" },
    ]);
    expect(normalizarContato({ id: GRUPO, name: "Grupo" })).toEqual([]);
    expect(normalizarContato({ id: "status@broadcast" })).toEqual([]);
  });

  it("metadados de grupo viram chat + membros (+ pessoa quando há número e LID)", () => {
    const evs = normalizarGrupo({
      id: GRUPO,
      subject: "Power Communication",
      participants: [
        { id: ANA.lid, phoneNumber: ANA.jid, admin: "superadmin" },
        { id: BIA.jid, lid: BIA.lid, admin: null },
        { id: "100000000000009@lid" },
      ],
    });
    expect(evs[0]).toEqual({ tipo: "chat", chat_jid: GRUPO, nome: "Power Communication", grupo: true });
    expect(evs[1]).toEqual({
      tipo: "membros",
      chat_jid: GRUPO,
      membros: [
        { jid: ANA.lid, numero: ANA.numero, lid: ANA.lid, admin: true },
        { jid: BIA.jid, numero: BIA.numero, lid: BIA.lid, admin: false },
        { jid: "100000000000009@lid", numero: null, lid: "100000000000009@lid", admin: false },
      ],
    });
    expect(evs).toContainEqual({ tipo: "pessoa", numero: ANA.numero, lid: ANA.lid, nome: null });
    todosValidos(evs);
  });
});

describe("contrato", () => {
  it("o validador rejeita eventos fora do contrato", () => {
    expect(validarEvento({ tipo: "mensagem" }).length).toBeGreaterThan(0);
    expect(validarEvento({ tipo: "apagada", msg_id: "a", chat_jid: "sem-arroba" })).not.toEqual([]);
    expect(validarEvento({ tipo: "x" })).not.toEqual([]);
  });
});
