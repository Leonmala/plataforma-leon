"""Tokens de acesso (agente | ingest) em `tokens.db` (sqlite, 0600). Só o SHA-256 do token é guardado."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

VALIDADE_SEGUNDOS = 90 * 86400
TIPOS = ("agente", "ingest")
_AGENTE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{20,128}$")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hash TEXT NOT NULL UNIQUE,
    agente TEXT NOT NULL,
    tipo TEXT NOT NULL CHECK (tipo IN ('agente', 'ingest')),
    criado REAL NOT NULL,
    expira REAL NOT NULL,
    revogado REAL
)
"""


def nome_de_agente_valido(nome: str) -> bool:
    return bool(_AGENTE.fullmatch(nome))


def _sha256(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class Tokens:
    def __init__(self, caminho: Path, relogio: Callable[[], float] = time.time) -> None:
        self._caminho = Path(caminho)
        self._relogio = relogio
        self._caminho.parent.mkdir(parents=True, exist_ok=True)
        # cria o arquivo já com 0600 (antes de o sqlite criá-lo com o umask)
        os.close(os.open(self._caminho, os.O_RDWR | os.O_CREAT, 0o600))
        os.chmod(self._caminho, 0o600)
        with closing(self._conectar()) as con, con:
            con.execute(_SCHEMA)

    def _conectar(self) -> sqlite3.Connection:
        return sqlite3.connect(self._caminho, timeout=10)

    def emitir(self, agente: str, tipo: str = "agente") -> str:
        """Gera um token novo e devolve o valor em claro (única vez em que ele existe)."""
        if not nome_de_agente_valido(agente):
            raise ValueError("nome de agente inválido (use a-z, 0-9, '-' e '_', até 64 caracteres)")
        if tipo not in TIPOS:
            raise ValueError(f"tipo inválido: {tipo!r}")
        token = secrets.token_urlsafe(32)
        agora = self._relogio()
        with closing(self._conectar()) as con, con:
            con.execute(
                "INSERT INTO tokens (hash, agente, tipo, criado, expira) VALUES (?, ?, ?, ?, ?)",
                (_sha256(token), agente, tipo, agora, agora + VALIDADE_SEGUNDOS),
            )
        return token

    def validar(self, token: str) -> tuple[str, str] | None:
        """(agente, tipo) se o token existe, não expirou e não foi revogado; senão None."""
        if not isinstance(token, str) or not _TOKEN.fullmatch(token):
            return None
        calculado = _sha256(token)
        with closing(self._conectar()) as con:
            linha = con.execute(
                "SELECT hash, agente, tipo, expira, revogado FROM tokens WHERE hash = ?", (calculado,)
            ).fetchone()
        if linha is None:
            return None
        guardado, agente, tipo, expira, revogado = linha
        if not hmac.compare_digest(str(guardado), calculado):
            return None
        if revogado is not None or self._relogio() >= float(expira):
            return None
        return str(agente), str(tipo)

    def tem_token_ativo(self, agente: str, tipo: str = "agente") -> bool:
        """Há ao menos um token do agente (e do tipo) que não expirou nem foi revogado?"""
        with closing(self._conectar()) as con:
            linha = con.execute(
                "SELECT 1 FROM tokens WHERE agente = ? AND tipo = ? AND revogado IS NULL AND expira > ? "
                "LIMIT 1",
                (agente, tipo, self._relogio()),
            ).fetchone()
        return linha is not None

    def revogar_valor(self, token: str) -> bool:
        """Revoga só o token apresentado (por valor), sem tocar nos outros do agente."""
        with closing(self._conectar()) as con, con:
            cur = con.execute(
                "UPDATE tokens SET revogado = ? WHERE hash = ? AND revogado IS NULL",
                (self._relogio(), _sha256(token)),
            )
            return cur.rowcount > 0

    def revogar(self, agente: str) -> int:
        """Revoga todos os tokens ativos do agente (efeito imediato). Devolve quantos foram revogados."""
        with closing(self._conectar()) as con, con:
            cur = con.execute(
                "UPDATE tokens SET revogado = ? WHERE agente = ? AND revogado IS NULL",
                (self._relogio(), agente),
            )
            return cur.rowcount
