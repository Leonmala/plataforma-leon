"""CI: o validador da casa roda na versão do commit BASE contra a planta do PR (validador = portão)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
CI = REPO / ".github" / "workflows" / "ci.yml"
PACOTE = Path("plataforma-infra") / "src" / "casa_agentes"
NOME_DO_PASSO = "Validador da casa (versão do main)"
UV = "uv run --no-project --quiet --python 3.12 --with pyyaml==6.0.2 python"


def passos() -> list[dict[str, Any]]:
    fluxo = yaml.safe_load(CI.read_text(encoding="utf-8"))
    return list(fluxo["jobs"]["portao"]["steps"])


def passo_da_casa() -> dict[str, Any]:
    achados = [p for p in passos() if p.get("name") == NOME_DO_PASSO]
    assert len(achados) == 1
    return achados[0]


def test_passo_existe_depois_do_uv_e_antes_da_regressao() -> None:
    nomes = [str(p.get("name", p.get("uses", ""))) for p in passos()]
    i_casa = nomes.index(NOME_DO_PASSO)
    assert any("setup-uv" in n for n in nomes[:i_casa])
    assert "Python 3.12" in nomes[:i_casa]


def test_passo_usa_o_pacote_do_commit_base_e_nao_o_do_pr() -> None:
    script = passo_da_casa()["run"]
    assert 'git archive "$BASE" plataforma-infra/src/casa_agentes' in script
    assert passo_da_casa()["env"]["BASE"] == "${{ github.event.pull_request.base.sha || github.sha }}"
    assert "$RUNNER_TEMP/base-casa" in script
    assert 'casa_agentes validar "$GITHUB_WORKSPACE"' in script
    assert "GITHUB_WORKSPACE/plataforma-infra/src" not in script  # o código do PR nunca entra no PYTHONPATH
    assert UV in script


def test_aviso_de_mudanca_de_portao_inclui_o_pacote() -> None:
    script = next(p["run"] for p in passos() if p.get("name") == "Portões confiáveis (versão do main)")
    assert "plataforma-infra/src/casa_agentes/" in script


def test_documentacao_registra_que_e_mudanca_de_portao() -> None:
    texto = (REPO / "perfis-operadores" / "README.md").read_text(encoding="utf-8")
    assert "mudança de portão" in texto
    assert "casa_agentes validar" in texto


# ---------- execução real do passo, num repositório git de mentira ----------


def git(cwd: Path, *args: str) -> str:
    saida = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd, capture_output=True, text=True, check=True, timeout=60,
    )  # fmt: skip
    return saida.stdout.strip()


def copiar_pacote(raiz: Path) -> Path:
    destino = raiz / PACOTE
    shutil.copytree(REPO / PACOTE, destino, ignore=shutil.ignore_patterns("__pycache__"))
    return destino


def rodar_passo(raiz: Path, base: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    script = passo_da_casa()["run"]
    script = script.replace(
        UV, f"'{sys.executable}'"
    )  # na bancada o uv não baixa nada: usa o Python dos testes
    runner = tmp_path / "runner"
    runner.mkdir(exist_ok=True)
    ambiente = {
        **{k: v for k, v in os.environ.items() if k != "PYTHONPATH"},
        "BASE": base,
        "RUNNER_TEMP": str(runner),
        "GITHUB_WORKSPACE": str(raiz),
    }
    return subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        cwd=raiz, env=ambiente, capture_output=True, text=True, check=False, timeout=120,
    )  # fmt: skip


@pytest.fixture
def repo_git(raiz_valida: Path) -> Path:
    git(raiz_valida, "init", "-q", "-b", "main")
    return raiz_valida


def test_pr_valido_passa(repo_git: Path, tmp_path: Path) -> None:
    copiar_pacote(repo_git)
    git(repo_git, "add", "-A")
    git(repo_git, "commit", "-q", "-m", "base")
    base = git(repo_git, "rev-parse", "HEAD")
    resultado = rodar_passo(repo_git, base, tmp_path)
    assert resultado.returncode == 0, resultado.stdout + resultado.stderr
    assert "OK" in resultado.stdout


def test_pr_nao_afrouxa_o_validador_junto_com_a_planta(repo_git: Path, tmp_path: Path) -> None:
    pacote = copiar_pacote(repo_git)
    git(repo_git, "add", "-A")
    git(repo_git, "commit", "-q", "-m", "base")
    base = git(repo_git, "rev-parse", "HEAD")
    # o PR estraga a planta E troca o validador por um que aprova tudo
    (repo_git / "perfis-operadores" / "agentes" / "mkt-teste" / "SOUL.md").write_text(
        "a" * 9000, encoding="utf-8"
    )
    alvo = pacote / "validar.py"
    alvo.write_text(
        alvo.read_text(encoding="utf-8") + "\n\ndef carregar_planta(raiz):\n    return Planta(()), []\n",
        encoding="utf-8",
    )
    git(repo_git, "add", "-A")
    git(repo_git, "commit", "-q", "-m", "pr malicioso")
    contra_a_base = rodar_passo(repo_git, base, tmp_path)
    assert contra_a_base.returncode != 0
    assert "soul_grande" in contra_a_base.stdout + contra_a_base.stderr
    # controle: se o CI usasse o validador do próprio PR, passaria (é exatamente o que o passo evita)
    contra_o_pr = rodar_passo(repo_git, git(repo_git, "rev-parse", "HEAD"), tmp_path)
    assert contra_o_pr.returncode == 0, contra_o_pr.stdout + contra_o_pr.stderr


def test_primeiro_pr_que_introduz_o_pacote_avisa_e_passa(repo_git: Path, tmp_path: Path) -> None:
    git(repo_git, "add", "-A")
    git(repo_git, "commit", "-q", "-m", "base sem validador")
    base = git(repo_git, "rev-parse", "HEAD")
    copiar_pacote(repo_git)
    git(repo_git, "add", "-A")
    git(repo_git, "commit", "-q", "-m", "pr que cria o validador")
    resultado = rodar_passo(repo_git, base, tmp_path)
    assert resultado.returncode == 0, resultado.stdout + resultado.stderr
    assert "::warning::" in resultado.stdout
