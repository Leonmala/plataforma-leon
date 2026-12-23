"""Aceite A0.11: o portão de fase só libera a fase N com os aceites da fase N-1 VERIFIED.

Evidência válida (G5/G7): link de um run do CI deste repositório, ou prova de host em `evidencias/host/`.
"""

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
        "A0.1,VERIFIED,https://github.com/Leonmala/plataforma-leon/actions/runs/1,2026-12-21\nA0.2,CLAIMED,,\n",
    )
    r = rodar("1", csv)
    assert r.returncode == 1
    assert "BLOQUEADA" in r.stdout
    assert "A0.2" in r.stdout
    assert "A0.1 " not in r.stdout


def test_libera_quando_todos_verified_com_evidencia(tmp_path: Path) -> None:
    csv = registro(
        tmp_path,
        "A0.1,VERIFIED,https://github.com/Leonmala/plataforma-leon/actions/runs/1,2026-12-21\n"
        "A0.6b,VERIFIED,evidencias/host/fase-0.txt,2026-12-21\n"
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
    csv = registro(
        tmp_path, "A1.1,VERIFIED,https://github.com/Leonmala/plataforma-leon/actions/runs/1,2026-12-21\n"
    )
    r = rodar("1", csv)
    assert r.returncode == 1
    assert "nenhum aceite" in r.stdout


def test_fase_10_nao_confunde_com_fase_1(tmp_path: Path) -> None:
    csv = registro(
        tmp_path,
        "A1.1,VERIFIED,https://github.com/Leonmala/plataforma-leon/actions/runs/1,2026-12-21\nA10.1,CLAIMED,,\n",
    )
    assert rodar("2", csv).returncode == 0


def test_fase_zero_sempre_liberada(tmp_path: Path) -> None:
    csv = registro(tmp_path, "")
    assert rodar("0", csv).returncode == 0


def test_fase_invalida_recusada(tmp_path: Path) -> None:
    csv = registro(tmp_path, "")
    assert rodar("um", csv).returncode == 2


def test_evidencia_escrita_pela_marina_nao_conta(tmp_path: Path) -> None:
    csv = registro(tmp_path, "A0.1,VERIFIED,evidencias/runs/qualquer.txt,2026-12-21\n")
    r = rodar("1", csv)
    assert r.returncode == 1
    assert "A0.1" in r.stdout
    assert "evidência inválida" in r.stdout


def test_link_de_outro_repositorio_nao_conta(tmp_path: Path) -> None:
    csv = registro(tmp_path, "A0.1,VERIFIED,https://github.com/outro/repo/actions/runs/9,2026-12-21\n")
    assert rodar("1", csv).returncode == 1


# --- Estados combinados com o Leon em 2026-12-23 (resposta "aceito ambos") ---
# ACEITO-MARINA: fato do container da Marina, evidência = arquivo versionado em evidencias/marina/.
# DECISAO-LEON: risco aceito ou liberação dada pelo Leon no chat, evidência = arquivo em evidencias/decisoes/.


def repo_com(tmp_path: Path, linhas: str, arquivos: tuple[str, ...] = ()) -> Path:
    """Monta <tmp>/evidencias/aceites.csv; os caminhos de evidência são relativos a <tmp>."""
    (tmp_path / "evidencias").mkdir(exist_ok=True)
    for rel in arquivos:
        alvo = tmp_path / rel
        alvo.parent.mkdir(parents=True, exist_ok=True)
        alvo.write_text("prova\n")
    csv = tmp_path / "evidencias" / "aceites.csv"
    csv.write_text(CABECALHO + linhas)
    return csv


def test_aceito_marina_com_arquivo_existente_libera_e_aparece_no_relatorio(tmp_path: Path) -> None:
    csv = repo_com(
        tmp_path,
        "A0.1,VERIFIED,https://github.com/Leonmala/plataforma-leon/actions/runs/1,2026-12-21\n"
        "A0.3,ACEITO-MARINA,evidencias/marina/a03.txt,2026-12-23\n",
        ("evidencias/marina/a03.txt",),
    )
    r = rodar("1", csv)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "LIBERADA" in r.stdout
    assert "A0.3 (ACEITO-MARINA" in r.stdout


def test_decisao_leon_com_arquivo_existente_libera_e_aparece_no_relatorio(tmp_path: Path) -> None:
    csv = repo_com(
        tmp_path,
        "A0.7,DECISAO-LEON,evidencias/decisoes/2026-12-23-a07.md,2026-12-23\n",
        ("evidencias/decisoes/2026-12-23-a07.md",),
    )
    r = rodar("1", csv)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "A0.7 (DECISAO-LEON" in r.stdout


def test_aceito_marina_com_arquivo_inexistente_bloqueia(tmp_path: Path) -> None:
    csv = repo_com(tmp_path, "A0.3,ACEITO-MARINA,evidencias/marina/sumiu.txt,2026-12-23\n")
    r = rodar("1", csv)
    assert r.returncode == 1
    assert "A0.3" in r.stdout
    assert "arquivo ausente" in r.stdout


def test_decisao_leon_com_arquivo_inexistente_bloqueia(tmp_path: Path) -> None:
    csv = repo_com(tmp_path, "A0.7,DECISAO-LEON,evidencias/decisoes/sumiu.md,2026-12-23\n")
    r = rodar("1", csv)
    assert r.returncode == 1
    assert "arquivo ausente" in r.stdout


def test_estado_novo_exige_a_pasta_certa(tmp_path: Path) -> None:
    # ACEITO-MARINA não vale com arquivo de decisão, e DECISAO-LEON não vale com arquivo da Marina.
    csv = repo_com(
        tmp_path,
        "A0.3,ACEITO-MARINA,evidencias/decisoes/x.md,2026-12-23\n"
        "A0.7,DECISAO-LEON,evidencias/marina/x.txt,2026-12-23\n",
        ("evidencias/decisoes/x.md", "evidencias/marina/x.txt"),
    )
    r = rodar("1", csv)
    assert r.returncode == 1
    assert "A0.3" in r.stdout
    assert "A0.7" in r.stdout
    assert r.stdout.count("evidência inválida") == 2


def test_estado_novo_recusa_subir_de_pasta(tmp_path: Path) -> None:
    csv = repo_com(
        tmp_path,
        "A0.3,ACEITO-MARINA,evidencias/marina/../decisoes/x.md,2026-12-23\n",
        ("evidencias/decisoes/x.md",),
    )
    r = rodar("1", csv)
    assert r.returncode == 1
    assert "evidência inválida" in r.stdout


def test_estado_novo_exige_data(tmp_path: Path) -> None:
    csv = repo_com(
        tmp_path,
        "A0.3,ACEITO-MARINA,evidencias/marina/a03.txt,\nA0.7,DECISAO-LEON,evidencias/decisoes/a07.md,ontem\n",
        ("evidencias/marina/a03.txt", "evidencias/decisoes/a07.md"),
    )
    r = rodar("1", csv)
    assert r.returncode == 1
    assert r.stdout.count("sem data") == 2


def test_verified_continua_recusando_arquivo_da_marina(tmp_path: Path) -> None:
    # O estado novo não afrouxa o VERIFIED: arquivo em evidencias/marina/ só vale como ACEITO-MARINA.
    csv = repo_com(
        tmp_path,
        "A0.3,VERIFIED,evidencias/marina/a03.txt,2026-12-23\n",
        ("evidencias/marina/a03.txt",),
    )
    r = rodar("1", csv)
    assert r.returncode == 1
    assert "evidência inválida" in r.stdout


def test_estado_desconhecido_bloqueia(tmp_path: Path) -> None:
    csv = repo_com(
        tmp_path,
        "A0.3,ACEITO,evidencias/marina/a03.txt,2026-12-23\n",
        ("evidencias/marina/a03.txt",),
    )
    r = rodar("1", csv)
    assert r.returncode == 1
    assert "A0.3 (ACEITO)" in r.stdout


def test_estado_novo_recusa_link_simbolico(tmp_path: Path) -> None:
    fora = tmp_path / "fora.txt"
    fora.write_text("fora do repositório\n")
    csv = repo_com(tmp_path, "A0.3,ACEITO-MARINA,evidencias/marina/link.txt,2026-12-23\n")
    (tmp_path / "evidencias" / "marina").mkdir()
    (tmp_path / "evidencias" / "marina" / "link.txt").symlink_to(fora)
    r = rodar("1", csv)
    assert r.returncode == 1
    assert "arquivo ausente" in r.stdout


# --- Revisão G10 rodada 1 (Gemini 3.1 Pro + DeepSeek V4 Pro) ---


def test_verified_de_host_nao_sobe_de_pasta(tmp_path: Path) -> None:
    # Furo antigo do HOST_RE: "evidencias/host/../marina/x" fazia arquivo da Marina valer como VERIFIED.
    csv = repo_com(
        tmp_path,
        "A0.3,VERIFIED,evidencias/host/../marina/a03.txt,2026-12-23\n",
        ("evidencias/marina/a03.txt",),
    )
    r = rodar("1", csv)
    assert r.returncode == 1
    assert "evidência inválida" in r.stdout


def test_estado_novo_recusa_pasta_intermediaria_que_e_link(tmp_path: Path) -> None:
    fora = tmp_path / "fora"
    fora.mkdir()
    (fora / "a03.txt").write_text("fora do repositório\n")
    csv = repo_com(tmp_path, "A0.3,ACEITO-MARINA,evidencias/marina/a03.txt,2026-12-23\n")
    (tmp_path / "evidencias" / "marina").symlink_to(fora)
    r = rodar("1", csv)
    assert r.returncode == 1
    assert "arquivo ausente" in r.stdout


def test_campo_extra_bloqueia(tmp_path: Path) -> None:
    csv = repo_com(
        tmp_path,
        "A0.3,ACEITO-MARINA,evidencias/marina/a03.txt,2026-12-23,EXTRA\n"
        "A0.1,VERIFIED,https://github.com/Leonmala/plataforma-leon/actions/runs/1,2026-12-21,X\n",
        ("evidencias/marina/a03.txt",),
    )
    r = rodar("1", csv)
    assert r.returncode == 1
    assert r.stdout.count("campo extra") == 2


def test_data_impossivel_bloqueia(tmp_path: Path) -> None:
    csv = repo_com(
        tmp_path,
        "A0.3,ACEITO-MARINA,evidencias/marina/a03.txt,2026-99-99\n"
        "A0.7,DECISAO-LEON,evidencias/decisoes/a07.md,2026-02-30\n",
        ("evidencias/marina/a03.txt", "evidencias/decisoes/a07.md"),
    )
    r = rodar("1", csv)
    assert r.returncode == 1
    assert r.stdout.count("sem data") == 2
