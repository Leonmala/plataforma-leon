// Tokens Bearer lidos de arquivos (*_FILE) e comparados em tempo constante.
import { createHash, timingSafeEqual } from "node:crypto";
import { readFileSync } from "node:fs";

/** Tamanho mínimo aceito: token curto demais é tratado como ausente (falha fechada). */
export const TOKEN_MINIMO = 16;

/** Lê o token do arquivo (sem espaços nas pontas). null se o arquivo faltar, estiver vazio ou for curto demais. */
export function lerToken(arquivo: string): string | null {
  try {
    const t = readFileSync(arquivo, "utf8").trim();
    return t.length >= TOKEN_MINIMO ? t : null;
  } catch {
    return null;
  }
}

/** Valor do cabeçalho `Authorization: Bearer <token>`; null se o formato não for esse. */
export function extrairBearer(cabecalho: string | string[] | undefined): string | null {
  if (typeof cabecalho !== "string") return null;
  const m = /^Bearer ([^\s]+)$/.exec(cabecalho);
  return m?.[1] ?? null;
}

/**
 * Compara em tempo constante: os dois lados passam por SHA-256 (tamanho fixo) antes do timingSafeEqual,
 * então nem o tamanho do token vaza pelo tempo da comparação.
 */
export function tokenConfere(apresentado: string | null, esperado: string | null): boolean {
  if (apresentado === null || esperado === null || esperado === "") return false;
  const a = createHash("sha256").update(apresentado).digest();
  const b = createHash("sha256").update(esperado).digest();
  return timingSafeEqual(a, b);
}
