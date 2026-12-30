"""Testes do deploy/envio.sh com `docker` falso no PATH (nada de docker nem rede reais).

Como em test_wa_mvp_sh.py: o docker falso registra as chamadas (CHAMADAS) e EXECUTA de verdade o script
`sh -c` que o deploy manda para o container descartável (os pontos /dest-* viram pastas de teste e o chown é
falso). Assim o conteúdo, o modo 0600, o formato e o pareamento dos 4 tokens são provados, não só a ordem das
chamadas. Nenhum token pode aparecer na saída do script nem nas chamadas registradas.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

INFRA = Path(__file__).resolve().parents[1]
RAIZ = INFRA.parent
SCRIPT_REL = Path("plataforma-infra") / "deploy" / "envio.sh"
VOL_BROKER = "plataforma_broker-dados"
VOL_VERIF = "plataforma_verificador-dados"
VOL_MSG = "plataforma_mensageiro-sessao"
REDE_MCP = "plataforma_net-mcp"
REDE_INGEST = "plataforma_net-ingest"
ENV_COMPLETO = (
    "DONO_NUMERO=5511999990000\n"
    "GRUPO_APROVACOES=120363000000000003@g.us\n"
    "LEON_LID=100000000000001\n"
    "CHIP_JIDS=5511000000000,100000000000077@lid\n"
    "CHIP_NUMERO=5511000000000\n"
)
# (volume, arquivo) de cada papel de token: os dois lados têm o MESMO conteúdo
PARES = {
    "T_INTERNO": ((VOL_BROKER, "interno-token"), (VOL_VERIF, "broker-token")),
    "T_BROKER_MSG": ((VOL_BROKER, "mensageiro-token"), (VOL_MSG, "broker-token")),
    "T_POSTAR": ((VOL_VERIF, "postar-token"), (VOL_MSG, "postar-token")),
    "T_EVENTOS": ((VOL_MSG, "eventos-token"), (VOL_VERIF, "eventos-token")),
}

FALSO_DOCKER = r"""#!/usr/bin/env bash
echo "docker $*" >> "$CHAMADAS"
BINFAKE="$(cd "$(dirname "$0")" && pwd)"
rede_ocupantes() {
  [ -f "$ESTADO/redes/$1" ] || return 1
  cat "$ESTADO/redes/$1"
}
cont() {
  local f="$ESTADO/n-$1" n=0
  [ ! -f "$f" ] || n="$(cat "$f")"
  n=$((n + 1))
  echo "$n" > "$f"
  echo "$n"
}
if [ "$1" = compose ]; then
  if [ "${2:-}" = version ]; then echo "${FAKE_COMPOSE_VERSAO:-2.29.7}"; exit 0; fi
  shift 7
  if [ "${1:-}" = "--profile" ]; then shift 2; fi
  sub="$1"
  shift
  case "$sub" in
    up)
      case " $* " in
        *" broker "*) exit "${FAKE_UP_BROKER_RC:-0}" ;;
        *" verificador "*) exit "${FAKE_UP_VERIFICADOR_RC:-0}" ;;
        *" mensageiro "*) exit "${FAKE_UP_MENSAGEIRO_RC:-0}" ;;
      esac
      exit 0 ;;
    rm|down) exit 0 ;;
    logs) echo "log falso do serviço"; exit 0 ;;
    ps) echo "NAME STATUS"; echo "plataforma-broker-1 Up (healthy)"; exit 0 ;;
  esac
  echo "compose não previsto: $sub $*" >&2
  exit 99
fi
case "$1 ${2:-}" in
  "volume inspect") exit "${FAKE_VOLUME_RC:-0}" ;;
  "volume create") exit 0 ;;
  "network inspect")
    case "$*" in
      *Containers*) rede_ocupantes "${*: -1}"; exit $? ;;
    esac
    [ -z "${FAKE_SEM_REDE:-}" ] || exit 1
    echo "${FAKE_SUBNET_APROV:-10.231.12.0/24 }"
    exit 0 ;;
  "network rm") exit "${FAKE_REDE_RM_RC:-0}" ;;
  "network disconnect") sed -i "/^${*: -1} /d" "$ESTADO/redes/${*: -2:1}" 2>/dev/null; exit 0 ;;
  "network connect")
    ip=""; [ "$3" = "--ip" ] && ip="$4"
    mkdir -p "$ESTADO/redes"
    echo "${*: -1} ${ip:-172.20.0.9}/24" >> "$ESTADO/redes/${*: -2:1}"; exit 0 ;;
  "rm -f") sed -i "/^$3 /d" "$ESTADO"/redes/* 2>/dev/null; exit 0 ;;
  "inspect -f")
    case "$3" in
      *com.docker.compose.project*) cat "$ESTADO/containers/$4" 2>/dev/null || echo " "; exit 0 ;;
    esac ;;
  "run --rm")
    n="$(cont run)"
    mapa=""
    for a in "$@"; do
      case "$a" in
        *:/dest-broker | *:/dest-verif | *:/dest-msg | *:/d)
          v="${a%:*}"
          ponto="${a##*:}"
          mkdir -p "$ESTADO/vol/$v"
          mapa="$mapa s#$ponto([^A-Za-z0-9_-]|\$)#$ESTADO/vol/$v\\1#g;" ;;
      esac
    done
    printf '%s' "${@: -1}" | sed -E "$mapa" > "$ESTADO/run-$n.sh"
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
    raiz: Path  # clone falso do repositório
    estado: Path
    chamadas: Path
    env: dict[str, str]

    @property
    def script(self) -> Path:
        return self.raiz / SCRIPT_REL

    @property
    def env_arq(self) -> Path:
        return self.raiz / "plataforma-infra" / ".env"

    def rodar(self, *argv: str, **extra: str) -> subprocess.CompletedProcess[str]:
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

    def teve(self, trecho: str) -> bool:
        return any(trecho in ln for ln in self.linhas())

    def volume(self, nome: str) -> Path:
        return self.estado / "vol" / nome

    def token(self, volume: str, arquivo: str) -> str:
        return (self.volume(volume) / arquivo).read_text()

    def tokens(self) -> dict[str, str]:
        return {papel: self.token(*lado_a).strip() for papel, (lado_a, _) in PARES.items()}

    def escrever_env(self, texto: str) -> None:
        self.env_arq.write_text(texto)

    def rede(self, nome: str) -> None:
        (self.estado / "redes").mkdir(exist_ok=True)
        (self.estado / "redes" / nome).touch()

    def ocupa(self, rede: str, nome: str, ip: str) -> None:
        """Container `nome` com o IP `ip` na rede (o que `docker network inspect` mostra)."""
        self.rede(rede)
        with (self.estado / "redes" / rede).open("a") as f:
            f.write(f"{nome} {ip}/24\n")

    def rotula(self, nome: str, servico: str) -> None:
        """Rótulos do compose do projeto plataforma no container `nome`."""
        (self.estado / "containers").mkdir(exist_ok=True)
        (self.estado / "containers" / nome).write_text(f"plataforma {servico}\n")


@pytest.fixture
def amb(tmp_path: Path) -> Ambiente:
    raiz = tmp_path / "repo"
    infra = raiz / "plataforma-infra"
    (infra / "deploy").mkdir(parents=True)
    shutil.copy(RAIZ / ".gitignore", raiz / ".gitignore")
    shutil.copy(INFRA / "compose.yaml", infra / "compose.yaml")
    shutil.copy(INFRA / "deploy" / "envio.sh", infra / "deploy" / "envio.sh")
    shutil.copy(INFRA / "deploy" / "ips-fixos.sh", infra / "deploy" / "ips-fixos.sh")
    shutil.copytree(INFRA / "deploy" / "politicas", infra / "deploy" / "politicas")
    subprocess.run(["git", "init", "-q", str(raiz)], check=True, capture_output=True, timeout=30)
    binarios = tmp_path / "bin"
    binarios.mkdir()
    for nome, corpo in (("docker", FALSO_DOCKER), ("chown", FALSO_CHOWN), ("id", FALSO_ID)):
        arq = binarios / nome
        arq.write_text(corpo)
        arq.chmod(arq.stat().st_mode | stat.S_IXUSR)
    estado = tmp_path / "estado"
    estado.mkdir()
    chamadas = tmp_path / "chamadas.txt"
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("FAKE_", "ROTACIONAR", "HERMES_CONTAINER"))
    }
    env.update(PATH=f"{binarios}:{os.environ['PATH']}", CHAMADAS=str(chamadas), ESTADO=str(estado))
    a = Ambiente(raiz, estado, chamadas, env)
    a.escrever_env(ENV_COMPLETO)
    return a


def saida(r: subprocess.CompletedProcess[str]) -> str:
    return r.stdout + r.stderr


# --- sintaxe e estática
def test_sintaxe_bash_e_executavel() -> None:
    script = INFRA / "deploy" / "envio.sh"
    r = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, timeout=30, check=False)
    assert r.returncode == 0, r.stderr
    assert os.access(script, os.X_OK)
    assert "set -euo pipefail" in script.read_text()


def test_shellcheck_quando_instalado() -> None:
    exe = shutil.which("shellcheck")
    if exe is None:
        return
    r = subprocess.run(
        [exe, "-S", "warning", str(INFRA / "deploy" / "envio.sh")],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert r.returncode == 0, r.stdout


def test_estatico_sem_xtrace_e_sem_token_no_host() -> None:
    texto = (INFRA / "deploy" / "envio.sh").read_text()
    codigo = "\n".join(ln for ln in texto.splitlines() if not ln.lstrip().startswith("#"))
    assert "set -x" not in codigo and "xtrace" not in codigo
    assert "/dev/urandom" in codigo  # o token nasce dentro do container descartável
    assert "--network none" in codigo
    for papel in ("T_INTERNO", "T_BROKER_MSG", "T_POSTAR", "T_EVENTOS"):
        assert papel in texto  # a tabela está documentada no cabeçalho


# --- caminho feliz
def test_fluxo_completo_gera_tokens_sobe_broker_e_verificador(amb: Ambiente) -> None:
    r = amb.rodar()
    assert r.returncode == 0, saida(r)
    for papel, (a, b) in PARES.items():
        ta, tb = amb.token(*a), amb.token(*b)
        assert ta == tb, f"{papel}: os dois lados devem ser idênticos"
        assert re.fullmatch(r"[A-Za-z0-9_-]{32,}\n", ta), papel
        for vol, arq in (a, b):
            modo = stat.S_IMODE((amb.volume(vol) / arq).stat().st_mode)
            assert modo == 0o600, (vol, arq, oct(modo))
    assert len(set(amb.tokens().values())) == 4, "os 4 tokens são diferentes entre si"
    # ordem: tokens e política antes de subir o broker; verificador depois dele; ps no fim
    i_run = amb.indice("docker run --rm")
    i_broker = amb.indice("--wait --wait-timeout 180 broker")
    i_verif = amb.indice("--wait-timeout 120 verificador", i_broker)
    assert i_run < i_broker < i_verif
    assert "verificador saudável" in r.stdout
    assert amb.indice(" ps", i_verif) > i_verif
    assert not amb.teve("--profile chip up"), "sem --chip o mensageiro não sobe"
    assert not any("compose" in ln and " up " in ln and "mensageiro" in ln for ln in amb.linhas())


def test_chown_com_os_uids_de_cada_servico(amb: Ambiente) -> None:
    assert amb.rodar().returncode == 0
    chowns = " ".join(ln for ln in amb.linhas() if ln.startswith("chown"))
    for uid in ("10001:10001", "10002:10002", "10005:10005"):
        assert uid in chowns


def test_nenhum_token_aparece_na_saida_nem_nas_chamadas(amb: Ambiente) -> None:
    r = amb.rodar()
    assert r.returncode == 0, saida(r)
    visivel = saida(r) + "\n".join(amb.linhas())
    for papel, token in amb.tokens().items():
        assert token not in visivel, papel
        assert token[:12] not in visivel, papel


def test_politica_copiada_com_escrita_para_o_volume_do_broker(amb: Ambiente) -> None:
    assert amb.rodar().returncode == 0
    copiada = amb.volume(VOL_BROKER) / "politicas" / "mkt-powerdente.yaml"
    original = INFRA / "deploy" / "politicas" / "mkt-powerdente.yaml"
    assert copiada.read_text() == original.read_text()
    assert "wa_enviar" in copiada.read_text()


# --- idempotência e rotação
def test_segunda_rodada_mantem_tokens_e_recria_os_servicos(amb: Ambiente) -> None:
    assert amb.rodar().returncode == 0
    antes = amb.tokens()
    r = amb.rodar()
    assert r.returncode == 0, saida(r)
    assert "mantidos" in r.stdout
    assert amb.tokens() == antes
    assert sum("--force-recreate --wait --wait-timeout 180 broker" in ln for ln in amb.linhas()) == 2


def test_rotacionar_tokens_gera_todos_de_novo_mantendo_o_pareamento(amb: Ambiente) -> None:
    assert amb.rodar().returncode == 0
    antes = amb.tokens()
    r = amb.rodar(ROTACIONAR_TOKENS="1")
    assert r.returncode == 0, saida(r)
    depois = amb.tokens()
    assert all(depois[p] != antes[p] for p in antes)
    for papel, (a, b) in PARES.items():
        assert amb.token(*a) == amb.token(*b), papel


def test_arquivo_faltando_regenera_o_conjunto_inteiro(amb: Ambiente) -> None:
    assert amb.rodar().returncode == 0
    antes = amb.tokens()
    (amb.volume(VOL_MSG) / "postar-token").unlink()
    assert amb.rodar().returncode == 0
    depois = amb.tokens()
    assert all(depois[p] != antes[p] for p in antes), "conjunto incompleto: gera tudo de novo"


# --- verificador aguardando o chip
def _env_sem(chave: str) -> str:
    return "".join(ln for ln in ENV_COMPLETO.splitlines(keepends=True) if not ln.startswith(chave))


@pytest.mark.parametrize("faltando", ["GRUPO_APROVACOES", "LEON_LID", "CHIP_JIDS"])
def test_sem_dados_do_chip_sobe_so_o_broker_e_avisa(amb: Ambiente, faltando: str) -> None:
    amb.escrever_env(_env_sem(faltando))
    r = amb.rodar()
    assert r.returncode == 0, saida(r)
    assert "verificador aguardando o chip (GRUPO_APROVACOES/CHIP_JIDS)" in r.stdout
    assert faltando in r.stdout
    assert amb.teve("--wait --wait-timeout 180 broker")
    assert not amb.teve("--wait-timeout 120 verificador")
    assert (amb.volume(VOL_VERIF) / "broker-token").exists(), "os tokens são gerados mesmo assim"


def test_valor_vazio_no_env_conta_como_ausente(amb: Ambiente) -> None:
    amb.escrever_env(ENV_COMPLETO.replace("CHIP_JIDS=5511000000000,100000000000077@lid", "CHIP_JIDS="))
    r = amb.rodar()
    assert r.returncode == 0 and "aguardando o chip" in r.stdout, saida(r)
    assert not amb.teve("--wait-timeout 120 verificador")


# --- mensageiro e o profile chip
def test_mensageiro_so_sobe_com_chip_e_com_o_profile(amb: Ambiente) -> None:
    r = amb.rodar("--chip")
    assert r.returncode == 0, saida(r)
    i = amb.indice("--profile chip up -d --build --force-recreate --wait --wait-timeout 120 mensageiro")
    assert i > amb.indice("--wait-timeout 120 verificador")


def test_mensageiro_com_chip_exige_numero_do_chip_e_grupo(amb: Ambiente) -> None:
    for chave in ("CHIP_NUMERO", "GRUPO_APROVACOES"):
        amb.escrever_env(_env_sem(chave))
        r = amb.rodar("--chip")
        assert r.returncode == 1 and chave in r.stderr, (chave, saida(r))
        assert not amb.teve("--profile chip up")


# --- pré-condições e falhas
def test_argumento_desconhecido_da_uso_rc_2_sem_tocar_em_nada(amb: Ambiente) -> None:
    for argv in (["x"], ["--chip", "x"], ["1", "2"]):
        r = amb.rodar(*argv)
        assert r.returncode == 2 and "uso:" in r.stderr, (argv, saida(r))
        assert amb.linhas() == []


def test_exige_root(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_UID="1000")
    assert r.returncode == 1 and "root" in r.stderr, saida(r)
    assert not amb.teve("docker run")


def test_sem_dono_numero_manda_rodar_o_wa_mvp_antes(amb: Ambiente) -> None:
    amb.escrever_env(ENV_COMPLETO.replace("DONO_NUMERO=5511999990000\n", ""))
    r = amb.rodar()
    assert r.returncode == 1 and "wa-mvp.sh" in r.stderr, saida(r)
    assert not amb.teve("docker run")


def test_compose_antigo_aborta(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_COMPOSE_VERSAO="2.19.0")
    assert r.returncode == 1 and "2.20" in r.stderr, saida(r)


def test_broker_nao_saudavel_aborta_sem_subir_o_verificador(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_UP_BROKER_RC="1")
    assert r.returncode == 1 and "broker não ficou saudável" in r.stderr, saida(r)
    assert not amb.teve("--wait-timeout 120 verificador")


def test_verificador_nao_saudavel_aborta_com_log(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_UP_VERIFICADOR_RC="1")
    assert r.returncode == 1 and "verificador não ficou saudável" in r.stderr, saida(r)
    assert amb.teve("logs --no-color --tail 40 verificador")


def test_rede_aprov_antiga_e_removida_antes_de_subir(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_SUBNET_APROV="172.20.0.0/16 ")
    assert r.returncode == 0, saida(r)
    i_rm = amb.indice("rm -sf verificador mensageiro")
    assert i_rm < amb.indice("network rm plataforma_net-aprov") < amb.indice("--wait-timeout 180 broker")


def test_rede_aprov_correta_ou_inexistente_nao_e_mexida(amb: Ambiente) -> None:
    assert amb.rodar().returncode == 0
    assert not amb.teve("network rm") and not amb.teve("rm -sf")
    assert amb.rodar(FAKE_SEM_REDE="1").returncode == 0
    assert not amb.teve("network rm") and not amb.teve("rm -sf")


def test_falha_ao_gerar_tokens_aborta_antes_de_subir_qualquer_coisa(amb: Ambiente) -> None:
    (amb.estado / "vol").mkdir()
    # o falso `docker run` roda o script de verdade: um volume que é arquivo (não pasta) quebra a gravação
    (amb.estado / "vol" / VOL_VERIF).write_text("nao e pasta")
    r = amb.rodar()
    assert r.returncode == 1 and "tokens" in r.stderr, saida(r)
    assert not amb.teve("--wait-timeout")


# --- IPs fixos (deploy/ips-fixos.sh): quem ocupa um IP fixo do broker é liberado antes do `up`
def test_envio_libera_ips_do_broker_religa_o_arquivador_e_reconecta_o_hermes(amb: Ambiente) -> None:
    amb.ocupa(REDE_MCP, "hermes-agent", "10.231.10.2")
    amb.ocupa(REDE_INGEST, "plataforma-arquivador-1", "10.231.11.2")
    amb.rotula("plataforma-arquivador-1", "arquivador")
    r = amb.rodar()
    assert r.returncode == 0, saida(r)
    i_broker = amb.indice("--wait-timeout 180 broker")
    assert amb.indice("network disconnect -f plataforma_net-mcp hermes-agent") < i_broker
    assert amb.indice("docker rm -f plataforma-arquivador-1") < i_broker
    i_religa = amb.indice("up -d --no-build arquivador", i_broker)
    i_conecta = amb.indice("network connect --ip 10.231.10.10 plataforma_net-mcp hermes-agent", i_religa)
    assert i_conecta > i_religa
    assert (amb.estado / "redes" / REDE_MCP).read_text() == "hermes-agent 10.231.10.10/24\n"
    assert "plataforma-arquivador-1" not in (amb.estado / "redes" / REDE_INGEST).read_text()


def test_envio_ip_fixo_ocupado_por_estranho_falha_antes_de_remover_qualquer_coisa(amb: Ambiente) -> None:
    amb.ocupa(REDE_MCP, "hermes-agent", "10.231.10.2")
    amb.ocupa(REDE_INGEST, "container-estranho", "10.231.11.2")
    r = amb.rodar()
    assert r.returncode == 1, saida(r)
    assert "container-estranho" in r.stderr and "10.231.11.2" in r.stderr
    assert not amb.teve("network disconnect") and not amb.teve("docker rm")
    assert not amb.teve("--wait-timeout"), "nenhum serviço subiu"
    assert (amb.estado / "redes" / REDE_MCP).read_text() == "hermes-agent 10.231.10.2/24\n"


def test_envio_broker_falhou_mesmo_assim_devolve_arquivador_e_hermes(amb: Ambiente) -> None:
    # liberar_ips_fixos tirou o arquivador e o Hermes: se o broker não sobe, os dois voltam antes do erro
    amb.ocupa(REDE_MCP, "hermes-agent", "10.231.10.2")
    amb.ocupa(REDE_INGEST, "plataforma-arquivador-1", "10.231.11.2")
    amb.rotula("plataforma-arquivador-1", "arquivador")
    r = amb.rodar(FAKE_UP_BROKER_RC="1")
    assert r.returncode == 1 and "broker não ficou saudável" in r.stderr, saida(r)
    i_broker = amb.indice("--wait-timeout 180 broker")
    assert amb.indice("up -d --no-build arquivador", i_broker) > i_broker
    conecta = "network connect --ip 10.231.10.10 plataforma_net-mcp hermes-agent"
    assert amb.indice(conecta, i_broker) > i_broker
    assert sum("up -d --no-build arquivador" in ln for ln in amb.linhas()) == 1


def test_envio_dono_certo_no_ip_certo_nao_remove_nem_desconecta(amb: Ambiente) -> None:
    amb.ocupa(REDE_MCP, "plataforma-broker-1", "10.231.10.2")
    amb.rotula("plataforma-broker-1", "broker")
    amb.ocupa(REDE_INGEST, "plataforma-arquivador-1", "10.231.11.3")
    amb.rotula("plataforma-arquivador-1", "arquivador")
    amb.ocupa(REDE_MCP, "hermes-agent", "10.231.10.10")
    r = amb.rodar()
    assert r.returncode == 0, saida(r)
    assert not amb.teve("network disconnect") and not amb.teve("docker rm")
    assert not amb.teve("network connect")


def test_envio_carrega_o_ips_fixos_e_o_texto_da_politica_esta_certo() -> None:
    arq = INFRA / "deploy" / "ips-fixos.sh"
    assert arq.is_file() and not os.access(arq, os.X_OK), "não é executável sozinho: é carregado"
    texto = (INFRA / "deploy" / "envio.sh").read_text()
    assert 'source "$AQUI/ips-fixos.sh"' in texto
    assert "(com escrita)" not in texto
    assert "Copiando a política do mkt-powerdente para o broker" in texto


def test_shellcheck_ips_fixos_quando_instalado() -> None:
    exe = shutil.which("shellcheck")
    if exe is None:
        return
    r = subprocess.run(
        [exe, "-S", "warning", str(INFRA / "deploy" / "ips-fixos.sh")],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert r.returncode == 0, r.stdout
