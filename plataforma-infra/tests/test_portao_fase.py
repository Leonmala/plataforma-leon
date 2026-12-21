"""Aceite A0.11: o portão de fase só libera a fase N com os aceites da fase N-1 VERIFIED e com evidência."""

from __future__ import annotations

import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "portoes" / "portao-fase.sh"
CABECALHO = "id,estado,evidencia,data\n"


def rodar(fase: str, csv: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT), fase, str(csv)], capture_output=True, text=True, timeout=60, check=False
    )


def registro(tmp_path: Path, linhas: str) -> Path:
    csv = tmp_path / "aceites.csv"
    csv.write_text(CABECALHO + linhas)
    return csv


def test_bloqueia_e_lista_aceite_ainda_claimed(tmp_path: Path) -> None:
    csv = registro(
        tmp_path,
        "A0.1,VERIFIED,https://github.com/x/y/actions/runs/1,2026-12-21\nA0.2,CLAIMED,,\n",
    )
    r = rodar("1", csv)
    assert r.returncode == 1
    assert "BLOQUEADA" in r.stdout
    assert "A0.2" in r.stdout
    assert "A0.1 " not in r.stdout


def test_libera_quando_todos_verified_com_evidencia(tmp_path: Path) -> None:
    csv = registro(
        tmp_path,
        "A0.1,VERIFIED,https://github.com/x/y/actions/runs/1,2026-12-21\n"
        "A0.6b,VERIFIED,evidencias/fase-0-host.txt,2026-12-21\n"
        "A1.1,CLAIMED,,\n",
    )
    r = rodar("1", csv)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "LIBERADA" in r.stdout


def test_verified_sem_evidencia_nao_conta(tmp_path: Path) -> None:
    csv = registro(tmp_path, "A0.1,VERIFIED,,2026-12-21\n")
    r = rodar("1", csv)
    assert r.returncode == 1
    assert "A0.1" in r.stdout


def test_estado_broken_bloqueia(tmp_path: Path) -> None:
    csv = registro(tmp_path, "A0.1,BROKEN,evidencias/x.txt,2026-12-21\n")
    assert rodar("1", csv).returncode == 1


def test_fase_sem_nenhum_aceite_registrado_bloqueia(tmp_path: Path) -> None:
    csv = registro(tmp_path, "A1.1,VERIFIED,evidencias/x.txt,2026-12-21\n")
    r = rodar("1", csv)
    assert r.returncode == 1
    assert "nenhum aceite" in r.stdout


def test_fase_10_nao_confunde_com_fase_1(tmp_path: Path) -> None:
    csv = registro(
        tmp_path,
        "A1.1,VERIFIED,evidencias/x.txt,2026-12-21\nA10.1,CLAIMED,,\n",
    )
    assert rodar("2", csv).returncode == 0


def test_fase_zero_sempre_liberada(tmp_path: Path) -> None:
    csv = registro(tmp_path, "")
    assert rodar("0", csv).returncode == 0


def test_fase_invalida_recusada(tmp_path: Path) -> None:
    csv = registro(tmp_path, "")
    assert rodar("um", csv).returncode == 2
