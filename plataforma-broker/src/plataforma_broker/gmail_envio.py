"""Cliente de ENVIO do Gmail para o executor de e-mail: o Protocol `ClienteGmail.post` sobre o `ApiGoogle`.

O `ApiGoogle` cuida do token (refresh, 401) e do transporte (só hosts do Google, via proxy). Aqui só se
restringe o que o executor pode chamar: um único caminho, `users/me/messages/send`. Qualquer outro caminho
(rascunho, lixeira, `..`) é recusado antes de sair da máquina. Erros do Google chegam sem o corpo da resposta.
"""

from __future__ import annotations

from typing import Any

from plataforma_broker.executores import CAMINHO_ENVIO_GMAIL
from plataforma_broker.google_api import ApiGoogle

BASE_V1 = "https://gmail.googleapis.com/gmail/v1/"


class PostGmail:
    def __init__(self, api: ApiGoogle) -> None:
        self._api = api

    def post(self, path: str, json: dict[str, Any]) -> dict[str, Any]:
        if path != CAMINHO_ENVIO_GMAIL:
            raise ValueError("caminho do Gmail fora da lista de envio")
        return self._api.post_json(BASE_V1 + path, json)
