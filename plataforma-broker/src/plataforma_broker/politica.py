"""Política por agente (`<dados>/politicas/<agente>.yaml`): schema estrito, lida só na partida.

Qualquer erro levanta `PoliticaInvalida` e o serviço não sobe. O que não está na política é negado.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Hashable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

FERRAMENTAS_VALIDAS = frozenset(
    {"wa_conversas", "wa_search", "wa_thread", "wa_enviar", "mail_enviar", "minhas_pendentes"}
)
_AGENTE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_CHAVES_TOPO = {"agente", "ferramentas", "whatsapp", "escrita", "gmail"}
_CHAVES_WA = {"conversas", "grupos_com_privados", "grupos_com_privados_por_nome"}
_CHAVES_ESCRITA = {"whatsapp", "email"}
_CHAVES_GMAIL = {"dominios"}
_DOMINIO = re.compile(
    r"^(?=.{3,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$"
)
_CONTROLE = re.compile(r"[\x00-\x1f\x7f]")


class PoliticaInvalida(Exception):
    """Política ausente, ilegível ou fora do schema."""


@dataclass(frozen=True)
class Politica:
    agente: str
    ferramentas: Sequence[str]
    conversas: Sequence[str] = ()
    grupos_com_privados: Sequence[str] = ()
    grupos_com_privados_por_nome: Sequence[str] = ()
    hash: str = field(default="", compare=False)  # SHA-256 do arquivo (auditoria da partida)
    # Escrita (envio com aprovação): destinos de WhatsApp = o que a política já deixa ler; e-mail só nos
    # domínios exatos de `gmail.dominios`.
    escrita_whatsapp: bool = False
    escrita_email: bool = False
    gmail_dominios: Sequence[str] = ()

    def __post_init__(self) -> None:
        for campo in (
            "ferramentas",
            "conversas",
            "grupos_com_privados",
            "grupos_com_privados_por_nome",
            "gmail_dominios",
        ):
            object.__setattr__(self, campo, tuple(getattr(self, campo)))


class _Loader(yaml.SafeLoader):
    """SafeLoader que rejeita chaves duplicadas (o PyYAML aceitaria a última em silêncio)."""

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


def _lista_de_textos(valor: Any, onde: str, *, jid: bool) -> tuple[str, ...]:
    if not isinstance(valor, list):
        raise PoliticaInvalida(f"{onde}: deve ser uma lista")
    saida: list[str] = []
    for item in valor:
        if not isinstance(item, str) or not item.strip():
            raise PoliticaInvalida(f"{onde}: itens devem ser texto não vazio")
        if len(item) > 200 or _CONTROLE.search(item):
            raise PoliticaInvalida(f"{onde}: item longo demais ou com caracteres de controle")
        if jid and ("@" not in item or "*" in item or item != item.strip() or " " in item):
            raise PoliticaInvalida(f"{onde}: {item!r} não é um JID (curingas não são aceitos)")
        saida.append(item)
    return tuple(saida)


def _booleano(valor: Any, onde: str) -> bool:
    if not isinstance(valor, bool):
        raise PoliticaInvalida(f"{onde}: deve ser true ou false")
    return valor


def _dominios(valor: Any) -> tuple[str, ...]:
    """`gmail.dominios`: domínios exatos (minúsculos, sem '@' nem curinga); subdomínio não herda."""
    textos = _lista_de_textos(valor, "gmail.dominios", jid=False)
    saida: list[str] = []
    for item in textos:
        dominio = item.strip().lower()
        if not _DOMINIO.fullmatch(dominio):
            raise PoliticaInvalida(f"gmail.dominios: {item!r} não é um domínio exato (sem @ nem curingas)")
        if dominio not in saida:
            saida.append(dominio)
    return tuple(saida)


def _chaves_estritas(mapa: Any, permitidas: set[str], onde: str) -> dict[str, Any]:
    if not isinstance(mapa, dict):
        raise PoliticaInvalida(f"{onde}: deve ser um mapa")
    if any(not isinstance(k, str) for k in mapa):
        raise PoliticaInvalida(f"{onde}: chaves devem ser texto")
    extras = sorted(set(mapa) - permitidas)
    if extras:
        raise PoliticaInvalida(f"{onde}: chave(s) desconhecida(s): {', '.join(extras)}")
    return mapa


def carregar_politica(caminho: Path) -> Politica:
    caminho = Path(caminho)
    nome = caminho.name
    try:
        bruto = caminho.read_bytes()
        dados = yaml.load(bruto.decode("utf-8"), Loader=_Loader)  # noqa: S506 (SafeLoader estrito)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise PoliticaInvalida(f"{nome}: não foi possível ler/interpretar o YAML ({type(e).__name__})") from e
    try:
        topo = _chaves_estritas(dados, _CHAVES_TOPO, "raiz")
        agente = topo.get("agente")
        if not isinstance(agente, str) or not _AGENTE.fullmatch(agente):
            raise PoliticaInvalida("agente: obrigatório, minúsculas/dígitos/-/_ (até 64)")
        if agente != caminho.stem:
            raise PoliticaInvalida(f"agente {agente!r} difere do nome do arquivo")
        if "ferramentas" not in topo:
            raise PoliticaInvalida("ferramentas: obrigatório")
        ferramentas = _lista_de_textos(topo["ferramentas"], "ferramentas", jid=False)
        desconhecidas = sorted(set(ferramentas) - FERRAMENTAS_VALIDAS)
        if desconhecidas:
            raise PoliticaInvalida(f"ferramentas desconhecidas: {', '.join(desconhecidas)}")
        wa = _chaves_estritas(topo.get("whatsapp", {}), _CHAVES_WA, "whatsapp")
        escrita = _chaves_estritas(topo.get("escrita", {}), _CHAVES_ESCRITA, "escrita")
        escrita_wa = _booleano(escrita.get("whatsapp", False), "escrita.whatsapp")
        escrita_email = _booleano(escrita.get("email", False), "escrita.email")
        # ferramenta de escrita sem a chave correspondente = política inválida (não vira "negado em silêncio")
        if "wa_enviar" in ferramentas and not escrita_wa:
            raise PoliticaInvalida("wa_enviar exige escrita.whatsapp: true")
        if "mail_enviar" in ferramentas and not escrita_email:
            raise PoliticaInvalida("mail_enviar exige escrita.email: true")
        gmail = _chaves_estritas(topo.get("gmail", {}), _CHAVES_GMAIL, "gmail")
        dominios = _dominios(gmail.get("dominios", []))
        return Politica(
            agente=agente,
            ferramentas=ferramentas,
            conversas=_lista_de_textos(wa.get("conversas", []), "whatsapp.conversas", jid=True),
            grupos_com_privados=_lista_de_textos(
                wa.get("grupos_com_privados", []), "whatsapp.grupos_com_privados", jid=True
            ),
            grupos_com_privados_por_nome=_lista_de_textos(
                wa.get("grupos_com_privados_por_nome", []), "whatsapp.grupos_com_privados_por_nome", jid=False
            ),
            hash=hashlib.sha256(bruto).hexdigest(),
            escrita_whatsapp=escrita_wa,
            escrita_email=escrita_email,
            gmail_dominios=dominios,
        )
    except PoliticaInvalida as e:
        raise PoliticaInvalida(f"{nome}: {e}") from None


def carregar_politicas(diretorio: Path) -> dict[str, Politica]:
    """Carrega todas as `*.yaml` do diretório; qualquer uma inválida derruba a carga inteira."""
    diretorio = Path(diretorio)
    if not diretorio.is_dir():
        raise PoliticaInvalida(f"diretório de políticas inexistente: {diretorio.name}")
    saida: dict[str, Politica] = {}
    for arq in sorted(diretorio.glob("*.yaml")):
        politica = carregar_politica(arq)
        saida[politica.agente] = politica
    return saida
