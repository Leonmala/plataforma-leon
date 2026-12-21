"""Aceite A0.10 (e parte do A0.15): a regressão detecta quebra, nomeia a pasta e não se deixa enganar.

Cada teste monta uma raiz falsa em tmp_path com o próprio manifesto `plataforma-infra/portoes/pastas.txt`
e roda o `regressao.sh` real contra ela. A raiz falsa não contém testes de infra, então não há recursão.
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

[tool.mypy]
strict = true
files = ["tests"]

[tool.pytest.ini_options]
testpaths = ["tests"]
"""

TESTE_OK = """\
def test_um() -> None:
    assert 1 + 1 == 2


def test_dois() -> None:
    assert "a".upper() == "A"
"""

PACKAGE_JSON = {
    "name": "fixture-node",
    "private": True,
    "type": "module",
    "devDependencies": {
        "@eslint/js": "^9",
        "eslint": "^9",
        "typescript": "^5",
        "typescript-eslint": "^8",
        "vitest": "^3",
    },
}

ESLINT = """\
import js from "@eslint/js";
import tseslint from "typescript-eslint";

export default tseslint.config(js.configs.recommended, ...tseslint.configs.recommended, {
  ignores: ["node_modules/"],
});
"""

TSCONFIG = {
    "compilerOptions": {
        "target": "ES2022",
        "module": "NodeNext",
        "moduleResolution": "NodeNext",
        "strict": True,
        "noEmit": True,
        "skipLibCheck": True,
    },
    "include": ["tests"],
}

TESTE_NODE_OK = """\
import { expect, it } from "vitest";

it("soma", () => {
  expect(1 + 1).toBe(2);
});
"""


def sh(args: list[str], cwd: Path) -> None:
    subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True, timeout=TEMPO)


def montar(raiz: Path, *, python: bool = True, yaml: bool = True, node: bool = False) -> Path:
    manifesto = []
    if python:
        p = raiz / "pasta-py"
        (p / "tests").mkdir(parents=True)
        (p / "pyproject.toml").write_text(PYPROJECT)
        (p / "tests" / "test_ok.py").write_text(TESTE_OK)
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
        (n / "eslint.config.js").write_text(ESLINT)
        (n / "tsconfig.json").write_text(json.dumps(TSCONFIG, indent=2))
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
        env=dict(os.environ),
    )


def aprovados(raiz: Path) -> int:
    return int((raiz / ".regressao" / "aprovados.txt").read_text().strip())


@pytest.fixture(scope="module")
def base_py(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return montar(tmp_path_factory.mktemp("base"))


def copia(base: Path, destino: Path) -> Path:
    subprocess.run(["cp", "-a", f"{base}/.", str(destino)], check=True)
    return destino


def test_verde_quando_tudo_passa_e_conta_aprovados(base_py: Path, tmp_path: Path) -> None:
    raiz = copia(base_py, tmp_path)
    r = regressao(raiz)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "REGRESSAO VERDE" in r.stdout
    assert aprovados(raiz) == 2


def test_teste_falhando_deixa_vermelho_e_nomeia_a_pasta(base_py: Path, tmp_path: Path) -> None:
    raiz = copia(base_py, tmp_path)
    (raiz / "pasta-py" / "tests" / "test_quebrado.py").write_text("def test_x() -> None:\n    assert False\n")
    r = regressao(raiz)
    assert r.returncode != 0
    assert "REGRESSAO VERMELHA" in r.stdout
    assert "pasta-py" in r.stdout


def test_skip_e_proibido(base_py: Path, tmp_path: Path) -> None:
    raiz = copia(base_py, tmp_path)
    (raiz / "pasta-py" / "tests" / "test_pulado.py").write_text(
        "import pytest\n\n\n@pytest.mark.skip(reason='x')\ndef test_y() -> None:\n    assert False\n"
    )
    r = regressao(raiz)
    assert r.returncode != 0
    assert "skip" in r.stdout.lower()


def test_addopts_no_pyproject_nao_engana(base_py: Path, tmp_path: Path) -> None:
    raiz = copia(base_py, tmp_path)
    py = raiz / "pasta-py"
    (py / "pyproject.toml").write_text(
        PYPROJECT.replace('testpaths = ["tests"]', 'testpaths = ["tests"]\naddopts = "--collect-only"')
    )
    (py / "tests" / "test_quebrado.py").write_text("def test_x() -> None:\n    assert False\n")
    r = regressao(raiz)
    assert r.returncode != 0
    assert "pasta-py" in r.stdout


def test_erro_de_lint_deixa_vermelho(base_py: Path, tmp_path: Path) -> None:
    raiz = copia(base_py, tmp_path)
    (raiz / "pasta-py" / "tests" / "test_lint.py").write_text(
        "import os\n\n\ndef test_z() -> None:\n    assert True\n"
    )
    r = regressao(raiz)
    assert r.returncode != 0
    assert "pasta-py" in r.stdout


def test_yaml_invalido_deixa_vermelho_e_nomeia_a_pasta(base_py: Path, tmp_path: Path) -> None:
    raiz = copia(base_py, tmp_path)
    (raiz / "pasta-yaml" / "quebrado.yml").write_text("chave: [sem fechar\n")
    r = regressao(raiz)
    assert r.returncode != 0
    assert "pasta-yaml" in r.stdout


def test_pasta_do_manifesto_ausente_deixa_vermelho(base_py: Path, tmp_path: Path) -> None:
    raiz = copia(base_py, tmp_path)
    with (raiz / "plataforma-infra" / "portoes" / "pastas.txt").open("a") as f:
        f.write("pasta-sumida python\n")
    r = regressao(raiz)
    assert r.returncode != 0
    assert "pasta-sumida" in r.stdout


def test_sem_manifesto_deixa_vermelho(tmp_path: Path) -> None:
    r = regressao(tmp_path)
    assert r.returncode != 0
    assert "manifesto" in r.stdout


def test_node_verde_e_depois_vermelho_com_teste_falhando(tmp_path: Path) -> None:
    raiz = montar(tmp_path, python=False, yaml=False, node=True)
    r = regressao(raiz)
    assert r.returncode == 0, r.stdout + r.stderr
    assert aprovados(raiz) == 1
    (raiz / "pasta-node" / "tests" / "quebrado.test.ts").write_text(
        'import { expect, it } from "vitest";\n\nit("falha", () => {\n  expect(1).toBe(2);\n});\n'
    )
    r = regressao(raiz)
    assert r.returncode != 0
    assert "pasta-node" in r.stdout


def test_node_skip_e_proibido(tmp_path: Path) -> None:
    raiz = montar(tmp_path, python=False, yaml=False, node=True)
    (raiz / "pasta-node" / "tests" / "pulado.test.ts").write_text(
        'import { expect, it } from "vitest";\n\nit.skip("pulado", () => {\n  expect(1).toBe(2);\n});\n'
    )
    r = regressao(raiz)
    assert r.returncode != 0
    assert "skip" in r.stdout.lower()
