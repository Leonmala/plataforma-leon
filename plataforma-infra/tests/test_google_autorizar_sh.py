"""Testes do deploy/google-autorizar.sh com `docker` falso no PATH (nada de docker nem rede reais).

O docker falso registra cada chamada, EXECUTA de verdade o `sh -c` mandado ao container descartável (com /d
apontando para uma pasta de teste e chown falso) e responde ao `exec` do broker. Cliente OAuth, URL e código
aqui são inventados.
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
SCRIPT = INFRA / "deploy" / "google-autorizar.sh"
SCRIPT_REL = Path("plataforma-infra") / "deploy" / "google-autorizar.sh"
SEGREDO_CLIENTE = "SENTINELA-SEGREDO-DO-CLIENTE-NUNCA-NA-TELA"
CLIENTE_JSON = (
    '{"installed": {"client_id": "id-falso.apps.exemplo", "client_secret": "' + SEGREDO_CLIENTE + '", '
    '"redirect_uris": ["http://localhost"]}}'
)
URL_FAKE = "https://accounts.google.com/o/oauth2/v2/auth?client_id=id-falso&state=ESTADO123"
RETORNO = "http://localhost/?state=ESTADO123&code=4%2FSENTINELA-CODIGO&scope=x"

FALSO_DOCKER = r"""#!/usr/bin/env bash
echo "docker $*" >> "$CHAMADAS"
BINFAKE="$(cd "$(dirname "$0")" && pwd)"
if [ "$1" = compose ]; then
  if [ "${2:-}" = version ]; then echo "${FAKE_COMPOSE_VERSAO:-2.29.7}"; exit 0; fi
  shift 7
  sub="$1"
  shift
  case "$sub" in
    up)
      case " $* " in *" broker "*) exit "${FAKE_UP_BROKER_RC:-0}" ;; esac
      exit 0 ;;
    logs) echo "broker: erro de partida"; exit 0 ;;
    ps) [ -z "${FAKE_SEM_BROKER:-}" ] && echo cid-broker; exit 0 ;;
    exec)
      case "$*" in
        *"google url"*) echo "$FAKE_URL"; exit "${FAKE_URL_RC:-0}" ;;
        *"google codigo"*)
          cat > "$ESTADO/stdin-codigo"
          if [ "${FAKE_CODIGO_RC:-0}" -ne 0 ]; then
            echo "erro: o state não confere" >&2
            exit "$FAKE_CODIGO_RC"
          fi
          echo "OK: Gmail autorizado (leitura e envio; hoje só leitura é usada) para dona@exemplo.com"
          exit 0 ;;
      esac ;;
  esac
  echo "compose não previsto: $sub $*" >&2
  exit 99
fi
case "$1 ${2:-}" in
  "volume inspect") exit "${FAKE_VOLUME_RC:-0}" ;;
  "run --rm")
    vol=""
    for a in "$@"; do case "$a" in *:/d) vol="${a%:/d}" ;; esac; done
    n=1
    while [ -e "$ESTADO/run-$n.sh" ]; do n=$((n + 1)); done
    mkdir -p "$ESTADO/vol/$vol"
    printf '%s' "${@: -1}" | sed -E "s#/d([^a-zA-Z0-9_]|\$)#$ESTADO/vol/$vol\\1#g" > "$ESTADO/run-$n.sh"
    PATH="$BINFAKE:$PATH" sh "$ESTADO/run-$n.sh"
    exit $? ;;
esac
echo "docker não previsto: $*" >&2
exit 99
"""
FALSO_CHOWN = r"""#!/usr/bin/env bash
echo "chown $*" >> "$CHAMADAS"
"""
FALSO_ID = r"""#!/usr/bin/env bash
echo "${FAKE_UID:-0}"
"""


@dataclass
class Ambiente:
    raiz: Path
    estado: Path
    chamadas: Path
    env: dict[str, str]
    cliente: Path

    @property
    def script(self) -> Path:
        return self.raiz / SCRIPT_REL

    def executar(self, argv: list[str], **extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(self.script), *argv],
            env={**self.env, **extra},
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            stdin=subprocess.DEVNULL,
        )

    def linhas(self) -> list[str]:
        return self.chamadas.read_text().splitlines() if self.chamadas.exists() else []

    def indice(self, trecho: str, apos: int = -1) -> int:
        for i, ln in enumerate(self.linhas()):
            if i > apos and trecho in ln:
                return i
        raise AssertionError(f"chamada não encontrada: {trecho!r}\n" + "\n".join(self.linhas()))

    def volume(self) -> Path:
        return self.estado / "vol" / "plataforma_broker-dados"


@pytest.fixture
def amb(tmp_path: Path) -> Ambiente:
    raiz = tmp_path / "repo"
    infra = raiz / "plataforma-infra"
    (infra / "deploy").mkdir(parents=True)
    shutil.copy(INFRA / "compose.yaml", infra / "compose.yaml")
    shutil.copy(SCRIPT, infra / "deploy" / "google-autorizar.sh")
    shutil.copytree(INFRA / "deploy" / "politicas", infra / "deploy" / "politicas")
    binarios = tmp_path / "bin"
    binarios.mkdir()
    for nome, corpo in (("docker", FALSO_DOCKER), ("chown", FALSO_CHOWN), ("id", FALSO_ID)):
        arq = binarios / nome
        arq.write_text(corpo)
        arq.chmod(arq.stat().st_mode | stat.S_IXUSR)
    estado = tmp_path / "estado"
    estado.mkdir()
    chamadas = tmp_path / "chamadas.txt"
    cliente = tmp_path / "client_secret_baixado.json"
    cliente.write_text(CLIENTE_JSON)
    env = {k: v for k, v in os.environ.items() if not k.startswith("FAKE_")}
    env.update(
        PATH=f"{binarios}:{os.environ['PATH']}", CHAMADAS=str(chamadas), ESTADO=str(estado), FAKE_URL=URL_FAKE
    )
    return Ambiente(raiz, estado, chamadas, env, cliente)


def saida(r: subprocess.CompletedProcess[str]) -> str:
    return r.stdout + r.stderr


# --- estática ----------------------------------------------------------------------------------------------
def test_sintaxe_executavel_e_set_euo_pipefail() -> None:
    r = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True, timeout=30, check=False)
    assert r.returncode == 0, r.stderr
    assert os.access(SCRIPT, os.X_OK)
    assert "set -euo pipefail" in SCRIPT.read_text()


def test_shellcheck_quando_instalado() -> None:
    exe = shutil.which("shellcheck")
    if exe is None:
        return
    r = subprocess.run(
        [exe, "-S", "warning", str(SCRIPT)], capture_output=True, text=True, timeout=60, check=False
    )
    assert r.returncode == 0, r.stdout


def test_script_sem_xtrace_e_sem_caminhos_do_hermes() -> None:
    texto = SCRIPT.read_text()
    codigo = "\n".join(ln for ln in texto.splitlines() if not ln.lstrip().startswith("#"))
    assert "set -x" not in codigo and "xtrace" not in codigo
    assert "token.json" not in codigo  # o script nunca toca no token


# --- argumentos --------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "argv", [[], ["a", "b"], ["--codigo"], ["--codigo", ""], ["--codigo", "x", "y"], ["--outra"]]
)
def test_uso_invalido_da_rc_2_sem_tocar_em_nada(amb: Ambiente, argv: list[str]) -> None:
    r = amb.executar(argv)
    assert r.returncode == 2, saida(r)
    assert "uso:" in r.stderr
    assert amb.linhas() == []


@pytest.mark.parametrize(
    "conteudo",
    [
        "",
        "isto não é json de cliente nenhum, mas tem tamanho",
        '{"web": {"client_id": "x", "client_secret": "y"}}',
    ],
)
def test_cliente_invalido_aborta_sem_docker(amb: Ambiente, conteudo: str) -> None:
    amb.cliente.write_text(conteudo)
    r = amb.executar([str(amb.cliente)])
    assert r.returncode == 1, saida(r)
    assert amb.linhas() == []
    assert SEGREDO_CLIENTE not in saida(r)


def test_cliente_inexistente_ou_grande_demais(amb: Ambiente, tmp_path: Path) -> None:
    assert amb.executar([str(tmp_path / "nao-existe.json")]).returncode == 1
    amb.cliente.write_text(CLIENTE_JSON + " " * 70_000)
    assert amb.executar([str(amb.cliente)]).returncode == 1
    assert amb.linhas() == []


def test_exige_root(amb: Ambiente) -> None:
    r = amb.executar([str(amb.cliente)], FAKE_UID="1000")
    assert r.returncode == 1 and "root" in r.stderr
    assert not any("docker run" in ln or " up " in ln for ln in amb.linhas())
    r = amb.executar(["--codigo", RETORNO], FAKE_UID="1000")
    assert r.returncode == 1 and "root" in r.stderr


def test_compose_antigo_aborta(amb: Ambiente) -> None:
    r = amb.executar([str(amb.cliente)], FAKE_COMPOSE_VERSAO="2.19.0")
    assert r.returncode == 1 and "2.20" in r.stderr


def test_volume_do_broker_inexistente_manda_rodar_o_wa_mvp(amb: Ambiente) -> None:
    r = amb.executar([str(amb.cliente)], FAKE_VOLUME_RC="1")
    assert r.returncode == 1 and "wa-mvp.sh" in r.stderr
    assert not any(ln.startswith("docker run") for ln in amb.linhas())


# --- fluxo 1: cliente.json -> URL --------------------------------------------------------------------------
def test_copia_cliente_no_volume_com_dono_e_modo_certos(amb: Ambiente) -> None:
    r = amb.executar([str(amb.cliente)])
    assert r.returncode == 0, saida(r)
    destino = amb.volume() / "google" / "cliente.json"
    assert destino.read_text() == CLIENTE_JSON
    assert stat.S_IMODE(destino.stat().st_mode) == 0o600
    assert stat.S_IMODE((amb.volume() / "google").stat().st_mode) == 0o700
    assert not list((amb.volume() / "google").glob("*.novo"))
    assert any("chown 10001:10001" in ln and "/google" in ln for ln in amb.linhas())
    docker_run = [ln for ln in amb.linhas() if ln.startswith("docker run")]
    assert docker_run and all("--network none" in ln and "--read-only" in ln for ln in docker_run)
    assert all("--cap-drop ALL" in ln and "no-new-privileges" in ln for ln in docker_run)


def test_cliente_nunca_aparece_na_tela_nem_nas_chamadas(amb: Ambiente) -> None:
    r = amb.executar([str(amb.cliente)])
    assert r.returncode == 0, saida(r)
    assert SEGREDO_CLIENTE not in saida(r)
    assert SEGREDO_CLIENTE not in "\n".join(amb.linhas())


def test_recopia_a_politica_sobe_broker_e_mostra_a_url_nessa_ordem(amb: Ambiente) -> None:
    r = amb.executar([str(amb.cliente)])
    assert r.returncode == 0, saida(r)
    politica = amb.volume() / "politicas" / "mkt-powerdente.yaml"
    assert politica.read_text() == (INFRA / "deploy" / "politicas" / "mkt-powerdente.yaml").read_text()
    assert "mail_search" in politica.read_text() and "powerdent.com.br" in politica.read_text()
    i_cliente = amb.indice("docker run")
    i_politica = amb.indice("docker run", i_cliente)
    i_up = amb.indice("--build --force-recreate --wait", i_politica)
    amb.indice("up -d --no-build egress-proxy")
    amb.indice("google url", i_up)
    assert URL_FAKE in r.stdout
    assert "--codigo" in r.stdout and "google-autorizar.sh" in r.stdout


def test_broker_que_nao_sobe_mostra_log_e_falha(amb: Ambiente) -> None:
    r = amb.executar([str(amb.cliente)], FAKE_UP_BROKER_RC="1")
    assert r.returncode == 1 and "broker" in r.stderr
    assert "erro de partida" in saida(r)
    assert not any("google url" in ln for ln in amb.linhas())


def test_falha_ao_gerar_a_url_da_erro(amb: Ambiente) -> None:
    r = amb.executar([str(amb.cliente)], FAKE_URL_RC="3")
    assert r.returncode == 1 and "URL" in r.stderr


# --- fluxo 2: --codigo -------------------------------------------------------------------------------------
def test_codigo_vai_por_stdin_nunca_por_argumento(amb: Ambiente) -> None:
    r = amb.executar(["--codigo", RETORNO])
    assert r.returncode == 0, saida(r)
    assert (amb.estado / "stdin-codigo").read_text() == RETORNO
    assert "OK: Gmail autorizado (leitura e envio; hoje só leitura é usada) para dona@exemplo.com" in r.stdout
    assert "SENTINELA-CODIGO" not in "\n".join(amb.linhas())
    assert any("google codigo -" in ln for ln in amb.linhas())
    assert not any(ln.startswith("docker run") for ln in amb.linhas())
    assert not any("--build" in ln for ln in amb.linhas())  # não reinicia o broker


def test_codigo_recusado_pelo_broker_da_rc_1_com_a_mensagem(amb: Ambiente) -> None:
    r = amb.executar(["--codigo", RETORNO], FAKE_CODIGO_RC="2")
    assert r.returncode == 1
    assert "state" in r.stderr and "OK:" not in r.stdout


def test_codigo_com_broker_parado(amb: Ambiente) -> None:
    r = amb.executar(["--codigo", RETORNO], FAKE_SEM_BROKER="1")
    assert r.returncode == 1 and "não está rodando" in r.stderr
    assert not any("google codigo" in ln for ln in amb.linhas())


def test_codigo_com_aspas_e_cifrao_chega_intacto(amb: Ambiente) -> None:
    estranho = "http://localhost/?state=A&code=4/x$(echo oi)'\"`y"
    assert amb.executar(["--codigo", estranho]).returncode == 0
    assert (amb.estado / "stdin-codigo").read_text() == estranho
