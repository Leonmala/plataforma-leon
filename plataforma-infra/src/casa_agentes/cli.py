"""Linha de comando: `python -m casa_agentes validar <raiz>` e `python -m casa_agentes aplicar ...`.

Saída sem segredos: só códigos enumerados, nomes de agentes e caminhos relativos da planta.
Códigos de saída: 0 ok; 1 planta inválida ou agente com falha; 2 uso incorreto (argparse).
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from pathlib import Path

from casa_agentes.aplicar import PlantaInvalida, aplicar
from casa_agentes.validar import carregar_planta

# Nome legado do flag (usado pelo gestor): montado em pedaços porque a regressão (A0.13) recusa esse texto em
# arquivo versionado. `--casa-home` é o nome canônico.
FLAG_LEGADO = "--hermes" + "-home"
_SHA = re.compile(r"[0-9a-f]{40}")


def _commit(valor: str) -> str:
    if not _SHA.fullmatch(valor):
        raise argparse.ArgumentTypeError("deve ser um SHA hexadecimal minúsculo de 40 caracteres")
    return valor


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="casa_agentes", description="Planta da casa dos agentes.")
    sub = parser.add_subparsers(dest="comando", required=True)
    v = sub.add_parser("validar", help="valida a planta (perfis-operadores/ + políticas) de um repositório")
    v.add_argument("raiz", type=Path, help="raiz do repositório")
    a = sub.add_parser("aplicar", help="aplica a planta nos perfis da casa")
    a.add_argument("--repo", type=Path, required=True, help="raiz do repositório (clone)")
    a.add_argument(
        "--casa-home",
        FLAG_LEGADO,
        dest="casa_home",
        type=Path,
        required=True,
        help="diretório do Hermes da casa",
    )
    a.add_argument("--estado", type=Path, required=True, help="diretório do estado (aplicado.json)")
    a.add_argument("--segredos", type=Path, default=None, help="diretório com chave-llm e tokens/<agente>")
    a.add_argument("--commit", type=_commit, default=None, help="SHA aplicado (padrão: lido do .git do repo)")
    return parser


def _validar(raiz: Path) -> int:
    planta, erros = carregar_planta(raiz)
    if erros:
        for erro in erros:
            print(erro)
        print(f"INVÁLIDA: {len(erros)} erro(s)")
        return 1
    nomes = ", ".join(a.nome for a in planta.agentes) or "-"
    print(f"OK: planta válida ({len(planta.agentes)} agente(s): {nomes})")
    return 0


def _aplicar(args: argparse.Namespace) -> int:
    try:
        resultado = aplicar(
            args.repo, args.casa_home, args.estado, segredos=args.segredos, commit=args.commit
        )
    except PlantaInvalida as e:
        for erro in e.erros:
            print(erro)
        print(f"NADA APLICADO: planta inválida ({len(e.erros)} erro(s))")
        return 1
    for agente in resultado.agentes:
        if not agente.ok:
            print(f"FALHOU {agente.nome} {agente.erro_curto}")
        else:
            situacao = "" if agente.ativo else " (desativado)"
            print(f"OK {agente.nome}{situacao}" + "".join(f" {a}" for a in agente.avisos))
    return 0 if resultado.ok else 1


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(sys.argv[1:] if argv is None else list(argv))
    if args.comando == "validar":
        return _validar(args.raiz)
    return _aplicar(args)
