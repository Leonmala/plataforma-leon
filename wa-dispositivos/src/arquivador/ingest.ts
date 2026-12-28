// Cliente de ingest: lotes (<=200 eventos ou 2 s) -> POST /ingest/wa com Bearer; fila em disco (JSONL) com
// nova tentativa exponencial; itens com mais de 24 h são descartados com log. Nunca loga texto de mensagem.
import { randomBytes } from "node:crypto";
import { mkdirSync, readFileSync, readdirSync, renameSync, unlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import type { Logger } from "./log.js";
import type { EventoIngest, ListaExclusao } from "./tipos.js";

export interface OpcoesIngest {
  /** Ex.: http://broker:8701 */
  baseUrl: string;
  tokenFile: string;
  filaDir: string;
  log: Logger;
  fetch?: typeof fetch;
  /** Relógio em ms (testes). */
  agora?: () => number;
  /** false desliga os timers (janela de 2 s e nova tentativa): os testes chamam flush()/drenar(). */
  agendar?: boolean;
  maxEventosLote?: number;
  maxBytesLote?: number;
  janelaMs?: number;
  idadeMaxMs?: number;
  backoffInicialMs?: number;
  backoffMaxMs?: number;
  timeoutMs?: number;
}

interface Item {
  t: number;
  e: EventoIngest;
}

type Resultado = "ok" | "rejeitado" | "falha";

/** Só nome/código do erro: a mensagem pode conter dados de quem chamou. */
function resumoErro(e: unknown): { erro: string; codigo?: string } {
  const o = typeof e === "object" && e !== null ? (e as { name?: unknown; code?: unknown; cause?: unknown }) : {};
  const causa = typeof o.cause === "object" && o.cause !== null ? (o.cause as { code?: unknown }) : {};
  const codigo = typeof o.code === "string" ? o.code : typeof causa.code === "string" ? causa.code : undefined;
  const r: { erro: string; codigo?: string } = { erro: typeof o.name === "string" ? o.name : "Erro" };
  if (codigo !== undefined) r.codigo = codigo;
  return r;
}

export class ClienteIngest {
  private readonly o: Required<Omit<OpcoesIngest, "fetch">> & { fetch: typeof fetch };
  private memoria: Item[] = [];
  private bytesMemoria = 0;
  private flushAgendado = false;
  private timerJanela: ReturnType<typeof setTimeout> | null = null;
  private timerRetry: ReturnType<typeof setTimeout> | null = null;
  private cadeia: Promise<void> = Promise.resolve();
  private falhasSeguidas = 0;
  private seq = 0;
  private parado = false;

  constructor(opcoes: OpcoesIngest) {
    this.o = {
      fetch: opcoes.fetch ?? globalThis.fetch.bind(globalThis),
      agora: opcoes.agora ?? (() => Date.now()),
      agendar: opcoes.agendar ?? true,
      maxEventosLote: opcoes.maxEventosLote ?? 200,
      maxBytesLote: opcoes.maxBytesLote ?? 2_000_000,
      janelaMs: opcoes.janelaMs ?? 2000,
      idadeMaxMs: opcoes.idadeMaxMs ?? 24 * 3600 * 1000,
      backoffInicialMs: opcoes.backoffInicialMs ?? 1000,
      backoffMaxMs: opcoes.backoffMaxMs ?? 300_000,
      timeoutMs: opcoes.timeoutMs ?? 15_000,
      baseUrl: opcoes.baseUrl.replace(/\/+$/, ""),
      tokenFile: opcoes.tokenFile,
      filaDir: opcoes.filaDir,
      log: opcoes.log,
    };
    mkdirSync(this.o.filaDir, { recursive: true, mode: 0o700 });
    for (const n of readdirSync(this.o.filaDir)) {
      if (n.endsWith(".tmp")) this.apagar(join(this.o.filaDir, n));
    }
  }

  // ------------------------------------------------------------------------------ API pública

  enfileirar(evento: EventoIngest): void {
    if (this.parado) return;
    this.memoria.push({ t: this.o.agora(), e: evento });
    this.bytesMemoria += Buffer.byteLength(JSON.stringify(evento));
    if (this.memoria.length >= this.o.maxEventosLote || this.bytesMemoria >= this.o.maxBytesLote) {
      this.dispararFlush();
    } else if (this.o.agendar && this.timerJanela === null) {
      this.timerJanela = setTimeout(() => {
        this.timerJanela = null;
        this.dispararFlush();
      }, this.o.janelaMs);
    }
  }

  /** Grava o que está em memória na fila em disco e tenta enviar tudo. */
  flush(): Promise<void> {
    return this.encadear(async () => {
      this.flushAgendado = false;
      this.limparJanela();
      this.persistirMemoria();
      await this.drenarInterno();
    });
  }

  /** Tenta enviar o que está na fila em disco (sem esperar o backoff). */
  drenar(): Promise<void> {
    return this.encadear(() => this.drenarInterno());
  }

  atrasoAtualMs(): number {
    if (this.falhasSeguidas === 0) return 0;
    return Math.min(this.o.backoffMaxMs, this.o.backoffInicialMs * 2 ** (this.falhasSeguidas - 1));
  }

  /** GET /ingest/exclusoes. null se o broker não respondeu corretamente. */
  async buscarExclusoes(): Promise<ListaExclusao | null> {
    const token = this.lerToken();
    if (token === null) return null;
    try {
      const r = await this.o.fetch(`${this.o.baseUrl}/ingest/exclusoes`, {
        method: "GET",
        headers: { authorization: `Bearer ${token}` },
        signal: AbortSignal.timeout(this.o.timeoutMs),
      });
      if (!r.ok) {
        this.o.log.error({ status: r.status }, "exclusões: broker recusou a consulta");
        return null;
      }
      const corpo = (await r.json()) as { jids?: unknown; nomes?: unknown };
      const ehLista = (v: unknown): v is string[] => Array.isArray(v) && v.every((x) => typeof x === "string");
      if (!ehLista(corpo.jids) || !ehLista(corpo.nomes)) {
        this.o.log.error({}, "exclusões: resposta do broker fora do formato");
        return null;
      }
      return { jids: corpo.jids, nomes: corpo.nomes };
    } catch (e) {
      this.o.log.warn(resumoErro(e), "exclusões: falha ao consultar o broker");
      return null;
    }
  }

  /** Grava o que sobrou em memória no disco, tenta enviar e desliga os timers. */
  async parar(): Promise<void> {
    if (this.parado) return;
    try {
      await this.flush();
    } finally {
      this.parado = true;
      this.limparJanela();
      if (this.timerRetry) clearTimeout(this.timerRetry);
      this.timerRetry = null;
    }
  }

  // ---------------------------------------------------------------------------------- internos

  private encadear(fn: () => Promise<void>): Promise<void> {
    const p = this.cadeia.then(fn);
    this.cadeia = p.catch((e: unknown) => {
      this.o.log.error(resumoErro(e), "ingest: erro inesperado");
    });
    return p.catch((e: unknown) => {
      this.o.log.error(resumoErro(e), "ingest: erro inesperado");
    });
  }

  private dispararFlush(): void {
    if (this.flushAgendado) return;
    this.flushAgendado = true;
    void this.flush();
  }

  private limparJanela(): void {
    if (this.timerJanela) clearTimeout(this.timerJanela);
    this.timerJanela = null;
  }

  private apagar(caminho: string): void {
    try {
      unlinkSync(caminho);
    } catch {
      /* já removido */
    }
  }

  private lerToken(): string | null {
    try {
      const t = readFileSync(this.o.tokenFile, "utf8").trim();
      if (t !== "") return t;
      this.o.log.error({}, "token de ingest vazio");
    } catch {
      this.o.log.error({}, "token de ingest ausente ou ilegível");
    }
    return null;
  }

  /** Divide a memória em lotes (<= maxEventosLote e <= maxBytesLote) e grava um arquivo por lote. */
  private persistirMemoria(): void {
    const itens = this.memoria;
    this.memoria = [];
    this.bytesMemoria = 0;
    let lote: Item[] = [];
    let bytes = 0;
    const fechar = (): void => {
      if (lote.length === 0) return;
      this.escrever(`${String(this.o.agora()).padStart(15, "0")}-${String(this.seq++).padStart(6, "0")}-${randomBytes(2).toString("hex")}`, lote);
      lote = [];
      bytes = 0;
    };
    for (const it of itens) {
      const b = Buffer.byteLength(JSON.stringify(it.e));
      if (lote.length >= this.o.maxEventosLote || (lote.length > 0 && bytes + b > this.o.maxBytesLote)) fechar();
      lote.push(it);
      bytes += b;
    }
    fechar();
  }

  private escrever(base: string, itens: Item[]): void {
    mkdirSync(this.o.filaDir, { recursive: true, mode: 0o700 });
    const final = join(this.o.filaDir, `${base}.jsonl`);
    const tmp = join(this.o.filaDir, `${base}.tmp`);
    writeFileSync(tmp, `${itens.map((i) => JSON.stringify(i)).join("\n")}\n`, { mode: 0o600 });
    renameSync(tmp, final);
  }

  private listar(): string[] {
    try {
      return readdirSync(this.o.filaDir)
        .filter((n) => n.endsWith(".jsonl"))
        .sort();
    } catch {
      return [];
    }
  }

  private lerArquivo(caminho: string): Item[] {
    const itens: Item[] = [];
    for (const linha of readFileSync(caminho, "utf8").split("\n")) {
      if (linha.trim() === "") continue;
      try {
        const o = JSON.parse(linha) as Partial<Item>;
        if (typeof o.t === "number" && typeof o.e === "object" && o.e !== null) itens.push({ t: o.t, e: o.e });
      } catch {
        /* linha truncada (queda no meio da escrita): ignora */
      }
    }
    return itens;
  }

  private async drenarInterno(): Promise<void> {
    if (this.timerRetry) {
      clearTimeout(this.timerRetry);
      this.timerRetry = null;
    }
    for (;;) {
      const nome = this.listar()[0];
      if (nome === undefined) break;
      const caminho = join(this.o.filaDir, nome);
      const lidos = this.lerArquivo(caminho);
      const limite = this.o.agora() - this.o.idadeMaxMs;
      const validos = lidos.filter((i) => i.t >= limite);
      const descartados = lidos.length - validos.length;
      if (descartados > 0) {
        this.o.log.warn({ descartados, motivo: "mais de 24 h na fila" }, "itens descartados da fila por idade (>24h)");
      }
      if (validos.length === 0) {
        this.apagar(caminho);
        continue;
      }
      const r = await this.enviar(validos.map((i) => i.e));
      if (r === "ok") {
        this.apagar(caminho);
        this.falhasSeguidas = 0;
        continue;
      }
      if (r === "rejeitado") {
        if (validos.length > 1) {
          const meio = Math.ceil(validos.length / 2);
          const stem = nome.replace(/\.jsonl$/, "");
          this.escrever(`${stem}-a`, validos.slice(0, meio));
          this.escrever(`${stem}-b`, validos.slice(meio));
        } else {
          this.o.log.error({ tipo: validos[0]?.e.tipo }, "evento rejeitado pelo broker (malformado); descartado");
        }
        this.apagar(caminho);
        continue;
      }
      // falha: mantém o arquivo (reescrito sem os itens vencidos) e agenda nova tentativa
      if (descartados > 0) this.escrever(nome.replace(/\.jsonl$/, ""), validos);
      this.falhasSeguidas += 1;
      this.agendarRetry();
      return;
    }
    this.falhasSeguidas = 0;
  }

  private agendarRetry(): void {
    if (!this.o.agendar || this.parado || this.timerRetry) return;
    this.timerRetry = setTimeout(() => {
      this.timerRetry = null;
      void this.drenar();
    }, this.atrasoAtualMs());
  }

  private async enviar(eventos: EventoIngest[]): Promise<Resultado> {
    const token = this.lerToken();
    if (token === null) return "falha";
    try {
      const r = await this.o.fetch(`${this.o.baseUrl}/ingest/wa`, {
        method: "POST",
        headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
        body: JSON.stringify({ eventos }),
        signal: AbortSignal.timeout(this.o.timeoutMs),
      });
      if (r.ok) {
        this.o.log.debug({ eventos: eventos.length }, "lote aceito pelo broker");
        return "ok";
      }
      if (r.status === 401 || r.status === 403) {
        this.o.log.error({ status: r.status, eventos: eventos.length }, "broker recusou o token de ingest; fila mantida");
        return "falha";
      }
      if (r.status === 400 || r.status === 413 || r.status === 422) {
        this.o.log.warn({ status: r.status, eventos: eventos.length }, "broker rejeitou o lote");
        return "rejeitado";
      }
      this.o.log.warn({ status: r.status, eventos: eventos.length }, "broker indisponível; fila mantida");
      return "falha";
    } catch (e) {
      this.o.log.warn({ ...resumoErro(e), eventos: eventos.length }, "falha de rede ao enviar ao broker; fila mantida");
      return "falha";
    }
  }
}
