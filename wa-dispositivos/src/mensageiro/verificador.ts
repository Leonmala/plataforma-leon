// Cliente do verificador (POST /eventos e /heartbeat, rede interna, sem proxy): fila em memória serializada com
// nova tentativa curta. Nunca registra o corpo dos eventos: só tipo, id e decisão.
import { type Logger, nomeErro } from "../arquivador/log.js";
import { lerToken } from "./autenticacao.js";
import type { EventoVerificador } from "./eventos.js";

export interface OpcoesClienteVerificador {
  /** Ex.: http://verificador:8800 */
  baseUrl: string;
  /** Arquivo com o token que o mensageiro apresenta ao verificador (relido a cada envio). */
  tokenFile: string;
  log: Logger;
  fetch?: typeof fetch;
  /** Espera entre tentativas, em ms (padrão 1 s e 3 s: 3 tentativas ao todo). */
  esperasMs?: number[];
  esperar?: (ms: number) => Promise<void>;
  timeoutMs?: number;
  maxFila?: number;
  agora?: () => number;
}

type Resultado = "ok" | "definitivo" | "tentar_de_novo";

export class ClienteVerificador {
  private readonly o: Required<Omit<OpcoesClienteVerificador, "fetch">> & { fetch: typeof fetch };
  private cadeia: Promise<void> = Promise.resolve();
  private naFila = 0;

  constructor(opcoes: OpcoesClienteVerificador) {
    this.o = {
      fetch: opcoes.fetch ?? globalThis.fetch.bind(globalThis),
      esperasMs: opcoes.esperasMs ?? [1000, 3000],
      esperar: opcoes.esperar ?? ((ms) => new Promise((r) => setTimeout(r, ms))),
      timeoutMs: opcoes.timeoutMs ?? 10_000,
      maxFila: opcoes.maxFila ?? 200,
      agora: opcoes.agora ?? (() => Date.now()),
      baseUrl: opcoes.baseUrl.replace(/\/+$/, ""),
      tokenFile: opcoes.tokenFile,
      log: opcoes.log,
    };
  }

  /** Enfileira o evento (ordem preservada). Fila cheia: o evento novo é descartado e registrado. */
  enviarEvento(ev: EventoVerificador): void {
    if (this.naFila >= this.o.maxFila) {
      this.o.log.warn({ tipo: ev.tipo, decisao: "descartado_fila_cheia" }, "fila do verificador cheia");
      return;
    }
    this.naFila += 1;
    this.cadeia = this.cadeia
      .then(() => this.entregar(ev))
      .catch(() => undefined)
      .finally(() => {
        this.naFila -= 1;
      });
  }

  /** Um heartbeat (sem fila: se falhar, o próximo vem em 60 s). true se o verificador aceitou. */
  async heartbeat(): Promise<boolean> {
    const r = await this.postar("/heartbeat", { ts: Math.floor(this.o.agora() / 1000), conectado: true });
    if (r !== "ok") this.o.log.warn({ rota: "heartbeat", decisao: "falhou" }, "heartbeat não entregue");
    return r === "ok";
  }

  /** Espera a fila esvaziar (testes e desligamento). */
  async ocioso(): Promise<void> {
    let atual: Promise<void>;
    do {
      atual = this.cadeia;
      await atual;
    } while (atual !== this.cadeia);
  }

  private async entregar(ev: EventoVerificador): Promise<void> {
    const tentativas = this.o.esperasMs.length + 1;
    for (let i = 0; i < tentativas; i++) {
      const r = await this.postar("/eventos", ev);
      if (r === "ok") {
        this.o.log.info({ rota: "eventos", tipo: ev.tipo, msg_id: ev.msg_id, decisao: "encaminhado" }, "evento entregue ao verificador");
        return;
      }
      if (r === "definitivo") break;
      const espera = this.o.esperasMs[i];
      if (espera !== undefined) await this.o.esperar(espera);
    }
    this.o.log.error({ rota: "eventos", tipo: ev.tipo, msg_id: ev.msg_id, decisao: "perdido" }, "evento não entregue ao verificador");
  }

  private async postar(caminho: string, corpo: object): Promise<Resultado> {
    const token = lerToken(this.o.tokenFile);
    if (token === null) {
      this.o.log.error({ rota: caminho }, "token do mensageiro ilegível ou curto demais");
      return "tentar_de_novo";
    }
    try {
      const resp = await this.o.fetch(`${this.o.baseUrl}${caminho}`, {
        method: "POST",
        headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
        body: JSON.stringify(corpo),
        signal: AbortSignal.timeout(this.o.timeoutMs),
      });
      await resp.arrayBuffer().catch(() => undefined); // libera a conexão; o corpo não é usado nem registrado
      if (resp.ok) return "ok";
      this.o.log.warn({ rota: caminho, status: resp.status }, "verificador recusou");
      return resp.status >= 500 || resp.status === 429 ? "tentar_de_novo" : "definitivo";
    } catch (e) {
      this.o.log.warn({ rota: caminho, erro: nomeErro(e) }, "falha de rede ao falar com o verificador");
      return "tentar_de_novo";
    }
  }
}
