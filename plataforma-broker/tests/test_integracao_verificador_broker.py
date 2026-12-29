"""Contrato entre as três peças, de ponta a ponta e por HTTP de verdade (sem WhatsApp, sem Google).

agente (`wa_enviar`) -> broker (pendente) -> verificador (`/interno` real, prévia no grupo) -> Leon responde
(evento do mensageiro) -> `/interno/aprovar` -> ExecutorWhatsApp -> mensageiro falso (`/enviar`).
O mensageiro é um servidor HTTP falso que confere os tokens e o formato dos corpos como o real (Node).
"""

from __future__ import annotations

import contextlib
import json
import re
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from starlette.applications import Starlette

from plataforma_broker.escrita import FerramentasEscrita
from plataforma_broker.executores import ExecutorWhatsApp
from plataforma_broker.interno_api import criar_app_interno
from plataforma_broker.pendentes import Pendentes
from plataforma_broker.verificador.clientes import BrokerHttp, MensageiroHttp
from plataforma_broker.verificador.estado import Estado
from plataforma_broker.verificador.nucleo import Verificador
from tests.conftest import Infra
from tests.fakes import GRUPO as CONVERSA
from tests.fakes import armazem_exemplo, canonico
from tests.fakes_envio import TOKEN_INTERNO, politica_escrita
from tests.fakes_verificador import GRUPO as GRUPO_APROVACOES
from tests.fakes_verificador import LEON_LID_JID, LEON_PN_JID, FakeAuditoria, Relogio, config_teste

T_BROKER_MSG = "tok-broker-para-mensageiro-" + "b" * 20  # broker -> mensageiro /enviar
T_POSTAR = "tok-verificador-postar-" + "p" * 20  # verificador -> mensageiro /postar
RE_PENDING_ID_MENSAGEIRO = re.compile(r"^[A-Za-z0-9_-]{8,64}$")  # a mesma regra do mensageiro (envio.ts)


class MensageiroFalso:
    """Servidor HTTP com o contrato do mensageiro real: /postar {partes}->{ids}, /enviar {...}->{msg_id}."""

    def __init__(self) -> None:
        self.postados: list[list[str]] = []
        self.enviados: list[dict[str, Any]] = []
        self.status_enviar = 200
        self.erro_enviar = "falha"
        self.sem_autorizacao: list[str] = []
        mundo = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                corpo = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                esperado = {"/postar": T_POSTAR, "/enviar": T_BROKER_MSG}.get(self.path)
                if esperado is None:
                    return self._responder(404, {"erro": "nao_encontrado"})
                if self.headers.get("Authorization") != f"Bearer {esperado}":
                    mundo.sem_autorizacao.append(self.path)
                    return self._responder(401, {"erro": "nao_autorizado"})
                if self.path == "/postar":
                    assert set(corpo) == {"partes"}
                    mundo.postados.append(corpo["partes"])
                    base = len(mundo.postados) * 10
                    return self._responder(
                        200, {"ids": [f"MSG{base + i:04d}" for i, _ in enumerate(corpo["partes"])]}
                    )
                assert set(corpo) == {"pending_id", "destino", "texto"}, "corpo do /enviar fora do contrato"
                assert RE_PENDING_ID_MENSAGEIRO.fullmatch(corpo["pending_id"])
                mundo.enviados.append(corpo)
                if mundo.status_enviar != 200:
                    return self._responder(mundo.status_enviar, {"erro": mundo.erro_enviar})
                return self._responder(200, {"msg_id": "3EB0CONTRATO01"})

            def _responder(self, status: int, corpo: dict[str, Any]) -> None:
                bruto = json.dumps(corpo).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(bruto)))
                self.end_headers()
                self.wfile.write(bruto)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}"
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()

    def fechar(self) -> None:
        self.http.shutdown()
        self.http.server_close()
        self.thread.join(5)


class _Uvicorn(uvicorn.Server):
    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


@contextlib.contextmanager
def servir_app(app: Starlette) -> Iterator[str]:
    with closing(socket.socket()) as s:
        s.bind(("127.0.0.1", 0))
        porta = int(s.getsockname()[1])
    srv = _Uvicorn(uvicorn.Config(app, host="127.0.0.1", port=porta, log_level="warning", access_log=False))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    fim = time.monotonic() + 20
    while not srv.started:
        assert time.monotonic() < fim, "uvicorn não subiu"
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{porta}"
    finally:
        srv.should_exit = True
        t.join(10)


class Mundo:
    def __init__(self, infra: Infra, msgr: MensageiroFalso, url_broker: str, pendentes: Pendentes) -> None:
        self.msgr, self.pendentes, self.infra, self.url_broker = msgr, pendentes, infra, url_broker
        self.relogio = Relogio()
        self.aud = FakeAuditoria()
        self.ferr = FerramentasEscrita(
            pendentes, infra.auditoria, {"a": politica_escrita("a")}, armazem_exemplo(), canonico=canonico
        )
        self.v = self.novo_verificador(infra.dados / "verificador.db")
        self._n = 0

    def novo_verificador(self, caminho: Path) -> Verificador:
        cfg = config_teste(self.infra.dados, broker_url=self.url_broker, mensageiro_url=self.msgr.url)
        return Verificador(
            cfg,
            Estado(caminho),
            BrokerHttp(self.url_broker, TOKEN_INTERNO),
            MensageiroHttp(self.msgr.url, T_POSTAR),
            self.aud,
            self.relogio,
        )

    def pedir(self, texto: str = "Olá, equipe") -> str:
        return str(self.ferr.wa_enviar("a", CONVERSA, texto)["pending_id"])

    def estado(self, pid: str) -> str:
        p = self.pendentes.obter(pid)
        assert p is not None
        return p.estado

    def resposta(self, texto: str, citando: str, **sobre: Any) -> dict[str, Any]:
        self._n += 1
        ev: dict[str, Any] = {
            "tipo": "mensagem",
            "remoteJid": GRUPO_APROVACOES,
            "participant": LEON_PN_JID,
            "participant_alt": None,
            "fromMe": False,
            "isForwarded": False,
            "stanzaId_citada": citando,
            "msg_id": f"EVT{self._n:04d}",
            "texto": texto,
            "ts": 1_800_000_000,
        }
        ev.update(sobre)
        return ev

    def ids_atuais(self) -> tuple[str, ...]:
        a = self.v._estado.apresentacao()
        assert a is not None
        return a.ids


@pytest.fixture
def mundo(infra: Infra) -> Iterator[Mundo]:
    msgr = MensageiroFalso()
    pendentes = Pendentes(infra.dados / "pendentes.db")
    politicas = {"a": politica_escrita("a")}
    executores = {"wa_enviar": ExecutorWhatsApp(msgr.url, T_BROKER_MSG)}
    app = criar_app_interno(
        pendentes, infra.auditoria, politicas, armazem_exemplo(), executores, TOKEN_INTERNO
    )
    with servir_app(app) as url_broker:
        yield Mundo(infra, msgr, url_broker, pendentes)
    msgr.fechar()


def test_fluxo_completo_pedido_previa_ok_e_envio(mundo: Mundo) -> None:
    pid = mundo.pedir("Olá, equipe")
    assert mundo.v.ciclo() == "apresentada"
    assert mundo.estado(pid) == "apresentada"
    assert "Olá, equipe" in mundo.msgr.postados[0][0]
    ids = mundo.ids_atuais()

    assert mundo.v.tratar_evento(mundo.resposta("ok", ids[0])) == "executada"

    assert mundo.estado(pid) == "executada"
    assert mundo.msgr.enviados == [{"pending_id": pid, "destino": CONVERSA, "texto": "Olá, equipe"}]
    assert mundo.msgr.sem_autorizacao == []
    assert (
        mundo.msgr.postados[-1][0]
        .replace("\\", "")
        .startswith("executado: whatsapp msg_id=3EB0CONTRATO01 ref:")
    )


def test_o_lid_do_leon_tambem_aprova(mundo: Mundo) -> None:
    pid = mundo.pedir()
    mundo.v.ciclo()
    ev = mundo.resposta("sim", mundo.ids_atuais()[0], participant=LEON_LID_JID)
    assert mundo.v.tratar_evento(ev) == "executada" and mundo.estado(pid) == "executada"


def test_nao_cancela_no_broker_e_nada_e_enviado(mundo: Mundo) -> None:
    pid = mundo.pedir()
    mundo.v.ciclo()
    assert mundo.v.tratar_evento(mundo.resposta("não", mundo.ids_atuais()[0])) == "cancelada"
    assert mundo.estado(pid) == "cancelada" and mundo.msgr.enviados == []


def test_remetente_errado_nunca_chega_ao_mensageiro(mundo: Mundo) -> None:
    pid = mundo.pedir()
    mundo.v.ciclo()
    ev = mundo.resposta("ok", mundo.ids_atuais()[0], participant="5599999999999@s.whatsapp.net")
    assert mundo.v.tratar_evento(ev) == "invalida:remetente_invalido"
    assert mundo.estado(pid) == "apresentada" and mundo.msgr.enviados == []


def test_mostrar_reapresenta_a_apresentada_expirada_e_a_nova_citacao_aprova(mundo: Mundo) -> None:
    pid = mundo.pedir()
    mundo.v.ciclo()
    antigos = mundo.ids_atuais()
    mundo.relogio.avancar(181)
    assert mundo.v.ciclo() == "expirada"

    assert mundo.v.tratar_evento(mundo.resposta("mostrar", antigos[0])) == "mostrar:apresentada"
    novos = mundo.ids_atuais()
    assert novos != antigos and mundo.estado(pid) == "apresentada"
    assert len(mundo.pendentes.listar_do_agente("a")) == 1  # a mesma pendente, não uma segunda

    assert mundo.v.tratar_evento(mundo.resposta("ok", antigos[0])) == "ignorado:sem_citacao_da_previa_atual"
    assert mundo.v.tratar_evento(mundo.resposta("ok", novos[0])) == "executada"
    assert mundo.estado(pid) == "executada" and len(mundo.msgr.enviados) == 1


def test_verificador_reiniciado_sem_estado_reapresenta_a_apresentada_do_broker(
    mundo: Mundo, tmp_path: Path
) -> None:
    pid = mundo.pedir()
    assert mundo.v.ciclo() == "apresentada"
    novo = mundo.novo_verificador(tmp_path / "outro-estado.db")  # volume do verificador apagado
    assert novo.ciclo() == "apresentada"
    assert mundo.estado(pid) == "apresentada" and len(mundo.msgr.postados) == 2


def test_so_uma_apresentada_por_vez_e_a_fila_anda_na_ordem(mundo: Mundo) -> None:
    p1, p2 = mundo.pedir("primeira"), mundo.pedir("segunda")
    assert mundo.v.ciclo() == "apresentada" and mundo.v.ciclo() == "aguardando"
    assert (mundo.estado(p1), mundo.estado(p2)) == ("apresentada", "criada")
    assert mundo.v.tratar_evento(mundo.resposta("ok", mundo.ids_atuais()[0])) == "executada"
    assert mundo.v.ciclo() == "apresentada"
    assert (mundo.estado(p1), mundo.estado(p2)) == ("executada", "apresentada")


@pytest.mark.parametrize(
    ("status", "erro", "motivo"),
    [
        (503, "sem_conexao", "mensageiro_desconectado"),
        (409, "estado_incerto", "mensageiro_http_409"),
        (409, "pending_id_conflito", "mensageiro_http_409"),
        (403, "destino_proibido", "mensageiro_http_403"),
    ],
)
def test_erros_do_mensageiro_viram_falhou_sem_retentar(
    mundo: Mundo, status: int, erro: str, motivo: str
) -> None:
    mundo.msgr.status_enviar, mundo.msgr.erro_enviar = status, erro
    pid = mundo.pedir()
    mundo.v.ciclo()
    assert mundo.v.tratar_evento(mundo.resposta("ok", mundo.ids_atuais()[0])) == "falhou"
    p = mundo.pendentes.obter(pid)
    assert p is not None and p.estado == "falhou" and p.resumo == motivo
    assert len(mundo.msgr.enviados) == 1  # uma única chamada: nada de nova tentativa
    assert mundo.msgr.postados[-1][0].replace("\\", "").startswith(f"falhou: {motivo} ref:")


def test_cancelar_tudo_por_participante_estranho_alcanca_a_apresentada_e_as_criadas(mundo: Mundo) -> None:
    p1, p2 = mundo.pedir("a"), mundo.pedir("b")
    mundo.v.ciclo()
    ev = {
        "tipo": "participantes",
        "remoteJid": GRUPO_APROVACOES,
        "participantes": [LEON_PN_JID, LEON_LID_JID, "5599999999999@s.whatsapp.net"],
    }
    assert mundo.v.tratar_evento(ev) == "pausado:participantes"
    assert (mundo.estado(p1), mundo.estado(p2)) == ("cancelada", "cancelada")
    assert mundo.msgr.enviados == []
