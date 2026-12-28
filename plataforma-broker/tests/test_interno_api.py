"""API interna (/interno/*): verificador -> broker. Autenticação, transições, revalidação e execução única."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from plataforma_broker.escrita import FerramentasEscrita
from plataforma_broker.executores import ErroExecucao
from plataforma_broker.interno_api import criar_app_interno
from plataforma_broker.pendentes import Pendentes
from plataforma_broker.politica import Politica
from tests.asgi import chamar
from tests.conftest import Infra
from tests.fakes import GRUPO, GRUPO_OUTRO, PRIV_MEMBRO, armazem_exemplo, canonico
from tests.fakes_envio import (
    CANARIO,
    DEST_MAIL,
    DEST_MAIL_2,
    TOKEN_INTERNO,
    FakeExecutor,
    RelogioFake,
    politica_escrita,
)

AUTH = {"Authorization": f"Bearer {TOKEN_INTERNO}"}


class Mundo:
    def __init__(self, infra: Infra) -> None:
        self.infra = infra
        self.relogio = RelogioFake()
        self.pendentes = Pendentes(infra.dados / "pendentes.db", relogio=self.relogio)
        self.politicas: dict[str, Politica] = {"a": politica_escrita("a")}
        self.armazem = armazem_exemplo()
        self.wa = FakeExecutor(resumo="whatsapp msg_id=3EB0FAKE")
        self.mail = FakeExecutor(resumo="gmail id=gm-1")
        self.executores: dict[str, Any] = {"wa_enviar": self.wa, "mail_enviar": self.mail}
        self.ferr = FerramentasEscrita(
            self.pendentes,
            infra.auditoria,
            self.politicas,
            self.armazem,
            canonico=canonico,
            relogio=self.relogio,
        )
        self.app = criar_app_interno(
            self.pendentes,
            infra.auditoria,
            self.politicas,
            self.armazem,
            self.executores,
            TOKEN_INTERNO,
        )

    async def req(
        self, metodo: str, caminho: str, corpo: Any = None, headers: dict[str, str] | None = None
    ) -> tuple[int, Any]:
        cab = AUTH if headers is None else headers
        caminho, _, query = caminho.partition("?")
        bruto = b"" if corpo is None else json.dumps(corpo).encode()
        status, _, dados = await chamar(self.app, metodo, caminho, headers=cab, corpo=bruto, query=query)
        return status, (json.loads(dados) if dados else None)

    async def apresentar(self, pid: str) -> str:
        pend = self.pendentes.obter(pid)
        assert pend is not None
        st, _ = await self.req(
            "POST", "/interno/apresentada", {"pending_id": pid, "snapshot_hash": pend.snapshot_hash}
        )
        assert st == 200
        return pend.snapshot_hash

    async def aprovar(self, pid: str, h: str | None = None) -> tuple[int, Any]:
        pend = self.pendentes.obter(pid)
        assert pend is not None
        return await self.req(
            "POST", "/interno/aprovar", {"pending_id": pid, "snapshot_hash": h or pend.snapshot_hash}
        )

    def nova_wa(self, texto: str = "Olá, equipe", destino: str = GRUPO) -> str:
        return str(self.ferr.wa_enviar("a", destino, texto)["pending_id"])

    def nova_mail(self, assunto: str = "Proposta", corpo: str = "Segue") -> str:
        resposta = self.ferr.mail_enviar("a", [DEST_MAIL], assunto, corpo, cc=[DEST_MAIL_2])
        return str(resposta["pending_id"])

    def estado(self, pid: str) -> str:
        pend = self.pendentes.obter(pid)
        assert pend is not None
        return pend.estado

    def audit(self) -> list[dict[str, Any]]:
        return [
            json.loads(x)
            for f in sorted((self.infra.dados / "audit").glob("*.jsonl"))
            for x in f.read_text().splitlines()
        ]


@pytest.fixture
def m(infra: Infra) -> Mundo:
    return Mundo(infra)


def rodar(coro: Any) -> Any:
    return asyncio.run(coro)


# --- autenticação ------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("metodo", "caminho"),
    [
        ("GET", "/interno/proxima"),
        ("POST", "/interno/apresentada"),
        ("POST", "/interno/aprovar"),
        ("POST", "/interno/cancelar"),
        ("GET", "/qualquer"),
    ],
)
@pytest.mark.parametrize("auth", [None, "Bearer lixo", "Bearer " + "z" * 43, "Basic abc", TOKEN_INTERNO])
def test_sem_token_ou_token_errado_401(m: Mundo, metodo: str, caminho: str, auth: str | None) -> None:
    cab = {} if auth is None else {"Authorization": auth}
    status, _ = rodar(m.req(metodo, caminho, headers=cab))
    assert status == 401


def test_token_de_agente_nao_serve_no_interno(m: Mundo) -> None:
    tk = m.infra.tokens.emitir("a")
    status, _ = rodar(m.req("GET", "/interno/proxima", headers={"Authorization": f"Bearer {tk}"}))
    assert status == 401
    tk_ing = m.infra.tokens.emitir("arquivador", tipo="ingest")
    status, _ = rodar(m.req("GET", "/interno/proxima", headers={"Authorization": f"Bearer {tk_ing}"}))
    assert status == 401


def test_token_certo_em_rota_inexistente_ou_metodo_errado_403(m: Mundo) -> None:
    assert rodar(m.req("GET", "/interno/aprovar"))[0] == 403
    assert rodar(m.req("POST", "/interno/proxima"))[0] == 403
    assert rodar(m.req("GET", "/outra"))[0] == 403
    assert rodar(m.req("DELETE", "/interno/proxima"))[0] == 403


def test_token_interno_vazio_ou_curto_nao_constroi(infra: Infra) -> None:
    m = Mundo(infra)
    for ruim in ("", "curto"):
        with pytest.raises(ValueError):
            criar_app_interno(m.pendentes, infra.auditoria, m.politicas, m.armazem, {}, ruim)


# --- proxima -----------------------------------------------------------------------------------------------
def test_proxima_vazia_204(m: Mundo) -> None:
    assert rodar(m.req("GET", "/interno/proxima")) == (204, None)


def test_proxima_devolve_previa_de_whatsapp(m: Mundo) -> None:
    pid = m.nova_wa("Olá, equipe")
    status, corpo = rodar(m.req("GET", "/interno/proxima"))
    assert status == 200
    assert set(corpo) == {"pending_id", "snapshot_hash", "previa"}
    assert corpo["pending_id"] == pid
    pend = m.pendentes.obter(pid)
    assert pend is not None and corpo["snapshot_hash"] == pend.snapshot_hash
    assert corpo["previa"] == {
        "acao": "wa_enviar",
        "destinos": [GRUPO],
        "risco": ["externo_novo"],
        "texto": "Olá, equipe",
    }
    assert m.estado(pid) == "criada"  # só `apresentada` muda o estado


def test_proxima_devolve_previa_de_email_com_assunto_no_texto(m: Mundo) -> None:
    m.nova_mail("Proposta", "Segue o corpo")
    _, corpo = rodar(m.req("GET", "/interno/proxima"))
    assert corpo["previa"]["acao"] == "mail_enviar"
    assert corpo["previa"]["destinos"] == [DEST_MAIL, DEST_MAIL_2]
    assert "Proposta" in corpo["previa"]["texto"] and "Segue o corpo" in corpo["previa"]["texto"]


def test_proxima_mais_antiga_primeiro_e_pula_as_apresentadas(m: Mundo) -> None:
    p1 = m.nova_wa("um")
    m.relogio.agora += 1
    p2 = m.nova_wa("dois")
    assert rodar(m.req("GET", "/interno/proxima"))[1]["pending_id"] == p1
    rodar(m.apresentar(p1))
    assert rodar(m.req("GET", "/interno/proxima"))[1]["pending_id"] == p2
    status, corpo = rodar(m.req("GET", "/interno/proxima?reapresentar=1"))
    assert status == 200 and corpo["pending_id"] == p1


def test_proxima_com_trava_204(m: Mundo) -> None:
    m.nova_wa()
    m.pendentes.definir_trava(True)
    assert rodar(m.req("GET", "/interno/proxima")) == (204, None)


def test_proxima_nao_devolve_expiradas(m: Mundo) -> None:
    m.nova_wa()
    m.relogio.agora += 86400 + 5
    assert rodar(m.req("GET", "/interno/proxima")) == (204, None)


# --- apresentada -------------------------------------------------------------------------------------------
def test_apresentada_criada_para_apresentada(m: Mundo) -> None:
    pid = m.nova_wa()
    h = rodar(m.apresentar(pid))
    assert m.estado(pid) == "apresentada" and h


def test_apresentada_com_hash_diferente_409(m: Mundo) -> None:
    pid = m.nova_wa()
    status, corpo = rodar(
        m.req("POST", "/interno/apresentada", {"pending_id": pid, "snapshot_hash": "0" * 64})
    )
    assert status == 409 and corpo["erro"] == "hash_diferente"
    assert m.estado(pid) == "criada"


def test_apresentada_inexistente_404(m: Mundo) -> None:
    corpo = {"pending_id": str(uuid.uuid4()), "snapshot_hash": "0" * 64}
    assert rodar(m.req("POST", "/interno/apresentada", corpo))[0] == 404


def test_reapresentar_e_permitido_e_atualiza_horario(m: Mundo) -> None:
    pid = m.nova_wa()
    rodar(m.apresentar(pid))
    m.relogio.agora += 200
    rodar(m.apresentar(pid))
    pend = m.pendentes.obter(pid)
    assert pend is not None and pend.apresentada_em == m.relogio.agora and pend.estado == "apresentada"


@pytest.mark.parametrize("estado", ["aprovada", "executada", "cancelada", "falhou"])
def test_apresentada_em_estado_incompativel_409(m: Mundo, estado: str) -> None:
    pid = m.nova_wa()
    rodar(m.apresentar(pid))
    if estado == "cancelada":
        m.pendentes.transitar(pid, "apresentada", "cancelada")
    else:
        m.pendentes.transitar(pid, "apresentada", "aprovada")
        if estado != "aprovada":
            m.pendentes.transitar(pid, "aprovada", "executando")
            m.pendentes.transitar(pid, "executando", "executada" if estado == "executada" else "falhou")
    pend = m.pendentes.obter(pid)
    assert pend is not None
    corpo = {"pending_id": pid, "snapshot_hash": pend.snapshot_hash}
    status, resp = rodar(m.req("POST", "/interno/apresentada", corpo))
    assert status == 409 and resp["erro"] == "transicao_proibida"
    assert m.estado(pid) == estado


# --- aprovar -----------------------------------------------------------------------------------------------
def test_aprovar_executa_uma_vez_e_devolve_estado_e_resumo(m: Mundo) -> None:
    pid = m.nova_wa("Olá, equipe")
    rodar(m.apresentar(pid))
    status, corpo = rodar(m.aprovar(pid))
    assert status == 200 and corpo == {"estado": "executada", "resumo": "whatsapp msg_id=3EB0FAKE"}
    assert m.estado(pid) == "executada"
    (chamada,) = m.wa.chamadas
    assert chamada[0] == pid
    assert chamada[1]["destinos"] == [GRUPO] and chamada[1]["conteudo"] == {"texto": "Olá, equipe"}
    assert m.mail.chamadas == []
    pend = m.pendentes.obter(pid)
    assert pend is not None and pend.resumo == "whatsapp msg_id=3EB0FAKE"


def test_aprovar_email_usa_o_executor_de_email(m: Mundo) -> None:
    pid = m.nova_mail()
    rodar(m.apresentar(pid))
    status, corpo = rodar(m.aprovar(pid))
    assert status == 200 and corpo["estado"] == "executada"
    assert len(m.mail.chamadas) == 1 and m.wa.chamadas == []


def test_aprovar_duas_vezes_executa_uma_so(m: Mundo) -> None:
    pid = m.nova_wa()
    rodar(m.apresentar(pid))
    assert rodar(m.aprovar(pid))[0] == 200
    status, corpo = rodar(m.aprovar(pid))
    assert status == 409 and corpo["erro"] == "transicao_proibida"
    assert len(m.wa.chamadas) == 1


def test_aprovar_em_paralelo_executa_uma_so(m: Mundo) -> None:
    pid = m.nova_wa()
    rodar(m.apresentar(pid))

    async def duas() -> list[tuple[int, Any]]:
        return list(await asyncio.gather(m.aprovar(pid), m.aprovar(pid), m.aprovar(pid)))

    resultados = rodar(duas())
    assert sorted(s for s, _ in resultados) == [200, 409, 409]
    assert len(m.wa.chamadas) == 1


def test_aprovar_sem_apresentar_409_e_nada_executa(m: Mundo) -> None:
    pid = m.nova_wa()
    status, _ = rodar(m.aprovar(pid))
    assert status == 409 and m.estado(pid) == "criada" and m.wa.chamadas == []


def test_aprovar_hash_adulterado_409_nada_executa_e_pendente_intacta(m: Mundo) -> None:
    pid = m.nova_wa()
    rodar(m.apresentar(pid))
    status, corpo = rodar(m.aprovar(pid, "f" * 64))
    assert status == 409 and corpo["erro"] == "hash_diferente"
    assert m.estado(pid) == "apresentada" and m.wa.chamadas == []
    assert rodar(m.aprovar(pid))[0] == 200  # com o hash certo ainda aprova


def test_aprovar_snapshot_alterado_no_banco_409(m: Mundo, infra: Infra) -> None:
    pid = m.nova_wa("texto original")
    h = rodar(m.apresentar(pid))
    pend = m.pendentes.obter(pid)
    assert pend is not None
    adulterado = pend.snapshot.replace("texto original", "texto trocado")
    with closing(sqlite3.connect(infra.dados / "pendentes.db")) as con, con:
        con.execute("UPDATE pendentes SET snapshot = ? WHERE id = ?", (adulterado, pid))
    status, corpo = rodar(m.aprovar(pid, h))
    assert status == 409 and corpo["erro"] == "hash_diferente"
    assert m.wa.chamadas == [] and m.estado(pid) == "apresentada"


def test_aprovar_inexistente_404(m: Mundo) -> None:
    corpo = {"pending_id": str(uuid.uuid4()), "snapshot_hash": "0" * 64}
    assert rodar(m.req("POST", "/interno/aprovar", corpo))[0] == 404


def test_politica_mudou_destino_nao_e_mais_legivel_falha_sem_executar(m: Mundo) -> None:
    pid = m.nova_wa()
    rodar(m.apresentar(pid))
    m.politicas["a"] = politica_escrita("a", grupos_com_privados_por_nome=(), conversas=(GRUPO_OUTRO,))
    status, corpo = rodar(m.aprovar(pid))
    assert status == 200 and corpo == {"estado": "falhou", "resumo": "politica_mudou"}
    assert m.estado(pid) == "falhou" and m.wa.chamadas == []


@pytest.mark.parametrize(
    "mudanca",
    [
        {"ferramentas": ("wa_conversas", "minhas_pendentes")},  # perdeu wa_enviar
        {"escrita_whatsapp": False},
    ],
)
def test_politica_mudou_perdeu_a_escrita_whatsapp(m: Mundo, mudanca: dict[str, Any]) -> None:
    pid = m.nova_wa()
    rodar(m.apresentar(pid))
    m.politicas["a"] = politica_escrita("a", **mudanca)
    assert rodar(m.aprovar(pid))[1] == {"estado": "falhou", "resumo": "politica_mudou"}
    assert m.wa.chamadas == []


def test_politica_mudou_agente_removido(m: Mundo) -> None:
    pid = m.nova_wa()
    rodar(m.apresentar(pid))
    del m.politicas["a"]
    assert rodar(m.aprovar(pid))[1] == {"estado": "falhou", "resumo": "politica_mudou"}
    assert m.wa.chamadas == []


@pytest.mark.parametrize(
    "mudanca",
    [{"gmail_dominios": ()}, {"gmail_dominios": ("outro.com",)}, {"escrita_email": False}],
)
def test_politica_mudou_email(m: Mundo, mudanca: dict[str, Any]) -> None:
    pid = m.nova_mail()
    rodar(m.apresentar(pid))
    m.politicas["a"] = politica_escrita("a", **mudanca)
    assert rodar(m.aprovar(pid))[1] == {"estado": "falhou", "resumo": "politica_mudou"}
    assert m.mail.chamadas == []


def test_politica_mudou_um_dos_destinos_basta_para_falhar(m: Mundo) -> None:
    pid = m.nova_mail()  # DEST_MAIL em para e DEST_MAIL_2 em cc, ambos @exemplo.com
    rodar(m.apresentar(pid))
    m.politicas["a"] = politica_escrita("a", gmail_dominios=("outro.com", "exemplo.com.br"))
    assert rodar(m.aprovar(pid))[1]["estado"] == "falhou"
    assert m.mail.chamadas == []


def test_politica_inalterada_continua_aprovando(m: Mundo) -> None:
    pid = m.nova_wa(destino=PRIV_MEMBRO)
    rodar(m.apresentar(pid))
    assert rodar(m.aprovar(pid))[1]["estado"] == "executada"


def test_trava_ativa_antes_da_aprovacao_falha_sem_executar(m: Mundo) -> None:
    pid = m.nova_wa()
    rodar(m.apresentar(pid))
    m.pendentes.definir_trava(True)
    status, corpo = rodar(m.aprovar(pid))
    assert status == 200 and corpo == {"estado": "falhou", "resumo": "trava_ativa"}
    assert m.estado(pid) == "falhou" and m.wa.chamadas == []


def test_executor_que_falha_marca_falhou_com_o_codigo(m: Mundo) -> None:
    m.wa.erro = ErroExecucao("mensageiro_http_500")
    pid = m.nova_wa()
    rodar(m.apresentar(pid))
    status, corpo = rodar(m.aprovar(pid))
    assert status == 200 and corpo == {"estado": "falhou", "resumo": "mensageiro_http_500"}
    assert m.estado(pid) == "falhou"
    assert rodar(m.aprovar(pid))[0] == 409  # não repete sozinho
    assert len(m.wa.chamadas) == 1


def test_executor_com_excecao_inesperada_nao_vaza_a_mensagem(m: Mundo) -> None:
    m.wa.erro = RuntimeError(f"explodiu com {CANARIO}")
    pid = m.nova_wa()
    rodar(m.apresentar(pid))
    status, corpo = rodar(m.aprovar(pid))
    assert status == 200 and corpo == {"estado": "falhou", "resumo": "erro_inesperado"}


def test_sem_executor_para_a_acao_falha(m: Mundo) -> None:
    del m.executores["mail_enviar"]
    pid = m.nova_mail()
    rodar(m.apresentar(pid))
    assert rodar(m.aprovar(pid))[1] == {"estado": "falhou", "resumo": "executor_indisponivel"}


def test_aprovar_apresentada_expirada_409(m: Mundo) -> None:
    pid = m.nova_wa()
    rodar(m.apresentar(pid))
    m.relogio.agora += 86400 + 5
    status, _ = rodar(m.aprovar(pid))
    assert status == 409 and m.wa.chamadas == [] and m.estado(pid) == "expirada"


def test_executada_marca_o_destino_como_usado(m: Mundo) -> None:
    pid = m.nova_wa()
    rodar(m.apresentar(pid))
    rodar(m.aprovar(pid))
    nova = m.nova_wa("de novo")
    pend = m.pendentes.obter(nova)
    assert pend is not None and "externo_novo" not in pend.risco


# --- cancelar ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("apresentar", [False, True])
def test_cancelar_criada_ou_apresentada(m: Mundo, apresentar: bool) -> None:
    pid = m.nova_wa()
    if apresentar:
        rodar(m.apresentar(pid))
    status, corpo = rodar(
        m.req("POST", "/interno/cancelar", {"pending_id": pid, "motivo": "previa_grande_demais"})
    )
    assert status == 200 and corpo == {"estado": "cancelada"}
    pend = m.pendentes.obter(pid)
    assert pend is not None and pend.motivo == "previa_grande_demais" and m.wa.chamadas == []


@pytest.mark.parametrize("estado", ["executada", "falhou", "cancelada", "expirada", "aprovada"])
def test_cancelar_em_estado_final_ou_aprovada_409(m: Mundo, estado: str) -> None:
    pid = m.nova_wa()
    rodar(m.apresentar(pid))
    if estado == "cancelada":
        m.pendentes.transitar(pid, "apresentada", "cancelada")
    elif estado == "expirada":
        m.pendentes.transitar(pid, "apresentada", "expirada")
    else:
        m.pendentes.transitar(pid, "apresentada", "aprovada")
        if estado != "aprovada":
            m.pendentes.transitar(pid, "aprovada", "executando")
            m.pendentes.transitar(pid, "executando", estado)
    status, corpo = rodar(m.req("POST", "/interno/cancelar", {"pending_id": pid, "motivo": "x"}))
    assert status == 409 and corpo["erro"] == "transicao_proibida" and m.estado(pid) == estado


def test_cancelar_inexistente_404(m: Mundo) -> None:
    assert (
        rodar(m.req("POST", "/interno/cancelar", {"pending_id": str(uuid.uuid4()), "motivo": "x"}))[0] == 404
    )


# --- corpo inválido ----------------------------------------------------------------------------------------
_UUID = str(uuid.uuid4())


@pytest.mark.parametrize("rota", ["apresentada", "aprovar"])
@pytest.mark.parametrize(
    "corpo",
    [
        None,
        [],
        {},
        {"pending_id": _UUID},
        {"snapshot_hash": "a" * 64},
        {"pending_id": 5, "snapshot_hash": "a" * 64},
        {"pending_id": "nao-e-uuid", "snapshot_hash": "a" * 64},
        {"pending_id": _UUID, "snapshot_hash": 7},
        {"pending_id": _UUID, "snapshot_hash": "g" * 64},
        {"pending_id": _UUID, "snapshot_hash": "a" * 10},
    ],
)
def test_corpo_invalido_400_com_hash(m: Mundo, rota: str, corpo: Any) -> None:
    assert rodar(m.req("POST", f"/interno/{rota}", corpo))[0] == 400


@pytest.mark.parametrize(
    "corpo",
    [
        None,
        [],
        {},
        {"pending_id": _UUID},
        {"motivo": "x"},
        {"pending_id": 5, "motivo": "x"},
        {"pending_id": "nao-e-uuid", "motivo": "x"},
        {"pending_id": _UUID, "motivo": 3},
        {"pending_id": _UUID, "motivo": "tem espaço\n"},
        {"pending_id": _UUID, "motivo": "m" * 100},
        {"pending_id": _UUID, "motivo": ""},
    ],
)
def test_corpo_invalido_400_cancelar(m: Mundo, corpo: Any) -> None:
    assert rodar(m.req("POST", "/interno/cancelar", corpo))[0] == 400


def test_json_quebrado_400(m: Mundo) -> None:
    status, _, _ = rodar(chamar(m.app, "POST", "/interno/aprovar", headers=AUTH, corpo=b"{nao e json"))
    assert status == 400


def test_corpo_gigante_413(m: Mundo) -> None:
    status, _, _ = rodar(chamar(m.app, "POST", "/interno/aprovar", headers=AUTH, corpo=b"x" * (200 * 1024)))
    assert status == 413


# --- auditoria e logs sem conteúdo -------------------------------------------------------------------------
def test_tudo_auditado_sem_conteudo_e_cadeia_integra(m: Mundo, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    p1 = m.nova_wa(f"texto {CANARIO}")
    p2 = m.nova_mail(f"assunto {CANARIO}", f"corpo {CANARIO}")
    p3 = m.nova_wa(f"cancelar {CANARIO}")
    rodar(m.req("GET", "/interno/proxima"))
    rodar(m.apresentar(p1))
    rodar(m.aprovar(p1))
    rodar(m.apresentar(p2))
    rodar(m.aprovar(p2, "a" * 64))  # hash errado
    rodar(m.req("POST", "/interno/cancelar", {"pending_id": p3, "motivo": "leon_recusou"}))
    rodar(m.req("GET", "/interno/proxima", headers={}))  # 401
    ferramentas = [r["ferramenta"] for r in m.audit()]
    assert {"interno.apresentada", "interno.aprovar", "interno.cancelar"} <= set(ferramentas)
    motivos = {r["motivo"] for r in m.audit() if r["ferramenta"].startswith("interno.")}
    assert {"hash_diferente", "executada", "executando", "leon_recusou"} <= motivos
    bruto = "".join(f.read_text() for f in (m.infra.dados / "audit").glob("*.jsonl"))
    assert CANARIO not in bruto and DEST_MAIL not in bruto
    assert CANARIO not in caplog.text and DEST_MAIL not in caplog.text
    assert m.infra.auditoria.verify().ok


def test_resposta_de_erro_nao_traz_conteudo(m: Mundo) -> None:
    m.wa.erro = RuntimeError(f"x {CANARIO}")
    pid = m.nova_wa(f"y {CANARIO}")
    rodar(m.apresentar(pid))
    _, corpo = rodar(m.aprovar(pid))
    assert CANARIO not in json.dumps(corpo)


def test_pasta_do_banco_nao_vira_caminho_no_repositorio(tmp_path: Path) -> None:
    # sanidade: o banco fica onde o chamador mandou (DADOS_DIR/pendentes.db), nunca em caminho fixo
    p = Pendentes(tmp_path / "x" / "pendentes.db")
    assert (tmp_path / "x" / "pendentes.db").exists() and p.limite_pendentes == 3
