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
    ps)
      if [ "${1:-}" = --services ]; then echo arquivador; exit 0; fi
      echo "NAME STATUS"; echo "plataforma-broker-1 Up (healthy)"; exit 0 ;;
  esac
  echo "compose não previsto: $sub $*" >&2
  exit 99
fi
case "$1 ${2:-}" in
  "volume inspect") exit "${FAKE_VOLUME_RC:-0}" ;;
  "volume create") exit 0 ;;
  "network inspect")
    [ -z "${FAKE_SEM_REDE:-}" ] || exit 1
    r="${*: -1}"
    case "$*" in
      *Containers*) echo "${FAKE_OCUPANTES:-}"; exit 0 ;;
      *IPAM*)
        case "$r" in
          *net-mcp) o=10 ;; *net-ingest) o=11 ;;
          *net-aprov) o=12 ;; *net-casa) o=13 ;; *) o=99 ;;
        esac
        if [ "${r#plataforma_}" = "${FAKE_REDE_VELHA:-}" ]; then
          echo "10.231.$o.0/24| "
        else
          echo "10.231.$o.0/24|10.231.$o.128/25 "
        fi
        exit 0 ;;
    esac
    exit 1 ;;
  "network rm") exit "${FAKE_REDE_RM_RC:-0}" ;;
  "network disconnect" | "network connect") exit 0 ;;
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


@pytest.fixture
def amb(tmp_path: Path) -> Ambiente:
    raiz = tmp_path / "repo"
    infra = raiz / "plataforma-infra"
    (infra / "deploy").mkdir(parents=True)
    shutil.copy(RAIZ / ".gitignore", raiz / ".gitignore")
    shutil.copy(INFRA / "compose.yaml", infra / "compose.yaml")
    shutil.copy(INFRA / "deploy" / "envio.sh", infra / "deploy" / "envio.sh")
    shutil.copy(INFRA / "deploy" / "redes.sh", infra / "deploy" / "redes.sh")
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
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FAKE_", "ROTACIONAR"))}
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


def test_broker_que_falha_depois_de_recriar_as_redes_devolve_o_que_derrubou(amb: Ambiente) -> None:
    """G10 #34 (DeepSeek): sem isso o projeto ficava parado e o Hermes fora da net-mcp."""
    r = amb.rodar(FAKE_UP_BROKER_RC="1", FAKE_REDE_VELHA="net-mcp")
    assert r.returncode == 1 and "broker não ficou saudável" in r.stderr, saida(r)
    up = amb.indice("--wait-timeout 180 broker")
    assert up < amb.indice("up -d --no-build arquivador")
    assert up < amb.indice("network connect plataforma_net-mcp hermes-agent")


def test_verificador_nao_saudavel_aborta_com_log(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_UP_VERIFICADOR_RC="1")
    assert r.returncode == 1 and "verificador não ficou saudável" in r.stderr, saida(r)
    assert amb.teve("logs --no-color --tail 40 verificador")


@pytest.mark.parametrize("rede", ["net-aprov", "net-mcp", "net-ingest", "net-casa"])
def test_rede_sem_faixa_dinamica_e_recriada_antes_do_broker(amb: Ambiente, rede: str) -> None:
    r = amb.rodar(FAKE_REDE_VELHA=rede)
    assert r.returncode == 0, saida(r)
    d = amb.indice("network disconnect -f plataforma_net-mcp hermes-agent")
    baixa = amb.indice(" down --remove-orphans", d)
    up = amb.indice("--wait-timeout 180 broker", baixa)
    assert not any(" -v" in ln or "--volumes" in ln for ln in amb.linhas() if " down" in ln)
    # o envio não liga o Hermes à net-mcp por conta própria: devolve o que a recriação desligou
    assert up < amb.indice("up -d --no-build arquivador")
    assert up < amb.indice("network connect plataforma_net-mcp")


def test_caso_do_host_ip_fixo_do_broker_ocupado(amb: Ambiente) -> None:
    """pedido 008: o Hermes da Marina segurava 10.231.10.2 e o arquivador 10.231.11.2 (Address in use)."""
    ocupantes = "hermes-webui-ilfv-hermes-agent-1=10.231.10.2/24 plataforma-arquivador-1=10.231.11.2/24"
    r = amb.rodar(FAKE_OCUPANTES=ocupantes, HERMES_CONTAINER="hermes-webui-ilfv-hermes-agent-1")
    assert r.returncode == 0, saida(r)
    baixa = amb.indice("network disconnect -f plataforma_net-mcp hermes-webui-ilfv-hermes-agent-1")
    assert baixa < amb.indice(" down --remove-orphans") < amb.indice("--wait-timeout 180 broker")


def test_redes_corretas_ou_inexistentes_nao_sao_mexidas(amb: Ambiente) -> None:
    assert amb.rodar().returncode == 0
    assert not amb.teve("network rm") and not amb.teve(" down") and not amb.teve("network disconnect")
    assert amb.rodar(FAKE_SEM_REDE="1").returncode == 0
    assert not amb.teve("network rm") and not amb.teve(" down") and not amb.teve("network disconnect")


def test_falha_ao_gerar_tokens_aborta_antes_de_subir_qualquer_coisa(amb: Ambiente) -> None:
    (amb.estado / "vol").mkdir()
    # o falso `docker run` roda o script de verdade: um volume que é arquivo (não pasta) quebra a gravação
    (amb.estado / "vol" / VOL_VERIF).write_text("nao e pasta")
    r = amb.rodar()
    assert r.returncode == 1 and "tokens" in r.stderr, saida(r)
    assert not amb.teve("--wait-timeout")
