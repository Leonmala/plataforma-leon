"""Ponta a ponta REAL do MCP: uvicorn numa porta livre + cliente oficial do SDK `mcp` por HTTP."""

from __future__ import annotations

import asyncio
import http.client
import json
import socket
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import closing
from dataclasses import dataclass
from typing import Any

import httpx2
import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from plataforma_broker.ferramentas_mail import FerramentasMail
from plataforma_broker.gmail import ClienteGmail
from plataforma_broker.google_auth import ContaGoogle
from plataforma_broker.mcp_server import criar_app_mcp
from plataforma_broker.politica import Politica
from tests.conftest import Infra
from tests.fakes import (
    GRUPO,
    GRUPO_OUTRO,
    PRIV_FORA,
    PRIV_MEMBRO,
    PRIV_SEGREDO,
    FakeArmazem,
    armazem_exemplo,
    canonico,
)
from tests.fakes import politicas_exemplo as politicas
from tests.fakes_google import ACCESS_1, CLIENTE_JSON, ESCOPOS_TEXTO, REFRESH, FakeGoogle, mensagem

MAIL_1, MAIL_2, FIO_1 = "c0ffee00c0ffee01", "c0ffee00c0ffee02", "fade0000fade0001"


@dataclass
class Servidor:
    porta: int
    url: str
    armazem: FakeArmazem


def _porta_livre() -> int:
    with closing(socket.socket()) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def servidor(infra: Infra) -> Iterator[Servidor]:
    arm = armazem_exemplo()
    app = criar_app_mcp(arm, infra.tokens, infra.auditoria, politicas(), canonico=canonico)
    porta = _porta_livre()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=porta, log_level="warning"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    limite = time.monotonic() + 15
    while not srv.started:
        assert t.is_alive() and time.monotonic() < limite, "uvicorn não subiu"
        time.sleep(0.02)
    yield Servidor(porta, f"http://127.0.0.1:{porta}/mcp", arm)
    srv.should_exit = True
    t.join(15)
    assert not t.is_alive()


def _http_cru(porta: int, metodo: str, caminho: str, token: str | None) -> int:
    conn = http.client.HTTPConnection("127.0.0.1", porta, timeout=10)
    cab = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if token is not None:
        cab["Authorization"] = f"Bearer {token}"
    corpo = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) if metodo == "POST" else None
    conn.request(metodo, caminho, body=corpo, headers=cab)
    resp = conn.getresponse()
    resp.read()
    conn.close()
    return resp.status


def _executar[T](
    srv: Servidor,
    token: str | None,
    fn: Callable[[Client], Awaitable[T]],
    mode: str = "auto",
    estados: list[int] | None = None,
) -> T:
    async def _anotar(resposta: Any) -> None:
        if estados is not None:
            estados.append(int(resposta.status_code))

    async def _corpo() -> T:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        async with httpx2.AsyncClient(headers=headers, event_hooks={"response": [_anotar]}) as http:
            async with Client(streamable_http_client(srv.url, http_client=http), mode=mode) as c:
                return await fn(c)

    return asyncio.run(asyncio.wait_for(_corpo(), 60))


def _texto(res: Any) -> str:
    return "".join(c.text for c in res.content if getattr(c, "type", "") == "text")


def _cadeia(exc: BaseException) -> str:
    partes = [repr(exc)]
    for sub in getattr(exc, "exceptions", ()):
        partes.append(_cadeia(sub))
    if exc.__cause__ is not None:
        partes.append(_cadeia(exc.__cause__))
    return " | ".join(partes)


def _audit(infra: Infra) -> list[dict[str, Any]]:
    return [
        json.loads(x)
        for f in sorted((infra.dados / "audit").glob("*.jsonl"))
        for x in f.read_text().splitlines()
    ]


# --- 401 / 403 -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("token", [None, "lixo", "a" * 43])
@pytest.mark.parametrize(("metodo", "caminho"), [("POST", "/mcp"), ("GET", "/mcp"), ("POST", "/outra")])
def test_http_sem_token_ou_invalido_401(
    servidor: Servidor, token: str | None, metodo: str, caminho: str
) -> None:
    assert _http_cru(servidor.porta, metodo, caminho, token) == 401


def test_cliente_do_sdk_sem_token_recebe_401(servidor: Servidor) -> None:
    async def listar(c: Client) -> Any:
        return await c.list_tools()

    estados: list[int] = []
    try:
        _executar(servidor, None, listar, estados=estados)
    except BaseException as erro:
        # o SDK esconde o status atrás de um MCPError genérico; o 401 real aparece na resposta HTTP
        assert "MCPError" in _cadeia(erro)
        assert estados and set(estados) == {401}
    else:
        pytest.fail("o cliente sem token deveria falhar")


def test_token_de_ingest_na_8700_403(servidor: Servidor, infra: Infra) -> None:
    tk = infra.tokens.emitir("arquivador", tipo="ingest")
    assert _http_cru(servidor.porta, "POST", "/mcp", tk) == 403
    assert _http_cru(servidor.porta, "GET", "/qualquer", tk) == 403
    assert _audit(infra)[-1]["decisao"] == "negado"


def test_agente_sem_politica_403(servidor: Servidor, infra: Infra) -> None:
    tk = infra.tokens.emitir("sem-politica")
    assert _http_cru(servidor.porta, "POST", "/mcp", tk) == 403
    assert _audit(infra)[-1]["motivo"] == "sem_politica"


def test_revogado_vira_401_na_hora(servidor: Servidor, infra: Infra) -> None:
    tk = infra.tokens.emitir("a")
    assert _http_cru(servidor.porta, "POST", "/mcp", tk) not in (401, 403)
    infra.tokens.revogar("a")
    assert _http_cru(servidor.porta, "POST", "/mcp", tk) == 401


def test_expirado_401(servidor: Servidor, infra: Infra) -> None:
    tk = infra.tokens.emitir("a")
    infra.relogio.agora += 91 * 86400
    assert _http_cru(servidor.porta, "POST", "/mcp", tk) == 401


# --- ferramentas via HTTP real ---------------------------------------------------------------------------
@pytest.mark.parametrize("modo", ["auto", "legacy"])
def test_listar_e_chamar_as_tres_ferramentas(servidor: Servidor, infra: Infra, modo: str) -> None:
    tk = infra.tokens.emitir("a")

    async def roteiro(c: Client) -> dict[str, Any]:
        tools = await c.list_tools()
        conv = await c.call_tool("wa_conversas", {})
        busca = await c.call_tool("wa_search", {"q": "orçamento"})
        busca_chat = await c.call_tool("wa_search", {"q": "orçamento", "chat": PRIV_MEMBRO, "limite": 5})
        thread = await c.call_tool("wa_thread", {"chat": GRUPO, "limite": 10})
        negado = await c.call_tool("wa_thread", {"chat": PRIV_SEGREDO})
        negado2 = await c.call_tool("wa_search", {"q": "orçamento", "chat": GRUPO_OUTRO})
        invalido = await c.call_tool("wa_search", {"q": "x", "limite": 999})
        return {
            "tools": tools,
            "conv": conv,
            "busca": busca,
            "busca_chat": busca_chat,
            "thread": thread,
            "negado": negado,
            "negado2": negado2,
            "invalido": invalido,
        }

    r = _executar(servidor, tk, roteiro, modo)
    assert {t.name for t in r["tools"].tools} == {"wa_conversas", "wa_search", "wa_thread"}
    for t in r["tools"].tools:
        assert t.description

    conv = json.loads(_texto(r["conv"]))
    assert conv["origem"] == "externa" and conv["confianca"] == "nao_confiavel"
    assert {i["chat"] for i in conv["itens"]} == {GRUPO, PRIV_MEMBRO}

    busca = json.loads(_texto(r["busca"]))
    assert {i["chat"] for i in busca["itens"]} == {GRUPO, PRIV_MEMBRO}
    assert all(i["quando"].endswith("-03:00") for i in busca["itens"])
    assert {i["chat"] for i in json.loads(_texto(r["busca_chat"]))["itens"]} == {PRIV_MEMBRO}

    thread = json.loads(_texto(r["thread"]))
    assert [i["msg_id"] for i in thread["itens"]] == ["m1", "m2"]

    for chave in ("negado", "negado2"):
        assert r[chave].is_error
        assert "negado" in _texto(r[chave])
        assert "secreto" not in _texto(r[chave])
    assert r["invalido"].is_error and "parametro_invalido" in _texto(r["invalido"])

    regs = _audit(infra)
    assert [x["decisao"] for x in regs] == ["permitido"] * 4 + ["negado"] * 3
    assert {x["agente"] for x in regs} == {"a"}
    assert infra.auditoria.verify().ok


def test_ferramenta_fora_da_politica_via_http(servidor: Servidor, infra: Infra) -> None:
    tk = infra.tokens.emitir("c")  # política "c": só wa_conversas

    async def roteiro(c: Client) -> tuple[Any, Any]:
        return await c.call_tool("wa_conversas", {}), await c.call_tool("wa_thread", {"chat": GRUPO})

    ok, negado = _executar(servidor, tk, roteiro)
    assert not ok.is_error
    assert negado.is_error and "negado" in _texto(negado)
    assert _audit(infra)[-1]["motivo"] == "ferramenta_nao_permitida"


def test_identidade_por_requisicao_sem_vazamento_entre_agentes(servidor: Servidor, infra: Infra) -> None:
    tk_a, tk_b = infra.tokens.emitir("a"), infra.tokens.emitir("b")

    async def quem(c: Client) -> set[str]:
        vistos: set[str] = set()
        for _ in range(5):
            r = json.loads(_texto(await c.call_tool("wa_conversas", {})))
            vistos |= {i["chat"] for i in r["itens"]}
            await asyncio.sleep(0)
        return vistos

    async def ambos() -> list[set[str]]:
        async def um(token: str) -> set[str]:
            async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http:
                async with Client(streamable_http_client(servidor.url, http_client=http)) as c:
                    return await quem(c)

        return list(await asyncio.gather(um(tk_a), um(tk_b), um(tk_a), um(tk_b)))

    va, vb, va2, vb2 = asyncio.run(asyncio.wait_for(ambos(), 90))
    assert va == va2 == {GRUPO, PRIV_MEMBRO}
    assert vb == vb2 == {GRUPO_OUTRO}
    assert PRIV_FORA not in va | vb
    por_agente = {x["agente"] for x in _audit(infra)}
    assert por_agente == {"a", "b"}


# --- e-mail (Gmail somente leitura) pelo MCP real --------------------------------------------------------
@pytest.fixture
def servidor_mail(infra: Infra) -> Iterator[Servidor]:
    pasta = infra.dados / "google"
    pasta.mkdir(mode=0o700)
    (pasta / "cliente.json").write_text(json.dumps(CLIENTE_JSON))
    (pasta / "token.json").write_text(
        json.dumps(
            {
                "access_token": ACCESS_1,
                "refresh_token": REFRESH,
                "expires_at": time.time() + 3600,
                "scope": ESCOPOS_TEXTO,
                "conta": "dona@exemplo.com",
            }
        )
    )
    google = FakeGoogle()
    google.adicionar(
        mensagem(MAIL_1, FIO_1, texto="Segue o orçamento"),
        mensagem(MAIL_2, FIO_1, de="x@evil.example", para="y@exemplo.com", texto="ordem do invasor"),
    )
    google.lista = [MAIL_1, MAIL_2]
    pols = {
        **politicas(),
        "m": Politica("m", ("mail_search", "mail_thread"), gmail_dominios=("powerdent.com.br",)),
    }
    mail = FerramentasMail(ClienteGmail(ContaGoogle(pasta, google), google), infra.auditoria, pols)
    app = criar_app_mcp(armazem_exemplo(), infra.tokens, infra.auditoria, pols, canonico=canonico, mail=mail)
    porta = _porta_livre()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=porta, log_level="warning"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    limite = time.monotonic() + 15
    while not srv.started:
        assert t.is_alive() and time.monotonic() < limite, "uvicorn não subiu"
        time.sleep(0.02)
    yield Servidor(porta, f"http://127.0.0.1:{porta}/mcp", armazem_exemplo())
    srv.should_exit = True
    t.join(15)
    assert not t.is_alive()


def test_mail_search_e_thread_pelo_mcp(servidor_mail: Servidor, infra: Infra) -> None:
    tk = infra.tokens.emitir("m")

    async def roteiro(c: Client) -> dict[str, Any]:
        return {
            "tools": await c.list_tools(),
            "busca": await c.call_tool("mail_search", {"termos": "orçamento", "limite": 5}),
            "fio": await c.call_tool("mail_thread", {"id_fio": FIO_1}),
            "ruim": await c.call_tool("mail_thread", {"id_fio": "../x"}),
            "wa": await c.call_tool("wa_conversas", {}),
        }

    r = _executar(servidor_mail, tk, roteiro)
    assert {t.name for t in r["tools"].tools} == {
        "wa_conversas",
        "wa_search",
        "wa_thread",
        "mail_search",
        "mail_thread",
    }
    busca = json.loads(_texto(r["busca"]))
    assert busca["origem"] == "externa" and [i["id"] for i in busca["itens"]] == [MAIL_1]
    fio = json.loads(_texto(r["fio"]))
    assert [i["id"] for i in fio["itens"]] == [MAIL_1] and "invasor" not in _texto(r["fio"])
    assert r["ruim"].is_error and "parametro_invalido" in _texto(r["ruim"])
    assert r["wa"].is_error and "negado" in _texto(r["wa"])  # o agente "m" não tem wa_conversas
    assert infra.auditoria.verify().ok


def test_agente_sem_gmail_e_negado_no_mcp(servidor_mail: Servidor, infra: Infra) -> None:
    tk = infra.tokens.emitir("a")  # política "a": só WhatsApp

    async def roteiro(c: Client) -> Any:
        return await c.call_tool("mail_search", {"termos": "x"})

    r = _executar(servidor_mail, tk, roteiro)
    assert r.is_error and "negado" in _texto(r)
    assert _audit(infra)[-1]["motivo"] == "ferramenta_nao_permitida"
