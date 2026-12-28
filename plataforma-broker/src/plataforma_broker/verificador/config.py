"""Configuração do verificador por variáveis de ambiente (tokens sempre por arquivo `*_FILE`)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from plataforma_broker.jid import canonico

PORTA_PADRAO = 8800
_NUMERO = re.compile(r"\d{5,20}")


class ConfigInvalida(ValueError):
    """Variável ausente ou malformada (a mensagem nomeia a variável, nunca o valor de um segredo)."""


def _obrigatoria(env: Mapping[str, str], nome: str) -> str:
    valor = env.get(nome, "").strip()
    if not valor:
        raise ConfigInvalida(f"{nome} não definido")
    return valor


def _url(env: Mapping[str, str], nome: str) -> str:
    valor = _obrigatoria(env, nome).rstrip("/")
    partes = urlsplit(valor)
    if partes.scheme not in ("http", "https") or not partes.hostname or partes.query or partes.fragment:
        raise ConfigInvalida(f"{nome} deve ser uma URL http(s) sem consulta")
    return valor


def _token(env: Mapping[str, str], nome_arquivo: str) -> str:
    caminho = _obrigatoria(env, nome_arquivo)
    try:
        token = Path(caminho).read_text(encoding="utf-8").strip()
    except OSError as e:
        raise ConfigInvalida(f"{nome_arquivo}: arquivo ilegível ({type(e).__name__})") from e
    if len(token) < 16 or any(c.isspace() for c in token):
        raise ConfigInvalida(f"{nome_arquivo}: token vazio, curto ou com espaços")
    return token


def _usuario(valor: str, nome: str) -> str:
    """Aceita só o número/id ou o JID completo; devolve só a parte do usuário."""
    usuario = valor.strip().partition("@")[0].partition(":")[0]
    if not _NUMERO.fullmatch(usuario):
        raise ConfigInvalida(f"{nome} inválido (esperado só dígitos)")
    return usuario


def _porta(env: Mapping[str, str], nome: str, padrao: int) -> int:
    bruto = env.get(nome, "").strip()
    if not bruto:
        return padrao
    if not bruto.isdigit() or not 1 <= int(bruto) <= 65535:
        raise ConfigInvalida(f"{nome} inválido")
    return int(bruto)


def _numero_positivo(env: Mapping[str, str], nome: str, padrao: float) -> float:
    bruto = env.get(nome, "").strip()
    if not bruto:
        return padrao
    try:
        valor = float(bruto)
    except ValueError as e:
        raise ConfigInvalida(f"{nome} inválido") from e
    if valor <= 0:
        raise ConfigInvalida(f"{nome} deve ser positivo")
    return valor


@dataclass(frozen=True)
class Config:
    grupo: str
    leon_numero: str
    leon_lid: str
    broker_url: str
    mensageiro_url: str
    token_broker: str = field(repr=False)  # Bearer do verificador no /interno do broker
    token_postar: str = field(repr=False)  # Bearer do verificador no /postar do mensageiro
    token_eventos: str = field(repr=False)  # Bearer que o mensageiro usa em /eventos e /heartbeat
    dados: Path = Path("/dados")
    host: str = "127.0.0.1"
    porta: int = PORTA_PADRAO
    intervalo: float = 3.0
    chip_jids: frozenset[str] = frozenset()

    @property
    def leon_jids(self) -> frozenset[str]:
        return frozenset({f"{self.leon_numero}@s.whatsapp.net", f"{self.leon_lid}@lid"})

    @property
    def caminho_estado(self) -> Path:
        return self.dados / "verificador.db"


def config_do_ambiente(env: Mapping[str, str]) -> Config:
    grupo = _obrigatoria(env, "GRUPO_APROVACOES")
    try:
        grupo = canonico(grupo)
    except ValueError as e:
        raise ConfigInvalida("GRUPO_APROVACOES inválido") from e
    if not grupo.endswith("@g.us"):
        raise ConfigInvalida("GRUPO_APROVACOES deve ser um grupo (@g.us)")
    chip: set[str] = set()
    for item in _obrigatoria(env, "CHIP_JIDS").split(","):
        item = item.strip()
        if item:
            try:
                chip.add(canonico(item if "@" in item else f"{item}@s.whatsapp.net"))
            except ValueError as e:
                raise ConfigInvalida("CHIP_JIDS inválido") from e
    return Config(
        grupo=grupo,
        leon_numero=_usuario(_obrigatoria(env, "LEON_NUMERO"), "LEON_NUMERO"),
        leon_lid=_usuario(_obrigatoria(env, "LEON_LID"), "LEON_LID"),
        broker_url=_url(env, "BROKER_URL"),
        mensageiro_url=_url(env, "MENSAGEIRO_URL"),
        token_broker=_token(env, "VERIFICADOR_BROKER_TOKEN_FILE"),
        token_postar=_token(env, "VERIFICADOR_POSTAR_TOKEN_FILE"),
        token_eventos=_token(env, "MENSAGEIRO_EVENTOS_TOKEN_FILE"),
        dados=dados_do_ambiente(env),
        host=env.get("VERIFICADOR_HOST", "").strip() or "127.0.0.1",
        porta=_porta(env, "VERIFICADOR_PORT", PORTA_PADRAO),
        intervalo=_numero_positivo(env, "VERIFICADOR_INTERVALO", 3.0),
        chip_jids=frozenset(chip),
    )


def config_broker(env: Mapping[str, str]) -> tuple[str, str]:
    """(BROKER_URL, token) — o suficiente para o comando de emergência `aprovar`, que só fala com o broker."""
    return _url(env, "BROKER_URL"), _token(env, "VERIFICADOR_BROKER_TOKEN_FILE")


def dados_do_ambiente(env: Mapping[str, str]) -> Path:
    return Path(env.get("VERIFICADOR_DADOS_DIR", "").strip() or "/dados")
