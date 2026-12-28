// Roteador de eventos do Baileys: só o grupo de aprovações passa; o resto é descartado na primeira checagem.
// Não chama nenhuma função de escrita do socket: só `groupMetadata` (consulta) para listar os membros.
import { type Logger, nomeErro } from "../arquivador/log.js";
import { type AtualizacaoWA, type GrupoWA, type MensagemWA, canonizarJid } from "../arquivador/normalizar.js";
import {
  type ContextoEventos,
  type EventoVerificador,
  eventoParticipantes,
  eventosDeAtualizacao,
  eventosDeMensagem,
  identificadoresDosMembros,
} from "./eventos.js";

export interface DestinoEventos {
  enviarEvento(ev: EventoVerificador): void;
}

export interface OpcoesRoteador {
  grupo: string;
  destino: DestinoEventos;
  log: Logger;
  eu?: ContextoEventos["eu"];
  /** groupMetadata do socket (só consulta). */
  resolverGrupo: (jid: string) => Promise<GrupoWA | null>;
  agora?: () => number;
}

/** Evento `group-participants.update` do Baileys (participantes como ids ou objetos). */
export interface MudancaParticipantes {
  id?: string | null;
  action?: string;
  participants?: Array<string | { id?: string | null; lid?: string | null; phoneNumber?: string | null }>;
}

export class RoteadorEventos {
  private descartadosTotal = 0;
  private readonly ctx: ContextoEventos;

  constructor(private readonly o: OpcoesRoteador) {
    this.ctx = { grupo: o.grupo, ...(o.eu ? { eu: o.eu } : {}), ...(o.agora ? { agora: o.agora } : {}) };
  }

  /** Quantos itens de outros chats foram descartados (só contagem; nada do conteúdo é guardado). */
  get descartados(): number {
    return this.descartadosTotal;
  }

  /** `messages.upsert`: só `notify` (tempo real) interessa. */
  mensagens(messages: MensagemWA[], tipo: string): void {
    if (tipo !== "notify") {
      this.descartadosTotal += messages.length;
      return;
    }
    for (const m of messages) {
      const eventos = eventosDeMensagem(m, this.ctx);
      if (eventos.length === 0) this.descartadosTotal += 1;
      for (const ev of eventos) this.o.destino.enviarEvento(ev);
    }
  }

  /** `messages.update`: edição e apagada. */
  atualizacoes(updates: AtualizacaoWA[]): void {
    for (const u of updates) {
      const eventos = eventosDeAtualizacao(u, this.ctx);
      if (eventos.length === 0) this.descartadosTotal += 1;
      for (const ev of eventos) this.o.destino.enviarEvento(ev);
    }
  }

  /** `group-participants.update` do grupo de aprovações: consulta a lista atual e repassa; outros grupos são ignorados. */
  async participantes(mudanca: MudancaParticipantes): Promise<void> {
    if (canonizarJid(mudanca.id) !== this.o.grupo) {
      this.descartadosTotal += 1;
      return;
    }
    // Se a consulta falhar, só uma ENTRADA ("add") vale como alerta parcial; saída não aciona nada.
    const doEvento =
      mudanca.action === "add"
        ? (mudanca.participants ?? []).flatMap((p) => (typeof p === "string" ? [p] : [p.id, p.lid, p.phoneNumber]))
        : [];
    const ok = await this.sincronizarParticipantes(
      [...new Set(doEvento.map(canonizarJid).filter((j): j is string => j !== null))].sort(),
    );
    this.o.log.info({ tipo: "participantes", acao: mudanca.action ?? "-", consulta: ok ? "completa" : "parcial" }, "mudança de membros do grupo de aprovações");
  }

  /** Lista os membros atuais e repassa ao verificador (também na conexão). Devolve false se só deu para usar o fallback. */
  async sincronizarParticipantes(fallback: string[] = []): Promise<boolean> {
    try {
      const meta = await this.o.resolverGrupo(this.o.grupo);
      if (meta) {
        this.o.destino.enviarEvento(eventoParticipantes(this.ctx, identificadoresDosMembros(meta), false));
        return true;
      }
    } catch (e) {
      this.o.log.warn({ erro: nomeErro(e) }, "falha ao consultar os membros do grupo de aprovações");
    }
    if (fallback.length > 0) this.o.destino.enviarEvento(eventoParticipantes(this.ctx, fallback, true));
    return false;
  }
}
