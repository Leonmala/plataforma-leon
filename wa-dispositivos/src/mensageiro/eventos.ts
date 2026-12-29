// Eventos do grupo de aprovações no formato do verificador (POST /eventos). Tudo que NÃO é desse grupo é descartado
// no primeiro ponto (antes de qualquer normalização): não grava, não baixa mídia, não repassa.
// Reaproveita a normalização do arquivador (texto, citada, edição, apagada); aqui só se escolhe e se reformata.
import {
  type AtualizacaoWA,
  type GrupoWA,
  type MensagemWA,
  canonizarJid,
  ehEncaminhada,
  normalizarAtualizacao,
  normalizarMensagem,
} from "../arquivador/normalizar.js";

export type TipoEventoVerificador = "mensagem" | "edicao" | "apagada" | "participantes";

export interface EventoVerificador {
  tipo: TipoEventoVerificador;
  /** Sempre o grupo de aprovações. */
  remoteJid: string;
  /** Autor sem sufixo de aparelho (LID ou número); null se a chave não trouxe. */
  participant: string | null;
  /** Identificador alternativo do autor (número quando `participant` é LID), se houver. */
  participant_alt: string | null;
  fromMe: boolean;
  isForwarded: boolean;
  /** Id da mensagem citada (stanzaId) — a prévia respondida. */
  stanzaId_citada: string | null;
  /** Id da mensagem (nova, editada ou apagada). null em `participantes`. */
  msg_id: string | null;
  /** Texto só nas mensagens novas de texto; edição/apagada/participantes vão sem texto. */
  texto: string | null;
  ts: number;
  /** Só em `participantes`: todos os identificadores (número e LID) dos membros atuais do grupo. */
  participantes?: string[];
  /** Só em `participantes`: lista montada só com o que o evento trouxe (a consulta ao grupo falhou). */
  parcial?: boolean;
}

export interface ContextoEventos {
  grupo: string;
  eu?: () => { jid?: string | null; lid?: string | null } | undefined;
  agora?: () => number;
}

function doGrupo(remoteJid: string | null | undefined, grupo: string): boolean {
  return canonizarJid(remoteJid) === grupo;
}

function segundos(ctx: ContextoEventos): number {
  return Math.floor((ctx.agora ? ctx.agora() : Date.now()) / 1000);
}

type Chave = MensagemWA["key"];

function base(grupo: string, key: Chave, ts: number): Omit<EventoVerificador, "tipo" | "msg_id" | "texto" | "stanzaId_citada" | "isForwarded"> {
  return {
    remoteJid: grupo,
    participant: canonizarJid(key.participant),
    participant_alt: canonizarJid(key.participantAlt ?? key.participantPn ?? key.senderPn),
    fromMe: key.fromMe === true,
    ts,
  };
}

/** Mensagem/edição/apagada vindas de `messages.upsert`. Vazio se não for do grupo ou não interessar. */
export function eventosDeMensagem(msg: MensagemWA, ctx: ContextoEventos): EventoVerificador[] {
  if (!doGrupo(msg.key.remoteJid, ctx.grupo)) return [];
  const eu = ctx.eu?.();
  const normalizados = normalizarMensagem(msg, { origem: "tempo_real", ...(eu ? { eu } : {}), ...(ctx.agora ? { agora: ctx.agora } : {}) });
  const saida: EventoVerificador[] = [];
  for (const ev of normalizados) {
    if (ev.tipo === "mensagem") {
      if (ev.tipo_msg !== "texto") continue; // só texto interessa a quem aprova
      saida.push({
        tipo: "mensagem",
        ...base(ctx.grupo, msg.key, ev.ts),
        isForwarded: ehEncaminhada(msg.message),
        stanzaId_citada: ev.citada_id,
        msg_id: ev.msg_id,
        texto: ev.texto,
      });
    } else if (ev.tipo === "edicao") {
      saida.push({ tipo: "edicao", ...base(ctx.grupo, msg.key, ev.ts), isForwarded: false, stanzaId_citada: null, msg_id: ev.msg_id, texto: null });
    } else if (ev.tipo === "apagada") {
      saida.push({ tipo: "apagada", ...base(ctx.grupo, msg.key, segundos(ctx)), isForwarded: false, stanzaId_citada: null, msg_id: ev.msg_id, texto: null });
    }
  }
  return saida;
}

/** Edição/apagada vindas de `messages.update`. */
export function eventosDeAtualizacao(upd: AtualizacaoWA, ctx: ContextoEventos): EventoVerificador[] {
  if (!doGrupo(upd.key.remoteJid, ctx.grupo)) return [];
  const normalizados = normalizarAtualizacao(upd, { origem: "tempo_real", ...(ctx.agora ? { agora: ctx.agora } : {}) });
  const saida: EventoVerificador[] = [];
  for (const ev of normalizados) {
    if (ev.tipo === "edicao") {
      saida.push({ tipo: "edicao", ...base(ctx.grupo, upd.key, ev.ts), isForwarded: false, stanzaId_citada: null, msg_id: ev.msg_id, texto: null });
    } else if (ev.tipo === "apagada") {
      saida.push({ tipo: "apagada", ...base(ctx.grupo, upd.key, segundos(ctx)), isForwarded: false, stanzaId_citada: null, msg_id: ev.msg_id, texto: null });
    }
  }
  return saida;
}

/** Todos os identificadores (número e LID, sem sufixo de aparelho) dos membros, sem repetição e em ordem estável. */
export function identificadoresDosMembros(meta: GrupoWA): string[] {
  const ids = new Set<string>();
  for (const p of meta.participants ?? []) {
    for (const bruto of [p.id, p.lid, p.phoneNumber]) {
      const j = canonizarJid(bruto);
      if (j !== null) ids.add(j);
    }
  }
  return [...ids].sort();
}

/** Evento `participantes` do grupo: lista completa dos membros (ou só o que o evento trouxe, com `parcial`). */
export function eventoParticipantes(ctx: ContextoEventos, participantes: string[], parcial: boolean): EventoVerificador {
  return {
    tipo: "participantes",
    remoteJid: ctx.grupo,
    participant: null,
    participant_alt: null,
    fromMe: false,
    isForwarded: false,
    stanzaId_citada: null,
    msg_id: null,
    texto: null,
    ts: segundos(ctx),
    participantes,
    ...(parcial ? { parcial: true } : {}),
  };
}
