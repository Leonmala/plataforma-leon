"""Testes do deploy/casa.sh com `docker` falso no PATH (nada de docker nem rede reais).

Como em test_envio_sh.py: o docker falso registra as chamadas (CHAMADAS) e EXECUTA de verdade o `sh -c`
que o deploy manda para o container descartável (os pontos /d, /dest-broker e /dest-gestor viram pastas
de teste e o chown é falso), e o `docker exec` do Hermes roda um `hermes` falso que guarda o token
recebido. Assim o conteúdo, o modo 0600, o pareamento dos tokens e o destino de cada segredo são
provados, não só a ordem das chamadas. Nenhum segredo (token, chave do LLM, token de bot, id do Leon)
pode aparecer na saída do script nem nas chamadas registradas.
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
SCRIPT_REL = Path("plataforma-infra") / "deploy" / "casa.sh"
VOL_BROKER = "plataforma_broker-dados"
VOL_GESTOR = "plataforma_casa-gestor"
VOL_CASA = "plataforma_casa-hermes"
LLM = "sk-ant-api03-" + "A" * 40
BOT_MKT = "123456789:" + "B" * 35
BOT_SUP = "555666777:" + "C" * 35
DONO = "987654321"
STATUS_FALSO = '{"agentes": [], "commit_aplicado": null, "marca": "status-falso"}'
REDE_MCP = "plataforma_net-mcp"
REDE_CASA = "plataforma_net-casa"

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
  sub="$1"
  shift
  case "$sub" in
    up)
      case " $* " in
        *" broker "*) exit "${FAKE_UP_BROKER_RC:-0}" ;;
        *" casa-gestor "*) exit "${FAKE_UP_GESTOR_RC:-0}" ;;
        *" hermes-operadores "*) exit "${FAKE_UP_CASA_RC:-0}" ;;
      esac
      exit 0 ;;
    logs) echo "log falso do serviço"; exit 0 ;;
    ps) echo "NAME STATUS"; echo "plataforma-casa-gestor-1 Up (healthy)"; exit 0 ;;
    exec)
      cont exec > /dev/null
      [ -z "${FAKE_STATUS_RC:-}" ] || exit "$FAKE_STATUS_RC"
      echo "$STATUS_FALSO"
      exit 0 ;;
  esac
  echo "compose não previsto: $sub $*" >&2
  exit 99
fi
case "$1 ${2:-}" in
  "volume inspect") exit "${FAKE_VOLUME_RC:-0}" ;;
  "volume create") exit 0 ;;
  "network inspect") rede_ocupantes "${*: -1}"; exit $? ;;
  "network disconnect") sed -i "/^${*: -1} /d" "$ESTADO/redes/${*: -2:1}" 2>/dev/null; exit 0 ;;
  "network connect")
    ip=""; [ "$3" = "--ip" ] && ip="$4"
    mkdir -p "$ESTADO/redes"
    echo "${*: -1} ${ip:-172.20.0.9}/24" >> "$ESTADO/redes/${*: -2:1}"; exit 0 ;;
  "rm -f") sed -i "/^$3 /d" "$ESTADO"/redes/* 2>/dev/null; exit 0 ;;
  "inspect -f")
    case "$3" in
      *State.Running*)
        [ -z "${FAKE_SEM_HERMES:-}" ] || exit 1
        echo "${FAKE_HERMES_RODANDO:-true}"
        exit 0 ;;
      *com.docker.compose.project*) cat "$ESTADO/containers/$4" 2>/dev/null || echo " "; exit 0 ;;
    esac ;;
  "exec -i")
    # `docker exec -i <container> sh -c <script>`: roda o script de verdade com o `hermes` falso no PATH
    if [ -n "${FAKE_EXEC_RC:-}" ]; then cat > /dev/null; exit "$FAKE_EXEC_RC"; fi
    shift 3
    PATH="$BINFAKE:$PATH" "$@"
    exit $? ;;
  "run --rm")
    n="$(cont run)"
    mapa=""
    for a in "$@"; do
      case "$a" in
        *:/dest-broker | *:/dest-gestor | *:/d)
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
# o Hermes falso guarda só o valor recebido (o argv do real é igual: o valor é o 6º argumento)
FALSO_HERMES = r"""#!/usr/bin/env bash
echo "hermes $1 $2 $3 $4 $5" >> "$CHAMADAS"
printf '%s' "$6" > "$ESTADO/marina-token"
"""


@dataclass
class Ambiente:
    raiz: Path  # clone falso do repositório
    estado: Path
    chamadas: Path
    env: dict[str, str]
    fontes: Path  # onde ficam os arquivos de origem dos segredos

    @property
    def script(self) -> Path:
        return self.raiz / SCRIPT_REL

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

    def fonte(self, nome: str, conteudo: str) -> Path:
        arq = self.fontes / nome
        arq.write_text(conteudo)
        return arq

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

    def segredo(self, rel: str) -> Path:
        return self.volume(VOL_GESTOR) / "segredos" / rel

    @property
    def marina_token(self) -> str:
        return (self.estado / "marina-token").read_text()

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
    shutil.copy(INFRA / "compose.yaml", infra / "compose.yaml")
    shutil.copy(INFRA / "deploy" / "casa.sh", infra / "deploy" / "casa.sh")
    shutil.copy(INFRA / "deploy" / "ips-fixos.sh", infra / "deploy" / "ips-fixos.sh")
    binarios = tmp_path / "bin"
    binarios.mkdir()
    corpos = (
        ("docker", FALSO_DOCKER),
        ("chown", FALSO_CHOWN),
        ("id", FALSO_ID),
        ("hermes", FALSO_HERMES),
    )
    for nome, corpo in corpos:
        arq = binarios / nome
        arq.write_text(corpo)
        arq.chmod(arq.stat().st_mode | stat.S_IXUSR)
    estado = tmp_path / "estado"
    estado.mkdir()
    fontes = tmp_path / "fontes"
    fontes.mkdir()
    chamadas = tmp_path / "chamadas.txt"
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("FAKE_", "ROTACIONAR", "CASA_", "HERMES_CONTAINER"))
    }
    env.update(
        PATH=f"{binarios}:{os.environ['PATH']}",
        CHAMADAS=str(chamadas),
        ESTADO=str(estado),
        STATUS_FALSO=STATUS_FALSO,
        CASA_ESPERA_STATUS_S="0",
        CASA_INTERVALO_STATUS_S="0",
    )
    return Ambiente(raiz, estado, chamadas, env, fontes)


def saida(r: subprocess.CompletedProcess[str]) -> str:
    return r.stdout + r.stderr


def completo(a: Ambiente) -> list[str]:
    """Argumentos de um deploy com chave do LLM, dois bots e o id do Leon (com espaços/CRLF de propósito)."""
    return [
        "--chave-llm",
        str(a.fonte("llm", LLM + "\n")),
        "--telegram",
        f"mkt-powerdente={a.fonte('bot1', '  ' + BOT_MKT + ' \r\n')}",
        "--telegram",
        f"suporte-leon={a.fonte('bot2', BOT_SUP + chr(10))}",
        "--leon-telegram-id",
        str(a.fonte("dono", DONO + "\n")),
    ]


# --- sintaxe e estática
def test_sintaxe_bash_e_executavel() -> None:
    script = INFRA / "deploy" / "casa.sh"
    r = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, timeout=30, check=False)
    assert r.returncode == 0, r.stderr
    assert os.access(script, os.X_OK)
    assert "set -euo pipefail" in script.read_text()


def test_shellcheck_quando_instalado() -> None:
    exe = shutil.which("shellcheck")
    if exe is None:
        return
    r = subprocess.run(
        [exe, "-S", "warning", str(INFRA / "deploy" / "casa.sh")],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert r.returncode == 0, r.stdout


def test_estatico_sem_xtrace_e_segredo_so_por_pipe() -> None:
    texto = (INFRA / "deploy" / "casa.sh").read_text()
    codigo = "\n".join(ln for ln in texto.splitlines() if not ln.lstrip().startswith("#"))
    assert "set -x" not in codigo and "xtrace" not in codigo
    assert "/dev/urandom" in codigo and "--network none" in codigo
    assert 'HERMES="${HERMES_CONTAINER:-hermes-agent}"' in codigo
    assert "config set CASA_STATUS_TOKEN" in codigo
    # nenhum `echo`/`printf`/`cat` de arquivo de segredo na tela e nenhuma variável do host com o valor
    assert not re.search(r"\$\(\s*(cat|tr)\b[^)]*(ARQ_|origem)", codigo)
    assert 'cat "$' not in codigo and "cat $" not in codigo


# --- caminho feliz
def test_fluxo_completo_tokens_segredos_e_ordem(amb: Ambiente) -> None:
    argv = completo(amb)
    r = amb.rodar(*argv)
    assert r.returncode == 0, saida(r)
    # token admin: o MESMO nos dois volumes, 0600, formato do broker
    t_broker = (amb.volume(VOL_BROKER) / "admin-token").read_text()
    t_gestor = amb.segredo("admin-token").read_text()
    assert t_broker == t_gestor and re.fullmatch(r"[A-Za-z0-9_-]{32,}\n", t_broker)
    status = amb.segredo("status-token").read_text()
    assert re.fullmatch(r"[A-Za-z0-9_-]{32,}\n", status) and status != t_gestor
    # segredos: conteúdo sem espaços/CRLF, 0600, no caminho que o aplicador lê
    esperado = {
        "chave-llm": LLM,
        "mkt-powerdente/telegram-token": BOT_MKT,
        "suporte-leon/telegram-token": BOT_SUP,
        "leon-telegram-id": DONO,
    }
    for rel, valor in esperado.items():
        arq = amb.segredo(rel)
        assert arq.read_text() == valor + "\n", rel
        assert stat.S_IMODE(arq.stat().st_mode) == 0o600, rel
    for arq in (
        amb.volume(VOL_BROKER) / "admin-token",
        amb.segredo("admin-token"),
        amb.segredo("status-token"),
    ):
        assert stat.S_IMODE(arq.stat().st_mode) == 0o600, arq.name
    for ag in ("mkt-powerdente", "suporte-leon"):
        assert stat.S_IMODE((amb.segredo(ag)).stat().st_mode) == 0o700
    # o token de status foi para o perfil marina pela CLI do Hermes (valor idêntico ao do volume)
    assert amb.marina_token == status.strip()
    assert amb.teve("hermes -p marina config set CASA_STATUS_TOKEN")
    # arquivos de origem apagados
    assert not any(amb.fontes.iterdir())
    # ordem: volumes/tokens/segredos -> broker -> gestor -> casa -> perfil marina -> status -> ps
    i_broker = amb.indice("--force-recreate --wait --wait-timeout 180 broker")
    i_gestor = amb.indice("--force-recreate --wait --wait-timeout 180 casa-gestor", i_broker)
    i_casa = amb.indice("up -d --build hermes-operadores", i_gestor)
    i_marina = amb.indice("hermes -p marina config set", i_casa)
    i_exec = amb.indice("exec -T casa-gestor python -m casa_agentes status", i_marina)
    assert amb.indice("docker run --rm") < i_broker
    assert amb.indice(" ps", i_exec) > i_exec
    assert "--wait" not in amb.linhas()[i_casa], "o gateway só fica saudável depois do 1º ciclo do gestor"
    # saída: só o ps e o status (campos fixos)
    assert "plataforma-casa-gestor-1 Up (healthy)" in r.stdout
    assert f"status: {STATUS_FALSO}" in r.stdout
    assert amb.teve("network connect --ip 10.231.10.10 plataforma_net-mcp hermes-agent")


def test_chown_com_o_uid_da_casa_e_do_broker(amb: Ambiente) -> None:
    assert amb.rodar(*completo(amb)).returncode == 0
    chowns = " ".join(ln for ln in amb.linhas() if ln.startswith("chown"))
    assert "10006:10006" in chowns and "10001:10001" in chowns


def test_nenhum_segredo_aparece_na_saida_nem_nas_chamadas(amb: Ambiente) -> None:
    r = amb.rodar(*completo(amb))
    assert r.returncode == 0, saida(r)
    visivel = saida(r) + "\n".join(amb.linhas())
    segredos = [
        LLM,
        BOT_MKT,
        BOT_SUP,
        DONO,
        amb.segredo("admin-token").read_text().strip(),
        amb.segredo("status-token").read_text().strip(),
    ]
    for s in segredos:
        assert s not in visivel, s[:6]
        assert s[:12] not in visivel, s[:6]
    assert BOT_MKT.split(":")[1] not in visivel


def test_hermes_container_vem_do_ambiente(amb: Ambiente) -> None:
    r = amb.rodar(*completo(amb), HERMES_CONTAINER="meu-hermes")
    assert r.returncode == 0, saida(r)
    assert amb.teve("docker exec -i meu-hermes sh -c")
    assert amb.teve("network connect --ip 10.231.10.10 plataforma_net-mcp meu-hermes")
    assert not amb.teve("hermes-agent")


def test_hermes_ja_no_ip_fixo_da_net_mcp_nao_e_mexido(amb: Ambiente) -> None:
    amb.ocupa(REDE_MCP, "hermes-agent", "10.231.10.10")
    r = amb.rodar(*completo(amb))
    assert r.returncode == 0, saida(r)
    assert not amb.teve("network connect") and not amb.teve("network disconnect")
    assert "já estava conectado" in r.stdout


# --- idempotência e rotação
def test_segunda_rodada_mantem_tokens_e_segredos_e_recria_os_servicos(amb: Ambiente) -> None:
    assert amb.rodar(*completo(amb)).returncode == 0
    antes = {p.name: p.read_text() for p in amb.segredo(".").iterdir() if p.is_file()}
    r = amb.rodar("--leon-telegram-id", str(amb.fonte("dono2", DONO + "\n")))
    assert r.returncode == 0, saida(r)
    assert "mantidos" in r.stdout and "chave-llm já estava no volume: mantida" in r.stdout
    depois = {p.name: p.read_text() for p in amb.segredo(".").iterdir() if p.is_file()}
    assert depois == antes
    assert amb.segredo("mkt-powerdente/telegram-token").read_text() == BOT_MKT + "\n"
    assert sum("--force-recreate --wait --wait-timeout 180 broker" in ln for ln in amb.linhas()) == 2
    assert sum("--force-recreate --wait --wait-timeout 180 casa-gestor" in ln for ln in amb.linhas()) == 2


def test_rotacionar_tokens_gera_de_novo_e_mantem_o_pareamento(amb: Ambiente) -> None:
    assert amb.rodar(*completo(amb)).returncode == 0
    admin, status = amb.segredo("admin-token").read_text(), amb.segredo("status-token").read_text()
    r = amb.rodar(ROTACIONAR_TOKENS="1")
    assert r.returncode == 0, saida(r)
    novo_admin = amb.segredo("admin-token").read_text()
    assert novo_admin != admin and novo_admin == (amb.volume(VOL_BROKER) / "admin-token").read_text()
    assert amb.segredo("status-token").read_text() != status
    assert amb.marina_token == amb.segredo("status-token").read_text().strip()


def test_arquivo_de_token_faltando_regenera_o_que_falta(amb: Ambiente) -> None:
    assert amb.rodar(*completo(amb)).returncode == 0
    admin = amb.segredo("admin-token").read_text()
    (amb.volume(VOL_BROKER) / "admin-token").unlink()
    assert amb.rodar().returncode == 0
    assert amb.segredo("admin-token").read_text() != admin
    assert amb.segredo("admin-token").read_text() == (amb.volume(VOL_BROKER) / "admin-token").read_text()


def test_sem_telegram_so_chave_llm_e_o_agente_fica_so_na_fumaca(amb: Ambiente) -> None:
    r = amb.rodar("--chave-llm", str(amb.fonte("llm", LLM + "\n")))
    assert r.returncode == 0, saida(r)
    assert amb.segredo("chave-llm").read_text() == LLM + "\n"
    assert not (amb.segredo("leon-telegram-id")).exists()
    assert not (amb.segredo("mkt-powerdente")).exists()


def test_telegram_de_um_agente_depois_sem_repetir_a_chave(amb: Ambiente) -> None:
    assert amb.rodar("--chave-llm", str(amb.fonte("llm", LLM + "\n"))).returncode == 0
    r = amb.rodar("--telegram", f"mkt-powerdente={amb.fonte('bot', BOT_MKT + chr(10))}")
    assert r.returncode == 0, saida(r)
    assert amb.segredo("mkt-powerdente/telegram-token").read_text() == BOT_MKT + "\n"
    assert amb.segredo("chave-llm").read_text() == LLM + "\n"


# --- argumentos
def test_uso_incorreto_da_rc_2_sem_tocar_em_nada(amb: Ambiente) -> None:
    for argv in (
        ["x"],
        ["--chave-llm"],
        ["--telegram"],
        ["--telegram", "sem-igual"],
        ["--telegram", "MAIUSCULA=/tmp/x"],
        ["--leon-telegram-id"],
        ["--chave-llm", "a", "--chave-llm", "b"],
        ["--leon-telegram-id", "a", "--leon-telegram-id", "b"],
    ):
        r = amb.rodar(*argv)
        assert r.returncode == 2 and "uso:" in r.stderr, (argv, saida(r))
        assert amb.linhas() == []


def test_agente_reservado_ou_repetido_recusado_sem_tocar_em_nada(amb: Ambiente) -> None:
    f = amb.fonte("bot", BOT_MKT + "\n")
    for nome in ("chave-llm", "leon-telegram-id", "tokens"):
        r = amb.rodar("--telegram", f"{nome}={f}")
        assert r.returncode == 1 and "reservado" in r.stderr, (nome, saida(r))
    r = amb.rodar("--telegram", f"mkt-powerdente={f}", "--telegram", f"mkt-powerdente={f}")
    assert r.returncode == 1 and "repetido" in r.stderr, saida(r)
    assert amb.linhas() == [] and f.exists()


@pytest.mark.parametrize(
    ("opcao", "conteudo", "trecho"),
    [
        ("--chave-llm", "curta\n", "--chave-llm"),
        ("--chave-llm", "duas linhas aqui\noutra\n", "--chave-llm"),
        ("--chave-llm", "", "--chave-llm"),
        ("--leon-telegram-id", "nao-numerico\n", "--leon-telegram-id"),
        ("--leon-telegram-id", "123\n", "--leon-telegram-id"),
        ("--telegram", "token-sem-formato\n", "--telegram mkt-powerdente"),
        ("--telegram", "123456789:curto\n", "--telegram mkt-powerdente"),
        ("--telegram", BOT_MKT + "\n" + BOT_MKT + "\n", "--telegram mkt-powerdente"),
    ],
)
def test_arquivo_fora_do_formato_aborta_sem_docker_e_sem_ecoar_o_conteudo(
    amb: Ambiente, opcao: str, conteudo: str, trecho: str
) -> None:
    f = amb.fonte("x", conteudo)
    valor = f"mkt-powerdente={f}" if opcao == "--telegram" else str(f)
    r = amb.rodar(opcao, valor)
    assert r.returncode == 1 and trecho in r.stderr, saida(r)
    assert conteudo.strip() == "" or conteudo.strip() not in saida(r)
    assert amb.linhas() == [] and f.exists()


def test_arquivo_inexistente_ou_link_e_recusado(amb: Ambiente) -> None:
    r = amb.rodar("--chave-llm", str(amb.fontes / "nao-existe"))
    assert r.returncode == 1 and "--chave-llm" in r.stderr, saida(r)
    alvo = amb.fonte("alvo", LLM + "\n")
    link = amb.fontes / "link"
    link.symlink_to(alvo)
    r = amb.rodar("--chave-llm", str(link))
    assert r.returncode == 1 and "--chave-llm" in r.stderr, saida(r)
    assert amb.linhas() == [] and alvo.exists()


def test_primeira_vez_sem_chave_llm_aborta_antes_de_subir_qualquer_coisa(amb: Ambiente) -> None:
    r = amb.rodar()
    assert r.returncode == 1 and "--chave-llm" in r.stderr, saida(r)
    assert not amb.teve("--wait-timeout") and not amb.teve("hermes -p marina")


# --- pré-condições e falhas
def test_exige_root(amb: Ambiente) -> None:
    r = amb.rodar(*completo(amb), FAKE_UID="1000")
    assert r.returncode == 1 and "root" in r.stderr, saida(r)
    assert not amb.teve("docker run")


def test_compose_antigo_aborta(amb: Ambiente) -> None:
    r = amb.rodar(*completo(amb), FAKE_COMPOSE_VERSAO="2.19.0")
    assert r.returncode == 1 and "2.20" in r.stderr, saida(r)


@pytest.mark.parametrize("variavel", ["FAKE_SEM_HERMES", "FAKE_HERMES_RODANDO"])
def test_hermes_da_marina_ausente_ou_parado_aborta_cedo(amb: Ambiente, variavel: str) -> None:
    valor = "false" if variavel == "FAKE_HERMES_RODANDO" else "1"
    r = amb.rodar(*completo(amb), **{variavel: valor})
    assert r.returncode == 1 and "hermes-agent" in r.stderr, saida(r)
    assert not amb.teve("docker run")
    assert all(f.exists() for f in amb.fontes.iterdir()), "nada foi copiado: as origens continuam"


def test_broker_nao_saudavel_aborta_sem_subir_o_gestor(amb: Ambiente) -> None:
    r = amb.rodar(*completo(amb), FAKE_UP_BROKER_RC="1")
    assert r.returncode == 1 and "broker não ficou saudável" in r.stderr, saida(r)
    assert not amb.teve("--wait-timeout 180 casa-gestor")


def test_gestor_nao_saudavel_aborta_com_log_sem_subir_a_casa(amb: Ambiente) -> None:
    r = amb.rodar(*completo(amb), FAKE_UP_GESTOR_RC="1")
    assert r.returncode == 1 and "casa-gestor não ficou saudável" in r.stderr, saida(r)
    assert amb.teve("logs --no-color --tail 40 casa-gestor")
    assert not amb.teve("up -d --build hermes-operadores")


def test_casa_que_nao_sobe_aborta_com_log(amb: Ambiente) -> None:
    r = amb.rodar(*completo(amb), FAKE_UP_CASA_RC="1")
    assert r.returncode == 1 and "hermes-operadores" in r.stderr, saida(r)
    assert amb.teve("logs --no-color --tail 40 hermes-operadores")
    assert not amb.teve("hermes -p marina")


def test_status_que_nao_responde_falha_com_log_do_gestor(amb: Ambiente) -> None:
    r = amb.rodar(*completo(amb), FAKE_STATUS_RC="1")
    assert r.returncode == 1 and "/status" in r.stderr, saida(r)
    assert amb.teve("logs --no-color --tail 40 casa-gestor")
    assert "\nstatus: {" not in r.stdout


def test_falha_do_hermes_ao_gravar_o_token_de_status_aborta(amb: Ambiente) -> None:
    r = amb.rodar(*completo(amb), FAKE_EXEC_RC="3")
    assert r.returncode == 1 and "token de status" in r.stderr, saida(r)
    assert not amb.teve("casa_agentes status")


def test_falha_ao_gerar_tokens_aborta_antes_de_subir_qualquer_coisa(amb: Ambiente) -> None:
    (amb.estado / "vol").mkdir()
    # o falso `docker run` roda o script de verdade: um volume que é arquivo (não pasta) quebra a gravação
    (amb.estado / "vol" / VOL_BROKER).write_text("nao e pasta")
    r = amb.rodar(*completo(amb))
    assert r.returncode == 1 and "tokens" in r.stderr, saida(r)
    assert not amb.teve("--wait-timeout")
    assert all(f.exists() for f in amb.fontes.iterdir())


def test_falha_na_copia_de_um_segredo_nao_apaga_nenhuma_origem(amb: Ambiente) -> None:
    argv = completo(amb)
    # a pasta do agente é um arquivo: a cópia do bot dele quebra depois de a chave do LLM já ter sido copiada
    (amb.volume(VOL_GESTOR) / "segredos").mkdir(parents=True)
    (amb.volume(VOL_GESTOR) / "segredos" / "mkt-powerdente").write_text("arquivo")
    r = amb.rodar(*argv)
    assert r.returncode == 1 and "segredos/mkt-powerdente/telegram-token" in r.stderr, saida(r)
    assert sorted(p.name for p in amb.fontes.iterdir()) == ["bot1", "bot2", "dono", "llm"]
    assert not amb.teve("--wait-timeout")
    assert BOT_MKT not in saida(r)


def test_origem_que_nao_da_para_apagar_e_avisada(amb: Ambiente) -> None:
    if os.geteuid() == 0:
        return  # root apaga mesmo sem escrita na pasta: nada a provar (skip deixaria a regressão vermelha)
    argv = completo(amb)
    amb.fontes.chmod(0o500)  # sem escrita na pasta: o rm falha
    try:
        r = amb.rodar(*argv)
    finally:
        amb.fontes.chmod(0o700)
    assert r.returncode == 1 and "apague-o à mão" in r.stderr, saida(r)
    assert not amb.teve("--wait-timeout"), "o deploy para antes de subir qualquer serviço"


# --- IPs fixos (deploy/ips-fixos.sh)
def test_casa_libera_o_ip_do_gestor_e_o_hermes_operadores_sobe_so_uma_vez(amb: Ambiente) -> None:
    amb.ocupa(REDE_MCP, "plataforma-hermes-operadores-1", "10.231.10.3")
    amb.rotula("plataforma-hermes-operadores-1", "hermes-operadores")
    r = amb.rodar(*completo(amb))
    assert r.returncode == 0, saida(r)
    assert amb.indice("docker rm -f plataforma-hermes-operadores-1") < amb.indice(
        "--force-recreate --wait --wait-timeout 180 broker"
    )
    sobe = [ln for ln in amb.linhas() if " up " in ln and "hermes-operadores" in ln]
    assert len(sobe) == 1 and "up -d --build hermes-operadores" in sobe[0], sobe
    assert not amb.teve("up -d --no-build hermes-operadores")


def test_casa_ip_fixo_do_gestor_ocupado_por_estranho_falha_sem_remover(amb: Ambiente) -> None:
    amb.ocupa(REDE_MCP, "container-intruso", "10.231.10.3")
    r = amb.rodar(*completo(amb))
    assert r.returncode == 1, saida(r)
    assert "container-intruso" in r.stderr and "10.231.10.3" in r.stderr
    assert not amb.teve("docker rm") and not amb.teve("network disconnect")
    assert not amb.teve("--wait-timeout")


def test_casa_dono_certo_no_ip_certo_nao_remove_nem_desconecta(amb: Ambiente) -> None:
    amb.ocupa(REDE_CASA, "plataforma-broker-1", "10.231.13.2")
    amb.rotula("plataforma-broker-1", "broker")
    amb.ocupa(REDE_MCP, "plataforma-casa-gestor-1", "10.231.10.3")
    amb.rotula("plataforma-casa-gestor-1", "casa-gestor")
    amb.ocupa(REDE_MCP, "hermes-agent", "10.231.10.10")
    r = amb.rodar(*completo(amb))
    assert r.returncode == 0, saida(r)
    assert not amb.teve("docker rm") and not amb.teve("network disconnect")
    assert not amb.teve("network connect")


def test_hermes_com_outro_ip_na_net_mcp_desconecta_e_reconecta_no_ip_fixo(amb: Ambiente) -> None:
    amb.ocupa(REDE_MCP, "hermes-agent", "10.231.10.77")
    r = amb.rodar(*completo(amb))
    assert r.returncode == 0, saida(r)
    d = amb.indice("network disconnect -f plataforma_net-mcp hermes-agent")
    assert amb.indice("network connect --ip 10.231.10.10 plataforma_net-mcp hermes-agent", d) > d
    assert (amb.estado / "redes" / REDE_MCP).read_text() == "hermes-agent 10.231.10.10/24\n"
