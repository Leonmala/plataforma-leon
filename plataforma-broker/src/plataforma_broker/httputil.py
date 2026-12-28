"""Peças HTTP comuns aos dois servidores (cabeçalho Bearer e respostas 401/403)."""

from __future__ import annotations

from starlette.responses import JSONResponse, Response
from starlette.types import Scope


def extrair_bearer(scope: Scope) -> str | None:
    """Token do cabeçalho `Authorization: Bearer <token>` (None se ausente ou fora do formato)."""
    for nome, valor in scope.get("headers", []):
        if nome == b"authorization":
            cabecalho: str = valor.decode("latin-1")
            esquema, _, resto = cabecalho.partition(" ")
            token = resto.strip()
            if esquema.lower() == "bearer" and token:
                return token
            return None
    return None


def nao_autenticado() -> Response:
    return JSONResponse({"erro": "nao_autenticado"}, status_code=401, headers={"WWW-Authenticate": "Bearer"})


def proibido() -> Response:
    return JSONResponse({"erro": "proibido"}, status_code=403)
