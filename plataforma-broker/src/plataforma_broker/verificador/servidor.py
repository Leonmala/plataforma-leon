"""Servidor HTTP do verificador (porta 8800): `POST /eventos` e `POST /heartbeat` (token do mensageiro).

Também roda o laço periódico (`ciclo`) que busca e apresenta a próxima pendente. O token é comparado em
tempo constante; o corpo dos eventos nunca vai para log.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
from collections.abc import AsyncIterator
from typing import Any, Protocol

import uvicorn
from starlette.applications import Starlette
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from plataforma_broker.httputil import extrair_bearer, nao_autenticado
from plataforma_broker.verificador.config import Config

logger = logging.getLogger(__name__)

MAX_CORPO = 256 * 1024


class NucleoLike(Protocol):
    def tratar_evento(self, evento: dict[str, Any]) -> str: ...

    def heartbeat(self) -> None: ...

    def ciclo(self) -> str: ...


class _AuthMensageiro:
    """Middleware ASGI: sem Bearer válido (comparação em tempo constante) -> 401, antes do roteamento."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self._token = token.encode("utf-8")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1008})
            return
        apresentado = extrair_bearer(scope)
        if apresentado is None or not hmac.compare_digest(apresentado.encode("utf-8"), self._token):
            logger.warning("requisição sem token válido rejeitada")
            await nao_autenticado()(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _erro(status: int, erro: str) -> Response:
    return JSONResponse({"erro": erro}, status_code=status)


async def _ler_corpo(request: Request) -> bytes | None:
    declarado = request.headers.get("content-length")
    if declarado is not None and declarado.isdigit() and int(declarado) > MAX_CORPO:
        return None
    partes: list[bytes] = []
    total = 0
    async for pedaco in request.stream():
        total += len(pedaco)
        if total > MAX_CORPO:
            return None
        partes.append(pedaco)
    return b"".join(partes)


async def laco(nucleo: NucleoLike, intervalo: float, parar: asyncio.Event) -> None:
    """Chama `nucleo.ciclo` a cada `intervalo` s até `parar`; falha de um ciclo não derruba o laço."""
    while not parar.is_set():
        try:
            await asyncio.to_thread(nucleo.ciclo)
        except Exception as e:
            logger.error("falha no ciclo do verificador: %s", type(e).__name__)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(parar.wait(), intervalo)


def criar_app(
    nucleo: NucleoLike, token_eventos: str, intervalo: float = 3.0, *, com_laco: bool = True
) -> Starlette:
    async def post_eventos(request: Request) -> Response:
        try:
            corpo = await _ler_corpo(request)
        except ClientDisconnect:
            return _erro(400, "conexao_encerrada")
        if corpo is None:
            return _erro(413, "corpo_grande_demais")
        try:
            dados: Any = json.loads(corpo)
        except (ValueError, RecursionError):
            return _erro(400, "json_invalido")
        if not isinstance(dados, dict):
            return _erro(400, "corpo_invalido")
        try:
            resultado = await asyncio.to_thread(nucleo.tratar_evento, dados)
        except Exception as e:
            logger.error("falha ao tratar evento: %s", type(e).__name__)
            return _erro(500, "erro_interno")
        return JSONResponse({"resultado": resultado})

    async def post_heartbeat(request: Request) -> Response:
        await asyncio.to_thread(nucleo.heartbeat)
        return JSONResponse({"ok": True})

    @contextlib.asynccontextmanager
    async def vida(_: Starlette) -> AsyncIterator[None]:
        parar = asyncio.Event()
        tarefa = asyncio.create_task(laco(nucleo, intervalo, parar)) if com_laco else None
        try:
            yield
        finally:
            parar.set()
            if tarefa is not None:
                await tarefa

    app = Starlette(
        routes=[
            Route("/eventos", post_eventos, methods=["POST"]),
            Route("/heartbeat", post_heartbeat, methods=["POST"]),
        ],
        lifespan=vida,
    )
    app.add_middleware(_AuthMensageiro, token=token_eventos)
    return app


def servir(cfg: Config, app: Starlette) -> int:
    """Sobe o uvicorn (bloqueante). 0 = encerrou a pedido; 1 = não subiu."""
    config = uvicorn.Config(
        app, host=cfg.host, port=cfg.porta, access_log=False, server_header=False, timeout_graceful_shutdown=5
    )
    try:
        uvicorn.Server(config).run()
    except SystemExit as e:
        return e.code if isinstance(e.code, int) and e.code != 0 else 1
    return 0
