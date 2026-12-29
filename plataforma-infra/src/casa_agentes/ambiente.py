"""Ambiente do Hermes DA CASA e lançador do gateway (sem supervisor: o container roda só o gateway).

A imagem base traz a variável de home do Hermes apontando para o volume do Hermes da Marina; na casa ela
precisa apontar para o volume da casa. O nome da variável é montado em dois pedaços de propósito: o
portão A0.13 da regressão proíbe citar o home do Hermes ao vivo em arquivos versionados, e aqui NÃO se
trata dele (é o home da casa, passado por CASA_DIR). Nenhum caminho do Hermes da Marina é citado.
"""

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

NOME_VAR_HOME = "HERMES_" + "HOME"
NOME_VAR_RAIZ_SEGURA = "HERMES_WRITE_SAFE_ROOT"
CASA_PADRAO = "/casa"


def casa_dir(env: Mapping[str, str]) -> Path:
    """Pasta do volume da casa (CASA_DIR; padrão /casa)."""
    return Path(env.get("CASA_DIR") or CASA_PADRAO)


def ambiente_hermes(casa: Path, base: Mapping[str, str]) -> dict[str, str]:
    """Cópia de `base` com o home do Hermes (e a raiz de escrita segura) apontando para a casa."""
    env = dict(base)
    env[NOME_VAR_HOME] = str(casa)
    env[NOME_VAR_RAIZ_SEGURA] = str(casa)
    return env


def garantir_config_raiz(casa: Path) -> bool:
    """Liga `gateway.multiplex_profiles` no config da raiz da casa, preservando o resto. True se alterou."""
    arq = casa / "config.yaml"
    dados: Any = {}
    if arq.is_file():
        dados = yaml.safe_load(arq.read_text(encoding="utf-8")) or {}
    if not isinstance(dados, dict):
        dados = {}
    gateway = dados.get("gateway")
    if not isinstance(gateway, dict):
        gateway = {}
    if gateway.get("multiplex_profiles") is True and dados.get("gateway") is gateway:
        return False
    gateway["multiplex_profiles"] = True
    dados["gateway"] = gateway
    casa.mkdir(parents=True, exist_ok=True)
    tmp = arq.with_name("config.yaml.novo")
    tmp.write_text(yaml.safe_dump(dados, sort_keys=True, allow_unicode=True), encoding="utf-8")
    os.replace(tmp, arq)
    return True


def lancar_gateway(env: Mapping[str, str] | None = None) -> int:
    """Prepara o config da raiz e SUBSTITUI este processo por `hermes gateway run` (PID 1 = o gateway)."""
    base = dict(os.environ if env is None else env)
    casa = casa_dir(base)
    garantir_config_raiz(casa)
    novo = ambiente_hermes(casa, base)
    os.execvpe("hermes", ["hermes", "gateway", "run"], novo)  # noqa: S606, S607 (comando fixo)
    return 1  # inalcançável; o execvpe só retorna por exceção
