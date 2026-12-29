// Configuração por variáveis de ambiente.

export interface Config {
  /** Base do ingest do broker, ex.: http://broker:8701 */
  brokerUrl: string;
  tokenFile: string;
  sessaoDir: string;
  filaDir: string;
  /** Só dígitos com DDI (ex.: 5500000000001) para o pareamento por código; null = não parear. */
  parearNumero: string | null;
  /** Proxy HTTP(S) por onde o websocket do WhatsApp sai (CONNECT). */
  proxy: string | null;
  /** Versão do WhatsApp Web forçada (WA_VERSION=2,3000,1234567890). */
  waVersion: [number, number, number] | null;
  nivelLog: string;
  intervaloExclusoesMs: number;
}

export class ConfigInvalida extends Error {
  constructor(mensagem: string) {
    super(mensagem);
    this.name = "ConfigInvalida";
  }
}

export type Env = Record<string, string | undefined>;

export function vazioParaNull(v: string | undefined): string | null {
  const t = v?.trim();
  return t === undefined || t === "" ? null : t;
}

/** PAREAR_NUMERO: só dígitos com DDI (8 a 15); vazio = não parear. */
export function lerParearNumero(env: Env): string | null {
  const bruto = vazioParaNull(env["PAREAR_NUMERO"]);
  if (bruto === null) return null;
  const digitos = bruto.replace(/[\s+()-]/g, "");
  if (!/^\d{8,15}$/.test(digitos)) {
    throw new ConfigInvalida("PAREAR_NUMERO inválido: use só dígitos com DDI (8 a 15 dígitos)");
  }
  return digitos;
}

/** HTTPS_PROXY (ou https_proxy) do websocket do WhatsApp; vazio = sem proxy. */
export function lerProxy(env: Env): string | null {
  const proxy = vazioParaNull(env["HTTPS_PROXY"]) ?? vazioParaNull(env["https_proxy"]);
  if (proxy !== null) {
    try {
      new URL(proxy);
    } catch {
      throw new ConfigInvalida("HTTPS_PROXY inválida");
    }
  }
  return proxy;
}

/** WA_VERSION forçada (três inteiros); vazio = descobrir pelo proxy. */
export function lerWaVersion(env: Env): [number, number, number] | null {
  const v = vazioParaNull(env["WA_VERSION"]);
  if (v === null) return null;
  const partes = v.split(/[.,]/).map((x) => Number(x.trim()));
  const [a, b, c] = partes;
  if (partes.length !== 3 || a === undefined || b === undefined || c === undefined || partes.some((n) => !Number.isInteger(n) || n < 0)) {
    throw new ConfigInvalida("WA_VERSION inválida: use três inteiros, ex.: 2,3000,1234567890");
  }
  return [a, b, c];
}

export function lerConfig(env: Env): Config {
  const brokerUrl = (vazioParaNull(env["BROKER_INGEST_URL"]) ?? "http://broker:8701").replace(/\/+$/, "");
  try {
    const u = new URL(brokerUrl);
    if (u.protocol !== "http:" && u.protocol !== "https:") throw new Error("protocolo");
  } catch {
    throw new ConfigInvalida("BROKER_INGEST_URL inválida (esperado http://host:porta)");
  }

  const parearNumero = lerParearNumero(env);
  const proxy = lerProxy(env);
  const waVersion = lerWaVersion(env);

  return {
    brokerUrl,
    tokenFile: vazioParaNull(env["INGEST_TOKEN_FILE"]) ?? "/dados/ingest-token",
    sessaoDir: vazioParaNull(env["SESSAO_DIR"]) ?? "/dados/sessao",
    filaDir: vazioParaNull(env["FILA_DIR"]) ?? "/dados/fila",
    parearNumero,
    proxy,
    waVersion,
    nivelLog: vazioParaNull(env["LOG_LEVEL"]) ?? "info",
    intervaloExclusoesMs: 5 * 60 * 1000,
  };
}
