"""A planta real do repositório (perfis-operadores/) passa no validador e no aplicador."""

from __future__ import annotations

from pathlib import Path

import yaml

from casa_agentes.aplicar import aplicar
from casa_agentes.validar import carregar_planta, validar

REPO = Path(__file__).resolve().parents[2]
COMMIT = "c" * 40


def test_planta_real_e_valida() -> None:
    assert validar(REPO) == []


def test_mkt_powerdente_foi_migrado_com_telegram() -> None:
    planta, erros = carregar_planta(REPO)
    assert erros == []
    agente = {a.nome: a for a in planta.agentes}["mkt-powerdente"]
    assert agente.plataformas == ("telegram",)
    assert agente.memoria_ligada is True
    assert agente.vault_ligado is False
    assert "broker" in agente.soul.lower()
    assert len(agente.fumaca) >= 3


def test_aplicar_a_planta_real_so_com_broker_em_todas_as_plataformas(tmp_path: Path) -> None:
    resultado = aplicar(repo=REPO, casa_home=tmp_path / "casa", estado=tmp_path / "estado", commit=COMMIT)
    assert resultado.ok
    cfg = yaml.safe_load(
        (tmp_path / "casa" / "profiles" / "mkt-powerdente" / "config.yaml").read_text(encoding="utf-8")
    )
    assert cfg["platform_toolsets"]["telegram"] == ["mcp-broker", "memory"]
    assert cfg["platforms"] == {"telegram": {"enabled": False}}  # sem segredos: não liga
    mkt = {a.nome: a for a in resultado.agentes}["mkt-powerdente"]
    assert mkt.avisos == ("telegram_sem_token", "telegram_sem_dono")
