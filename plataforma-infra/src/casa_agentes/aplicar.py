"""STUB do aplicador da peça 1: a Marina SUBSTITUI este arquivo pelo aplicador real na integração.

Contrato usado pelo gestor: `aplicar(repo, casa, estado, segredos) -> dict`, com `casa` = pasta do volume da
casa (onde ficam os perfis), `estado` = pasta de estado do gestor (recebe aplicado.json) e `segredos` =
pasta com a chave do LLM (`chave-llm`) e os tokens do broker (`tokens/<agente>`). O dict devolvido segue o
aplicado.json:
{commit, quando, agentes: [{nome, ok, erro_curto}]}.
"""

from pathlib import Path
from typing import Any


def aplicar(repo: Path, casa: Path, estado: Path, segredos: Path) -> dict[str, Any]:
    del repo, casa, estado, segredos
    raise NotImplementedError("aplicador da peça 1 ainda não integrado")
