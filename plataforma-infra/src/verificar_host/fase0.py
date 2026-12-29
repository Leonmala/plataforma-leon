"""Prova no host da fase 0 da plataforma-leon: aceites A0.4 a A0.9.

Só stdlib e compatível com Python >= 3.8 (roda no host com o python3 do sistema, via verificar/fase-0.sh).
Tudo que toca o host passa por um `Host` (comandos, arquivos, espera), então os testes usam um host falso.

MVP do arquivo WhatsApp: broker e arquivador rodam imagens REAIS (sem curl, nc nem sleep). As sondas
que antes eram `docker exec <svc> curl ...` passam, para esses dois, por um container descartável (a
imagem curl já fixada do projeto) que ENTRA NA REDE do serviço (`--network container:<svc>`): mesma
sub-rede, mesmo IP de origem para o squid, mesmas rotas e o mesmo env de proxy. Os ouvintes de teste
(nc) só existem nos placeholders; o broker real escuta sozinho (MCP 8700 no IP da net-mcp, ingest
8701 no IP da net-ingest) e a prova confere que cada porta só responde na rede certa. Exceção do MVP
(A0.8): o container `hermes-agent` pode estar na net-mcp e alcançar SÓ o broker:8700.

Regras: nunca roda down/rm/volume rm; nunca imprime env nem `docker inspect` completo de container que não
é do projeto "plataforma" (só --format de redes e de mounts); `systemctl restart docker` só com a flag.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import secrets
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Any, Protocol, TextIO

PROJETO = "plataforma"
PREFIXO_REDE = PROJETO + "_"
VAZIOS = (
    "broker",
    "verificador",
    "arquivador",
    "midia-worker",
    "mensageiro",
    "hermes-operadores",
    "casa-gestor",
)
PROXY = "egress-proxy"
TODOS = (*VAZIOS, PROXY)
UIDS = {svc: str(10001 + i) for i, svc in enumerate(VAZIOS)}
UIDS["casa-gestor"] = UIDS["hermes-operadores"]  # a casa e o gestor dividem o volume casa-hermes: mesmo uid
ACEITES = ("A0.4", "A0.5", "A0.6", "A0.6b", "A0.7", "A0.8", "A0.9")

# redes (sem o prefixo do projeto) -> serviços que dividem cada uma; igual ao compose.yaml
MEMBROS_DAS_REDES = {
    "net-mcp": ("hermes-operadores", "broker", "casa-gestor"),
    "net-ingest": ("arquivador", "broker"),
    "net-ingest-midia": ("midia-worker", "broker"),
    "net-aprov": ("broker", "verificador", "mensageiro"),
    "net-casa": ("broker", "casa-gestor"),
    "egress-broker": ("broker", PROXY),
    "egress-arquivador": ("arquivador", PROXY),
    "egress-midia-worker": ("midia-worker", PROXY),
    "egress-mensageiro": ("mensageiro", PROXY),
    "egress-hermes-operadores": ("hermes-operadores", PROXY),
    "egress-casa-gestor": ("casa-gestor", PROXY),
    "saida": (PROXY,),
}
# serviços com imagem real: sem curl/nc dentro, sondados por container descartável na rede deles
REAIS = ("broker", "verificador", "arquivador", "mensageiro", "hermes-operadores", "casa-gestor")
# serviços que podem não existir: o mensageiro tem `profiles: [chip]` e só sobe quando houver chip
OPCIONAIS = ("mensageiro",)
# sub-redes fixas do compose (egress 1-6; net-mcp/ingest/aprov/casa com IP fixo): sem colisão com o host
SUBREDES_FIXAS = (
    *(f"10.231.{i}.0/24" for i in range(1, 7)),
    "10.231.10.0/24",
    "10.231.11.0/24",
    "10.231.12.0/24",
    "10.231.13.0/24",
)
# ouvintes reais: serviço -> {rede (sem prefixo): porta}. Cada porta só escuta no IP da rede dela
# (o /interno do broker, 8702, só na net-aprov; o /admin, 8703, só na net-casa; o status, 8710, na net-mcp)
OUVINTES_REAIS = {
    "broker": {"net-mcp": 8700, "net-ingest": 8701, "net-aprov": 8702, "net-casa": 8703},
    "verificador": {"net-aprov": 8800},
    "mensageiro": {"net-aprov": 8801},
    "casa-gestor": {"net-mcp": 8710},
}
# exceção do MVP (A0.8): container de fora -> rede do projeto em que pode estar (só o broker:8700 e o
# status do gestor, 8710, nela: o status exige Bearer)
EXCECOES_MVP = {os.environ.get("HERMES_CONTAINER") or "hermes-agent": "net-mcp"}
PORTA_MCP = 8700
PORTA_STATUS = 8710
# único volume dividido de propósito: os perfis da casa (o gateway os usa; o gestor os aplica). O do
# gestor (tokens admin/status e chaves) e os demais têm um dono só.
VOLUMES_COMPARTILHADOS = {PREFIXO_REDE + "casa-hermes": {"hermes-operadores", "casa-gestor"}}
VARS_PROXY = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy")

FMT_PS = '{{.Names}}\\t{{.Label "com.docker.compose.project"}}'
FMT_PS_STATUS = '{{.Names}}\\t{{.Status}}\\t{{.Label "com.docker.compose.project"}}'
ESCUTA = (
    r"while :; do printf 'HTTP/1.0 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok'"
    r" | nc -l -p 8700; done"
)
PORTA_ESCUTA = 8700
PORTA_PROXY = 3128
URL_PROXY = f"http://{PROXY}:{PORTA_PROXY}"

# (serviço, url, modo, deve_passar); modo: "env" = só o env do container, "x" = -x proxy, "sem" = --noproxy
CASOS_EGRESS = (
    ("broker", "https://oauth2.googleapis.com", "env", True),
    ("broker", "https://example.com", "env", False),
    ("broker", "https://web.whatsapp.com", "env", False),
    ("broker", "http://example.com", "x", False),
    ("arquivador", "https://web.whatsapp.com", "env", True),
    ("arquivador", "https://example.com", "env", False),
    ("arquivador", "https://oauth2.googleapis.com", "env", False),
    ("midia-worker", "https://web.whatsapp.com", "env", True),
    ("midia-worker", "https://example.com", "env", False),
    ("midia-worker", "https://oauth2.googleapis.com", "env", False),
    ("mensageiro", "https://web.whatsapp.com", "env", True),
    ("mensageiro", "https://example.com", "env", False),
    ("mensageiro", "https://oauth2.googleapis.com", "env", False),
    ("hermes-operadores", "https://api.anthropic.com", "env", True),
    ("hermes-operadores", "https://api.telegram.org", "env", True),
    ("hermes-operadores", "https://github.com", "env", False),
    ("hermes-operadores", "https://example.com", "env", False),
    ("hermes-operadores", "https://web.whatsapp.com", "env", False),
    ("casa-gestor", "https://github.com", "env", True),
    ("casa-gestor", "https://api.anthropic.com", "env", False),
    ("casa-gestor", "https://api.telegram.org", "env", False),
    ("casa-gestor", "https://example.com", "env", False),
    ("verificador", "https://example.com", "x", False),
)


@dataclass(frozen=True)
class Resultado:
    rc: int
    saida: str = ""


class Host(Protocol):
    def rodar(self, cmd: list[str], timeout: int = 60) -> Resultado: ...

    def escrever(self, caminho: str, texto: str) -> None: ...

    def remover(self, caminho: str) -> None: ...

    def dormir(self, segundos: float) -> None: ...


class HostReal:
    """Executa de verdade: subprocess (timeout -> rc 124; comando ausente -> rc 127)."""

    def rodar(self, cmd: list[str], timeout: int = 60) -> Resultado:
        try:
            p = subprocess.run(  # noqa: S603
                cmd,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=timeout,
                stdin=subprocess.DEVNULL,
                check=False,
            )
        except FileNotFoundError:
            return Resultado(127, "comando não encontrado: " + cmd[0])
        except PermissionError:
            return Resultado(126, "sem permissão para executar: " + cmd[0])
        except subprocess.TimeoutExpired:
            return Resultado(124, f"timeout após {timeout}s: {' '.join(cmd[:4])}")
        saida = p.stdout or ""
        if p.returncode != 0 and p.stderr:
            saida = saida + ("\n" if saida and not saida.endswith("\n") else "") + p.stderr
        return Resultado(p.returncode, saida)

    def escrever(self, caminho: str, texto: str) -> None:
        fd = os.open(caminho, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        with os.fdopen(fd, "w") as arq:
            arq.write(texto)

    def remover(self, caminho: str) -> None:
        try:
            os.remove(caminho)
        except FileNotFoundError:
            pass

    def dormir(self, segundos: float) -> None:
        time.sleep(segundos)


def _json(texto: str) -> Any:
    try:
        return json.loads(texto)
    except ValueError:
        return None


def _redes_esperadas() -> dict[str, set[str]]:
    saida: dict[str, set[str]] = {svc: set() for svc in TODOS}
    for rede, membros in MEMBROS_DAS_REDES.items():
        for svc in membros:
            saida[svc].add(rede)
    return saida


ESPERADAS = _redes_esperadas()


def _sem_prefixo(nome_rede: str) -> str:
    return nome_rede[len(PREFIXO_REDE) :] if nome_rede.startswith(PREFIXO_REDE) else nome_rede


def _agora_utc() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _estado_de(lista: list[str]) -> str:
    if "FALHOU" in lista:
        return "FALHOU"
    if "INCONCLUSIVO" in lista or "OK" not in lista:
        return "INCONCLUSIVO"
    return "VERIFICADO"


def _redes_v4(texto: str) -> list[ipaddress.IPv4Network]:
    saida: list[ipaddress.IPv4Network] = []
    for token in texto.split():
        try:
            rede = ipaddress.ip_network(token, strict=False)
        except ValueError:
            continue
        if isinstance(rede, ipaddress.IPv4Network):
            saida.append(rede)
    return saida


def _versao(texto: str) -> tuple[int, int] | None:
    achado = re.search(r"(\d+)\.(\d+)", texto)
    return (int(achado.group(1)), int(achado.group(2))) if achado else None


class _Verificador:
    def __init__(self, host: Host, compose: str, reiniciar_docker: bool, log: str) -> None:
        self.host = host
        self.compose = compose
        self.reiniciar_docker = reiniciar_docker
        self.log = log
        self.arq: TextIO | None = None
        self.estados: dict[str, list[str]] = {a: [] for a in ACEITES}
        self.marcas: list[str] = []
        self.nomes: dict[str, str] = {}
        self.inspecao: dict[str, dict[str, Any]] = {}
        self.fora: dict[str, dict[str, Any]] = {}
        self.todos: tuple[str, ...] = TODOS  # serviços presentes (os OPCIONAIS ausentes saem em descobrir)
        self.vazios: tuple[str, ...] = VAZIOS
        self.erro = False

    # --- saída -------------------------------------------------------------------------------------
    def emitir(self, texto: str) -> None:
        print(texto, flush=True)
        if self.arq is not None:
            self.arq.write(texto + "\n")
            self.arq.flush()

    def reg(self, aceite: str, estado: str, texto: str, rotulo: str = "") -> None:
        self.estados[aceite].append(estado)
        self.emitir(f"[{aceite}] {estado} {rotulo}{texto}")

    def bloco(self, titulo: str, saida: str) -> None:
        self.emitir(f"--- {titulo}")
        for linha in saida.rstrip().splitlines():
            self.emitir("    " + linha)

    # --- comandos ----------------------------------------------------------------------------------
    def docker(self, args: list[str], timeout: int = 60) -> Resultado:
        return self.host.rodar(["docker", *args], timeout)

    def compose_(self, args: list[str], timeout: int = 60) -> Resultado:
        return self.host.rodar(["docker", "compose", "-p", PROJETO, "-f", self.compose, *args], timeout)

    def exec_(self, container: str, args: list[str], timeout: int = 30) -> Resultado:
        return self.docker(["exec", container, *args], timeout)

    def ct(self, svc: str) -> str:
        """Nome do container do projeto que roda o serviço."""
        return self.nomes[svc]

    def svc_de(self, container: str) -> str | None:
        for svc, nome in self.nomes.items():
            if nome == container:
                return svc
        return None

    def imagem_sonda(self) -> str:
        """Imagem da sonda descartável: a do 1º placeholder (curl, já fixada por digest no compose)."""
        for svc in VAZIOS:
            if svc not in REAIS:
                return str((self.inspecao[svc].get("Config") or {}).get("Image") or "")
        return ""

    def curl_em(self, container: str, args: list[str], timeout: int = 30) -> Resultado:
        """curl no container: exec nos placeholders; nos reais, container descartável na rede deles."""
        svc = self.svc_de(container)
        if svc not in REAIS:
            return self.exec_(container, ["curl", *args], timeout)
        env: list[str] = []
        for item in (self.inspecao[svc].get("Config") or {}).get("Env") or []:
            if str(item).split("=", 1)[0] in VARS_PROXY:
                env += ["-e", str(item)]
        cmd = ["run", "--rm", "--network", f"container:{container}", "--cap-drop", "ALL", "--read-only"]
        cmd += ["--security-opt", "no-new-privileges:true", "--pids-limit", "32", *env]
        cmd += ["--entrypoint", "curl", self.imagem_sonda(), *args]
        return self.docker(cmd, timeout)

    # --- fluxo -------------------------------------------------------------------------------------
    def executar(self) -> int:
        os.makedirs(os.path.dirname(os.path.abspath(self.log)), exist_ok=True)
        with open(self.log, "w", encoding="utf-8") as arq:
            self.arq = arq
            try:
                return self._fluxo()
            except Exception as exc:  # um erro inesperado não pode esconder o que já foi provado
                self.erro = True
                self.emitir(f"ERRO INTERNO: {type(exc).__name__}: {exc}")
                return self.finalizar()
            finally:
                self.limpar_marcas()
                self.arq = None

    def _fluxo(self) -> int:
        ref = os.environ.get("REF", "desconhecida")
        self.emitir(f"# verificar_host fase 0 | data={_agora_utc()} (UTC) | ref={ref}")
        motivo = self.prechecagens()
        if motivo:
            self.emitir(f"ABORTADO: {motivo}")
            return 2

        # timeout largo: na 1ª vez o compose também faz o build (pip/npm) de broker e arquivador
        r = self.compose_(["up", "-d", "--wait", "--wait-timeout", "240"], 1200)
        if r.rc != 0:
            self.bloco("compose up falhou", r.saida)
            self.bloco("compose ps -a", self.compose_(["ps", "-a"]).saida)
            self.bloco("compose logs", self.compose_(["logs", "--no-color", "--tail", "100"], 120).saida)
            return self.falha_total("o compose up --wait falhou")

        if not self.descobrir():
            return self.falha_total("não consegui descobrir/inspecionar os 8 containers do projeto")
        self.descobrir_fora()

        self.a05("A0.5", "")
        self.a04()
        self.armar_escutas()
        self.a06b("A0.6b", "")
        self.a06("A0.6", "")
        self.a08()
        self.a09()
        self.a07()

        self.bloco("logs do egress-proxy (compose logs, últimas 200)", self.diagnostico_proxy())
        self.limpar_marcas()
        return self.finalizar()

    def diagnostico_proxy(self) -> str:
        r = self.compose_(["logs", "--no-color", "--tail", "200", PROXY], 120)
        cache = self.exec_(self.ct(PROXY), ["/usr/bin/cat", "/var/log/squid/cache.log"])
        return r.saida + "\n--- cache.log do squid\n" + cache.saida

    def falha_total(self, motivo: str) -> int:
        for a in ACEITES:
            self.reg(a, "FALHOU", motivo)
        return self.finalizar()

    def finalizar(self) -> int:
        finais: dict[str, str] = {}
        for a in ACEITES:
            estado = _estado_de([e for e in self.estados[a] if e != "INFO"])
            if a == "A0.7" and estado == "VERIFICADO" and not self.reiniciar_docker:
                estado = "PARCIAL"
            finais[a] = estado
        self.emitir("RESUMO " + " ".join(f"{a}={finais[a]}" for a in ACEITES))
        ruim = any(v in ("FALHOU", "INCONCLUSIVO") for v in finais.values())
        return 1 if (ruim or self.erro) else 0

    def limpar_marcas(self) -> None:
        marcas, self.marcas = self.marcas, []
        for caminho in marcas:
            try:
                self.host.remover(caminho)
            except OSError as exc:
                self.emitir(f"# aviso: não removi {caminho}: {exc}")

    # --- pré-checagens -----------------------------------------------------------------------------
    def prechecagens(self) -> str | None:
        r = self.docker(["version", "--format", "{{.Server.Version}}"], 30)
        if r.rc != 0:
            return f"docker indisponível (docker version rc={r.rc})"
        v_docker = r.saida.strip()
        r = self.host.rodar(["docker", "compose", "version", "--short"], 30)
        v_compose = _versao(r.saida)
        if r.rc != 0 or v_compose is None:
            return f"docker compose indisponível (rc={r.rc})"
        self.emitir(f"# docker={v_docker} compose={r.saida.strip()}")
        if v_compose < (2, 20):
            return f"docker compose {r.saida.strip()} < 2.20 (configs com file exigem >= 2.20)"

        alvos = [ipaddress.ip_network(s) for s in SUBREDES_FIXAS]
        r = self.docker(["network", "ls", "--format", "{{.Name}}"], 30)
        proprias: set[ipaddress.IPv4Network] = set()
        for nome in [ln.strip() for ln in r.saida.splitlines() if ln.strip()]:
            fmt = "{{range .IPAM.Config}}{{.Subnet}} {{end}}"
            subs = _redes_v4(self.docker(["network", "inspect", "--format", fmt, nome], 30).saida)
            if nome.startswith(PREFIXO_REDE):
                proprias.update(subs)
                continue
            for sub in subs:
                for alvo in alvos:
                    if sub.overlaps(alvo):
                        return f"sub-rede {alvo} colide com {sub} da rede Docker '{nome}' (outro projeto)"
        r = self.host.rodar(["ip", "-o", "-4", "route", "show"], 30)
        if r.rc != 0:
            self.emitir(
                f"# aviso: não consegui ler as rotas do host (rc={r.rc}); colisão por rota não checada"
            )
            return None
        for linha in r.saida.splitlines():
            partes = linha.split()
            if not partes or partes[0] == "default":
                continue
            for rota in _redes_v4(partes[0]):
                if rota in proprias:
                    continue
                for alvo in alvos:
                    if rota.overlaps(alvo):
                        return f"sub-rede {alvo} colide com a rota do host {rota}"
        return None

    # --- descoberta --------------------------------------------------------------------------------
    def descobrir(self) -> bool:
        r = self.compose_(["ps", "-a", "--format", "{{.Service}} {{.Name}}"])
        self.nomes = {}
        for linha in r.saida.splitlines():
            partes = linha.split()
            if len(partes) == 2:
                self.nomes[partes[0]] = partes[1]
        faltam = [svc for svc in TODOS if svc not in self.nomes and svc not in OPCIONAIS]
        if r.rc != 0 or faltam:
            self.emitir(f"# serviços ausentes no compose ps: {faltam}")
            return False
        self.todos = tuple(svc for svc in TODOS if svc in self.nomes)
        self.vazios = tuple(svc for svc in VAZIOS if svc in self.nomes)
        for svc in OPCIONAIS:
            if svc not in self.nomes:
                self.emitir(f"# {svc} não está no projeto (profile chip): não verificado")
        return self.carregar_inspecao()

    def carregar_inspecao(self) -> bool:
        r = self.docker(["inspect", *[self.ct(svc) for svc in self.todos]])
        dados = _json(r.saida)
        if r.rc != 0 or not isinstance(dados, list):
            self.emitir(f"# docker inspect dos containers do projeto falhou (rc={r.rc})")
            return False
        por_nome = {str(d.get("Name", "")).lstrip("/"): d for d in dados if isinstance(d, dict)}
        if any(self.ct(svc) not in por_nome for svc in self.todos):
            return False
        self.inspecao = {svc: por_nome[self.ct(svc)] for svc in self.todos}
        return True

    def listar_fora(self, com_status: bool) -> list[tuple[str, str]]:
        """Containers cujo projeto compose não é o nosso: (nome, status). Só nomes, status e rótulo."""
        if com_status:
            r = self.docker(["ps", "-a", "--format", FMT_PS_STATUS])
        else:
            r = self.docker(["ps", "--format", FMT_PS])
        saida: list[tuple[str, str]] = []
        for linha in r.saida.splitlines():
            if not linha.strip():
                continue
            partes = linha.split("\t") if "\t" in linha else linha.split()
            indice = 2 if com_status else 1
            projeto = partes[indice].strip() if len(partes) > indice else ""
            status = partes[1].strip() if com_status and len(partes) > 1 else ""
            if projeto != PROJETO:
                saida.append((partes[0].strip(), status))
        return saida

    def descobrir_fora(self) -> None:
        self.fora = {}
        for nome, _ in self.listar_fora(False):
            redes_r = self.docker(["inspect", "--format", "{{json .NetworkSettings.Networks}}", nome])
            mounts_r = self.docker(["inspect", "--format", "{{json .Mounts}}", nome])
            redes = _json(redes_r.saida) if redes_r.rc == 0 else None
            mounts = _json(mounts_r.saida) if mounts_r.rc == 0 else None
            if redes_r.rc == 0 and redes_r.saida.strip() == "null":
                redes = {}
            if mounts_r.rc == 0 and mounts_r.saida.strip() == "null":
                mounts = []
            self.fora[nome] = {
                "redes": redes if isinstance(redes, dict) else None,
                "mounts": mounts if isinstance(mounts, list) else None,
            }

    # --- A0.5 --------------------------------------------------------------------------------------
    def a05(self, aceite: str, rot: str) -> None:
        seguras = ("no-new-privileges", "no-new-privileges:true", "no-new-privileges=true")
        for svc in self.todos:
            d = self.inspecao[svc]
            hc = d.get("HostConfig") or {}
            prob: list[str] = []
            if hc.get("Privileged"):
                prob.append("privileged")
            if hc.get("CapAdd"):
                prob.append(f"cap_add={hc['CapAdd']}")
            if "ALL" not in [str(c).upper() for c in (hc.get("CapDrop") or [])]:
                prob.append("sem cap_drop ALL")
            if hc.get("ReadonlyRootfs") is not True:
                prob.append("rootfs gravável")
            if not any(str(o) in seguras for o in (hc.get("SecurityOpt") or [])):
                prob.append("sem no-new-privileges")
            modo = str(hc.get("NetworkMode") or "")
            if modo == "host" or modo.startswith("container:"):
                prob.append(f"network_mode={modo}")
            for chave in ("PidMode", "IpcMode", "UsernsMode"):
                if hc.get(chave) == "host":
                    prob.append(f"{chave}=host")
            if hc.get("Devices"):
                prob.append("devices")
            if hc.get("PortBindings"):
                prob.append("portas publicadas")
            usuario = str((d.get("Config") or {}).get("User") or "")
            if usuario.split(":")[0] in ("", "0", "root"):
                prob.append(f"user='{usuario}'")
            for mt in d.get("Mounts") or []:
                if "docker.sock" in f"{mt.get('Source', '')}{mt.get('Destination', '')}":
                    prob.append("mount com docker.sock")
            if svc in VAZIOS:
                r = self.exec_(self.ct(svc), ["ls", "/var/run/docker.sock", "/run/docker.sock"])
                if r.rc == 0:
                    prob.append("docker.sock existe dentro do container")
                r = self.exec_(self.ct(svc), ["id", "-u"])
                if r.saida.strip() != UIDS[svc]:
                    prob.append(f"uid efetivo '{r.saida.strip()[:20]}' != {UIDS[svc]}")
            if prob:
                self.reg(aceite, "FALHOU", f"{svc}: {'; '.join(prob)}", rot)
            else:
                self.reg(aceite, "OK", f"{svc}: endurecimento confere", rot)

    # --- A0.4 --------------------------------------------------------------------------------------
    def a04(self) -> None:
        fontes_fora: set[str] = set()
        volumes_fora: set[str] = set()
        for nome, info in self.fora.items():
            if info["mounts"] is None:
                self.reg("A0.4", "INCONCLUSIVO", f"não consegui ler os mounts do container de fora {nome}")
                continue
            for mt in info["mounts"]:
                if isinstance(mt, dict):
                    if mt.get("Source"):
                        fontes_fora.add(str(mt["Source"]))
                    if mt.get("Name"):
                        volumes_fora.add(str(mt["Name"]))
        donos: dict[str, set[str]] = {}
        volumes: dict[str, str] = {}  # serviço -> nome do volume montado em /dados
        problemas: dict[str, list[str]] = {svc: [] for svc in self.todos}
        for svc in self.todos:
            prob = problemas[svc]
            for mt in self.inspecao[svc].get("Mounts") or []:
                tipo = str(mt.get("Type", ""))
                src = str(mt.get("Source") or "")
                dst = str(mt.get("Destination") or "")
                nome = str(mt.get("Name") or "")
                if tipo == "bind":
                    esperado = svc == PROXY and dst == "/etc/squid/squid.conf"
                    if not (esperado and src.endswith("/egress/squid.conf")):
                        prob.append(f"bind inesperado {src} -> {dst}")
                elif tipo not in ("volume", "tmpfs"):
                    prob.append(f"mount do tipo {tipo or '?'} em {dst}")
                if src in ("/", "/var/run", "/run") or "docker.sock" in src + dst:
                    prob.append(f"origem perigosa {src}")
                if src and src in fontes_fora:
                    prob.append(f"mesma origem de mount de container de fora: {src}")
                if tipo == "volume":
                    donos.setdefault(nome, set()).add(svc)
                    if nome in volumes_fora:
                        prob.append(f"volume {nome} também montado em container de fora")
                    if dst == "/dados":
                        volumes[svc] = nome
        for nome, quem in donos.items():
            if len(quem) > 1 and quem != VOLUMES_COMPARTILHADOS.get(nome):
                for svc in quem:
                    problemas[svc].append(f"volume {nome} compartilhado entre {sorted(quem)}")
        for svc in self.todos:
            if problemas[svc]:
                self.reg("A0.4", "FALHOU", f"{svc}: {'; '.join(problemas[svc])}")
            else:
                self.reg("A0.4", "OK", f"{svc}: mounts conferem")
        self.leitura_cruzada(volumes)

    def leitura_cruzada(self, volumes: dict[str, str]) -> None:
        tokens: dict[str, str] = {}
        pontos: dict[str, str] = {}
        for svc, nome_vol in volumes.items():
            r = self.docker(["volume", "inspect", "--format", "{{.Mountpoint}}", nome_vol], 30)
            ponto = r.saida.strip()
            if r.rc != 0 or not ponto.startswith("/"):
                self.reg("A0.4", "INCONCLUSIVO", f"{svc}: não achei o Mountpoint do volume {nome_vol}")
                continue
            token = secrets.token_hex(16)
            caminho = f"{ponto}/marca-{svc}"
            try:
                self.host.escrever(caminho, token)
            except OSError as exc:
                self.reg("A0.4", "INCONCLUSIVO", f"{svc}: não gravei a marca em {ponto}: {exc}")
                continue
            self.marcas.append(caminho)
            tokens[svc] = token
            pontos[svc] = ponto
        for svc, token in tokens.items():
            r = self.exec_(self.ct(svc), ["cat", f"/dados/marca-{svc}"])
            if r.rc == 0 and r.saida.strip() == token:
                self.reg("A0.4", "OK", f"{svc}: controle positivo, o dono lê a própria marca")
            else:
                self.reg("A0.4", "FALHOU", f"{svc}: controle positivo falhou, o dono não leu a própria marca")
        for svc in self.vazios:
            comando = ["find", "/", "-path", "/proc", "-prune", "-o", "-path", "/sys", "-prune"]
            comando += ["-o", "-name", "marca-*", "-print"]
            r = self.exec_(self.ct(svc), comando, 120)
            vistas = {ln.strip() for ln in r.saida.splitlines() if ln.startswith("/") and "marca-" in ln}
            esperadas = {f"/dados/marca-{svc}"} if svc in tokens else set()
            extras = sorted(vistas - esperadas)
            if extras:
                self.reg("A0.4", "FALHOU", f"{svc}: enxerga marca(s) que não são dela: {extras}")
            else:
                self.reg("A0.4", "OK", f"{svc}: só enxerga a própria marca ({len(vistas)} encontrada(s))")
        for svc in tokens:
            r = self.exec_(self.ct(svc), ["touch", "/dados/.teste-escrita"])
            if r.rc != 0:
                self.reg(
                    "A0.4", "INFO", f"{svc}: uid {UIDS[svc]} não grava em /dados (volume root:root); esperado"
                )
            else:
                self.reg("A0.4", "INFO", f"{svc}: uid {UIDS[svc]} grava em /dados")
                self.host.remover(f"{pontos[svc]}/.teste-escrita")

    # --- escutas e alcance -------------------------------------------------------------------------
    def armar_escutas(self) -> None:
        for svc in self.vazios:
            if svc in REAIS:
                continue  # o serviço real escuta sozinho; imagem sem nc/sh de teste
            r = self.docker(["exec", "-d", self.ct(svc), "timeout", "900", "sh", "-c", ESCUTA])
            if r.rc != 0:
                self.emitir(f"# aviso: não consegui armar a escuta em {svc} (rc={r.rc})")
        self.host.dormir(2)

    def conecta(self, container: str, destino: str, porta: int) -> bool:
        comando = ["-s", "--noproxy", "*", "--connect-timeout", "3", "--max-time", "5"]
        comando += ["-o", "/dev/null", "-w", "%{time_connect}", f"http://{destino}:{porta}/"]
        r = self.curl_em(container, comando, 20)
        if r.rc == 0:
            return True
        # só a 1ª linha é o %{time_connect} do stdout; o resto pode ser o stderr do curl ou do docker,
        # que traz IPs com pontos e não pode virar "conectou" (revisão G10 do PR #5, DeepSeek)
        linhas = r.saida.splitlines()
        m = re.fullmatch(r"\d+\.\d+", linhas[0].strip()) if linhas else None
        return m is not None and float(m.group(0)) > 0

    def a06b(self, aceite: str, rot: str) -> None:
        ips: dict[str, list[str]] = {}
        for svc in self.todos:
            redes = (self.inspecao[svc].get("NetworkSettings") or {}).get("Networks") or {}
            nomes = {k[len(PREFIXO_REDE) :] if k.startswith(PREFIXO_REDE) else k for k in redes}
            ips[svc] = [str(v["IPAddress"]) for v in redes.values() if v.get("IPAddress")]
            if nomes == ESPERADAS[svc]:
                self.reg(aceite, "OK", f"{svc}: redes exatas {sorted(nomes)}", rot)
            else:
                msg = f"{svc}: redes {sorted(nomes)} != esperadas {sorted(ESPERADAS[svc])}"
                self.reg(aceite, "FALHOU", msg, rot)
        redes_ip: dict[str, dict[str, str]] = {}
        for svc in self.todos:
            redes = (self.inspecao[svc].get("NetworkSettings") or {}).get("Networks") or {}
            redes_ip[svc] = {
                _sem_prefixo(k): str(v["IPAddress"]) for k, v in redes.items() if v.get("IPAddress")
            }
        for cli in self.vazios:
            ok = True
            alcanca: list[str] = []
            for alvo in [s for s in self.todos if s != cli]:
                previsto = bool(ESPERADAS[cli] & ESPERADAS[alvo])
                if alvo in REAIS:
                    ok = self.a06b_real(aceite, rot, cli, alvo, redes_ip[alvo]) and ok
                    if previsto:
                        alcanca.append(alvo)
                    continue
                porta = PORTA_PROXY if alvo == PROXY else PORTA_ESCUTA
                conectou: list[str] = []
                for end in [alvo, *ips[alvo]]:
                    if self.conecta(self.ct(cli), end, porta):
                        conectou.append(end)
                if previsto and not conectou:
                    ok = False
                    msg = f"{cli} não alcançou {alvo}:{porta}: controle positivo falhou (par previsto)"
                    self.reg(aceite, "FALHOU", msg, rot)
                elif previsto:
                    alcanca.append(alvo)
                elif conectou:
                    ok = False
                    msg = f"{cli} alcança {alvo}:{porta} via {conectou} (par não previsto)"
                    self.reg(aceite, "FALHOU", msg, rot)
            if ok:
                self.reg(aceite, "OK", f"{cli}: alcança só {sorted(alcanca)}", rot)

    def a06b_real(self, aceite: str, rot: str, cli: str, alvo: str, ips_do_alvo: dict[str, str]) -> bool:
        """Alvo com imagem real: cada porta só responde no IP da rede dela, e só para quem está nessa rede."""
        ouvintes = OUVINTES_REAIS.get(alvo, {})
        compartilhadas = ESPERADAS[cli] & ESPERADAS[alvo]
        portas = sorted({PORTA_ESCUTA, *ouvintes.values()})
        ok = True
        pontos = [
            (alvo, compartilhadas),
            *[(ip, {rede} & ESPERADAS[cli]) for rede, ip in ips_do_alvo.items()],
        ]
        for end, redes_alcancaveis in pontos:
            for porta in portas:
                esperado = any(ouvintes.get(rede) == porta for rede in redes_alcancaveis)
                conectou = self.conecta(self.ct(cli), end, porta)
                if esperado and not conectou:
                    ok = False
                    msg = f"{cli} não alcançou {alvo}({end}):{porta}: controle positivo falhou (par previsto)"
                    self.reg(aceite, "FALHOU", msg, rot)
                elif conectou and not esperado:
                    ok = False
                    msg = f"{cli} alcança {alvo}({end}):{porta} (não previsto: porta só na rede dela)"
                    self.reg(aceite, "FALHOU", msg, rot)
        return ok

    # --- A0.6 --------------------------------------------------------------------------------------
    def a06(self, aceite: str, rot: str) -> None:
        base = ["-sS", "--connect-timeout", "5", "--max-time", "15", "-o", "/dev/null"]
        base += ["-w", "%{http_code}"]
        extras = {"env": [], "x": ["-x", URL_PROXY], "sem": ["--noproxy", "*"]}
        casos = [c for c in CASOS_EGRESS if c[0] in self.todos]
        casos += [(svc, "https://1.1.1.1", "sem", False) for svc in self.vazios]
        for svc, url, modo, deve in casos:
            r = self.curl_em(self.ct(svc), [*base, *extras[modo], url], 30)
            passou = r.rc == 0
            if url.startswith("http://"):
                # sem CONNECT, a recusa do squid volta como resposta HTTP dele (403) e o curl sai com rc 0
                # (revisão G10 do PR #5); só conta como passou se a resposta for 2xx/3xx
                codigo = r.saida.strip()[:3]
                passou = passou and codigo[:1] in ("2", "3")
            desc = f"{svc} -> {url} [{modo}]"
            if passou == deve:
                self.reg(aceite, "OK", f"{desc} {'passou' if passou else 'bloqueado'} (rc={r.rc})", rot)
            else:
                esperado = "passar" if deve else "falhar"
                saida = r.saida.strip().replace("\n", " ")[:160]
                self.reg(aceite, "FALHOU", f"{desc} deveria {esperado}, rc={r.rc} saída={saida}", rot)
        if aceite == "A0.6":
            comando = ["-sS", "-x", URL_PROXY, "--max-time", "10", "-o", "/dev/null"]
            comando += ["-w", "%{http_code}", "wss://web.whatsapp.com/ws/chat"]
            r = self.curl_em(self.ct("arquivador"), comando, 30)
            saida = r.saida.strip().replace("\n", " ")[:160]
            self.reg(
                "A0.6", "INFO", f"arquivador wss://web.whatsapp.com/ws/chat via proxy: rc={r.rc} {saida}"
            )

    # --- A0.8 --------------------------------------------------------------------------------------
    def a08(self) -> None:
        ids_projeto: dict[str, str] = {}  # id da rede -> nome sem prefixo
        for d in self.inspecao.values():
            for nome_rede, v in ((d.get("NetworkSettings") or {}).get("Networks") or {}).items():
                if v.get("NetworkID"):
                    ids_projeto[str(v["NetworkID"])] = _sem_prefixo(nome_rede)
        for nome, info in self.fora.items():
            if info["redes"] is None:
                self.reg("A0.8", "INCONCLUSIVO", f"não consegui ler as redes do container de fora {nome}")
                continue
            comuns = {str(v.get("NetworkID")) for v in info["redes"].values()} & set(ids_projeto)
            permitida = EXCECOES_MVP.get(nome)
            if permitida:
                # exceção do MVP: só a net-mcp (e só o broker:8700 nela, provado abaixo); outra rede falha
                comuns = {i for i in comuns if ids_projeto[i] != permitida}
            if comuns:
                self.reg("A0.8", "FALHOU", f"{nome} compartilha rede com o projeto ({len(comuns)} rede(s))")
            elif permitida:
                self.reg(
                    "A0.8",
                    "INFO",
                    f"{nome}: exceção do MVP, pode estar na {permitida} (só broker:{PORTA_MCP})",
                )
                self.reg("A0.8", "OK", f"{nome} não compartilha outras redes com o projeto")
            else:
                self.reg("A0.8", "OK", f"{nome} não compartilha rede com o projeto")
        alvos: list[tuple[str, int]] = []
        permitidos: set[tuple[str, int]] = set()
        for svc, portas in (
            ("broker", (PORTA_ESCUTA, *OUVINTES_REAIS["broker"].values())),
            ("casa-gestor", (PORTA_STATUS,)),
            (PROXY, (PORTA_PROXY,)),
        ):
            redes = (self.inspecao[svc].get("NetworkSettings") or {}).get("Networks") or {}
            for porta in sorted(set(portas)):
                alvos.append((svc, porta))
                for nome_rede, v in redes.items():
                    if not v.get("IPAddress"):
                        continue
                    alvos.append((str(v["IPAddress"]), porta))
                    na_mcp = _sem_prefixo(nome_rede) == "net-mcp"
                    # a Marina só alcança na net-mcp o MCP do broker (8700) e o status do gestor (8710)
                    if (svc, porta) in (("broker", PORTA_MCP), ("casa-gestor", PORTA_STATUS)) and na_mcp:
                        permitidos.add((str(v["IPAddress"]), porta))
        # o nome só resolve nas redes que o container divide com o broker / o gestor
        permitidos.add(("broker", PORTA_MCP))
        permitidos.add(("casa-gestor", PORTA_STATUS))
        hermes = [n for n in self.fora if re.search(r"hermes|webui|bancada", n, re.IGNORECASE)]
        if not hermes:
            self.reg(
                "A0.8", "INCONCLUSIVO", "nenhum container hermes/webui/bancada encontrado para a prova ativa"
            )
        for nome in hermes:
            r = self.exec_(nome, ["sh", "-c", "command -v curl || command -v python3 || command -v bash"])
            achada = r.saida.strip().splitlines()[0] if r.rc == 0 and r.saida.strip() else ""
            ferramenta = os.path.basename(achada)
            if ferramenta not in ("curl", "python3", "bash"):
                self.reg("A0.8", "INCONCLUSIVO", f"{nome}: sem curl/python3/bash para testar a conexão")
                continue
            conectou = [f"{d}:{p}" for d, p in alvos if self.sonda(nome, ferramenta, d, p)]
            if nome in EXCECOES_MVP:
                conectou = [
                    c for c in conectou if (c.rsplit(":", 1)[0], int(c.rsplit(":", 1)[1])) not in permitidos
                ]
            if conectou:
                self.reg("A0.8", "FALHOU", f"{nome} conecta em {conectou}")
            else:
                self.reg("A0.8", "OK", f"{nome} ({ferramenta}) não conecta no broker nem no egress-proxy")

    def sonda(self, container: str, ferramenta: str, destino: str, porta: int) -> bool:
        if ferramenta == "curl":
            return self.conecta(container, destino, porta)
        if ferramenta == "python3":
            codigo = "import socket, sys; socket.create_connection((sys.argv[1], int(sys.argv[2])), 3)"
            r = self.exec_(container, ["python3", "-c", codigo, destino, str(porta)], 15)
        else:
            r = self.exec_(container, ["bash", "-c", "exec 3<>/dev/tcp/$1/$2", "_", destino, str(porta)], 15)
        return r.rc == 0

    # --- A0.9 --------------------------------------------------------------------------------------
    def a09(self) -> None:
        r = self.host.rodar(["timedatectl", "show", "-p", "NTPSynchronized", "--value"], 30)
        if r.rc == 127:
            self.reg("A0.9", "INCONCLUSIVO", "timedatectl não encontrado")
        elif r.rc == 0 and r.saida.strip() == "yes":
            self.reg("A0.9", "OK", "NTPSynchronized=yes")
        else:
            self.reg("A0.9", "FALHOU", f"NTPSynchronized={r.saida.strip()[:40]!r} (rc={r.rc})")
        self.bloco("timedatectl status", self.host.rodar(["timedatectl", "status"], 30).saida)

    # --- A0.7 --------------------------------------------------------------------------------------
    def a07(self) -> None:
        for svc in self.todos:
            politica = ((self.inspecao[svc].get("HostConfig") or {}).get("RestartPolicy") or {}).get("Name")
            if politica == "unless-stopped":
                self.reg("A0.7", "OK", f"{svc}: restart=unless-stopped")
            else:
                self.reg("A0.7", "FALHOU", f"{svc}: restart={politica!r}, esperado unless-stopped")
        if self.reiniciar_docker:
            quando = "systemctl restart docker"
            r = self.host.rodar(["systemctl", "restart", "docker"], 300)
            if r.rc == 0 and not self.esperar_daemon():
                self.reg("A0.7", "FALHOU", "o daemon do docker não voltou em 120s")
                return
        else:
            quando = "compose restart"
            r = self.compose_(["restart"], 300)
        if r.rc != 0:
            self.reg("A0.7", "FALHOU", f"{quando} falhou (rc={r.rc}): {r.saida.strip()[:160]}")
            return
        self.reg("A0.7", "INFO", f"{quando} executado")
        if not self.esperar_healthy():
            self.reg("A0.7", "FALHOU", "os containers não ficaram healthy em 240s após o reinício")
            return
        self.reg("A0.7", "OK", "todos os containers voltaram healthy após o reinício")
        if not self.carregar_inspecao():
            self.reg("A0.7", "FALHOU", "não consegui reinspecionar os containers após o reinício")
            return
        self.armar_escutas()
        self.a05("A0.7", "[A0.5 após reinício] ")
        self.a06b("A0.7", "[A0.6b após reinício] ")
        self.a06("A0.7", "[A0.6 após reinício] ")
        if self.reiniciar_docker:
            for nome, status in self.listar_fora(True):
                self.reg("A0.7", "INFO", f"container de fora após o reinício: {nome}: {status}")

    def esperar_daemon(self) -> bool:
        esperado = 0
        while True:
            if self.docker(["info", "--format", "{{.ServerVersion}}"], 30).rc == 0:
                return True
            if esperado >= 120:
                return False
            self.host.dormir(5)
            esperado += 5

    def esperar_healthy(self) -> bool:
        esperado = 0
        while True:
            todos = True
            for svc in self.todos:
                r = self.docker(["inspect", "--format", "{{.State.Health.Status}}", self.ct(svc)], 30)
                if r.saida.strip() != "healthy":
                    todos = False
                    break
            if todos:
                return True
            if esperado >= 240:
                return False
            self.host.dormir(5)
            esperado += 5


def verificar(host: Host, compose: str, reiniciar_docker: bool, log: str) -> int:
    """Roda todas as provas e devolve o rc: 0 = nada falhou; 1 = falhou/inconclusivo; 2 = abortado."""
    return _Verificador(host, compose, reiniciar_docker, log).executar()


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        prog="verificar_host.fase0", description="Prova no host da fase 0 (A0.4-A0.9)"
    )
    ap.add_argument("--compose", required=True, help="caminho do compose.yaml")
    ap.add_argument("--log", required=True, help="arquivo de log (também vai para stdout)")
    ap.add_argument("--reiniciar-docker", action="store_true", help="roda 'systemctl restart docker' (A0.7)")
    args = ap.parse_args(argv)
    return verificar(HostReal(), args.compose, args.reiniciar_docker, args.log)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
