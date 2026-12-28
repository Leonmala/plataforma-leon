// Decide o que fazer quando a conexão fecha, levando em conta o pareamento (função pura, testável sem rede).
//
// Caso real (pedido 004): o código foi pedido, ninguém confirmou a tempo (408) e, ao reconectar, a sessão
// "pela metade" (credenciais sem registro) levou 401 em loop. Regra: sessão NÃO registrada nunca é sessão
// válida -> pode ser apagada e o pareamento recomeça, até um limite de códigos por partida. Sessão registrada
// que leva 401 = o Leon desvinculou o aparelho -> parar (sem loop) e esperar novo deploy.
import type { TipoDesconexao } from "./conexao.js";

export const MAX_CODIGOS_POR_PARTIDA = 3;

export type AcaoFechamento = "reconectar" | "limpar_e_parear" | "parar_aguardando";

export function decidirAposFechamento(
  tipo: TipoDesconexao,
  registrado: boolean,
  codigosPedidos: number,
): AcaoFechamento {
  if (registrado) return tipo === "deslogado" ? "parar_aguardando" : "reconectar";
  // não registrado: ainda pareando
  if (codigosPedidos >= MAX_CODIGOS_POR_PARTIDA) return "parar_aguardando";
  if (tipo === "deslogado") return "limpar_e_parear";
  return "reconectar"; // 408 (código expirou) ou 515 (reinício pós-pareamento): reconecta e, se preciso, pede outro
}

/** Na partida: sessão existente mas não registrada é resto de pareamento incompleto e deve ser descartada. */
export function sessaoIncompleta(credsExiste: boolean, registrado: boolean): boolean {
  return credsExiste && !registrado;
}
