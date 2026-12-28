import { writeFileSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

import { ConfigInvalida, lerConfigMensageiro } from "../src/mensageiro/config.js";
import { TOKEN_MINIMO, extrairBearer, lerToken, tokenConfere } from "../src/mensageiro/autenticacao.js";
import type { EventoVerificador } from "../src/mensageiro/eventos.js";
import { ClienteVerificador } from "../src/mensageiro/verificador.js";
import { GRUPO_APROVACOES, TOKEN_BROKER, TOKEN_MENSAGEIRO, canario, dirTemp, logCaptura } from "./mensageiro-util.js";

const ENV_MINIMO = {
  GRUPO_APROVACOES,
  BROKER_TOKEN_FILE: "/run/t/broker",
  VERIFICADOR_TOKEN_FILE: "/run/t/verificador",
  MENSAGEIRO_TOKEN_FILE: "/run/t/mensageiro",
};

describe("config do mensageiro", () => {
  it("padrões: porta 8801, verificador interno, volume /dados", () => {
    expect(lerConfigMensageiro(ENV_MINIMO)).toMatchObject({
      porta: 8801,
      grupoAprovacoes: GRUPO_APROVACOES,
      verificadorUrl: "http://verificador:8800",
      sessaoDir: "/dados/sessao",
      enviadosFile: "/dados/enviados.json",
      parearNumero: null,
      proxy: null,
      waVersion: null,
      heartbeatMs: 60_000,
    });
  });

  it("reaproveita a leitura de pareamento, proxy e versão do arquivador", () => {
    const c = lerConfigMensageiro({
      ...ENV_MINIMO,
      PAREAR_NUMERO: "+55 (00) 0000-00001",
      HTTPS_PROXY: "http://egress:3128",
      WA_VERSION: "2,3000,1234567890",
      VERIFICADOR_URL: "http://verificador:8800/",
    });
    expect(c).toMatchObject({ parearNumero: "5500000000001", proxy: "http://egress:3128", waVersion: [2, 3000, 1234567890], verificadorUrl: "http://verificador:8800" });
  });

  it("grupo e tokens são obrigatórios; valores inválidos são recusados", () => {
    for (const falta of Object.keys(ENV_MINIMO)) {
      const env: Record<string, string> = { ...ENV_MINIMO };
      delete env[falta];
      expect(() => lerConfigMensageiro(env), falta).toThrow(ConfigInvalida);
    }
    expect(() => lerConfigMensageiro({ ...ENV_MINIMO, GRUPO_APROVACOES: "5500000000002@s.whatsapp.net" })).toThrow(ConfigInvalida);
    expect(() => lerConfigMensageiro({ ...ENV_MINIMO, VERIFICADOR_URL: "ftp://x" })).toThrow(ConfigInvalida);
    expect(() => lerConfigMensageiro({ ...ENV_MINIMO, PORTA: "0" })).toThrow(ConfigInvalida);
    expect(() => lerConfigMensageiro({ ...ENV_MINIMO, PORTA: "80a" })).toThrow(ConfigInvalida);
    expect(() => lerConfigMensageiro({ ...ENV_MINIMO, PAREAR_NUMERO: "abc" })).toThrow(ConfigInvalida);
  });
});

describe("autenticação por token", () => {
  it("lê o token do arquivo (sem espaços) e trata ausente/curto como nulo", () => {
    const dir = dirTemp();
    writeFileSync(join(dir, "ok"), `  ${TOKEN_BROKER}\n`);
    writeFileSync(join(dir, "curto"), "a".repeat(TOKEN_MINIMO - 1));
    expect(lerToken(join(dir, "ok"))).toBe(TOKEN_BROKER);
    expect(lerToken(join(dir, "curto"))).toBeNull();
    expect(lerToken(join(dir, "nao-existe"))).toBeNull();
  });

  it("extrai só `Bearer <token>` e compara em tempo constante (nulo nunca confere)", () => {
    expect(extrairBearer(`Bearer ${TOKEN_BROKER}`)).toBe(TOKEN_BROKER);
    for (const h of [undefined, "", "Basic abc", `bearer ${TOKEN_BROKER}`, `Bearer ${TOKEN_BROKER} extra`, "Bearer "]) {
      expect(extrairBearer(h), String(h)).toBeNull();
    }
    expect(tokenConfere(TOKEN_BROKER, TOKEN_BROKER)).toBe(true);
    expect(tokenConfere(`${TOKEN_BROKER}x`, TOKEN_BROKER)).toBe(false);
    expect(tokenConfere(TOKEN_BROKER.slice(0, -1), TOKEN_BROKER)).toBe(false);
    expect(tokenConfere(null, TOKEN_BROKER)).toBe(false);
    expect(tokenConfere(TOKEN_BROKER, null)).toBe(false);
    expect(tokenConfere("", "")).toBe(false);
  });
});

const EV: EventoVerificador = {
  tipo: "mensagem",
  remoteJid: GRUPO_APROVACOES,
  participant: "100000000000002@lid",
  participant_alt: null,
  fromMe: false,
  isForwarded: false,
  stanzaId_citada: "PREVIA01",
  msg_id: "MSG0001",
  texto: "ok",
  ts: 1798050504,
};

interface Chamada {
  url: string;
  headers: Record<string, string>;
  corpo: unknown;
}

function montarCliente(respostas: Array<number | Error>) {
  const dir = dirTemp();
  const tokenFile = join(dir, "mensageiro");
  writeFileSync(tokenFile, TOKEN_MENSAGEIRO);
  const chamadas: Chamada[] = [];
  const esperas: number[] = [];
  const cap = logCaptura();
  let i = 0;
  const fetchFalso = ((url: string, init: { headers: Record<string, string>; body: string }) => {
    chamadas.push({ url, headers: init.headers, corpo: JSON.parse(init.body) });
    const r = respostas[Math.min(i++, respostas.length - 1)];
    if (r instanceof Error || r === undefined) return Promise.reject(r ?? new Error("sem resposta"));
    return Promise.resolve(new Response("{}", { status: r }));
  }) as unknown as typeof fetch;
  const cliente = new ClienteVerificador({
    baseUrl: "http://verificador:8800/",
    tokenFile,
    log: cap.log,
    fetch: fetchFalso,
    esperar: (ms) => {
      esperas.push(ms);
      return Promise.resolve();
    },
    agora: () => 1798050504_000,
  });
  return { cliente, chamadas, esperas, cap, tokenFile };
}

describe("cliente do verificador", () => {
  it("POST /eventos com o token do mensageiro, em ordem", async () => {
    const { cliente, chamadas } = montarCliente([200]);
    cliente.enviarEvento(EV);
    cliente.enviarEvento({ ...EV, msg_id: "MSG0002" });
    await cliente.ocioso();
    expect(chamadas.map((c) => c.url)).toEqual(["http://verificador:8800/eventos", "http://verificador:8800/eventos"]);
    expect(chamadas.map((c) => (c.corpo as EventoVerificador).msg_id)).toEqual(["MSG0001", "MSG0002"]);
    expect(chamadas[0]?.headers["authorization"]).toBe(`Bearer ${TOKEN_MENSAGEIRO}`);
    expect(chamadas[0]?.corpo).toEqual(EV);
  });

  it("heartbeat: POST /heartbeat com ts em segundos", async () => {
    const { cliente, chamadas } = montarCliente([200]);
    await expect(cliente.heartbeat()).resolves.toBe(true);
    expect(chamadas).toHaveLength(1);
    expect(chamadas[0]?.url).toBe("http://verificador:8800/heartbeat");
    expect(chamadas[0]?.corpo).toEqual({ ts: 1798050504, conectado: true });
  });

  it("erro de rede ou 5xx: tenta de novo (3 tentativas); 4xx: desiste na hora", async () => {
    const a = montarCliente([new Error("recusou"), 503, 200]);
    a.cliente.enviarEvento(EV);
    await a.cliente.ocioso();
    expect(a.chamadas).toHaveLength(3);
    expect(a.esperas).toEqual([1000, 3000]);

    const b = montarCliente([500]);
    b.cliente.enviarEvento(EV);
    await b.cliente.ocioso();
    expect(b.chamadas).toHaveLength(3);
    expect(b.cap.tudo()).toContain("perdido");

    const c = montarCliente([401]);
    c.cliente.enviarEvento(EV);
    await c.cliente.ocioso();
    expect(c.chamadas).toHaveLength(1);
    await expect(c.cliente.heartbeat()).resolves.toBe(false);
  });

  it("sem token legível não chama o verificador", async () => {
    const { cliente, chamadas, tokenFile } = montarCliente([200]);
    writeFileSync(tokenFile, "");
    await expect(cliente.heartbeat()).resolves.toBe(false);
    expect(chamadas).toEqual([]);
  });

  it("fila cheia descarta o evento novo e registra", async () => {
    const dir = dirTemp();
    writeFileSync(join(dir, "t"), TOKEN_MENSAGEIRO);
    const cap = logCaptura();
    const cliente = new ClienteVerificador({
      baseUrl: "http://verificador:8800",
      tokenFile: join(dir, "t"),
      log: cap.log,
      maxFila: 1,
      fetch: (() => Promise.resolve(new Response("{}"))) as unknown as typeof fetch,
    });
    cliente.enviarEvento(EV);
    cliente.enviarEvento(EV);
    await cliente.ocioso();
    expect(cap.tudo()).toContain("descartado_fila_cheia");
  });

  it("canário: o texto do evento vai ao verificador e não aparece nos logs", async () => {
    for (const respostas of [[200], [500], [new Error("falha")]]) {
      const { cliente, chamadas, cap } = montarCliente(respostas);
      const segredo = canario();
      cliente.enviarEvento({ ...EV, texto: segredo });
      await cliente.ocioso();
      expect(JSON.stringify(chamadas[0]?.corpo)).toContain(segredo);
      expect(cap.tudo()).not.toContain(segredo);
      expect(cap.tudo()).not.toContain(TOKEN_MENSAGEIRO);
    }
  });
});
