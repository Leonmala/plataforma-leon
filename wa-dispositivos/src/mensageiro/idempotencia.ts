// Registro persistente dos envios por pending_id (idempotência do /enviar). Arquivo JSON no volume, gravado de forma
// atômica (tmp + rename) a cada mudança. Estados:
//   enviando -> gravado ANTES de transmitir; se o processo cair no meio, fica assim e o reenvio é recusado (incerto);
//   enviado  -> msg_id conhecido; reenvio devolve o mesmo msg_id sem transmitir.
import { mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";

export interface RegistroEnvio {
  estado: "enviando" | "enviado";
  /** SHA-256 de destino+texto: o mesmo pending_id com outro conteúdo é conflito. */
  hash: string;
  msg_id?: string;
  ts: number;
}

/** Entradas mais antigas que isso saem do arquivo na partida (a fila do broker já não repete pendentes tão velhas). */
const IDADE_MAX_MS = 90 * 24 * 3600 * 1000;

export class ArquivoEnvios {
  private readonly dados = new Map<string, RegistroEnvio>();

  constructor(
    private readonly arquivo: string,
    private readonly agora: () => number = () => Date.now(),
  ) {
    mkdirSync(dirname(arquivo), { recursive: true, mode: 0o700 });
    this.carregar();
  }

  obter(pendingId: string): RegistroEnvio | undefined {
    return this.dados.get(pendingId);
  }

  /** Grava (ou substitui) o registro e persiste. Lança se não conseguir gravar: sem registro, sem envio. */
  gravar(pendingId: string, registro: RegistroEnvio): void {
    const anterior = this.dados.get(pendingId);
    this.dados.set(pendingId, registro);
    try {
      this.persistir();
    } catch (e) {
      if (anterior) this.dados.set(pendingId, anterior);
      else this.dados.delete(pendingId);
      throw e;
    }
  }

  /** Remove o registro (só quando se sabe que nada foi transmitido). */
  remover(pendingId: string): void {
    if (this.dados.delete(pendingId)) this.persistir();
  }

  get tamanho(): number {
    return this.dados.size;
  }

  private carregar(): void {
    let bruto: string;
    try {
      bruto = readFileSync(this.arquivo, "utf8");
    } catch {
      return; // primeira partida
    }
    // Arquivo existente mas ilegível NÃO é tratado como vazio: recomeçar do zero permitiria reenviar.
    const lido: unknown = JSON.parse(bruto);
    if (typeof lido !== "object" || lido === null || Array.isArray(lido)) throw new Error("arquivo de envios corrompido");
    const limite = this.agora() - IDADE_MAX_MS;
    for (const [id, r] of Object.entries(lido as Record<string, unknown>)) {
      const reg = r as Partial<RegistroEnvio> | null;
      if (
        !reg ||
        (reg.estado !== "enviando" && reg.estado !== "enviado") ||
        typeof reg.hash !== "string" ||
        typeof reg.ts !== "number"
      ) {
        throw new Error("arquivo de envios corrompido");
      }
      if (reg.ts < limite) continue;
      this.dados.set(id, reg as RegistroEnvio);
    }
  }

  private persistir(): void {
    const tmp = `${this.arquivo}.tmp`;
    writeFileSync(tmp, JSON.stringify(Object.fromEntries(this.dados)), { mode: 0o600 });
    renameSync(tmp, this.arquivo);
  }
}
