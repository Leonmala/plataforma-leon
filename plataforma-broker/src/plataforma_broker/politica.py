"""Política por agente (`<dados>/politicas/<agente>.yaml`): schema estrito.

Qualquer erro levanta `PoliticaInvalida` (com um `codigo` estável, que nunca ecoa o conteúdo do YAML) e, na
partida, o serviço não sobe. O que não está na política é negado. A política VIGENTE fica numa
`PoliticasVigentes`: o endpoint admin a troca de uma vez e as ferramentas a consultam a cada requisição.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Hashable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

FERRAMENTAS_VAULT = frozenset({"vault_listar", "vault_ler", "vault_buscar", "vault_escrever"})
FERRAMENTAS_VALIDAS = frozenset(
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
    | FERRAMENTAS_VAULT
)
FERRAMENTAS_MAIL = frozenset({"mail_search", "mail_thread"})
_AGENTE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_CHAVES_TOPO = {"agente", "ferramentas", "whatsapp", "escrita", "gmail", "vault"}
_CHAVES_WA = {"conversas", "grupos_com_privados", "grupos_com_privados_por_nome"}
_CHAVES_ESCRITA = {"whatsapp", "email"}
_CHAVES_GMAIL = {"dominios"}
_CHAVES_VAULT = {"escrita", "limite_mb"}
LIMITE_MB_MAXIMO = 200
MAX_DOMINIOS = 20
# Domínio de e-mail: minúsculo, sem `@` nem curinga, sintaxe de hostname (rótulos de 1 a 63), com ponto.
_ROTULO = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_DOMINIO = re.compile(rf"(?=.{{4,253}}$)(?:{_ROTULO}\.)+{_ROTULO}")
_CONTROLE = re.compile(r"[\x00-\x1f\x7f]")


class PoliticaInvalida(Exception):
    """Política ausente, ilegível ou fora do schema.

    `codigo` é um identificador enumerado (sem texto do YAML) que o admin devolve no lugar da mensagem.
    """

    def __init__(self, mensagem: str, codigo: str = "politica_invalida") -> None:
        super().__init__(mensagem)
        self.codigo = codigo


@dataclass(frozen=True)
class Politica:
    agente: str
    ferramentas: Sequence[str]
    conversas: Sequence[str] = ()
    grupos_com_privados: Sequence[str] = ()
    grupos_com_privados_por_nome: Sequence[str] = ()
    gmail_dominios: Sequence[str] = ()  # domínios exatos (sem subdomínio) cujos e-mails o agente pode ler
    hash: str = field(default="", compare=False)  # SHA-256 do arquivo (auditoria da partida)
    # Escrita (envio com aprovação): destinos de WhatsApp = o que a política já deixa ler; e-mail só nos
    # domínios exatos de `gmail.dominios`.
    escrita_whatsapp: bool = False
    escrita_email: bool = False
    # Vault (anotações do agente em /dados/vault/<agente>/): `vault_limite_mb` 0 = sem vault.
    vault_escrita: bool = False
    vault_limite_mb: int = 0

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
        raise PoliticaInvalida(f"{onde}: deve ser uma lista", "lista_invalida")
    saida: list[str] = []
    for item in valor:
        if not isinstance(item, str) or not item.strip():
            raise PoliticaInvalida(f"{onde}: itens devem ser texto não vazio", "item_invalido")
        if len(item) > 200 or _CONTROLE.search(item):
            raise PoliticaInvalida(
                f"{onde}: item longo demais ou com caracteres de controle", "item_invalido"
            )
        if jid and ("@" not in item or "*" in item or item != item.strip() or " " in item):
            raise PoliticaInvalida(
                f"{onde}: {item!r} não é um JID (curingas não são aceitos)", "jid_invalido"
            )
        saida.append(item)
    return tuple(saida)


def _booleano(valor: Any, onde: str) -> bool:
    if not isinstance(valor, bool):
        raise PoliticaInvalida(f"{onde}: deve ser true ou false", "booleano_invalido")
    return valor


def _limite_mb(valor: Any, onde: str) -> int:
    if isinstance(valor, bool) or not isinstance(valor, int) or not 1 <= valor <= LIMITE_MB_MAXIMO:
        raise PoliticaInvalida(f"{onde}: inteiro de 1 a {LIMITE_MB_MAXIMO}", "vault_limite_invalido")
    return valor


def _dominios(valor: Any, onde: str) -> tuple[str, ...]:
    if not isinstance(valor, list) or not valor:
        raise PoliticaInvalida(f"{onde}: deve ser uma lista não vazia", "dominios_invalidos")
    if len(valor) > MAX_DOMINIOS:
        raise PoliticaInvalida(f"{onde}: no máximo {MAX_DOMINIOS} domínios", "dominios_invalidos")
    for item in valor:
        if not isinstance(item, str) or not _DOMINIO.fullmatch(item):
            raise PoliticaInvalida(
                f"{onde}: {item!r} não é um domínio (minúsculo, sem @ nem curinga, ex.: exemplo.com.br)",
                "dominios_invalidos",
            )
    if len(set(valor)) != len(valor):
        raise PoliticaInvalida(f"{onde}: domínios repetidos", "dominios_invalidos")
    return tuple(valor)


def _chaves_estritas(mapa: Any, permitidas: set[str], onde: str) -> dict[str, Any]:
    if not isinstance(mapa, dict):
        raise PoliticaInvalida(f"{onde}: deve ser um mapa", "estrutura_invalida")
    if any(not isinstance(k, str) for k in mapa):
        raise PoliticaInvalida(f"{onde}: chaves devem ser texto", "estrutura_invalida")
    extras = sorted(set(mapa) - permitidas)
    if extras:
        raise PoliticaInvalida(f"{onde}: chave(s) desconhecida(s): {', '.join(extras)}", "chave_desconhecida")
    return mapa


def carregar_politica(caminho: Path) -> Politica:
    caminho = Path(caminho)
    nome = caminho.name
    try:
        bruto = caminho.read_bytes()
        dados = yaml.load(bruto.decode("utf-8"), Loader=_Loader)  # noqa: S506 (SafeLoader estrito)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise PoliticaInvalida(
            f"{nome}: não foi possível ler/interpretar o YAML ({type(e).__name__})", "yaml_invalido"
        ) from e
    try:
        topo = _chaves_estritas(dados, _CHAVES_TOPO, "raiz")
        agente = topo.get("agente")
        if not isinstance(agente, str) or not _AGENTE.fullmatch(agente):
            raise PoliticaInvalida("agente: obrigatório, minúsculas/dígitos/-/_ (até 64)", "agente_invalido")
        if agente != caminho.stem:
            raise PoliticaInvalida(f"agente {agente!r} difere do nome do arquivo", "agente_diverge_do_nome")
        if "ferramentas" not in topo:
            raise PoliticaInvalida("ferramentas: obrigatório", "ferramentas_ausente")
        ferramentas = _lista_de_textos(topo["ferramentas"], "ferramentas", jid=False)
        desconhecidas = sorted(set(ferramentas) - FERRAMENTAS_VALIDAS)
        if desconhecidas:
            raise PoliticaInvalida(
                f"ferramentas desconhecidas: {', '.join(desconhecidas)}", "ferramenta_desconhecida"
            )
        wa = _chaves_estritas(topo.get("whatsapp", {}), _CHAVES_WA, "whatsapp")
        escrita = _chaves_estritas(topo.get("escrita", {}), _CHAVES_ESCRITA, "escrita")
        escrita_wa = _booleano(escrita.get("whatsapp", False), "escrita.whatsapp")
        escrita_email = _booleano(escrita.get("email", False), "escrita.email")
        # ferramenta de escrita sem a chave correspondente = política inválida (não vira "negado em silêncio")
        if "wa_enviar" in ferramentas and not escrita_wa:
            raise PoliticaInvalida("wa_enviar exige escrita.whatsapp: true", "escrita_exigida")
        if "mail_enviar" in ferramentas and not escrita_email:
            raise PoliticaInvalida("mail_enviar exige escrita.email: true", "escrita_exigida")
        gmail_dominios: tuple[str, ...] = ()
        if "gmail" in topo:
            gmail = _chaves_estritas(topo["gmail"], _CHAVES_GMAIL, "gmail")
            if "dominios" not in gmail:
                raise PoliticaInvalida(
                    "gmail.dominios: obrigatório quando há `gmail`", "gmail_dominios_ausente"
                )
            gmail_dominios = _dominios(gmail["dominios"], "gmail.dominios")
        if FERRAMENTAS_MAIL & set(ferramentas) and not gmail_dominios:
            raise PoliticaInvalida(
                "mail_search/mail_thread exigem `gmail.dominios` na política", "gmail_dominios_ausente"
            )
        vault_escrita, vault_limite_mb = _vault(topo, ferramentas)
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
            gmail_dominios=gmail_dominios,
            hash=hashlib.sha256(bruto).hexdigest(),
            escrita_whatsapp=escrita_wa,
            escrita_email=escrita_email,
            vault_escrita=vault_escrita,
            vault_limite_mb=vault_limite_mb,
        )
    except PoliticaInvalida as e:
        raise PoliticaInvalida(f"{nome}: {e}", e.codigo) from None


def _vault(topo: Mapping[str, Any], ferramentas: Sequence[str]) -> tuple[bool, int]:
    """(escrita, limite_mb) da chave `vault`; (False, 0) quando não há. `limite_mb` é obrigatório."""
    usa_vault = bool(FERRAMENTAS_VAULT & set(ferramentas))
    if "vault" not in topo:
        if usa_vault:
            raise PoliticaInvalida("vault_*: exigem a chave `vault` na política", "vault_ausente")
        return False, 0
    vault = _chaves_estritas(topo["vault"], _CHAVES_VAULT, "vault")
    if "limite_mb" not in vault:
        raise PoliticaInvalida("vault.limite_mb: obrigatório quando há `vault`", "vault_limite_invalido")
    escrita = _booleano(vault.get("escrita", False), "vault.escrita")
    limite = _limite_mb(vault["limite_mb"], "vault.limite_mb")
    if "vault_escrever" in ferramentas and not escrita:
        raise PoliticaInvalida("vault_escrever exige vault.escrita: true", "escrita_exigida")
    return escrita, limite


def carregar_politicas(diretorio: Path) -> dict[str, Politica]:
    """Carrega todas as `*.yaml` do diretório; qualquer uma inválida derruba a carga inteira."""
    diretorio = Path(diretorio)
    if not diretorio.is_dir():
        raise PoliticaInvalida(
            f"diretório de políticas inexistente: {diretorio.name}", "diretorio_inexistente"
        )
    saida: dict[str, Politica] = {}
    for arq in sorted(diretorio.glob("*.yaml")):
        politica = carregar_politica(arq)
        saida[politica.agente] = politica
    return saida


class PoliticasVigentes(Mapping[str, Politica]):
    """As políticas em vigor AGORA. `substituir` troca o conjunto inteiro de uma vez (sem reiniciar).

    As ferramentas e o middleware guardam esta mesma instância e leem a cada requisição; quem faz `.get()` uma
    vez por chamada enxerga um conjunto consistente (a troca é uma única atribuição).
    """

    def __init__(self, inicial: Mapping[str, Politica] | None = None) -> None:
        self._atual: dict[str, Politica] = dict(inicial or {})

    def __getitem__(self, agente: str) -> Politica:
        return self._atual[agente]

    def __iter__(self) -> Iterator[str]:
        return iter(self._atual)

    def __len__(self) -> int:
        return len(self._atual)

    def substituir(self, novas: Mapping[str, Politica]) -> None:
        self._atual = dict(novas)
