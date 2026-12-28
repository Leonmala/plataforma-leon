// Sincronização de grupos/membros: SÓ consultas (groupFetchAllParticipating, groupMetadata). Nenhuma escrita.
import type { GrupoWA } from "./normalizar.js";
import { canonizarJid, ehGrupo } from "./normalizar.js";
import type { Logger } from "./log.js";
import type { Processador } from "./processador.js";

/** Subconjunto do socket (blindado) usado aqui: apenas consultas. */
export interface SocketGrupos {
  groupFetchAllParticipating(): Promise<Record<string, GrupoWA>>;
  groupMetadata(jid: string): Promise<GrupoWA>;
}

export interface OpcoesGrupos {
  sock: SocketGrupos;
  proc: Processador;
  log: Logger;
  /** Agrupa rajadas de eventos do mesmo grupo (padrão 1 s). */
  atrasoMs?: number;
}

export class SincronizadorGrupos {
  private readonly o: OpcoesGrupos;
  private agendados = new Map<string, Promise<void>>();

  constructor(opcoes: OpcoesGrupos) {
    this.o = opcoes;
  }

  /** Na conexão: todos os grupos (chat + membros). */
  async sincronizarTodos(): Promise<void> {
    try {
      const grupos = await this.o.sock.groupFetchAllParticipating();
      const lista = Object.values(grupos);
      for (const g of lista) await this.o.proc.grupo(g);
      this.o.log.info({ grupos: lista.length }, "grupos sincronizados");
      await this.o.proc.liberarPendentes();
    } catch (e) {
      this.o.log.warn({ erro: nomeErro(e) }, "falha ao sincronizar grupos");
    }
  }

  /** groups.update / group-participants.update: busca os metadados atuais e reenvia chat + membros. */
  async sincronizarUm(jid: string): Promise<void> {
    try {
      const meta = await this.o.sock.groupMetadata(jid);
      await this.o.proc.grupo(meta);
    } catch (e) {
      this.o.log.warn({ erro: nomeErro(e) }, "falha ao consultar metadados do grupo");
    }
  }

  aoAtualizarGrupos(updates: Array<{ id?: string | null }>): Promise<void> {
    return this.agendarTodos(updates.map((u) => u.id));
  }

  aoMudarParticipantes(ev: { id?: string | null }): Promise<void> {
    return this.agendarTodos([ev.id]);
  }

  /** Espera as sincronizações agendadas terminarem. */
  async esperarOciosa(): Promise<void> {
    while (this.agendados.size > 0) await Promise.all([...this.agendados.values()]);
  }

  private agendarTodos(ids: Array<string | null | undefined>): Promise<void> {
    const jids = new Set<string>();
    for (const id of ids) {
      const j = canonizarJid(id);
      if (j !== null && ehGrupo(j)) jids.add(j);
    }
    return Promise.all([...jids].map((j) => this.agendar(j))).then(() => undefined);
  }

  private agendar(jid: string): Promise<void> {
    const existente = this.agendados.get(jid);
    if (existente) return existente;
    const p = new Promise<void>((resolve) => setTimeout(resolve, this.o.atrasoMs ?? 1000))
      .then(() => {
        // libera o agendamento antes de consultar: eventos novos durante a consulta geram nova rodada
        this.agendados.delete(jid);
        return this.sincronizarUm(jid);
      })
      .catch(() => undefined);
    this.agendados.set(jid, p);
    return p;
  }
}

function nomeErro(e: unknown): string {
  return typeof e === "object" && e !== null && typeof (e as { name?: unknown }).name === "string"
    ? (e as { name: string }).name
    : "Erro";
}
