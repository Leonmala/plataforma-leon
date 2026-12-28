from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from plataforma_broker.auditoria import Auditoria
from plataforma_broker.tokens import Tokens


class RelogioTokens:
    def __init__(self) -> None:
        self.agora = 1_800_000_000.0

    def __call__(self) -> float:
        return self.agora


@dataclass
class Infra:
    dados: Path
    tokens: Tokens
    auditoria: Auditoria
    relogio: RelogioTokens


@pytest.fixture
def infra(tmp_path: Path) -> Infra:
    relogio = RelogioTokens()
    return Infra(
        dados=tmp_path,
        tokens=Tokens(tmp_path / "tokens.db", relogio=relogio),
        auditoria=Auditoria(tmp_path),
        relogio=relogio,
    )
