// Funções puras da conexão (testáveis sem rede).

/** Códigos de desconexão do Baileys (DisconnectReason). */
export const CODIGO_DESLOGADO = 401;
export const CODIGO_SUBSTITUIDA = 440;
export const CODIGO_REINICIAR = 515;

export type TipoDesconexao = "deslogado" | "reiniciar" | "substituida" | "outra";

export function classificarDesconexao(codigo: number | undefined): TipoDesconexao {
  if (codigo === CODIGO_DESLOGADO) return "deslogado";
  if (codigo === CODIGO_REINICIAR) return "reiniciar";
  if (codigo === CODIGO_SUBSTITUIDA) return "substituida";
  return "outra";
}

/** statusCode do erro (Boom) de `lastDisconnect`, sem depender do Boom. */
export function codigoDeDesconexao(lastDisconnect: unknown): number | undefined {
  const erro = (lastDisconnect as { error?: unknown } | null | undefined)?.error;
  const output = (erro as { output?: { statusCode?: unknown } } | null | undefined)?.output;
  const codigo = output?.statusCode;
  return typeof codigo === "number" ? codigo : undefined;
}

/** Espera antes da n-ésima tentativa seguida de reconexão: 2 s, 4 s, 8 s ... teto de 60 s. */
export function atrasoReconexaoMs(tentativa: number): number {
  const n = Math.max(1, Math.floor(tentativa));
  return Math.min(60_000, 2000 * 2 ** (n - 1));
}

/** Código de pareamento do WhatsApp (8 caracteres) no formato XXXX-XXXX. */
export function formatarCodigoPareamento(codigo: string): string {
  const limpo = codigo.replace(/[^A-Za-z0-9]/g, "").toUpperCase();
  return limpo.length === 8 ? `${limpo.slice(0, 4)}-${limpo.slice(4)}` : limpo;
}

/** Ignora o que não deve ser arquivado: status, listas de transmissão e canais (newsletters). */
export function deveIgnorarJid(jid: string | null | undefined): boolean {
  if (typeof jid !== "string") return false;
  return jid === "status@broadcast" || jid.endsWith("@broadcast") || jid.endsWith("@newsletter");
}
