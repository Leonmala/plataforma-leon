"""Saneamento de texto do verificador: prévia (exibição), resposta do Leon e partição em mensagens.

A prévia vem do broker com texto escrito por um agente (não confiável). Antes de ir ao grupo ela perde
caracteres de controle, invisíveis e marcas de direção (RTL/LTR), os caracteres de formatação do WhatsApp
são escapados e o risco e os destinos vão nas três primeiras linhas, longe de qualquer truque no corpo.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

LIMITE_PARTE = 3000
MAX_PARTES = 3
# o rodapé "\n\n(i/n) ref:xxxxxxxx" ocupa 20 caracteres no pior caso; o corpo de cada parte cabe no resto
_RESERVA_RODAPE = 24
LIMITE_CORPO = LIMITE_PARTE - _RESERVA_RODAPE
MAX_CABECALHO = 2000
MAX_RESPOSTA = 64

# invisíveis que não são da categoria Cf (preenchimentos Hangul, braille vazio, junta-grafemas, etc.)
_INVISIVEIS_EXTRA = frozenset(
    {0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x180E, 0x2800, 0x3164, 0xFEFF, 0xFFA0}
)
_CATEGORIAS_REMOVIDAS = frozenset({"Cf", "Cs", "Co", "Cn"})
_MAX_COMBINANTES = 2
_ESCAPAVEIS = "*_~`"
_RE_REF = re.compile(r"^[0-9a-f]{8}$")


@dataclass(frozen=True)
class Saneado:
    texto: str
    removidos: int


def _eh_invisivel(ch: str) -> bool:
    cp = ord(ch)
    if cp in _INVISIVEIS_EXTRA or 0xFE00 <= cp <= 0xFE0F or 0xE0100 <= cp <= 0xE01EF:
        return True
    return unicodedata.category(ch) in _CATEGORIAS_REMOVIDAS


def sanear_exibicao(texto: str, *, escapar: bool = True) -> Saneado:
    """Remove controle/invisíveis/RTL, normaliza espaços e linhas, limita combinantes e (opcional) escapa.

    `removidos` conta o que foi retirado de fato (controle, invisíveis e combinantes em excesso).
    """
    saida: list[str] = []
    removidos = 0
    combinantes = 0
    for ch in texto:
        cat = unicodedata.category(ch)
        if ch == "\n":
            saida.append("\n")
            combinantes = 0
        elif ch in ("\t", "\r") or cat in ("Zs",):
            saida.append(" ")
            combinantes = 0
        elif cat in ("Zl", "Zp"):
            saida.append("\n")
            combinantes = 0
        elif cat == "Cc" or _eh_invisivel(ch):
            removidos += 1
        elif cat in ("Mn", "Me"):
            combinantes += 1
            if combinantes <= _MAX_COMBINANTES:
                saida.append(ch)
            else:
                removidos += 1
        else:
            saida.append(ch)
            combinantes = 0
    limpo = re.sub(r"\n{3,}", "\n\n", "".join(saida))
    if escapar:
        limpo = escapar_formatacao(limpo)
    return Saneado(limpo, removidos)


def escapar_formatacao(texto: str) -> str:
    """Escapa `* _ ~` e crase (formatação do WhatsApp) com barra invertida."""
    return "".join("\\" + ch if ch in _ESCAPAVEIS else ch for ch in texto)


def normalizar_resposta(texto: object) -> str:
    """Texto de resposta pronto para comparar: NFKC, sem invisíveis/controle, minúsculo, sem bordas."""
    if not isinstance(texto, str) or len(texto) > 4 * MAX_RESPOSTA:
        return ""
    base = unicodedata.normalize("NFKC", texto)
    limpo = "".join(ch for ch in base if not (unicodedata.category(ch) == "Cc" or _eh_invisivel(ch)))
    return limpo.lower().strip()


def dividir(corpo: str, limite: int = LIMITE_CORPO) -> list[str]:
    """Parte o corpo em pedaços de até `limite` caracteres, preferindo cortar em quebra de linha ou espaço."""
    pedacos: list[str] = []
    resto = corpo
    while len(resto) > limite:
        corte = resto.rfind("\n", 0, limite + 1)
        if corte < limite // 2:
            corte = resto.rfind(" ", 0, limite + 1)
        if corte < limite // 2:
            corte = limite
            # não separa a barra de escape do caractere escapado
            if resto[corte - 1] == "\\" and resto[corte] in _ESCAPAVEIS:
                corte -= 1
            pedacos.append(resto[:corte])
            resto = resto[corte:]
            continue
        pedacos.append(resto[:corte])
        resto = resto[corte + 1 :]
    pedacos.append(resto)
    return pedacos


def _lista(valor: Any) -> list[str]:
    if isinstance(valor, str):
        return [valor]
    if isinstance(valor, list | tuple):
        return [str(x) for x in valor]
    return []


def cabecalho_e_corpo(previa: Mapping[str, Any], *, escapar: bool = True) -> tuple[str, str, int] | None:
    """(cabeçalho, texto escapado, invisíveis removidos) ou None se a prévia não tiver o formato esperado."""
    texto = previa.get("texto")
    acao = previa.get("acao")
    if not isinstance(texto, str) or not isinstance(acao, str):
        return None
    destinos = _lista(previa.get("destinos"))
    risco = _lista(previa.get("risco"))
    if not destinos:
        return None
    removidos = 0

    def s(valor: str) -> str:
        nonlocal removidos
        r = sanear_exibicao(valor, escapar=escapar)
        removidos += r.removidos
        return r.texto.replace("\n", " ")

    linha_risco = "RISCO: " + (", ".join(s(r) for r in risco) if risco else "nenhum")
    linha_destino = "PARA: " + ", ".join(s(d) for d in destinos)
    linha_acao = "AÇÃO: " + s(acao)
    corpo = sanear_exibicao(texto, escapar=escapar)
    cabecalho = "\n".join((linha_risco, linha_destino, linha_acao))
    total = removidos + corpo.removidos
    if total:
        cabecalho += f"\nAVISO: {total} caractere(s) invisível(is) removido(s) da prévia"
    return cabecalho, corpo.texto, total


def montar_partes(previa: Mapping[str, Any], hash8: str) -> list[str] | None:
    """Mensagens da prévia (≤3000 caracteres, máx. 3), cada uma terminando em "(i/n) ref:<hash8>".

    None se a prévia for grande demais (>3 partes ou cabeçalho enorme) ou estiver malformada.
    """
    if not _RE_REF.fullmatch(hash8):
        return None
    montagem = cabecalho_e_corpo(previa)
    if montagem is None:
        return None
    cabecalho, texto, _ = montagem
    if len(cabecalho) > MAX_CABECALHO:
        return None
    instrucao = "Responda CITANDO esta mensagem: ok (aprovar) ou não (cancelar)."
    pedacos = dividir(f"{cabecalho}\n\nTEXTO:\n{texto}\n\n{instrucao}")
    if len(pedacos) > MAX_PARTES:
        return None
    n = len(pedacos)
    return [f"{p}\n\n({i}/{n}) ref:{hash8}" for i, p in enumerate(pedacos, start=1)]


def resumo_curto(texto: object, limite: int = 300) -> str:
    """Resumo vindo do broker, saneado e cortado, para o aviso de resultado."""
    if not isinstance(texto, str):
        return "sem detalhes"
    limpo = sanear_exibicao(texto).texto.replace("\n", " ").strip()
    return (limpo[:limite] + "…") if len(limpo) > limite else (limpo or "sem detalhes")


def texto_terminal(previa: Mapping[str, Any]) -> str | None:
    """Prévia para o terminal do host (emergência): mesmo saneamento, sem escapes de formatação."""
    montagem = cabecalho_e_corpo(previa, escapar=False)
    if montagem is None:
        return None
    cabecalho, texto, _ = montagem
    return f"{cabecalho}\n\nTEXTO:\n{texto}"
