"""Aceites A0.10 e A0.15: a regressão detecta quebra, nomeia a pasta e não se deixa enganar.

Cada teste monta uma raiz falsa em tmp_path com o próprio manifesto `plataforma-infra/portoes/pastas.txt`
e roda o `regressao.sh` real contra ela. As configurações de lint/tipos/testes vêm de `portoes/` (protegidas
pelo HASH_PORTOES), nunca da pasta testada: os testes "nao_enfraquece"/"nao_desliga" provam isso.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "portoes" / "regressao.sh"
TEMPO = 900

PYPROJECT = """\
[project]
name = "fixture-py"
version = "0.0.0"
requires-python = ">=3.12,<3.13"
dependencies = []

[dependency-groups]
dev = ["pytest>=8", "ruff>=0.8", "mypy>=1.13"]

[tool.uv]
package = false
"""

TESTE_OK = """\
from pacote import VALOR


def test_um() -> None:
    assert VALOR + 1 == 2


def test_dois() -> None:
    assert "a".upper() == "A"
"""

PACKAGE_JSON = {
    "name": "fixture-node",
    "private": True,
    "type": "module",
    "devDependencies": {
        "@eslint/js": "10.0.1",
        "eslint": "10.17.0",
        "typescript": "6.0.3",
        "typescript-eslint": "8.77.0",
        "vitest": "4.1.12",
    },
}

TESTE_NODE_OK = """\
import { expect, it } from "vitest";

it("soma", () => {
  expect(1 + 1).toBe(2);
});
"""

FALHANDO = 'def test_x() -> None:\n    assert "a".upper() == "b"\n'
NODE_FALHANDO = 'import { expect, it } from "vitest";\n\nit("falha", () => {\n  expect(1).toBe(2);\n});\n'


def sh(args: list[str], cwd: Path) -> None:
    subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True, timeout=TEMPO)


def montar(raiz: Path, *, python: bool = True, yaml: bool = True, node: bool = False) -> Path:
    manifesto = []
    if python:
        p = raiz / "pasta-py"
        (p / "tests").mkdir(parents=True)
        (p / "pyproject.toml").write_text(PYPROJECT)
        (p / "tests" / "test_ok.py").write_text(TESTE_OK)
        (p / "src" / "pacote").mkdir(parents=True)
        (p / "src" / "pacote" / "__init__.py").write_text("VALOR = 1\n")
        sh(["uv", "lock", "--quiet"], p)
        manifesto.append("pasta-py python")
    if yaml:
        y = raiz / "pasta-yaml"
        y.mkdir()
        (y / "perfil.yaml").write_text("nome: analista\nferramentas: [buscar]\n")
        manifesto.append("pasta-yaml yaml")
    if node:
        n = raiz / "pasta-node"
        (n / "tests").mkdir(parents=True)
        (n / "package.json").write_text(json.dumps(PACKAGE_JSON, indent=2))
        (n / "tests" / "soma.test.ts").write_text(TESTE_NODE_OK)
        sh(["npm", "install", "--no-audit", "--no-fund", "--loglevel=error"], n)
        manifesto.append("pasta-node node")
    portoes = raiz / "plataforma-infra" / "portoes"
    portoes.mkdir(parents=True)
    (portoes / "pastas.txt").write_text("# pasta tipo\n" + "\n".join(manifesto) + "\n")
    return raiz


def regressao(raiz: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT), str(raiz)],
        capture_output=True,
        text=True,
        timeout=TEMPO,
        check=False,
        env={k: v for k, v in os.environ.items() if k != "PORTAO_MANIFESTO"},
    )


def aprovados(raiz: Path) -> int:
    return int((raiz / ".regressao" / "aprovados.txt").read_text().strip())


def copia(base: Path, destino: Path) -> Path:
    subprocess.run(["cp", "-a", f"{base}/.", str(destino)], check=True)
    return destino


def acrescentar(arquivo: Path, texto: str) -> None:
    arquivo.write_text(arquivo.read_text() + texto)


def vermelho_em(r: subprocess.CompletedProcess[str], pasta: str, etapa: str) -> None:
    assert r.returncode != 0, r.stdout
    assert "REGRESSAO VERMELHA" in r.stdout
    assert f"FALHOU {pasta} ({etapa}" in r.stdout, r.stdout


@pytest.fixture(scope="module")
def base_py(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return montar(tmp_path_factory.mktemp("base"))


@pytest.fixture(scope="module")
def base_node(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return montar(tmp_path_factory.mktemp("base-node"), python=False, yaml=False, node=True)


# --- Python e YAML ---


def test_verde_quando_tudo_passa_e_conta_aprovados(base_py: Path, tmp_path: Path) -> None:
    raiz = copia(base_py, tmp_path)
    r = regressao(raiz)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "REGRESSAO VERDE" in r.stdout
    assert aprovados(raiz) == 2
    assert "pasta-py 2" in (raiz / ".regressao" / "contagem.txt").read_text()


def test_teste_falhando_deixa_vermelho_e_nomeia_a_pasta(base_py: Path, tmp_path: Path) -> None:
    raiz = copia(base_py, tmp_path)
    (raiz / "pasta-py" / "tests" / "test_quebrado.py").write_text(FALHANDO)
    vermelho_em(regressao(raiz), "pasta-py", "testes")


def test_skip_e_proibido(base_py: Path, tmp_path: Path) -> None:
    raiz = copia(base_py, tmp_path)
    (raiz / "pasta-py" / "tests" / "test_pulado.py").write_text(
        'import pytest\n\n\n@pytest.mark.skip(reason="x")\ndef test_y() -> None:\n    assert 1 == 2\n'
    )
    r = regressao(raiz)
    assert r.returncode != 0
    assert "skip" in r.stdout.lower()


def test_xfail_que_passa_e_proibido(base_py: Path, tmp_path: Path) -> None:
    raiz = copia(base_py, tmp_path)
    (raiz / "pasta-py" / "tests" / "test_xpass.py").write_text(
        'import pytest\n\n\n@pytest.mark.xfail(reason="x")\ndef test_y() -> None:\n    assert True\n'
    )
    vermelho_em(regressao(raiz), "pasta-py", "testes")


def test_config_da_pasta_nao_enfraquece_pytest(base_py: Path, tmp_path: Path) -> None:
    raiz = copia(base_py, tmp_path)
    py = raiz / "pasta-py"
    acrescentar(
        py / "pyproject.toml",
        '\n[tool.pytest.ini_options]\ntestpaths = ["nada"]\naddopts = "--collect-only -k nenhum"\n',
    )
    (py / "tests" / "test_quebrado.py").write_text(FALHANDO)
    vermelho_em(regressao(raiz), "pasta-py", "testes")


def test_config_da_pasta_nao_desliga_lint(base_py: Path, tmp_path: Path) -> None:
    raiz = copia(base_py, tmp_path)
    py = raiz / "pasta-py"
    acrescentar(py / "pyproject.toml", '\n[tool.ruff]\nexclude = ["tests"]\n')
    acrescentar(py / "pyproject.toml", "\n[tool.ruff.lint]\nselect = []\n")
    (py / "tests" / "test_lint.py").write_text("import os\n\n\ndef test_z() -> None:\n    assert True\n")
    vermelho_em(regressao(raiz), "pasta-py", "ruff")


def test_config_da_pasta_nao_desliga_mypy_strict(base_py: Path, tmp_path: Path) -> None:
    raiz = copia(base_py, tmp_path)
    py = raiz / "pasta-py"
    acrescentar(py / "pyproject.toml", "\n[tool.mypy]\nstrict = false\nignore_errors = true\n")
    (py / "tests" / "test_tipos.py").write_text(
        "def ajuda(x):\n    return x\n\n\ndef test_t() -> None:\n    assert ajuda(1)\n"
    )
    vermelho_em(regressao(raiz), "pasta-py", "mypy")


def test_yaml_invalido_deixa_vermelho_e_nomeia_a_pasta(base_py: Path, tmp_path: Path) -> None:
    raiz = copia(base_py, tmp_path)
    (raiz / "pasta-yaml" / "quebrado.yml").write_text("chave: [sem fechar\n")
    vermelho_em(regressao(raiz), "pasta-yaml", "yaml")


def test_pasta_do_manifesto_ausente_deixa_vermelho(base_py: Path, tmp_path: Path) -> None:
    raiz = copia(base_py, tmp_path)
    with (raiz / "plataforma-infra" / "portoes" / "pastas.txt").open("a") as f:
        f.write("pasta-sumida python\n")
    vermelho_em(regressao(raiz), "pasta-sumida", "pasta ausente")


def test_sem_manifesto_deixa_vermelho(tmp_path: Path) -> None:
    r = regressao(tmp_path)
    assert r.returncode != 0
    assert "manifesto" in r.stdout


# --- Node ---


def test_node_verde_e_depois_vermelho_com_teste_falhando(base_node: Path, tmp_path: Path) -> None:
    raiz = copia(base_node, tmp_path)
    r = regressao(raiz)
    assert r.returncode == 0, r.stdout + r.stderr
    assert aprovados(raiz) == 1
    assert not list((raiz / "pasta-node").glob("portao.*")), "as configs copiadas devem ser removidas"
    (raiz / "pasta-node" / "tests" / "quebrado.test.ts").write_text(NODE_FALHANDO)
    vermelho_em(regressao(raiz), "pasta-node", "testes")


def test_node_skip_e_proibido(base_node: Path, tmp_path: Path) -> None:
    raiz = copia(base_node, tmp_path)
    (raiz / "pasta-node" / "tests" / "pulado.test.ts").write_text(
        'import { expect, it } from "vitest";\n\nit.skip("pulado", () => {\n  expect(1).toBe(2);\n});\n'
    )
    r = regressao(raiz)
    assert r.returncode != 0
    assert "skip" in r.stdout.lower()


def test_node_only_e_proibido(base_node: Path, tmp_path: Path) -> None:
    raiz = copia(base_node, tmp_path)
    (raiz / "pasta-node" / "tests" / "so.test.ts").write_text(
        'import { expect, it } from "vitest";\n\nit.only("so este", () => {\n  expect(1).toBe(1);\n});\n\n'
        'it("falha escondida", () => {\n  expect(1).toBe(2);\n});\n'
    )
    vermelho_em(regressao(raiz), "pasta-node", "testes")


def test_node_config_da_pasta_nao_desliga_eslint(base_node: Path, tmp_path: Path) -> None:
    raiz = copia(base_node, tmp_path)
    n = raiz / "pasta-node"
    (n / "eslint.config.js").write_text('export default [{ ignores: ["**"] }];\n')
    (n / "tests" / "lint.test.ts").write_text(
        'import { expect, it } from "vitest";\n\nconst naoUsado = 1;\n\n'
        'it("ok", () => {\n  expect(1).toBe(1);\n});\n'
    )
    vermelho_em(regressao(raiz), "pasta-node", "eslint")


def test_node_config_da_pasta_nao_desliga_tsc(base_node: Path, tmp_path: Path) -> None:
    raiz = copia(base_node, tmp_path)
    n = raiz / "pasta-node"
    (n / "tsconfig.json").write_text(
        '{"compilerOptions": {"strict": false, "noEmit": true}, "include": []}\n'
    )
    (n / "tests" / "tipo.test.ts").write_text(
        'import { expect, it } from "vitest";\n\nexport const x: number = "texto";\n\n'
        'it("ok", () => {\n  expect(1).toBe(1);\n});\n'
    )
    vermelho_em(regressao(raiz), "pasta-node", "tsc")


def test_node_config_da_pasta_nao_esconde_testes(base_node: Path, tmp_path: Path) -> None:
    raiz = copia(base_node, tmp_path)
    n = raiz / "pasta-node"
    (n / "vitest.config.ts").write_text(
        'import { defineConfig } from "vitest/config";\n\n'
        'export default defineConfig({ test: { include: ["nada/**"], passWithNoTests: true } });\n'
    )
    (n / "tests" / "quebrado.test.ts").write_text(NODE_FALHANDO)
    vermelho_em(regressao(raiz), "pasta-node", "testes")


def test_manifesto_confiavel_vale_sobre_o_da_raiz(base_py: Path, tmp_path: Path) -> None:
    """No CI, o manifesto vem do main (PORTAO_MANIFESTO): tirar uma pasta do manifesto do PR não a esconde."""
    raiz = copia(base_py, tmp_path / "raiz")
    confiavel = tmp_path / "pastas-main.txt"
    confiavel.write_text((raiz / "plataforma-infra" / "portoes" / "pastas.txt").read_text())
    (raiz / "plataforma-infra" / "portoes" / "pastas.txt").write_text("pasta-yaml yaml\n")
    (raiz / "pasta-py" / "tests" / "test_quebrado.py").write_text(FALHANDO)
    env = {k: v for k, v in os.environ.items() if k != "PORTAO_MANIFESTO"}
    env["PORTAO_MANIFESTO"] = str(confiavel)
    r = subprocess.run(
        ["bash", str(SCRIPT), str(raiz)], capture_output=True, text=True, timeout=TEMPO, check=False, env=env
    )
    vermelho_em(r, "pasta-py", "testes")
