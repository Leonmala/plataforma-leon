"""Fakes da peça de envio: relógio, executores, cliente Gmail e políticas de escrita (dados fictícios)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from plataforma_broker.politica import Politica
from tests.fakes import FakeArmazem, armazem_exemplo, canonico

DOMINIO = "exemplo.com"
DEST_MAIL = f"fulano@{DOMINIO}"
DEST_MAIL_2 = f"beltrano@{DOMINIO}"
DEST_MAIL_FORA = "alguem@outro-dominio.com"
CANARIO = "CANARIO-7f3a9c1e5b"  # texto que NUNCA pode aparecer em log nem em auditoria
TOKEN_INTERNO = "tok-interno-fake-" + "x" * 30

FERRAMENTAS_ESCRITA = ("wa_conversas", "wa_enviar", "mail_enviar", "minhas_pendentes")


class RelogioFake:
    def __init__(self, agora: float = 1_798_100_000.0) -> None:
        self.agora = agora

    def __call__(self) -> float:
        return self.agora


@dataclass
class FakeExecutor:
    resumo: str = "enviado id=abc123"
    erro: Exception | None = None
    chamadas: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def executar(self, snapshot: Mapping[str, Any], pending_id: str) -> str:
        self.chamadas.append((pending_id, dict(snapshot)))
        if self.erro is not None:
            raise self.erro
        return self.resumo


@dataclass
class FakeClienteGmail:
    resposta: dict[str, Any] = field(default_factory=lambda: {"id": "gm-123", "threadId": "th-1"})
    erro: Exception | None = None
    chamadas: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def post(self, path: str, json: dict[str, Any]) -> dict[str, Any]:
        self.chamadas.append((path, json))
        if self.erro is not None:
            raise self.erro
        return self.resposta


def politica_escrita(agente: str = "a", **extra: Any) -> Politica:
    """Agente que lê o grupo Power Communication (+ privados dos membros), escreve onde lê.

    O e-mail vale só para @exemplo.com."""
    base: dict[str, Any] = {
        "agente": agente,
        "ferramentas": FERRAMENTAS_ESCRITA,
        "grupos_com_privados_por_nome": ("Power Communication",),
        "escrita_whatsapp": True,
        "escrita_email": True,
        "gmail_dominios": (DOMINIO,),
    }
    base.update(extra)
    return Politica(**base)


def armazem_escrita() -> FakeArmazem:
    return armazem_exemplo()


__all__ = [
    "CANARIO",
    "DEST_MAIL",
    "DEST_MAIL_2",
    "DEST_MAIL_FORA",
    "DOMINIO",
    "TOKEN_INTERNO",
    "FakeClienteGmail",
    "FakeExecutor",
    "RelogioFake",
    "armazem_escrita",
    "canonico",
    "politica_escrita",
]
