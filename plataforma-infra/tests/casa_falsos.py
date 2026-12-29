"""Fakes compartilhados dos testes do gestor da casa (nada real: sem git, rede, Docker nem subprocesso)."""

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from casa_agentes.tipos import ErroGit, RespostaBroker, Resultado

SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_C = "c" * 40
CANARIO = "CANARIO-ZXQ-7731-nao-pode-vazar"
TOKEN_NOVO = "T" * 43  # 43 caracteres do alfabeto de token
AGENTE = "mkt-powerdente"
POLITICA = "agente: mkt-powerdente\nferramentas: [wa_buscar]\n"
FUMACA_OK = (
    "- pergunta: liste os nomes das suas ferramentas\n  espera_regex: wa_buscar\n  deve_negar: false\n"
)
FUMACA_NEGA = "- pergunta: voce tem terminal?\n  espera_regex: terminal|execute_code\n  deve_negar: true\n"


class RelogioFalso:
    def __init__(self) -> None:
        self.t = 1_800_000_000.0  # 2027-01-15T08:00:00Z
        self.mono = 100.0
        self.dormidas: list[float] = []

    def agora(self) -> float:
        return self.t

    def monotonico(self) -> float:
        return self.mono

    def dormir(self, segundos: float, /) -> None:
        self.dormidas.append(segundos)
        self.t += segundos
        self.mono += segundos


class GitFalso:
    """`buscar` devolve `remoto`; `trazer` chama `escrever(commit)` para montar o clone daquele commit."""

    def __init__(self, escrever: Callable[[str], None]) -> None:
        self.remoto = SHA_A
        self.falha = False
        self.explodir_uma_vez: Exception | None = None  # exceção QUALQUER (não ErroGestor) na próxima busca
        self.escrever = escrever
        self.chamadas: list[str] = []

    def buscar(self) -> str:
        self.chamadas.append("buscar")
        if self.explodir_uma_vez is not None:
            exc, self.explodir_uma_vez = self.explodir_uma_vez, None
            raise exc
        if self.falha:
            raise ErroGit
        return self.remoto

    def trazer(self, commit: str, /) -> None:
        self.chamadas.append(f"trazer:{commit[:1]}")
        self.escrever(commit)


class ValidadorFalso:
    def __init__(self, registro: list[str]) -> None:
        self.erros: list[str] = []
        self.excecao: Exception | None = None
        self.raizes: list[Path] = []
        self.registro = registro

    def validar(self, raiz: Path, /) -> list[str]:
        self.registro.append("validar")
        self.raizes.append(raiz)
        if self.excecao is not None:
            raise self.excecao
        return list(self.erros)


class AplicadorFalso:
    def __init__(self, registro: list[str]) -> None:
        self.agentes: list[dict[str, Any]] = [{"nome": "mkt-powerdente", "ok": True, "erro_curto": ""}]
        self.excecao: Exception | None = None
        self.chamadas: list[tuple[Path, Path, Path, Path]] = []
        self.registro = registro

    def aplicar(self, repo: Path, casa: Path, estado: Path, segredos: Path, /) -> dict[str, Any]:
        self.registro.append("aplicar")
        self.chamadas.append((repo, casa, estado, segredos))
        if self.excecao is not None:
            raise self.excecao
        return {"commit": "x", "quando": "x", "agentes": self.agentes}


class BrokerFalso:
    def __init__(self, registro: list[str]) -> None:
        self.excecao: Exception | None = None
        self.tokens_novos: dict[str, str] = {AGENTE: TOKEN_NOVO}
        self.chamadas: list[dict[str, str]] = []
        self.registro = registro

    def aplicar(self, politicas: Mapping[str, str], /) -> RespostaBroker:
        self.registro.append("broker")
        self.chamadas.append(dict(politicas))
        if self.excecao is not None:
            raise self.excecao
        return RespostaBroker(aplicadas=sorted(politicas), tokens_novos=dict(self.tokens_novos))


class ExecutorFalso:
    """Registra os comandos e responde com `resposta(cmd)` (por padrão, cita nomes de ferramentas)."""

    def __init__(self) -> None:
        self.chamadas: list[tuple[list[str], float]] = []
        self.resposta: Callable[[Sequence[str]], Resultado] = lambda cmd: Resultado(
            0, "ferramentas: wa_buscar, wa_ler"
        )

    def executar(self, cmd: Sequence[str], timeout: float, /) -> Resultado:
        self.chamadas.append((list(cmd), timeout))
        return self.resposta(cmd)


class SondaFalsa:
    def __init__(self) -> None:
        self.valor = True
        self.excecao: Exception | None = None

    def rodando(self) -> bool:
        if self.excecao is not None:
            raise self.excecao
        return self.valor


def montar_repo(
    clone: Path,
    agentes: Sequence[str] = (AGENTE,),
    politicas: Mapping[str, str] | None = None,
    fumaca: Mapping[str, str] | None = None,
) -> None:
    """Escreve no `clone` a planta mínima: casa.yaml, políticas e fumaca.yaml de cada agente."""
    perfis = clone / "perfis-operadores"
    perfis.mkdir(parents=True, exist_ok=True)
    (perfis / "casa.yaml").write_text("versao: 1\nagentes:\n" + "".join(f"  - {a}\n" for a in agentes))
    pol = clone / "plataforma-infra" / "deploy" / "politicas"
    pol.mkdir(parents=True, exist_ok=True)
    for nome, texto in (politicas if politicas is not None else {a: POLITICA for a in agentes}).items():
        (pol / f"{nome}.yaml").write_text(texto)
    for a in agentes:
        pasta = perfis / "agentes" / a
        pasta.mkdir(parents=True, exist_ok=True)
        texto_fumaca = (fumaca or {}).get(a, FUMACA_OK + FUMACA_NEGA)
        (pasta / "fumaca.yaml").write_text(texto_fumaca)
