import { mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { ClienteIngest } from "../src/arquivador/ingest.js";
import type { Logger } from "../src/arquivador/log.js";
import type { EventoIngest } from "../src/arquivador/tipos.js";
import { ANA, GRUPO, TS } from "./fixtures.js";
import { validarLote } from "./validador-contrato.js";

const TOKEN = "token-de-teste-ingest-0123456789";
const SEGREDO = "TEXTO-SECRETO-DA-MENSAGEM";
const BASE = "http://broker.invalido:8701";

interface Chamada {
  url: string;
  metodo: string;
  auth: string | null;
  tipoConteudo: string | null;
  corpo: { eventos: EventoIngest[] } | null;
}
type Resposta = number | Error | { status: number; corpo: unknown };

function fetchFalso(respostas: Resposta[] | ((n: number, c: Chamada) => Resposta)) {
  const chamadas: Chamada[] = [];
  const fn = async (url: string | URL | Request, init?: RequestInit): Promise<Response> => {
    const headers = new Headers(init?.headers);
    const c: Chamada = {
      url: String(url),
      metodo: init?.method ?? "GET",
      auth: headers.get("authorization"),
      tipoConteudo: headers.get("content-type"),
      corpo: typeof init?.body === "string" ? (JSON.parse(init.body) as Chamada["corpo"]) : null,
    };
    chamadas.push(c);
    const idx = chamadas.length - 1;
    const r = typeof respostas === "function" ? respostas(idx, c) : (respostas[idx] ?? respostas[respostas.length - 1] ?? 200);
    if (r instanceof Error) throw r;
    const status = typeof r === "number" ? r : r.status;
    const corpo =
      typeof r === "number"
        ? { aceitos: c.corpo?.eventos.length ?? 0, ignorados: 0 }
        : r.corpo;
    return new Response(JSON.stringify(corpo), { status, headers: { "content-type": "application/json" } });
  };
  return { fn: fn as typeof fetch, chamadas };
}

function logFalso() {
  const registros: Array<{ nivel: string; obj: unknown; msg: string }> = [];
  const mk = (nivel: string) => (obj: unknown, msg?: string) => {
    registros.push({ nivel, obj, msg: msg ?? "" });
  };
  const log: Logger = { debug: mk("debug"), info: mk("info"), warn: mk("warn"), error: mk("error") };
  return { log, registros, texto: () => JSON.stringify(registros) };
}

function evMsg(i: number, texto: string | null = `msg ${i}`): EventoIngest {
  return {
    tipo: "mensagem",
    msg_id: `ID${String(i).padStart(5, "0")}`,
    chat_jid: ANA.jid,
    de_mim: false,
    ts: TS + i,
    remetente: { jid: ANA.jid, numero: ANA.numero, lid: null, nome: "Ana" },
    tipo_msg: "texto",
    texto,
    citada_id: null,
    origem: "tempo_real",
  };
}

describe("ClienteIngest", () => {
  let dir = "";
  let tokenFile = "";
  let filaDir = "";
  let relogio = 1_800_000_000_000;
  const criados: ClienteIngest[] = [];

  beforeEach(() => {
    dir = mkdtempSync(join(tmpdir(), "ingest-"));
    tokenFile = join(dir, "ingest-token");
    filaDir = join(dir, "fila");
    writeFileSync(tokenFile, `${TOKEN}\n`);
    relogio = 1_800_000_000_000;
  });
  afterEach(async () => {
    for (const c of criados.splice(0)) await c.parar();
    rmSync(dir, { recursive: true, force: true });
  });

  function criar(f: typeof fetch, extra: Partial<ConstructorParameters<typeof ClienteIngest>[0]> = {}) {
    const l = logFalso();
    const c = new ClienteIngest({
      baseUrl: BASE,
      tokenFile,
      filaDir,
      log: l.log,
      fetch: f,
      agora: () => relogio,
      agendar: false,
      ...extra,
    });
    criados.push(c);
    return { c, ...l };
  }

  const arquivosFila = () => readdirSync(filaDir).filter((n) => n.endsWith(".jsonl"));

  it("envia um lote: POST /ingest/wa com Bearer e corpo no contrato; a fila fica vazia", async () => {
    const f = fetchFalso([200]);
    const { c } = criar(f.fn);
    c.enfileirar(evMsg(1));
    c.enfileirar({ tipo: "apagada", msg_id: "X", chat_jid: GRUPO });
    await c.flush();
    expect(f.chamadas).toHaveLength(1);
    const ch = f.chamadas[0];
    expect(ch?.url).toBe(`${BASE}/ingest/wa`);
    expect(ch?.metodo).toBe("POST");
    expect(ch?.auth).toBe(`Bearer ${TOKEN}`);
    expect(ch?.tipoConteudo).toMatch(/application\/json/);
    expect(ch?.corpo?.eventos).toHaveLength(2);
    expect(validarLote(ch?.corpo)).toEqual([]);
    expect(arquivosFila()).toEqual([]);
  });

  it("lotes de no máximo 200 eventos", async () => {
    const f = fetchFalso([200]);
    const { c } = criar(f.fn);
    for (let i = 0; i < 450; i++) c.enfileirar(evMsg(i));
    await c.flush();
    expect(f.chamadas.map((x) => x.corpo?.eventos.length)).toEqual([200, 200, 50]);
    const ids = f.chamadas.flatMap((x) => x.corpo?.eventos ?? []).map((e) => (e.tipo === "mensagem" ? e.msg_id : ""));
    expect(new Set(ids).size).toBe(450);
    expect(arquivosFila()).toEqual([]);
  });

  it("limita o lote também por bytes (textos grandes)", async () => {
    const f = fetchFalso([200]);
    const { c } = criar(f.fn, { maxBytesLote: 50_000 });
    for (let i = 0; i < 10; i++) c.enfileirar(evMsg(i, "x".repeat(20_000)));
    await c.flush();
    expect(f.chamadas.length).toBeGreaterThan(1);
    for (const ch of f.chamadas) expect(JSON.stringify(ch.corpo).length).toBeLessThan(50_000 + 25_000);
    expect(f.chamadas.reduce((n, x) => n + (x.corpo?.eventos.length ?? 0), 0)).toBe(10);
  });

  it("o lote sai sozinho após a janela de tempo", async () => {
    const f = fetchFalso([200]);
    const { c } = criar(f.fn, { agendar: true, janelaMs: 40 });
    c.enfileirar(evMsg(1));
    expect(f.chamadas).toHaveLength(0);
    await expectEventually(() => expect(f.chamadas).toHaveLength(1));
  });

  it("falha de rede -> vai para a fila em disco (JSONL) -> reenvio no próximo ciclo", async () => {
    const f = fetchFalso((n) => (n < 2 ? new Error("ECONNREFUSED") : 200));
    const { c, registros } = criar(f.fn);
    c.enfileirar(evMsg(1));
    c.enfileirar(evMsg(2));
    await c.flush();
    expect(f.chamadas).toHaveLength(1);
    const arqs = arquivosFila();
    expect(arqs).toHaveLength(1);
    const linhas = readFileSync(join(filaDir, arqs[0] ?? ""), "utf8").trim().split("\n");
    expect(linhas).toHaveLength(2);
    expect(JSON.parse(linhas[0] ?? "{}")).toMatchObject({ t: relogio, e: { tipo: "mensagem", msg_id: "ID00001" } });
    expect(registros.some((r) => r.nivel !== "debug" && r.nivel !== "info")).toBe(true);

    await c.drenar(); // segunda tentativa (a 2ª chamada ainda falha)
    expect(f.chamadas).toHaveLength(2);
    expect(arquivosFila()).toHaveLength(1);
    await c.drenar(); // terceira: sucesso
    expect(f.chamadas).toHaveLength(3);
    expect(f.chamadas[2]?.corpo?.eventos.map((e) => (e.tipo === "mensagem" ? e.msg_id : ""))).toEqual(["ID00001", "ID00002"]);
    expect(arquivosFila()).toEqual([]);
  });

  it("5xx e 429 mantêm a fila; o backoff cresce exponencialmente até o teto e zera no sucesso", async () => {
    const f = fetchFalso((n) => (n === 0 ? 500 : n === 1 ? 429 : n === 2 ? 503 : n === 3 ? 502 : 200));
    const { c } = criar(f.fn, { backoffInicialMs: 1000, backoffMaxMs: 3000 });
    c.enfileirar(evMsg(1));
    await c.flush();
    expect(c.atrasoAtualMs()).toBe(1000);
    await c.drenar();
    expect(c.atrasoAtualMs()).toBe(2000);
    await c.drenar();
    expect(c.atrasoAtualMs()).toBe(3000);
    await c.drenar();
    expect(c.atrasoAtualMs()).toBe(3000);
    await c.drenar();
    expect(c.atrasoAtualMs()).toBe(0);
    expect(arquivosFila()).toEqual([]);
  });

  it("sobrevive a reinício: outro cliente sobre a mesma pasta reenvia o que ficou", async () => {
    const f1 = fetchFalso([new Error("fora")]);
    const a = criar(f1.fn);
    a.c.enfileirar(evMsg(7));
    await a.c.flush();
    await a.c.parar();
    expect(arquivosFila()).toHaveLength(1);
    const f2 = fetchFalso([200]);
    const b = criar(f2.fn);
    await b.c.drenar();
    expect(f2.chamadas).toHaveLength(1);
    expect(arquivosFila()).toEqual([]);
  });

  it("itens com mais de 24 h são descartados com log (sem texto), os recentes seguem", async () => {
    const f2 = fetchFalso([new Error("fora"), 200]);
    const d = criar(f2.fn);
    d.c.enfileirar(evMsg(10, SEGREDO));
    await d.c.flush();
    relogio += 25 * 3600 * 1000;
    d.c.enfileirar(evMsg(11, SEGREDO));
    await d.c.flush();
    const enviados = f2.chamadas.at(-1)?.corpo?.eventos ?? [];
    expect(enviados.map((e) => (e.tipo === "mensagem" ? e.msg_id : ""))).toEqual(["ID00011"]);
    expect(d.registros.some((r) => /descart/i.test(r.msg) && JSON.stringify(r.obj).includes("1"))).toBe(true);
    expect(d.texto()).not.toContain(SEGREDO);
    expect(readdirSync(filaDir).filter((n) => n.endsWith(".jsonl"))).toEqual([]);
  });

  it("401 e 403 do broker: loga erro, mantém a fila e tenta de novo (relê o token)", async () => {
    for (const status of [401, 403]) {
      rmSync(filaDir, { recursive: true, force: true });
      const f = fetchFalso((n) => (n < 2 ? { status, corpo: { erro: "nao" } } : 200));
      const { c, registros } = criar(f.fn);
      c.enfileirar(evMsg(1, SEGREDO));
      await c.flush();
      expect(arquivosFila(), `status ${status}`).toHaveLength(1);
      const erro = registros.find((r) => r.nivel === "error");
      expect(erro, `status ${status}`).toBeDefined();
      expect(JSON.stringify(erro)).toContain(String(status));
      // o deploy troca o token; o próximo ciclo usa o novo valor
      writeFileSync(tokenFile, "token-novo\n");
      await c.drenar();
      expect(f.chamadas[1]?.auth).toBe("Bearer token-novo");
      await c.drenar();
      expect(f.chamadas).toHaveLength(3);
      expect(arquivosFila()).toEqual([]);
    }
  });

  it("token ausente: nada é enviado, a fila é mantida e há log de erro", async () => {
    rmSync(tokenFile);
    const f = fetchFalso([200]);
    const { c, registros } = criar(f.fn);
    c.enfileirar(evMsg(1));
    await c.flush();
    expect(f.chamadas).toHaveLength(0);
    expect(arquivosFila()).toHaveLength(1);
    expect(registros.some((r) => r.nivel === "error")).toBe(true);
  });

  it("400 do broker: divide o lote até isolar o evento malformado, que é descartado sem texto no log", async () => {
    const f = fetchFalso((_n, c) =>
      c.corpo?.eventos.some((e) => e.tipo === "mensagem" && e.msg_id === "ID00002")
        ? { status: 400, corpo: { erro: "malformado", indice: 0 } }
        : 200,
    );
    const { c, registros, texto } = criar(f.fn);
    for (const i of [1, 2, 3, 4]) c.enfileirar(evMsg(i, SEGREDO));
    await c.flush();
    const aceitos = f.chamadas
      .filter((x) => !x.corpo?.eventos.some((e) => e.tipo === "mensagem" && e.msg_id === "ID00002"))
      .flatMap((x) => x.corpo?.eventos ?? [])
      .map((e) => (e.tipo === "mensagem" ? e.msg_id : ""));
    expect(new Set(aceitos)).toEqual(new Set(["ID00001", "ID00003", "ID00004"]));
    expect(arquivosFila()).toEqual([]);
    expect(registros.some((r) => r.nivel === "error" || r.nivel === "warn")).toBe(true);
    expect(texto()).not.toContain(SEGREDO);
  });

  it("nenhum texto de mensagem nem número completo aparece nos logs", async () => {
    const f = fetchFalso((n) => (n === 0 ? new Error(`falha de rede ${SEGREDO}`) : n === 1 ? 500 : 200));
    const { c, texto } = criar(f.fn);
    c.enfileirar(evMsg(1, SEGREDO));
    await c.flush();
    await c.drenar();
    await c.drenar();
    const t = texto();
    expect(t).not.toContain(SEGREDO);
    expect(t).not.toContain(ANA.numero);
    expect(t).not.toContain(TOKEN);
  });

  it("buscarExclusoes: GET /ingest/exclusoes com Bearer; erro devolve null", async () => {
    const f = fetchFalso([{ status: 200, corpo: { jids: [ANA.jid], nomes: ["Aprovações"] } }]);
    const { c } = criar(f.fn);
    expect(await c.buscarExclusoes()).toEqual({ jids: [ANA.jid], nomes: ["Aprovações"] });
    expect(f.chamadas[0]).toMatchObject({ url: `${BASE}/ingest/exclusoes`, metodo: "GET", auth: `Bearer ${TOKEN}` });

    const g = fetchFalso([403]);
    const r = criar(g.fn);
    expect(await r.c.buscarExclusoes()).toBeNull();
    expect(r.registros.some((x) => x.nivel === "error")).toBe(true);

    const h = fetchFalso([{ status: 200, corpo: { jids: "errado" } }]);
    expect(await criar(h.fn).c.buscarExclusoes()).toBeNull();
    const i = fetchFalso([new Error("fora")]);
    expect(await criar(i.fn).c.buscarExclusoes()).toBeNull();
  });
});

async function expectEventually(fn: () => void, ms = 3000): Promise<void> {
  const limite = Date.now() + ms;
  for (;;) {
    try {
      fn();
      return;
    } catch (e) {
      if (Date.now() > limite) throw e;
      await new Promise((r) => setTimeout(r, 10));
    }
  }
}
