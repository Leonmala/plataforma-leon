"""Transporte HTTP do Google: sempre pelo proxy do ambiente (G8), só hosts do Google, sem vazar erro."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from email.message import Message
from typing import Any

import pytest

from plataforma_broker.google_http import (
    TransporteFalhou,
    TransporteUrllib,
    criar_opener,
    proxies_do_ambiente,
)


class RespostaFalsa:
    def __init__(self, status: int, corpo: bytes) -> None:
        self.status = status
        self._corpo = corpo

    def read(self, n: int = -1) -> bytes:
        return self._corpo if n < 0 else self._corpo[:n]

    def __enter__(self) -> RespostaFalsa:
        return self

    def __exit__(self, *a: object) -> None:
        return None


class OpenerFalso:
    def __init__(self, resposta: Any = None, erro: BaseException | None = None) -> None:
        self.resposta = resposta
        self.erro = erro
        self.pedidos: list[urllib.request.Request] = []
        self.timeouts: list[float | None] = []

    def open(self, req: urllib.request.Request, data: Any = None, timeout: float | None = None) -> Any:
        self.pedidos.append(req)
        self.timeouts.append(timeout)
        if self.erro is not None:
            raise self.erro
        return self.resposta


# --- G8: proxy do ambiente ------------------------------------------------------------------------------
def _handlers(opener: Any, tipo: type) -> list[Any]:
    return [h for h in getattr(opener, "handlers", []) if isinstance(h, tipo)]


def test_opener_usa_proxy_handler_com_https_proxy_do_ambiente() -> None:
    opener = criar_opener({"HTTPS_PROXY": "http://egress-proxy:3128"})
    handlers = _handlers(opener, urllib.request.ProxyHandler)
    assert len(handlers) == 1
    assert handlers[0].proxies == {"https": "http://egress-proxy:3128"}


def test_proxy_em_minusculas_tambem_vale_e_sem_proxy_fica_vazio() -> None:
    assert proxies_do_ambiente({"https_proxy": "http://p:1"}) == {"https": "http://p:1"}
    assert proxies_do_ambiente({}) == {}
    # ProxyHandler({}) explícito não registra métodos: não entra na lista e também impede proxies implícitos
    assert _handlers(criar_opener({}), urllib.request.ProxyHandler) == []


def test_opener_padrao_le_o_ambiente_do_processo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://egress-proxy:3128")
    monkeypatch.delenv("https_proxy", raising=False)
    (h,) = _handlers(criar_opener(), urllib.request.ProxyHandler)
    assert h.proxies == {"https": "http://egress-proxy:3128"}


def test_transporte_padrao_usa_o_opener_com_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://egress-proxy:3128")
    t = TransporteUrllib()
    (h,) = _handlers(t.opener, urllib.request.ProxyHandler)
    assert h.proxies.get("https") == "http://egress-proxy:3128"


def test_opener_nao_segue_redirecionamento_para_nao_vazar_o_authorization() -> None:
    redir = _handlers(criar_opener({}), urllib.request.HTTPRedirectHandler)
    assert len(redir) == 1
    req = urllib.request.Request("https://gmail.googleapis.com/x", headers={"Authorization": "Bearer X"})
    cabecalhos: Any = Message()
    assert (
        redir[0].redirect_request(req, io.BytesIO(), 302, "Found", cabecalhos, "https://evil.example/")
        is None
    )


# --- requisição ---------------------------------------------------------------------------------------
def test_get_com_cabecalho_e_timeout_de_20s() -> None:
    op = OpenerFalso(RespostaFalsa(200, b'{"a": 1}'))
    r = TransporteUrllib(op).requisitar(
        "GET",
        "https://gmail.googleapis.com/gmail/v1/users/me/profile",
        cabecalhos={"Authorization": "Bearer X"},
    )
    assert (r.status, r.dados) == (200, {"a": 1})
    assert op.timeouts == [20.0]
    assert op.pedidos[0].get_method() == "GET"
    assert op.pedidos[0].get_header("Authorization") == "Bearer X"
    assert op.pedidos[0].data is None


def test_post_formulario_urlencoded() -> None:
    op = OpenerFalso(RespostaFalsa(200, b"{}"))
    TransporteUrllib(op).requisitar(
        "POST", "https://oauth2.googleapis.com/token", formulario={"grant_type": "x", "code": "a b/c"}
    )
    req = op.pedidos[0]
    assert req.get_method() == "POST"
    assert req.get_header("Content-type") == "application/x-www-form-urlencoded"
    assert req.data == b"grant_type=x&code=a+b%2Fc"


def test_post_json_vai_como_application_json_e_so_ascii() -> None:
    op = OpenerFalso(RespostaFalsa(200, b"{}"))
    TransporteUrllib(op).requisitar(
        "POST", "https://gmail.googleapis.com/gmail/v1/users/me/messages/send", json={"raw": "ação"}
    )
    req = op.pedidos[0]
    assert req.get_method() == "POST"
    assert req.get_header("Content-type") == "application/json"
    assert req.data == b'{"raw": "a\\u00e7\\u00e3o"}'


def test_formulario_e_json_juntos_sao_recusados() -> None:
    op = OpenerFalso(RespostaFalsa(200, b"{}"))
    with pytest.raises(TransporteFalhou):
        TransporteUrllib(op).requisitar(
            "POST", "https://gmail.googleapis.com/x", formulario={"a": "b"}, json={}
        )
    assert op.pedidos == []


def test_http_error_vira_resposta_com_status_sem_levantar() -> None:
    erro = urllib.error.HTTPError(
        "https://gmail.googleapis.com/x",
        403,
        "Forbidden",
        Message(),
        io.BytesIO(b'{"error": {"message": "m"}}'),
    )
    r = TransporteUrllib(OpenerFalso(erro=erro)).requisitar("GET", "https://gmail.googleapis.com/x")
    assert r.status == 403 and r.dados == {"error": {"message": "m"}}


@pytest.mark.parametrize("erro", [urllib.error.URLError("sem rota"), TimeoutError("lento"), OSError("rede")])
def test_falha_de_rede_vira_transporte_falhou_sem_detalhe(erro: BaseException) -> None:
    with pytest.raises(TransporteFalhou) as ei:
        TransporteUrllib(OpenerFalso(erro=erro)).requisitar("GET", "https://gmail.googleapis.com/x")
    assert "sem rota" not in str(ei.value) and "lento" not in str(ei.value)


def test_corpo_nao_json_ou_nao_objeto_vira_dict_vazio() -> None:
    for corpo in (b"<html>erro</html>", b"[1, 2]", b"", b"\xff\xfe"):
        r = TransporteUrllib(OpenerFalso(RespostaFalsa(200, corpo))).requisitar(
            "GET", "https://gmail.googleapis.com/x"
        )
        assert r.dados == {}


def test_corpo_de_resposta_tem_limite() -> None:
    grande = json.dumps({"x": "a" * 17_000_000}).encode()
    with pytest.raises(TransporteFalhou):  # nunca estoura a memória do broker
        TransporteUrllib(OpenerFalso(RespostaFalsa(200, grande))).requisitar(
            "GET", "https://gmail.googleapis.com/x"
        )


@pytest.mark.parametrize(
    "url",
    [
        "http://gmail.googleapis.com/x",  # sem TLS
        "https://evil.example.com/x",
        "https://googleapis.com.evil.example.com/x",
        "https://accounts.google.com.evil.example.com/x",
        "file:///etc/passwd",
        "https://user@evil.example.com/x",
        "https://127.0.0.1/x",
    ],
)
def test_so_https_para_hosts_do_google(url: str) -> None:
    op = OpenerFalso(RespostaFalsa(200, b"{}"))
    with pytest.raises(TransporteFalhou):
        TransporteUrllib(op).requisitar("GET", url)
    assert op.pedidos == []


@pytest.mark.parametrize(
    "url", ["https://accounts.google.com/o/oauth2/v2/auth", "https://oauth2.googleapis.com/token"]
)
def test_hosts_permitidos(url: str) -> None:
    op = OpenerFalso(RespostaFalsa(200, b"{}"))
    assert TransporteUrllib(op).requisitar("GET", url).status == 200
