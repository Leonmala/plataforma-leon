"""Montagem do serviço do gestor a partir do ambiente do container (`python -m casa_agentes gestor`)."""

import logging
import os
import sys
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from casa_agentes.ambiente import ambiente_hermes, casa_dir
from casa_agentes.gestor import Caminhos, Dependencias, Gestor, instalar_sinais
from casa_agentes.reais import (
    AplicadorEmbutido,
    BrokerHttp,
    ExecutorReal,
    GitReal,
    RelogioReal,
    SondaGatewayArquivo,
    ValidadorEmbutido,
)
from casa_agentes.status import ServidorStatus

REPO_PADRAO = "https://github.com/Leonmala/plataforma-leon.git"


class ConfigInvalida(Exception):
    """Configuração do ambiente inválida; a mensagem é só o nome da variável (nunca o valor)."""


@dataclass(frozen=True)
class Config:
    repo_url: str
    branch: str
    caminhos: Caminhos
    broker_url: str
    broker_token_arquivo: Path
    status_host: str
    status_porta: int
    status_token_arquivo: Path
    intervalo_s: float
    espera_reconcile_s: float


def _numero(env: Mapping[str, str], nome: str, padrao: float, minimo: float, maximo: float) -> float:
    bruto = env.get(nome)
    if bruto is None or bruto == "":
        return padrao
    try:
        valor = float(bruto)
    except ValueError:
        raise ConfigInvalida(nome) from None
    if not minimo <= valor <= maximo:
        raise ConfigInvalida(nome)
    return valor


def ler_config(env: Mapping[str, str]) -> Config:
    segredos = Path(env.get("CASA_SEGREDOS_DIR") or "/dados/segredos")
    host = env.get("CASA_STATUS_HOST", "")
    if not host or host in ("0.0.0.0", "::"):  # noqa: S104 (recusa escutar em tudo: só no IP da net-mcp)
        raise ConfigInvalida("CASA_STATUS_HOST")
    broker = env.get("BROKER_ADMIN_URL", "")
    if not broker:
        raise ConfigInvalida("BROKER_ADMIN_URL")
    token_status = env.get("CASA_STATUS_TOKEN_FILE", "")
    if not token_status:
        raise ConfigInvalida("CASA_STATUS_TOKEN_FILE")
    return Config(
        repo_url=env.get("CASA_REPO_URL") or REPO_PADRAO,
        branch=env.get("CASA_BRANCH") or "main",
        caminhos=Caminhos(
            clone=Path(env.get("CASA_CLONE_DIR") or "/dados/clone"),
            estado=Path(env.get("CASA_ESTADO_DIR") or "/dados/estado"),
            segredos=segredos,
            casa=casa_dir(env),
        ),
        broker_url=broker,
        broker_token_arquivo=Path(env.get("BROKER_ADMIN_TOKEN_FILE") or str(segredos / "admin-token")),
        status_host=host,
        status_porta=int(_numero(env, "CASA_STATUS_PORT", 8710, 1, 65535)),
        status_token_arquivo=Path(token_status),
        intervalo_s=_numero(env, "CASA_INTERVALO_S", 300, 1, 86400),
        espera_reconcile_s=_numero(env, "CASA_ESPERA_RECONCILE_S", 45, 0, 600),
    )


def montar(cfg: Config, env: Mapping[str, str]) -> Gestor:
    """Dependências reais. O git sai pelo proxy do ambiente; a fumaça roda o hermes com o home da casa."""
    exec_git = ExecutorReal(
        {
            **env,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
        }
    )
    exec_hermes = ExecutorReal(ambiente_hermes(cfg.caminhos.casa, _sem_proxy(env)))
    c = cfg.caminhos
    deps = Dependencias(
        git=GitReal(cfg.repo_url, c.clone, cfg.branch, exec_git),
        validador=ValidadorEmbutido(c.clone),
        aplicador=AplicadorEmbutido(c.clone),
        broker=BrokerHttp(cfg.broker_url, cfg.broker_token_arquivo),
        executor=exec_hermes,
        relogio=RelogioReal(),
        sonda=SondaGatewayArquivo(c.casa),
    )
    return Gestor(c, deps, espera_reconcile_s=cfg.espera_reconcile_s)


def _sem_proxy(env: Mapping[str, str]) -> dict[str, str]:
    """A fumaça fala com o gateway da casa pelo volume; o gestor não tem (nem deve ter) saída para o LLM."""
    return {k: v for k, v in env.items() if k.lower() not in ("https_proxy", "http_proxy", "all_proxy")}


def principal(argv: list[str], env: Mapping[str, str] | None = None) -> int:
    """Roda o gestor (laço de 5 min) e o servidor de status até SIGTERM. Códigos de saída: 0 ok, 2 config."""
    ambiente = dict(os.environ if env is None else env)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s", stream=sys.stdout)
    if argv:
        print("uso: python -m casa_agentes gestor", file=sys.stderr)
        return 2
    try:
        cfg = ler_config(ambiente)
    except ConfigInvalida as exc:
        print(f"configuracao_invalida variavel={exc}", file=sys.stderr)
        return 2
    os.umask(0o002)  # perfis criados pelo gestor ficam graváveis pelo grupo da casa
    for pasta in (cfg.caminhos.clone, cfg.caminhos.estado, cfg.caminhos.segredos):
        pasta.mkdir(parents=True, exist_ok=True)
    gestor = montar(cfg, ambiente)
    servidor = ServidorStatus(cfg.status_host, cfg.status_porta, cfg.status_token_arquivo, gestor.status)
    parar = threading.Event()
    instalar_sinais(parar)
    servidor.iniciar()
    try:
        gestor.rodar(cfg.intervalo_s, parar.is_set)
    finally:
        servidor.parar()
    return 0
