import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { afterEach, beforeEach, describe, expect, it } from "vitest";

import {
  FiltroExclusao,
  NOMES_SEMPRE_EXCLUIDOS,
  carregarExclusoes,
  normalizarNome,
  salvarExclusoes,
} from "../src/arquivador/exclusao.js";
import { ANA, BIA, GRUPO, GRUPO_APROVACOES } from "./fixtures.js";

describe("normalizarNome", () => {
  it("ignora acento, caixa e espaços extras", () => {
    expect(normalizarNome("Aprovações")).toBe("aprovacoes");
    expect(normalizarNome("  APROVACOES ")).toBe("aprovacoes");
    expect(normalizarNome("Aprovaçoes\u00a0 ")).toBe("aprovacoes");
    expect(normalizarNome("A\u0070\u0072ova\u00e7\u00f5es")).toBe("aprovacoes");
    expect(normalizarNome("Power   Communication")).toBe("power communication");
  });
});

describe("FiltroExclusao", () => {
  it("'Aprovações' é sempre excluída, mesmo com a lista do broker vazia", () => {
    expect(NOMES_SEMPRE_EXCLUIDOS).toContain("Aprovações");
    const f = new FiltroExclusao();
    expect(f.pronto).toBe(false);
    f.atualizar({ jids: [], nomes: [] });
    expect(f.pronto).toBe(true);
    f.registrarNome(GRUPO_APROVACOES, "APROVAÇÕES");
    expect(f.conversaExcluida([GRUPO_APROVACOES])).toBe(true);
    f.registrarNome(GRUPO, "Power Communication");
    expect(f.conversaExcluida([GRUPO])).toBe(false);
  });

  it("exclui por JID exato e por nome vindo do broker", () => {
    const f = new FiltroExclusao();
    f.atualizar({ jids: [ANA.jid], nomes: ["Família"] });
    expect(f.conversaExcluida([ANA.jid])).toBe(true);
    expect(f.conversaExcluida([BIA.jid])).toBe(false);
    f.registrarNome(GRUPO, "familia");
    expect(f.conversaExcluida([GRUPO])).toBe(true);
  });

  it("aceita número puro, @c.us e sufixo de dispositivo na lista", () => {
    const f = new FiltroExclusao();
    f.atualizar({ jids: ["5500000000002", "5500000000003@c.us", "100000000000009:4@lid", "lixo sem forma"], nomes: [] });
    expect(f.conversaExcluida([ANA.jid])).toBe(true);
    expect(f.conversaExcluida([BIA.jid])).toBe(true);
    expect(f.conversaExcluida(["100000000000009@lid"])).toBe(true);
  });

  it("número e LID da mesma pessoa são a mesma conversa (JIDs alternativos e equivalência aprendida)", () => {
    const f = new FiltroExclusao();
    f.atualizar({ jids: [ANA.jid], nomes: [] });
    // chegou por LID, mas trouxe o número como alternativo
    expect(f.conversaExcluida([ANA.lid, ANA.jid])).toBe(true);
    // chega só o LID, mas a equivalência já foi aprendida antes
    expect(f.conversaExcluida([ANA.lid])).toBe(false);
    f.aprender(ANA.lid, ANA.jid);
    expect(f.conversaExcluida([ANA.lid])).toBe(true);
    // lista com o LID, chegada por número
    const g = new FiltroExclusao();
    g.atualizar({ jids: [BIA.lid], nomes: [] });
    g.aprender(BIA.lid, BIA.jid);
    expect(g.conversaExcluida([BIA.jid])).toBe(true);
  });

  it("grupo sem nome conhecido é 'nomeDesconhecido'; com nome, não", () => {
    const f = new FiltroExclusao();
    f.atualizar({ jids: [], nomes: [] });
    expect(f.nomeDesconhecido(GRUPO)).toBe(true);
    expect(f.nomeDesconhecido(ANA.jid)).toBe(false);
    f.registrarNome(GRUPO, "Qualquer");
    expect(f.nomeDesconhecido(GRUPO)).toBe(false);
  });

  it("pessoa excluída por número ou LID", () => {
    const f = new FiltroExclusao();
    f.atualizar({ jids: [ANA.jid, BIA.lid], nomes: [] });
    expect(f.pessoaExcluida({ jid: null, numero: ANA.numero, lid: null })).toBe(true);
    expect(f.pessoaExcluida({ jid: BIA.lid, numero: null, lid: BIA.lid })).toBe(true);
    expect(f.pessoaExcluida({ jid: "100000000000077@lid", numero: null, lid: "100000000000077@lid" })).toBe(false);
    expect(f.pessoaExcluida({ jid: null, numero: null, lid: null })).toBe(false);
  });

  it("atualizar substitui a lista inteira (quem saiu da exclusão volta a valer)", () => {
    const f = new FiltroExclusao();
    f.atualizar({ jids: [ANA.jid], nomes: [] });
    f.atualizar({ jids: [], nomes: [] });
    expect(f.conversaExcluida([ANA.jid])).toBe(false);
  });
});

describe("persistência da lista de exclusões", () => {
  let dir = "";
  beforeEach(() => {
    dir = mkdtempSync(join(tmpdir(), "excl-"));
  });
  afterEach(() => rmSync(dir, { recursive: true, force: true }));

  it("salva e recarrega; arquivo ausente ou corrompido devolve null", () => {
    const caminho = join(dir, "exclusoes.json");
    expect(carregarExclusoes(caminho)).toBeNull();
    salvarExclusoes(caminho, { jids: [ANA.jid], nomes: ["X"] });
    expect(carregarExclusoes(caminho)).toEqual({ jids: [ANA.jid], nomes: ["X"] });
    salvarExclusoes(caminho, { jids: [], nomes: [] });
    expect(JSON.parse(readFileSync(caminho, "utf8"))).toEqual({ jids: [], nomes: [] });
    writeFileSync(join(dir, "corrompido.json"), "{nao-e-json");
    expect(carregarExclusoes(join(dir, "corrompido.json"))).toBeNull();
    writeFileSync(join(dir, "forma-errada.json"), JSON.stringify({ jids: "x" }));
    expect(carregarExclusoes(join(dir, "forma-errada.json"))).toBeNull();
  });
});
