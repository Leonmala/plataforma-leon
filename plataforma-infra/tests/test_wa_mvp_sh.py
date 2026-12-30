"""Testes do deploy/wa-mvp.sh com `docker` falso no PATH (nada de docker nem rede reais).

O docker falso registra os argumentos de cada chamada (CHAMADAS), responde o que o script pergunta e
EXECUTA de verdade os scripts `sh -c` que o deploy manda para os containers (com /d apontando para
uma pasta de teste e chown falso): assim o conteúdo, o modo 0600 e a validação do token são
provados, não só a ordem das chamadas. Todos os tokens aqui são sentinelas inventadas."""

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
SCRIPT_REL = Path("plataforma-infra") / "deploy" / "wa-mvp.sh"
NUMERO = "5511999990000"
SENTINELA_INGEST = "IngestSentinela0123456789abcdefghijklmnopqrstuv"
SENTINELA_AGENTE = "AgenteSentinela0123456789abcdefghijklmnopqrstuvw"
SENTINELA_TRACO = "-TracoSentinela0123456789abcdefghijklmnopqrstuvw"
CODIGO = "ABCD-1234"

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
rede_ocupantes() {
  [ -f "$ESTADO/redes/$1" ] || return 1
  cat "$ESTADO/redes/$1"
}
if [ "$1" = compose ]; then
  if [ "${2:-}" = version ]; then echo "${FAKE_COMPOSE_VERSAO:-2.29.7}"; exit 0; fi
  shift 7
  sub="$1"
  shift
  case "$sub" in
    up)
      case " $* " in *" broker "*) exit "${FAKE_UP_BROKER_RC:-0}" ;; esac
      exit "${FAKE_UP_RC:-0}" ;;
    down) exit 0 ;;
    exec)
      case "$*" in
        *"token emitir"*)
          todos="$*"
          ag="${todos#*emitir }"
          ag="${ag%% *}"
          if [ "$ag" = arquivador ]; then printf '%s\n' "$FAKE_TOKEN_INGEST"; exit "${FAKE_EMITIR_RC:-0}"; fi
          n="$(cont agente)"
          IFS=, read -ra lista <<< "$FAKE_TOKENS_AGENTE"
          idx=$((n - 1))
          [ "$idx" -lt "${#lista[@]}" ] || idx=$((${#lista[@]} - 1))
          printf '%s\n' "${lista[$idx]}"
          exit 0 ;;
        *"token revogar"*) echo "revogado"; exit 0 ;;
      esac ;;
    logs)
      case "$*" in
        *arquivador*) cat "$FAKE_LOG_ARQUIVADOR" ;;
        *) echo "broker: erro de partida" ;;
      esac
      exit 0 ;;
    ps)
      if [ "${1:-}" = "-q" ]; then
        echo cid-broker
      else
        echo "NAME STATUS"
        echo "plataforma-broker-1 Up (healthy)"
      fi
      exit 0 ;;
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
    case "${*: -1}" in
      *net-ingest) echo "${FAKE_REDE_SUBNET_INGEST:-10.231.11.0/24 }" ;;
      *) echo "${FAKE_REDE_SUBNET:-10.231.10.0/24 }" ;;
    esac
    exit 0 ;;
  "network disconnect") sed -i "/^${*: -1} /d" "$ESTADO/redes/${*: -2:1}" 2>/dev/null; exit 0 ;;
  "network connect")
    if [ -n "${FAKE_CONNECT_ERRO:-}" ]; then echo "$FAKE_CONNECT_ERRO" >&2; exit 1; fi
    ip=""; [ "$3" = "--ip" ] && ip="$4"
    mkdir -p "$ESTADO/redes"
    echo "${*: -1} ${ip:-172.20.0.9}/24" >> "$ESTADO/redes/${*: -2:1}"; exit 0 ;;
  "rm -f") sed -i "/^$3 /d" "$ESTADO"/redes/* 2>/dev/null; exit 0 ;;
  "inspect -f")
    case "$3" in
      "{{.State.Running}}")
        [ -z "${FAKE_SEM_HERMES:-}" ] || exit 1
        echo "${FAKE_HERMES_RODANDO:-true}"; exit 0 ;;
      *com.docker.compose.project*) cat "$ESTADO/containers/$4" 2>/dev/null || echo " "; exit 0 ;;
      *IPAddress*) echo "${FAKE_IP_BROKER:-10.231.10.2}"; exit 0 ;;
    esac ;;
  "run --rm")
    vol=""
    for a in "$@"; do case "$a" in *:/d) vol="${a%:/d}" ;; esac; done
    n="$(cont run)"
    mkdir -p "$ESTADO/vol/$vol"
    printf '%s' "${@: -1}" | sed -E "s#/d([^a-zA-Z0-9_]|\$)#$ESTADO/vol/$vol\\1#g" > "$ESTADO/run-$n.sh"
    PATH="$BINFAKE:$PATH" sh "$ESTADO/run-$n.sh"
    exit $? ;;
  "exec -i")
    [ "$3" = "${HERMES_CONTAINER:-hermes-agent}" ] || exit 98
    n="$(cont hermes)"
    HERMES_N="$n" PATH="$BINFAKE:$PATH" sh -c "${@: -1}"
    exit $? ;;
esac
echo "docker não previsto: $*" >&2
exit 99
"""
FALSO_HERMES = r"""#!/usr/bin/env bash
for a in "$@"; do echo "$a"; done > "$ESTADO/hermes-args-$HERMES_N"
exit "${FAKE_HERMES_RC:-0}"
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

    def executar(self, argv: list[str], **extra: str) -> subprocess.CompletedProcess[str]:
        env = {**self.env, **extra}
        return subprocess.run(
            ["bash", str(self.script), *argv],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            stdin=subprocess.DEVNULL,
        )

    def rodar(self, numero: str = NUMERO, **extra: str) -> subprocess.CompletedProcess[str]:
        return self.executar([numero], **extra)

    def linhas(self) -> list[str]:
        return self.chamadas.read_text().splitlines() if self.chamadas.exists() else []

    def indice(self, trecho: str, apos: int = -1) -> int:
        """Índice da 1ª chamada depois de `apos` que contém `trecho` (falha o teste se não houver)."""
        for i, ln in enumerate(self.linhas()):
            if i > apos and trecho in ln:
                return i
        raise AssertionError(f"chamada não encontrada: {trecho!r}\n" + "\n".join(self.linhas()))

    def volume(self, nome: str) -> Path:
        return self.estado / "vol" / nome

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

    @property
    def env_arq(self) -> Path:
        return self.raiz / "plataforma-infra" / ".env"


@pytest.fixture
def amb(tmp_path: Path) -> Ambiente:
    raiz = tmp_path / "repo"
    infra = raiz / "plataforma-infra"
    (infra / "deploy").mkdir(parents=True)
    shutil.copy(RAIZ / ".gitignore", raiz / ".gitignore")
    shutil.copy(INFRA / "compose.yaml", infra / "compose.yaml")
    shutil.copy(INFRA / "deploy" / "wa-mvp.sh", infra / "deploy" / "wa-mvp.sh")
    shutil.copy(INFRA / "deploy" / "ips-fixos.sh", infra / "deploy" / "ips-fixos.sh")
    shutil.copytree(INFRA / "deploy" / "politicas", infra / "deploy" / "politicas")
    subprocess.run(["git", "init", "-q", str(raiz)], check=True, capture_output=True, timeout=30)

    binarios = tmp_path / "bin"
    binarios.mkdir()
    for nome, corpo in (
        ("docker", FALSO_DOCKER),
        ("hermes", FALSO_HERMES),
        ("chown", FALSO_CHOWN),
        ("id", FALSO_ID),
    ):
        arq = binarios / nome
        arq.write_text(corpo)
        arq.chmod(arq.stat().st_mode | stat.S_IXUSR)
    estado = tmp_path / "estado"
    estado.mkdir()
    log = tmp_path / "arquivador.log"
    log.write_text(
        f"arquivador: iniciando\nCODIGO DE PAREAMENTO: {CODIGO}\narquivador: Conectado ao WhatsApp\n"
    )
    chamadas = tmp_path / "chamadas.txt"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FAKE_", "TEMPO_", "INTERVALO_"))}
    env.update(
        PATH=f"{binarios}:{os.environ['PATH']}",
        CHAMADAS=str(chamadas),
        ESTADO=str(estado),
        FAKE_TOKEN_INGEST=SENTINELA_INGEST,
        FAKE_TOKENS_AGENTE=SENTINELA_AGENTE,
        FAKE_LOG_ARQUIVADOR=str(log),
        TEMPO_PAREAMENTO="5",
        TEMPO_CONEXAO="5",
        INTERVALO_LOG="0.05",
    )
    return Ambiente(raiz, estado, chamadas, env)


def saida(r: subprocess.CompletedProcess[str]) -> str:
    return r.stdout + r.stderr


# --- sintaxe e estática
def test_sintaxe_bash_e_executavel() -> None:
    script = INFRA / "deploy" / "wa-mvp.sh"
    r = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, timeout=30, check=False)
    assert r.returncode == 0, r.stderr
    assert os.access(script, os.X_OK)
    assert "set -euo pipefail" in script.read_text()


def test_shellcheck_quando_instalado() -> None:
    """Sem shellcheck na máquina o teste não tem o que provar (a bancada tem; skip é proibido pelo portão)."""
    exe = shutil.which("shellcheck")
    if exe is None:
        return
    r = subprocess.run(
        [exe, "-S", "warning", str(INFRA / "deploy" / "wa-mvp.sh")],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert r.returncode == 0, r.stdout


def test_script_nao_ecoa_nem_guarda_token_em_arquivo() -> None:
    """Estático: sem `set -x`, sem redirecionar token para arquivo do host, sem ecoar o pipe de token."""
    texto = (INFRA / "deploy" / "wa-mvp.sh").read_text()
    codigo = "\n".join(ln for ln in texto.splitlines() if not ln.lstrip().startswith("#"))
    assert "set -x" not in codigo and "xtrace" not in codigo
    for ln in codigo.splitlines():
        if "token emitir" in ln:
            assert "$(" not in ln and "`" not in ln, ln  # nunca captura o token em variável do shell
    assert 'echo "$TOKEN' not in codigo


# --- argumentos e pré-condições
def test_sem_argumento_e_numero_invalido_dao_rc_2_sem_tocar_em_nada(amb: Ambiente) -> None:
    for argv in ([], ["a", "b"], ["123"], ["abc"], ["1" * 16]):
        r = amb.executar(argv)
        assert r.returncode == 2, (argv, saida(r))
        assert amb.linhas() == []
        assert "ERRO" in r.stderr or "uso:" in r.stderr
        assert not amb.env_arq.exists()


def test_exige_root(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_UID="1000")
    assert r.returncode == 1, saida(r)
    assert "root" in r.stderr
    assert not any("compose" in ln and " up " in ln for ln in amb.linhas())
    assert not amb.env_arq.exists()


def test_compose_antigo_aborta(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_COMPOSE_VERSAO="2.19.0")
    assert r.returncode == 1 and "2.20" in r.stderr, saida(r)
    r = amb.rodar(FAKE_COMPOSE_VERSAO="v2.20.0")
    assert r.returncode == 0, saida(r)


def test_falha_clara_sem_hermes_agent_e_nao_faz_nada(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_SEM_HERMES="1")
    assert r.returncode == 1, saida(r)
    assert "hermes-agent" in r.stderr and "não existe" in r.stderr
    linhas = amb.linhas()
    assert not any(ln.startswith("docker run") or " up " in ln or "exec" in ln for ln in linhas), linhas
    assert not amb.env_arq.exists()


def test_hermes_parado_tambem_falha_claro(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_HERMES_RODANDO="false")
    assert r.returncode == 1 and "não está rodando" in r.stderr, saida(r)
    assert not amb.env_arq.exists()


# --- .env
def test_env_gravado_com_numero_normalizado_modo_0600_e_ignorado_pelo_git(amb: Ambiente) -> None:
    r = amb.rodar("+55 (11) 99999-0000")
    assert r.returncode == 0, saida(r)
    assert amb.env_arq.read_text().splitlines() == [f"DONO_NUMERO={NUMERO}", f"PAREAR_NUMERO={NUMERO}"]
    assert stat.S_IMODE(amb.env_arq.stat().st_mode) == 0o600
    git = subprocess.run(
        ["git", "-C", str(amb.raiz), "status", "--porcelain", "--ignored"],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert "!! plataforma-infra/.env" in git.stdout
    assert not [ln for ln in git.stdout.splitlines() if ln.endswith(".env") and not ln.startswith("!!")]


def test_env_idempotente_atualiza_e_preserva_outras_chaves(amb: Ambiente) -> None:
    amb.env_arq.write_text("OUTRA=1\nDONO_NUMERO=111\n")
    assert amb.rodar().returncode == 0
    assert amb.rodar("5521988887777").returncode == 0
    linhas = amb.env_arq.read_text().splitlines()
    assert sorted(linhas) == ["DONO_NUMERO=5521988887777", "OUTRA=1", "PAREAR_NUMERO=5521988887777"]
    assert not list(amb.env_arq.parent.glob(".env.*")), "temporário esquecido"


def test_recusa_gravar_se_env_nao_esta_no_gitignore(amb: Ambiente) -> None:
    (amb.raiz / ".gitignore").write_text("*.pyc\n")
    r = amb.rodar()
    assert r.returncode == 1 and ".gitignore" in r.stderr, saida(r)
    assert not amb.env_arq.exists()


# --- caminho feliz: ordem e conteúdo
def test_ordem_dos_passos(amb: Ambiente) -> None:
    r = amb.rodar()
    assert r.returncode == 0, saida(r)
    i = amb.indice("inspect -f {{.State.Running}} hermes-agent")
    i = amb.indice("chown -R 10001:10001", i)
    i = amb.indice("chown -R 10003:10003", i)
    i = amb.indice("-v plataforma_broker-dados:/d", i)  # política
    i = amb.indice(" up -d --build --force-recreate --wait", i)
    assert linhas_tem(amb, i, "broker")
    i = amb.indice("up -d --no-build", i)
    # os dois lados de cada pipe (emitir | gravar) rodam ao mesmo tempo: a ordem entre eles não é definida
    i = max(
        amb.indice("token emitir arquivador --tipo ingest", i),
        amb.indice("-v plataforma_arquivador-sessao:/d", i),
    )
    i = max(
        amb.indice("token emitir mkt-powerdente", i),
        amb.indice("exec -i hermes-agent sh -c", i),
    )
    i = amb.indice("network connect --ip 10.231.10.10 plataforma_net-mcp hermes-agent", i)
    i = amb.indice("up -d --build --force-recreate arquivador", i)
    i = amb.indice("logs -f", i)
    amb.indice(" ps", i)
    assert amb.linhas()[-1].endswith(" ps")


def linhas_tem(amb: Ambiente, i: int, trecho: str) -> bool:
    return trecho in amb.linhas()[i]


def test_chown_usa_a_imagem_fixada_do_compose_e_container_restrito(amb: Ambiente) -> None:
    assert amb.rodar().returncode == 0
    compose = (INFRA / "compose.yaml").read_text()
    m = re.search(r"curlimages/curl:[^\"\s]+@sha256:[0-9a-f]{64}", compose)
    assert m
    runs = [ln for ln in amb.linhas() if ln.startswith("docker run")]
    assert len(runs) == 4  # chown do broker, chown do arquivador, política, token de ingest
    for ln in runs:
        assert m.group(0) in ln
        for trecho in (
            "--rm",
            "--network none",
            "--read-only",
            "--cap-drop ALL",
            "--user 0:0",
            "no-new-privileges",
        ):
            assert trecho in ln, (trecho, ln)
        assert "/var/run/docker.sock" not in ln and "-v /" not in ln, "só volume nomeado, nunca bind do host"


def test_dono_dos_volumes_e_politica_copiada(amb: Ambiente) -> None:
    assert amb.rodar().returncode == 0
    texto = "\n".join(amb.linhas())
    assert "chown -R 10001:10001" in texto and "chown -R 10003:10003" in texto
    copiada = amb.volume("plataforma_broker-dados") / "politicas" / "mkt-powerdente.yaml"
    original = INFRA / "deploy" / "politicas" / "mkt-powerdente.yaml"
    assert copiada.read_text() == original.read_text()
    assert 'grupos_com_privados_por_nome: ["Power Communication"]' in copiada.read_text()


def test_token_de_ingest_vai_para_o_volume_do_arquivador_0600(amb: Ambiente) -> None:
    assert amb.rodar().returncode == 0
    arq = amb.volume("plataforma_arquivador-sessao") / "ingest-token"
    assert arq.read_text() == SENTINELA_INGEST  # sem quebra de linha
    assert stat.S_IMODE(arq.stat().st_mode) == 0o600
    assert "chown 10003:10003 " in "\n".join(amb.linhas())
    assert sorted(p.name for p in arq.parent.iterdir()) == ["ingest-token"], "sem temporários no volume"


def test_token_do_agente_vai_pelo_cli_do_hermes_via_stdin(amb: Ambiente) -> None:
    assert amb.rodar().returncode == 0
    args = (amb.estado / "hermes-args-1").read_text().splitlines()
    assert args == ["-p", "mkt-powerdente", "config", "set", "BROKER_TOKEN", SENTINELA_AGENTE]
    assert any("exec -i hermes-agent sh -c" in ln for ln in amb.linhas())


@pytest.mark.parametrize("rc", [0, 1])
def test_token_nunca_aparece_na_tela_nem_no_host(amb: Ambiente, rc: int) -> None:
    r = amb.rodar(FAKE_HERMES_RC=str(rc))
    assert (r.returncode == 0) == (rc == 0), saida(r)
    for segredo in (SENTINELA_INGEST, SENTINELA_AGENTE):
        assert segredo not in r.stdout and segredo not in r.stderr
        assert segredo not in amb.chamadas.read_text(), "token no argv do docker do host"
        for arq in amb.raiz.rglob("*"):
            if arq.is_file() and ".git/" not in arq.as_posix():
                assert segredo not in arq.read_text(errors="replace"), arq
    assert "não exibido" in r.stdout or rc != 0


def test_token_com_traco_inicial_e_descartado_e_reemitido(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_TOKENS_AGENTE=f"{SENTINELA_TRACO},{SENTINELA_AGENTE}")
    assert r.returncode == 0, saida(r)
    assert not (amb.estado / "hermes-args-1").exists(), "o hermes nunca recebe token com '-' inicial"
    assert (amb.estado / "hermes-args-2").read_text().splitlines()[-1] == SENTINELA_AGENTE
    revogacoes = [ln for ln in amb.linhas() if "token revogar mkt-powerdente" in ln]
    assert len(revogacoes) == 2  # uma antes de cada tentativa: o descartado é revogado
    assert SENTINELA_TRACO not in saida(r)


def test_so_tokens_com_traco_falha_sem_vazar(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_TOKENS_AGENTE=SENTINELA_TRACO)
    assert r.returncode == 1 and "mkt-powerdente" in r.stderr, saida(r)
    assert SENTINELA_TRACO not in saida(r)


def test_perfil_inexistente_falha_com_mensagem_clara(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_HERMES_RC="1")
    assert r.returncode == 1, saida(r)
    assert "perfil" in r.stderr and "mkt-powerdente" in r.stderr
    assert not any("network connect" in ln for ln in amb.linhas()), "não segue adiante com perfil sem token"


def test_token_de_ingest_invalido_nao_vira_arquivo(amb: Ambiente) -> None:
    r = amb.rodar(**{"FAKE_TOKEN_INGEST": "curto"})
    assert r.returncode == 1 and "ingest" in r.stderr, saida(r)
    assert not (amb.volume("plataforma_arquivador-sessao") / "ingest-token").exists()
    assert not any("emitir mkt-powerdente" in ln for ln in amb.linhas())


def test_falha_ao_emitir_token_de_ingest_aborta(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_EMITIR_RC="1", FAKE_TOKEN_INGEST="")
    assert r.returncode == 1 and "ingest" in r.stderr, saida(r)
    assert not any("up -d --build --force-recreate arquivador" in ln for ln in amb.linhas())


# --- rede
def test_network_connect_e_mostra_o_ip_do_broker(amb: Ambiente) -> None:
    r = amb.rodar()
    assert r.returncode == 0, saida(r)
    esperada = "network connect --ip 10.231.10.10 plataforma_net-mcp hermes-agent"
    assert sum(esperada in ln for ln in amb.linhas()) == 1
    assert "10.231.10.2" in r.stdout and "8700" in r.stdout


def test_hermes_agent_so_entra_na_net_mcp(amb: Ambiente) -> None:
    """Nunca na net-ingest nem nas redes de egress: sem alcance ao ingest nem à internet por dentro."""
    assert amb.rodar().returncode == 0
    conexoes = [ln for ln in amb.linhas() if "network connect" in ln]
    assert conexoes == ["docker network connect --ip 10.231.10.10 plataforma_net-mcp hermes-agent"]


def test_network_connect_idempotente_ja_conectado_nao_chama(amb: Ambiente) -> None:
    amb.ocupa("plataforma_net-mcp", "hermes-agent", "10.231.10.10")
    r = amb.rodar()
    assert r.returncode == 0, saida(r)
    assert not any("network connect" in ln or "network disconnect" in ln for ln in amb.linhas())
    assert "já estava conectado" in r.stdout


def test_network_connect_ignora_already_exists(amb: Ambiente) -> None:
    r = amb.rodar(
        FAKE_CONNECT_ERRO="Error response from daemon: endpoint with name hermes-agent already exists"
    )
    assert r.returncode == 0, saida(r)
    assert "já estava conectado" in r.stdout


def test_network_connect_outro_erro_falha(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_CONNECT_ERRO="Error response from daemon: network not found")
    assert r.returncode == 1 and "network not found" in r.stderr, saida(r)


def test_rede_net_mcp_antiga_desconecta_o_hermes_antes_do_up(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_REDE_SUBNET="172.20.0.0/16 ")
    assert r.returncode == 0, saida(r)
    d = amb.indice("network disconnect -f plataforma_net-mcp hermes-agent")
    baixa = amb.indice(" down --remove-orphans", d)
    assert baixa < amb.indice("up -d --build --force-recreate --wait")


def test_rede_net_ingest_antiga_derruba_o_projeto_sem_apagar_volumes(amb: Ambiente) -> None:
    """Caso real do host (pedido 002): net-ingest da fase 0 sem sub-rede fixa, ainda usada pelo arquivador."""
    r = amb.rodar(FAKE_REDE_SUBNET_INGEST="172.27.0.0/16 ")
    assert r.returncode == 0, saida(r)
    baixa = amb.indice(" down --remove-orphans")
    assert baixa < amb.indice("up -d --build --force-recreate --wait")
    descidas = [ln for ln in amb.linhas() if " down" in ln]
    assert descidas and not any(" -v" in ln or "--volumes" in ln for ln in descidas)


def test_rede_net_mcp_nova_nao_desconecta(amb: Ambiente) -> None:
    assert amb.rodar().returncode == 0
    assert not any("network disconnect" in ln for ln in amb.linhas())
    assert not any(" down" in ln for ln in amb.linhas())


# --- broker e arquivador
def test_broker_que_nao_fica_saudavel_aborta_antes_dos_tokens(amb: Ambiente) -> None:
    r = amb.rodar(FAKE_UP_BROKER_RC="1")
    assert r.returncode == 1 and "broker" in r.stderr, saida(r)
    assert "broker: erro de partida" in r.stdout
    assert not any("token emitir" in ln for ln in amb.linhas())


def test_mostra_o_codigo_e_a_instrucao(amb: Ambiente) -> None:
    r = amb.rodar()
    assert r.returncode == 0, saida(r)
    assert f"CODIGO DE PAREAMENTO: {CODIGO}" in r.stdout
    assert "Aparelhos conectados > Conectar aparelho > Conectar com número de telefone" in r.stdout
    assert "CONECTADO" in r.stdout


def test_ja_pareado_so_diz_conectado(amb: Ambiente, tmp_path: Path) -> None:
    log = tmp_path / "pareado.log"
    log.write_text("arquivador: sessão restaurada\narquivador: conectado ao WhatsApp\n")
    r = amb.rodar(FAKE_LOG_ARQUIVADOR=str(log))
    assert r.returncode == 0, saida(r)
    assert "CODIGO" not in r.stdout and "já pareado" in r.stdout


def test_desconectado_nao_conta_como_conectado(amb: Ambiente, tmp_path: Path) -> None:
    log = tmp_path / "desc.log"
    log.write_text("arquivador: desconectado, tentando de novo\n")
    r = amb.rodar(FAKE_LOG_ARQUIVADOR=str(log))
    assert r.returncode == 0, saida(r)
    assert "já pareado" not in r.stdout and "AVISO" in r.stdout


def test_sem_codigo_no_prazo_avisa_sem_falhar(amb: Ambiente, tmp_path: Path) -> None:
    log = tmp_path / "vazio.log"
    log.write_text("")
    r = amb.rodar(FAKE_LOG_ARQUIVADOR=str(log), TEMPO_PAREAMENTO="1")
    assert r.returncode == 0, saida(r)
    assert "nem código nem 'conectado'" in r.stdout
    assert amb.linhas()[-1].endswith(" ps")


def test_codigo_sem_conexao_avisa_que_pode_ter_expirado(amb: Ambiente, tmp_path: Path) -> None:
    log = tmp_path / "so-codigo.log"
    log.write_text(f"CODIGO DE PAREAMENTO: {CODIGO}\n")
    r = amb.rodar(FAKE_LOG_ARQUIVADOR=str(log), TEMPO_CONEXAO="1")
    assert r.returncode == 0, saida(r)
    assert CODIGO in r.stdout and "rode o script de novo" in r.stdout


def test_rerodar_e_idempotente(amb: Ambiente) -> None:
    assert amb.rodar().returncode == 0
    antes = (amb.volume("plataforma_arquivador-sessao") / "ingest-token").read_text()
    r = amb.rodar(FAKE_JA_CONECTADO="1")
    assert r.returncode == 0, saida(r)
    assert (amb.volume("plataforma_arquivador-sessao") / "ingest-token").read_text() == antes
    assert amb.env_arq.read_text().count("DONO_NUMERO=") == 1


def test_outros_servicos_existem_no_compose() -> None:
    """A lista que o script sobe depois de recriar redes só pode citar serviços que existem no compose."""
    import yaml

    compose = yaml.safe_load((INFRA / "compose.yaml").read_text())
    m = re.search(r"OUTROS_SERVICOS=\(([^)]*)\)", (INFRA / "deploy" / "wa-mvp.sh").read_text())
    assert m
    nomes = set(m.group(1).split())
    assert nomes <= set(compose["services"])
    # verificador/mensageiro: envio.sh; hermes-operadores e casa-gestor (têm segredos): casa.sh
    esperado = set(compose["services"]) - {"broker", "arquivador", "verificador", "mensageiro"}
    assert nomes == esperado - {"hermes-operadores", "casa-gestor"}


def test_nome_do_container_do_hermes_por_variavel(amb: Ambiente) -> None:
    """No host real o container se chama como o compose do WebUI manda (ex.: <projeto>-hermes-agent-1)."""
    nome = "hermes-webui-xyz-hermes-agent-1"
    r = amb.rodar(HERMES_CONTAINER=nome)
    assert r.returncode == 0, saida(r)
    assert amb.indice(f"inspect -f {{{{.State.Running}}}} {nome}") >= 0
    assert amb.indice(f"exec -i {nome} sh -c") >= 0
    assert amb.indice(f"network connect --ip 10.231.10.10 plataforma_net-mcp {nome}") >= 0
    assert not any(ln.endswith(" hermes-agent") for ln in amb.linhas())


def test_arquivador_no_ip_fixo_do_broker_sai_antes_do_up_e_volta_depois(amb: Ambiente) -> None:
    amb.ocupa("plataforma_net-ingest", "plataforma-arquivador-1", "10.231.11.2")
    amb.rotula("plataforma-arquivador-1", "arquivador")
    r = amb.rodar()
    assert r.returncode == 0, saida(r)
    i_broker = amb.indice("--wait-timeout 180 broker")
    assert amb.indice("docker rm -f plataforma-arquivador-1") < i_broker
    i_religa = amb.indice("up -d --no-build arquivador", i_broker)
    assert amb.indice("up -d --build --force-recreate arquivador", i_religa) > i_religa
