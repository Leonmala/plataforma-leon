import { readFileSync, statSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

import { AllowlistEnvio } from "../src/arquivador/blindagem.js";
import { Enviador, ErroApi, type SocketEnvio, destinoValido } from "../src/mensageiro/envio.js";
import { ArquivoEnvios } from "../src/mensageiro/idempotencia.js";
import { DESTINO_LID, DESTINO_PN, GRUPO_APROVACOES, OUTRO_GRUPO, canario, dirTemp, logCaptura, socketBlindado } from "./mensageiro-util.js";

const PID = "11111111-2222-4333-8444-555555555555";

function montar(opc: { falhaEnvio?: boolean; semId?: boolean; arquivo?: string; semSocket?: boolean } = {}) {
  const s = socketBlindado(opc);
  const cap = logCaptura();
  const arquivo = opc.arquivo ?? join(dirTemp(), "enviados.json");
  const registro = new ArquivoEnvios(arquivo);
  const sock: SocketEnvio = { sendMessage: (jid, conteudo) => s.socket["sendMessage"]?.(jid, conteudo) as Promise<unknown> };
  const enviador = new Enviador({
    socket: () => (opc.semSocket ? null : sock),
    controle: s.controle,
    grupoAprovacoes: GRUPO_APROVACOES,
    registro,
    log: cap.log,
  });
  return { s, cap, arquivo, registro, enviador };
}

async function erroDe(p: Promise<unknown>): Promise<ErroApi> {
  try {
    await p;
  } catch (e) {
    expect(e).toBeInstanceOf(ErroApi);
    return e as ErroApi;
  }
  throw new Error("esperava erro");
}

describe("/postar: só para o grupo de aprovações", () => {
  it("envia as partes em ordem ao grupo e devolve os ids", async () => {
    const { s, enviador } = montar();
    const ids = await enviador.postar(["parte 1", "parte 2"]);
    expect(ids).toEqual(["WAMSG0001", "WAMSG0002"]);
    expect(s.enviadas.map((e) => e.jid)).toEqual([GRUPO_APROVACOES, GRUPO_APROVACOES]);
    expect(s.enviadas.map((e) => e.conteudo)).toEqual([
      { text: "parte 1", linkPreview: null },
      { text: "parte 2", linkPreview: null },
    ]);
    expect(s.enviadas.every((e) => e.extras.length === 0)).toBe(true);
  });

  it("valida o formato: 1 a 3 partes de texto não vazio", async () => {
    const { s, enviador } = montar();
    for (const ruim of [undefined, [], "x", ["a", "b", "c", "d"], [""], ["  "], [1], ["a".repeat(4097)], [null]]) {
      expect((await erroDe(enviador.postar(ruim))).codigo, JSON.stringify(ruim)).toBe("partes_invalidas");
    }
    expect(s.enviadas).toEqual([]);
  });

  it("falha no meio informa os ids já enviados; sem conexão não envia nada", async () => {
    const falha = montar({ falhaEnvio: true });
    const e = await erroDe(falha.enviador.postar(["a"]));
    expect([e.status, e.codigo, e.extra]).toEqual([502, "falha_envio", { ids: [] }]);
    const sem = montar({ semSocket: true });
    expect((await erroDe(sem.enviador.postar(["a"]))).status).toBe(503);
  });

  it("não deixa permissão aberta depois do envio (nem em caso de falha)", async () => {
    const ok = montar();
    await ok.enviador.postar(["a"]);
    expect(ok.s.controle.permite(GRUPO_APROVACOES)).toBe(false);
    const falha = montar({ falhaEnvio: true });
    await erroDe(falha.enviador.postar(["a"]));
    expect(falha.s.controle.permite(GRUPO_APROVACOES)).toBe(false);
  });
});

describe("/enviar: texto a um destino, idempotente por pending_id", () => {
  it("envia ao destino pedido (número, LID ou grupo) como texto puro", async () => {
    const { s, enviador } = montar();
    for (const [i, destino] of [DESTINO_PN, DESTINO_LID, OUTRO_GRUPO].entries()) {
      const r = await enviador.enviar(`${PID}-${String(i)}`, destino, "olá");
      expect(r).toEqual({ msg_id: `WAMSG000${String(i + 1)}`, repetido: false });
    }
    expect(s.enviadas.map((e) => e.jid)).toEqual([DESTINO_PN, DESTINO_LID, OUTRO_GRUPO]);
    expect(s.contagem().total).toBe(0);
  });

  it("segunda chamada com o mesmo pending_id devolve o mesmo msg_id sem reenviar", async () => {
    const { s, enviador } = montar();
    const a = await enviador.enviar(PID, DESTINO_PN, "olá");
    const b = await enviador.enviar(PID, DESTINO_PN, "olá");
    expect(b).toEqual({ msg_id: a.msg_id, repetido: true });
    expect(s.enviadas).toHaveLength(1);
  });

  it("chamadas simultâneas com o mesmo pending_id enviam uma vez só", async () => {
    const { s, enviador } = montar();
    const rs = await Promise.all([1, 2, 3].map(() => enviador.enviar(PID, DESTINO_PN, "olá")));
    expect(new Set(rs.map((r) => r.msg_id)).size).toBe(1);
    expect(s.enviadas).toHaveLength(1);
  });

  it("a idempotência sobrevive à reinicialização (arquivo no volume)", async () => {
    const primeira = montar();
    const a = await primeira.enviador.enviar(PID, DESTINO_PN, "olá");
    const segunda = montar({ arquivo: primeira.arquivo });
    const b = await segunda.enviador.enviar(PID, DESTINO_PN, "olá");
    expect(b.msg_id).toBe(a.msg_id);
    expect(segunda.s.enviadas).toEqual([]);
    expect((statSync(primeira.arquivo).mode & 0o777).toString(8)).toBe("600");
  });

  it("mesmo pending_id com destino ou texto diferente: conflito 409, nada enviado", async () => {
    const { s, enviador } = montar();
    await enviador.enviar(PID, DESTINO_PN, "olá");
    expect((await erroDe(enviador.enviar(PID, DESTINO_LID, "olá"))).codigo).toBe("pending_id_conflito");
    expect((await erroDe(enviador.enviar(PID, DESTINO_PN, "outro texto"))).status).toBe(409);
    expect(s.enviadas).toHaveLength(1);
  });

  it("falha depois de começar a enviar deixa estado incerto: reenvio recusado (409), nunca duplica", async () => {
    const { s, enviador, arquivo } = montar({ falhaEnvio: true });
    expect((await erroDe(enviador.enviar(PID, DESTINO_PN, "olá"))).codigo).toBe("falha_envio");
    expect((await erroDe(enviador.enviar(PID, DESTINO_PN, "olá"))).codigo).toBe("estado_incerto");
    expect(s.enviadas).toEqual([]);
    expect(JSON.parse(readFileSync(arquivo, "utf8"))[PID].estado).toBe("enviando");
    // processo caiu no meio (registro "enviando" no disco, sem desfecho): também recusa
    const depois = montar({ arquivo });
    expect((await erroDe(depois.enviador.enviar(PID, DESTINO_PN, "olá"))).codigo).toBe("estado_incerto");
    expect(depois.s.enviadas).toEqual([]);
  });

  it("sem conexão: 503 e nada é registrado (pode tentar de novo)", async () => {
    const { enviador, registro } = montar({ semSocket: true });
    expect((await erroDe(enviador.enviar(PID, DESTINO_PN, "olá"))).status).toBe(503);
    expect(registro.tamanho).toBe(0);
  });

  it("destino inválido, texto inválido e pending_id inválido são recusados antes de qualquer envio", async () => {
    const { s, enviador } = montar();
    const destinos = ["", "5500000000002", "5500000000002@s.whatsapp.net:12", "x@g.us", "status@broadcast", "a@newsletter", 5, null, `${DESTINO_PN} `];
    for (const d of destinos) expect((await erroDe(enviador.enviar(PID, d, "olá"))).codigo, String(d)).toBe("destino_invalido");
    for (const t of ["", "  ", 5, "a".repeat(4001), undefined]) {
      expect((await erroDe(enviador.enviar(PID, DESTINO_PN, t))).codigo).toBe("texto_invalido");
    }
    for (const p of ["", "curto", "tem espaço 123456", 7, "../../etc/passwd", "a".repeat(65)]) {
      expect((await erroDe(enviador.enviar(p, DESTINO_PN, "olá"))).codigo).toBe("pending_id_invalido");
    }
    expect(s.enviadas).toEqual([]);
    expect(destinoValido(DESTINO_PN) && destinoValido(DESTINO_LID) && destinoValido(OUTRO_GRUPO)).toBe(true);
  });

  it("não escreve no grupo de aprovações (um agente não pode forjar uma prévia)", async () => {
    const { s, enviador } = montar();
    const e = await erroDe(enviador.enviar(PID, GRUPO_APROVACOES, "ref:abcd1234 executado"));
    expect([e.status, e.codigo]).toEqual([403, "destino_proibido"]);
    expect(s.enviadas).toEqual([]);
  });

  it("a blindagem barra um envio fora da allowlist mesmo que o Enviador errasse (e o registro é desfeito)", async () => {
    const s = socketBlindado();
    const registro = new ArquivoEnvios(join(dirTemp(), "e.json"));
    const cap = logCaptura();
    // Enviador com um "controle" diferente do da blindagem: nenhum destino chega a ser liberado no socket.
    const enviador = new Enviador({
      socket: () => ({ sendMessage: (j, c) => s.socket["sendMessage"]?.(j, c) as Promise<unknown> }),
      controle: new AllowlistEnvio(),
      grupoAprovacoes: GRUPO_APROVACOES,
      registro,
      log: cap.log,
    });
    expect((await erroDe(enviador.enviar(PID, DESTINO_PN, "olá"))).codigo).toBe("bloqueado");
    expect(s.enviadas).toEqual([]);
    expect(registro.obter(PID)).toBeUndefined();
    expect(s.contagem().porFuncao["sendMessage"]).toBe(1);
  });

  it("resposta do WhatsApp sem id de mensagem conta como estado incerto", async () => {
    const { enviador } = montar({ semId: true });
    expect((await erroDe(enviador.enviar(PID, DESTINO_PN, "olá"))).codigo).toBe("falha_envio");
    expect((await erroDe(enviador.enviar(PID, DESTINO_PN, "olá"))).codigo).toBe("estado_incerto");
  });

  it("canário: o texto enviado não aparece em nenhum log", async () => {
    const { cap, enviador, arquivo } = montar();
    const segredo = canario();
    await enviador.enviar(PID, DESTINO_PN, `oi ${segredo}`);
    await enviador.postar([`prévia ${segredo}`]);
    await erroDe(enviador.enviar(`${PID}-x`, "invalido", segredo));
    const falha = montar({ falhaEnvio: true });
    await erroDe(falha.enviador.enviar(PID, DESTINO_PN, segredo));
    for (const c of [cap, falha.cap]) {
      expect(c.tudo()).not.toContain(segredo);
      expect(c.tudo()).not.toContain("5500000000002@"); // destino só mascarado
    }
    expect(readFileSync(arquivo, "utf8")).not.toContain(segredo); // o arquivo guarda só o hash
  });
});

describe("registro de envios em arquivo", () => {
  it("arquivo corrompido não é tratado como vazio (evita reenviar tudo)", () => {
    const arquivo = join(dirTemp(), "enviados.json");
    writeFileSync(arquivo, "{ isto não é json");
    expect(() => new ArquivoEnvios(arquivo)).toThrow();
    writeFileSync(arquivo, JSON.stringify({ [PID]: { estado: "quase" } }));
    expect(() => new ArquivoEnvios(arquivo)).toThrow();
  });

  it("descarta entradas com mais de 90 dias e mantém as recentes", () => {
    const arquivo = join(dirTemp(), "enviados.json");
    const agora = 1_800_000_000_000;
    writeFileSync(
      arquivo,
      JSON.stringify({
        antigo: { estado: "enviado", hash: "h", msg_id: "M1", ts: agora - 91 * 24 * 3600 * 1000 },
        recente: { estado: "enviado", hash: "h", msg_id: "M2", ts: agora - 3600 * 1000 },
      }),
    );
    const r = new ArquivoEnvios(arquivo, () => agora);
    expect(r.obter("antigo")).toBeUndefined();
    expect(r.obter("recente")?.msg_id).toBe("M2");
  });

  it("se não consegue gravar, o envio não acontece (sem registro, sem envio)", async () => {
    const s = socketBlindado();
    const registro = new ArquivoEnvios(join(dirTemp(), "e.json"));
    registro.gravar = (): void => {
      throw new Error("disco cheio");
    };
    const enviador = new Enviador({
      socket: () => ({ sendMessage: (j, c) => s.socket["sendMessage"]?.(j, c) as Promise<unknown> }),
      controle: s.controle,
      grupoAprovacoes: GRUPO_APROVACOES,
      registro,
      log: logCaptura().log,
    });
    expect((await erroDe(enviador.enviar(PID, DESTINO_PN, "olá"))).codigo).toBe("registro_indisponivel");
    expect(s.enviadas).toEqual([]);
  });
});
