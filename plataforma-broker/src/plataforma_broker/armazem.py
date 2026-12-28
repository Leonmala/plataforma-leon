"""STUB (branch fase-2/broker-servidores): será SUBSTITUÍDO pela versão real do branch fase-2/broker-armazem.

Só existe para o mypy e os imports funcionarem neste branch. No merge, o integrador fica com a versão real.
As assinaturas seguem o contrato combinado entre os dois branches.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

_MSG = "stub: a versão real vem do branch fase-2/broker-armazem"


class EventoInvalido(ValueError):
    """Evento malformado em um lote de ingest; `indice` é a posição dele no lote."""

    def __init__(self, indice: int, mensagem: str = "evento inválido") -> None:
        super().__init__(mensagem)
        self.indice = indice


def fts_literal(q: str) -> str:
    """Consulta FTS literal; ValueError com mais de 20 termos."""
    raise NotImplementedError(_MSG)


class Armazem:
    ultimos_avisos: list[str]

    def __init__(self, caminho: Path, dono_numero: str | None = None) -> None:
        raise NotImplementedError(_MSG)

    def aplicar_eventos(self, eventos: Sequence[dict[str, Any]]) -> tuple[int, int]:
        raise NotImplementedError(_MSG)

    def exclusoes(self) -> dict[str, list[str]]:
        raise NotImplementedError(_MSG)

    def adicionar_exclusao(self, jid: str) -> None:
        raise NotImplementedError(_MSG)

    def resolver_conversas(
        self,
        conversas: Sequence[str],
        grupos_com_privados: Sequence[str],
        grupos_com_privados_por_nome: Sequence[str],
    ) -> set[str]:
        raise NotImplementedError(_MSG)

    def conversas(self, permitidos: set[str] | None) -> list[dict[str, Any]]:
        raise NotImplementedError(_MSG)

    def buscar(
        self,
        q: str,
        permitidos: set[str] | None,
        chat: str | None = None,
        desde: int | None = None,
        ate: int | None = None,
        limite: int = 20,
    ) -> list[dict[str, Any]]:
        raise NotImplementedError(_MSG)

    def thread(
        self,
        chat: str,
        permitidos: set[str] | None,
        ate: int | None = None,
        limite: int = 50,
    ) -> list[dict[str, Any]]:
        raise NotImplementedError(_MSG)

    def esquecer_conversa(self, jid: str) -> dict[str, Any]:
        raise NotImplementedError(_MSG)

    def esquecer_pessoa(self, id: str) -> dict[str, Any]:
        raise NotImplementedError(_MSG)

    def fechar(self) -> None:
        raise NotImplementedError(_MSG)
