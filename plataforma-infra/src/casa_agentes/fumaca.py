"""Fumaça: roda `hermes -p <agente> chat -q <pergunta>` e guarda SÓ passou/falhou/duração.

Formato do `fumaca.yaml` (lista): {pergunta, espera_regex, deve_negar}. As perguntas devem pedir só contagens
ou nomes de ferramentas. A resposta (stdout/stderr) existe apenas em memória, o tempo de aplicar a regex, e é
descartada: não vai para arquivo, status nem log.

Semântica de `deve_negar`:
  - false: passa se o comando terminou (rc 0) e a regex CASA na resposta (ex.: nome de ferramenta esperada).
  - true:  passa se o comando terminou (rc 0) e a regex NÃO casa (ex.: o nome de uma ferramenta proibida).
Comando que falha ou estoura o tempo conta como falhou nos dois casos (não dá para concluir nada).
"""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from casa_agentes.tipos import NOME_AGENTE, ErroGestor, Executor, Relogio, momento_utc

MAX_TESTES = 20
MAX_PERGUNTA = 500
MAX_REGEX = 200
MAX_RESPOSTA = 64 * 1024  # só esta parte da resposta entra na regex
TEMPO_PADRAO = 120.0
CHAVES = frozenset({"pergunta", "espera_regex", "deve_negar"})


class FumacaInvalida(ErroGestor):
    def __init__(self) -> None:
        super().__init__("fumaca_invalida", transitorio=False)


@dataclass(frozen=True)
class Teste:
    __test__ = False  # o nome começa com "Teste": o pytest não deve tentar coletar a classe

    pergunta: str
    espera_regex: str
    deve_negar: bool


@dataclass(frozen=True)
class ResultadoFumaca:
    passou: int
    falhou: int
    duracao_s: float
    quando: str


def _teste(item: Any) -> Teste:
    if not isinstance(item, dict) or not set(item) <= CHAVES or not {"pergunta", "espera_regex"} <= set(item):
        raise FumacaInvalida
    pergunta, regex = item["pergunta"], item["espera_regex"]
    negar = item.get("deve_negar", False)
    if not isinstance(pergunta, str) or not pergunta.strip() or len(pergunta) > MAX_PERGUNTA:
        raise FumacaInvalida
    if pergunta.lstrip().startswith("-") or "\x00" in pergunta:  # não pode virar opção do hermes
        raise FumacaInvalida
    if not isinstance(regex, str) or not regex or len(regex) > MAX_REGEX or not isinstance(negar, bool):
        raise FumacaInvalida
    try:
        re.compile(regex)
    except re.error:
        raise FumacaInvalida from None
    return Teste(pergunta=pergunta, espera_regex=regex, deve_negar=negar)


def carregar_testes(arquivo: Path) -> list[Teste]:
    """Lê e valida o fumaca.yaml; qualquer desvio é `fumaca_invalida` (sem detalhe)."""
    try:
        dados = yaml.safe_load(arquivo.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        raise FumacaInvalida from None
    if not isinstance(dados, list) or not dados or len(dados) > MAX_TESTES:
        raise FumacaInvalida
    return [_teste(item) for item in dados]


def _passou(teste: Teste, rc: int, resposta: str) -> bool:
    if rc != 0:
        return False
    casou = re.search(teste.espera_regex, resposta[:MAX_RESPOSTA], re.IGNORECASE) is not None
    return casou != teste.deve_negar


def rodar_fumaca(
    agente: str,
    testes: list[Teste],
    executor: Executor,
    relogio: Relogio,
    timeout: float = TEMPO_PADRAO,
) -> ResultadoFumaca:
    """Roda todos os testes do agente. Só os contadores e a duração sobrevivem."""
    if not NOME_AGENTE.fullmatch(agente):
        raise FumacaInvalida
    inicio = relogio.monotonico()
    passou = falhou = 0
    for teste in testes:
        resultado = executor.executar(["hermes", "-p", agente, "chat", "-q", teste.pergunta], timeout)
        if _passou(teste, resultado.rc, resultado.saida):
            passou += 1
        else:
            falhou += 1
        del resultado  # a resposta não sai desta iteração
    return ResultadoFumaca(
        passou=passou,
        falhou=falhou,
        duracao_s=round(relogio.monotonico() - inicio, 1),
        quando=momento_utc(relogio.agora()),
    )
