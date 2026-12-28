// Normalizador: mensagens/atualizações/contatos/grupos do Baileys 7 -> eventos do contrato de ingest.
// Entradas são tipadas de forma estrutural e frouxa (sem importar os tipos do Baileys) para que os testes
// usem fixtures simples e a camada não quebre com mudança de tipos da biblioteca.
import type {
  EventoApagada,
  EventoChat,
  EventoEdicao,
  EventoIngest,
  EventoMembros,
  EventoMensagem,
  EventoPessoa,
  Membro,
  Origem,
  Remetente,
  TipoMsg,
} from "./tipos.js";

export interface ChaveWA {
  id?: string | null;
  remoteJid?: string | null;
  fromMe?: boolean | null;
  participant?: string | null;
  remoteJidAlt?: string | null;
  participantAlt?: string | null;
  senderPn?: string | null;
  participantPn?: string | null;
}

export interface MensagemWA {
  key: ChaveWA;
  message?: object | null;
  messageTimestamp?: unknown;
  pushName?: string | null;
  messageStubType?: number | null;
}

export interface AtualizacaoWA {
  key: ChaveWA;
  update: {
    message?: object | null;
    messageStubType?: number | null;
    messageTimestamp?: unknown;
    [outro: string]: unknown;
  };
}

export interface ContatoWA {
  id: string;
  lid?: string | null;
  phoneNumber?: string | null;
  name?: string | null;
  notify?: string | null;
  verifiedName?: string | null;
}

export interface ParticipanteWA {
  id: string;
  lid?: string | null;
  phoneNumber?: string | null;
  admin?: "admin" | "superadmin" | null;
  isAdmin?: boolean;
  isSuperAdmin?: boolean;
}

export interface GrupoWA {
  id: string;
  subject?: string | null;
  participants?: ParticipanteWA[];
}

export interface ContextoNormalizacao {
  origem: Origem;
  /** Identidade do dono do número (sock.user), usada nas mensagens fromMe. */
  eu?: { jid?: string | null; lid?: string | null } | undefined;
  /** Relógio em ms (só para mensagem sem timestamp). */
  agora?: () => number;
}

type Obj = Record<string, unknown>;

const STUB_REVOKE = 1;
const PROTOCOLO_REVOKE = 0;
const PROTOCOLO_EDICAO = 14;

function obj(v: unknown): Obj | null {
  return typeof v === "object" && v !== null && !Array.isArray(v) ? (v as Obj) : null;
}

function texto(v: unknown): string | null {
  return typeof v === "string" && v !== "" ? v : null;
}

// ---------------------------------------------------------------------------------------- JIDs

/** Forma canônica: sem sufixo de dispositivo (`:12`), `@c.us` -> `@s.whatsapp.net`. null se não for JID. */
export function canonizarJid(jid: string | null | undefined): string | null {
  if (typeof jid !== "string") return null;
  const m = /^([^@:]+)(?::\d+)?@([^@]+)$/.exec(jid.trim());
  if (!m) return null;
  const usuario = m[1] ?? "";
  const dominio = m[2] === "c.us" ? "s.whatsapp.net" : (m[2] ?? "");
  return `${usuario}@${dominio}`;
}

export function ehGrupo(jid: string): boolean {
  return jid.endsWith("@g.us");
}

export function ehLid(jid: string | null): boolean {
  return jid !== null && jid.endsWith("@lid");
}

export function ehNumero(jid: string | null): boolean {
  return jid !== null && jid.endsWith("@s.whatsapp.net");
}

function ignorarChat(jid: string): boolean {
  return jid.endsWith("@broadcast") || jid.endsWith("@newsletter");
}

/** Classifica identificadores (qualquer ordem) em jid primário, número (só dígitos) e LID. */
export function classificarIds(...ids: Array<string | null | undefined>): {
  jid: string | null;
  numero: string | null;
  lid: string | null;
} {
  const canon = ids.map(canonizarJid).filter((j): j is string => j !== null);
  const pn = canon.find(ehNumero) ?? null;
  const lid = canon.find(ehLid) ?? null;
  const usuario = pn ? pn.slice(0, pn.indexOf("@")) : null;
  return {
    jid: canon[0] ?? null,
    numero: usuario !== null && /^\d+$/.test(usuario) ? usuario : null,
    lid,
  };
}

/** Todos os JIDs que podem identificar a conversa da chave (para o filtro de exclusão). */
export function idsDaConversa(key: ChaveWA): string[] {
  const chat = canonizarJid(key.remoteJid);
  if (chat === null) return [];
  if (ehGrupo(chat)) return [chat];
  return [chat, key.remoteJidAlt, key.senderPn].map(canonizarJid).filter((j): j is string => j !== null);
}

/** JIDs do autor da mensagem em grupo (vazio se fromMe ou conversa privada). */
export function idsDoAutor(key: ChaveWA): string[] {
  if (key.fromMe) return [];
  const chat = canonizarJid(key.remoteJid);
  if (chat !== null && !ehGrupo(chat)) return idsDaConversa(key);
  return [key.participant, key.participantAlt, key.participantPn, key.senderPn]
    .map(canonizarJid)
    .filter((j): j is string => j !== null);
}

// -------------------------------------------------------------------------------------- tempo

function paraNumero(v: unknown): number | null {
  if (typeof v === "number") return Number.isFinite(v) ? v : null;
  if (typeof v === "string" && /^\d+$/.test(v)) return Number(v);
  const o = obj(v);
  if (o) {
    if (typeof o["toNumber"] === "function") {
      const n = (o["toNumber"] as () => unknown)();
      return typeof n === "number" ? n : null;
    }
    if (typeof o["low"] === "number") {
      const alto = typeof o["high"] === "number" ? o["high"] : 0;
      return alto * 4294967296 + (o["low"] >>> 0);
    }
  }
  return null;
}

function tsSegundos(v: unknown, ctx: ContextoNormalizacao): number {
  const n = paraNumero(v);
  if (n !== null && n > 0) return Math.floor(n);
  return Math.floor((ctx.agora ? ctx.agora() : Date.now()) / 1000);
}

// ----------------------------------------------------------------------------------- conteúdo

const ENVELOPES = [
  "ephemeralMessage",
  "viewOnceMessage",
  "viewOnceMessageV2",
  "viewOnceMessageV2Extension",
  "documentWithCaptionMessage",
  "editedMessage",
  "deviceSentMessage",
  "botInvokeMessage",
];

const TIPOS: Record<string, TipoMsg> = {
  conversation: "texto",
  extendedTextMessage: "texto",
  imageMessage: "imagem",
  audioMessage: "audio",
  videoMessage: "video",
  ptvMessage: "video",
  documentMessage: "documento",
  stickerMessage: "figurinha",
  contactMessage: "contato",
  contactsArrayMessage: "contato",
  locationMessage: "localizacao",
  liveLocationMessage: "localizacao",
  pollCreationMessage: "enquete",
  pollCreationMessageV2: "enquete",
  pollCreationMessageV3: "enquete",
};

/** Conteúdos que não são mensagens do usuário (reações, votos, chaves, metadados). */
const IGNORADOS = new Set([
  "reactionMessage",
  "encReactionMessage",
  "pollUpdateMessage",
  "keepInChatMessage",
  "pinInChatMessage",
  "senderKeyDistributionMessage",
  "messageContextInfo",
  "encEventResponseMessage",
]);

function desembrulhar(message: object): Obj {
  let atual = message as Obj;
  for (let i = 0; i < 6; i++) {
    let interno: Obj | null = null;
    for (const env of ENVELOPES) {
      const e = obj(atual[env]);
      const m = e ? obj(e["message"]) : null;
      if (m) {
        interno = m;
        break;
      }
    }
    if (!interno) break;
    atual = interno;
  }
  return atual;
}

interface Conteudo {
  tipo: TipoMsg;
  texto: string | null;
  citada: string | null;
}

function extrairConteudo(message: object | null | undefined): Conteudo | null {
  if (!message) return null;
  const c = desembrulhar(message);
  const chaves = Object.keys(c).filter((k) => !IGNORADOS.has(k) && c[k] !== null && c[k] !== undefined);
  if (chaves.length === 0) return null;
  const principal = chaves.find((k) => k in TIPOS) ?? chaves[0] ?? "";
  if (principal === "protocolMessage") return null;
  const tipo = TIPOS[principal] ?? "outro";
  const corpo = obj(c[principal]);
  let t: string | null = null;
  if (principal === "conversation") t = texto(c[principal]);
  else if (corpo) {
    if (principal === "extendedTextMessage") t = texto(corpo["text"]);
    else if (tipo === "imagem" || tipo === "video" || tipo === "documento") t = texto(corpo["caption"]);
    else if (tipo === "enquete") t = texto(corpo["name"]);
  }
  const ctxInfo = corpo ? obj(corpo["contextInfo"]) : null;
  return { tipo, texto: t, citada: ctxInfo ? texto(ctxInfo["stanzaId"]) : null };
}

/** Texto (ou legenda) de um conteúdo de mensagem; null se não houver. */
export function extrairTexto(message: object | null | undefined): string | null {
  return extrairConteudo(message)?.texto ?? null;
}

/** A mensagem é encaminhada? (contextInfo.isForwarded ou forwardingScore > 0 no conteúdo principal). */
export function ehEncaminhada(message: object | null | undefined): boolean {
  if (!message) return false;
  const c = desembrulhar(message);
  for (const k of Object.keys(c)) {
    const corpo = obj(c[k]);
    const info = corpo ? obj(corpo["contextInfo"]) : null;
    if (!info) continue;
    const pontos = paraNumero(info["forwardingScore"]);
    if (info["isForwarded"] === true || (pontos !== null && pontos > 0)) return true;
  }
  return false;
}

// ----------------------------------------------------------------------------------- remetente

function remetenteDe(msg: MensagemWA, chat: string, ctx: ContextoNormalizacao): Remetente {
  const key = msg.key;
  if (key.fromMe) {
    const ids = classificarIds(
      ehGrupo(chat) ? key.participant : null,
      ctx.eu?.jid,
      ctx.eu?.lid,
      ehGrupo(chat) ? key.participantAlt : null,
    );
    return { jid: ids.jid, numero: ids.numero, lid: ids.lid, nome: null };
  }
  const ids = ehGrupo(chat)
    ? classificarIds(key.participant, key.participantAlt, key.participantPn, key.senderPn)
    : classificarIds(chat, key.remoteJidAlt, key.senderPn);
  return { ...ids, nome: texto(msg.pushName) };
}

function pessoaDe(r: Remetente): EventoPessoa | null {
  if (r.numero === null && r.lid === null) return null;
  if (r.nome === null && !(r.numero !== null && r.lid !== null)) return null;
  return { tipo: "pessoa", numero: r.numero, lid: r.lid, nome: r.nome };
}

// ------------------------------------------------------------------------------- mensagens

function tipoProtocolo(v: unknown): "revoke" | "edicao" | null {
  if (v === PROTOCOLO_REVOKE || v === "REVOKE") return "revoke";
  if (v === PROTOCOLO_EDICAO || v === "MESSAGE_EDIT") return "edicao";
  return null;
}

export function normalizarMensagem(msg: MensagemWA, ctx: ContextoNormalizacao): EventoIngest[] {
  const chat = canonizarJid(msg.key.remoteJid);
  const id = texto(msg.key.id);
  if (chat === null || id === null || ignorarChat(chat) || !msg.message) return [];

  const embrulho = desembrulhar(msg.message);
  const protocolo = obj(embrulho["protocolMessage"]);
  if (protocolo) {
    const alvo = obj(protocolo["key"]);
    const alvoId = alvo ? texto(alvo["id"]) : null;
    const t = tipoProtocolo(protocolo["type"]);
    if (alvoId === null || t === null) return [];
    if (t === "revoke") return [{ tipo: "apagada", msg_id: alvoId, chat_jid: chat }];
    const ms = paraNumero(protocolo["timestampMs"]);
    return [
      {
        tipo: "edicao",
        msg_id: alvoId,
        chat_jid: chat,
        texto: extrairTexto(obj(protocolo["editedMessage"])),
        ts: ms !== null && ms > 0 ? Math.floor(ms / 1000) : tsSegundos(msg.messageTimestamp, ctx),
      },
    ];
  }

  const conteudo = extrairConteudo(msg.message);
  if (!conteudo) return [];
  const remetente = remetenteDe(msg, chat, ctx);
  const eventos: EventoIngest[] = [];
  if (!ehGrupo(chat) && !msg.key.fromMe && remetente.nome !== null) {
    eventos.push({ tipo: "chat", chat_jid: chat, nome: remetente.nome, grupo: false });
  }
  const pessoa = pessoaDe(remetente);
  if (pessoa) eventos.push(pessoa);
  const mensagem: EventoMensagem = {
    tipo: "mensagem",
    msg_id: id,
    chat_jid: chat,
    de_mim: msg.key.fromMe === true,
    ts: tsSegundos(msg.messageTimestamp, ctx),
    remetente,
    tipo_msg: conteudo.tipo,
    texto: conteudo.texto,
    citada_id: conteudo.citada,
    origem: ctx.origem,
  };
  eventos.push(mensagem);
  return eventos;
}

/** `messages.update`: edição (editedMessage) e apagada para todos (stub REVOKE). O resto é ignorado. */
export function normalizarAtualizacao(upd: AtualizacaoWA, ctx: ContextoNormalizacao): EventoIngest[] {
  const chat = canonizarJid(upd.key.remoteJid);
  const id = texto(upd.key.id);
  if (chat === null || id === null || ignorarChat(chat)) return [];
  if (upd.update.messageStubType === STUB_REVOKE) {
    const apagada: EventoApagada = { tipo: "apagada", msg_id: id, chat_jid: chat };
    return [apagada];
  }
  const m = obj(upd.update.message);
  const editada = m ? obj(m["editedMessage"]) : null;
  if (editada) {
    const edicao: EventoEdicao = {
      tipo: "edicao",
      msg_id: id,
      chat_jid: chat,
      texto: extrairTexto(obj(editada["message"])),
      ts: tsSegundos(upd.update.messageTimestamp, ctx),
    };
    return [edicao];
  }
  return [];
}

// ---------------------------------------------------------------------- contatos e grupos

export function normalizarContato(c: ContatoWA): EventoIngest[] {
  const base = canonizarJid(c.id);
  if (base === null || ehGrupo(base) || ignorarChat(base)) return [];
  const ids = classificarIds(base, c.lid, c.phoneNumber);
  if (ids.numero === null && ids.lid === null) return [];
  const nome = texto(c.name) ?? texto(c.notify) ?? texto(c.verifiedName);
  const pessoa: EventoPessoa = { tipo: "pessoa", numero: ids.numero, lid: ids.lid, nome };
  return [pessoa];
}

export function membrosDe(participantes: ParticipanteWA[]): Membro[] {
  return participantes.map((p) => {
    const ids = classificarIds(p.id, p.lid, p.phoneNumber);
    return {
      jid: ids.jid,
      numero: ids.numero,
      lid: ids.lid,
      admin: p.admin === "admin" || p.admin === "superadmin" || p.isAdmin === true || p.isSuperAdmin === true,
    };
  });
}

export function normalizarGrupo(g: GrupoWA): EventoIngest[] {
  const jid = canonizarJid(g.id);
  if (jid === null || !ehGrupo(jid)) return [];
  const chat: EventoChat = { tipo: "chat", chat_jid: jid, nome: texto(g.subject), grupo: true };
  const eventos: EventoIngest[] = [chat];
  const membros = membrosDe(g.participants ?? []);
  if (membros.length > 0) {
    const ev: EventoMembros = { tipo: "membros", chat_jid: jid, membros };
    eventos.push(ev);
    for (const m of membros) {
      if (m.numero !== null && m.lid !== null) {
        eventos.push({ tipo: "pessoa", numero: m.numero, lid: m.lid, nome: null });
      }
    }
  }
  return eventos;
}
