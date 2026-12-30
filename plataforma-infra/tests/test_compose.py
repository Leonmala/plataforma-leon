"""Testes de configuração do compose da plataforma (fase 0, aceites A0.4, A0.5, A0.6b, A0.8) e do MVP
do arquivo WhatsApp (broker e arquivador reais: build, IPs fixos, escuta só no IP da rede de cada um).

Só leem os arquivos: o comportamento real (leitura cruzada, egress, restart, build) é provado no host
por verificar/fase-0.sh e verificar/wa-mvp.sh.
"""

import ipaddress
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

COMPOSE = Path(__file__).resolve().parents[1] / "compose.yaml"

SERVICOS = {
    "broker",
    "verificador",
    "arquivador",
    "midia-worker",
    "mensageiro",
    "hermes-operadores",
    "casa-gestor",
    "egress-proxy",
}

REDES = {
    "net-mcp": {"hermes-operadores", "broker", "casa-gestor"},
    "net-ingest": {"arquivador", "broker"},
    "net-ingest-midia": {"midia-worker", "broker"},
    "net-aprov": {"broker", "verificador", "mensageiro"},
    "net-casa": {"broker", "casa-gestor"},
    "egress-broker": {"broker", "egress-proxy"},
    "egress-arquivador": {"arquivador", "egress-proxy"},
    "egress-midia-worker": {"midia-worker", "egress-proxy"},
    "egress-mensageiro": {"mensageiro", "egress-proxy"},
    "egress-hermes-operadores": {"hermes-operadores", "egress-proxy"},
    "egress-casa-gestor": {"casa-gestor", "egress-proxy"},
    "saida": {"egress-proxy"},
}

WHATSAPP = {".whatsapp.net", ".whatsapp.com"}
EGRESS = {
    "broker": {".googleapis.com", "accounts.google.com"},
    "arquivador": WHATSAPP,
    "midia-worker": WHATSAPP,
    "mensageiro": WHATSAPP,
    "hermes-operadores": {
        "api.anthropic.com",
        "api.deepseek.com",
        "generativelanguage.googleapis.com",
        "api.telegram.org",
    },
    "casa-gestor": {"github.com"},
}

PROXY_URL = "http://egress-proxy:3128"
RAIZ_REPO = COMPOSE.parents[1]
REAIS = {
    "broker": {"pasta": "plataforma-broker", "uid": "10001"},
    "arquivador": {"pasta": "wa-dispositivos", "uid": "10003"},
}
# envio (JID): verificador = imagem do broker; mensageiro = imagem do arquivador; ambos com `command:`
ENVIO = {
    "verificador": {"pasta": "plataforma-broker", "uid": "10002"},
    "mensageiro": {"pasta": "wa-dispositivos", "uid": "10005"},
}
COM_BUILD = {**REAIS, **ENVIO}
# a casa dos agentes: DOIS serviços da mesma imagem (casa/Dockerfile), mesmo uid (dividem o casa-hermes)
CASA = {"hermes-operadores": "gateway", "casa-gestor": "gestor"}
PLACEHOLDERS = SERVICOS - set(COM_BUILD) - set(CASA) - {"egress-proxy"}


@pytest.fixture(scope="module")
def compose() -> dict[str, Any]:
    dados = yaml.safe_load(COMPOSE.read_text())
    assert isinstance(dados, dict)
    return dados


@pytest.fixture(scope="module")
def servicos(compose: dict[str, Any]) -> dict[str, dict[str, Any]]:
    s = compose["services"]
    assert isinstance(s, dict)
    return s


@pytest.fixture(scope="module")
def squid(compose: dict[str, Any]) -> list[str]:
    arquivo = COMPOSE.parent / compose["configs"]["squid-conf"]["file"]
    linhas = [ln.strip() for ln in arquivo.read_text().splitlines()]
    return [ln for ln in linhas if ln and not ln.startswith("#")]


def redes_do(servico: dict[str, Any]) -> set[str]:
    r = servico.get("networks")
    assert r, "todo serviço declara as redes (senão entra na rede default)"
    return set(r)


def test_servicos_esperados(servicos: dict[str, dict[str, Any]]) -> None:
    assert set(servicos) == SERVICOS


def test_redes_exatamente_por_par(compose: dict[str, Any], servicos: dict[str, dict[str, Any]]) -> None:
    membros: dict[str, set[str]] = {}
    for nome, s in servicos.items():
        for rede in redes_do(s):
            membros.setdefault(rede, set()).add(nome)
    assert membros == REDES
    assert set(compose["networks"]) == set(REDES)
    for rede, quem in membros.items():
        assert len(quem) <= (3 if rede in ("net-aprov", "net-mcp") else 2), rede


def test_so_a_rede_saida_tem_internet(compose: dict[str, Any]) -> None:
    for nome, rede in compose["networks"].items():
        if nome == "saida":
            assert not rede.get("internal", False)
        else:
            assert rede.get("internal") is True, f"{nome} precisa de internal: true"


def test_sem_socket_docker_privileged_ou_namespace_do_host(servicos: dict[str, dict[str, Any]]) -> None:
    for nome, s in servicos.items():
        assert not s.get("privileged", False), nome
        for chave in ("network_mode", "pid", "ipc", "userns_mode", "uts"):
            assert chave not in s, f"{nome}: {chave}"
        assert "devices" not in s, nome
        assert "cap_add" not in s, nome
        assert "docker.sock" not in yaml.safe_dump(s), nome


def test_endurecimento(servicos: dict[str, dict[str, Any]]) -> None:
    for nome, s in servicos.items():
        assert s.get("read_only") is True, nome
        assert s.get("cap_drop") == ["ALL"], nome
        assert "no-new-privileges:true" in s.get("security_opt", []), nome
        assert s.get("restart") == "unless-stopped", nome
        assert s.get("healthcheck", {}).get("test"), nome


def test_uid_proprio_por_servico(servicos: dict[str, dict[str, Any]]) -> None:
    """Um uid por serviço. Exceção única: os dois da casa dividem o volume casa-hermes (mesmo uid)."""
    uids: dict[str, str] = {}
    for nome, s in servicos.items():
        user = str(s.get("user", ""))
        m = re.fullmatch(r"(\d+):(\d+)", user)
        assert m, f"{nome}: user numérico uid:gid"
        assert int(m.group(1)) >= 1000, nome
        assert m.group(1) == m.group(2), nome
        uids.setdefault(m.group(1), nome)
        if m.group(1) in uids and uids[m.group(1)] != nome:
            assert {uids[m.group(1)], nome} == set(CASA), f"uid {m.group(1)} repetido: {nome}"
    assert [n for n, s in servicos.items() if str(s["user"]).startswith("10006:")] == list(CASA)


def test_volume_nomeado_e_exclusivo(compose: dict[str, Any], servicos: dict[str, dict[str, Any]]) -> None:
    """Cada volume tem um só dono. Exceção: casa-hermes é da casa e do gestor que a aplica."""
    donos: dict[str, set[str]] = {}
    for nome, s in servicos.items():
        for v in s.get("volumes", []):
            assert isinstance(v, dict), f"{nome}: volume na forma longa"
            assert v.get("type") in ("volume", "tmpfs"), f"{nome}: sem bind do host"
            if v["type"] == "volume":
                donos.setdefault(v["source"], set()).add(nome)
    assert set(donos) == set(compose.get("volumes", {}))
    for volume, quem in donos.items():
        esperado = set(CASA) if volume == "casa-hermes" else None
        assert len(quem) == 1 or quem == esperado, f"volume {volume} em {sorted(quem)}"
    assert donos["casa-gestor"] == {"casa-gestor"}, "tokens admin/status e chaves: só o gestor monta"


def test_sem_portas_publicadas(servicos: dict[str, dict[str, Any]]) -> None:
    for nome, s in servicos.items():
        assert "ports" not in s, nome


def test_imagens_fixadas_por_digest(servicos: dict[str, dict[str, Any]]) -> None:
    """Imagem de terceiros: tag + digest. Serviço com build: sem `image` (a base é fixada no Dockerfile)."""
    for nome, s in servicos.items():
        if nome in COM_BUILD or nome in CASA:
            assert "image" not in s, nome
            assert s.get("build"), nome
        else:
            assert re.search(r"@sha256:[0-9a-f]{64}$", s["image"]), nome
            assert "build" not in s, nome


def test_clientes_saem_so_pelo_proxy(servicos: dict[str, dict[str, Any]]) -> None:
    for nome, s in servicos.items():
        env = s.get("environment", {})
        if nome in EGRESS:
            assert env.get("HTTPS_PROXY") == PROXY_URL, nome
        elif nome != "egress-proxy":
            assert "HTTPS_PROXY" not in env, nome


def acls(squid: list[str]) -> dict[str, tuple[str, list[str]]]:
    saida: dict[str, tuple[str, list[str]]] = {}
    for ln in squid:
        partes = ln.split()
        if partes[0] == "acl":
            saida[partes[1]] = (partes[2], partes[3:])
    return saida


def test_proxy_dominios_por_cliente(squid: list[str]) -> None:
    a = acls(squid)
    permissoes = [ln.split()[2:] for ln in squid if ln.startswith("http_access allow")]
    vistos = {}
    for regra in permissoes:
        assert len(regra) == 2, regra
        cli, dst = regra
        assert a[cli][0] == "src" and a[dst][0] == "dstdomain", regra
        servico = cli.removeprefix("cli_")
        vistos[servico] = set(a[dst][1])
    assert vistos == EGRESS


def test_proxy_subrede_bate_com_a_rede(compose: dict[str, Any], squid: list[str]) -> None:
    a = acls(squid)
    for servico in EGRESS:
        ipam = compose["networks"][f"egress-{servico}"]["ipam"]["config"]
        assert a[f"cli_{servico}"] == ("src", [ipam[0]["subnet"]]), servico


def test_proxy_so_https_e_nega_o_resto(squid: list[str]) -> None:
    regras = [ln for ln in squid if ln.startswith("http_access")]
    assert regras[0] == "http_access deny !CONNECT"
    assert regras[1] == "http_access deny CONNECT !SSL_ports"
    assert regras[-1] == "http_access deny all"
    assert "http_port 3128" in squid


def test_proxy_sem_pinger_icmp(squid: list[str]) -> None:
    """Sem CAP_NET_RAW o pinger ICMP dá FATAL no cache.log (host, 2026-12-23): desligado."""
    assert "pinger_enable off" in squid


def test_limite_de_processos(servicos: dict[str, dict[str, Any]]) -> None:
    """Um loop que dispara processos não pode esgotar os PIDs do host (revisão G10 do PR #4)."""
    for nome, s in servicos.items():
        limite = s.get("pids_limit")
        assert isinstance(limite, int) and 0 < limite <= 256, nome


def test_containers_vazios_sem_shell_nem_interpolacao(servicos: dict[str, dict[str, Any]]) -> None:
    for nome in PLACEHOLDERS:
        s = servicos[nome]
        assert s.get("init") is True, nome
        assert s.get("entrypoint") == ["sleep", "2147483647"], nome


def test_sem_volumes_from_nem_volume_disfarcado_de_bind(
    compose: dict[str, Any], servicos: dict[str, dict[str, Any]]
) -> None:
    for nome, s in servicos.items():
        assert "volumes_from" not in s, nome
    for nome, v in compose.get("volumes", {}).items():
        assert not v or not (v.get("driver") or v.get("driver_opts") or v.get("external")), nome


SQUID_BIN = "/usr/sbin/squid-gnutls"


def test_config_do_squid_e_arquivo_e_o_arquivo_existe(
    compose: dict[str, Any], servicos: dict[str, dict[str, Any]]
) -> None:
    """read_only: true + configs.content é recusado pelo compose: só `file` é aceito (achado da tarefa 4)."""
    assert compose["configs"]["squid-conf"] == {"file": "./egress/squid.conf"}
    assert (COMPOSE.parent / "egress" / "squid.conf").is_file()
    montagens = servicos["egress-proxy"]["configs"]
    assert montagens == [{"source": "squid-conf", "target": "/etc/squid/squid.conf"}]


def test_proxy_usa_o_binario_squid_gnutls(servicos: dict[str, dict[str, Any]]) -> None:
    """A imagem não tem `squid` no PATH nem pebble utilizável com o tmpfs: entrypoint e healthcheck diretos"""
    proxy = servicos["egress-proxy"]
    assert proxy["entrypoint"] == [SQUID_BIN, "-f", "/etc/squid/squid.conf", "-NYC"]
    assert proxy["healthcheck"]["test"] == ["CMD", SQUID_BIN, "-k", "check"]


def test_proxy_sem_tmpfs_do_pebble_e_com_init(servicos: dict[str, dict[str, Any]]) -> None:
    proxy = servicos["egress-proxy"]
    alvos = {v["target"] for v in proxy["volumes"]}
    assert "/var/lib/pebble" not in alvos
    assert {"/run", "/var/log/squid", "/var/spool/squid", "/tmp"} <= alvos
    assert proxy.get("init") is True


def test_squid_repete_max_filedescriptors(squid: list[str]) -> None:
    assert "max_filedescriptors 1024" in squid


# --- MVP do arquivo WhatsApp: serviços reais
def _dockerfile(nome: str) -> str:
    return (RAIZ_REPO / REAIS[nome]["pasta"] / "Dockerfile").read_text()


def _env(servicos: dict[str, dict[str, Any]], nome: str) -> dict[str, str]:
    env = servicos[nome]["environment"]
    assert isinstance(env, dict)
    return {k: str(v) for k, v in env.items()}


def _ip_na_rede(servicos: dict[str, dict[str, Any]], nome: str, rede: str) -> str:
    redes = servicos[nome]["networks"]
    assert isinstance(redes, dict), f"{nome}: redes na forma de mapa para fixar o IP"
    return str(redes[rede]["ipv4_address"])


@pytest.mark.parametrize("nome", sorted(REAIS))
def test_servico_real_tem_build_user_e_dockerfile(servicos: dict[str, dict[str, Any]], nome: str) -> None:
    s = servicos[nome]
    pasta = REAIS[nome]["pasta"]
    assert s["user"] == f"{REAIS[nome]['uid']}:{REAIS[nome]['uid']}"
    assert s["build"]["dockerfile"] == "Dockerfile"
    contexto = (COMPOSE.parent / s["build"]["context"]).resolve()
    assert contexto == RAIZ_REPO / pasta
    assert (contexto / "Dockerfile").is_file() and (contexto / ".dockerignore").is_file()
    assert s.get("init") is True
    assert "entrypoint" not in s, (
        "o comando vem do CMD do Dockerfile (python -m plataforma_broker serve / node)"
    )
    assert "command" not in s


@pytest.mark.parametrize("nome", sorted(REAIS))
def test_dockerfile_normaliza_permissoes_do_codigo(nome: str) -> None:
    # O COPY leva o modo dos arquivos do clone; um git pull com umask 077 deixou o código 0600 e o broker (uid
    # 10001) não conseguiu lê-lo (pedido 007). A etapa final deixa o código legível e sem escrita alheia.
    texto = _dockerfile(nome)
    final = texto[texto.rindex("\nFROM ") :]
    antes_do_user = final[: final.rindex("\nUSER ")]
    assert "chmod -R a+rX,go-w /app" in antes_do_user


@pytest.mark.parametrize("nome", sorted(REAIS))
def test_dockerfile_base_fixada_usuario_e_comando(nome: str) -> None:
    texto = _dockerfile(nome)
    uid = REAIS[nome]["uid"]
    base = "python:3.12" if nome == "broker" else "node:20"
    assert re.search(rf"^ARG \w+={re.escape(base)}[\w.]*-slim@sha256:[0-9a-f]{{64}}$", texto, re.MULTILINE)
    froms = re.findall(r"^FROM (\S+)", texto, re.MULTILINE)
    assert froms and all(f.startswith("${") for f in froms), "toda etapa parte da base fixada pelo ARG"
    assert not re.search(r"^FROM .*:latest", texto, re.MULTILINE)
    assert re.search(rf"^USER {uid}:{uid}$", texto, re.MULTILINE)
    assert f"--uid {uid}" in texto
    assert "curl" not in texto and "wget" not in texto and "ADD http" not in texto
    assert "sudo" not in texto and "chmod 777" not in texto
    ultimo_from = texto.rindex("\nFROM ")
    assert texto.rindex("\nUSER ") > ultimo_from, "o USER fica na etapa final"
    if nome == "broker":
        assert 'CMD ["python", "-m", "plataforma_broker", "serve"]' in texto
        assert "uv sync --locked --no-dev" in texto
        assert re.search(r"COPY --from=ghcr\.io/astral-sh/uv:\d+\.\d+\.\d+@sha256:[0-9a-f]{64} ", texto)
        assert "DADOS_DIR=/dados" in texto
    else:
        assert 'CMD ["node", "dist/arquivador/main.js"]' in texto
        assert "npm ci --omit=dev" in texto and "npm run build" in texto
        assert "COPY --from=build /app/dist ./dist" in texto
        assert re.search(r"^RUN npm ci --no-audit", texto, re.MULTILINE)


@pytest.mark.parametrize("nome", sorted(REAIS))
def test_dockerignore_so_deixa_entrar_o_necessario(nome: str) -> None:
    linhas = [
        ln.strip()
        for ln in (RAIZ_REPO / REAIS[nome]["pasta"] / ".dockerignore").read_text().splitlines()
        if ln.strip() and not ln.startswith("#")
    ]
    assert linhas[0] == "*", "nega tudo e libera só o necessário (nunca .env, sessões, dados)"
    liberados = {ln[1:] for ln in linhas if ln.startswith("!")}
    assert "src/" in liberados
    assert not {x for x in liberados if x.startswith((".env", "data", "sessions", ".git"))}


def test_broker_escuta_so_no_ip_de_cada_rede(
    compose: dict[str, Any], servicos: dict[str, dict[str, Any]]
) -> None:
    env = _env(servicos, "broker")
    ip_mcp = _ip_na_rede(servicos, "broker", "net-mcp")
    ip_ingest = _ip_na_rede(servicos, "broker", "net-ingest")
    assert env["MCP_HOST"] == ip_mcp and env["INGEST_HOST"] == ip_ingest
    assert (env["MCP_PORT"], env["INGEST_PORT"]) == ("8700", "8701")
    assert env["DADOS_DIR"] == "/dados"
    assert ip_mcp != ip_ingest
    for rede, ip in (("net-mcp", ip_mcp), ("net-ingest", ip_ingest)):
        sub = ipaddress.ip_network(compose["networks"][rede]["ipam"]["config"][0]["subnet"])
        assert ipaddress.ip_address(ip) in sub and ipaddress.ip_address(ip) != sub.network_address + 1, rede
    for host in (env["MCP_HOST"], env["INGEST_HOST"]):
        assert host not in ("0.0.0.0", "::", "")  # noqa: S104


def test_subredes_fixas_nao_colidem(compose: dict[str, Any]) -> None:
    subs = {
        nome: ipaddress.ip_network(r["ipam"]["config"][0]["subnet"])
        for nome, r in compose["networks"].items()
        if r.get("ipam")
    }
    assert {"net-mcp", "net-ingest", "net-aprov", "net-casa", "egress-casa-gestor"} <= set(subs)
    todas = list(subs.values())
    for i, a in enumerate(todas):
        for b in todas[i + 1 :]:
            assert not a.overlaps(b), (a, b)


def test_arquivador_fala_com_o_broker_so_pela_ingest(servicos: dict[str, dict[str, Any]]) -> None:
    env = _env(servicos, "arquivador")
    ip_ingest = _ip_na_rede(servicos, "broker", "net-ingest")
    assert env["BROKER_INGEST_URL"] == f"http://{ip_ingest}:{_env(servicos, 'broker')['INGEST_PORT']}"
    assert env["INGEST_TOKEN_FILE"] == "/dados/ingest-token"  # noqa: S105 (caminho, não segredo)
    assert env["SESSAO_DIR"] == "/dados/sessao" and env["FILA_DIR"] == "/dados/fila"
    assert ip_ingest in env["NO_PROXY"].split(","), "o broker é falado direto, nunca pelo proxy"
    assert env["HTTPS_PROXY"] == PROXY_URL
    assert redes_do(servicos["arquivador"]) == {"net-ingest", "egress-arquivador"}
    assert "net-mcp" not in redes_do(servicos["arquivador"])


def test_so_o_broker_fala_com_a_net_mcp_e_a_net_ingest(servicos: dict[str, dict[str, Any]]) -> None:
    """Na net-mcp: broker, hermes-operadores e o status do gestor. A ingest só tem arquivador e broker."""
    for nome, s in servicos.items():
        redes = redes_do(s)
        if nome not in ("arquivador", "broker"):
            assert "net-ingest" not in redes, nome
        if nome not in ("hermes-operadores", "broker", "casa-gestor"):
            assert "net-mcp" not in redes, nome
    assert {n for n, s in servicos.items() if "net-ingest" in redes_do(s)} == {"arquivador", "broker"}


def test_numeros_vem_do_env_do_host_nunca_literais(servicos: dict[str, dict[str, Any]]) -> None:
    assert _env(servicos, "broker")["DONO_NUMERO"] == "${DONO_NUMERO:-}"
    assert _env(servicos, "arquivador")["PAREAR_NUMERO"] == "${PAREAR_NUMERO:-}"
    for nome in COM_BUILD:
        for chave, valor in _env(servicos, nome).items():
            assert not re.search(r"\d{10,}", valor), f"{nome}.{chave}: número literal no compose"
            assert not re.search(r"(?i)token|senha|secret", chave) or chave.endswith("_FILE"), (nome, chave)


def test_env_do_host_esta_no_gitignore() -> None:
    linhas = {ln.strip() for ln in (RAIZ_REPO / ".gitignore").read_text().splitlines()}
    assert ".env" in linhas and ".env.*" in linhas
    assert not (COMPOSE.parent / ".env").exists() or ".env" in linhas


def test_arquivador_espera_o_proxy_e_nao_publica_nada(servicos: dict[str, dict[str, Any]]) -> None:
    dep = servicos["arquivador"]["depends_on"]
    assert dep["egress-proxy"]["condition"] == "service_healthy"
    for nome in COM_BUILD:
        assert "ports" not in servicos[nome] and "expose" not in servicos[nome], nome


def test_healthcheck_do_broker_sem_curl_e_do_arquivador_sem_shell(
    servicos: dict[str, dict[str, Any]],
) -> None:
    broker = servicos["broker"]["healthcheck"]["test"]
    assert broker[:3] == ["CMD", "python", "-c"] and "socket" in broker[3]
    assert "MCP_HOST" in broker[3] and "INGEST_HOST" in broker[3]
    assert "curl" not in " ".join(broker)
    arquivador = servicos["arquivador"]["healthcheck"]["test"]
    assert arquivador[:2] == ["CMD", "node"]
    for nome in COM_BUILD:
        hc = servicos[nome]["healthcheck"]
        assert hc.get("start_period"), nome
        assert "$" not in " ".join(hc["test"]), "o compose interpolaria o $"


def test_pids_limit_dos_reais_continua_baixo(servicos: dict[str, dict[str, Any]]) -> None:
    for nome in COM_BUILD:
        assert 0 < servicos[nome]["pids_limit"] <= 128, nome


def _dominio_cobre(padrao: str, host: str) -> bool:
    """dstdomain do squid: `.x.y` cobre x.y e todos os subdomínios; sem ponto, só o host exato."""
    if padrao.startswith("."):
        return host == padrao[1:] or host.endswith(padrao)
    return host == padrao


@pytest.mark.parametrize(
    "host", ["web.whatsapp.com", "g.whatsapp.net", "mmg.whatsapp.net", "static.whatsapp.net"]
)
def test_proxy_cobre_os_hosts_do_websocket_do_whatsapp(squid: list[str], host: str) -> None:
    dominios = acls(squid)["dst_arquivador"][1]
    assert any(_dominio_cobre(d, host) for d in dominios), host
    assert not any(_dominio_cobre(d, "example.com") for d in dominios)
    assert not any(_dominio_cobre(d, "raw.githubusercontent.com") for d in dominios)


# --- envio com aprovação pelo JID (net-aprov: broker .2, verificador .3, mensageiro .4)
IPS_APROV = {"broker": "10.231.12.2", "verificador": "10.231.12.3", "mensageiro": "10.231.12.4"}
PORTAS_APROV = {"broker": "8702", "verificador": "8800", "mensageiro": "8801"}


def test_net_aprov_interna_com_subrede_e_ips_fixos(
    compose: dict[str, Any], servicos: dict[str, dict[str, Any]]
) -> None:
    rede = compose["networks"]["net-aprov"]
    assert rede["internal"] is True
    assert rede["ipam"]["config"] == [{"subnet": "10.231.12.0/24"}]
    assert "net-interno" not in compose["networks"]
    for nome, ip in IPS_APROV.items():
        assert _ip_na_rede(servicos, nome, "net-aprov") == ip, nome


def test_interno_do_broker_escuta_so_no_ip_da_net_aprov(servicos: dict[str, dict[str, Any]]) -> None:
    env = _env(servicos, "broker")
    assert (env["INTERNO_HOST"], env["INTERNO_PORT"]) == (IPS_APROV["broker"], PORTAS_APROV["broker"])
    outros = {env["MCP_HOST"], env["INGEST_HOST"], "0.0.0.0", "::", ""}  # noqa: S104
    assert env["INTERNO_HOST"] not in outros
    assert "net-aprov" in redes_do(servicos["broker"])


def test_verificador_mesma_imagem_do_broker_sem_internet(servicos: dict[str, dict[str, Any]]) -> None:
    v, b = servicos["verificador"], servicos["broker"]
    assert v["build"] == b["build"], "mesma imagem do broker"
    assert v["command"] == ["python", "-m", "plataforma_broker.verificador", "serve"]
    assert redes_do(v) == {"net-aprov"}, "sem egress: só a net-aprov"
    env = _env(servicos, "verificador")
    assert not {"HTTPS_PROXY", "https_proxy", "HTTP_PROXY"} & set(env)
    assert [x["source"] for x in v["volumes"] if x["type"] == "volume"] == ["verificador-dados"]
    assert (env["VERIFICADOR_HOST"], env["VERIFICADOR_PORT"]) == (IPS_APROV["verificador"], "8800")
    assert env["BROKER_URL"] == f"http://{IPS_APROV['broker']}:{PORTAS_APROV['broker']}"
    assert env["MENSAGEIRO_URL"] == f"http://{IPS_APROV['mensageiro']}:{PORTAS_APROV['mensageiro']}"
    assert v["user"] == "10002:10002" and v["read_only"] is True and v["cap_drop"] == ["ALL"]
    assert "profiles" not in v


def test_verificador_recebe_dados_do_env_do_host(servicos: dict[str, dict[str, Any]]) -> None:
    env = _env(servicos, "verificador")
    assert env["GRUPO_APROVACOES"] == "${GRUPO_APROVACOES:-}"
    assert env["LEON_NUMERO"] == "${DONO_NUMERO:-}"
    assert env["LEON_LID"] == "${LEON_LID:-}" and env["CHIP_JIDS"] == "${CHIP_JIDS:-}"


def test_mensageiro_so_sobe_com_o_profile_chip(servicos: dict[str, dict[str, Any]]) -> None:
    m = servicos["mensageiro"]
    assert m["profiles"] == ["chip"]
    assert [n for n, s in servicos.items() if s.get("profiles")] == ["mensageiro"]
    assert m["command"] == ["node", "dist/mensageiro/main.js"]
    assert m["build"]["context"] == servicos["arquivador"]["build"]["context"], "imagem do wa-dispositivos"
    assert redes_do(m) == {"net-aprov", "egress-mensageiro"}
    assert [x["source"] for x in m["volumes"] if x["type"] == "volume"] == ["mensageiro-sessao"]
    assert m["depends_on"]["egress-proxy"]["condition"] == "service_healthy"
    assert m["user"] == "10005:10005" and m["read_only"] is True and m["cap_drop"] == ["ALL"]


def test_mensageiro_escuta_no_ip_da_net_aprov_e_fala_direto_com_o_verificador(
    servicos: dict[str, dict[str, Any]],
) -> None:
    env = _env(servicos, "mensageiro")
    assert (env["ESCUTA"], env["PORTA"]) == (IPS_APROV["mensageiro"], "8801")
    assert env["VERIFICADOR_URL"] == f"http://{IPS_APROV['verificador']}:{PORTAS_APROV['verificador']}"
    assert env["HTTPS_PROXY"] == PROXY_URL
    assert IPS_APROV["verificador"] in env["NO_PROXY"].split(","), "o verificador é falado direto"
    assert env["PAREAR_NUMERO"] == "${CHIP_NUMERO:-}" and env["GRUPO_APROVACOES"] == "${GRUPO_APROVACOES:-}"
    teste = servicos["mensageiro"]["healthcheck"]["test"]
    assert teste[:2] == ["CMD", "node"] and "/saude" in teste[-1]
    # o broker e o verificador chamam o mensageiro pelo mesmo endereço
    assert _env(servicos, "broker")["MENSAGEIRO_URL"] == _env(servicos, "verificador")["MENSAGEIRO_URL"]
    assert _env(servicos, "broker")["MENSAGEIRO_URL"] == f"http://{IPS_APROV['mensageiro']}:8801"


# Tabela dos tokens (4, todos diferentes): quem GERA/LÊ em cada volume. Só caminhos de arquivo, nunca o valor.
TOKENS = {
    "T_INTERNO": {  # verificador -> broker /interno
        "broker": ("INTERNO_TOKEN_FILE", "/dados/interno-token"),
        "verificador": ("VERIFICADOR_BROKER_TOKEN_FILE", "/dados/broker-token"),
    },
    "T_BROKER_MSG": {  # broker -> mensageiro /enviar
        "broker": ("MENSAGEIRO_TOKEN_FILE", "/dados/mensageiro-token"),
        "mensageiro": ("BROKER_TOKEN_FILE", "/dados/broker-token"),
    },
    "T_POSTAR": {  # verificador -> mensageiro /postar
        "verificador": ("VERIFICADOR_POSTAR_TOKEN_FILE", "/dados/postar-token"),
        "mensageiro": ("VERIFICADOR_TOKEN_FILE", "/dados/postar-token"),
    },
    "T_EVENTOS": {  # mensageiro -> verificador /eventos e /heartbeat
        "mensageiro": ("MENSAGEIRO_TOKEN_FILE", "/dados/eventos-token"),
        "verificador": ("MENSAGEIRO_EVENTOS_TOKEN_FILE", "/dados/eventos-token"),
    },
}


def test_tabela_de_tokens_so_em_arquivos_no_volume_de_cada_servico(
    servicos: dict[str, dict[str, Any]],
) -> None:
    assert len(TOKENS) == 4
    for papel, usos in TOKENS.items():
        assert len(usos) == 2, papel
        for servico, (variavel, caminho) in usos.items():
            assert _env(servicos, servico)[variavel] == caminho, (papel, servico)
    # cada serviço enxerga um arquivo por papel; nunca dois papéis no mesmo caminho dentro do mesmo serviço
    for servico in ("broker", "verificador", "mensageiro"):
        caminhos = [uso[servico][1] for uso in TOKENS.values() if servico in uso]
        assert len(caminhos) == len(set(caminhos)), servico


# --- a casa dos agentes (peça 3): hermes-operadores + casa-gestor, mesma imagem (casa/Dockerfile)
IP_BROKER_CASA, IP_GESTOR_CASA, IP_GESTOR_MCP = "10.231.13.2", "10.231.13.3", "10.231.10.3"
DOCKERFILE_CASA = COMPOSE.parent / "casa" / "Dockerfile"


@pytest.mark.parametrize("nome", sorted(CASA))
def test_casa_servico_build_comando_e_hardening(servicos: dict[str, dict[str, Any]], nome: str) -> None:
    s = servicos[nome]
    assert s["build"] == {"context": ".", "dockerfile": "casa/Dockerfile"}
    assert s["command"] == [CASA[nome]]
    assert s["user"] == "10006:10006" and s["init"] is True
    assert s["read_only"] is True and s["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in s["security_opt"]
    assert "ports" not in s and "expose" not in s and "profiles" not in s
    assert 0 < s["pids_limit"] <= 256
    assert s["depends_on"]["egress-proxy"]["condition"] == "service_healthy"
    teste = s["healthcheck"]["test"]
    assert teste[:2] == ["CMD", "python"] and teste[-2:] == ["saude", CASA[nome]]
    assert "$" not in " ".join(teste) and s["healthcheck"].get("start_period")


def test_casa_hermes_so_tem_o_broker_e_o_proxy(servicos: dict[str, dict[str, Any]]) -> None:
    h = servicos["hermes-operadores"]
    assert redes_do(h) == {"net-mcp", "egress-hermes-operadores"}
    assert [v["source"] for v in h["volumes"] if v["type"] == "volume"] == ["casa-hermes"]
    env = _env(servicos, "hermes-operadores")
    assert env["HTTPS_PROXY"] == PROXY_URL and env["CASA_DIR"] == "/casa"
    assert {"broker", "10.231.10.2"} <= set(env["NO_PROXY"].split(",")), "o broker é falado direto"
    # o hermes-operadores NÃO enxerga o volume do gestor (token admin/status, chave do LLM, tokens do broker)
    assert all(v.get("source") != "casa-gestor" for v in h["volumes"])
    assert not {k for k in env if k.startswith(("BROKER_ADMIN", "CASA_STATUS", "CASA_SEGREDOS"))}


def test_casa_gestor_redes_volumes_e_ips(servicos: dict[str, dict[str, Any]]) -> None:
    g = servicos["casa-gestor"]
    assert redes_do(g) == {"net-mcp", "net-casa", "egress-casa-gestor"}
    assert _ip_na_rede(servicos, "casa-gestor", "net-mcp") == IP_GESTOR_MCP
    assert _ip_na_rede(servicos, "casa-gestor", "net-casa") == IP_GESTOR_CASA
    assert [(v["source"], v["target"]) for v in g["volumes"] if v["type"] == "volume"] == [
        ("casa-hermes", "/casa"),
        ("casa-gestor", "/dados"),
    ]
    assert "hermes-operadores" not in redes_do(g) and "egress-hermes-operadores" not in redes_do(g)


def test_casa_gestor_status_so_no_ip_da_net_mcp_e_admin_so_na_net_casa(
    servicos: dict[str, dict[str, Any]],
) -> None:
    env = _env(servicos, "casa-gestor")
    assert (env["CASA_STATUS_HOST"], env["CASA_STATUS_PORT"]) == (IP_GESTOR_MCP, "8710")
    assert env["BROKER_ADMIN_URL"] == f"http://{IP_BROKER_CASA}:8703"
    assert env["CASA_STATUS_TOKEN_FILE"] == "/dados/segredos/status-token"  # noqa: S105 (caminho, não segredo)
    assert env["BROKER_ADMIN_TOKEN_FILE"] == "/dados/segredos/admin-token"  # noqa: S105
    assert IP_BROKER_CASA in env["NO_PROXY"].split(","), "o admin do broker é falado direto, nunca pelo proxy"
    b = _env(servicos, "broker")
    assert (b["ADMIN_HOST"], b["ADMIN_PORT"]) == (IP_BROKER_CASA, "8703")
    assert b["ADMIN_TOKEN_FILE"] == "/dados/admin-token"  # noqa: S105
    assert _ip_na_rede(servicos, "broker", "net-casa") == IP_BROKER_CASA
    # o /admin só existe na net-casa: o IP dele não é o de nenhuma outra rede do broker
    outros = {b["MCP_HOST"], b["INGEST_HOST"], b["INTERNO_HOST"], "0.0.0.0", "::", ""}  # noqa: S104
    assert b["ADMIN_HOST"] not in outros


def test_net_casa_interna_com_subrede_fixa(compose: dict[str, Any]) -> None:
    assert compose["networks"]["net-casa"]["internal"] is True
    assert compose["networks"]["net-casa"]["ipam"]["config"] == [{"subnet": "10.231.13.0/24"}]
    assert compose["networks"]["egress-casa-gestor"]["ipam"]["config"] == [{"subnet": "10.231.6.0/24"}]


def test_squid_github_so_para_o_gestor_e_telegram_so_para_a_casa(squid: list[str]) -> None:
    a = acls(squid)
    dominios = {servico: set(a[f"dst_{servico}"][1]) for servico in EGRESS}
    assert "github.com" in dominios["casa-gestor"]
    assert [s for s, d in dominios.items() if "api.telegram.org" in d] == ["hermes-operadores"]
    assert [s for s, d in dominios.items() if any("github" in x for x in d)] == ["casa-gestor"]
    # o gestor não tem LLM nem Telegram: só o repositório
    assert dominios["casa-gestor"] == {"github.com"}


def test_dockerfile_da_casa_base_por_digest_usuario_e_entrypoint() -> None:
    texto = DOCKERFILE_CASA.read_text()
    froms = re.findall(r"^FROM (\S+)", texto, re.MULTILINE)
    assert len(froms) == 1 and re.fullmatch(r"nousresearch/hermes-agent@sha256:[0-9a-f]{64}", froms[0])
    assert not re.search(r"^FROM .*:latest", texto, re.MULTILINE)
    assert re.search(r"^USER 10006:10006$", texto, re.MULTILINE)
    assert texto.rindex("\nUSER ") > texto.rindex("\nFROM "), "o USER final é o do 10006"
    assert 'ENTRYPOINT ["python", "-m", "casa_agentes"]' in texto
    assert "COPY src/casa_agentes /opt/casa/lib/casa_agentes" in texto
    assert "curl" not in texto and "wget" not in texto and "ADD http" not in texto
    assert "sudo" not in texto and "chmod 777" not in texto and "docker.sock" not in texto


def test_dockerignore_da_casa_so_deixa_entrar_o_pacote_e_o_dockerfile() -> None:
    linhas = [
        ln.strip()
        for ln in (COMPOSE.parent / ".dockerignore").read_text().splitlines()
        if ln.strip() and not ln.startswith("#")
    ]
    assert linhas[0] == "*"
    assert {ln[1:] for ln in linhas if ln.startswith("!")} == {"casa/Dockerfile", "src/casa_agentes/"}


# --- IPs fixos (deploy/ips-fixos.sh): a tabela do script é a mesma do compose (+ o Hermes externo)
IPS_FIXOS_SH = COMPOSE.parent / "deploy" / "ips-fixos.sh"
REDES_COM_IP_FIXO = {"net-mcp", "net-ingest", "net-aprov", "net-casa"}
HERMES_EXTERNO = ("net-mcp", "10.231.10.10", "@hermes")


def _tabela_ips_fixos() -> list[tuple[str, str, str]]:
    texto = IPS_FIXOS_SH.read_text()
    return re.findall(r'^\s*"(net-[a-z]+) (\d+\.\d+\.\d+\.\d+) ([@a-z-]+)"\s*$', texto, re.MULTILINE)


def _ips_do_compose(servicos: dict[str, dict[str, Any]]) -> set[tuple[str, str, str]]:
    achados: set[tuple[str, str, str]] = set()
    for nome, s in servicos.items():
        redes = s.get("networks")
        if not isinstance(redes, dict):
            continue
        for rede, cfg in redes.items():
            if rede in REDES_COM_IP_FIXO and isinstance(cfg, dict) and "ipv4_address" in cfg:
                achados.add((rede, str(cfg["ipv4_address"]), nome))
    return achados


def test_todo_servico_nas_redes_com_ip_fixo_tem_ipv4_address(servicos: dict[str, dict[str, Any]]) -> None:
    for nome, s in servicos.items():
        for rede in redes_do(s) & REDES_COM_IP_FIXO:
            cfg = s["networks"].get(rede) if isinstance(s["networks"], dict) else None
            assert isinstance(cfg, dict) and "ipv4_address" in cfg, (nome, rede)


def test_arquivador_e_hermes_operadores_com_ip_fixo_proprio(servicos: dict[str, dict[str, Any]]) -> None:
    assert _ip_na_rede(servicos, "arquivador", "net-ingest") == "10.231.11.3"
    assert _ip_na_rede(servicos, "hermes-operadores", "net-mcp") == "10.231.10.4"
    assert redes_do(servicos["arquivador"]) == {"net-ingest", "egress-arquivador"}
    assert redes_do(servicos["hermes-operadores"]) == {"net-mcp", "egress-hermes-operadores"}


def test_tabela_do_ips_fixos_bate_com_os_ips_do_compose(servicos: dict[str, dict[str, Any]]) -> None:
    tabela = _tabela_ips_fixos()
    assert len(tabela) == len(set(tabela)), tabela
    assert set(tabela) == _ips_do_compose(servicos) | {HERMES_EXTERNO}


def test_ips_fixos_sao_unicos_por_rede_na_tabela() -> None:
    for rede in REDES_COM_IP_FIXO:
        ips = [ip for r, ip, _dono in _tabela_ips_fixos() if r == rede]
        assert ips and len(ips) == len(set(ips)), rede
