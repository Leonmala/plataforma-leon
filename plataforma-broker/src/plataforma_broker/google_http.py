"""Transporte HTTP para o Google: só stdlib (urllib), SEMPRE pelo proxy do ambiente, só hosts do Google.

O broker não tem internet direta: o `egress-proxy` (squid) libera `.googleapis.com` e `accounts.google.com`.
Aqui o opener é montado com `ProxyHandler` a partir de `HTTPS_PROXY`/`https_proxy` (sem config implícita).
Corpo de erro do Google nunca sobe para quem chamou: só o status e o JSON (para decidir, não para repassar).
"""

from __future__ import annotations

import json as _json
import os
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlencode, urlsplit

TIMEOUT = 20.0
MAX_RESPOSTA = 16 * 1024 * 1024
_HOST_LOGIN = "accounts.google.com"
_SUFIXO_API = ".googleapis.com"


class TransporteFalhou(Exception):
    """Rede, TLS, tempo esgotado, URL fora da lista ou resposta grande demais (sem detalhe, de propósito)."""


@dataclass(frozen=True)
class RespostaHttp:
    status: int
    dados: dict[str, Any]  # JSON da resposta; {} se o corpo não for um objeto JSON


class Transporte(Protocol):
    def requisitar(
        self,
        metodo: str,
        url: str,
        *,
        cabecalhos: Mapping[str, str] | None = None,
        formulario: Mapping[str, str] | None = None,
        json: Mapping[str, Any] | None = None,
    ) -> RespostaHttp: ...


def proxies_do_ambiente(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """`{"https": url}` a partir de HTTPS_PROXY/https_proxy; vazio se não houver (conexão direta)."""
    origem = os.environ if env is None else env
    for nome in ("HTTPS_PROXY", "https_proxy"):
        valor = origem.get(nome, "").strip()
        if valor:
            return {"https": valor}
    return {}


class _SemRedirecionamento(urllib.request.HTTPRedirectHandler):
    """Não segue 3xx: o cabeçalho Authorization nunca iria para outro host. O 3xx vira resposta com status."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def criar_opener(env: Mapping[str, str] | None = None) -> urllib.request.OpenerDirector:
    """Opener com `ProxyHandler` explícito (HTTPS via CONNECT no proxy do ambiente), sem redirecionamentos."""
    return urllib.request.build_opener(
        urllib.request.ProxyHandler(proxies_do_ambiente(env)), _SemRedirecionamento()
    )


def _host_permitido(url: str) -> bool:
    try:
        partes = urlsplit(url)
        if partes.scheme != "https" or partes.username or partes.password or partes.port not in (None, 443):
            return False
    except ValueError:
        return False
    host = (partes.hostname or "").lower()
    return host == _HOST_LOGIN or (host.endswith(_SUFIXO_API) and len(host) > len(_SUFIXO_API))


def _json_ou_vazio(bruto: bytes) -> dict[str, Any]:
    try:
        dados = _json.loads(bruto.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {}
    return dados if isinstance(dados, dict) else {}


class TransporteUrllib:
    def __init__(self, opener: Any = None, timeout: float = TIMEOUT) -> None:
        self.opener = opener if opener is not None else criar_opener()
        self._timeout = timeout

    def requisitar(
        self,
        metodo: str,
        url: str,
        *,
        cabecalhos: Mapping[str, str] | None = None,
        formulario: Mapping[str, str] | None = None,
        json: Mapping[str, Any] | None = None,
    ) -> RespostaHttp:
        if not _host_permitido(url):
            raise TransporteFalhou("destino fora da lista do Google")
        if formulario is not None and json is not None:
            raise TransporteFalhou("use formulário OU json, não os dois")
        corpo: bytes | None = None
        tipo = ""
        if formulario is not None:
            corpo, tipo = urlencode(formulario).encode("ascii"), "application/x-www-form-urlencoded"
        elif json is not None:
            corpo, tipo = _json.dumps(json, ensure_ascii=True).encode("ascii"), "application/json"
        req = urllib.request.Request(url, data=corpo, method=metodo)  # noqa: S310 (https + host conferidos acima)
        for nome, valor in (cabecalhos or {}).items():
            req.add_header(nome, valor)
        if corpo is not None:
            req.add_header("Content-Type", tipo)
        try:
            with self.opener.open(req, timeout=self._timeout) as resp:
                return self._ler(int(resp.status), resp)
        except urllib.error.HTTPError as e:
            try:
                return self._ler(int(e.code), e)
            finally:
                e.close()
        except (urllib.error.URLError, OSError, ValueError):  # inclui TimeoutError e falhas de TLS
            raise TransporteFalhou("falha de rede ao falar com o Google") from None

    @staticmethod
    def _ler(status: int, fonte: Any) -> RespostaHttp:
        bruto: bytes = fonte.read(MAX_RESPOSTA + 1)
        if len(bruto) > MAX_RESPOSTA:
            raise TransporteFalhou("resposta do Google grande demais")
        return RespostaHttp(status, _json_ou_vazio(bruto))
