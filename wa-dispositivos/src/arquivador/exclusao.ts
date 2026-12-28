// Filtro de exclusão: conversa excluída nunca é enfileirada, gravada em disco nem enviada.
// A lista vem do broker (GET /ingest/exclusoes) na partida e a cada 5 min; o grupo "Aprovações" é sempre excluído.
import { mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";

import { canonizarJid, ehGrupo } from "./normalizar.js";
import type { ListaExclusao } from "./tipos.js";

export const NOMES_SEMPRE_EXCLUIDOS = ["Aprovações"];

/** Nome sem acento, sem caixa e com espaços normalizados. */
export function normalizarNome(nome: string): string {
  return nome
    .normalize("NFKD")
    .replace(/\p{M}+/gu, "")
    .replace(/\s+/gu, " ")
    .trim()
    .toLowerCase();
}

/** Aceita JID, JID com dispositivo, @c.us e número puro; devolve a forma canônica ou null. */
function jidDaLista(valor: string): string | null {
  const v = valor.trim();
  if (/^\+?\d{5,}$/.test(v)) return `${v.replace(/^\+/, "")}@s.whatsapp.net`;
  return canonizarJid(v);
}

export interface PessoaRef {
  jid: string | null;
  numero: string | null;
  lid: string | null;
}

export class FiltroExclusao {
  private jids = new Set<string>();
  private nomes = new Set<string>(NOMES_SEMPRE_EXCLUIDOS.map(normalizarNome));
  private nomesConhecidos = new Map<string, string>();
  private equivalentes = new Map<string, Set<string>>();
  private _pronto = false;

  /** true depois da primeira lista (do broker ou do disco). Antes disso nada deve sair. */
  get pronto(): boolean {
    return this._pronto;
  }

  /** Substitui a lista inteira. */
  atualizar(lista: ListaExclusao): void {
    this.jids = new Set(lista.jids.map(jidDaLista).filter((j): j is string => j !== null));
    this.nomes = new Set([...NOMES_SEMPRE_EXCLUIDOS, ...lista.nomes].map(normalizarNome));
    this._pronto = true;
  }

  registrarNome(chatJid: string | null | undefined, nome: string | null | undefined): void {
    const jid = canonizarJid(chatJid);
    if (jid === null || typeof nome !== "string" || nome.trim() === "") return;
    this.nomesConhecidos.set(jid, normalizarNome(nome));
  }

  /** Aprende que um LID e um número são a mesma pessoa. */
  aprender(a: string | null | undefined, b: string | null | undefined): void {
    const x = canonizarJid(a);
    const y = canonizarJid(b);
    if (x === null || y === null || x === y) return;
    for (const [de, para] of [
      [x, y],
      [y, x],
    ] as const) {
      const s = this.equivalentes.get(de) ?? new Set<string>();
      s.add(para);
      this.equivalentes.set(de, s);
    }
  }

  private expandir(ids: Array<string | null | undefined>): Set<string> {
    const todos = new Set<string>();
    for (const i of ids) {
      const j = canonizarJid(i);
      if (j === null) continue;
      todos.add(j);
      for (const e of this.equivalentes.get(j) ?? []) todos.add(e);
    }
    return todos;
  }

  /** Conversa (qualquer das formas de JID dela) excluída por JID ou por nome conhecido. */
  conversaExcluida(ids: Array<string | null | undefined>): boolean {
    for (const j of this.expandir(ids)) {
      if (this.jids.has(j)) return true;
      const nome = this.nomesConhecidos.get(j);
      if (nome !== undefined && this.nomes.has(nome)) return true;
    }
    return false;
  }

  /** Grupo cujo nome ainda não se conhece: não dá para decidir a exclusão por nome. */
  nomeDesconhecido(chatJid: string): boolean {
    const jid = canonizarJid(chatJid);
    return jid !== null && ehGrupo(jid) && !this.nomesConhecidos.has(jid);
  }

  /** Pessoa na lista de exclusão (esquecer pessoa): número ou LID. */
  pessoaExcluida(p: PessoaRef): boolean {
    return this.algumJidExcluido([p.jid, p.numero ? `${p.numero}@s.whatsapp.net` : null, p.lid]);
  }

  /** Algum dos JIDs (ou equivalente aprendido) está na lista de exclusão por JID. */
  algumJidExcluido(ids: Array<string | null | undefined>): boolean {
    for (const j of this.expandir(ids)) if (this.jids.has(j)) return true;
    return false;
  }

  /** Já se conhece um equivalente (número<->LID) deste JID? */
  temEquivalente(jid: string): boolean {
    const j = canonizarJid(jid);
    return j !== null && (this.equivalentes.get(j)?.size ?? 0) > 0;
  }
}

// ------------------------------------------------------------------ persistência (última lista conhecida)

export function carregarExclusoes(caminho: string): ListaExclusao | null {
  try {
    const bruto: unknown = JSON.parse(readFileSync(caminho, "utf8"));
    if (typeof bruto !== "object" || bruto === null) return null;
    const { jids, nomes } = bruto as Record<string, unknown>;
    const lista = (v: unknown): v is string[] => Array.isArray(v) && v.every((x) => typeof x === "string");
    if (!lista(jids) || !lista(nomes)) return null;
    return { jids, nomes };
  } catch {
    return null;
  }
}

export function salvarExclusoes(caminho: string, lista: ListaExclusao): void {
  mkdirSync(dirname(caminho), { recursive: true, mode: 0o700 });
  const tmp = `${caminho}.tmp`;
  writeFileSync(tmp, JSON.stringify(lista), { mode: 0o600 });
  renameSync(tmp, caminho);
}
