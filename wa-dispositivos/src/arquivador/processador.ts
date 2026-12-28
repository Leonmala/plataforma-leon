// Processador: recebe os eventos crus do Baileys, aplica o filtro de exclusão ANTES de qualquer enfileiramento,
// normaliza e entrega ao destino (cliente de ingest). Nada de conversa excluída chega ao disco nem à rede.
//
// Regras de segurança:
// - enquanto a lista de exclusões não é conhecida (broker fora na 1ª partida e sem cópia em disco), tudo fica
//   retido em memória;
// - mensagem de grupo cujo nome ainda não se conhece (para comparar com "Aprovações") fica retida até o nome
//   ser resolvido por consulta (groupMetadata) ou chegar pelos eventos de grupo.
import {
  type AtualizacaoWA,
  type ContatoWA,
  type GrupoWA,
  type MensagemWA,
  canonizarJid,
  ehGrupo,
  ehLid,
  idsDaConversa,
  idsDoAutor,
  normalizarAtualizacao,
  normalizarContato,
  normalizarGrupo,
  normalizarMensagem,
} from "./normalizar.js";
import type { FiltroExclusao } from "./exclusao.js";
import type { Logger } from "./log.js";
import type { Destino, EventoIngest, Origem } from "./tipos.js";

export interface OpcoesProcessador {
  filtro: FiltroExclusao;
  destino: Destino;
  log: Logger;
  /** Identidade do dono do número (sock.user), lida a cada uso. */
  eu: () => { jid?: string | null; lid?: string | null } | undefined;
  /** Consulta de metadados de grupo (groupMetadata). Opcional. */
  resolverGrupo?: ((jid: string) => Promise<GrupoWA | null>) | undefined;
  /** LID -> número (signalRepository.lidMapping). Opcional. */
  resolverPN?: ((lid: string) => Promise<string | null>) | undefined;
  maxPendentes?: number;
  /** Quanto tempo lembrar de uma consulta de grupo que falhou. */
  esperaFalhaMs?: number;
}

export interface HistoricoWA {
  chats?: Array<{ id?: string | null; name?: string | null }>;
  contacts?: ContatoWA[];
  messages?: MensagemWA[];
  lidPnMappings?: Array<{ lid: string; pn: string }>;
}

type Tarefa = () => Promise<boolean>;

export class Processador {
  private readonly o: OpcoesProcessador;
  private cadeia: Promise<void> = Promise.resolve();
  private pendentes: Tarefa[] = [];
  private vistos = new Set<string>();
  private falhasGrupo = new Map<string, number>();
  private pnTentados = new Set<string>();
  private excluidos = 0;
  private enfileirados = 0;
  private descartadosPendentes = 0;

  constructor(opcoes: OpcoesProcessador) {
    this.o = opcoes;
  }

  estatisticas(): { excluidos: number; pendentes: number; enfileirados: number; descartadosPendentes: number } {
    return {
      excluidos: this.excluidos,
      pendentes: this.pendentes.length,
      enfileirados: this.enfileirados,
      descartadosPendentes: this.descartadosPendentes,
    };
  }

  // ------------------------------------------------------------------------- API (serializada)

  mensagens(msgs: MensagemWA[], origem: Origem): Promise<void> {
    return this.serializar(async () => {
      for (const m of msgs) await this.executar(() => this.tratarMensagem(m, origem));
    });
  }

  atualizacoes(upds: AtualizacaoWA[]): Promise<void> {
    return this.serializar(async () => {
      for (const u of upds) await this.executar(() => this.tratarAtualizacao(u));
    });
  }

  contatos(cs: ContatoWA[]): Promise<void> {
    return this.serializar(async () => {
      for (const c of cs) await this.executar(() => this.tratarContato(c));
    });
  }

  grupo(meta: GrupoWA): Promise<void> {
    return this.serializar(() => this.executar(() => this.tratarGrupo(meta, true)));
  }

  historico(h: HistoricoWA): Promise<void> {
    return this.serializar(async () => {
      // nomes primeiro: as mensagens do mesmo pacote precisam deles para o filtro por nome
      for (const c of h.chats ?? []) this.o.filtro.registrarNome(c.id, c.name);
      for (const m of h.lidPnMappings ?? []) this.o.filtro.aprender(m.lid, m.pn);
      for (const c of h.chats ?? []) await this.executar(() => this.tratarChatHistorico(c));
      for (const m of h.lidPnMappings ?? []) {
        await this.executar(() => this.tratarPessoa({ tipo: "pessoa", numero: this.numeroDe(m.pn), lid: canonizarJid(m.lid), nome: null }));
      }
      for (const c of h.contacts ?? []) await this.executar(() => this.tratarContato(c));
      for (const m of h.messages ?? []) await this.executar(() => this.tratarMensagem(m, "historico"));
    });
  }

  /** Reavalia o que ficou retido (lista de exclusões chegou, nome do grupo resolvido...). */
  liberarPendentes(): Promise<void> {
    return this.serializar(async () => {
      this.falhasGrupo.clear();
      const fila = this.pendentes;
      this.pendentes = [];
      for (const t of fila) {
        let ok: boolean;
        try {
          ok = await t();
        } catch (e) {
          this.o.log.warn({ erro: nomeErro(e) }, "falha ao reprocessar item retido");
          ok = false;
        }
        if (!ok) this.reter(t);
      }
    });
  }

  // ----------------------------------------------------------------------------------- núcleo

  private serializar(fn: () => Promise<void>): Promise<void> {
    const p = this.cadeia.then(fn);
    const seguro = p.catch((e: unknown) => {
      this.o.log.error({ erro: nomeErro(e) }, "erro ao processar evento do WhatsApp");
    });
    this.cadeia = seguro;
    return seguro;
  }

  private async executar(t: Tarefa): Promise<void> {
    let ok: boolean;
    try {
      ok = await t();
    } catch (e) {
      this.o.log.warn({ erro: nomeErro(e) }, "falha ao processar item");
      return;
    }
    if (!ok) this.reter(t);
  }

  private reter(t: Tarefa): void {
    this.pendentes.push(t);
    const max = this.o.maxPendentes ?? 20_000;
    if (this.pendentes.length > max) {
      const sobra = this.pendentes.length - max;
      this.pendentes.splice(0, sobra);
      this.descartadosPendentes += sobra;
      this.o.log.warn({ descartados: sobra }, "retenção em memória cheia: itens mais antigos descartados");
    }
  }

  private emitir(ev: EventoIngest): void {
    if (ev.tipo === "chat" || ev.tipo === "pessoa") {
      const chave = JSON.stringify(ev);
      if (this.vistos.has(chave)) return;
      if (this.vistos.size > 50_000) this.vistos.clear();
      this.vistos.add(chave);
    }
    this.enfileirados += 1;
    this.o.destino.enfileirar(ev);
  }

  private numeroDe(jid: string): string | null {
    const j = canonizarJid(jid);
    return j !== null && j.endsWith("@s.whatsapp.net") ? j.slice(0, j.indexOf("@")) : null;
  }

  private contar(): void {
    this.excluidos += 1;
  }

  /** Aprende equivalências número<->LID presentes na chave e consulta o mapa do Baileys para LIDs novos. */
  private async aprenderDaChave(key: MensagemWA["key"]): Promise<void> {
    const f = this.o.filtro;
    f.aprender(key.remoteJid, key.remoteJidAlt ?? key.senderPn);
    f.aprender(key.participant, key.participantAlt ?? key.participantPn);
    if (!this.o.resolverPN) return;
    for (const id of [...idsDaConversa(key), ...idsDoAutor(key)]) {
      if (!ehLid(id) || f.temEquivalente(id) || this.pnTentados.has(id)) continue;
      if (this.pnTentados.size > 50_000) this.pnTentados.clear();
      this.pnTentados.add(id);
      try {
        const pn = await this.o.resolverPN(id);
        if (pn) f.aprender(id, pn);
      } catch {
        /* sem mapeamento: segue só com o que a chave trouxe */
      }
    }
  }

  /** Garante que o nome do grupo é conhecido. false = não deu (reter). */
  private async garantirNomeGrupo(chat: string): Promise<boolean> {
    if (!this.o.filtro.nomeDesconhecido(chat)) return true;
    if (!this.o.resolverGrupo) return false;
    const ultimaFalha = this.falhasGrupo.get(chat);
    const espera = this.o.esperaFalhaMs ?? 60_000;
    if (ultimaFalha !== undefined && Date.now() - ultimaFalha < espera) return false;
    try {
      const meta = await this.o.resolverGrupo(chat);
      if (!meta) throw new Error("sem metadados");
      await this.tratarGrupo(meta, false);
      this.falhasGrupo.delete(chat);
      return !this.o.filtro.nomeDesconhecido(chat);
    } catch {
      this.falhasGrupo.set(chat, Date.now());
      return false;
    }
  }

  private async tratarMensagem(msg: MensagemWA, origem: Origem): Promise<boolean> {
    const chat = canonizarJid(msg.key.remoteJid);
    if (chat === null || chat.endsWith("@broadcast") || chat.endsWith("@newsletter")) return true;
    await this.aprenderDaChave(msg.key);
    if (!this.o.filtro.pronto) return false;
    if (ehGrupo(chat) && !(await this.garantirNomeGrupo(chat))) return false;
    if (this.chaveExcluida(msg.key)) {
      this.contar();
      return true;
    }
    const eventos = normalizarMensagem(msg, { origem, eu: this.o.eu() });
    for (const ev of eventos) {
      if (ev.tipo === "pessoa" && this.o.filtro.pessoaExcluida({ jid: null, numero: ev.numero, lid: ev.lid })) continue;
      this.emitir(ev);
    }
    return true;
  }

  private chaveExcluida(key: MensagemWA["key"]): boolean {
    const f = this.o.filtro;
    if (f.conversaExcluida(idsDaConversa(key))) return true;
    const autores = idsDoAutor(key);
    return autores.length > 0 && f.algumJidExcluido(autores);
  }

  private async tratarAtualizacao(upd: AtualizacaoWA): Promise<boolean> {
    const chat = canonizarJid(upd.key.remoteJid);
    if (chat === null || chat.endsWith("@broadcast") || chat.endsWith("@newsletter")) return true;
    await this.aprenderDaChave(upd.key);
    if (!this.o.filtro.pronto) return false;
    if (ehGrupo(chat) && !(await this.garantirNomeGrupo(chat))) return false;
    if (this.chaveExcluida(upd.key)) {
      this.contar();
      return true;
    }
    for (const ev of normalizarAtualizacao(upd, { origem: "tempo_real", eu: this.o.eu() })) this.emitir(ev);
    return true;
  }

  private tratarPessoa(ev: Extract<EventoIngest, { tipo: "pessoa" }>): Promise<boolean> {
    if (!this.o.filtro.pronto) return Promise.resolve(false);
    if (ev.numero === null && ev.lid === null) return Promise.resolve(true);
    if (!this.o.filtro.pessoaExcluida({ jid: null, numero: ev.numero, lid: ev.lid })) this.emitir(ev);
    return Promise.resolve(true);
  }

  private async tratarContato(c: ContatoWA): Promise<boolean> {
    this.o.filtro.aprender(c.id, c.lid);
    this.o.filtro.aprender(c.id, c.phoneNumber);
    this.o.filtro.aprender(c.lid, c.phoneNumber);
    for (const ev of normalizarContato(c)) {
      if (ev.tipo === "pessoa" && !(await this.tratarPessoa(ev))) return false;
    }
    return true;
  }

  private tratarChatHistorico(c: { id?: string | null; name?: string | null }): Promise<boolean> {
    const jid = canonizarJid(c.id);
    if (jid === null || jid.endsWith("@broadcast") || jid.endsWith("@newsletter")) return Promise.resolve(true);
    if (!this.o.filtro.pronto) return Promise.resolve(false);
    if (this.o.filtro.conversaExcluida([jid])) {
      this.contar();
      return Promise.resolve(true);
    }
    const nome = typeof c.name === "string" && c.name.trim() !== "" ? c.name : null;
    if (ehGrupo(jid) || nome !== null) this.emitir({ tipo: "chat", chat_jid: jid, nome, grupo: ehGrupo(jid) });
    return Promise.resolve(true);
  }

  /** Metadados de grupo: registra o nome, aprende LID/número e emite chat + membros se não excluído. */
  private tratarGrupo(meta: GrupoWA, contarExcluido: boolean): Promise<boolean> {
    const jid = canonizarJid(meta.id);
    if (jid === null || !ehGrupo(jid)) return Promise.resolve(true);
    const f = this.o.filtro;
    f.registrarNome(jid, meta.subject);
    for (const p of meta.participants ?? []) {
      f.aprender(p.id, p.lid);
      f.aprender(p.id, p.phoneNumber);
      f.aprender(p.lid, p.phoneNumber);
    }
    if (!f.pronto) return Promise.resolve(false);
    if (f.conversaExcluida([jid])) {
      if (contarExcluido) this.contar();
      return Promise.resolve(true);
    }
    for (const ev of normalizarGrupo(meta)) {
      if (ev.tipo === "membros") {
        const membros = ev.membros.filter(
          (m) => !f.pessoaExcluida({ jid: m.jid, numero: m.numero, lid: m.lid }),
        );
        if (membros.length > 0) this.emitir({ ...ev, membros });
      } else if (ev.tipo === "pessoa") {
        if (!f.pessoaExcluida({ jid: null, numero: ev.numero, lid: ev.lid })) this.emitir(ev);
      } else {
        this.emitir(ev);
      }
    }
    return Promise.resolve(true);
  }
}

function nomeErro(e: unknown): string {
  return typeof e === "object" && e !== null && typeof (e as { name?: unknown }).name === "string"
    ? (e as { name: string }).name
    : "Erro";
}
