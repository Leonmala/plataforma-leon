"""Estado do verificador em SQLite próprio (volume do verificador, 0600).

Guarda a apresentação atual (ids das prévias, hash, hora, contador de inválidas), os msg_id já usados e a
pausa. Nunca guarda texto de mensagem ou de prévia.
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

ATIVA = "ativa"
EXPIRADA = "expirada"
RETENCAO_MSG_ID = 86400.0  # os msg_id só precisam valer mais que a janela de 3 min

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS kv (chave TEXT PRIMARY KEY, valor TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS apresentacao (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        pending_id TEXT NOT NULL,
        snapshot_hash TEXT NOT NULL,
        ids TEXT NOT NULL,
        apresentada_em REAL NOT NULL,
        invalidas INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL CHECK (status IN ('ativa', 'expirada')),
        notificada INTEGER NOT NULL DEFAULT 0
    )""",
    "CREATE TABLE IF NOT EXISTS msg_usados (msg_id TEXT PRIMARY KEY, usado_em REAL NOT NULL)",
)


@dataclass(frozen=True)
class Apresentacao:
    pending_id: str
    snapshot_hash: str
    ids: tuple[str, ...]
    apresentada_em: float
    invalidas: int = 0
    status: str = ATIVA
    notificada: bool = False

    @property
    def hash8(self) -> str:
        return self.snapshot_hash[:8]


class Estado:
    def __init__(self, caminho: Path) -> None:
        self._caminho = Path(caminho)
        self._caminho.parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(self._caminho, os.O_RDWR | os.O_CREAT, 0o600))
        os.chmod(self._caminho, 0o600)
        with closing(self._con()) as con, con:
            for ddl in _SCHEMA:
                con.execute(ddl)

    def _con(self) -> sqlite3.Connection:
        return sqlite3.connect(self._caminho, timeout=10)

    # --- apresentação atual -----------------------------------------------------------------------------
    def apresentacao(self) -> Apresentacao | None:
        with closing(self._con()) as con:
            linha = con.execute(
                "SELECT pending_id, snapshot_hash, ids, apresentada_em, invalidas, status, notificada"
                " FROM apresentacao WHERE id = 1"
            ).fetchone()
        if linha is None:
            return None
        return Apresentacao(
            pending_id=str(linha[0]),
            snapshot_hash=str(linha[1]),
            ids=tuple(json.loads(linha[2])),
            apresentada_em=float(linha[3]),
            invalidas=int(linha[4]),
            status=str(linha[5]),
            notificada=bool(linha[6]),
        )

    def salvar_apresentacao(self, a: Apresentacao) -> None:
        with closing(self._con()) as con, con:
            con.execute(
                "INSERT OR REPLACE INTO apresentacao"
                " (id, pending_id, snapshot_hash, ids, apresentada_em, invalidas, status, notificada)"
                " VALUES (1, ?, ?, ?, ?, ?, ?, ?)",
                (
                    a.pending_id,
                    a.snapshot_hash,
                    json.dumps(list(a.ids)),
                    a.apresentada_em,
                    a.invalidas,
                    a.status,
                    int(a.notificada),
                ),
            )

    def limpar_apresentacao(self) -> None:
        with closing(self._con()) as con, con:
            con.execute("DELETE FROM apresentacao WHERE id = 1")

    def marcar_notificada(self, pending_id: str) -> None:
        with closing(self._con()) as con, con:
            con.execute(
                "UPDATE apresentacao SET notificada = 1 WHERE id = 1 AND pending_id = ?", (pending_id,)
            )
        self._definir("ultimo_notificado", pending_id)

    def marcar_expirada(self, pending_id: str) -> None:
        with closing(self._con()) as con, con:
            con.execute(
                "UPDATE apresentacao SET status = ? WHERE id = 1 AND pending_id = ?", (EXPIRADA, pending_id)
            )

    def contar_invalida(self, pending_id: str) -> int:
        """Soma 1 às respostas inválidas da apresentação atual e devolve o total."""
        with closing(self._con()) as con, con:
            con.execute(
                "UPDATE apresentacao SET invalidas = invalidas + 1 WHERE id = 1 AND pending_id = ?",
                (pending_id,),
            )
            linha = con.execute("SELECT invalidas FROM apresentacao WHERE id = 1").fetchone()
        return int(linha[0]) if linha else 0

    def ultimo_notificado(self) -> str | None:
        return self._obter("ultimo_notificado")

    # --- msg_id usados ----------------------------------------------------------------------------------
    def usar_msg_id(self, msg_id: str, agora: float) -> bool:
        """True se o msg_id era inédito (e passa a constar como usado); False se já tinha sido visto."""
        with closing(self._con()) as con, con:
            con.execute("DELETE FROM msg_usados WHERE usado_em < ?", (agora - RETENCAO_MSG_ID,))
            cur = con.execute(
                "INSERT OR IGNORE INTO msg_usados (msg_id, usado_em) VALUES (?, ?)", (msg_id, agora)
            )
            return cur.rowcount == 1

    # --- pausa ------------------------------------------------------------------------------------------
    def pausa(self) -> str | None:
        """Motivo da pausa (código curto) ou None se não está pausado."""
        return self._obter("pausa") or None

    def pausar(self, motivo: str) -> None:
        self._definir("pausa", motivo)

    def retomar(self) -> str | None:
        """Tira a pausa; devolve o motivo que havia (None se não estava pausado)."""
        anterior = self.pausa()
        with closing(self._con()) as con, con:
            con.execute("DELETE FROM kv WHERE chave = 'pausa'")
        return anterior

    # --- internos ---------------------------------------------------------------------------------------
    def _obter(self, chave: str) -> str | None:
        with closing(self._con()) as con:
            linha = con.execute("SELECT valor FROM kv WHERE chave = ?", (chave,)).fetchone()
        return str(linha[0]) if linha else None

    def _definir(self, chave: str, valor: str) -> None:
        with closing(self._con()) as con, con:
            con.execute("INSERT OR REPLACE INTO kv (chave, valor) VALUES (?, ?)", (chave, valor))
