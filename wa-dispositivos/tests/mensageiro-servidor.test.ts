import { writeFileSync } from "node:fs";
import type { AddressInfo } from "node:net";
import type { Server } from "node:http";
import { join } from "node:path";

import { afterEach, describe, expect, it } from "vitest";

import { Enviador, type SocketEnvio } from "../src/mensageiro/envio.js";
import { ArquivoEnvios } from "../src/mensageiro/idempotencia.js";
import { criarServidor } from "../src/mensageiro/servidor.js";
import {
  DESTINO_PN,
  GRUPO_APROVACOES,
  TOKEN_BROKER,
  TOKEN_MENSAGEIRO,
  TOKEN_VERIFICADOR,
  canario,
  dirTemp,
  logCaptura,
  socketBlindado,
} from "./mensageiro-util.js";

const PID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee";
const abertos: Server[] = [];

afterEach(async () => {
  while (abertos.length > 0) {
    const s = abertos.pop();
    await new Promise<void>((r) => s?.close(() => r()));
  }
});

async function subir(opc: { falhaEnvio?: boolean; limiteCorpo?: number } = {}) {
  const dir = dirTemp();
  const tokenBroker = join(dir, "broker");
  const tokenVerificador = join(dir, "verificador");
  writeFileSync(tokenBroker, `${TOKEN_BROKER}\n`);
  writeFileSync(tokenVerificador, TOKEN_VERIFICADOR);
  const s = socketBlindado(opc);
  const cap = logCaptura();
  const sock: SocketEnvio = { sendMessage: (j, c) => s.socket["sendMessage"]?.(j, c) as Promise<unknown> };
  const enviador = new Enviador({
    socket: () => sock,
    controle: s.controle,
    grupoAprovacoes: GRUPO_APROVACOES,
    registro: new ArquivoEnvios(join(dir, "enviados.json")),
    log: cap.log,
  });
  const servidor = criarServidor({
    enviador,
    tokenBrokerFile: tokenBroker,
    tokenVerificadorFile: tokenVerificador,
    conectado: () => true,
    log: cap.log,
    ...(opc.limiteCorpo ? { limiteCorpo: opc.limiteCorpo } : {}),
  });
  await new Promise<void>((r) => servidor.listen(0, "127.0.0.1", () => r()));
  abertos.push(servidor);
  const base = `http://127.0.0.1:${String((servidor.address() as AddressInfo).port)}`;
  const chamar = async (caminho: string, opcoes: { token?: string | null; corpo?: unknown; bruto?: string; metodo?: string } = {}) => {
    const headers: Record<string, string> = { "content-type": "application/json" };
    if (opcoes.token) headers["authorization"] = `Bearer ${opcoes.token}`;
    const resp = await fetch(`${base}${caminho}`, {
      method: opcoes.metodo ?? "POST",
      headers,
      ...(opcoes.metodo === "GET" ? {} : { body: opcoes.bruto ?? JSON.stringify(opcoes.corpo ?? {}) }),
    });
    return { status: resp.status, json: (await resp.json()) as Record<string, unknown> };
  };
  return { s, cap, chamar, dir };
}

describe("servidor interno: autenticação por rota", () => {
  it("sem token, token errado ou token da outra rota: 401 e nada é enviado", async () => {
    const { s, chamar } = await subir();
    const corpoPostar = { partes: ["x"] };
    const corpoEnviar = { pending_id: PID, destino: DESTINO_PN, texto: "x" };
    for (const token of [null, "errado", `${TOKEN_BROKER}x`, TOKEN_BROKER.slice(1), TOKEN_MENSAGEIRO, TOKEN_BROKER]) {
      expect((await chamar("/postar", { token, corpo: corpoPostar })).status, String(token)).toBe(401);
    }
    for (const token of [null, "errado", TOKEN_VERIFICADOR, TOKEN_MENSAGEIRO]) {
      expect((await chamar("/enviar", { token, corpo: corpoEnviar })).status, String(token)).toBe(401);
    }
    expect(s.enviadas).toEqual([]);
  });

  it("token vazio ou curto demais no arquivo = ninguém entra (falha fechada)", async () => {
    const { chamar, dir } = await subir();
    writeFileSync(join(dir, "broker"), "");
    expect((await chamar("/enviar", { token: "", corpo: {} })).status).toBe(401);
    writeFileSync(join(dir, "broker"), "curto");
    expect((await chamar("/enviar", { token: "curto", corpo: {} })).status).toBe(401);
  });

  it("o token é relido a cada requisição (rotação sem reiniciar)", async () => {
    const { chamar, dir } = await subir();
    const corpo = { pending_id: PID, destino: DESTINO_PN, texto: "x" };
    expect((await chamar("/enviar", { token: TOKEN_BROKER, corpo })).status).toBe(200);
    writeFileSync(join(dir, "broker"), "token-rotacionado-0123456789");
    expect((await chamar("/enviar", { token: TOKEN_BROKER, corpo })).status).toBe(401);
    expect((await chamar("/enviar", { token: "token-rotacionado-0123456789", corpo })).status).toBe(200);
  });
});

describe("servidor interno: rotas", () => {
  it("POST /postar: manda ao grupo de aprovações e devolve os ids", async () => {
    const { s, chamar } = await subir();
    const r = await chamar("/postar", { token: TOKEN_VERIFICADOR, corpo: { partes: ["(1/2) a", "(2/2) b"] } });
    expect(r).toEqual({ status: 200, json: { ids: ["WAMSG0001", "WAMSG0002"] } });
    expect(s.enviadas.map((e) => e.jid)).toEqual([GRUPO_APROVACOES, GRUPO_APROVACOES]);
  });

  it("/postar não aceita campo de destino (só o grupo de aprovações é possível)", async () => {
    const { s, chamar } = await subir();
    const r = await chamar("/postar", { token: TOKEN_VERIFICADOR, corpo: { partes: ["x"], destino: DESTINO_PN } });
    expect(r.status).toBe(400);
    expect(s.enviadas).toEqual([]);
  });

  it("POST /enviar: devolve msg_id e é idempotente por pending_id", async () => {
    const { s, chamar } = await subir();
    const corpo = { pending_id: PID, destino: DESTINO_PN, texto: "olá" };
    const a = await chamar("/enviar", { token: TOKEN_BROKER, corpo });
    const b = await chamar("/enviar", { token: TOKEN_BROKER, corpo });
    expect(a).toEqual({ status: 200, json: { msg_id: "WAMSG0001" } });
    expect(b).toEqual(a);
    expect(s.enviadas).toHaveLength(1);
    const conflito = await chamar("/enviar", { token: TOKEN_BROKER, corpo: { ...corpo, texto: "outro" } });
    expect([conflito.status, conflito.json["erro"]]).toEqual([409, "pending_id_conflito"]);
  });

  it("/enviar: campos extras, faltando ou tipos errados = 400; destino proibido = 403; falha = 502", async () => {
    const { s, chamar } = await subir();
    const ok = { pending_id: PID, destino: DESTINO_PN, texto: "x" };
    const casos: Array<[unknown, number]> = [
      [{ ...ok, quoted: "A" }, 400],
      [{ pending_id: PID, destino: DESTINO_PN }, 400],
      [[ok], 400],
      [null, 400],
      [{ ...ok, destino: "5500000000002" }, 400],
      [{ ...ok, destino: GRUPO_APROVACOES }, 403],
    ];
    for (const [corpo, status] of casos) expect((await chamar("/enviar", { token: TOKEN_BROKER, corpo })).status, JSON.stringify(corpo)).toBe(status);
    expect((await chamar("/enviar", { token: TOKEN_BROKER, bruto: "{nao e json" })).status).toBe(400);
    expect(s.enviadas).toEqual([]);
    const falha = await subir({ falhaEnvio: true });
    expect((await falha.chamar("/enviar", { token: TOKEN_BROKER, corpo: ok })).status).toBe(502);
  });

  it("corpo grande demais: 413; rota/método desconhecidos: 404/405; /saude sem token", async () => {
    const { chamar } = await subir({ limiteCorpo: 200 });
    const grande = { pending_id: PID, destino: DESTINO_PN, texto: "x".repeat(500) };
    expect((await chamar("/enviar", { token: TOKEN_BROKER, corpo: grande })).status).toBe(413);
    expect((await chamar("/outra", { token: TOKEN_BROKER })).status).toBe(404);
    expect((await chamar("/enviar", { token: TOKEN_BROKER, metodo: "GET" })).status).toBe(405);
    expect(await chamar("/saude", { metodo: "GET" })).toEqual({ status: 200, json: { ok: true, conectado: true } });
    expect((await chamar("/saude", { metodo: "POST" })).status).toBe(405);
  });

  it("canário: texto de /enviar e /postar nunca aparece nos logs nem nas respostas de erro", async () => {
    const { cap, chamar } = await subir();
    const segredo = canario();
    const respostas = [
      await chamar("/enviar", { token: TOKEN_BROKER, corpo: { pending_id: PID, destino: DESTINO_PN, texto: `a ${segredo}` } }),
      await chamar("/enviar", { token: TOKEN_BROKER, corpo: { pending_id: PID, destino: DESTINO_PN, texto: `b ${segredo}` } }),
      await chamar("/enviar", { token: TOKEN_BROKER, corpo: { pending_id: PID, destino: "x", texto: segredo } }),
      await chamar("/postar", { token: TOKEN_VERIFICADOR, corpo: { partes: [`p ${segredo}`] } }),
      await chamar("/postar", { token: "errado", corpo: { partes: [segredo] } }),
    ];
    expect(JSON.stringify(respostas)).not.toContain(segredo);
    expect(cap.tudo()).not.toContain(segredo);
    expect(cap.tudo()).not.toContain(TOKEN_BROKER);
    expect(cap.tudo()).not.toContain(TOKEN_VERIFICADOR);
  });
});
