"""Testes de configuração do compose da plataforma (fase 0, tarefa 3; aceites A0.4, A0.5, A0.6b, A0.8).

Só leem o arquivo: o comportamento real (leitura cruzada, egress, restart) é provado no host
por verificar/fase-0.sh.
"""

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
    "egress-proxy",
}

REDES = {
    "net-mcp": {"hermes-operadores", "broker"},
    "net-ingest": {"arquivador", "broker"},
    "net-ingest-midia": {"midia-worker", "broker"},
    "net-interno": {"verificador", "broker"},
    "net-aprov": {"mensageiro", "verificador"},
    "egress-broker": {"broker", "egress-proxy"},
    "egress-arquivador": {"arquivador", "egress-proxy"},
    "egress-midia-worker": {"midia-worker", "egress-proxy"},
    "egress-mensageiro": {"mensageiro", "egress-proxy"},
    "egress-hermes-operadores": {"hermes-operadores", "egress-proxy"},
    "saida": {"egress-proxy"},
}

WHATSAPP = {".whatsapp.net", ".whatsapp.com"}
EGRESS = {
    "broker": {".googleapis.com", "accounts.google.com"},
    "arquivador": WHATSAPP,
    "midia-worker": WHATSAPP,
    "mensageiro": WHATSAPP,
    "hermes-operadores": {"api.anthropic.com", "api.deepseek.com", "generativelanguage.googleapis.com"},
}

PROXY_URL = "http://egress-proxy:3128"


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
        assert len(quem) <= 2, rede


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
    uids = []
    for nome, s in servicos.items():
        user = str(s.get("user", ""))
        m = re.fullmatch(r"(\d+):(\d+)", user)
        assert m, f"{nome}: user numérico uid:gid"
        assert int(m.group(1)) >= 1000, nome
        uids.append(m.group(1))
    assert len(uids) == len(set(uids))


def test_volume_nomeado_e_exclusivo(compose: dict[str, Any], servicos: dict[str, dict[str, Any]]) -> None:
    dono: dict[str, str] = {}
    for nome, s in servicos.items():
        for v in s.get("volumes", []):
            assert isinstance(v, dict), f"{nome}: volume na forma longa"
            assert v.get("type") in ("volume", "tmpfs"), f"{nome}: sem bind do host"
            if v["type"] == "volume":
                assert v["source"] not in dono, f"volume {v['source']} em {dono.get(v['source'])} e {nome}"
                dono[v["source"]] = nome
    assert set(dono) == set(compose.get("volumes", {}))


def test_sem_portas_publicadas(servicos: dict[str, dict[str, Any]]) -> None:
    for nome, s in servicos.items():
        assert "ports" not in s, nome


def test_imagens_fixadas_por_digest(servicos: dict[str, dict[str, Any]]) -> None:
    for nome, s in servicos.items():
        assert re.search(r"@sha256:[0-9a-f]{64}$", s["image"]), nome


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
    for nome, s in servicos.items():
        if nome == "egress-proxy":
            continue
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
