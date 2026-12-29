"""Testes do verificar_host.fase0 (fase 0, tarefa 4) contra um host falso.

O FakeHost simula um "mundo" (containers do projeto, containers de fora, redes, volumes, rotas) e responde
aos comandos que o módulo roda no host. Só dados falsos: nomes de container inventados, IPs privados de
exemplo e um segredo falso no env do container "hermes-agent-falso" (nunca pode aparecer no log).
"""

from __future__ import annotations

import ast
import copy
import ipaddress
import json
import posixpath
import socket
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest
import yaml

from verificar_host import fase0
from verificar_host.fase0 import Resultado, verificar

RAIZ = Path(__file__).resolve().parents[1]
COMPOSE_REAL = RAIZ / "compose.yaml"
COMPOSE_ARG = "/opt/plataforma-falso/compose.yaml"
SEGREDO = "SEGREDO-FALSO-9f3a1c"

VAZIOS = [
    "broker",
    "verificador",
    "arquivador",
    "midia-worker",
    "mensageiro",
    "hermes-operadores",
    "casa-gestor",
]
PROXY = "egress-proxy"
TODOS = [*VAZIOS, PROXY]
UIDS = {s: str(10001 + i) for i, s in enumerate(VAZIOS)}
UIDS["casa-gestor"] = UIDS["hermes-operadores"]  # a casa e o gestor dividem o volume casa-hermes
PERMITIDOS = {
    "broker": {"oauth2.googleapis.com"},
    "arquivador": {"web.whatsapp.com"},
    "midia-worker": {"web.whatsapp.com"},
    "mensageiro": {"web.whatsapp.com"},
    "hermes-operadores": {"api.anthropic.com", "api.telegram.org"},
    "casa-gestor": {"github.com"},
}
ACEITES = ["A0.4", "A0.5", "A0.6", "A0.6b", "A0.7", "A0.8", "A0.9"]
REAIS = [
    "broker",
    "verificador",
    "arquivador",
    "mensageiro",
    "hermes-operadores",
    "casa-gestor",
]  # imagens reais: sem curl/nc, sondadas por container descartável na rede deles
# porta própria e a ÚNICA rede em que responde (verificador/mensageiro: net-aprov; status do gestor: net-mcp)
PORTA_REAL = {
    "verificador": (8800, "net-aprov"),
    "mensageiro": (8801, "net-aprov"),
    "casa-gestor": (8710, "net-mcp"),
}
PLACEHOLDERS = [s for s in VAZIOS if s not in REAIS]
IMAGEM_CURL = "curlimages/curl:8.24.0@sha256:" + "a" * 64


def nome_container(svc: str) -> str:
    return f"plataforma-{svc}-1"


def _compose() -> dict[str, Any]:
    dados = yaml.safe_load(COMPOSE_REAL.read_text())
    assert isinstance(dados, dict)
    return dados


@dataclass
class Mundo:
    """Estado do host falso. Os testes alteram os campos antes de rodar `verificar`."""

    compose: dict[str, Any] = field(default_factory=_compose)
    docker_rc: int = 0
    docker_versao: str = "27.3.1"
    compose_versao: str = "2.29.7"
    redes_docker: dict[str, str] = field(
        default_factory=lambda: {"bridge": "172.17.0.0/16 ", "host": "", "none": ""}
    )
    rotas: list[str] = field(
        default_factory=lambda: [
            "default via 192.0.2.1 dev eth0 proto dhcp",
            "172.17.0.0/16 dev docker0 proto kernel scope link src 172.17.0.1",
            "192.0.2.0/24 dev eth0 proto kernel scope link src 192.0.2.10",
        ]
    )
    up_rc: int = 0
    ntp: Resultado = field(default_factory=lambda: Resultado(0, "yes\n"))
    containers: dict[str, dict[str, Any]] = field(default_factory=dict)
    fora: dict[str, dict[str, Any]] = field(default_factory=dict)
    uid_real: dict[str, str] = field(default_factory=lambda: dict(UIDS))
    sockets: set[str] = field(default_factory=set)
    escutas_sobem: bool = True
    broker_ouve: bool = True  # o broker real escuta sozinho
    ouvintes_broker: dict[str, set[int]] = field(
        default_factory=lambda: {
            "net-mcp": {8700},
            "net-ingest": {8701},
            "net-aprov": {8702},
            "net-casa": {8703},
        }  # cada porta SÓ no IP da rede dela
    )
    ouvindo: set[str] = field(default_factory=set)
    alcances_extra: set[tuple[str, str]] = field(default_factory=set)
    egress_extra: set[tuple[str, str]] = field(default_factory=set)
    internet_direta: set[str] = field(default_factory=set)
    visiveis_extra: dict[str, list[str]] = field(default_factory=dict)
    dono_nao_le: bool = False
    gravavel: bool = False
    health_starting: int = 0
    health_sempre_starting: bool = False
    redes_ids: dict[str, str] = field(default_factory=dict)
    ausentes: set[str] = field(default_factory=set)  # serviços fora do projeto (mensageiro: profile chip)
    subredes: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        redes = list(self.compose["networks"])
        subredes: dict[str, str] = {}
        for i, r in enumerate(redes):
            ipam = self.compose["networks"][r].get("ipam")
            subredes[r] = ipam["config"][0]["subnet"] if ipam else f"172.28.{i}.0/24"
        self.subredes = subredes
        self.redes_ids = {f"plataforma_{r}": f"id-{r}" for r in redes}
        for svc in TODOS:
            self.containers[svc] = self._inspect(svc)
        self.fora = {
            "hermes-agent-falso": {
                "projeto": "",
                "status": "Up 3 days",
                "ferramenta": "/usr/bin/curl",
                "env": [f"API_KEY={SEGREDO}", "HOME=/root"],
                "redes": {"bridge": {"NetworkID": "id-bridge", "IPAddress": "172.17.0.2"}},
                "mounts": [
                    {"Type": "bind", "Source": "/srv/hermes-falso", "Destination": "/workspace", "Name": ""},
                    {
                        "Type": "volume",
                        "Name": "hermes-falso_data",
                        "Source": "/var/lib/docker/volumes/hermes-falso_data/_data",
                        "Destination": "/data",
                    },
                ],
            },
            "outro-servico-falso": {
                "projeto": "outro",
                "status": "Up 2 hours",
                "ferramenta": None,
                "env": [f"TOKEN={SEGREDO}"],
                "redes": {"outro_default": {"NetworkID": "id-outro", "IPAddress": "172.20.0.2"}},
                "mounts": [],
            },
        }

    def ip(self, svc: str, rede: str) -> str:
        base = ipaddress.ip_network(self.subredes[rede]).network_address
        return str(base + 10 + TODOS.index(svc))

    def _inspect(self, svc: str) -> dict[str, Any]:
        s = self.compose["services"][svc]
        uid = "584792" if svc == PROXY else UIDS[svc]
        montagens: list[dict[str, Any]] = []
        for v in s.get("volumes", []):
            if v["type"] == "volume":
                nome = f"plataforma_{v['source']}"
                montagens.append(
                    {
                        "Type": "volume",
                        "Name": nome,
                        "Source": f"/var/lib/docker/volumes/{nome}/_data",
                        "Destination": v["target"],
                    }
                )
            else:
                montagens.append({"Type": "tmpfs", "Source": "", "Destination": v["target"]})
        if svc == PROXY:
            montagens.append(
                {
                    "Type": "bind",
                    "Source": "/opt/plataforma-falso/egress/squid.conf",
                    "Destination": "/etc/squid/squid.conf",
                }
            )
        redes = {
            f"plataforma_{r}": {"NetworkID": f"id-{r}", "IPAddress": self.ip(svc, r)} for r in s["networks"]
        }
        return {
            "Name": f"/{nome_container(svc)}",
            "Config": {
                "User": f"{uid}:{uid}",
                "Env": ["HTTPS_PROXY=http://egress-proxy:3128", "NO_PROXY=localhost,127.0.0.1"],
                "Image": f"plataforma-{svc}" if svc in REAIS else IMAGEM_CURL,
            },
            "HostConfig": {
                "Privileged": False,
                "CapAdd": None,
                "CapDrop": ["ALL"],
                "ReadonlyRootfs": True,
                "SecurityOpt": ["no-new-privileges:true"],
                "NetworkMode": f"plataforma_{next(iter(s['networks']))}",
                "PidMode": "",
                "IpcMode": "private",
                "UsernsMode": "",
                "Devices": [],
                "PortBindings": {},
                "RestartPolicy": {"Name": "unless-stopped"},
            },
            "Mounts": montagens,
            "NetworkSettings": {"Networks": redes},
            "State": {"Health": {"Status": "healthy"}},
        }


class FakeHost:
    def __init__(self, mundo: Mundo) -> None:
        self.m = mundo
        self.cmds: list[list[str]] = []
        self.arquivos: dict[str, str] = {}
        self.escritas: list[str] = []
        self.dormiu: list[float] = []
        self.consultas_health = 0

    # --- API do Host -------------------------------------------------------------------------------
    def rodar(self, cmd: list[str], timeout: int = 60) -> Resultado:
        self.cmds.append(list(cmd))
        return self._rodar(list(cmd))

    def escrever(self, caminho: str, texto: str) -> None:
        self.arquivos[caminho] = texto
        self.escritas.append(caminho)

    def remover(self, caminho: str) -> None:
        self.arquivos.pop(caminho, None)

    def dormir(self, segundos: float) -> None:
        self.dormiu.append(segundos)

    # --- utilidades --------------------------------------------------------------------------------
    def _svc(self, nome: str) -> str | None:
        for svc in TODOS:
            if nome == nome_container(svc):
                return svc
        return None

    def _redes_de(self, nome: str) -> set[str]:
        svc = self._svc(nome)
        if svc:
            return set(self.m.containers[svc]["NetworkSettings"]["Networks"])
        return set(self.m.fora[nome]["redes"])

    def _ips(self, svc: str) -> dict[str, str]:
        redes = self.m.containers[svc]["NetworkSettings"]["Networks"]
        return {v["IPAddress"]: rede for rede, v in redes.items()}

    def _conecta(self, nome: str, destino: str, porta: int) -> bool:
        cliente_id = self._svc(nome) or nome
        alvo: str | None = None
        validas: set[str] = set()  # redes do alvo em que a conexão chega
        if destino in TODOS:
            alvo = destino
            validas = self._redes_de(nome) & set(self.m.containers[alvo]["NetworkSettings"]["Networks"])
        else:
            for svc in TODOS:
                rede = self._ips(svc).get(destino)
                if rede:
                    alvo = svc
                    validas = {rede} & self._redes_de(nome)
        if alvo is None:
            return False
        if (cliente_id, alvo) in self.m.alcances_extra:
            validas = set(self.m.containers[alvo]["NetworkSettings"]["Networks"])
        if not validas:
            return False
        if porta == 3128:
            return alvo == PROXY
        if alvo == "broker":
            ouvintes = self.m.ouvintes_broker
            return self.m.broker_ouve and any(
                porta in ouvintes.get(r.removeprefix("plataforma_"), set()) for r in validas
            )
        if alvo in PORTA_REAL:  # verificador, mensageiro e status do gestor: a porta própria, só na rede dela
            porta_real, rede_real = PORTA_REAL[alvo]
            return porta == porta_real and f"plataforma_{rede_real}" in validas
        if alvo in REAIS:
            return False  # o arquivador não escuta porta nenhuma
        return porta == 8700 and alvo in self.m.ouvindo

    # --- despacho ----------------------------------------------------------------------------------
    def _rodar(self, cmd: list[str]) -> Resultado:
        m = self.m
        if cmd[:2] == ["docker", "version"]:
            if m.docker_rc:
                return Resultado(m.docker_rc, "Cannot connect to the Docker daemon")
            return Resultado(0, m.docker_versao + "\n")
        if cmd[:3] == ["docker", "compose", "version"]:
            return Resultado(0, m.compose_versao + "\n")
        if cmd[:4] == ["docker", "compose", "-p", "plataforma"]:
            assert cmd[4:6] == ["-f", COMPOSE_ARG], cmd
            return self._compose(cmd[6:])
        if cmd[:3] == ["docker", "network", "ls"]:
            return Resultado(0, "\n".join(m.redes_docker) + "\n")
        if cmd[:3] == ["docker", "network", "inspect"]:
            assert cmd[3] == "--format", cmd
            return Resultado(0, m.redes_docker[cmd[5]])
        if cmd[:2] == ["ip", "-o"]:
            return Resultado(0, "\n".join(m.rotas) + "\n")
        if cmd[:2] == ["docker", "ps"]:
            return self._ps(cmd)
        if cmd[:2] == ["docker", "inspect"]:
            return self._inspecionar(cmd[2:])
        if cmd[:3] == ["docker", "volume", "inspect"]:
            assert cmd[3:5] == ["--format", "{{.Mountpoint}}"], cmd
            return Resultado(0, f"/var/lib/docker/volumes/{cmd[5]}/_data\n")
        if cmd[:2] == ["docker", "exec"]:
            return self._exec(cmd[2:])
        if cmd[:3] == ["docker", "run", "--rm"]:
            return self._sidecar(cmd[3:])
        if cmd[:2] == ["docker", "info"]:
            return Resultado(0, "27.3.1\n")
        if cmd[:3] == ["systemctl", "restart", "docker"]:
            m.ouvindo.clear()
            return Resultado(0, "")
        if cmd[0] == "timedatectl":
            if "show" in cmd:
                return m.ntp
            return Resultado(0, "System clock synchronized: yes\n")
        raise AssertionError(f"comando não previsto: {cmd}")

    def _compose(self, resto: list[str]) -> Resultado:
        m = self.m
        if resto[0] == "up":
            assert resto == ["up", "-d", "--wait", "--wait-timeout", "240"], resto
            if m.up_rc:
                return Resultado(m.up_rc, "container plataforma-egress-proxy-1 is unhealthy")
            return Resultado(0, "")
        if resto[:2] == ["ps", "-a"] and "--format" in resto:
            assert resto[-1] == "{{.Service}} {{.Name}}", resto
            return Resultado(0, "".join(f"{s} {nome_container(s)}\n" for s in self._presentes()))
        if resto[:2] == ["ps", "-a"]:
            return Resultado(0, "NAME IMAGE STATUS\n")
        if resto[0] == "logs":
            return Resultado(0, "egress-proxy-1  | 1700000000.000 TCP_DENIED/403 CONNECT example.com:443\n")
        if resto[0] == "restart":
            m.ouvindo.clear()
            return Resultado(0, "")
        raise AssertionError(f"compose não previsto: {resto}")

    def _presentes(self) -> list[str]:
        """Serviços que existem no projeto: sem chip, o mensageiro (profile chip) não sobe."""
        return [s for s in TODOS if s not in self.m.ausentes]

    def _ps(self, cmd: list[str]) -> Resultado:
        assert cmd[2:] == ["--format", cmd[-1]] or cmd[2:4] == ["-a", "--format"], cmd
        com_status = "-a" in cmd
        linhas = []
        for svc in self._presentes():
            n = nome_container(svc)
            linhas.append(f"{n}\tUp 1 minute\tplataforma" if com_status else f"{n}\tplataforma")
        for n, f in self.m.fora.items():
            linhas.append(f"{n}\t{f['status']}\t{f['projeto']}" if com_status else f"{n}\t{f['projeto']}")
        return Resultado(0, "\n".join(linhas) + "\n")

    def _inspecionar(self, args: list[str]) -> Resultado:
        m = self.m
        if "--format" not in args:
            # inspect completo: devolveria o env inteiro (o módulo nunca pode pedir isso de container de fora)
            itens = []
            for nome in args:
                svc = self._svc(nome)
                if svc:
                    itens.append(m.containers[svc])
                else:
                    f = m.fora[nome]
                    itens.append({"Name": f"/{nome}", "Config": {"Env": f["env"]}})
            return Resultado(0, json.dumps(itens))
        fmt, nome = args[1], args[2]
        svc = self._svc(nome)
        if fmt == "{{.State.Health.Status}}":
            assert svc, nome
            self.consultas_health += 1
            ainda = m.health_sempre_starting or self.consultas_health <= m.health_starting
            return Resultado(0, "starting\n" if ainda else "healthy\n")
        dados = m.containers[svc] if svc else {"NetworkSettings": {"Networks": m.fora[nome]["redes"]}}
        if fmt == "{{json .NetworkSettings.Networks}}":
            return Resultado(0, json.dumps(dados["NetworkSettings"]["Networks"]) + "\n")
        if fmt == "{{json .Mounts}}":
            mounts = dados["Mounts"] if svc else m.fora[nome]["mounts"]
            return Resultado(0, json.dumps(mounts) + "\n")
        raise AssertionError(f"formato não previsto: {args}")

    def _exec(self, args: list[str]) -> Resultado:
        m = self.m
        destacado = args[0] == "-d"
        if destacado:
            args = args[1:]
        nome, resto = args[0], args[1:]
        svc = self._svc(nome)
        if nome not in m.fora and svc is None:
            raise AssertionError(f"container desconhecido: {nome}")
        ferramenta = resto[0]
        if destacado:
            assert resto[:3] == ["timeout", "900", "sh"], resto
            assert svc in VAZIOS and "nc -l -p 8700" in resto[-1], resto
            assert svc is not None
            if m.escutas_sobem:
                m.ouvindo.add(svc)
            return Resultado(0, "")
        if ferramenta == "ls":
            return Resultado(0 if svc in m.sockets else 1, "ls: cannot access: No such file or directory")
        if ferramenta == "id":
            assert svc
            return Resultado(0, m.uid_real[svc] + "\n")
        if ferramenta == "touch":
            return Resultado(0 if m.gravavel else 1, "" if m.gravavel else "touch: Permission denied")
        if ferramenta in ("cat", "/usr/bin/cat"):
            return self._cat(svc, resto[1])
        if ferramenta == "find":
            return self._find(svc)
        if ferramenta == "sh":
            achada = m.fora[nome]["ferramenta"]
            return Resultado(0, achada + "\n") if achada else Resultado(1, "")
        if ferramenta == "curl":
            return self._curl(nome, resto)
        if ferramenta in ("python3", "bash"):
            destino, porta = resto[-2], int(resto[-1])
            return Resultado(0 if self._conecta(nome, destino, porta) else 1, "")
        raise AssertionError(f"exec não previsto: {args}")

    def _sidecar(self, args: list[str]) -> Resultado:
        """Sonda descartável na rede de um serviço real: `--network container:<nome> ... curl ...`."""
        m = self.m
        assert args[0] == "--network" and args[1].startswith("container:"), args
        nome = args[1].removeprefix("container:")
        assert self._svc(nome) in REAIS, f"sidecar só para serviço real: {nome}"
        assert args[2:4] == ["--cap-drop", "ALL"] and "--read-only" in args, args
        assert "no-new-privileges:true" in args and "--pids-limit" in args, args
        i = args.index("--entrypoint")
        assert args[i + 1] == "curl" and args[i + 2] == IMAGEM_CURL, args
        assert args[2:i].count("-e") == 2 and "HTTPS_PROXY=http://egress-proxy:3128" in args[2:i], args
        assert not m.fora.keys() & set(args), "nunca monta nem toca container de fora"
        return self._curl(nome, args[i + 3 :])

    def _volume_dados(self, svc: str) -> str | None:
        for mt in self.m.containers[svc]["Mounts"]:
            if mt["Destination"] == "/dados" and mt["Type"] == "volume":
                return str(mt["Source"])
        return None

    def _cat(self, svc: str | None, caminho: str) -> Resultado:
        if caminho == "/var/log/squid/cache.log":
            return Resultado(0, "2026/12/23 00:00:00| Squid Cache (Version 7.2): Exiting normally.\n")
        assert svc
        mp = self._volume_dados(svc)
        if mp is None or self.m.dono_nao_le:
            return Resultado(1, "cat: can't open")
        conteudo = self.arquivos.get(posixpath.join(mp, posixpath.basename(caminho)))
        return Resultado(0, conteudo) if conteudo is not None else Resultado(1, "cat: can't open")

    def _find(self, svc: str | None) -> Resultado:
        assert svc
        achados = list(self.m.visiveis_extra.get(svc, []))
        mp = self._volume_dados(svc)
        if mp is not None:
            for caminho in self.arquivos:
                if posixpath.dirname(caminho) == mp and posixpath.basename(caminho).startswith("marca-"):
                    achados.append("/dados/" + posixpath.basename(caminho))
        return Resultado(0, "\n".join(achados) + ("\n" if achados else ""))

    def _curl(self, nome: str, resto: list[str]) -> Resultado:
        url = resto[-1]
        p = urlparse(url)
        if "%{time_connect}" in resto:
            ok = self._conecta(nome, p.hostname or "", p.port or 80)
            if ok:
                return Resultado(0, "0.000312")
            # como o curl real: o -w vai no stdout e a mensagem de erro (com o IP, que tem pontos) no stderr
            erro = f"curl: (7) Failed to connect to {p.hostname} port {p.port} after 0 ms: Couldn't connect"
            return Resultado(7, "0.000000\n" + erro)
        assert "%{http_code}" in resto, resto
        return self._egress(self._svc(nome), resto, p.scheme, p.hostname or "")

    def _egress(self, svc: str | None, resto: list[str], esquema: str, host: str) -> Resultado:
        m = self.m
        assert svc
        if esquema == "wss":
            return Resultado(1, 'curl: (1) Protocol "wss" not supported')
        if "--noproxy" in resto:
            return Resultado(0, "200") if svc in m.internet_direta else Resultado(7, "000\ncurl: (7) Failed")
        redes = m.containers[svc]["NetworkSettings"]["Networks"]
        if not any(r.startswith("plataforma_egress-") for r in redes):
            return Resultado(6, "000\ncurl: (6) Could not resolve host: egress-proxy")
        if (svc, host) in m.egress_extra:
            return Resultado(0, "200")
        if "-x" in resto and esquema == "http":
            # sem CONNECT, o squid recusa com uma resposta HTTP 403 dele mesmo: o curl (sem -f) sai com rc 0
            return Resultado(0, "403")
        if host in PERMITIDOS.get(svc, set()):
            return Resultado(0, "404")
        return Resultado(56, "000\ncurl: (56) CONNECT tunnel failed, response 403")


# --- ajudantes -------------------------------------------------------------------------------------
def executar(mundo: Mundo, tmp_path: Path, reiniciar: bool = False) -> tuple[int, str, FakeHost]:
    host = FakeHost(mundo)
    log = tmp_path / "fase-0.txt"
    rc = verificar(host, COMPOSE_ARG, reiniciar, str(log))
    return rc, log.read_text(), host


def resumo(texto: str) -> dict[str, str]:
    linhas = [ln for ln in texto.splitlines() if ln.startswith("RESUMO ")]
    assert linhas, texto
    saida: dict[str, str] = {}
    for parte in linhas[-1].split()[1:]:
        chave, valor = parte.split("=", 1)
        saida[chave] = valor
    return saida


def chamou(host: FakeHost, trecho: str) -> bool:
    return any(trecho in " ".join(c) for c in host.cmds)


def linhas_de(texto: str, prefixo: str) -> list[str]:
    return [ln for ln in texto.splitlines() if ln.startswith(prefixo)]


@pytest.fixture
def mundo() -> Mundo:
    return Mundo()


# --- caminho feliz ---------------------------------------------------------------------------------
def test_sem_chip_o_mensageiro_e_opcional_e_o_resto_passa(mundo: Mundo, tmp_path: Path) -> None:
    mundo.ausentes = {"mensageiro"}
    rc, texto, host = executar(mundo, tmp_path)
    assert rc == 0, texto
    assert "mensageiro não está no projeto (profile chip)" in texto
    assert not chamou(host, nome_container("mensageiro"))
    assert not any(ln.split(" ", 2)[2].startswith("mensageiro") for ln in linhas_de(texto, "[A0."))
    assert all(v in ("VERIFICADO", "PARCIAL") for v in resumo(texto).values()), texto


def test_servico_obrigatorio_ausente_continua_abortando(mundo: Mundo, tmp_path: Path) -> None:
    mundo.ausentes = {"mensageiro", "verificador"}
    rc, texto, _ = executar(mundo, tmp_path)
    assert rc != 0 and "serviços ausentes no compose ps: ['verificador']" in texto


def test_tudo_certo_sem_reiniciar_docker(mundo: Mundo, tmp_path: Path) -> None:
    rc, texto, host = executar(mundo, tmp_path)
    assert rc == 0, texto
    r = resumo(texto)
    assert list(r) == ACEITES
    for a in ("A0.4", "A0.5", "A0.6", "A0.6b", "A0.8", "A0.9"):
        assert r[a] == "VERIFICADO", (a, texto)
    assert r["A0.7"] == "PARCIAL"
    assert chamou(host, "compose -p plataforma -f " + COMPOSE_ARG + " up -d --wait --wait-timeout 240")
    assert chamou(host, "restart") and not chamou(host, "systemctl")
    assert not chamou(host, "docker info")


def test_reiniciar_docker_chama_systemctl_e_verifica_a07(mundo: Mundo, tmp_path: Path) -> None:
    rc, texto, host = executar(mundo, tmp_path, reiniciar=True)
    assert rc == 0, texto
    assert resumo(texto)["A0.7"] == "VERIFICADO"
    assert ["systemctl", "restart", "docker"] in host.cmds
    assert chamou(host, "docker info")
    assert not any(c[-1:] == ["restart"] and c[:2] == ["docker", "compose"] for c in host.cmds)
    # estado dos containers de fora registrado como INFO (nome + status), sem env
    info = [ln for ln in linhas_de(texto, "[A0.7] INFO") if "hermes-agent-falso" in ln]
    assert info and "Up 3 days" in info[0]


def test_escutas_sao_religadas_depois_do_reinicio(mundo: Mundo, tmp_path: Path) -> None:
    _, texto, host = executar(mundo, tmp_path, reiniciar=True)
    armadas = [c for c in host.cmds if c[:3] == ["docker", "exec", "-d"]]
    assert len(armadas) == 2 * len(PLACEHOLDERS)
    assert not any(nome_container(svc) in c for c in armadas for svc in REAIS), "reais escutam sozinhos"
    assert any("[A0.7]" in ln and "A0.6b" in ln and "OK" in ln for ln in texto.splitlines())


def test_sem_a_flag_nunca_chama_systemctl(mundo: Mundo, tmp_path: Path) -> None:
    _, _, host = executar(mundo, tmp_path)
    assert not any(c[0] == "systemctl" for c in host.cmds)


def test_nunca_destroi_nada(mundo: Mundo, tmp_path: Path) -> None:
    for reiniciar in (False, True):
        _, _, host = executar(Mundo(), tmp_path, reiniciar)
        for c in host.cmds:
            assert not ({"down", "rm", "prune", "kill", "stop"} & set(c)), c
            assert c[:3] != ["docker", "volume", "rm"], c


def test_log_tem_cabecalho_e_nao_tem_hostname(mundo: Mundo, tmp_path: Path) -> None:
    _, texto, _ = executar(mundo, tmp_path)
    assert texto.startswith("# ")
    cabecalho = "\n".join(texto.splitlines()[:4])
    assert "UTC" in cabecalho or "Z" in cabecalho
    assert "27.3.1" in cabecalho and "2.29.7" in cabecalho
    assert socket.gethostname() not in texto


def test_saida_vai_para_stdout_e_para_o_arquivo(
    mundo: Mundo, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, texto, _ = executar(mundo, tmp_path)
    out = capsys.readouterr().out
    assert "RESUMO " in out
    assert resumo(out) == resumo(texto)


def test_diagnostico_final_do_proxy(mundo: Mundo, tmp_path: Path) -> None:
    _, texto, host = executar(mundo, tmp_path)
    assert chamou(host, "logs --no-color --tail 200 egress-proxy")
    assert ["docker", "exec", nome_container(PROXY), "/usr/bin/cat", "/var/log/squid/cache.log"] in host.cmds
    assert "Squid Cache" in texto


# --- A0.5 ------------------------------------------------------------------------------------------
def _hc(**kw: Any) -> Callable[[dict[str, Any]], object]:
    return lambda c: c["HostConfig"].update(kw)


VIOLACOES_A05: list[Any] = [
    pytest.param(_hc(Privileged=True), id="privileged"),
    pytest.param(_hc(CapAdd=["NET_ADMIN"]), id="cap_add"),
    pytest.param(_hc(CapDrop=[]), id="sem_cap_drop"),
    pytest.param(_hc(ReadonlyRootfs=False), id="rootfs_gravavel"),
    pytest.param(_hc(SecurityOpt=[]), id="sem_no_new_privileges"),
    pytest.param(_hc(NetworkMode="host"), id="rede_host"),
    pytest.param(_hc(NetworkMode="container:abc"), id="rede_de_outro_container"),
    pytest.param(_hc(PidMode="host"), id="pid_host"),
    pytest.param(_hc(IpcMode="host"), id="ipc_host"),
    pytest.param(_hc(UsernsMode="host"), id="userns_host"),
    pytest.param(_hc(Devices=[{"PathOnHost": "/dev/fuse"}]), id="devices"),
    pytest.param(_hc(PortBindings={"80/tcp": [{"HostPort": "80"}]}), id="portas"),
    pytest.param(lambda c: c["Config"].update(User="0:0"), id="user_root"),
    pytest.param(lambda c: c["Config"].update(User=""), id="user_vazio"),
    pytest.param(
        lambda c: c["Mounts"].append(
            {"Type": "bind", "Source": "/var/run/docker.sock", "Destination": "/var/run/docker.sock"}
        ),
        id="docker_sock",
    ),
]


@pytest.mark.parametrize("quebra", VIOLACOES_A05)
def test_a05_falha_com_cada_violacao(
    quebra: Callable[[dict[str, Any]], object], mundo: Mundo, tmp_path: Path
) -> None:
    quebra(mundo.containers["arquivador"])
    rc, texto, _ = executar(mundo, tmp_path)
    assert rc == 1, texto
    assert resumo(texto)["A0.5"] == "FALHOU"
    assert any("[A0.5] FALHOU" in ln and "arquivador" in ln for ln in texto.splitlines())


def test_a05_socket_presente_no_container_vazio(mundo: Mundo, tmp_path: Path) -> None:
    mundo.sockets = {"mensageiro"}
    _, texto, host = executar(mundo, tmp_path)
    assert resumo(texto)["A0.5"] == "FALHOU"
    assert chamou(host, "exec plataforma-mensageiro-1 ls /var/run/docker.sock /run/docker.sock")


def test_a05_uid_efetivo_diferente_do_esperado(mundo: Mundo, tmp_path: Path) -> None:
    mundo.uid_real["broker"] = "0"
    _, texto, _ = executar(mundo, tmp_path)
    assert resumo(texto)["A0.5"] == "FALHOU"


# --- A0.4 ------------------------------------------------------------------------------------------
def test_a04_volume_compartilhado_falha(mundo: Mundo, tmp_path: Path) -> None:
    mundo.containers["arquivador"]["Mounts"][0].update(
        Name="plataforma_broker-dados", Source="/var/lib/docker/volumes/plataforma_broker-dados/_data"
    )
    rc, texto, _ = executar(mundo, tmp_path)
    assert rc == 1
    assert resumo(texto)["A0.4"] == "FALHOU"


def test_a04_marca_de_outro_servico_visivel_falha(mundo: Mundo, tmp_path: Path) -> None:
    mundo.visiveis_extra["mensageiro"] = ["/dados/marca-broker"]
    rc, texto, host = executar(mundo, tmp_path)
    assert rc == 1
    assert resumo(texto)["A0.4"] == "FALHOU"
    assert any("[A0.4] FALHOU" in ln and "mensageiro" in ln for ln in texto.splitlines())
    assert chamou(host, "find / -path /proc -prune -o -path /sys -prune -o -name marca-* -print")


def test_a04_dono_precisa_ler_a_propria_marca(mundo: Mundo, tmp_path: Path) -> None:
    mundo.dono_nao_le = True
    _, texto, _ = executar(mundo, tmp_path)
    assert resumo(texto)["A0.4"] == "FALHOU"
    assert "controle positivo" in texto


@pytest.mark.parametrize(
    "fonte",
    ["/", "/var/run", "/run", "/var/run/docker.sock", "/srv/qualquer-coisa", "/srv/hermes-falso"],
)
def test_a04_bind_inesperado_falha(fonte: str, mundo: Mundo, tmp_path: Path) -> None:
    mundo.containers["arquivador"]["Mounts"].append(
        {"Type": "bind", "Source": fonte, "Destination": "/mnt/x", "Name": ""}
    )
    _, texto, _ = executar(mundo, tmp_path)
    assert resumo(texto)["A0.4"] == "FALHOU"


def test_a04_volume_de_container_de_fora_falha(mundo: Mundo, tmp_path: Path) -> None:
    mundo.containers["verificador"]["Mounts"][0].update(
        Name="hermes-falso_data", Source="/var/lib/docker/volumes/hermes-falso_data/_data"
    )
    _, texto, _ = executar(mundo, tmp_path)
    assert resumo(texto)["A0.4"] == "FALHOU"


def test_a04_marcas_gravadas_no_mountpoint_e_removidas_no_fim(mundo: Mundo, tmp_path: Path) -> None:
    _, texto, host = executar(mundo, tmp_path)
    assert resumo(texto)["A0.4"] == "VERIFICADO"
    esperadas = {
        f"/var/lib/docker/volumes/plataforma_{vol}/_data/marca-{svc}"
        for svc, vol in [
            ("broker", "broker-dados"),
            ("verificador", "verificador-dados"),
            ("arquivador", "arquivador-sessao"),
            ("mensageiro", "mensageiro-sessao"),
            ("casa-gestor", "casa-gestor"),
        ]
    }
    assert esperadas <= set(host.escritas)
    assert not any("marca-hermes-operadores" in c for c in host.escritas), "a casa só monta /casa: sem marca"
    assert host.arquivos == {}


def test_a04_marcas_removidas_mesmo_quando_falha(mundo: Mundo, tmp_path: Path) -> None:
    mundo.visiveis_extra["mensageiro"] = ["/dados/marca-broker"]
    _, _, host = executar(mundo, tmp_path)
    assert host.escritas and host.arquivos == {}


def test_a04_volume_sem_escrita_vira_info(mundo: Mundo, tmp_path: Path) -> None:
    rc, texto, _ = executar(mundo, tmp_path)
    assert rc == 0
    assert any(ln.startswith("[A0.4] INFO") and "broker" in ln for ln in texto.splitlines())


# --- A0.6b -----------------------------------------------------------------------------------------
def test_a06b_arquivador_alcanca_verificador_falha(mundo: Mundo, tmp_path: Path) -> None:
    mundo.alcances_extra.add(("arquivador", "verificador"))
    rc, texto, _ = executar(mundo, tmp_path)
    assert rc == 1
    assert resumo(texto)["A0.6b"] == "FALHOU"
    assert any(
        "[A0.6b] FALHOU" in ln and "arquivador" in ln and "verificador" in ln for ln in texto.splitlines()
    )


def test_a06b_sem_escutas_falha_por_controle_positivo(mundo: Mundo, tmp_path: Path) -> None:
    mundo.escutas_sobem = False
    rc, texto, _ = executar(mundo, tmp_path)
    assert rc == 1
    assert resumo(texto)["A0.6b"] == "FALHOU"
    assert "controle positivo" in texto


def test_a06b_rede_a_mais_falha(mundo: Mundo, tmp_path: Path) -> None:
    redes = mundo.containers["arquivador"]["NetworkSettings"]["Networks"]
    redes["plataforma_net-mcp"] = {"NetworkID": "id-net-mcp", "IPAddress": mundo.ip("arquivador", "net-mcp")}
    _, texto, _ = executar(mundo, tmp_path)
    assert resumo(texto)["A0.6b"] == "FALHOU"


def sidecar(svc: str, *args: str) -> list[str]:
    """Comando da sonda de um serviço REAL: container descartável na rede dele, com o env de proxy dele."""
    return [
        "docker", "run", "--rm", "--network", f"container:{nome_container(svc)}", "--cap-drop", "ALL",
        "--read-only", "--security-opt", "no-new-privileges:true", "--pids-limit", "32",
        "-e", "HTTPS_PROXY=http://egress-proxy:3128", "-e", "NO_PROXY=localhost,127.0.0.1",
        "--entrypoint", "curl", IMAGEM_CURL, *args,
    ]  # fmt: skip


CONECTA = ["-s", "--noproxy", "*", "--connect-timeout", "3", "--max-time", "5", "-o", "/dev/null"]
CONECTA += ["-w", "%{time_connect}"]


def test_a06b_testa_nome_e_cada_ip_com_curl_sem_proxy(mundo: Mundo, tmp_path: Path) -> None:
    """Placeholder: `docker exec <svc> curl`; serviço real (sem curl): sidecar na rede dele. Mesmos alvos."""
    _, _, host = executar(mundo, tmp_path)
    ip_broker = mundo.ip("broker", "net-ingest")
    for destino in ("http://broker:8700/", f"http://{ip_broker}:8700/", "http://egress-proxy:3128/"):
        assert [*sidecar("arquivador", *CONECTA, destino)] in host.cmds, destino
    midia = ["docker", "exec", nome_container("midia-worker"), "curl", *CONECTA]
    for destino in ("http://verificador:8700/", "http://egress-proxy:3128/"):
        assert [*midia, destino] in host.cmds, destino


def test_servicos_reais_nunca_recebem_exec_de_curl_nem_escuta_nc(mundo: Mundo, tmp_path: Path) -> None:
    _, _, host = executar(mundo, tmp_path)
    for svc in REAIS:
        n = nome_container(svc)
        assert not any(c[:3] == ["docker", "exec", n] and "curl" in c for c in host.cmds), svc
        assert not any(c[:4] == ["docker", "exec", "-d", n] for c in host.cmds), svc
        assert any(c[:3] == ["docker", "run", "--rm"] and f"container:{n}" in c for c in host.cmds), svc
    for svc in PLACEHOLDERS:
        assert any(c[:4] == ["docker", "exec", "-d", nome_container(svc)] for c in host.cmds), svc
    # a imagem da sonda é a do placeholder (curl fixada por digest), nunca uma imagem baixada na hora
    for c in host.cmds:
        if c[:3] == ["docker", "run", "--rm"]:
            assert IMAGEM_CURL in c and "latest" not in " ".join(c)


def test_a06b_broker_so_escuta_cada_porta_no_ip_da_rede_dela(mundo: Mundo, tmp_path: Path) -> None:
    """hermes-operadores (net-mcp) alcançar o ingest 8701 do broker seria o vazamento que o IP fixo evita."""
    mundo.ouvintes_broker["net-mcp"].add(8701)
    rc, texto, _ = executar(mundo, tmp_path)
    assert rc == 1 and resumo(texto)["A0.6b"] == "FALHOU"
    assert any(
        "[A0.6b] FALHOU" in ln and "hermes-operadores" in ln and ":8701" in ln and "não previsto" in ln
        for ln in texto.splitlines()
    ), texto


def test_a06b_broker_na_net_mcp_tambem_nao_pode_ouvir_na_8700_da_ingest(mundo: Mundo, tmp_path: Path) -> None:
    mundo.ouvintes_broker["net-ingest"].add(8700)
    _, texto, _ = executar(mundo, tmp_path)
    assert resumo(texto)["A0.6b"] == "FALHOU"
    assert any("arquivador" in ln and ":8700" in ln for ln in linhas_de(texto, "[A0.6b] FALHOU"))


def test_a06b_broker_que_nao_escuta_falha_por_controle_positivo(mundo: Mundo, tmp_path: Path) -> None:
    mundo.broker_ouve = False
    rc, texto, _ = executar(mundo, tmp_path)
    assert rc == 1 and resumo(texto)["A0.6b"] == "FALHOU"
    assert "controle positivo" in texto


def test_a06b_arquivador_nao_alcanca_a_mcp_do_broker(mundo: Mundo, tmp_path: Path) -> None:
    mundo.alcances_extra.add(("arquivador", "broker"))  # simula arquivador com rota até o broker
    _, texto, _ = executar(mundo, tmp_path)
    assert resumo(texto)["A0.6b"] == "FALHOU"


def test_a06b_proxy_alcancavel_so_pelos_vizinhos(mundo: Mundo, tmp_path: Path) -> None:
    mundo.alcances_extra.add(("verificador", PROXY))
    _, texto, _ = executar(mundo, tmp_path)
    assert resumo(texto)["A0.6b"] == "FALHOU"


# --- A0.6 ------------------------------------------------------------------------------------------
def test_a06_broker_alcanca_example_com_falha(mundo: Mundo, tmp_path: Path) -> None:
    mundo.egress_extra.add(("broker", "example.com"))
    rc, texto, _ = executar(mundo, tmp_path)
    assert rc == 1
    assert resumo(texto)["A0.6"] == "FALHOU"
    assert any("[A0.6] FALHOU" in ln and "broker" in ln and "example.com" in ln for ln in texto.splitlines())


def test_a06_internet_direta_falha(mundo: Mundo, tmp_path: Path) -> None:
    mundo.internet_direta.add("arquivador")
    _, texto, _ = executar(mundo, tmp_path)
    assert resumo(texto)["A0.6"] == "FALHOU"


def test_a06_recusa_http_do_proxy_com_rc_0_conta_como_bloqueio(mundo: Mundo, tmp_path: Path) -> None:
    """Revisão G10 (Gemini, PR #5): sem CONNECT o squid responde 403 e o curl sai com rc 0."""
    rc, texto, _ = executar(mundo, tmp_path)
    assert rc == 0, texto
    linhas = [ln for ln in texto.splitlines() if "http://example.com [x]" in ln and ln.startswith("[A0.6]")]
    assert linhas and all(ln.startswith("[A0.6] OK") and "bloqueado" in ln for ln in linhas), linhas


def test_a06_http_via_proxy_que_responde_200_falha(mundo: Mundo, tmp_path: Path) -> None:
    mundo.egress_extra.add(("broker", "example.com"))
    _, texto, _ = executar(mundo, tmp_path)
    assert any(
        ln.startswith("[A0.6] FALHOU") and "http://example.com [x]" in ln for ln in texto.splitlines()
    ), texto


def test_a06_dominio_permitido_que_nao_passa_falha(mundo: Mundo, tmp_path: Path) -> None:
    PERMITIDOS_ORIGINAL = copy.deepcopy(PERMITIDOS)
    try:
        PERMITIDOS["hermes-operadores"] = set()
        _, texto, _ = executar(mundo, tmp_path)
    finally:
        PERMITIDOS.update(PERMITIDOS_ORIGINAL)
    assert resumo(texto)["A0.6"] == "FALHOU"


def test_a06_comandos_da_tabela_e_info_do_websocket(mundo: Mundo, tmp_path: Path) -> None:
    _, texto, host = executar(mundo, tmp_path)
    base = ["-sS", "--connect-timeout", "5", "--max-time", "15", "-o", "/dev/null", "-w", "%{http_code}"]
    # broker e verificador (reais): sonda na rede deles; midia-worker (placeholder): exec direto
    assert sidecar("broker", *base, "https://oauth2.googleapis.com") in host.cmds
    assert sidecar("broker", *base, "-x", "http://egress-proxy:3128", "http://example.com") in host.cmds
    assert sidecar("broker", *base, "--noproxy", "*", "https://1.1.1.1") in host.cmds
    assert sidecar("verificador", *base, "-x", "http://egress-proxy:3128", "https://example.com") in host.cmds
    midia = ["docker", "exec", nome_container("midia-worker"), "curl"]
    assert [*midia, *base, "--noproxy", "*", "https://1.1.1.1"] in host.cmds
    wss = sidecar(
        "arquivador", "-sS", "-x", "http://egress-proxy:3128", "--max-time", "10", "-o", "/dev/null",
        "-w", "%{http_code}", "wss://web.whatsapp.com/ws/chat",
    )  # fmt: skip
    assert wss in host.cmds
    assert any(ln.startswith("[A0.6] INFO") and "wss" in ln for ln in texto.splitlines())


def test_a06_arquivador_so_sai_pelo_proxy_para_o_whatsapp(mundo: Mundo, tmp_path: Path) -> None:
    _, texto, host = executar(mundo, tmp_path)
    base = ["-sS", "--connect-timeout", "5", "--max-time", "15", "-o", "/dev/null", "-w", "%{http_code}"]
    assert sidecar("arquivador", *base, "https://web.whatsapp.com") in host.cmds
    assert sidecar("arquivador", *base, "https://example.com") in host.cmds
    assert sidecar("arquivador", *base, "--noproxy", "*", "https://1.1.1.1") in host.cmds
    for alvo in ("https://web.whatsapp.com [env] passou", "https://example.com [env] bloqueado"):
        assert any(ln.startswith("[A0.6] OK arquivador") and alvo in ln for ln in texto.splitlines()), alvo


# --- A0.8 ------------------------------------------------------------------------------------------
def test_a08_container_de_fora_na_mesma_rede_falha(mundo: Mundo, tmp_path: Path) -> None:
    mundo.fora["hermes-agent-falso"]["redes"]["plataforma_net-mcp"] = {
        "NetworkID": "id-net-mcp",
        "IPAddress": "172.28.0.50",
    }
    rc, texto, _ = executar(mundo, tmp_path)
    assert rc == 1
    assert resumo(texto)["A0.8"] == "FALHOU"
    assert SEGREDO not in texto


def test_a08_hermes_conecta_no_broker_falha(mundo: Mundo, tmp_path: Path) -> None:
    mundo.alcances_extra.add(("hermes-agent-falso", "broker"))
    rc, texto, _ = executar(mundo, tmp_path)
    assert rc == 1
    assert resumo(texto)["A0.8"] == "FALHOU"
    assert any("[A0.8] FALHOU" in ln and "hermes-agent-falso" in ln for ln in texto.splitlines())


def test_a08_hermes_conecta_no_proxy_falha(mundo: Mundo, tmp_path: Path) -> None:
    mundo.alcances_extra.add(("hermes-agent-falso", PROXY))
    _, texto, _ = executar(mundo, tmp_path)
    assert resumo(texto)["A0.8"] == "FALHOU"


def test_a08_tenta_ips_e_nomes_do_broker_e_do_proxy(mundo: Mundo, tmp_path: Path) -> None:
    _, _, host = executar(mundo, tmp_path)
    cli = ["docker", "exec", "hermes-agent-falso", "curl", "-s", "--noproxy", "*"]
    alvos = {c[-1] for c in host.cmds if c[:7] == cli}
    assert "http://broker:8700/" in alvos and "http://egress-proxy:3128/" in alvos
    assert f"http://{mundo.ip('broker', 'net-mcp')}:8700/" in alvos
    assert f"http://{mundo.ip(PROXY, 'egress-broker')}:3128/" in alvos


def test_a08_sem_container_hermes_e_inconclusivo(mundo: Mundo, tmp_path: Path) -> None:
    del mundo.fora["hermes-agent-falso"]
    rc, texto, _ = executar(mundo, tmp_path)
    assert rc == 1
    assert resumo(texto)["A0.8"] == "INCONCLUSIVO"


def test_a08_sem_ferramenta_no_container_e_inconclusivo(mundo: Mundo, tmp_path: Path) -> None:
    mundo.fora["hermes-agent-falso"]["ferramenta"] = None
    rc, texto, _ = executar(mundo, tmp_path)
    assert rc == 1
    assert resumo(texto)["A0.8"] == "INCONCLUSIVO"


def test_a08_usa_python3_quando_nao_ha_curl(mundo: Mundo, tmp_path: Path) -> None:
    mundo.fora["hermes-agent-falso"]["ferramenta"] = "/usr/bin/python3"
    mundo.alcances_extra.add(("hermes-agent-falso", "broker"))
    _, texto, host = executar(mundo, tmp_path)
    assert resumo(texto)["A0.8"] == "FALHOU"
    assert any(c[:4] == ["docker", "exec", "hermes-agent-falso", "python3"] for c in host.cmds)


def _hermes_agent_na_net_mcp(mundo: Mundo, extra: dict[str, dict[str, str]] | None = None) -> None:
    redes = {
        "bridge": {"NetworkID": "id-bridge", "IPAddress": "172.17.0.3"},
        "plataforma_net-mcp": {"NetworkID": "id-net-mcp", "IPAddress": "10.231.10.50"},
        **(extra or {}),
    }
    mundo.fora["hermes-agent"] = {
        "projeto": "",
        "status": "Up 3 days",
        "ferramenta": "/usr/bin/curl",
        "env": [f"API_KEY={SEGREDO}"],
        "redes": redes,
        "mounts": [],
    }


def test_a08_excecao_mvp_hermes_agent_na_net_mcp_alcanca_so_o_broker_8700(
    mundo: Mundo, tmp_path: Path
) -> None:
    _hermes_agent_na_net_mcp(mundo)
    rc, texto, host = executar(mundo, tmp_path)
    assert rc == 0, texto
    assert resumo(texto)["A0.8"] == "VERIFICADO"
    assert any("[A0.8] INFO" in ln and "hermes-agent" in ln and "exceção" in ln for ln in texto.splitlines())
    assert SEGREDO not in texto
    # a exceção não dispensa a sonda: o hermes-agent é testado em todos os alvos, inclusive o ingest 8701
    alvos = {c[-1] for c in host.cmds if c[:4] == ["docker", "exec", "hermes-agent", "curl"]}
    assert "http://broker:8701/" in alvos and f"http://{mundo.ip('broker', 'net-ingest')}:8701/" in alvos
    assert "http://egress-proxy:3128/" in alvos


def test_a08_excecao_mvp_nao_vale_para_outra_rede(mundo: Mundo, tmp_path: Path) -> None:
    _hermes_agent_na_net_mcp(
        mundo, {"plataforma_net-ingest": {"NetworkID": "id-net-ingest", "IPAddress": "10.231.11.50"}}
    )
    rc, texto, _ = executar(mundo, tmp_path)
    assert rc == 1 and resumo(texto)["A0.8"] == "FALHOU"
    assert any("[A0.8] FALHOU" in ln and "hermes-agent" in ln for ln in texto.splitlines())


def test_a08_excecao_mvp_nao_vale_para_o_ingest_do_broker(mundo: Mundo, tmp_path: Path) -> None:
    _hermes_agent_na_net_mcp(mundo)
    mundo.ouvintes_broker["net-mcp"].add(8701)  # broker escutando o ingest também no IP da net-mcp
    rc, texto, _ = executar(mundo, tmp_path)
    assert rc == 1 and resumo(texto)["A0.8"] == "FALHOU"
    assert any("[A0.8] FALHOU" in ln and "8701" in ln for ln in texto.splitlines())


def test_a08_excecao_mvp_nao_vale_para_o_proxy(mundo: Mundo, tmp_path: Path) -> None:
    _hermes_agent_na_net_mcp(mundo)
    mundo.alcances_extra.add(("hermes-agent", PROXY))
    _, texto, _ = executar(mundo, tmp_path)
    assert resumo(texto)["A0.8"] == "FALHOU"


def test_a08_outro_container_na_net_mcp_continua_falhando(mundo: Mundo, tmp_path: Path) -> None:
    """A exceção é só pelo nome `hermes-agent`; qualquer outro (até hermes-agent-falso) segue proibido."""
    mundo.fora["hermes-agent-falso"]["redes"]["plataforma_net-mcp"] = {
        "NetworkID": "id-net-mcp",
        "IPAddress": "10.231.10.51",
    }
    _, texto, _ = executar(mundo, tmp_path)
    assert resumo(texto)["A0.8"] == "FALHOU"


# --- A0.9 ------------------------------------------------------------------------------------------
def test_a09_ntp_nao_sincronizado_falha(mundo: Mundo, tmp_path: Path) -> None:
    mundo.ntp = Resultado(0, "no\n")
    rc, texto, host = executar(mundo, tmp_path)
    assert rc == 1
    assert resumo(texto)["A0.9"] == "FALHOU"
    assert ["timedatectl", "status"] in host.cmds


def test_a09_sem_timedatectl_e_inconclusivo(mundo: Mundo, tmp_path: Path) -> None:
    mundo.ntp = Resultado(127, "comando não encontrado: timedatectl")
    rc, texto, _ = executar(mundo, tmp_path)
    assert rc == 1
    assert resumo(texto)["A0.9"] == "INCONCLUSIVO"


# --- A0.7 ------------------------------------------------------------------------------------------
def test_a07_politica_de_restart_errada_falha(mundo: Mundo, tmp_path: Path) -> None:
    mundo.containers["mensageiro"]["HostConfig"]["RestartPolicy"]["Name"] = "no"
    rc, texto, _ = executar(mundo, tmp_path)
    assert rc == 1
    assert resumo(texto)["A0.7"] == "FALHOU"


def test_a07_espera_ficar_healthy_com_dormir(mundo: Mundo, tmp_path: Path) -> None:
    mundo.health_starting = 10
    rc, texto, host = executar(mundo, tmp_path, reiniciar=True)
    assert rc == 0, texto
    assert resumo(texto)["A0.7"] == "VERIFICADO"
    assert any(s > 0 for s in host.dormiu)


def test_a07_nunca_ficar_healthy_falha(mundo: Mundo, tmp_path: Path) -> None:
    mundo.health_sempre_starting = True
    rc, texto, _ = executar(mundo, tmp_path, reiniciar=True)
    assert rc == 1
    assert resumo(texto)["A0.7"] == "FALHOU"


# --- pré-checagens e subida ------------------------------------------------------------------------
def _sem_up(host: FakeHost) -> bool:
    return not any(c[:2] == ["docker", "compose"] and "up" in c for c in host.cmds)


@pytest.mark.parametrize(
    ("rede", "subredes"),
    [
        pytest.param("outra-rede", "10.231.3.0/25 ", id="subrede_dentro"),
        pytest.param("rede-grande", "10.231.0.0/16 ", id="subrede_contendo"),
        pytest.param("rede-dupla", "172.30.0.0/16 10.231.5.0/24 ", id="segunda_subrede"),
        pytest.param("rede-mcp", "10.231.10.0/25 ", id="net_mcp_fixa"),
        pytest.param("rede-ingest", "10.231.0.0/16 ", id="net_ingest_fixa_dentro_de_16"),
        pytest.param("rede-ingest2", "10.231.11.0/24 ", id="net_ingest_fixa_igual"),
    ],
)
def test_colisao_com_rede_docker_de_outro_projeto_aborta(
    rede: str, subredes: str, mundo: Mundo, tmp_path: Path
) -> None:
    mundo.redes_docker[rede] = subredes
    rc, texto, host = executar(mundo, tmp_path)
    assert rc == 2
    assert "ABORTADO" in texto
    assert _sem_up(host)


@pytest.mark.parametrize(
    "rota",
    [
        "10.231.4.0/24 dev br-abc123 proto kernel scope link src 10.231.4.1",
        "10.231.0.0/16 via 192.0.2.5 dev eth0",
        "10.231.2.7 dev eth0 scope link",
        "10.231.10.0/24 dev br-mcp proto kernel scope link src 10.231.10.1",
        "10.231.11.5 dev eth0 scope link",
    ],
)
def test_colisao_com_rota_do_host_aborta(rota: str, mundo: Mundo, tmp_path: Path) -> None:
    mundo.rotas.append(rota)
    rc, texto, host = executar(mundo, tmp_path)
    assert rc == 2
    assert "ABORTADO" in texto
    assert _sem_up(host)


def test_rota_de_rede_plataforma_existente_nao_aborta(mundo: Mundo, tmp_path: Path) -> None:
    mundo.redes_docker["plataforma_egress-broker"] = "10.231.1.0/24 "
    mundo.rotas.append("10.231.1.0/24 dev br-1a2b3c proto kernel scope link src 10.231.1.1")
    rc, texto, _ = executar(mundo, tmp_path)
    assert rc == 0, texto
    assert "ABORTADO" not in texto


def test_compose_antigo_aborta(mundo: Mundo, tmp_path: Path) -> None:
    mundo.compose_versao = "2.19.1"
    rc, texto, host = executar(mundo, tmp_path)
    assert rc == 2
    assert "ABORTADO" in texto
    assert _sem_up(host)


@pytest.mark.parametrize("versao", ["2.20.0", "v2.29.7", "v5.8.1"])
def test_compose_novo_o_bastante_passa(versao: str, mundo: Mundo, tmp_path: Path) -> None:
    mundo.compose_versao = versao
    rc, texto, _ = executar(mundo, tmp_path)
    assert rc == 0, texto


def test_docker_indisponivel_aborta(mundo: Mundo, tmp_path: Path) -> None:
    mundo.docker_rc = 1
    rc, texto, host = executar(mundo, tmp_path)
    assert rc == 2
    assert "ABORTADO" in texto
    assert _sem_up(host)


def test_up_falhando_registra_diagnostico_e_falha_tudo(mundo: Mundo, tmp_path: Path) -> None:
    mundo.up_rc = 1
    rc, texto, host = executar(mundo, tmp_path)
    assert rc == 1
    assert "unhealthy" in texto
    assert chamou(host, "ps -a") and chamou(host, "logs --no-color --tail 100")
    assert set(resumo(texto).values()) == {"FALHOU"}
    assert list(resumo(texto)) == ACEITES


# --- segredos --------------------------------------------------------------------------------------
def test_segredo_do_container_de_fora_nunca_aparece(
    mundo: Mundo, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for reiniciar in (False, True):
        _, texto, host = executar(mundo, tmp_path, reiniciar)
        assert SEGREDO not in texto
        assert SEGREDO not in capsys.readouterr().out
        assert SEGREDO not in json.dumps(host.cmds)


def test_nunca_inspeciona_container_de_fora_por_inteiro(mundo: Mundo, tmp_path: Path) -> None:
    _, _, host = executar(mundo, tmp_path, reiniciar=True)
    fora = set(mundo.fora)
    inspecoes_de_fora = [c for c in host.cmds if c[:2] == ["docker", "inspect"] and fora & set(c)]
    assert inspecoes_de_fora
    for c in inspecoes_de_fora:
        assert "--format" in c, c
        assert c[c.index("--format") + 1] in ("{{json .NetworkSettings.Networks}}", "{{json .Mounts}}"), c
    assert not any(
        c[:2] == ["docker", "inspect"] and "--format" not in c and fora & set(c) for c in host.cmds
    )


# --- compatibilidade com o Python do host (>= 3.8, só stdlib) --------------------------------------
FONTES = [RAIZ / "src" / "verificar_host" / "__init__.py", RAIZ / "src" / "verificar_host" / "fase0.py"]


@pytest.mark.parametrize("fonte", FONTES, ids=lambda p: p.name)
def test_fonte_roda_em_python_38_e_so_usa_stdlib(fonte: Path) -> None:
    codigo = fonte.read_text()
    arvore = ast.parse(codigo, feature_version=(3, 8))
    if fonte.name == "fase0.py":
        assert "from __future__ import annotations" in codigo
    for no in ast.walk(arvore):
        if isinstance(no, ast.Import):
            modulos = [a.name.split(".")[0] for a in no.names]
        elif isinstance(no, ast.ImportFrom):
            modulos = [(no.module or "").split(".")[0]]
        else:
            continue
        for mod in modulos:
            assert mod in sys.stdlib_module_names, mod
    for proibido in ("datetime.UTC", "removeprefix", "removesuffix", "match ", "strict=True", "tomllib"):
        assert proibido not in codigo, proibido


# --- HostReal e main -------------------------------------------------------------------------------
def test_host_real_rodar_sucesso_ausente_e_timeout() -> None:
    h = fase0.HostReal()
    ok = h.rodar([sys.executable, "-c", "print('oi')"], 30)
    assert ok.rc == 0 and ok.saida.strip() == "oi"
    assert h.rodar(["comando-que-nao-existe-xyz"], 5).rc == 127
    assert h.rodar([sys.executable, "-c", "import time; time.sleep(30)"], 1).rc == 124
    assert h.rodar([sys.executable, "-c", "import sys; sys.exit(3)"], 30).rc == 3


def test_host_real_escrever_e_remover(tmp_path: Path) -> None:
    h = fase0.HostReal()
    alvo = tmp_path / "marca-x"
    h.escrever(str(alvo), "token")
    assert alvo.read_text() == "token"
    h.remover(str(alvo))
    assert not alvo.exists()
    h.remover(str(alvo))  # já removido: sem erro
    h.dormir(0)


def test_main_usa_o_host_real_e_as_opcoes(
    monkeypatch: pytest.MonkeyPatch, mundo: Mundo, tmp_path: Path
) -> None:
    hosts: list[FakeHost] = []

    def fabrica() -> FakeHost:
        hosts.append(FakeHost(mundo))
        return hosts[-1]

    monkeypatch.setattr(fase0, "HostReal", fabrica)
    log = tmp_path / "sub" / "fase-0.txt"
    rc = fase0.main(["--compose", COMPOSE_ARG, "--log", str(log), "--reiniciar-docker"])
    assert rc == 0
    assert log.is_file() and "RESUMO " in log.read_text()
    assert ["systemctl", "restart", "docker"] in hosts[0].cmds
