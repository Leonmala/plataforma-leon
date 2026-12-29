// Descobre a versão atual do WhatsApp Web lendo https://web.whatsapp.com/sw.js PELO egress-proxy.
// O container não tem internet direta; o fetchLatestWaWebVersion() do Baileys usa o fetch global sem proxy e cai
// sempre na versão embutida (velha), que o WhatsApp recusa com 405.
import { get } from "node:https";
import type { Agent } from "node:http";

import { nomeErro, type Logger } from "./log.js";

export type WAVersion = [number, number, number];

export const URL_SW = "https://web.whatsapp.com/sw.js";
const CABECALHOS = {
  "sec-fetch-site": "none",
  "user-agent":
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
};

/** Baixa um texto por HTTPS (injetável nos testes). */
export type BaixarTexto = (url: string, agent: Agent | undefined, tempoMs: number) => Promise<string>;

export const baixarTexto: BaixarTexto = (url, agent, tempoMs) =>
  new Promise((resolve, reject) => {
    const req = get(url, { agent, headers: CABECALHOS, timeout: tempoMs }, (res) => {
      if (res.statusCode !== 200) {
        res.resume();
        reject(new Error(`HTTP ${String(res.statusCode)}`));
        return;
      }
      res.setEncoding("utf8");
      let corpo = "";
      res.on("data", (pedaco: string) => {
        corpo += pedaco;
        if (corpo.length > 5_000_000) req.destroy(new Error("resposta grande demais"));
      });
      res.on("end", () => resolve(corpo));
      res.on("error", reject);
    });
    req.on("timeout", () => req.destroy(new Error("tempo esgotado")));
    req.on("error", reject);
  });

/** Extrai a client_revision do sw.js (mesmo padrão do Baileys). */
export function extrairVersao(sw: string): WAVersion | null {
  const m = /\\?"client_revision\\?":\s*(\d+)/.exec(sw);
  if (!m?.[1]) return null;
  const rev = Number(m[1]);
  return Number.isSafeInteger(rev) && rev > 0 ? [2, 3000, rev] : null;
}

/** Versão atual via proxy; null se não conseguir (quem chama registra o aviso e decide o que usar). */
export async function buscarVersaoWa(
  agent: Agent | undefined,
  baixar: BaixarTexto = baixarTexto,
  tempoMs = 10_000,
): Promise<WAVersion | null> {
  return extrairVersao(await baixar(URL_SW, agent, tempoMs));
}

/** Versão a usar no socket: a forçada (WA_VERSION), a obtida pelo proxy ou undefined (padrão do Baileys). */
export async function versaoRecente(
  forcada: WAVersion | null,
  log: Logger,
  agent: Agent | undefined,
  baixar: BaixarTexto = baixarTexto,
): Promise<WAVersion | undefined> {
  if (forcada) return forcada;
  try {
    const v = await buscarVersaoWa(agent, baixar);
    if (v) {
      log.info({ versao: v.join(".") }, "versão do WhatsApp Web obtida pelo proxy");
      return v;
    }
    log.warn({}, "sw.js sem client_revision; usando a versão embutida do Baileys (pode dar 405)");
  } catch (e) {
    log.warn(
      { erro: nomeErro(e), motivo: e instanceof Error ? e.message.slice(0, 80) : "" },
      "não foi possível consultar a versão do WhatsApp Web pelo proxy; usando a do Baileys (pode dar 405)",
    );
  }
  return undefined;
}
