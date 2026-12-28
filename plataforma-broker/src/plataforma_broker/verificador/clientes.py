"""Clientes HTTP do verificador: broker (/interno/*) e mensageiro (/postar).

O núcleo só conhece os Protocols (`BrokerCliente`, `MensageiroCliente`); os testes injetam fakes. As
implementações usam só a biblioteca padrão, não seguem redirecionamento (o Bearer não pode vazar para outro
destino) e nunca registram corpo de resposta nem de requisição.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol

TIMEOUT_PADRAO = 15.0
MAX_RESPOSTA = 1024 * 1024


class ErroCliente(Exception):
    """Falha ao falar com o outro serviço (rede, 4xx/5xx, resposta fora do formato)."""


class Conflito(ErroCliente):
    """HTTP 409: transição proibida ou hash diferente (o outro lado não fez nada)."""


@dataclass(frozen=True)
class Proxima:
    pending_id: str
    snapshot_hash: str
    previa: dict[str, Any]


@dataclass(frozen=True)
class Resultado:
    estado: str
    resumo: str


class BrokerCliente(Protocol):
    def proxima(self) -> Proxima | None: ...

    def apresentada(self, pending_id: str, snapshot_hash: str) -> None: ...

    def aprovar(self, pending_id: str, snapshot_hash: str) -> Resultado: ...

    def cancelar(self, pending_id: str, motivo: str) -> None: ...


class MensageiroCliente(Protocol):
    def postar(self, partes: list[str]) -> list[str]:
        """Posta as partes no grupo de aprovações e devolve os msg_id (um por parte, na ordem)."""
        ...


class _SemRedirecionamento(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_ABRIDOR = urllib.request.build_opener(_SemRedirecionamento)


def _requisitar(
    metodo: str, url: str, token: str, corpo: dict[str, Any] | None, timeout: float
) -> tuple[int, Any]:
    """(status, json) — status 204 devolve None. Qualquer outra falha vira ErroCliente/Conflito."""
    if not url.startswith(("http://", "https://")):
        raise ErroCliente("url_invalida")
    dados = json.dumps(corpo, ensure_ascii=False).encode("utf-8") if corpo is not None else None
    req = urllib.request.Request(  # noqa: S310 (esquema validado acima)
        url,
        data=dados,
        method=metodo,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with _ABRIDOR.open(req, timeout=timeout) as resp:
            status = int(resp.status)
            bruto = resp.read(MAX_RESPOSTA + 1)
    except urllib.error.HTTPError as e:
        # 3xx cai aqui (sem redirecionamento); lê nada do corpo
        if e.code == 409:
            raise Conflito("conflito") from None
        raise ErroCliente(f"http_{e.code}") from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ErroCliente(f"rede_{type(e).__name__}") from None
    if status == 204 or not bruto:
        return status, None
    if len(bruto) > MAX_RESPOSTA:
        raise ErroCliente("resposta_grande_demais")
    try:
        return status, json.loads(bruto)
    except ValueError:
        raise ErroCliente("resposta_nao_json") from None


class BrokerHttp:
    def __init__(self, base_url: str, token: str, timeout: float = TIMEOUT_PADRAO) -> None:
        self._base = base_url.rstrip("/")
        self._token = token
        self._timeout = timeout

    def _chamar(self, metodo: str, caminho: str, corpo: dict[str, Any] | None = None) -> Any:
        return _requisitar(metodo, f"{self._base}{caminho}", self._token, corpo, self._timeout)

    def proxima(self) -> Proxima | None:
        # reapresentar=1: a apresentada atual (se houver) vem antes da criada mais antiga; assim "mostrar"
        # e um reinício do verificador recuperam a pendente já apresentada em vez de pular para a próxima
        status, dados = self._chamar("GET", "/interno/proxima?reapresentar=1")
        if status == 204 or dados is None:
            return None
        if (
            not isinstance(dados, dict)
            or not isinstance(dados.get("pending_id"), str)
            or not isinstance(dados.get("snapshot_hash"), str)
            or not isinstance(dados.get("previa"), dict)
        ):
            raise ErroCliente("proxima_formato")
        return Proxima(dados["pending_id"], dados["snapshot_hash"], dados["previa"])

    def apresentada(self, pending_id: str, snapshot_hash: str) -> None:
        self._chamar(
            "POST", "/interno/apresentada", {"pending_id": pending_id, "snapshot_hash": snapshot_hash}
        )

    def aprovar(self, pending_id: str, snapshot_hash: str) -> Resultado:
        _, dados = self._chamar(
            "POST", "/interno/aprovar", {"pending_id": pending_id, "snapshot_hash": snapshot_hash}
        )
        if not isinstance(dados, dict) or not isinstance(dados.get("estado"), str):
            raise ErroCliente("aprovar_formato")
        resumo = dados.get("resumo")
        return Resultado(dados["estado"], resumo if isinstance(resumo, str) else "")

    def cancelar(self, pending_id: str, motivo: str) -> None:
        self._chamar("POST", "/interno/cancelar", {"pending_id": pending_id, "motivo": motivo})


class MensageiroHttp:
    def __init__(self, base_url: str, token: str, timeout: float = TIMEOUT_PADRAO) -> None:
        self._base = base_url.rstrip("/")
        self._token = token
        self._timeout = timeout

    def postar(self, partes: list[str]) -> list[str]:
        _, dados = _requisitar("POST", f"{self._base}/postar", self._token, {"partes": partes}, self._timeout)
        ids = dados.get("ids") if isinstance(dados, dict) else None
        if (
            not isinstance(ids, list)
            or len(ids) != len(partes)
            or not all(isinstance(i, str) and i for i in ids)
        ):
            raise ErroCliente("postar_formato")
        return list(ids)
