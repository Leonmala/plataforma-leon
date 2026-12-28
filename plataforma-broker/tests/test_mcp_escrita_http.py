"""Ponta a ponta REAL do MCP com as ferramentas de escrita (uvicorn + cliente oficial do SDK `mcp`)."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator
from contextlib import closing
from dataclasses import dataclass
from typing import Any

import httpx2
import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from plataforma_broker.escrita import FerramentasEscrita
from plataforma_broker.mcp_server import criar_app_mcp
from plataforma_broker.pendentes import Pendentes
from tests.conftest import Infra
from tests.fakes import GRUPO, PRIV_SEGREDO, armazem_exemplo, canonico
from tests.fakes_envio import CANARIO, DEST_MAIL, DEST_MAIL_FORA, politica_escrita


@dataclass
class Servidor:
    url: str
    pendentes: Pendentes


def _porta_livre() -> int:
    with closing(socket.socket()) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def servidor(infra: Infra) -> Iterator[Servidor]:
    arm = armazem_exemplo()
    politicas = {
        "a": politica_escrita("a"),
        "so-leitura": politica_escrita("so-leitura", ferramentas=("wa_conversas",)),
    }
    pendentes = Pendentes(infra.dados / "pendentes.db")
    ferr = FerramentasEscrita(pendentes, infra.auditoria, politicas, arm, canonico=canonico)
    app = criar_app_mcp(arm, infra.tokens, infra.auditoria, politicas, canonico=canonico, escrita=ferr)
    porta = _porta_livre()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=porta, log_level="warning"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    limite = time.monotonic() + 15
    while not srv.started:
        assert t.is_alive() and time.monotonic() < limite, "uvicorn não subiu"
        time.sleep(0.02)
    yield Servidor(f"http://127.0.0.1:{porta}/mcp", pendentes)
    srv.should_exit = True
    t.join(15)
    assert not t.is_alive()


def _executar[T](srv: Servidor, token: str, fn: Callable[[Client], Awaitable[T]]) -> T:
    async def _corpo() -> T:
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http:
            async with Client(streamable_http_client(srv.url, http_client=http)) as c:
                return await fn(c)

    return asyncio.run(asyncio.wait_for(_corpo(), 60))


def _texto(res: Any) -> str:
    return "".join(c.text for c in res.content if getattr(c, "type", "") == "text")


def test_lista_as_ferramentas_de_escrita_com_descricao(servidor: Servidor, infra: Infra) -> None:
    async def roteiro(c: Client) -> Any:
        return await c.list_tools()

    tools = _executar(servidor, infra.tokens.emitir("a"), roteiro).tools
    assert {t.name for t in tools} == {
        "wa_conversas",
        "wa_search",
        "wa_thread",
        "wa_enviar",
        "mail_enviar",
        "minhas_pendentes",
    }
    assert all(t.description for t in tools)
    descricao = {t.name: t.description for t in tools}
    assert "aprova" in descricao["wa_enviar"].lower()  # deixa claro que só cria pendente


def test_wa_enviar_devolve_exatamente_o_pending_id(servidor: Servidor, infra: Infra) -> None:
    async def roteiro(c: Client) -> Any:
        return await c.call_tool("wa_enviar", {"conversa": GRUPO, "texto": f"Olá {CANARIO}"})

    res = _executar(servidor, infra.tokens.emitir("a"), roteiro)
    assert not res.is_error
    corpo = json.loads(_texto(res))
    assert list(corpo) == ["pending_id"]
    assert uuid.UUID(corpo["pending_id"]).version == 4
    assert _texto(res) == json.dumps({"pending_id": corpo["pending_id"]}, ensure_ascii=False)
    pend = servidor.pendentes.obter(corpo["pending_id"])
    assert pend is not None and pend.estado == "criada"


def test_fluxo_completo_via_http(servidor: Servidor, infra: Infra) -> None:
    async def roteiro(c: Client) -> dict[str, Any]:
        mail = await c.call_tool(
            "mail_enviar", {"para": [DEST_MAIL], "assunto": "Oi", "corpo": "Corpo", "cc": []}
        )
        mail_sem_cc = await c.call_tool(
            "mail_enviar", {"para": [DEST_MAIL], "assunto": "Oi 2", "corpo": "Corpo"}
        )
        fora = await c.call_tool("mail_enviar", {"para": [DEST_MAIL_FORA], "assunto": "x", "corpo": "y"})
        wa_fora = await c.call_tool("wa_enviar", {"conversa": PRIV_SEGREDO, "texto": "x"})
        invalido = await c.call_tool("wa_enviar", {"conversa": GRUPO, "texto": ""})
        mine = await c.call_tool("minhas_pendentes", {})
        return {"m": mail, "m2": mail_sem_cc, "f": fora, "w": wa_fora, "i": invalido, "p": mine}

    r = _executar(servidor, infra.tokens.emitir("a"), roteiro)
    assert not r["m"].is_error and set(json.loads(_texto(r["m"]))) == {"pending_id"}
    assert not r["m2"].is_error
    assert r["f"].is_error and "negado" in _texto(r["f"])
    assert r["w"].is_error and "negado" in _texto(r["w"])
    assert r["i"].is_error and "parametro_invalido" in _texto(r["i"])
    pendentes = json.loads(_texto(r["p"]))["pendentes"]
    assert len(pendentes) == 2 and {p["estado"] for p in pendentes} == {"criada"}


def test_limite_e_trava_chegam_como_erro_de_ferramenta(servidor: Servidor, infra: Infra) -> None:
    async def quatro(c: Client) -> list[Any]:
        return [await c.call_tool("wa_enviar", {"conversa": GRUPO, "texto": f"m{i}"}) for i in range(4)]

    tk = infra.tokens.emitir("a")
    r = _executar(servidor, tk, quatro)
    assert [x.is_error for x in r] == [False, False, False, True]
    assert "limite_pendentes" in _texto(r[3])

    servidor.pendentes.definir_trava(True)

    async def uma(c: Client) -> Any:
        return await c.call_tool("wa_enviar", {"conversa": GRUPO, "texto": "x"})

    res = _executar(servidor, tk, uma)
    assert res.is_error and "trava_ativa" in _texto(res)


def test_agente_sem_a_ferramenta_na_politica_e_negado(servidor: Servidor, infra: Infra) -> None:
    async def roteiro(c: Client) -> Any:
        return await c.call_tool("wa_enviar", {"conversa": GRUPO, "texto": "x"})

    res = _executar(servidor, infra.tokens.emitir("so-leitura"), roteiro)
    assert res.is_error and "negado" in _texto(res)
    assert servidor.pendentes.listar_do_agente("so-leitura") == []
