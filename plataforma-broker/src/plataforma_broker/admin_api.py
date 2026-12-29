"""API de administração do broker (`POST /admin/aplicar`, porta 8703): gestor da casa -> broker.

Listener separado, na rede `net-casa` (nunca na net-mcp), com Bearer PRÓPRIO lido de arquivo na partida e
comparado em tempo constante. Só sobe se `ADMIN_TOKEN_FILE` existir. Uma única rota:

  POST /admin/aplicar {"politicas": {"<agente>": "<texto do yaml>", ...}}

O corpo é o conjunto COMPLETO de políticas (agente ausente deixa de ter política = é negado). O broker valida
TODAS com o carregador dele (`carregar_politica`); se qualquer uma for inválida responde 400 com códigos
enumerados (nunca o YAML nem a mensagem do erro) e nada muda. Se todas valem: grava em `<dados>/politicas`
(cada arquivo por rename atômico, com reversão se algo falhar), recarrega as políticas em memória sem
reiniciar
(as ferramentas consultam a instância viva) e emite um token SÓ para quem ainda não tem token ativo:

  200 {"aplicadas": ["a", "b"], "tokens_novos": {"b": "<token>"}}

O token aparece uma única vez nesta resposta; depois só rotação manual no host (`token revogar` + nova
aplicação).
Nada de conteúdo em log nem em auditoria: só nomes, hashes de política e códigos.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from plataforma_broker.auditoria import Auditoria
from plataforma_broker.httputil import extrair_bearer, nao_autenticado, proibido
from plataforma_broker.interno_api import TOKEN_TAMANHO_MINIMO
from plataforma_broker.politica import (
    Politica,
    PoliticaInvalida,
    PoliticasVigentes,
    carregar_politica,
    carregar_politicas,
)
from plataforma_broker.tokens import Tokens, nome_de_agente_valido

logger = logging.getLogger(__name__)

MAX_CORPO = 1024 * 1024
MAX_YAML = 64 * 1024
MAX_POLITICAS = 200
AGENTE_ADMIN = "admin"
ROTAS = frozenset({("POST", "/admin/aplicar")})
_SUFIXO = ".yaml"


class PoliticasRecusadas(Exception):
    """Alguma política é inválida: `invalidas` = [{"agente": nome|None, "codigo": ...}], sem texto do YAML."""

    def __init__(self, invalidas: list[dict[str, Any]]) -> None:
        super().__init__("politicas_invalidas")
        self.invalidas = invalidas


class ErroGravacao(Exception):
    """Falha ao gravar/recarregar/emitir depois de validar (500). `codigo` é enumerado."""

    def __init__(self, codigo: str) -> None:
        super().__init__(codigo)
        self.codigo = codigo


@dataclass(frozen=True)
class Resultado:
    aplicadas: list[str]
    tokens_novos: dict[str, str]


def _digest(valor: str) -> bytes:
    return hashlib.sha256(valor.encode("utf-8")).digest()


class AplicadorDePoliticas:
    """Valida, grava e recarrega o conjunto de políticas (sem HTTP: testável direto)."""

    def __init__(
        self, dados: Path, vigentes: PoliticasVigentes, tokens: Tokens, auditoria: Auditoria
    ) -> None:
        self._dados = Path(dados)
        self._destino = self._dados / "politicas"
        self._vigentes = vigentes
        self._tokens = tokens
        self._auditoria = auditoria
        self._trava = threading.Lock()

    # --- validação ----------------------------------------------------------------------------------------
    def _validar(self, politicas: dict[str, Any]) -> dict[str, bytes]:
        """Nome -> bytes do YAML, se TODAS valem; senão levanta `PoliticasRecusadas`."""
        if len(politicas) > MAX_POLITICAS:
            raise PoliticasRecusadas([{"agente": None, "codigo": "politicas_demais"}])
        invalidas: list[dict[str, Any]] = []
        novos: dict[str, bytes] = {}
        with tempfile.TemporaryDirectory(dir=self._dados, prefix=".politicas-validacao-") as tmp:
            for nome, texto in politicas.items():
                if not nome_de_agente_valido(nome):
                    invalidas.append({"agente": None, "codigo": "nome_invalido"})
                    continue
                codigo = self._codigo_do_yaml(Path(tmp), nome, texto, novos)
                if codigo is not None:
                    invalidas.append({"agente": nome, "codigo": codigo})
        if invalidas:
            raise PoliticasRecusadas(invalidas)
        return novos

    @staticmethod
    def _codigo_do_yaml(pasta: Path, nome: str, texto: Any, aceitos: dict[str, bytes]) -> str | None:
        if not isinstance(texto, str):
            return "yaml_nao_texto"
        try:
            bruto = texto.encode("utf-8")
        except UnicodeEncodeError:
            return "yaml_invalido"
        if len(bruto) > MAX_YAML:
            return "yaml_grande_demais"
        arquivo = pasta / f"{nome}{_SUFIXO}"
        arquivo.write_bytes(bruto)
        try:
            carregar_politica(arquivo)
        except PoliticaInvalida as e:
            return e.codigo
        aceitos[nome] = bruto
        return None

    # --- gravação -----------------------------------------------------------------------------------------
    @staticmethod
    def _escrever_atomico(caminho: Path, bruto: bytes) -> None:
        temporario = caminho.with_name(f".{caminho.name}.{secrets.token_hex(4)}.tmp")  # fora do glob *.yaml
        fd = os.open(temporario, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
        try:
            try:
                os.write(fd, bruto)
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(temporario, caminho)
        except BaseException:
            temporario.unlink(missing_ok=True)
            raise

    def _reverter(self, antigos: dict[str, bytes], tocados: list[str]) -> None:
        for nome_arquivo in tocados:
            caminho = self._destino / nome_arquivo
            try:
                if nome_arquivo in antigos:
                    self._escrever_atomico(caminho, antigos[nome_arquivo])
                else:
                    caminho.unlink(missing_ok=True)
            except OSError as e:
                logger.error("não consegui reverter %s: %s", nome_arquivo, type(e).__name__)

    def _gravar(self, novos: dict[str, bytes]) -> dict[str, Politica]:
        """Substitui o conjunto em disco e devolve o que o carregador lê de volta (a verdade da partida)."""
        self._destino.mkdir(parents=True, exist_ok=True)
        antigos = {p.name: p.read_bytes() for p in self._destino.glob(f"*{_SUFIXO}") if p.is_file()}
        tocados: list[str] = []
        try:
            for nome, bruto in novos.items():
                nome_arquivo = f"{nome}{_SUFIXO}"
                if antigos.get(nome_arquivo) == bruto:
                    continue  # igual ao que já está: não reescreve
                tocados.append(nome_arquivo)
                self._escrever_atomico(self._destino / nome_arquivo, bruto)
            for nome_arquivo in antigos:
                if nome_arquivo[: -len(_SUFIXO)] not in novos:
                    tocados.append(nome_arquivo)
                    (self._destino / nome_arquivo).unlink()
            fd = os.open(self._destino, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            carregadas = carregar_politicas(self._destino)
            if set(carregadas) != set(novos):
                raise ErroGravacao("conjunto_divergente")
        except Exception as e:
            logger.error("falha ao gravar as políticas: %s", type(e).__name__)
            self._reverter(antigos, tocados)
            raise ErroGravacao("erro_gravacao") from None
        return carregadas

    # --- tokens -------------------------------------------------------------------------------------------
    def _emitir_tokens(self, nomes: list[str]) -> dict[str, str]:
        emitidos: dict[str, str] = {}
        try:
            for nome in nomes:
                if not self._tokens.tem_token_ativo(nome):
                    emitidos[nome] = self._tokens.emitir(nome)
        except Exception as e:
            logger.error("falha ao emitir token: %s", type(e).__name__)
            for token in emitidos.values():  # o chamador não recebe nenhum: não deixa token órfão ativo
                self._tokens.revogar_valor(token)
            raise ErroGravacao("erro_tokens") from None
        return emitidos

    # --- operação -----------------------------------------------------------------------------------------
    def aplicar(self, politicas: dict[str, Any]) -> Resultado:
        with self._trava:
            try:
                novos = self._validar(politicas)
            except PoliticasRecusadas as e:
                self._auditoria.registrar(
                    AGENTE_ADMIN,
                    "admin.aplicar",
                    "negado",
                    "politicas_invalidas",
                    [x["agente"] for x in e.invalidas if x["agente"]],
                    {"invalidas": e.invalidas},
                )
                raise
            try:
                carregadas = self._gravar(novos)
            except ErroGravacao as e:
                self._auditoria.registrar(AGENTE_ADMIN, "admin.aplicar", "negado", e.codigo)
                raise
            self._vigentes.substituir(carregadas)  # a partir daqui as ferramentas já enxergam o novo conjunto
            nomes = sorted(carregadas)
            try:
                emitidos = self._emitir_tokens(nomes)
            except ErroGravacao as e:
                self._auditoria.registrar(AGENTE_ADMIN, "admin.aplicar", "negado", e.codigo)
                raise
            for nome in emitidos:
                self._auditoria.registrar(
                    AGENTE_ADMIN, f"admin.token_emitir:{nome}", "permitido", "ok", [nome]
                )
            self._auditoria.registrar(
                AGENTE_ADMIN,
                "admin.aplicar",
                "permitido",
                "ok",
                nomes,
                {"politicas": {n: p.hash for n, p in carregadas.items()}, "tokens_novos": sorted(emitidos)},
            )
            logger.info("políticas aplicadas: %d agente(s), %d token(s) novo(s)", len(nomes), len(emitidos))
            return Resultado(aplicadas=nomes, tokens_novos=emitidos)


class _AuthAdmin:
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
        if apresentado is None or not hmac.compare_digest(_digest(apresentado), self._digest_token):
            self.auditoria.registrar(AGENTE_ADMIN, "admin.http", "negado", "token_invalido")
            await nao_autenticado()(scope, receive, send)
            return
        if (scope["method"], scope["path"]) not in ROTAS:
            self.auditoria.registrar(AGENTE_ADMIN, "admin.http", "negado", "rota_proibida")
            await proibido()(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _resposta(status: int, corpo: dict[str, Any]) -> Response:
    # a resposta pode levar tokens: nunca vai para cache
    return JSONResponse(corpo, status_code=status, headers={"Cache-Control": "no-store"})


async def _ler_json(request: Request) -> dict[str, Any] | Response:
    declarado = request.headers.get("content-length")
    if declarado is not None and declarado.isdigit() and int(declarado) > MAX_CORPO:
        return _resposta(413, {"erro": "corpo_grande_demais"})
    partes: list[bytes] = []
    total = 0
    try:
        async for pedaco in request.stream():
            total += len(pedaco)
            if total > MAX_CORPO:
                return _resposta(413, {"erro": "corpo_grande_demais"})
            partes.append(pedaco)
    except ClientDisconnect:
        return _resposta(400, {"erro": "conexao_encerrada"})
    try:
        dados: Any = json.loads(b"".join(partes))
    except (ValueError, RecursionError):
        return _resposta(400, {"erro": "json_invalido"})
    if not isinstance(dados, dict):
        return _resposta(400, {"erro": "corpo_invalido"})
    return dados


def criar_app_admin(aplicador: AplicadorDePoliticas, auditoria: Auditoria, token: str) -> Starlette:
    if not isinstance(token, str) or len(token) < TOKEN_TAMANHO_MINIMO:
        raise ValueError(f"token admin deve ter ao menos {TOKEN_TAMANHO_MINIMO} caracteres")

    async def aplicar(request: Request) -> Response:
        dados = await _ler_json(request)
        if isinstance(dados, Response):
            return dados
        politicas = dados.get("politicas")
        if set(dados) != {"politicas"} or not isinstance(politicas, dict):
            return _resposta(400, {"erro": "corpo_invalido"})
        try:
            resultado = await asyncio.to_thread(aplicador.aplicar, politicas)
        except PoliticasRecusadas as e:
            return _resposta(400, {"erro": "politicas_invalidas", "invalidas": e.invalidas})
        except ErroGravacao as e:
            return _resposta(500, {"erro": e.codigo})
        return _resposta(200, {"aplicadas": resultado.aplicadas, "tokens_novos": resultado.tokens_novos})

    app = Starlette(routes=[Route("/admin/aplicar", aplicar, methods=["POST"])])
    app.add_middleware(_AuthAdmin, token=token, auditoria=auditoria)
    return app


__all__ = ["ROTAS", "AplicadorDePoliticas", "criar_app_admin"]
