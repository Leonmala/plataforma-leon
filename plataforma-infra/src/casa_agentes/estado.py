"""Estado persistido do gestor (JSON no volume do gestor) e gravação atômica de arquivos.

O estado só guarda commits, momentos, contadores, booleanos e códigos enumerados: nunca resposta de agente,
texto de erro, token ou conteúdo do repo.
"""

import json
import os
from pathlib import Path
from typing import Any

ARQUIVO_ESTADO = "gestor.json"


def estado_inicial() -> dict[str, Any]:
    return {
        "commit_aplicado": None,
        "aplicado_em": None,
        "commit_remoto": None,
        "erro_validacao_curto": None,
        "agentes": [],
        "gateway": {"rodando": False, "reinicios": 0},
    }


def escrever_atomico(caminho: Path, texto: str, modo: int = 0o600) -> None:
    """Grava `texto` em `caminho` por arquivo temporário + rename, com o modo dado desde a criação."""
    caminho.parent.mkdir(parents=True, exist_ok=True)
    tmp = caminho.with_name(caminho.name + ".novo")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, modo)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as arq:
            arq.write(texto)
            arq.flush()
            os.fsync(arq.fileno())
        os.replace(tmp, caminho)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


class RepositorioEstado:
    def __init__(self, pasta: Path) -> None:
        self.arquivo = pasta / ARQUIVO_ESTADO

    def carregar(self) -> dict[str, Any]:
        estado = estado_inicial()
        try:
            lido = json.loads(self.arquivo.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return estado
        if isinstance(lido, dict):
            estado.update({k: v for k, v in lido.items() if k in estado})
        return estado

    def salvar(self, estado: dict[str, Any]) -> None:
        escrever_atomico(self.arquivo, json.dumps(estado, sort_keys=True, ensure_ascii=True))
