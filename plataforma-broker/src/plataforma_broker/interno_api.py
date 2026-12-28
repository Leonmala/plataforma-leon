"""API interna (`/interno/*`, porta 8702, só na rede de aprovação): verificador -> broker.

Autenticação: Bearer com o token PRÓPRIO do verificador (lido de arquivo na partida), comparado em tempo
constante. Token de agente/ingest, ausente ou errado -> 401; token certo em rota/método fora da lista -> 403.

  GET  /interno/proxima[?reapresentar=1]
       a próxima pendente `criada` (204 se não há ou se a trava está ligada)
  POST /interno/apresentada {pending_id, snapshot_hash}
       criada -> apresentada (reapresentar: apresentada -> apresentada)
  POST /interno/aprovar {pending_id, snapshot_hash}
       apresentada -> aprovada -> executando -> executada | falhou
  POST /interno/cancelar {pending_id, motivo}
       criada | apresentada -> cancelada

Aprovar revalida tudo antes de executar (hash do snapshot, política vigente para cada destino, trava) e
só então chama o Executor. Transição proibida ou hash diferente -> 409 e nada executa. Nada de conteúdo
em log nem em auditoria: só ids, estados, códigos e o hash do snapshot.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
from collections.abc import Mapping
from typing import Any

from starlette.applications import Starlette
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from plataforma_broker.auditoria import Auditoria
from plataforma_broker.escrita import previa_de, revalidar
from plataforma_broker.executores import ErroExecucao, Executor
from plataforma_broker.httputil import extrair_bearer, nao_autenticado, proibido
from plataforma_broker.pendentes import (
    NaoEncontrada,
    Pendente,
    Pendentes,
    TransicaoProibida,
    hash_do_snapshot,
)
from plataforma_broker.politica import Politica
from plataforma_broker.protocolos import ArmazemLike

logger = logging.getLogger(__name__)

MAX_CORPO = 64 * 1024
TOKEN_TAMANHO_MINIMO = 20
ROTAS = frozenset(
    {
        ("GET", "/interno/proxima"),
        ("POST", "/interno/apresentada"),
        ("POST", "/interno/aprovar"),
        ("POST", "/interno/cancelar"),
    }
)
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_HASH = re.compile(r"^[0-9a-f]{64}$")
_MOTIVO = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_CODIGO = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
AGENTE_VERIFICADOR = "verificador"


def _digest(valor: str) -> bytes:
    return hashlib.sha256(valor.encode("utf-8")).digest()


class _AuthInterno:
    def __init__(self, app: ASGIApp, token: str, auditoria: Auditoria) -> None:
        self.app = app
        self._digest_token = _digest(token)
        self.auditoria = auditoria

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1008})
            return
        apresentado = extrair_bearer(scope)
        # compara os SHA-256 em tempo constante (o tamanho do token não vaza)
        if apresentado is None or not hmac.compare_digest(_digest(apresentado), self._digest_token):
            self.auditoria.registrar(AGENTE_VERIFICADOR, "interno.http", "negado", "token_invalido")
            await nao_autenticado()(scope, receive, send)
            return
        if (scope["method"], scope["path"]) not in ROTAS:
            self.auditoria.registrar(AGENTE_VERIFICADOR, "interno.http", "negado", "rota_proibida")
            await proibido()(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _resposta(status: int, corpo: Mapping[str, Any]) -> Response:
    return JSONResponse(dict(corpo), status_code=status)


def _erro(status: int, erro: str, **extra: Any) -> Response:
    return _resposta(status, {"erro": erro, **extra})


async def _ler_json(request: Request) -> dict[str, Any] | Response:
    """Corpo JSON (objeto) de até 64 KB, ou a resposta de erro pronta."""
    declarado = request.headers.get("content-length")
    if declarado is not None and declarado.isdigit() and int(declarado) > MAX_CORPO:
        return _erro(413, "corpo_grande_demais")
    partes: list[bytes] = []
    total = 0
    try:
        async for pedaco in request.stream():
            total += len(pedaco)
            if total > MAX_CORPO:
                return _erro(413, "corpo_grande_demais")
            partes.append(pedaco)
    except ClientDisconnect:
        return _erro(400, "conexao_encerrada")
    try:
        dados: Any = json.loads(b"".join(partes))
    except (ValueError, RecursionError):
        return _erro(400, "json_invalido")
    if not isinstance(dados, dict):
        return _erro(400, "corpo_invalido")
    return dados


def _pending_id(dados: Mapping[str, Any]) -> str | None:
    valor = dados.get("pending_id")
    return valor if isinstance(valor, str) and _UUID.fullmatch(valor) else None


def _hash_enviado(dados: Mapping[str, Any]) -> str | None:
    valor = dados.get("snapshot_hash")
    return valor if isinstance(valor, str) and _HASH.fullmatch(valor) else None


def _hash_confere(pend: Pendente, enviado: str) -> bool:
    """O hash enviado bate com o guardado E o snapshot guardado ainda produz esse hash (banco adulterado)."""
    recalculado = hash_do_snapshot(pend.snapshot)
    return hmac.compare_digest(enviado, pend.snapshot_hash) and hmac.compare_digest(
        recalculado, pend.snapshot_hash
    )


def criar_app_interno(
    pendentes: Pendentes,
    auditoria: Auditoria,
    politicas: Mapping[str, Politica],
    armazem: ArmazemLike,
    executores: Mapping[str, Executor],
    token: str,
) -> Starlette:
    """`politicas` e `executores` são lidos a cada requisição (a política vigente é a de agora)."""
    if not isinstance(token, str) or len(token) < TOKEN_TAMANHO_MINIMO:
        raise ValueError(f"token do verificador deve ter ao menos {TOKEN_TAMANHO_MINIMO} caracteres")

    def auditar(pend: Pendente, operacao: str, decisao: str, motivo: str) -> None:
        auditoria.registrar(
            pend.agente,
            f"interno.{operacao}",
            decisao,
            motivo,
            [pend.id],
            {"pending_id": pend.id, "snapshot_hash": pend.snapshot_hash},
        )

    def sem_pendente(operacao: str) -> Response:
        auditoria.registrar(AGENTE_VERIFICADOR, f"interno.{operacao}", "negado", "nao_encontrada")
        return _erro(404, "nao_encontrada")

    def proibida(pend: Pendente, operacao: str) -> Response:
        atual = pendentes.obter(pend.id)
        auditar(pend, operacao, "negado", "transicao_proibida")
        return _erro(409, "transicao_proibida", estado=atual.estado if atual else pend.estado)

    async def carregar(request: Request, operacao: str) -> Pendente | Response:
        """Valida o corpo {pending_id, snapshot_hash} e o hash; devolve a pendente ou a resposta de erro."""
        dados = await _ler_json(request)
        if isinstance(dados, Response):
            return dados
        pid, enviado = _pending_id(dados), _hash_enviado(dados)
        if pid is None or enviado is None:
            return _erro(400, "corpo_invalido")
        pendentes.expirar()
        pend = pendentes.obter(pid)
        if pend is None:
            return sem_pendente(operacao)
        if not _hash_confere(pend, enviado):
            auditar(pend, operacao, "negado", "hash_diferente")
            return _erro(409, "hash_diferente")
        return pend

    async def proxima(request: Request) -> Response:
        pend = pendentes.proxima(incluir_apresentadas=request.query_params.get("reapresentar") == "1")
        if pend is None:
            return Response(status_code=204)
        return _resposta(
            200, {"pending_id": pend.id, "snapshot_hash": pend.snapshot_hash, "previa": previa_de(pend)}
        )

    async def apresentada(request: Request) -> Response:
        achado = await carregar(request, "apresentada")
        if isinstance(achado, Response):
            return achado
        pend = achado
        try:
            pendentes.transitar(pend.id, pend.estado, "apresentada")
        except TransicaoProibida:
            return proibida(pend, "apresentada")
        except NaoEncontrada:
            return sem_pendente("apresentada")
        auditar(pend, "apresentada", "permitido", "apresentada")
        return _resposta(200, {"estado": "apresentada"})

    async def cancelar(request: Request) -> Response:
        dados = await _ler_json(request)
        if isinstance(dados, Response):
            return dados
        pid, motivo = _pending_id(dados), dados.get("motivo")
        if pid is None or not isinstance(motivo, str) or not _MOTIVO.fullmatch(motivo):
            return _erro(400, "corpo_invalido")
        pendentes.expirar()
        pend = pendentes.obter(pid)
        if pend is None:
            return sem_pendente("cancelar")
        try:
            pendentes.transitar(pend.id, pend.estado, "cancelada", motivo=motivo)
        except TransicaoProibida:
            return proibida(pend, "cancelar")
        except NaoEncontrada:
            return sem_pendente("cancelar")
        auditar(pend, "cancelar", "permitido", motivo)
        return _resposta(200, {"estado": "cancelada"})

    def falhar(pend: Pendente, de: str, codigo: str) -> Response:
        seguro = codigo if _CODIGO.fullmatch(codigo) else "erro_execucao"
        pendentes.transitar(pend.id, de, "falhou", resumo=seguro)
        auditar(pend, "aprovar", "negado", seguro)
        logger.info("pendente %s falhou: %s", pend.id, seguro)
        return _resposta(200, {"estado": "falhou", "resumo": seguro})

    async def aprovar(request: Request) -> Response:
        achado = await carregar(request, "aprovar")
        if isinstance(achado, Response):
            return achado
        pend = achado
        try:  # só quem vence este UPDATE segue: duas aprovações nunca executam duas vezes
            pendentes.transitar(pend.id, "apresentada", "aprovada")
        except TransicaoProibida:
            return proibida(pend, "aprovar")
        except NaoEncontrada:
            return sem_pendente("aprovar")
        if pendentes.trava_ativa():
            return falhar(pend, "aprovada", "trava_ativa")
        negado = revalidar(pend.dados(), politicas, armazem)
        if negado is not None:
            return falhar(pend, "aprovada", negado)
        executor = executores.get(pend.acao)
        if executor is None:
            return falhar(pend, "aprovada", "executor_indisponivel")
        try:
            auditar(pend, "aprovar", "permitido", "executando")
            pendentes.transitar(pend.id, "aprovada", "executando")
        except Exception as e:
            logger.error("falha ao registrar a execução: %s", type(e).__name__)
            pendentes.transitar(pend.id, "aprovada", "falhou", resumo="erro_interno")
            return _erro(500, "erro_interno")
        try:
            resumo = await asyncio.to_thread(executor.executar, pend.dados(), pend.id)
        except ErroExecucao as e:
            return falhar(pend, "executando", e.codigo)
        except Exception as e:  # o texto da exceção pode conter conteúdo: só o tipo vai para o log
            logger.error("executor %s falhou: %s", pend.acao, type(e).__name__)
            return falhar(pend, "executando", "erro_inesperado")
        resumo = str(resumo)[:200]
        pendentes.transitar(pend.id, "executando", "executada", resumo=resumo)
        auditar(pend, "aprovar", "permitido", "executada")
        logger.info("pendente %s executada", pend.id)
        return _resposta(200, {"estado": "executada", "resumo": resumo})

    rotas: list[Route] = [
        Route("/interno/proxima", proxima, methods=["GET"]),
        Route("/interno/apresentada", apresentada, methods=["POST"]),
        Route("/interno/aprovar", aprovar, methods=["POST"]),
        Route("/interno/cancelar", cancelar, methods=["POST"]),
    ]
    app = Starlette(routes=rotas)
    app.add_middleware(_AuthInterno, token=token, auditoria=auditoria)
    return app


__all__ = ["ROTAS", "criar_app_interno"]
