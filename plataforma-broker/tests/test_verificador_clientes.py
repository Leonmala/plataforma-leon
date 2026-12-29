from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from plataforma_broker.verificador.clientes import (
    BrokerHttp,
    Conflito,
    ErroCliente,
    MensageiroHttp,
    Resultado,
)

TOKEN = "token-de-teste-" + "k" * 16


class Servidor:
    """Servidor HTTP local que registra o que recebeu e responde conforme `respostas[(metodo, caminho)]`."""

    def __init__(self) -> None:
        self.recebidos: list[dict[str, Any]] = []
        self.respostas: dict[tuple[str, str], tuple[int, Any, dict[str, str]]] = {}
        servidor = self

        class Handler(BaseHTTPRequestHandler):
            def _tratar(self) -> None:
                tamanho = int(self.headers.get("Content-Length") or 0)
                corpo = self.rfile.read(tamanho) if tamanho else b""
                servidor.recebidos.append(
                    {
                        "metodo": self.command,
                        "caminho": self.path,
                        "auth": self.headers.get("Authorization"),
                        "corpo": json.loads(corpo) if corpo else None,
                    }
                )
                status, dados, extra = servidor.respostas.get((self.command, self.path), (404, {}, {}))
                bruto = (
                    b""
                    if dados is None
                    else (dados if isinstance(dados, bytes) else json.dumps(dados).encode())
                )
                self.send_response(status)
                for k, v in extra.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(bruto)))
                self.end_headers()
                self.wfile.write(bruto)

            do_GET = _tratar
            do_POST = _tratar

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}"
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()

    def fechar(self) -> None:
        self.http.shutdown()
        self.http.server_close()
        self.thread.join(5)


@pytest.fixture
def srv() -> Iterator[Servidor]:
    s = Servidor()
    yield s
    s.fechar()


PROXIMA = {
    "pending_id": "11111111-1111-4111-8111-111111111111",
    "snapshot_hash": "a" * 64,
    "previa": {"acao": "wa_enviar", "destinos": ["x@g.us"], "risco": [], "texto": "oi"},
}


def test_proxima_com_bearer(srv: Servidor) -> None:
    srv.respostas[("GET", "/interno/proxima?reapresentar=1")] = (200, PROXIMA, {})
    p = BrokerHttp(srv.url + "/", TOKEN).proxima()
    assert p is not None and p.pending_id == PROXIMA["pending_id"] and p.previa["texto"] == "oi"
    assert srv.recebidos[0]["auth"] == f"Bearer {TOKEN}"


def test_proxima_204_e_none(srv: Servidor) -> None:
    srv.respostas[("GET", "/interno/proxima?reapresentar=1")] = (204, None, {})
    assert BrokerHttp(srv.url, TOKEN).proxima() is None


@pytest.mark.parametrize("corpo", [[], {"pending_id": 1}, {**PROXIMA, "previa": "texto"}, b"nao e json"])
def test_proxima_fora_do_formato(srv: Servidor, corpo: Any) -> None:
    srv.respostas[("GET", "/interno/proxima?reapresentar=1")] = (200, corpo, {})
    with pytest.raises(ErroCliente):
        BrokerHttp(srv.url, TOKEN).proxima()


def test_apresentada_aprovar_cancelar_enviam_o_corpo_certo(srv: Servidor) -> None:
    srv.respostas[("POST", "/interno/apresentada")] = (200, {"estado": "apresentada"}, {})
    srv.respostas[("POST", "/interno/aprovar")] = (200, {"estado": "executada", "resumo": "ok msg=1"}, {})
    srv.respostas[("POST", "/interno/cancelar")] = (200, {"estado": "cancelada"}, {})
    b = BrokerHttp(srv.url, TOKEN)
    b.apresentada("pid", "h" * 64)
    assert b.aprovar("pid", "h" * 64) == Resultado("executada", "ok msg=1")
    b.cancelar("pid", "recusado_pelo_leon")
    assert [(r["metodo"], r["caminho"], r["corpo"]) for r in srv.recebidos] == [
        ("POST", "/interno/apresentada", {"pending_id": "pid", "snapshot_hash": "h" * 64}),
        ("POST", "/interno/aprovar", {"pending_id": "pid", "snapshot_hash": "h" * 64}),
        ("POST", "/interno/cancelar", {"pending_id": "pid", "motivo": "recusado_pelo_leon"}),
    ]
    assert {r["auth"] for r in srv.recebidos} == {f"Bearer {TOKEN}"}


def test_409_vira_conflito_e_outros_erros_viram_erro_cliente(srv: Servidor) -> None:
    srv.respostas[("POST", "/interno/aprovar")] = (409, {"erro": "hash"}, {})
    srv.respostas[("POST", "/interno/cancelar")] = (500, {"erro": "x"}, {})
    srv.respostas[("POST", "/interno/apresentada")] = (401, {"erro": "x"}, {})
    b = BrokerHttp(srv.url, TOKEN)
    with pytest.raises(Conflito):
        b.aprovar("p", "h")
    with pytest.raises(ErroCliente) as e:
        b.cancelar("p", "m")
    assert not isinstance(e.value, Conflito) and str(e.value) == "http_500"
    with pytest.raises(ErroCliente, match="http_401"):
        b.apresentada("p", "h")


def test_aprovar_sem_estado_na_resposta(srv: Servidor) -> None:
    srv.respostas[("POST", "/interno/aprovar")] = (200, {"resumo": "x"}, {})
    with pytest.raises(ErroCliente, match="aprovar_formato"):
        BrokerHttp(srv.url, TOKEN).aprovar("p", "h")


def test_nao_segue_redirecionamento_nem_manda_token_adiante(srv: Servidor) -> None:
    srv.respostas[("GET", "/interno/proxima?reapresentar=1")] = (302, None, {"Location": "/outro"})
    srv.respostas[("GET", "/outro")] = (200, PROXIMA, {})
    with pytest.raises(ErroCliente, match="http_302"):
        BrokerHttp(srv.url, TOKEN).proxima()
    assert [r["caminho"] for r in srv.recebidos] == ["/interno/proxima?reapresentar=1"]


def test_servidor_fora_do_ar_e_erro_cliente() -> None:
    with pytest.raises(ErroCliente, match="rede_"):
        BrokerHttp("http://127.0.0.1:9", TOKEN, timeout=2).proxima()


def test_url_com_esquema_estranho_e_recusada() -> None:
    with pytest.raises(ErroCliente, match="url_invalida"):
        BrokerHttp("file:///etc", TOKEN).proxima()


def test_postar_devolve_ids_na_ordem(srv: Servidor) -> None:
    srv.respostas[("POST", "/postar")] = (200, {"ids": ["A1", "A2"]}, {})
    assert MensageiroHttp(srv.url, TOKEN).postar(["parte 1", "parte 2"]) == ["A1", "A2"]
    rec = srv.recebidos[0]
    assert rec["auth"] == f"Bearer {TOKEN}" and rec["corpo"] == {"partes": ["parte 1", "parte 2"]}


@pytest.mark.parametrize("ids", [["A1"], [], ["A1", ""], ["A1", 2], "A1A2", None])
def test_postar_com_ids_fora_do_formato(srv: Servidor, ids: Any) -> None:
    srv.respostas[("POST", "/postar")] = (200, {"ids": ids}, {})
    with pytest.raises(ErroCliente, match="postar_formato"):
        MensageiroHttp(srv.url, TOKEN).postar(["a", "b"])


def test_postar_erro_http(srv: Servidor) -> None:
    srv.respostas[("POST", "/postar")] = (403, {"erro": "x"}, {})
    with pytest.raises(ErroCliente, match="http_403"):
        MensageiroHttp(srv.url, TOKEN).postar(["a"])
