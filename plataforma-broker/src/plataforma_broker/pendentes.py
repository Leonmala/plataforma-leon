"""Fila de pendentes (`<dados>/pendentes.db`): dono único do estado das ações de escrita.

Máquina de estados (cada transição é um `UPDATE ... WHERE estado=?` atômico; quem perde a corrida leva 409):

    criada -> apresentada -> aprovada -> executando -> executada | falhou
    criada | apresentada -> cancelada | expirada
    aprovada | executando -> falhou (p.ex. a política mudou)

Também guarda a trava de emergência (`trava on|off` do CLI) e os destinos já usados por agente (classe
de risco `externo_novo`). Nunca grava nada fora do snapshot da própria pendente; o log só vê ids,
estados e hashes.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ESTADOS = (
    "criada",
    "apresentada",
    "aprovada",
    "executando",
    "executada",
    "falhou",
    "cancelada",
    "expirada",
)
TRANSICOES: dict[str, frozenset[str]] = {
    "criada": frozenset({"apresentada", "cancelada", "expirada"}),
    # apresentada -> apresentada = reapresentação (o verificador mostra de novo depois dos 3 min)
    "apresentada": frozenset({"apresentada", "aprovada", "cancelada", "expirada"}),
    "aprovada": frozenset({"executando", "falhou"}),
    "executando": frozenset({"executada", "falhou"}),
}
ABERTAS = ("criada", "apresentada", "aprovada", "executando")
EXPIRACAO_SEGUNDOS = 24 * 3600
JANELA_HORA = 3600
LIMITE_PENDENTES_PADRAO = 3
LIMITE_HORA_PADRAO = 20

_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS pendentes (
        id TEXT PRIMARY KEY,
        agente TEXT NOT NULL,
        acao TEXT NOT NULL,
        snapshot TEXT NOT NULL,
        snapshot_hash TEXT NOT NULL,
        risco TEXT NOT NULL,
        estado TEXT NOT NULL,
        criado_em REAL NOT NULL,
        apresentada_em REAL,
        executando_em REAL,
        atualizado_em REAL NOT NULL,
        resumo TEXT,
        motivo TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS pendentes_agente_estado ON pendentes (agente, estado)",
    "CREATE TABLE IF NOT EXISTS destinos_usados (agente TEXT NOT NULL, destino TEXT NOT NULL, "
    "PRIMARY KEY (agente, destino))",
    "CREATE TABLE IF NOT EXISTS config (chave TEXT PRIMARY KEY, valor TEXT NOT NULL)",
)
_COLUNAS = (
    "id, agente, acao, snapshot, snapshot_hash, risco, estado, criado_em, apresentada_em, resumo, motivo"
)


class ErroPendente(Exception):
    """Base dos erros da fila."""


class TravaAtiva(ErroPendente):
    """A trava de emergência está ligada: nenhuma escrita nova."""


class LimitePendentes(ErroPendente):
    """O agente já tem o máximo de pendentes abertas."""


class LimiteHora(ErroPendente):
    """O agente passou do máximo de envios por hora."""


class TransicaoProibida(ErroPendente):
    """Transição fora da máquina de estados, ou o estado atual não é o esperado."""


class NaoEncontrada(ErroPendente):
    """Não existe pendente com esse id."""


@dataclass(frozen=True)
class Pendente:
    id: str
    agente: str
    acao: str
    snapshot: str  # JSON canônico exatamente como foi hasheado
    snapshot_hash: str
    risco: tuple[str, ...]
    estado: str
    criado_em: float
    apresentada_em: float | None = None
    resumo: str | None = None
    motivo: str | None = None

    def dados(self) -> dict[str, Any]:
        """O snapshot já decodificado (agente, acao, destinos, conteudo, criado_em)."""
        carregado = json.loads(self.snapshot)
        if not isinstance(carregado, dict):
            raise ValueError("snapshot inválido")
        return carregado


def hash_do_snapshot(snapshot: str) -> str:
    """SHA-256 (hex) do JSON canônico em UTF-8."""
    return hashlib.sha256(snapshot.encode("utf-8")).hexdigest()


def _de_linha(linha: Sequence[Any]) -> Pendente:
    return Pendente(
        id=str(linha[0]),
        agente=str(linha[1]),
        acao=str(linha[2]),
        snapshot=str(linha[3]),
        snapshot_hash=str(linha[4]),
        risco=tuple(json.loads(linha[5])),
        estado=str(linha[6]),
        criado_em=float(linha[7]),
        apresentada_em=None if linha[8] is None else float(linha[8]),
        resumo=None if linha[9] is None else str(linha[9]),
        motivo=None if linha[10] is None else str(linha[10]),
    )


class Pendentes:
    def __init__(
        self,
        caminho: Path,
        relogio: Callable[[], float] = time.time,
        *,
        limite_pendentes: int = LIMITE_PENDENTES_PADRAO,
        limite_hora: int = LIMITE_HORA_PADRAO,
    ) -> None:
        self._caminho = Path(caminho)
        self._relogio = relogio
        self.limite_pendentes = limite_pendentes
        self.limite_hora = limite_hora
        self._caminho.parent.mkdir(parents=True, exist_ok=True)
        # cria o arquivo já com 0600 (antes de o sqlite criá-lo com o umask)
        os.close(os.open(self._caminho, os.O_RDWR | os.O_CREAT, 0o600))
        os.chmod(self._caminho, 0o600)
        with self._tx() as con:
            for comando in _SCHEMA:
                con.execute(comando)

    # --- conexão -----------------------------------------------------------------------------------------
    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        """Transação de escrita (BEGIN IMMEDIATE): só um escritor por vez, também entre processos."""
        con = sqlite3.connect(self._caminho, timeout=10, isolation_level=None)
        try:
            con.execute("BEGIN IMMEDIATE")
            try:
                yield con
            except BaseException:
                con.execute("ROLLBACK")
                raise
            else:
                con.execute("COMMIT")
        finally:
            con.close()

    def _ler(self, sql: str, params: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
        with closing(sqlite3.connect(self._caminho, timeout=10)) as con:
            return con.execute(sql, params).fetchall()

    # --- trava -------------------------------------------------------------------------------------------
    def trava_ativa(self) -> bool:
        linhas = self._ler("SELECT valor FROM config WHERE chave = 'trava'")
        return bool(linhas) and linhas[0][0] == "on"

    def definir_trava(self, ligada: bool) -> None:
        with self._tx() as con:
            con.execute(
                "INSERT INTO config (chave, valor) VALUES ('trava', ?) "
                "ON CONFLICT (chave) DO UPDATE SET valor = excluded.valor",
                ("on" if ligada else "off",),
            )

    # --- criação e consulta --------------------------------------------------------------------------------
    def criar(
        self,
        *,
        agente: str,
        acao: str,
        snapshot: str,
        snapshot_hash: str,
        risco: Sequence[str] = (),
    ) -> Pendente:
        """Cria a pendente (estado `criada`) respeitando trava e limites na mesma transação."""
        self.expirar()  # as vencidas liberam vaga
        agora = self._relogio()
        novo_id = str(uuid.uuid4())
        with self._tx() as con:
            trava = con.execute("SELECT valor FROM config WHERE chave = 'trava'").fetchone()
            if trava is not None and trava[0] == "on":
                raise TravaAtiva("trava ativa")
            marcas = ",".join("?" for _ in ABERTAS)
            (abertas,) = con.execute(
                f"SELECT COUNT(*) FROM pendentes WHERE agente = ? AND estado IN ({marcas})",  # noqa: S608
                (agente, *ABERTAS),
            ).fetchone()
            if abertas >= self.limite_pendentes:
                raise LimitePendentes("limite de pendentes abertas")
            (na_hora,) = con.execute(
                "SELECT COUNT(*) FROM pendentes WHERE agente = ? AND criado_em > ? "
                "AND estado NOT IN ('cancelada', 'expirada')",
                (agente, agora - JANELA_HORA),
            ).fetchone()
            if na_hora >= self.limite_hora:
                raise LimiteHora("limite de envios por hora")
            con.execute(
                "INSERT INTO pendentes (id, agente, acao, snapshot, snapshot_hash, risco, estado, criado_em, "
                "atualizado_em) VALUES (?, ?, ?, ?, ?, ?, 'criada', ?, ?)",
                (novo_id, agente, acao, snapshot, snapshot_hash, json.dumps(list(risco)), agora, agora),
            )
        criada = self.obter(novo_id)
        if criada is None:  # pragma: no cover - acabou de ser inserida
            raise NaoEncontrada(novo_id)
        return criada

    def obter(self, pending_id: str) -> Pendente | None:
        linhas = self._ler(f"SELECT {_COLUNAS} FROM pendentes WHERE id = ?", (pending_id,))  # noqa: S608
        return _de_linha(linhas[0]) if linhas else None

    def listar_do_agente(self, agente: str, limite: int = 20) -> list[Pendente]:
        """As pendentes do agente, mais recentes primeiro."""
        self.expirar()
        linhas = self._ler(
            f"SELECT {_COLUNAS} FROM pendentes WHERE agente = ? "  # noqa: S608
            "ORDER BY criado_em DESC, rowid DESC LIMIT ?",
            (agente, limite),
        )
        return [_de_linha(x) for x in linhas]

    def proxima(self, *, incluir_apresentadas: bool = False) -> Pendente | None:
        """A pendente mais antiga ainda `criada`. Trava = nada.

        Com `incluir_apresentadas` (o verificador, para reapresentar depois dos 3 min ou de um reinício) a
        apresentada atual vem primeiro; sem ela, a criada mais antiga. Nunca há duas apresentadas juntas.
        """
        self.expirar()
        if self.trava_ativa():
            return None
        estados = ("criada", "apresentada") if incluir_apresentadas else ("criada",)
        marcas = ",".join("?" for _ in estados)
        linhas = self._ler(
            f"SELECT {_COLUNAS} FROM pendentes WHERE estado IN ({marcas}) "  # noqa: S608
            "ORDER BY (estado = 'apresentada') DESC, criado_em, rowid LIMIT 1",
            estados,
        )
        return _de_linha(linhas[0]) if linhas else None

    # --- transições ----------------------------------------------------------------------------------------
    def transitar(
        self, pending_id: str, de: str, para: str, *, resumo: str | None = None, motivo: str | None = None
    ) -> Pendente:
        """`UPDATE ... WHERE estado=de` atômico. Quem chega depois (estado mudou) leva TransicaoProibida."""
        if para not in TRANSICOES.get(de, frozenset()):
            raise TransicaoProibida(f"{de} -> {para}")
        agora = self._relogio()
        with self._tx() as con:
            cur = con.execute(
                "UPDATE pendentes SET estado = ?, atualizado_em = ?, "
                "apresentada_em = CASE WHEN ? = 'apresentada' THEN ? ELSE apresentada_em END, "
                "executando_em = CASE WHEN ? = 'executando' THEN ? ELSE executando_em END, "
                "resumo = COALESCE(?, resumo), motivo = COALESCE(?, motivo) "
                "WHERE id = ? AND estado = ?",
                (para, agora, para, agora, para, agora, resumo, motivo, pending_id, de),
            )
            if cur.rowcount == 0:
                existe = con.execute("SELECT 1 FROM pendentes WHERE id = ?", (pending_id,)).fetchone()
                if existe is None:
                    raise NaoEncontrada(pending_id)
                raise TransicaoProibida(f"estado atual não é {de}")
            if para == "executada":
                agente, snapshot = con.execute(
                    "SELECT agente, snapshot FROM pendentes WHERE id = ?", (pending_id,)
                ).fetchone()
                for destino in json.loads(snapshot).get("destinos", []):
                    con.execute(
                        "INSERT OR IGNORE INTO destinos_usados (agente, destino) VALUES (?, ?)",
                        (agente, destino),
                    )
        atual = self.obter(pending_id)
        if atual is None:  # pragma: no cover
            raise NaoEncontrada(pending_id)
        return atual

    def expirar(self) -> int:
        """Não apresentada em 24 h -> expirada; apresentada sem resposta por 24 h também (não prende vaga)."""
        agora = self._relogio()
        corte = agora - EXPIRACAO_SEGUNDOS
        with self._tx() as con:
            cur = con.execute(
                "UPDATE pendentes SET estado = 'expirada', atualizado_em = ? "
                "WHERE (estado = 'criada' AND criado_em <= ?) "
                "OR (estado = 'apresentada' AND apresentada_em <= ?)",
                (agora, corte, corte),
            )
            return cur.rowcount

    def recuperar_interrompidas(self) -> int:
        """Na partida: aprovada/executando sem desfecho (o processo caiu) -> falhou. NUNCA reexecuta."""
        agora = self._relogio()
        with self._tx() as con:
            cur = con.execute(
                "UPDATE pendentes SET estado = 'falhou', resumo = 'interrompida', atualizado_em = ? "
                "WHERE estado IN ('aprovada', 'executando')",
                (agora,),
            )
            return cur.rowcount

    # --- risco -------------------------------------------------------------------------------------------
    def destinos_novos(self, agente: str, destinos: Sequence[str]) -> list[str]:
        """Destinos que este agente nunca usou com sucesso (só `executada` conta)."""
        usados = {x[0] for x in self._ler("SELECT destino FROM destinos_usados WHERE agente = ?", (agente,))}
        return [d for d in destinos if d not in usados]
