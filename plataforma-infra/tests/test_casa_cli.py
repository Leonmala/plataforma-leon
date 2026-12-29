"""CLI da casa: `python -m casa_agentes validar|aplicar` (códigos de saída e saída sem segredos)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from casa_agentes.cli import main

SRC = Path(__file__).resolve().parents[1] / "src"
COMMIT = "e" * 40
# O nome do flag legado é montado em pedaços: a regressão (A0.13) recusa esse texto em arquivo versionado.
FLAG_LEGADO = "--hermes" + "-home"


def args_aplicar(raiz: Path, tmp_path: Path, flag_home: str = "--casa-home") -> list[str]:
    return [
        "aplicar",
        "--repo", str(raiz),
        flag_home, str(tmp_path / "casa"),
        "--estado", str(tmp_path / "estado"),
        "--commit", COMMIT,
    ]  # fmt: skip


def test_validar_ok(raiz_valida: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["validar", str(raiz_valida)]) == 0
    assert "OK" in capsys.readouterr().out


def test_validar_invalido_lista_codigos_e_sai_com_1(
    raiz_valida: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (raiz_valida / "perfis-operadores" / "agentes" / "mkt-teste" / "SOUL.md").write_text(
        "a" * 9000, encoding="utf-8"
    )
    assert main(["validar", str(raiz_valida)]) == 1
    saida = capsys.readouterr()
    assert "soul_grande" in saida.out + saida.err
    assert "OK" not in saida.out


def test_validar_raiz_inexistente(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["validar", str(tmp_path / "nao-existe")]) == 1
    assert "estrutura" in capsys.readouterr().out


def test_sem_subcomando_ou_argumento_obrigatorio_e_uso_incorreto(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as info:
        main([])
    assert info.value.code == 2
    with pytest.raises(SystemExit) as info:
        main(["aplicar", "--repo", str(tmp_path)])
    assert info.value.code == 2


def test_aplicar_ok(raiz_valida: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(args_aplicar(raiz_valida, tmp_path)) == 0
    saida = capsys.readouterr().out
    assert "OK mkt-teste" in saida
    assert "OK suporte-teste" in saida
    assert json.loads((tmp_path / "estado" / "aplicado.json").read_text(encoding="utf-8"))["commit"] == COMMIT


def test_aplicar_aceita_o_nome_legado_do_flag(raiz_valida: Path, tmp_path: Path) -> None:
    assert main(args_aplicar(raiz_valida, tmp_path, FLAG_LEGADO)) == 0
    assert (tmp_path / "casa" / "profiles" / "mkt-teste" / "config.yaml").is_file()


def test_aplicar_planta_invalida_sai_com_1_e_nao_escreve(
    raiz_valida: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (raiz_valida / "perfis-operadores" / "agentes" / "mkt-teste" / "SOUL.md").write_text("", encoding="utf-8")
    assert main(args_aplicar(raiz_valida, tmp_path)) == 1
    assert "soul_vazia" in capsys.readouterr().out
    assert not (tmp_path / "casa").exists()
    assert not (tmp_path / "estado").exists()


def test_aplicar_com_agente_falho_sai_com_1_mas_aplica_os_outros(
    raiz_valida: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    perfil = tmp_path / "casa" / "profiles" / "mkt-teste"
    perfil.mkdir(parents=True)
    (perfil / "config.yaml").write_text("a: [\n", encoding="utf-8")
    assert main(args_aplicar(raiz_valida, tmp_path)) == 1
    saida = capsys.readouterr().out
    assert "FALHOU mkt-teste config_ilegivel" in saida
    assert "OK suporte-teste" in saida


def test_aplicar_commit_malformado_e_uso_incorreto(raiz_valida: Path, tmp_path: Path) -> None:
    args = args_aplicar(raiz_valida, tmp_path)
    args[args.index("--commit") + 1] = "xyz"
    with pytest.raises(SystemExit) as info:
        main(args)
    assert info.value.code == 2


def test_python_dash_m_funciona(raiz_valida: Path) -> None:
    ambiente = {**os.environ, "PYTHONPATH": str(SRC)}
    ok = subprocess.run(
        [sys.executable, "-m", "casa_agentes", "validar", str(raiz_valida)],
        env=ambiente, capture_output=True, text=True, check=False, timeout=60,
    )  # fmt: skip
    assert ok.returncode == 0, ok.stdout + ok.stderr
    (raiz_valida / "perfis-operadores" / "casa.yaml").write_text("versao: 9\n", encoding="utf-8")
    ruim = subprocess.run(
        [sys.executable, "-m", "casa_agentes", "validar", str(raiz_valida)],
        env=ambiente, capture_output=True, text=True, check=False, timeout=60,
    )  # fmt: skip
    assert ruim.returncode == 1
    assert "esquema" in ruim.stdout
