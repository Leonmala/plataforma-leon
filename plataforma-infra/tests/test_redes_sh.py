"""Testes do deploy/redes.sh (biblioteca dos deploys: redes com IP fixo) com `docker` falso no PATH.

Caso real que motivou (pedido 008 no host): com o broker parado, containers de IP dinâmico pegaram os IPs
fixos dele (o Hermes da Marina ficou com 10.231.10.2 na net-mcp, o arquivador com 10.231.11.2 na net-ingest)
e o `up` do broker falhou com "Address already in use". Correção: faixa dinâmica (`ip_range`) na metade de
cima de cada sub-rede com IP fixo (no compose.yaml) e, no deploy, recriar as redes antigas (sem a faixa) ou
com IP fixo ocupado por outro container.
"""

from __future__ import annotations

import ipaddress
import os
import re
import shutil
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml

INFRA = Path(__file__).resolve().parents[1]
REDES_SH = INFRA / "deploy" / "redes.sh"
DEPLOYS = ("wa-mvp.sh", "envio.sh", "casa.sh")

FALSO_DOCKER = r"""#!/usr/bin/env bash
echo "docker $*" >> "$CHAMADAS"
if [ "$1" = compose ]; then
  shift 7
  if [ "${1:-}" = "--profile" ]; then shift 2; fi
  sub="$1"
  shift
  case "$sub" in
    ps)
      [ "${1:-}" = --services ] || exit 99
      for s in ${FAKE_SERVICOS:-}; do echo "$s"; done
      exit 0 ;;
    down)
      for f in "$ESTADO"/ipam-*; do
        [ -e "$f" ] || continue
        n="${f##*/ipam-}"
        [ "$n" = "${FAKE_PRESA:-}" ] || rm -f "$f"
      done
      exit "${FAKE_DOWN_RC:-0}" ;;
    up)
      case " $* " in *" ${FAKE_UP_FALHA:-nenhum} "*) exit 1 ;; esac
      exit 0 ;;
  esac
  exit 99
fi
case "$1 ${2:-}" in
  "network inspect")
    r="${*: -1}"
    n="${r#plataforma_}"
    [ -f "$ESTADO/ipam-$n" ] || exit 1
    case "$*" in
      *IPAM*) cat "$ESTADO/ipam-$n" ;;
      *Containers*) [ ! -f "$ESTADO/ocup-$n" ] || cat "$ESTADO/ocup-$n" ;;
    esac
    exit 0 ;;
  "network rm") exit "${FAKE_RM_RC:-0}" ;;
  "network disconnect") exit "${FAKE_DISC_RC:-0}" ;;
  "network connect") exit "${FAKE_CONN_RC:-0}" ;;
esac
echo "docker não previsto: $*" >&2
exit 99
"""

HARNESS = r"""#!/usr/bin/env bash
set -euo pipefail
PROJETO=plataforma
HERMES=hermes-agent
info() { printf '    %s\n' "$1"; }
erro() {
  printf 'ERRO: %s\n' "$1" >&2
  exit 1
}
DC=(docker compose -p "$PROJETO" --project-directory /x -f /x/compose.yaml)
dc() { "${DC[@]}" "$@"; }
# shellcheck source=/dev/null
source "$REDES_SH"
reconciliar_redes
echo "RECRIADAS=$REDES_RECRIADAS"
dc up -d --build --force-recreate --wait broker
religar_apos_redes
echo FIM
"""

BOAS = {
    "net-mcp": "10.231.10.0/24|10.231.10.128/25 ",
    "net-ingest": "10.231.11.0/24|10.231.11.128/25 ",
    "net-aprov": "10.231.12.0/24|10.231.12.128/25 ",
    "net-casa": "10.231.13.0/24|10.231.13.128/25 ",
}


@dataclass
class Ambiente:
    estado: Path
    chamadas: Path
    harness: Path
    env: dict[str, str]

    def rede(self, nome: str, ipam: str, ocupantes: str = "") -> None:
        (self.estado / f"ipam-{nome}").write_text(ipam + "\n")
        if ocupantes:
            (self.estado / f"ocup-{nome}").write_text(ocupantes + "\n")

    def sem_rede(self, nome: str) -> None:
        (self.estado / f"ipam-{nome}").unlink()

    def rodar(self, **extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(self.harness)],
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

    def teve(self, trecho: str) -> bool:
        return any(trecho in ln for ln in self.linhas())


@pytest.fixture
def amb(tmp_path: Path) -> Ambiente:
    binarios = tmp_path / "bin"
    binarios.mkdir()
    docker = binarios / "docker"
    docker.write_text(FALSO_DOCKER)
    docker.chmod(docker.stat().st_mode | stat.S_IXUSR)
    harness = tmp_path / "harness.sh"
    harness.write_text(HARNESS)
    estado = tmp_path / "estado"
    estado.mkdir()
    chamadas = tmp_path / "chamadas.txt"
    env = {k: v for k, v in os.environ.items() if not k.startswith("FAKE_")}
    env.update(
        PATH=f"{binarios}:{os.environ['PATH']}",
        CHAMADAS=str(chamadas),
        ESTADO=str(estado),
        REDES_SH=str(REDES_SH),
    )
    a = Ambiente(estado, chamadas, harness, env)
    for nome, ipam in BOAS.items():
        a.rede(nome, ipam)
    return a


def saida(r: subprocess.CompletedProcess[str]) -> str:
    return r.stdout + r.stderr


# --- estática
def test_sintaxe_bash() -> None:
    assert REDES_SH.is_file()
    r = subprocess.run(["bash", "-n", str(REDES_SH)], capture_output=True, text=True, timeout=30, check=False)
    assert r.returncode == 0, r.stderr


def test_shellcheck_quando_instalado() -> None:
    exe = shutil.which("shellcheck")
    if exe is None:
        return  # skip deixaria a regressão vermelha
    alvos = [str(REDES_SH)] + [str(INFRA / "deploy" / d) for d in DEPLOYS]
    r = subprocess.run(
        [exe, "-x", "-S", "warning", *alvos],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        cwd=INFRA / "deploy",
    )
    assert r.returncode == 0, r.stdout + r.stderr


def test_nunca_apaga_volumes() -> None:
    codigo = [ln for ln in REDES_SH.read_text().splitlines() if not ln.lstrip().startswith("#")]
    assert any("down --remove-orphans" in ln for ln in codigo)
    assert not any(re.search(r"\bdown\b.*(\s-v\b|--volumes)", ln) for ln in codigo)


@pytest.mark.parametrize("deploy", DEPLOYS)
def test_cada_deploy_usa_a_biblioteca_antes_do_broker_e_religa_depois(deploy: str) -> None:
    codigo = (INFRA / "deploy" / deploy).read_text()
    assert re.search(r'^# shellcheck source=redes\.sh\n(source|\.) "\$AQUI/redes\.sh"', codigo, re.M), deploy
    i_rec = codigo.index("reconciliar_redes\n")
    i_up = codigo.index("--wait-timeout 180 broker", i_rec)
    i_rel = codigo.index("religar_apos_redes", i_up)
    assert i_rec < i_up < i_rel, deploy


# --- espelho do compose
def _redes_do_sh() -> dict[str, tuple[str, str, dict[str, str]]]:
    linhas = re.findall(r'^\s*"(net-[a-z-]+)\|([0-9./]+)\|([0-9./]+)\|([^"]+)"', REDES_SH.read_text(), re.M)
    redes = {}
    for nome, sub, faixa, fixos in linhas:
        mapa = dict(par.split("=", 1) for par in fixos.split(","))
        redes[nome] = (sub, faixa, mapa)
    return redes


def test_lista_do_sh_espelha_o_compose() -> None:
    compose: dict[str, Any] = yaml.safe_load((INFRA / "compose.yaml").read_text())
    esperado: dict[str, tuple[str, str, dict[str, str]]] = {}
    for svc, corpo in compose["services"].items():
        redes = corpo.get("networks")
        if not isinstance(redes, dict):
            continue
        for rede, cfg in redes.items():
            if isinstance(cfg, dict) and cfg.get("ipv4_address"):
                ipam = compose["networks"][rede]["ipam"]["config"][0]
                item = esperado.setdefault(rede, (ipam["subnet"], ipam.get("ip_range", ""), {}))
                item[2][cfg["ipv4_address"]] = svc
    assert _redes_do_sh() == esperado


def test_ips_fixos_ficam_fora_da_faixa_dinamica() -> None:
    for nome, (sub, faixa, fixos) in _redes_do_sh().items():
        rede, dinamica = ipaddress.IPv4Network(sub), ipaddress.IPv4Network(faixa)
        assert dinamica.subnet_of(rede), nome
        for ip in fixos:
            assert ipaddress.ip_address(ip) in rede and ipaddress.ip_address(ip) not in dinamica, (nome, ip)


# --- comportamento
def test_tudo_em_ordem_nao_derruba_nada(amb: Ambiente) -> None:
    amb.rede("net-mcp", BOAS["net-mcp"], "plataforma-broker-1=10.231.10.2/24 hermes-agent=10.231.10.130/24")
    r = amb.rodar(FAKE_SERVICOS="arquivador")
    assert r.returncode == 0 and "RECRIADAS=0" in r.stdout, saida(r)
    assert not amb.teve(" down") and not amb.teve("network disconnect") and not amb.teve("network connect")
    assert not amb.teve("--no-build")


def test_rede_inexistente_fica_para_o_up(amb: Ambiente) -> None:
    for nome in BOAS:
        amb.sem_rede(nome)
    r = amb.rodar()
    assert r.returncode == 0 and "RECRIADAS=0" in r.stdout, saida(r)
    assert not amb.teve(" down")


def test_rede_antiga_sem_faixa_dinamica_e_recriada_sem_apagar_volumes(amb: Ambiente) -> None:
    amb.rede("net-ingest", "10.231.11.0/24| ")
    r = amb.rodar(FAKE_SERVICOS="arquivador egress-proxy")
    assert r.returncode == 0 and "RECRIADAS=1" in r.stdout, saida(r)
    assert "net-ingest" in r.stdout and "10.231.11.128/25" in r.stdout
    ps = amb.indice("ps --services --status running")
    d = amb.indice("network disconnect -f plataforma_net-mcp hermes-agent")
    baixa = amb.indice(" down --remove-orphans")
    up = amb.indice("--force-recreate --wait broker")
    assert ps < baixa and d < baixa < up
    descidas = [ln for ln in amb.linhas() if " down" in ln]
    assert not any(" -v" in ln or "--volumes" in ln for ln in descidas)
    # depois do broker: os serviços que estavam de pé voltam (sem rebuild) e o Hermes volta à net-mcp
    assert up < amb.indice("up -d --no-build arquivador") and up < amb.indice("up -d --no-build egress-proxy")
    assert up < amb.indice("network connect plataforma_net-mcp hermes-agent")


def test_caso_do_host_ip_fixo_ocupado_por_container_dinamico(amb: Ambiente) -> None:
    """pedido 008: faixa certa não basta se um container de fora segura o IP fixo."""
    amb.rede("net-mcp", BOAS["net-mcp"], "hermes-webui-ilfv-hermes-agent-1=10.231.10.2/24")
    r = amb.rodar()
    assert r.returncode == 0 and "RECRIADAS=1" in r.stdout, saida(r)
    assert "10.231.10.2" in r.stdout and "hermes-webui-ilfv-hermes-agent-1" in r.stdout
    assert amb.indice(" down --remove-orphans") < amb.indice("--force-recreate --wait broker")


def test_ip_fixo_de_um_servico_ocupado_por_outro_servico_do_projeto(amb: Ambiente) -> None:
    # 10.231.10.3 é do casa-gestor; o placeholder antigo do hermes-operadores o pegou
    amb.rede("net-mcp", BOAS["net-mcp"], "plataforma-hermes-operadores-1=10.231.10.3/24")
    r = amb.rodar()
    assert r.returncode == 0 and "RECRIADAS=1" in r.stdout, saida(r)
    assert "casa-gestor" in r.stdout


def test_ip_parecido_nao_conta_como_ocupado(amb: Ambiente) -> None:
    amb.rede("net-mcp", BOAS["net-mcp"], "outro=10.231.10.20/24 outro2=10.231.10.200/24")
    r = amb.rodar()
    assert r.returncode == 0 and "RECRIADAS=0" in r.stdout, saida(r)


def test_rede_que_sobra_depois_do_down_e_removida(amb: Ambiente) -> None:
    amb.rede("net-mcp", "10.231.10.0/24| ")
    r = amb.rodar(FAKE_PRESA="net-mcp")
    assert r.returncode == 0, saida(r)
    assert amb.indice(" down --remove-orphans") < amb.indice("network rm plataforma_net-mcp")
    assert amb.indice("network rm plataforma_net-mcp") < amb.indice("--force-recreate --wait broker")


def test_rede_presa_que_nao_sai_aborta_antes_do_broker(amb: Ambiente) -> None:
    amb.rede("net-mcp", "10.231.10.0/24| ")
    r = amb.rodar(FAKE_PRESA="net-mcp", FAKE_RM_RC="1")
    assert r.returncode == 1 and "plataforma_net-mcp" in r.stderr, saida(r)
    assert not amb.teve("--wait broker")


def test_down_que_falha_aborta(amb: Ambiente) -> None:
    amb.rede("net-aprov", "172.20.0.0/16| ")
    r = amb.rodar(FAKE_DOWN_RC="1")
    assert r.returncode == 1 and "derrubar" in r.stderr, saida(r)
    assert not amb.teve("--wait broker")


def test_servico_que_nao_volta_so_avisa(amb: Ambiente) -> None:
    amb.rede("net-casa", "10.231.13.0/24| ")
    r = amb.rodar(FAKE_SERVICOS="hermes-operadores arquivador", FAKE_UP_FALHA="hermes-operadores")
    assert r.returncode == 0 and "FIM" in r.stdout, saida(r)
    assert "AVISO" in r.stdout and "hermes-operadores" in r.stdout
    assert amb.teve("up -d --no-build arquivador")


def test_hermes_que_nao_estava_na_net_mcp_nao_e_conectado(amb: Ambiente) -> None:
    amb.rede("net-mcp", "10.231.10.0/24| ")
    r = amb.rodar(FAKE_DISC_RC="1")
    assert r.returncode == 0, saida(r)
    assert not amb.teve("network connect")


def test_religar_ativa_o_profile_chip_para_o_mensageiro(amb: Ambiente) -> None:
    """G10 #34 (DeepSeek): sem `--profile chip` o mensageiro derrubado pelo down não voltaria."""
    amb.rede("net-aprov", "10.231.12.0/24| ")
    r = amb.rodar(FAKE_SERVICOS="mensageiro arquivador")
    assert r.returncode == 0 and "AVISO" not in r.stdout, saida(r)
    assert amb.teve("--profile chip up -d --no-build mensageiro")
    assert amb.teve("--profile chip up -d --no-build arquivador")
