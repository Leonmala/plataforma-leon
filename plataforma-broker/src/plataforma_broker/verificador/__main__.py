"""Ponto de entrada: `python -m plataforma_broker.verificador serve|retomar|aprovar <pending_id>`."""

from __future__ import annotations

from plataforma_broker.verificador.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
