"""Testes do bootstrap verificar/fase-0.sh com binários falsos no PATH (nada de docker/rede reais)."""

from __future__ import annotations

import io
import os
import stat
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path

import pytest

INFRA = Path(__file__).resolve().parents[1]
RAIZ = INFRA.parent
SCRIPT = INFRA / "verificar" / "fase-0.sh"
TAR_URL = "https://exemplo.invalid/repo/tar.gz/main"
CONTEUDO = {
    "plataforma-infra/compose.yaml": "name: falso\n",
    "plataforma-infra/egress/squid.conf": "http_port 3128\n",
    "plataforma-infra/src/verificar_host/__init__.py": "",
    "plataforma-infra/src/verificar_host/fase0.py": "# falso\n",
    "plataforma-broker/Dockerfile": "FROM falso\n",
    "wa-dispositivos/Dockerfile": "FROM falso\n",
}

FALSO_ID = """#!/usr/bin/env bash
echo "${FAKE_UID:-0}"
"""
FALSO_DOCKER = """#!/usr/bin/env bash
echo "docker $*" >> "$CHAMADAS"
case "$*" in
  "volume ls"*) echo outro-volume; [ -z "${FAKE_VOLUME:-}" ] || echo "$FAKE_VOLUME"; exit 0 ;;
  "volume inspect"*) echo "$FAKE_MOUNTPOINT"; exit 0 ;;
  "ps -aq"*) [ -z "${FAKE_BROKER_EXISTE:-}" ] || echo abc123; exit 0 ;;
esac
exit 0
"""
FALSO_CURL = """#!/usr/bin/env bash
echo "curl $*" >> "$CHAMADAS"
saida=""; url=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o) saida="$2"; shift 2 ;;
    -*) shift ;;
    *) url="$1"; shift ;;
  esac
done
if [ "$url" != "$TAR_URL" ]; then echo "url inesperada: $url" >&2; exit 22; fi
cat "$TARBALL"
"""
FALSO_PYTHON = """#!/usr/bin/env bash
if [ "${1:-}" = "-c" ]; then exit "${FAKE_PY_VERSAO_RC:-0}"; fi
{ echo "argv: $*"; echo "PYTHONPATH=${PYTHONPATH:-}"; } >> "$PY_REGISTRO"
exit "${FAKE_PY_RC:-0}"
"""


def _tarball() -> bytes:
    """Imita o codeload do GitHub: tudo dentro de uma pasta de topo `plataforma-leon-main/`."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for caminho, texto in CONTEUDO.items():
            dados = texto.encode()
            info = tarfile.TarInfo(f"plataforma-leon-main/{caminho}")
            info.size = len(dados)
            tar.addfile(info, io.BytesIO(dados))
    return buf.getvalue()


@dataclass
class Ambiente:
    env: dict[str, str]
    chamadas: Path
    py_registro: Path
    destino: Path
    evidencias: Path

    def rodar(self, **extra: str) -> subprocess.CompletedProcess[str]:
        env = {**self.env, **extra}
        return subprocess.run(
            ["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60, check=False
        )

    def chamadas_texto(self) -> str:
        return self.chamadas.read_text() if self.chamadas.exists() else ""

    def argv_python(self) -> str:
        return self.py_registro.read_text() if self.py_registro.exists() else ""


@pytest.fixture
def amb(tmp_path: Path) -> Ambiente:
    binarios = tmp_path / "bin"
    binarios.mkdir()
    for nome, corpo in (
        ("id", FALSO_ID),
        ("docker", FALSO_DOCKER),
        ("curl", FALSO_CURL),
        ("python3", FALSO_PYTHON),
    ):
        arq = binarios / nome
        arq.write_text(corpo)
        arq.chmod(arq.stat().st_mode | stat.S_IXUSR)
    tarball = tmp_path / "repo.tar.gz"
    tarball.write_bytes(_tarball())
    chamadas = tmp_path / "chamadas.txt"
    py_registro = tmp_path / "python.txt"
    destino = tmp_path / "destino"
    evidencias = tmp_path / "evidencias"
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("REINICIAR_DOCKER", "REF", "TAR_URL", "BAIXAR", "RAIZ_REPO")
        and not k.startswith("FAKE_")
    }
    env.update(
        PATH=f"{binarios}:{os.environ['PATH']}",
        CHAMADAS=str(chamadas),
        PY_REGISTRO=str(py_registro),
        TAR_URL=TAR_URL,
        TARBALL=str(tarball),
        DESTINO=str(destino),
        EVIDENCIAS=str(evidencias),
        FAKE_UID="0",
    )
    return Ambiente(env, chamadas, py_registro, destino, evidencias)


def test_sintaxe_bash() -> None:
    r = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True, timeout=30, check=False)
    assert r.returncode == 0, r.stderr


def test_exige_root_e_nao_baixa_nada(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_UID="1000", BAIXAR="1")
    assert r.returncode == 2, r.stdout + r.stderr
    assert "root" in (r.stdout + r.stderr)
    assert "curl" not in amb.chamadas_texto()
    assert amb.argv_python() == ""
    assert not amb.destino.exists()


def test_dentro_do_clone_usa_o_compose_do_clone_sem_baixar(amb: Ambiente) -> None:
    """Depois do MVP o .env (DONO_NUMERO) está no clone: é o compose de lá que sobe, nada é baixado."""
    r = amb.rodar()
    assert r.returncode == 0, r.stdout + r.stderr
    registro = amb.argv_python()
    assert "-m verificar_host.fase0" in registro
    assert f"--compose {INFRA}/compose.yaml" in registro
    assert f"PYTHONPATH={INFRA}/src" in registro
    assert f"--log {amb.evidencias}/fase-0-" in registro
    assert "curl" not in amb.chamadas_texto()
    assert not (amb.destino / "plataforma-infra").exists()
    assert f"docker compose -p plataforma -f {INFRA}/compose.yaml down -v" in r.stdout


def test_raiz_repo_explicita_vence_a_deteccao(amb: Ambiente, tmp_path: Path) -> None:
    outro = tmp_path / "outro-clone"
    (outro / "plataforma-infra").mkdir(parents=True)
    (outro / "plataforma-infra" / "compose.yaml").write_text("name: falso\n")
    r = amb.rodar(RAIZ_REPO=str(outro))
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"--compose {outro}/plataforma-infra/compose.yaml" in amb.argv_python()
    r = amb.rodar(RAIZ_REPO=str(tmp_path / "nao-existe"))
    assert r.returncode == 2 and "compose.yaml" in r.stderr


def test_modo_baixar_extrai_o_repositorio_inteiro_e_chama_o_python(amb: Ambiente) -> None:
    r = amb.rodar(BAIXAR="1")
    assert r.returncode == 0, r.stdout + r.stderr
    for caminho, texto in CONTEUDO.items():
        assert (amb.destino / caminho).read_text() == texto, caminho  # inclui os contextos de build
    assert TAR_URL in amb.chamadas_texto()
    registro = amb.argv_python()
    assert f"--compose {amb.destino}/plataforma-infra/compose.yaml" in registro
    assert f"PYTHONPATH={amb.destino}/plataforma-infra/src" in registro
    assert amb.evidencias.is_dir()


def test_modo_baixar_recusa_subir_broker_ja_implantado_sem_o_env(amb: Ambiente) -> None:
    r = amb.rodar(BAIXAR="1", FAKE_BROKER_EXISTE="1")
    assert r.returncode == 2, r.stdout + r.stderr
    assert "clone" in r.stderr
    assert amb.argv_python() == ""
    infra = amb.destino / "plataforma-infra"
    infra.mkdir(parents=True)
    (infra / ".env").write_text("DONO_NUMERO=1\n")
    r = amb.rodar(BAIXAR="1", FAKE_BROKER_EXISTE="1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (infra / ".env").read_text() == "DONO_NUMERO=1\n", "o .env do host sobrevive à extração"


def test_sem_reiniciar_docker_nao_passa_a_flag(amb: Ambiente) -> None:
    amb.rodar()
    assert "--reiniciar-docker" not in amb.argv_python()
    amb.py_registro.unlink()
    amb.rodar(REINICIAR_DOCKER="0")
    assert "--reiniciar-docker" not in amb.argv_python()


def test_com_reiniciar_docker_passa_a_flag(amb: Ambiente) -> None:
    amb.rodar(REINICIAR_DOCKER="1")
    assert "--reiniciar-docker" in amb.argv_python()


def test_devolve_o_rc_do_python_e_mostra_log_e_rollback(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_PY_RC="1")
    assert r.returncode == 1
    assert f"{amb.evidencias}/fase-0-" in r.stdout
    assert "down -v" in r.stdout


def test_python_antigo_aborta(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_PY_VERSAO_RC="1")
    assert r.returncode == 2, r.stdout + r.stderr
    assert "python" in (r.stdout + r.stderr).lower()
    assert amb.argv_python() == ""


def test_evidencias_vao_para_o_volume_hermes_workspace(amb: Ambiente, tmp_path: Path) -> None:
    ponto = tmp_path / "vol" / "_data"
    ponto.mkdir(parents=True)
    env = {k: v for k, v in amb.env.items() if k != "EVIDENCIAS"}
    amb_sem = Ambiente(env, amb.chamadas, amb.py_registro, amb.destino, amb.evidencias)
    r = amb_sem.rodar(FAKE_VOLUME="projeto_hermes-workspace", FAKE_MOUNTPOINT=str(ponto))
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"--log {ponto}/evidencias-host/fase-0-" in amb.argv_python()
    assert (ponto / "evidencias-host").is_dir()


def test_sem_volume_hermes_usa_pasta_do_destino(amb: Ambiente) -> None:
    env = {k: v for k, v in amb.env.items() if k != "EVIDENCIAS"}
    amb_sem = Ambiente(env, amb.chamadas, amb.py_registro, amb.destino, amb.evidencias)
    r = amb_sem.rodar()
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"--log {amb.destino}/evidencias/fase-0-" in amb.argv_python()


def test_cabecalho_documenta_uso_aviso_e_rollback() -> None:
    topo = "\n".join(SCRIPT.read_text().splitlines()[:40])
    assert (
        "curl -fsSL https://raw.githubusercontent.com/Leonmala/plataforma-leon/main/"
        "plataforma-infra/verificar/fase-0.sh | bash"
    ) in topo
    assert "bash plataforma-infra/verificar/fase-0.sh" in topo  # uso a partir do clone
    assert "REINICIAR_DOCKER=1" in topo
    assert "derruba TODOS os containers" in topo
    assert "down -v" in topo
