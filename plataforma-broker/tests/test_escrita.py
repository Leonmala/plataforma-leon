"""Ferramentas MCP de escrita: nunca executam; criam pendente e devolvem só o pending_id."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from plataforma_broker.escrita import FerramentasEscrita, montar_snapshot
from plataforma_broker.mcp_server import ErroFerramenta
from plataforma_broker.pendentes import Pendentes
from plataforma_broker.politica import Politica
from tests.conftest import Infra
from tests.fakes import GRUPO, GRUPO_OUTRO, PRIV_MEMBRO, PRIV_SEGREDO, armazem_exemplo, canonico
from tests.fakes_envio import (
    CANARIO,
    DEST_MAIL,
    DEST_MAIL_2,
    DEST_MAIL_FORA,
    RelogioFake,
    politica_escrita,
)


class Ctx:
    def __init__(self, infra: Infra, politicas: dict[str, Politica] | None = None) -> None:
        self.infra = infra
        self.relogio = RelogioFake()
        self.pendentes = Pendentes(infra.dados / "pendentes.db", relogio=self.relogio)
        self.politicas = politicas if politicas is not None else {"a": politica_escrita("a")}
        self.ferr = FerramentasEscrita(
            self.pendentes,
            infra.auditoria,
            self.politicas,
            armazem_exemplo(),
            canonico=canonico,
            relogio=self.relogio,
        )

    def audit(self) -> list[dict[str, Any]]:
        return [
            json.loads(x)
            for f in sorted((self.infra.dados / "audit").glob("*.jsonl"))
            for x in f.read_text().splitlines()
        ]

    def codigo(self, fn: Any, *args: Any, **kw: Any) -> str:
        with pytest.raises(ErroFerramenta) as e:
            fn(*args, **kw)
        return str(e.value.codigo)


@pytest.fixture
def ctx(infra: Infra) -> Ctx:
    return Ctx(infra)


# --- wa_enviar ---------------------------------------------------------------------------------------------
def test_wa_enviar_devolve_exatamente_o_pending_id(ctx: Ctx) -> None:
    r = ctx.ferr.wa_enviar("a", GRUPO, "Olá, equipe")
    assert set(r) == {"pending_id"}
    assert uuid.UUID(r["pending_id"]).version == 4
    pend = ctx.pendentes.obter(r["pending_id"])
    assert pend is not None and pend.estado == "criada" and pend.agente == "a"


def test_wa_enviar_nunca_executa_so_cria_pendente(ctx: Ctx) -> None:
    ctx.ferr.wa_enviar("a", GRUPO, "Olá")
    assert [p.estado for p in ctx.pendentes.listar_do_agente("a")] == ["criada"]


def test_snapshot_canonico_e_hash(ctx: Ctx) -> None:
    pid = ctx.ferr.wa_enviar("a", "5511999990001@C.US", "Olá, ação")["pending_id"]
    pend = ctx.pendentes.obter(pid)
    assert pend is not None
    dados = json.loads(pend.snapshot)
    assert set(dados) == {"agente", "acao", "destinos", "conteudo", "criado_em"}
    assert dados["agente"] == "a" and dados["acao"] == "wa_enviar"
    assert dados["destinos"] == [PRIV_MEMBRO]  # canonicalizado
    assert dados["conteudo"] == {"texto": "Olá, ação"}
    assert dados["criado_em"] == datetime.fromtimestamp(ctx.relogio.agora, UTC).isoformat(timespec="seconds")
    esperado = json.dumps(dados, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert pend.snapshot == esperado  # chaves ordenadas, sem espaços
    assert pend.snapshot_hash == hashlib.sha256(pend.snapshot.encode("utf-8")).hexdigest()


def test_montar_snapshot_e_deterministico_e_ordenado() -> None:
    a = montar_snapshot("a", "wa_enviar", [GRUPO], {"texto": "x"}, "2026-12-28T00:00:00+00:00")
    b = montar_snapshot("a", "wa_enviar", [GRUPO], {"texto": "x"}, "2026-12-28T00:00:00+00:00")
    c = montar_snapshot("a", "wa_enviar", [GRUPO], {"texto": "y"}, "2026-12-28T00:00:00+00:00")
    assert a == b and a[1] != c[1]
    assert list(json.loads(a[0])) == sorted(json.loads(a[0]))


def test_wa_enviar_destino_fora_da_politica_nega_sem_pendente(ctx: Ctx) -> None:
    for fora in (PRIV_SEGREDO, GRUPO_OUTRO):
        assert ctx.codigo(ctx.ferr.wa_enviar, "a", fora, "oi") == "negado"
    assert ctx.pendentes.listar_do_agente("a") == []
    regs = ctx.audit()
    assert [r["decisao"] for r in regs] == ["negado", "negado"]
    assert {r["motivo"] for r in regs} == {"fora_da_politica"}
    assert all(r["ferramenta"] == "wa_enviar" for r in regs)


def test_wa_enviar_so_para_o_que_a_politica_deixa_ler(ctx: Ctx) -> None:
    # o privado do membro entra (grupos_com_privados_por_nome), o grupo também
    assert ctx.ferr.wa_enviar("a", PRIV_MEMBRO, "oi")["pending_id"]
    assert ctx.ferr.wa_enviar("a", GRUPO, "oi")["pending_id"]


def test_wa_enviar_sem_ferramenta_ou_sem_chave_de_escrita_nega(infra: Infra) -> None:
    sem_ferramenta = politica_escrita("a", ferramentas=("wa_conversas",))
    sem_chave = politica_escrita("b", escrita_whatsapp=False)
    c = Ctx(infra, {"a": sem_ferramenta, "b": sem_chave})
    assert c.codigo(c.ferr.wa_enviar, "a", GRUPO, "oi") == "negado"
    assert c.codigo(c.ferr.wa_enviar, "b", GRUPO, "oi") == "negado"
    assert c.codigo(c.ferr.wa_enviar, "sem-politica", GRUPO, "oi") == "negado"
    assert c.pendentes.listar_do_agente("a") == [] and c.pendentes.listar_do_agente("b") == []


@pytest.mark.parametrize("texto", ["", "   \n", "x" * 4001, "a\x00b", "a\x1bb", None, 7])
def test_wa_enviar_texto_invalido(ctx: Ctx, texto: Any) -> None:
    assert ctx.codigo(ctx.ferr.wa_enviar, "a", GRUPO, texto) == "parametro_invalido"
    assert ctx.pendentes.listar_do_agente("a") == []


def test_wa_enviar_texto_nos_limites_e_com_quebra_de_linha(ctx: Ctx) -> None:
    assert ctx.ferr.wa_enviar("a", GRUPO, "x" * 4000)["pending_id"]
    assert ctx.ferr.wa_enviar("a", GRUPO, "linha 1\nlinha 2\ttab")["pending_id"]


@pytest.mark.parametrize("conversa", ["", "lixo", "x@outro.dominio", None, 5, "a" * 300 + "@g.us"])
def test_wa_enviar_conversa_invalida(ctx: Ctx, conversa: Any) -> None:
    assert ctx.codigo(ctx.ferr.wa_enviar, "a", conversa, "oi") == "parametro_invalido"


def test_quarta_pendente_aberta_vira_limite(ctx: Ctx) -> None:
    for i in range(3):
        ctx.ferr.wa_enviar("a", GRUPO, f"m{i}")
    assert ctx.codigo(ctx.ferr.wa_enviar, "a", GRUPO, "m4") == "limite_pendentes"
    assert ctx.codigo(ctx.ferr.mail_enviar, "a", [DEST_MAIL], "s", "c") == "limite_pendentes"
    assert len(ctx.pendentes.listar_do_agente("a")) == 3
    ultimo = ctx.audit()[-1]
    assert ultimo["decisao"] == "negado" and ultimo["motivo"] == "limite_pendentes"


def test_limite_por_hora_na_ferramenta(infra: Infra) -> None:
    c = Ctx(infra)
    c.pendentes.limite_hora = 2
    for i in range(2):
        pid = c.ferr.wa_enviar("a", GRUPO, f"m{i}")["pending_id"]
        for de, para in (("criada", "apresentada"), ("apresentada", "aprovada")):
            c.pendentes.transitar(pid, de, para)
        c.pendentes.transitar(pid, "aprovada", "executando")
        c.pendentes.transitar(pid, "executando", "executada")
    assert c.codigo(c.ferr.wa_enviar, "a", GRUPO, "x") == "limite_hora"


def test_trava_ativa_recusa_toda_escrita_nova(ctx: Ctx) -> None:
    ctx.pendentes.definir_trava(True)
    assert ctx.codigo(ctx.ferr.wa_enviar, "a", GRUPO, "oi") == "trava_ativa"
    assert ctx.codigo(ctx.ferr.mail_enviar, "a", [DEST_MAIL], "s", "c") == "trava_ativa"
    assert ctx.pendentes.listar_do_agente("a") == []
    assert {r["motivo"] for r in ctx.audit()} == {"trava_ativa"}
    ctx.ferr.minhas_pendentes("a")  # leitura do próprio estado continua
    ctx.pendentes.definir_trava(False)
    assert ctx.ferr.wa_enviar("a", GRUPO, "oi")["pending_id"]


# --- mail_enviar -------------------------------------------------------------------------------------------
def test_mail_enviar_ok_canonicaliza_e_devolve_so_pending_id(ctx: Ctx) -> None:
    r = ctx.ferr.mail_enviar(
        "a",
        ["Fulano da Silva <Fulano@Exemplo.COM>", f" {DEST_MAIL_2.upper()} "],
        "Proposta",
        "Segue a proposta.\nAbraço",
        cc=[f"<{DEST_MAIL}>"],
    )
    assert set(r) == {"pending_id"}
    pend = ctx.pendentes.obter(r["pending_id"])
    assert pend is not None
    dados = json.loads(pend.snapshot)
    assert dados["acao"] == "mail_enviar"
    assert dados["conteudo"] == {
        "para": [DEST_MAIL, DEST_MAIL_2],
        "cc": [],  # fulano já está em "para": o duplicado em cc some
        "assunto": "Proposta",
        "corpo": "Segue a proposta.\nAbraço",
    }
    assert dados["destinos"] == [DEST_MAIL, DEST_MAIL_2]


def test_mail_enviar_cc_e_destinos_na_ordem(ctx: Ctx) -> None:
    pid = ctx.ferr.mail_enviar("a", [DEST_MAIL], "s", "c", cc=[DEST_MAIL_2])["pending_id"]
    pend = ctx.pendentes.obter(pid)
    assert pend is not None
    dados = json.loads(pend.snapshot)
    assert dados["conteudo"]["para"] == [DEST_MAIL] and dados["conteudo"]["cc"] == [DEST_MAIL_2]
    assert dados["destinos"] == [DEST_MAIL, DEST_MAIL_2]


@pytest.mark.parametrize(
    ("para", "cc"),
    [
        ([DEST_MAIL_FORA], None),
        ([DEST_MAIL, DEST_MAIL_FORA], None),
        ([DEST_MAIL], [DEST_MAIL_FORA]),  # domínio fora vale também no cc
        (["a@sub.exemplo.com"], None),  # domínio exato, subdomínio não vale
        (["a@exemplo.com.br"], None),
        (["a@meuexemplo.com"], None),
    ],
)
def test_mail_enviar_dominio_fora_da_politica_nega(ctx: Ctx, para: list[str], cc: list[str] | None) -> None:
    assert ctx.codigo(ctx.ferr.mail_enviar, "a", para, "s", "c", cc=cc) == "negado"
    assert ctx.pendentes.listar_do_agente("a") == []
    assert ctx.audit()[-1]["motivo"] == "fora_da_politica"


def test_mail_enviar_sem_dominios_na_politica_nega_tudo(infra: Infra) -> None:
    c = Ctx(infra, {"a": politica_escrita("a", gmail_dominios=())})
    assert c.codigo(c.ferr.mail_enviar, "a", [DEST_MAIL], "s", "c") == "negado"


def test_mail_enviar_sem_ferramenta_ou_chave_nega(infra: Infra) -> None:
    c = Ctx(
        infra,
        {
            "a": politica_escrita("a", ferramentas=("wa_enviar",)),
            "b": politica_escrita("b", escrita_email=False),
        },
    )
    assert c.codigo(c.ferr.mail_enviar, "a", [DEST_MAIL], "s", "c") == "negado"
    assert c.codigo(c.ferr.mail_enviar, "b", [DEST_MAIL], "s", "c") == "negado"


@pytest.mark.parametrize(
    ("para", "assunto", "corpo", "cc"),
    [
        ([], "s", "c", None),  # nenhum destinatário
        ([f"u{i}@exemplo.com" for i in range(11)], "s", "c", None),  # 11 no total
        ([f"u{i}@exemplo.com" for i in range(6)], "s", "c", [f"v{i}@exemplo.com" for i in range(5)]),
        (["sem-arroba"], "s", "c", None),
        (["a@exemplo"], "s", "c", None),
        (["a b@exemplo.com"], "s", "c", None),
        (["a@exemplo.com\r\nBcc: x@exemplo.com"], "s", "c", None),
        (["a@exemplo.com,b@exemplo.com"], "s", "c", None),
        (["<a@exemplo.com"], "s", "c", None),
        ([DEST_MAIL], "", "c", None),
        ([DEST_MAIL], "x" * 201, "c", None),
        ([DEST_MAIL], "linha1\nlinha2", "c", None),  # quebra no assunto = injeção de cabeçalho
        ([DEST_MAIL], "s\r\nBcc: v@exemplo.com", "c", None),
        ([DEST_MAIL], "s", "", None),
        ([DEST_MAIL], "s", "x" * 20001, None),
        ([DEST_MAIL], "s", "a\x00b", None),
        ([DEST_MAIL], 5, "c", None),
        ([DEST_MAIL], "s", None, None),
        (DEST_MAIL, "s", "c", None),  # tem de ser lista
        ([DEST_MAIL, 3], "s", "c", None),
    ],
)
def test_mail_enviar_parametros_invalidos(ctx: Ctx, para: Any, assunto: Any, corpo: Any, cc: Any) -> None:
    assert ctx.codigo(ctx.ferr.mail_enviar, "a", para, assunto, corpo, cc=cc) == "parametro_invalido"
    assert ctx.pendentes.listar_do_agente("a") == []


def test_mail_enviar_nos_limites(ctx: Ctx) -> None:
    dez = [f"u{i}@exemplo.com" for i in range(10)]
    assert ctx.ferr.mail_enviar("a", dez, "x" * 200, "y" * 20000)["pending_id"]
    assert ctx.ferr.mail_enviar("a", dez[:5], "s", "c", cc=dez[5:])["pending_id"]


# --- risco -------------------------------------------------------------------------------------------------
def test_risco_externo_novo_ate_o_primeiro_envio_executado(ctx: Ctx) -> None:
    p1 = ctx.pendentes.obter(ctx.ferr.wa_enviar("a", GRUPO, "oi")["pending_id"])
    assert p1 is not None and p1.risco == ("externo_novo",)
    for de, para in (("criada", "apresentada"), ("apresentada", "aprovada"), ("aprovada", "executando")):
        ctx.pendentes.transitar(p1.id, de, para)
    ctx.pendentes.transitar(p1.id, "executando", "executada")
    p2 = ctx.pendentes.obter(ctx.ferr.wa_enviar("a", GRUPO, "de novo")["pending_id"])
    p3 = ctx.pendentes.obter(ctx.ferr.wa_enviar("a", PRIV_MEMBRO, "outro destino")["pending_id"])
    assert p2 is not None and p2.risco == ()
    assert p3 is not None and p3.risco == ("externo_novo",)


@pytest.mark.parametrize(
    "trecho", ["veja https://exemplo.com/x", "HTTP://a.b", "acesse www.exemplo.com agora"]
)
def test_risco_link(ctx: Ctx, trecho: str) -> None:
    pend = ctx.pendentes.obter(ctx.ferr.wa_enviar("a", GRUPO, trecho)["pending_id"])
    assert pend is not None and set(pend.risco) == {"externo_novo", "link"}


def test_risco_link_no_assunto_ou_corpo_do_email(ctx: Ctx) -> None:
    a = ctx.pendentes.obter(ctx.ferr.mail_enviar("a", [DEST_MAIL], "veja http://x.y", "c")["pending_id"])
    b = ctx.pendentes.obter(ctx.ferr.mail_enviar("a", [DEST_MAIL], "s", "veja https://x.y")["pending_id"])
    c = ctx.pendentes.obter(ctx.ferr.mail_enviar("a", [DEST_MAIL], "s", "sem link")["pending_id"])
    assert a is not None and "link" in a.risco
    assert b is not None and "link" in b.risco
    assert c is not None and "link" not in c.risco


# --- minhas_pendentes --------------------------------------------------------------------------------------
def test_minhas_pendentes_so_as_do_agente_sem_conteudo(infra: Infra) -> None:
    c = Ctx(infra, {"a": politica_escrita("a"), "b": politica_escrita("b")})
    pa = c.ferr.wa_enviar("a", GRUPO, f"segredo {CANARIO}")["pending_id"]
    pb = c.ferr.wa_enviar("b", GRUPO, "do b")["pending_id"]
    r = c.ferr.minhas_pendentes("a")
    assert [x["pending_id"] for x in r["pendentes"]] == [pa]
    item = r["pendentes"][0]
    assert item["estado"] == "criada" and item["acao"] == "wa_enviar" and item["destinos"] == [GRUPO]
    assert CANARIO not in json.dumps(r) and pb not in json.dumps(r)
    assert not {"texto", "corpo", "conteudo", "snapshot"} & set(item)


def test_minhas_pendentes_mostra_estado_final_e_motivo(ctx: Ctx) -> None:
    pid = ctx.ferr.wa_enviar("a", GRUPO, "oi")["pending_id"]
    ctx.pendentes.transitar(pid, "criada", "cancelada", motivo="previa_grande_demais")
    item = ctx.ferr.minhas_pendentes("a")["pendentes"][0]
    assert item["estado"] == "cancelada" and item["motivo"] == "previa_grande_demais"


def test_minhas_pendentes_exige_a_ferramenta_na_politica(infra: Infra) -> None:
    c = Ctx(infra, {"a": politica_escrita("a", ferramentas=("wa_enviar",))})
    assert c.codigo(c.ferr.minhas_pendentes, "a") == "negado"
    assert c.codigo(c.ferr.minhas_pendentes, "outro") == "negado"


# --- auditoria sem conteúdo --------------------------------------------------------------------------------
def test_auditoria_registra_a_criacao_sem_conteudo(ctx: Ctx) -> None:
    ctx.ferr.wa_enviar("a", GRUPO, f"texto {CANARIO}")
    ctx.ferr.mail_enviar("a", [DEST_MAIL], f"assunto {CANARIO}", f"corpo {CANARIO}")
    ctx.codigo(ctx.ferr.wa_enviar, "a", PRIV_SEGREDO, f"negado {CANARIO}")
    regs = ctx.audit()
    assert [r["decisao"] for r in regs] == ["permitido", "permitido", "negado"]
    assert [r["ferramenta"] for r in regs] == ["wa_enviar", "mail_enviar", "wa_enviar"]
    assert regs[0]["motivo"] == "pendente_criada"
    bruto = "".join(f.read_text() for f in (ctx.infra.dados / "audit").glob("*.jsonl"))
    assert CANARIO not in bruto and DEST_MAIL not in bruto and GRUPO not in bruto
    assert ctx.infra.auditoria.verify().ok
