"""`python -m casa_agentes <comando>`: validar | aplicar | gestor | gateway | saude <gateway|gestor> | status."""

import os
import sys

USO = "uso: python -m casa_agentes {validar|aplicar|gestor|gateway|status|saude <gateway|gestor>}"


def main(argv: list[str]) -> int:
    if not argv:
        print(USO, file=sys.stderr)
        return 2
    comando, resto = argv[0], argv[1:]
    if comando in ("validar", "aplicar"):
        from casa_agentes.cli import main as cli_main

        return cli_main(argv)
    if comando == "gestor":
        from casa_agentes.servico import principal

        return principal(resto)
    if comando == "gateway" and not resto:
        from casa_agentes.ambiente import lancar_gateway

        return lancar_gateway()
    if comando == "saude" and len(resto) == 1:
        from casa_agentes.saude import saudavel

        return 0 if saudavel(resto[0], os.environ) else 1
    if comando == "status" and not resto:
        from casa_agentes.saude import obter_status

        corpo = obter_status(os.environ)
        if corpo is None:
            return 1
        print(corpo)
        return 0
    print(USO, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
