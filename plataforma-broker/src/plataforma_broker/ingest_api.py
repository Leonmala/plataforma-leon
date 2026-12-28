"""API de ingest (porta 8701): arquivador -> broker. Só `POST /ingest/wa` e `GET /ingest/exclusoes`.

Autenticação (middleware ASGI, antes do roteamento): sem token/inválido -> 401; token de agente -> 403;
token de ingest em qualquer outra rota ou método (inclusive as que dariam 404) -> 403.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from starlette.applications import Starlette
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from plataforma_broker.armazem import EventoInvalido
from plataforma_broker.auditoria import Auditoria
from plataforma_broker.httputil import extrair_bearer, nao_autenticado, proibido
from plataforma_broker.protocolos import ArmazemLike
from plataforma_broker.tokens import Tokens

logger = logging.getLogger(__name__)

MAX_EVENTOS = 500
MAX_CORPO = 4 * 1024 * 1024
ROTAS_DE_INGEST = frozenset({("POST", "/ingest/wa"), ("GET", "/ingest/exclusoes")})


class _AuthIngest:
    def __init__(self, app: ASGIApp, tokens: Tokens, auditoria: Auditoria) -> None:
        self.app = app
        self.tokens = tokens
        self.auditoria = auditoria

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1008})
            return
        token = extrair_bearer(scope)
        identidade = self.tokens.validar(token) if token else None
        if identidade is None:
            await nao_autenticado()(scope, receive, send)
            return
        agente, tipo = identidade
        if tipo != "ingest":
            self.auditoria.registrar(agente, "ingest.http", "negado", "token_de_agente")
            await proibido()(scope, receive, send)
            return
        if (scope["method"], scope["path"]) not in ROTAS_DE_INGEST:
            self.auditoria.registrar(agente, "ingest.http", "negado", "rota_proibida")
            await proibido()(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _erro(status: int, erro: str, indice: int | None = None) -> Response:
    return JSONResponse({"erro": erro, "indice": indice}, status_code=status)


async def _ler_corpo(request: Request) -> bytes | None:
    """Lê o corpo respeitando o limite; None se passar de 4 MB (antes e durante a leitura)."""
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


def criar_app_ingest(armazem: ArmazemLike, tokens: Tokens, auditoria: Auditoria) -> Starlette:
    escritor = asyncio.Lock()  # escritor único: um lote por vez no armazém

    async def post_wa(request: Request) -> Response:
        try:
            corpo = await _ler_corpo(request)
        except ClientDisconnect:
            return _erro(400, "conexao_encerrada")
        if corpo is None:
            return _erro(413, "corpo_grande_demais")
        try:
            dados: Any = json.loads(corpo)
        except (ValueError, RecursionError):  # JSONDecodeError e UnicodeDecodeError são ValueError
            return _erro(400, "json_invalido")
        if not isinstance(dados, dict) or not isinstance(dados.get("eventos"), list):
            return _erro(400, "corpo_invalido")
        eventos: list[Any] = dados["eventos"]
        if len(eventos) > MAX_EVENTOS:
            return _erro(413, "eventos_demais")
        for i, e in enumerate(eventos):
            if not isinstance(e, dict):
                return _erro(400, "evento_invalido", i)
        if not eventos:
            return JSONResponse({"aceitos": 0, "ignorados": 0})
        try:
            async with escritor:
                aceitos, ignorados = armazem.aplicar_eventos(eventos)
        except EventoInvalido as e:
            return _erro(400, str(e)[:200] or "evento_invalido", e.indice)
        except Exception as e:
            logger.error("falha ao gravar lote de ingest: %s", type(e).__name__)
            return _erro(500, "erro_interno")
        return JSONResponse({"aceitos": int(aceitos), "ignorados": int(ignorados)})

    async def get_exclusoes(request: Request) -> Response:
        return JSONResponse(armazem.exclusoes())

    app = Starlette(
        routes=[
            Route("/ingest/wa", post_wa, methods=["POST"]),
            Route("/ingest/exclusoes", get_exclusoes, methods=["GET"]),
        ]
    )
    app.add_middleware(_AuthIngest, tokens=tokens, auditoria=auditoria)
    return app
