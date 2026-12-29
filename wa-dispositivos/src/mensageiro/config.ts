// Configuração do mensageiro por variáveis de ambiente. Reaproveita a leitura de pareamento/proxy/versão do arquivador.
import {
  ConfigInvalida,
  lerParearNumero,
  lerProxy,
  lerWaVersion,
  vazioParaNull,
  type Env,
} from "../arquivador/config.js";

export { ConfigInvalida };

export interface ConfigMensageiro {
  /** Porta do servidor HTTP interno (padrão 8801) e endereço de escuta. */
  porta: number;
  escuta: string;
  /** JID do grupo de aprovações: único destino do /postar e único chat cujos eventos são repassados. */
  grupoAprovacoes: string;
  /** Base do verificador, ex.: http://verificador:8800 (rede interna, sem proxy). */
  verificadorUrl: string;
  /** Arquivos com os tokens (nunca o valor na variável). */
  tokenBrokerFile: string;
  tokenVerificadorFile: string;
  tokenMensageiroFile: string;
  sessaoDir: string;
  /** Arquivo de idempotência do /enviar (fica no volume, fora de SESSAO_DIR: a sessão pode ser apagada). */
  enviadosFile: string;
  parearNumero: string | null;
  proxy: string | null;
  waVersion: [number, number, number] | null;
  nivelLog: string;
  heartbeatMs: number;
}

const RE_GRUPO = /^\d{10,25}(-\d{5,25})?@g\.us$/;

function obrigatoria(env: Env, nome: string): string {
  const v = vazioParaNull(env[nome]);
  if (v === null) throw new ConfigInvalida(`${nome} é obrigatória`);
  return v;
}

export function lerConfigMensageiro(env: Env): ConfigMensageiro {
  const grupoAprovacoes = obrigatoria(env, "GRUPO_APROVACOES");
  if (!RE_GRUPO.test(grupoAprovacoes)) {
    throw new ConfigInvalida("GRUPO_APROVACOES inválido (esperado <id>@g.us)");
  }

  const verificadorUrl = (vazioParaNull(env["VERIFICADOR_URL"]) ?? "http://verificador:8800").replace(/\/+$/, "");
  try {
    const u = new URL(verificadorUrl);
    if (u.protocol !== "http:" && u.protocol !== "https:") throw new Error("protocolo");
  } catch {
    throw new ConfigInvalida("VERIFICADOR_URL inválida (esperado http://host:porta)");
  }

  const portaBruta = vazioParaNull(env["PORTA"]) ?? "8801";
  const porta = Number(portaBruta);
  if (!/^\d+$/.test(portaBruta) || porta < 1 || porta > 65535) throw new ConfigInvalida("PORTA inválida");

  return {
    porta,
    escuta: vazioParaNull(env["ESCUTA"]) ?? "0.0.0.0",
    grupoAprovacoes,
    verificadorUrl,
    tokenBrokerFile: obrigatoria(env, "BROKER_TOKEN_FILE"),
    tokenVerificadorFile: obrigatoria(env, "VERIFICADOR_TOKEN_FILE"),
    tokenMensageiroFile: obrigatoria(env, "MENSAGEIRO_TOKEN_FILE"),
    sessaoDir: vazioParaNull(env["SESSAO_DIR"]) ?? "/dados/sessao",
    enviadosFile: vazioParaNull(env["ENVIADOS_FILE"]) ?? "/dados/enviados.json",
    parearNumero: lerParearNumero(env),
    proxy: lerProxy(env),
    waVersion: lerWaVersion(env),
    nivelLog: vazioParaNull(env["LOG_LEVEL"]) ?? "info",
    heartbeatMs: 60_000,
  };
}
