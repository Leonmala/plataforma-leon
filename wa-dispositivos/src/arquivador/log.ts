// Logger mínimo (compatível com pino). Regra do arquivador: logs nunca contêm texto de mensagem
// nem número de telefone completo.

export interface Logger {
  debug(obj: object, msg?: string): void;
  info(obj: object, msg?: string): void;
  warn(obj: object, msg?: string): void;
  error(obj: object, msg?: string): void;
}

export const logSilencioso: Logger = {
  debug() {},
  info() {},
  warn() {},
  error() {},
};

/** Mascara um número ou JID para log: mantém só os 2 últimos dígitos. */
export function mascarar(valor: string | null | undefined): string {
  if (!valor) return "-";
  const parte = valor.split("@")[0] ?? "";
  return `***${parte.slice(-2)}`;
}

/** Só o nome do erro (a mensagem pode carregar dados de quem chamou). */
export function nomeErro(e: unknown): string {
  return typeof e === "object" && e !== null && typeof (e as { name?: unknown }).name === "string"
    ? (e as { name: string }).name
    : "Erro";
}
