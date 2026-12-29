"""Contratos injetáveis do gestor (Protocol), exceções e códigos de erro enumerados.

Nada aqui conhece Docker, git ou HTTP de verdade: o gestor só fala com estas interfaces e os testes usam
fakes.
Regra do status: erro é SEMPRE um código desta lista, nunca texto livre (texto pode carregar conteúdo).
"""

import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

NOME_AGENTE = re.compile(r"^[a-z][a-z0-9-]{2,30}$")
SHA_GIT = re.compile(r"^[0-9a-f]{40}$|^[0-9a-f]{64}$")
TOKEN = re.compile(r"^[A-Za-z0-9_-]{32,200}$")
MOMENTO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

# Avisos de canal por agente (não são falhas): sem token do bot / sem o ID do Leon o agente fica só na fumaça.
AVISOS_DE_CANAL = frozenset({"telegram_sem_token", "telegram_sem_dono"})

# Códigos que podem aparecer no status. Os do validador/aplicador (peça 1) entram aqui; qualquer código
# fora da lista vira o `padrao` de quem sanitiza (ver codigo_seguro).
CODIGOS = frozenset(
    {
        # validador (peça 1: casa_agentes/validar.py)
        "arquivo_nao_permitido",
        "arquivo_grande",
        "codificacao",
        "estrutura",
        "yaml_invalido",
        "esquema",
        "chave_desconhecida",
        "nome_invalido",
        "nome_divergente",
        "plataforma_desconhecida",
        "toolset_proibido",
        "toolset_incoerente",
        "soul_grande",
        "soul_vazia",
        "soul_reservada",
        "skill_grande",
        "politica_faltando",
        "politica_invalida",
        "politica_orfa",
        "vault_sem_politica",
        "segredo",
        "erro_validacao",
        "validador_indisponivel",
        # aplicador (peça 1: casa_agentes/aplicar.py)
        "config_ilegivel",
        "perfil_com_link",
        "segredo_invalido",
        "erro_escrita",
        "aplicar_falhou",
        # gestor
        "git_falhou",
        "repo_invalido",
        "politica_recusada",
        "broker_indisponivel",
        "admin_negado",
        "token_invalido",
        "fumaca_invalida",
        "erro_interno",
        # avisos de canal (aplicado.json): não são falhas, o agente fica só na fumaça
        *AVISOS_DE_CANAL,
    }
)


def codigo_seguro(valor: object, padrao: str = "erro_interno") -> str:
    """Devolve o código enumerado que `valor` nomeia; qualquer outra coisa vira `padrao`.

    Aceita "codigo" ou "codigo:detalhe" (o detalhe é descartado: pode ser texto de arquivo do repo).
    """
    if isinstance(valor, str):
        base = valor.split(":", 1)[0].strip()
        if base in CODIGOS:
            return base
    return padrao


class ErroGestor(Exception):
    """Falha do gestor com um código enumerado; a mensagem NUNCA carrega conteúdo."""

    def __init__(self, codigo: str, transitorio: bool = False) -> None:
        super().__init__(codigo)
        self.codigo = codigo
        self.transitorio = transitorio  # True = tentar de novo no próximo ciclo


class ErroGit(ErroGestor):
    def __init__(self) -> None:
        super().__init__("git_falhou", transitorio=True)


class BrokerIndisponivel(ErroGestor):
    def __init__(self) -> None:
        super().__init__("broker_indisponivel", transitorio=True)


class BrokerNegado(ErroGestor):
    def __init__(self) -> None:
        super().__init__("admin_negado", transitorio=True)


class BrokerRecusou(ErroGestor):
    """O broker validou com o código dele e recusou TUDO (mantém as políticas atuais)."""

    def __init__(self) -> None:
        super().__init__("politica_recusada", transitorio=False)


@dataclass(frozen=True)
class Resultado:
    """Saída de um subprocesso, só em memória. `rc` 124 = estourou o tempo; 127 = comando ausente."""

    rc: int
    saida: str = field(default="", repr=False)  # nunca aparece em repr/log


@dataclass(frozen=True)
class RespostaBroker:
    aplicadas: list[str]
    tokens_novos: dict[str, str] = field(default_factory=dict, repr=False)  # token nunca aparece em repr/log


class Validador(Protocol):
    """Validador EMBUTIDO na imagem (nunca o do clone). Devolve códigos; lista vazia = válido."""

    def validar(self, raiz: Path, /) -> list[str]: ...


class Aplicador(Protocol):
    """Aplicador da peça 1: (repo, pasta da casa, pasta de estado, pasta de segredos) -> resumo."""

    def aplicar(self, repo: Path, casa: Path, estado: Path, segredos: Path, /) -> dict[str, Any]: ...


class Broker(Protocol):
    """Cliente do `POST /admin/aplicar` do broker (rede net-casa, Bearer admin)."""

    def aplicar(self, politicas: Mapping[str, str], /) -> RespostaBroker: ...


class Git(Protocol):
    def buscar(self) -> str:
        """`git fetch` do main público; devolve o commit remoto (ErroGit se falhar)."""
        ...

    def trazer(self, commit: str, /) -> None:
        """Deixa o clone exatamente nesse commit (ErroGit se falhar)."""
        ...


class Executor(Protocol):
    """Roda um comando com tempo máximo. Saída só em memória; o chamador a descarta."""

    def executar(self, cmd: Sequence[str], timeout: float, /) -> Resultado: ...


class Relogio(Protocol):
    def agora(self) -> float:
        """Segundos desde a época (UTC)."""
        ...

    def monotonico(self) -> float: ...

    def dormir(self, segundos: float, /) -> None: ...


class SondaGateway(Protocol):
    def rodando(self) -> bool: ...


def momento_utc(epoca: float) -> str:
    """ISO 8601 em UTC com segundos (formato fixo do status)."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoca))
