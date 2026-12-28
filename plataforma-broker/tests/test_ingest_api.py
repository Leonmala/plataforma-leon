from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from plataforma_broker.armazem import EventoInvalido
from plataforma_broker.ingest_api import criar_app_ingest
from tests.asgi import chamar
from tests.conftest import Infra
from tests.fakes import FakeArmazem

EVENTO_CHAT = {"tipo": "chat", "chat_jid": "120363000000000001@g.us", "nome": "Power", "grupo": True}


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _lote(n: int = 1) -> bytes:
    return json.dumps({"eventos": [EVENTO_CHAT] * n}).encode()


@pytest.fixture
def armazem() -> FakeArmazem:
    return FakeArmazem()


@pytest.fixture
def app(infra: Infra, armazem: FakeArmazem) -> Any:
    return criar_app_ingest(armazem, infra.tokens, infra.auditoria)


@pytest.fixture
def tk_ingest(infra: Infra) -> str:
    return infra.tokens.emitir("arquivador", tipo="ingest")


def _post(app: Any, token: str | None, corpo: bytes = b"") -> Any:
    h = {"Content-Type": "application/json", **(_auth(token) if token else {})}
    return chamar(app, "POST", "/ingest/wa", headers=h, corpo=corpo or _lote())


# --- A2.1: token inválido / revogado / expirado -> 401 ------------------------------------------------
def test_sem_token_401(app: Any) -> None:
    status, headers, _ = asyncio.run(_post(app, None))
    assert status == 401
    assert headers["www-authenticate"].startswith("Bearer")


@pytest.mark.parametrize("ruim", ["lixo", "", "a" * 43, "Basic abc"])
def test_token_invalido_401(app: Any, ruim: str) -> None:
    status, _, _ = asyncio.run(
        chamar(app, "POST", "/ingest/wa", headers={"Authorization": ruim}, corpo=_lote())
    )
    assert status == 401
    status, _, _ = asyncio.run(_post(app, ruim))
    assert status == 401


def test_token_revogado_401_imediato(app: Any, infra: Infra, tk_ingest: str) -> None:
    assert asyncio.run(_post(app, tk_ingest))[0] == 200
    infra.tokens.revogar("arquivador")
    assert asyncio.run(_post(app, tk_ingest))[0] == 401


def test_token_expirado_401(app: Any, infra: Infra, tk_ingest: str) -> None:
    infra.relogio.agora += 91 * 86400
    assert asyncio.run(_post(app, tk_ingest))[0] == 401


def test_401_em_rota_inexistente_sem_token(app: Any) -> None:
    assert asyncio.run(chamar(app, "GET", "/qualquer"))[0] == 401


# --- 403 --------------------------------------------------------------------------------------------
def test_token_de_agente_no_ingest_403(app: Any, infra: Infra) -> None:
    tk = infra.tokens.emitir("mkt-powerdente")
    assert asyncio.run(_post(app, tk))[0] == 403
    assert asyncio.run(chamar(app, "GET", "/ingest/exclusoes", headers=_auth(tk)))[0] == 403
    assert asyncio.run(chamar(app, "GET", "/nada", headers=_auth(tk)))[0] == 403


@pytest.mark.parametrize(
    ("metodo", "caminho"),
    [
        ("GET", "/ingest/wa"),
        ("PUT", "/ingest/wa"),
        ("DELETE", "/ingest/wa"),
        ("POST", "/ingest/exclusoes"),
        ("HEAD", "/ingest/exclusoes"),
        ("OPTIONS", "/ingest/exclusoes"),
        ("POST", "/ingest/midia"),
        ("GET", "/ingest/wa/"),
        ("POST", "/ingest/wa/x"),
        ("GET", "/mcp"),
        ("POST", "/mcp"),
        ("GET", "/"),
        ("GET", "/docs"),
        ("GET", "/rota-que-nao-existe"),
        ("POST", "/interno/proxima"),
        ("GET", "/ingest/../mcp"),
    ],
)
def test_token_de_ingest_em_rota_proibida_403(app: Any, tk_ingest: str, metodo: str, caminho: str) -> None:
    status, _, corpo = asyncio.run(chamar(app, metodo, caminho, headers=_auth(tk_ingest), corpo=_lote()))
    assert status == 403
    assert b"eventos" not in corpo


def test_403_fica_auditado(app: Any, infra: Infra, tk_ingest: str) -> None:
    asyncio.run(chamar(app, "GET", "/mcp", headers=_auth(tk_ingest)))
    linhas = (infra.dados / "audit").glob("*.jsonl")
    regs = [json.loads(linha) for f in linhas for linha in f.read_text().splitlines()]
    assert regs and regs[-1]["decisao"] == "negado" and regs[-1]["agente"] == "arquivador"


# --- POST /ingest/wa ----------------------------------------------------------------------------------
def test_post_ok(app: Any, armazem: FakeArmazem, tk_ingest: str) -> None:
    status, headers, corpo = asyncio.run(_post(app, tk_ingest, _lote(3)))
    assert status == 200
    assert headers["content-type"].startswith("application/json")
    assert json.loads(corpo) == {"aceitos": 3, "ignorados": 0}
    assert len(armazem.eventos_recebidos) == 1 and len(armazem.eventos_recebidos[0]) == 3


def test_post_exatamente_500_eventos_ok(app: Any, tk_ingest: str) -> None:
    assert asyncio.run(_post(app, tk_ingest, _lote(500)))[0] == 200


def test_mais_de_500_eventos_413(app: Any, armazem: FakeArmazem, tk_ingest: str) -> None:
    status, _, _ = asyncio.run(_post(app, tk_ingest, _lote(501)))
    assert status == 413
    assert armazem.eventos_recebidos == []


def test_corpo_maior_que_4mb_413_por_content_length(app: Any, armazem: FakeArmazem, tk_ingest: str) -> None:
    grande = b'{"eventos": [], "x": "' + b"a" * (4 * 1024 * 1024) + b'"}'
    assert asyncio.run(_post(app, tk_ingest, grande))[0] == 413
    assert armazem.eventos_recebidos == []


def test_corpo_maior_que_4mb_413_em_pedacos_sem_content_length(
    app: Any, armazem: FakeArmazem, tk_ingest: str
) -> None:
    pedacos = [b"a" * (1024 * 1024)] * 5
    status, _, _ = asyncio.run(
        chamar(app, "POST", "/ingest/wa", headers=_auth(tk_ingest), corpo=pedacos, content_length=False)
    )
    assert status == 413
    assert armazem.eventos_recebidos == []


@pytest.mark.parametrize(
    "corpo",
    [
        b"nao e json",
        b"\xff\xfe",
        b"[]",
        b'"x"',
        b"{}",
        b'{"eventos": "x"}',
        b'{"eventos": [1]}',
        b'{"eventos": [[]]}',
    ],
)
def test_corpo_malformado_400(app: Any, armazem: FakeArmazem, tk_ingest: str, corpo: bytes) -> None:
    status, _, resp = asyncio.run(_post(app, tk_ingest, corpo))
    assert status == 400
    assert "erro" in json.loads(resp)
    assert armazem.eventos_recebidos == []


def test_evento_invalido_400_com_indice(app: Any, tk_ingest: str) -> None:
    corpo = json.dumps({"eventos": [EVENTO_CHAT, EVENTO_CHAT, {"tipo": "xpto"}]}).encode()
    status, _, resp = asyncio.run(_post(app, tk_ingest, corpo))
    dados = json.loads(resp)
    assert status == 400
    assert dados["indice"] == 2 and dados["erro"]


def test_indice_do_evento_nao_dict_aparece(app: Any, tk_ingest: str) -> None:
    corpo = json.dumps({"eventos": [EVENTO_CHAT, 7]}).encode()
    status, _, resp = asyncio.run(_post(app, tk_ingest, corpo))
    assert status == 400 and json.loads(resp)["indice"] == 1


def test_lote_vazio_ok(app: Any, tk_ingest: str) -> None:
    status, _, resp = asyncio.run(_post(app, tk_ingest, b'{"eventos": []}'))
    assert status == 200 and json.loads(resp) == {"aceitos": 0, "ignorados": 0}


def test_erro_interno_vira_500_sem_vazar(infra: Infra, tk_ingest: str) -> None:
    class Quebrado(FakeArmazem):
        def aplicar_eventos(self, eventos: Any) -> tuple[int, int]:
            raise RuntimeError("segredo-do-banco")

    app = criar_app_ingest(Quebrado(), infra.tokens, infra.auditoria)
    status, _, resp = asyncio.run(_post(app, tk_ingest))
    assert status == 500 and b"segredo-do-banco" not in resp


def test_evento_invalido_propagado_do_armazem(infra: Infra, tk_ingest: str) -> None:
    class Rejeita(FakeArmazem):
        def aplicar_eventos(self, eventos: Any) -> tuple[int, int]:
            raise EventoInvalido(0, "campo ts ausente")

    app = criar_app_ingest(Rejeita(), infra.tokens, infra.auditoria)
    status, _, resp = asyncio.run(_post(app, tk_ingest))
    assert status == 400 and json.loads(resp)["indice"] == 0


def test_escritor_unico_serializa_aplicar_eventos(infra: Infra, tk_ingest: str) -> None:
    class Observador(FakeArmazem):
        ativos = 0
        pico = 0

        def aplicar_eventos(self, eventos: Any) -> tuple[int, int]:
            Observador.ativos += 1
            Observador.pico = max(Observador.pico, Observador.ativos)
            try:
                return super().aplicar_eventos(eventos)
            finally:
                Observador.ativos -= 1

    arm = Observador()
    app = criar_app_ingest(arm, infra.tokens, infra.auditoria)

    async def rajada() -> list[int]:
        rs = await asyncio.gather(*[_post(app, tk_ingest, _lote(2)) for _ in range(30)])
        return [r[0] for r in rs]

    assert asyncio.run(rajada()) == [200] * 30
    assert Observador.pico == 1
    assert len(arm.eventos_recebidos) == 30


# --- GET /ingest/exclusoes ----------------------------------------------------------------------------
def test_exclusoes(app: Any, armazem: FakeArmazem, tk_ingest: str) -> None:
    armazem.exclusoes_lista.append("1@g.us")
    status, _, corpo = asyncio.run(chamar(app, "GET", "/ingest/exclusoes", headers=_auth(tk_ingest)))
    assert status == 200
    assert json.loads(corpo) == {"jids": ["1@g.us"], "nomes": ["Aprovações"]}
