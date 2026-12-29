"""Checagem mínima da política do broker (`plataforma-infra/deploy/politicas/<agente>.yaml`).

O pacote da casa roda na imagem do Hermes, que não tem `plataforma_broker`; por isso a checagem das chaves é
replicada aqui (fonte: `plataforma_broker/politica.py`). Um teste compara as constantes com as do broker no
mesmo repositório (guarda de deriva). O broker continua sendo o juiz final: ele valida com o PRÓPRIO código
ao receber as políticas, e política recusada por ele mantém a anterior.

As ferramentas e a chave `vault` são as da Peça 2 (vault por agente); o broker atual ainda não as conhece, e a
réplica já as aceita para a planta poder declarar `vault: {ligado: true}` assim que o broker entregar.
"""

from __future__ import annotations

import re
from collections.abc import Hashable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

FERRAMENTAS_BROKER = frozenset(
    {
        "wa_conversas",
        "wa_search",
        "wa_thread",
        "mail_search",
        "mail_thread",
        "wa_enviar",
        "mail_enviar",
        "minhas_pendentes",
    }
)
FERRAMENTAS_VAULT = frozenset({"vault_listar", "vault_ler", "vault_buscar", "vault_escrever"})
FERRAMENTAS_VALIDAS = FERRAMENTAS_BROKER | FERRAMENTAS_VAULT
FERRAMENTAS_MAIL = frozenset({"mail_search", "mail_thread"})
CHAVES_TOPO = frozenset({"agente", "ferramentas", "whatsapp", "escrita", "gmail", "vault"})
CHAVES_WA = frozenset({"conversas", "grupos_com_privados", "grupos_com_privados_por_nome"})
CHAVES_ESCRITA = frozenset({"whatsapp", "email"})
CHAVES_GMAIL = frozenset({"dominios"})
CHAVES_VAULT = frozenset({"escrita", "limite_mb"})
_NOME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class PoliticaInvalida(Exception):
    """Política ilegível ou fora do esquema (a mensagem nunca traz o conteúdo do arquivo)."""


@dataclass(frozen=True)
class ResumoPolitica:
    agente: str
    ferramentas: tuple[str, ...]
    tem_vault: bool


class _Carregador(yaml.SafeLoader):
    """SafeLoader que rejeita chave duplicada (o PyYAML aceitaria a última em silêncio)."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Hashable, Any]:
        vistas: set[Hashable] = set()
        for chave_no, _ in node.value:
            chave = self.construct_object(chave_no, deep=True)
            if isinstance(chave, Hashable):
                if chave in vistas:
                    raise yaml.constructor.ConstructorError(
                        None, None, f"chave duplicada: {chave!r}", chave_no.start_mark
                    )
                vistas.add(chave)
        return super().construct_mapping(node, deep=deep)


def carregar_yaml(texto: str) -> Any:
    """YAML seguro e sem chave duplicada (usado também pelos outros arquivos da planta)."""
    return yaml.load(texto, Loader=_Carregador)  # noqa: S506 (SafeLoader estrito)


def _mapa(valor: Any, permitidas: frozenset[str], onde: str) -> dict[str, Any]:
    if not isinstance(valor, dict):
        raise PoliticaInvalida(f"{onde}: deve ser um mapa")
    if any(not isinstance(k, str) for k in valor):
        raise PoliticaInvalida(f"{onde}: chaves devem ser texto")
    extras = sorted(set(valor) - permitidas)
    if extras:
        raise PoliticaInvalida(f"{onde}: chave(s) desconhecida(s): {', '.join(extras)}")
    return valor


def _lista_de_textos(valor: Any, onde: str) -> tuple[str, ...]:
    if not isinstance(valor, list):
        raise PoliticaInvalida(f"{onde}: deve ser uma lista")
    for item in valor:
        if not isinstance(item, str) or not item.strip() or len(item) > 200:
            raise PoliticaInvalida(f"{onde}: itens devem ser texto não vazio (até 200)")
    return tuple(valor)


def _booleano(valor: Any, onde: str) -> bool:
    if not isinstance(valor, bool):
        raise PoliticaInvalida(f"{onde}: deve ser true ou false")
    return valor


def checar_politica(caminho: Path) -> ResumoPolitica:
    """Confere o arquivo (mesmas regras de chave do carregador do broker); levanta `PoliticaInvalida`."""
    try:
        dados = carregar_yaml(caminho.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise PoliticaInvalida(f"não foi possível ler/interpretar o YAML ({type(e).__name__})") from e
    topo = _mapa(dados, CHAVES_TOPO, "raiz")
    agente = topo.get("agente")
    if not isinstance(agente, str) or not _NOME.fullmatch(agente):
        raise PoliticaInvalida("agente: obrigatório, minúsculas/dígitos/-/_ (até 64)")
    if agente != caminho.stem:
        raise PoliticaInvalida("agente difere do nome do arquivo")
    if "ferramentas" not in topo:
        raise PoliticaInvalida("ferramentas: obrigatório")
    ferramentas = _lista_de_textos(topo["ferramentas"], "ferramentas")
    desconhecidas = sorted(set(ferramentas) - FERRAMENTAS_VALIDAS)
    if desconhecidas:
        raise PoliticaInvalida(f"ferramentas desconhecidas: {', '.join(desconhecidas)}")
    wa = _mapa(topo.get("whatsapp", {}), CHAVES_WA, "whatsapp")
    for chave, valor in wa.items():
        _lista_de_textos(valor, f"whatsapp.{chave}")
    escrita = _mapa(topo.get("escrita", {}), CHAVES_ESCRITA, "escrita")
    escrita_wa = _booleano(escrita.get("whatsapp", False), "escrita.whatsapp")
    escrita_email = _booleano(escrita.get("email", False), "escrita.email")
    if "wa_enviar" in ferramentas and not escrita_wa:
        raise PoliticaInvalida("wa_enviar exige escrita.whatsapp: true")
    if "mail_enviar" in ferramentas and not escrita_email:
        raise PoliticaInvalida("mail_enviar exige escrita.email: true")
    tem_gmail = False
    if "gmail" in topo:
        gmail = _mapa(topo["gmail"], CHAVES_GMAIL, "gmail")
        dominios = gmail.get("dominios")
        if not isinstance(dominios, list) or not dominios:
            raise PoliticaInvalida("gmail.dominios: deve ser uma lista não vazia")
        _lista_de_textos(dominios, "gmail.dominios")
        tem_gmail = True
    if FERRAMENTAS_MAIL & set(ferramentas) and not tem_gmail:
        raise PoliticaInvalida("mail_search/mail_thread exigem `gmail.dominios` na política")
    tem_vault = "vault" in topo
    if tem_vault:
        vault = _mapa(topo["vault"], CHAVES_VAULT, "vault")
        limite = vault.get("limite_mb")
        if isinstance(limite, bool) or not isinstance(limite, int) or not 1 <= limite <= 200:
            raise PoliticaInvalida("vault.limite_mb: inteiro de 1 a 200")
        vault_escrita = _booleano(vault.get("escrita", False), "vault.escrita")
        if "vault_escrever" in ferramentas and not vault_escrita:
            raise PoliticaInvalida("vault_escrever exige vault.escrita: true")
    if FERRAMENTAS_VAULT & set(ferramentas) and not tem_vault:
        raise PoliticaInvalida("ferramentas vault_* exigem a chave `vault` na política")
    return ResumoPolitica(agente=agente, ferramentas=ferramentas, tem_vault=tem_vault)
