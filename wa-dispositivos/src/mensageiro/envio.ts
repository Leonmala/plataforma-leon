// Envio pelo chip. Só há dois caminhos, ambos conferidos na própria blindagem (allowlist dinâmica):
//   postar: partes de prévia SÓ para o grupo de aprovações (token do verificador);
//   enviar: um texto para um destino JID (token do broker), idempotente por pending_id.
// Nada aqui registra texto: só ids, tipo e decisão.
import { createHash } from "node:crypto";

import { AllowlistEnvio, EnvioBloqueado } from "../arquivador/blindagem.js";
import { type Logger, mascarar, nomeErro } from "../arquivador/log.js";
import type { ArquivoEnvios } from "./idempotencia.js";

/** Erro com código HTTP e código estável para o chamador (nunca carrega conteúdo de mensagem). */
export class ErroApi extends Error {
  constructor(
    readonly status: number,
    readonly codigo: string,
    readonly extra: Record<string, unknown> = {},
  ) {
    super(codigo);
    this.name = "ErroApi";
  }
}

/** Parte do socket (já blindado) usada para enviar. */
export interface SocketEnvio {
  sendMessage(jid: string, conteudo: { text: string; linkPreview: null }): Promise<unknown>;
}

export interface OpcoesEnviador {
  /** Socket blindado atual (com `envio: controle`) ou null enquanto não há conexão. */
  socket: () => SocketEnvio | null;
  controle: AllowlistEnvio;
  grupoAprovacoes: string;
  registro: ArquivoEnvios;
  log: Logger;
  agora?: () => number;
}

export const MAX_PARTES = 3;
export const MAX_CHARS_PARTE = 4096;
export const MAX_CHARS_TEXTO = 4000;

const RE_PENDING_ID = /^[A-Za-z0-9_-]{8,64}$/;
const RE_DESTINO = [/^\d{6,20}@s\.whatsapp\.net$/, /^\d{6,25}@lid$/, /^\d{10,25}(-\d{5,25})?@g\.us$/];

export function destinoValido(destino: unknown): destino is string {
  return typeof destino === "string" && RE_DESTINO.some((re) => re.test(destino));
}

function idDaMensagem(resposta: unknown): string | null {
  const key = (resposta as { key?: { id?: unknown } } | null | undefined)?.key;
  return typeof key?.id === "string" && key.id !== "" ? key.id : null;
}

export class Enviador {
  private readonly emVoo = new Map<string, { hash: string; promessa: Promise<string> }>();
  private readonly agora: () => number;

  constructor(private readonly o: OpcoesEnviador) {
    this.agora = o.agora ?? (() => Date.now());
  }

  /** Envia 1..3 partes ao grupo de aprovações, em ordem. Devolve os ids na mesma ordem. */
  async postar(partes: unknown): Promise<string[]> {
    if (!Array.isArray(partes) || partes.length < 1 || partes.length > MAX_PARTES) {
      throw new ErroApi(400, "partes_invalidas");
    }
    for (const p of partes) {
      if (typeof p !== "string" || p.trim() === "" || p.length > MAX_CHARS_PARTE) throw new ErroApi(400, "partes_invalidas");
    }
    const sock = this.o.socket();
    if (!sock) throw new ErroApi(503, "sem_conexao");
    const ids: string[] = [];
    for (const parte of partes as string[]) {
      try {
        ids.push(await this.transmitir(sock, this.o.grupoAprovacoes, parte));
      } catch (e) {
        this.o.log.error({ erro: nomeErro(e), enviadas: ids.length, total: partes.length }, "falha ao postar no grupo de aprovações");
        throw new ErroApi(502, "falha_envio", { ids });
      }
    }
    this.o.log.info({ rota: "postar", partes: ids.length, ids }, "prévia postada no grupo de aprovações");
    return ids;
  }

  /** Envia um texto a um destino, uma única vez por pending_id. Devolve o msg_id. */
  async enviar(pendingId: unknown, destino: unknown, texto: unknown): Promise<{ msg_id: string; repetido: boolean }> {
    if (typeof pendingId !== "string" || !RE_PENDING_ID.test(pendingId)) throw new ErroApi(400, "pending_id_invalido");
    if (!destinoValido(destino)) throw new ErroApi(400, "destino_invalido");
    if (typeof texto !== "string" || texto.trim() === "" || texto.length > MAX_CHARS_TEXTO) {
      throw new ErroApi(400, "texto_invalido");
    }
    // O grupo de aprovações é só da verificação: um agente não pode escrever lá fingindo ser uma prévia.
    if (destino === this.o.grupoAprovacoes) {
      this.o.log.error({ rota: "enviar", pending_id: pendingId }, "destino proibido: grupo de aprovações");
      throw new ErroApi(403, "destino_proibido");
    }
    const hash = createHash("sha256").update(`${destino}\n${texto}`).digest("hex");

    const voando = this.emVoo.get(pendingId);
    if (voando) {
      if (voando.hash !== hash) throw new ErroApi(409, "pending_id_conflito");
      return { msg_id: await voando.promessa, repetido: true };
    }
    const reg = this.o.registro.obter(pendingId);
    if (reg) {
      if (reg.hash !== hash) throw new ErroApi(409, "pending_id_conflito");
      if (reg.estado === "enviado" && reg.msg_id) {
        this.o.log.info({ rota: "enviar", pending_id: pendingId, msg_id: reg.msg_id }, "reenvio ignorado (idempotente)");
        return { msg_id: reg.msg_id, repetido: true };
      }
      // "enviando" sem desfecho: o processo caiu ou o envio falhou depois de começar. Não dá para saber se saiu.
      throw new ErroApi(409, "estado_incerto");
    }
    const sock = this.o.socket();
    if (!sock) throw new ErroApi(503, "sem_conexao");

    const promessa = this.executar(sock, pendingId, destino, texto, hash);
    this.emVoo.set(pendingId, { hash, promessa });
    try {
      return { msg_id: await promessa, repetido: false };
    } finally {
      this.emVoo.delete(pendingId);
    }
  }

  private async executar(sock: SocketEnvio, pendingId: string, destino: string, texto: string, hash: string): Promise<string> {
    try {
      this.o.registro.gravar(pendingId, { estado: "enviando", hash, ts: this.agora() });
    } catch (e) {
      this.o.log.error({ erro: nomeErro(e), pending_id: pendingId }, "não foi possível gravar o registro de envio; nada enviado");
      throw new ErroApi(500, "registro_indisponivel");
    }
    let msgId: string;
    try {
      msgId = await this.transmitir(sock, destino, texto);
    } catch (e) {
      if (e instanceof EnvioBloqueado) {
        // A blindagem barrou: nada saiu, o registro pode ser desfeito.
        this.o.registro.remover(pendingId);
        throw new ErroApi(403, "bloqueado");
      }
      this.o.log.error({ erro: nomeErro(e), pending_id: pendingId, destino: mascarar(destino) }, "falha ao enviar; estado incerto");
      throw new ErroApi(502, "falha_envio");
    }
    try {
      this.o.registro.gravar(pendingId, { estado: "enviado", hash, msg_id: msgId, ts: this.agora() });
    } catch (e) {
      this.o.log.error({ erro: nomeErro(e), pending_id: pendingId, msg_id: msgId }, "enviado, mas o registro não foi atualizado");
    }
    this.o.log.info({ rota: "enviar", pending_id: pendingId, msg_id: msgId, destino: mascarar(destino) }, "mensagem enviada");
    return msgId;
  }

  /** Abre a permissão do destino só durante a chamada ao socket (a blindagem confere de novo). */
  private async transmitir(sock: SocketEnvio, destino: string, texto: string): Promise<string> {
    const fechar = this.o.controle.permitir(destino);
    try {
      const resposta = await sock.sendMessage(destino, { text: texto, linkPreview: null });
      const id = idDaMensagem(resposta);
      if (id === null) throw new Error("envio sem id de mensagem");
      return id;
    } finally {
      fechar();
    }
  }
}
