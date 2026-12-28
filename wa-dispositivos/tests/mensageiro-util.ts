// Apoio dos testes do mensageiro: logger que captura tudo, socket falso classificado e arquivos temporários.
// Todos os dados são fictícios (prefixo 5500000000 / 10000000000).
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { AllowlistEnvio, BLOQUEADAS, CONDICIONAIS, PERMITIDAS, blindar } from "../src/arquivador/blindagem.js";
import type { Logger } from "../src/arquivador/log.js";
import { GRUPO_APROVACOES } from "./fixtures.js";

export { GRUPO_APROVACOES };

export const DESTINO_PN = "5500000000002@s.whatsapp.net";
export const DESTINO_LID = "100000000000002@lid";
export const OUTRO_GRUPO = "120363000000000001@g.us";

export const TOKEN_BROKER = "token-do-broker-0123456789";
export const TOKEN_VERIFICADOR = "token-do-verificador-0123456789";
export const TOKEN_MENSAGEIRO = "token-do-mensageiro-0123456789";

export function canario(): string {
  return `CANARIO-${Math.random().toString(36).slice(2)}${Date.now().toString(36)}`;
}

export function dirTemp(): string {
  return mkdtempSync(join(tmpdir(), "mensageiro-teste-"));
}

/** Logger que guarda TUDO o que recebe, para provar que o canário não aparece. */
export function logCaptura(): { log: Logger; tudo: () => string; linhas: () => Array<{ nivel: string; obj: object; msg?: string }> } {
  const regs: Array<{ nivel: string; obj: object; msg?: string }> = [];
  const reg =
    (nivel: string) =>
    (obj: object, msg?: string): void => {
      regs.push(msg === undefined ? { nivel, obj } : { nivel, obj, msg });
    };
  return {
    log: { debug: reg("debug"), info: reg("info"), warn: reg("warn"), error: reg("error") },
    tudo: () => JSON.stringify(regs),
    linhas: () => regs,
  };
}

type Fn = (...args: unknown[]) => unknown;

export interface EnvioFalso {
  jid: unknown;
  conteudo: unknown;
  extras: unknown[];
}

/** Socket falso com TODAS as funções classificadas; `sendMessage` registra e devolve um id sequencial. */
export function socketFalso(opcoes: { falhaEnvio?: boolean; semId?: boolean } = {}): {
  bruto: Record<string, unknown>;
  enviadas: EnvioFalso[];
  chamadas: string[];
} {
  const enviadas: EnvioFalso[] = [];
  const chamadas: string[] = [];
  const bruto: Record<string, unknown> = { ev: { on: () => undefined }, user: { id: "5500000000001:1@s.whatsapp.net" }, ws: { send: () => 1 } };
  for (const n of [...BLOQUEADAS, ...CONDICIONAIS, ...PERMITIDAS]) {
    bruto[n] = ((...args: unknown[]) => {
      chamadas.push(n);
      return Promise.resolve(args.length >= 0 ? "ok" : "");
    }) as Fn;
  }
  bruto["sendMessage"] = ((jid: unknown, conteudo: unknown, ...extras: unknown[]) => {
    chamadas.push("sendMessage");
    if (opcoes.falhaEnvio) return Promise.reject(new Error("falha de rede"));
    enviadas.push({ jid, conteudo, extras });
    return Promise.resolve(opcoes.semId ? {} : { key: { id: `WAMSG${String(enviadas.length).padStart(4, "0")}` }, message: {} });
  }) as Fn;
  return { bruto, enviadas, chamadas };
}

/** Socket falso já blindado com a allowlist dinâmica (o que o mensageiro usa em produção). */
export function socketBlindado(opcoes: { falhaEnvio?: boolean; semId?: boolean } = {}): ReturnType<typeof socketFalso> & {
  socket: Record<string, Fn>;
  controle: AllowlistEnvio;
  contagem: () => { total: number; porFuncao: Record<string, number> };
} {
  const falso = socketFalso(opcoes);
  const controle = new AllowlistEnvio();
  const { socket, contagem } = blindar(falso.bruto, { envio: controle });
  return { ...falso, socket: socket as Record<string, Fn>, controle, contagem };
}
