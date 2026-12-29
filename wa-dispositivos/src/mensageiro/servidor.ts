// Servidor HTTP interno (node:http, porta 8801): /postar (token do verificador), /enviar (token do broker) e /saude.
// O token é conferido ANTES de ler o corpo; cada rota aceita só o seu token. Respostas nunca repetem o conteúdo.
import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";

import { type Logger, nomeErro } from "../arquivador/log.js";
import { extrairBearer, lerToken, tokenConfere } from "./autenticacao.js";
import { type Enviador, ErroApi } from "./envio.js";

export interface OpcoesServidor {
  enviador: Pick<Enviador, "postar" | "enviar">;
  tokenBrokerFile: string;
  tokenVerificadorFile: string;
  /** Estado para /saude. */
  conectado: () => boolean;
  log: Logger;
  /** Tamanho máximo do corpo (padrão 128 KiB: 3 partes de 4096 caracteres cabem com folga). */
  limiteCorpo?: number;
}

function responder(res: ServerResponse, status: number, corpo: object): void {
  const texto = JSON.stringify(corpo);
  res.writeHead(status, { "content-type": "application/json; charset=utf-8", "content-length": Buffer.byteLength(texto), "cache-control": "no-store" });
  res.end(texto);
}

class CorpoGrande extends Error {}

function lerCorpo(req: IncomingMessage, limite: number): Promise<unknown> {
  return new Promise((resolve, reject) => {
    const partes: Buffer[] = [];
    let total = 0;
    let estourou = false;
    req.on("data", (p: Buffer) => {
      total += p.length;
      if (estourou) return; // continua drenando sem guardar; o Node descarta o resto após a resposta
      if (total > limite) {
        estourou = true;
        partes.length = 0;
        reject(new CorpoGrande());
        return;
      }
      partes.push(p);
    });
    req.on("end", () => {
      if (estourou) return;
      try {
        resolve(JSON.parse(Buffer.concat(partes).toString("utf8")) as unknown);
      } catch {
        reject(new ErroApi(400, "json_invalido"));
      }
    });
    req.on("error", reject);
  });
}

function objetoComChaves(corpo: unknown, chaves: string[]): Record<string, unknown> {
  if (typeof corpo !== "object" || corpo === null || Array.isArray(corpo)) throw new ErroApi(400, "corpo_invalido");
  const o = corpo as Record<string, unknown>;
  const keys = Object.keys(o);
  if (keys.length !== chaves.length || !chaves.every((c) => keys.includes(c))) throw new ErroApi(400, "corpo_invalido");
  return o;
}

export function criarServidor(opcoes: OpcoesServidor): Server {
  const limite = opcoes.limiteCorpo ?? 128 * 1024;
  const { log } = opcoes;

  const autorizado = (req: IncomingMessage, arquivo: string): boolean =>
    tokenConfere(extrairBearer(req.headers.authorization), lerToken(arquivo));

  const tratar = async (req: IncomingMessage, res: ServerResponse): Promise<void> => {
    const caminho = (req.url ?? "").split("?")[0] ?? "";
    if (caminho === "/saude") {
      if (req.method !== "GET") return responder(res, 405, { erro: "metodo_nao_permitido" });
      return responder(res, 200, { ok: true, conectado: opcoes.conectado() });
    }
    const rota = caminho === "/postar" ? "postar" : caminho === "/enviar" ? "enviar" : null;
    if (rota === null) return responder(res, 404, { erro: "nao_encontrado" });
    if (req.method !== "POST") return responder(res, 405, { erro: "metodo_nao_permitido" });

    const arquivo = rota === "postar" ? opcoes.tokenVerificadorFile : opcoes.tokenBrokerFile;
    if (!autorizado(req, arquivo)) {
      log.warn({ rota, decisao: "nao_autorizado" }, "requisição sem token válido");
      req.resume();
      return responder(res, 401, { erro: "nao_autorizado" });
    }
    const corpo = await lerCorpo(req, limite);
    if (rota === "postar") {
      const o = objetoComChaves(corpo, ["partes"]);
      const ids = await opcoes.enviador.postar(o["partes"]);
      return responder(res, 200, { ids });
    }
    const o = objetoComChaves(corpo, ["pending_id", "destino", "texto"]);
    const r = await opcoes.enviador.enviar(o["pending_id"], o["destino"], o["texto"]);
    return responder(res, 200, { msg_id: r.msg_id });
  };

  const servidor = createServer((req, res) => {
    tratar(req, res).catch((e: unknown) => {
      if (res.headersSent) {
        res.end();
        return;
      }
      if (e instanceof ErroApi) return responder(res, e.status, { erro: e.codigo, ...e.extra });
      if (e instanceof CorpoGrande) return responder(res, 413, { erro: "corpo_grande_demais" });
      log.error({ erro: nomeErro(e) }, "erro inesperado no servidor");
      return responder(res, 500, { erro: "erro_interno" });
    });
  });
  servidor.requestTimeout = 60_000;
  servidor.headersTimeout = 15_000;
  return servidor;
}
