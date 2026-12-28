"""Chamadas autenticadas à API do Google (baixo nível, reutilizável): transporte + token com refresh.

Quem precisar falar com o Google em nome do Leon (leitura do Gmail hoje, executor de envio depois) usa
`ApiGoogle`:
- `requisitar`: qualquer método, com `Authorization: Bearer` do `ContaGoogle`; 401 -> renova o token UMA vez
  e repete; rede fora -> `GoogleIndisponivel`; 401 persistente -> `GoogleNaoAutorizado`. Devolve a resposta
  (status + JSON) para quem chamou decidir sobre os demais status;
- `get_json` / `post_json`: atalhos que já mapeiam o status (2xx = dados; o resto vira erro genérico).
O token nunca sai daqui: nem em mensagem de erro nem em log. O transporte só fala com hosts do Google, via
proxy.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlencode

from plataforma_broker.google_auth import ContaGoogle, GoogleIndisponivel, GoogleNaoAutorizado
from plataforma_broker.google_http import RespostaHttp, Transporte, TransporteFalhou


class ApiGoogle:
    def __init__(self, conta: ContaGoogle, transporte: Transporte) -> None:
        self._conta = conta
        self._transporte = transporte

    def requisitar(
        self,
        metodo: str,
        url: str,
        *,
        params: Sequence[tuple[str, str]] | None = None,
        json: Mapping[str, Any] | None = None,
    ) -> RespostaHttp:
        """Requisição autenticada. `params` vira query string; `json` vira o corpo (POST/PUT)."""
        alvo = f"{url}?{urlencode(list(params))}" if params else url
        for tentativa in (0, 1):
            token = self._conta.access_token(renovar=tentativa == 1)
            try:
                r = self._transporte.requisitar(
                    metodo, alvo, cabecalhos={"Authorization": f"Bearer {token}"}, json=json
                )
            except TransporteFalhou:
                raise GoogleIndisponivel("Google inacessível") from None
            if r.status != 401:
                return r
            # 401: o access pode ter sido invalidado; renova uma vez e repete (nada foi processado no Google)
        raise GoogleNaoAutorizado("o Google recusou o acesso: autorize de novo")

    def get_json(self, url: str, params: Sequence[tuple[str, str]] | None = None) -> dict[str, Any] | None:
        """200 -> dados; 404 -> None; qualquer outro status -> GoogleIndisponivel (sem repassar o corpo)."""
        r = self.requisitar("GET", url, params=params)
        if r.status == 404:
            return None
        if r.status != 200:
            raise GoogleIndisponivel("o Google respondeu com erro")
        return r.dados

    def post_json(self, url: str, corpo: Mapping[str, Any]) -> dict[str, Any]:
        """POST com corpo JSON: 2xx -> dados; o resto -> GoogleIndisponivel (sem repassar o corpo)."""
        r = self.requisitar("POST", url, json=corpo)
        if not 200 <= r.status < 300:
            raise GoogleIndisponivel("o Google respondeu com erro")
        return r.dados
