"""Testes de verificar/wa-mvp.sh (prova no host depois do deploy do MVP) com `docker` falso no PATH.

O falso responde conforme um "mundo" por variáveis de ambiente (quem alcança quem).
A prova real só roda no host.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

INFRA = Path(__file__).resolve().parents[1]
SCRIPT = INFRA / "verificar" / "wa-mvp.sh"

FALSO_DOCKER = r"""#!/usr/bin/env bash
echo "docker $*" >> "$CHAMADAS"
ALCANCA_PADRAO="ct-broker|10.231.10.2|8700,ct-broker|10.231.11.2|8701,ct-arq|10.231.11.2|8701"
alcanca="${FAKE_ALCANCA-$ALCANCA_PADRAO}"
case "$1" in
  compose)
    # compose -p plataforma -f X ps -q <serviço>
    case "${@: -1}" in
      broker) [ -n "${FAKE_SEM_BROKER:-}" ] || echo ct-broker ;;
      arquivador) echo ct-arq ;;
    esac
    exit 0 ;;
  inspect)
    [ "$2" = "-f" ] || exit 90
    case "$3" in
      "{{.State.Running}}") [ -z "${FAKE_SEM_HERMES:-}" ] || exit 1; echo true; exit 0 ;;
      *HostConfig.ReadonlyRootfs*)
        uid=10001; [ "$4" = ct-arq ] && uid=10003
        echo "${FAKE_RO:-true}|[ALL]|[]|[no-new-privileges:true]|${FAKE_PIDS:-128}|$uid:$uid|\
${FAKE_PORTAS:-0}|false|plataforma_net-mcp"
        exit 0 ;;
      *Mounts*) echo "volume:/dados tmpfs:/tmp ${FAKE_BIND:-}"; exit 0 ;;
    esac
    exit 91 ;;
  exec)
    ct="$2"; shift 2
    ferr="$1"; shift
    case "$ferr" in
      python3)
        shift 2  # -c CODIGO
        if [ "$1" = "${1#http://}" ]; then
          chave="$ct|$1|$2"
          case ",$alcanca," in *",$chave,"*) exit 0 ;; esac
          exit 1
        fi
        [ -z "${FAKE_SEM_PYTHON:-}" ] || exit 127
        echo "${FAKE_CODIGO_MCP:-401}"; exit 0 ;;
      node)
        shift 2
        if [ $# -eq 1 ]; then  # CONNECT pelo proxy
          case "$1" in
            web.whatsapp.com) echo "${FAKE_PROXY_WA:-200}" ;;
            *) echo "${FAKE_PROXY_EX:-403}" ;;
          esac
          exit 0
        fi
        chave="$ct|$1|$2"
        case ",$alcanca," in *",$chave,"*) exit 0 ;; esac
        exit 1 ;;
      stat) echo "${FAKE_STAT-600 10003}"; exit 0 ;;
    esac
    exit 92 ;;
esac
exit 93
"""
FALSO_ID = r"""#!/usr/bin/env bash
echo "${FAKE_UID:-0}"
"""

ALCANCA_BASE = [
    "ct-broker|10.231.10.2|8700",
    "ct-broker|10.231.11.2|8701",
    "ct-arq|10.231.11.2|8701",
]


@dataclass
class Ambiente:
    env: dict[str, str]
    chamadas: Path

    def rodar(self, **extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(SCRIPT)],
            env={**self.env, **extra},
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            stdin=subprocess.DEVNULL,
        )

    def alcanca(self, *extra: str) -> str:
        return ",".join([*ALCANCA_BASE, *extra])


@pytest.fixture
def amb(tmp_path: Path) -> Ambiente:
    binarios = tmp_path / "bin"
    binarios.mkdir()
    for nome, corpo in (("docker", FALSO_DOCKER), ("id", FALSO_ID)):
        arq = binarios / nome
        arq.write_text(corpo)
        arq.chmod(arq.stat().st_mode | stat.S_IXUSR)
    chamadas = tmp_path / "chamadas.txt"
    env = {k: v for k, v in os.environ.items() if not k.startswith("FAKE_")}
    env.update(PATH=f"{binarios}:{os.environ['PATH']}", CHAMADAS=str(chamadas))
    return Ambiente(env, chamadas)


def test_sintaxe_e_shellcheck_quando_instalado() -> None:
    r = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True, timeout=30, check=False)
    assert r.returncode == 0, r.stderr
    assert os.access(SCRIPT, os.X_OK)
    exe = shutil.which("shellcheck")
    if exe is not None:
        sc = subprocess.run(
            [exe, "-S", "warning", str(SCRIPT)], capture_output=True, text=True, timeout=60, check=False
        )
        assert sc.returncode == 0, sc.stdout


def test_tudo_certo(amb: Ambiente) -> None:
    r = amb.rodar()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "RESULTADO: tudo OK" in r.stdout
    assert "FALHOU" not in r.stdout
    assert "401 sem token" in r.stdout and "NÃO conecta (esperado)" in r.stdout


def test_so_le_nunca_muda_nada(amb: Ambiente) -> None:
    amb.rodar()
    # o código de sonda vai como argumento e ocupa várias linhas: só valem as linhas "docker ..."
    linhas = [ln for ln in amb.chamadas.read_text().splitlines() if ln.startswith("docker ")]
    assert linhas
    for ln in linhas:
        assert ln.split()[1] in ("exec", "inspect", "compose"), ln
        if ln.split()[1] == "compose":
            assert " ps -q " in ln, ln
    assert not any("cat" in ln.split() and "ingest-token" in ln for ln in linhas), (
        "nunca lê o conteúdo do token"
    )


@pytest.mark.parametrize("quebra", ["FAKE_SEM_HERMES", "FAKE_SEM_BROKER"])
def test_sem_container_aborta_com_rc_2(amb: Ambiente, quebra: str) -> None:
    r = amb.rodar(**{quebra: "1"})
    assert r.returncode == 2, r.stdout + r.stderr
    assert "ERRO" in r.stderr


def test_exige_root(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_UID="1000")
    assert r.returncode == 2 and "root" in r.stderr


def test_hermes_alcanca_o_ingest_falha(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_ALCANCA=amb.alcanca("hermes-agent|10.231.11.2|8701"))
    assert r.returncode == 1, r.stdout
    assert any(ln.startswith("FALHOU") and "ingest" in ln for ln in r.stdout.splitlines())


def test_hermes_alcanca_a_8701_no_ip_da_mcp_falha(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_ALCANCA=amb.alcanca("hermes-agent|10.231.10.2|8701"))
    assert r.returncode == 1 and "8701 no IP da MCP" in r.stdout


def test_mcp_sem_401_falha(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_CODIGO_MCP="200")
    assert r.returncode == 1 and "esperado 401" in r.stdout


def test_sem_python_no_hermes_nao_vira_falso_ok(amb: Ambiente) -> None:
    """Sem a sonda positiva (401) as negativas valeriam por acaso: o 401 tem que falhar."""
    r = amb.rodar(FAKE_SEM_PYTHON="1")
    assert r.returncode == 1 and "esperado 401" in r.stdout


def test_broker_escutando_no_ip_errado_falha(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_ALCANCA=amb.alcanca("ct-broker|10.231.10.2|8701"))
    assert r.returncode == 1 and "broker 10.231.10.2:8701" in r.stdout
    r = amb.rodar(FAKE_ALCANCA=amb.alcanca("ct-broker|127.0.0.1|8700"))
    assert r.returncode == 1 and "127.0.0.1:8700" in r.stdout


def test_broker_que_nao_escuta_falha_por_controle_positivo(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_ALCANCA="ct-arq|10.231.11.2|8701")
    assert r.returncode == 1
    assert any(ln.startswith("FALHOU") and "broker 10.231.10.2:8700" in ln for ln in r.stdout.splitlines())


def test_arquivador_alcanca_a_8700_falha(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_ALCANCA=amb.alcanca("ct-arq|10.231.10.2|8700"))
    assert r.returncode == 1
    assert any(
        ln.startswith("FALHOU") and "arquivador -> broker 10.231.10.2:8700" in ln
        for ln in r.stdout.splitlines()
    )


def test_arquivador_com_internet_direta_falha(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_ALCANCA=amb.alcanca("ct-arq|1.1.1.1|443"))
    assert r.returncode == 1 and "internet direta" in r.stdout


@pytest.mark.parametrize(
    ("var", "valor", "trecho"),
    [
        ("FAKE_PROXY_WA", "403", "web.whatsapp.com"),
        ("FAKE_PROXY_EX", "200", "example.com"),
    ],
)
def test_proxy_deve_liberar_so_o_whatsapp(amb: Ambiente, var: str, valor: str, trecho: str) -> None:
    r = amb.rodar(**{var: valor})
    assert r.returncode == 1
    assert any(ln.startswith("FALHOU") and trecho in ln for ln in r.stdout.splitlines())


def test_token_de_ingest_com_modo_ou_dono_errado_falha(amb: Ambiente) -> None:
    for valor in ("644 10003", "600 0", ""):
        r = amb.rodar(FAKE_STAT=valor)
        assert r.returncode == 1 and "ingest-token" in r.stdout, valor


@pytest.mark.parametrize(
    ("var", "valor", "trecho"),
    [
        ("FAKE_RO", "false", "raiz gravável"),
        ("FAKE_PIDS", "0", "pids_limit"),
        ("FAKE_PORTAS", "1", "portas publicadas"),
        ("FAKE_BIND", "bind:/var/run/docker.sock", "docker.sock"),
    ],
)
def test_endurecimento_quebrado_falha(amb: Ambiente, var: str, valor: str, trecho: str) -> None:
    r = amb.rodar(**{var: valor})
    assert r.returncode == 1
    assert any(ln.startswith("FALHOU") and trecho in ln for ln in r.stdout.splitlines()), r.stdout
