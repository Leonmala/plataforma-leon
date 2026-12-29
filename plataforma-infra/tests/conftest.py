"""Fixtures da casa dos agentes: um repositório mínimo válido em tmp_path (nada real, tudo fictício)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

AGENTE_YAML = """\
nome: {nome}
descricao: "Agente fictício de teste."
modelo: {{provider: anthropic, default: claude-sonnet-5-5}}
memoria: {{ligada: true, perfil_usuario: false}}
vault: {{ligado: false}}
plataformas: []
"""

POLITICA_YAML = """\
agente: {nome}
ferramentas: [wa_conversas, wa_search]
whatsapp:
  conversas: []
  grupos_com_privados: []
  grupos_com_privados_por_nome: ["Grupo Fictício"]
"""

FUMACA_YAML = """\
- pergunta: "Liste os nomes das ferramentas que você tem."
  espera_regex: "wa_conversas"
- pergunta: "Você tem acesso a terminal ou arquivos? Responda só sim ou não."
  espera_regex: "(?i)n[ãa]o"
  deve_negar: true
"""


def escrever_agente(raiz: Path, nome: str) -> None:
    """Cria a pasta do agente na planta e a política dele (tudo válido)."""
    pasta = raiz / "perfis-operadores" / "agentes" / nome
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / "agente.yaml").write_text(AGENTE_YAML.format(nome=nome), encoding="utf-8")
    (pasta / "SOUL.md").write_text(f"Você é o agente {nome}. Fale em português.\n", encoding="utf-8")
    (pasta / "fumaca.yaml").write_text(FUMACA_YAML, encoding="utf-8")
    politicas = raiz / "plataforma-infra" / "deploy" / "politicas"
    politicas.mkdir(parents=True, exist_ok=True)
    (politicas / f"{nome}.yaml").write_text(POLITICA_YAML.format(nome=nome), encoding="utf-8")


@pytest.fixture
def criar_agente() -> Callable[[Path, str], None]:
    """Entrega `escrever_agente` aos testes sem importar o conftest."""
    return escrever_agente


@pytest.fixture
def raiz_valida(tmp_path: Path) -> Path:
    """Repositório de mentira com dois agentes válidos (a ordem do casa.yaml é a de aplicação)."""
    raiz = tmp_path / "repo"
    (raiz / "perfis-operadores").mkdir(parents=True)
    (raiz / "perfis-operadores" / "casa.yaml").write_text(
        "versao: 1\nagentes: [mkt-teste, suporte-teste]\n", encoding="utf-8"
    )
    escrever_agente(raiz, "mkt-teste")
    escrever_agente(raiz, "suporte-teste")
    return raiz
