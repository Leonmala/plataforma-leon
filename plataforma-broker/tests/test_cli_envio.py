"""CLI e servidor do envio: config (/interno na 8702), comando `trava` e serviço dos três servidores."""

from __future__ import annotations

import asyncio
import http.client
import json
import socket
import threading
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest

from plataforma_broker import cli
from plataforma_broker.auditoria import Auditoria
from plataforma_broker.cli import Config, config_do_ambiente, servir
from plataforma_broker.escrita import FerramentasEscrita
from plataforma_broker.ingest_api import criar_app_ingest
from plataforma_broker.interno_api import criar_app_interno
from plataforma_broker.mcp_server import criar_app_mcp
from plataforma_broker.pendentes import Pendentes
from plataforma_broker.tokens import Tokens
from tests.fakes import FakeArmazem, armazem_exemplo, canonico
from tests.fakes_envio import TOKEN_INTERNO, FakeExecutor, politica_escrita

POLITICA = """\
agente: a
ferramentas: [wa_conversas, wa_enviar, minhas_pendentes]
whatsapp:
  grupos_com_privados_por_nome: ["Power Communication"]
escrita:
  whatsapp: true
"""


def _porta() -> int:
    with closing(socket.socket()) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class Ctx:
    def __init__(self, dados: Path) -> None:
        self.dados = dados
        self.armazem = armazem_exemplo()
        self.env = {"DADOS_DIR": str(dados), "DONO_NUMERO": "5500000000000"}

    def rodar(self, *argv: str) -> int:
        return cli.main(list(argv), env=self.env, abrir_armazem=lambda cfg: self.armazem, canonico=canonico)


@pytest.fixture
def ctx(tmp_path: Path) -> Ctx:
    c = Ctx(tmp_path)
    (tmp_path / "politicas").mkdir()
    (tmp_path / "politicas" / "a.yaml").write_text(POLITICA)
    return c


# --- config ------------------------------------------------------------------------------------------------
def test_config_padroes_do_interno() -> None:
    c = config_do_ambiente({})
    assert (c.interno_host, c.interno_port) == ("127.0.0.1", 8702)
    assert c.interno_token_file is None and c.mensageiro_token_file is None
    assert c.mensageiro_url == "http://mensageiro:8801"


def test_config_do_interno_por_variaveis(tmp_path: Path) -> None:
    c = config_do_ambiente(
        {
            "INTERNO_HOST": "10.0.3.2",
            "INTERNO_PORT": "9102",
            "INTERNO_TOKEN_FILE": str(tmp_path / "t"),
            "MENSAGEIRO_URL": "http://10.0.3.9:8801",
            "MENSAGEIRO_TOKEN_FILE": str(tmp_path / "m"),
        }
    )
    assert (c.interno_host, c.interno_port) == ("10.0.3.2", 9102)
    assert c.interno_token_file == tmp_path / "t" and c.mensageiro_token_file == tmp_path / "m"
    assert c.mensageiro_url == "http://10.0.3.9:8801"
    with pytest.raises(ValueError):
        config_do_ambiente({"INTERNO_PORT": "abc"})
    with pytest.raises(ValueError):
        config_do_ambiente({"INTERNO_PORT": "0"})


def test_config_antiga_continua_valida(tmp_path: Path) -> None:
    c = Config(tmp_path, "127.0.0.1", 8700, "127.0.0.1", 8701, None)
    assert c.interno_port == 8702


# --- trava -------------------------------------------------------------------------------------------------
def test_trava_on_off_status_persistem_e_sao_auditados(ctx: Ctx, capsys: pytest.CaptureFixture[str]) -> None:
    pend = Pendentes(ctx.dados / "pendentes.db")
    assert ctx.rodar("trava", "status") == 0 and "off" in capsys.readouterr().out
    assert ctx.rodar("trava", "on") == 0
    assert "on" in capsys.readouterr().out
    assert pend.trava_ativa() is True
    assert ctx.rodar("trava", "status") == 0 and "on" in capsys.readouterr().out
    assert ctx.rodar("trava", "off") == 0
    assert pend.trava_ativa() is False
    regs = [
        json.loads(x)
        for f in sorted((ctx.dados / "audit").glob("*.jsonl"))
        for x in f.read_text().splitlines()
    ]
    assert [r["ferramenta"] for r in regs] == ["cli.trava_on", "cli.trava_off"]
    assert Auditoria(ctx.dados).verify().ok


def test_trava_exige_on_ou_off(ctx: Ctx) -> None:
    assert ctx.rodar("trava") != 0
    assert ctx.rodar("trava", "talvez") != 0


# --- serve -------------------------------------------------------------------------------------------------
def test_serve_com_token_interno_curto_nao_sobe(ctx: Ctx, capsys: pytest.CaptureFixture[str]) -> None:
    arq = ctx.dados / "interno.token"
    arq.write_text("curto\n")
    ctx.env["INTERNO_TOKEN_FILE"] = str(arq)
    assert ctx.rodar("serve") != 0
    assert "INTERNO_TOKEN_FILE" in capsys.readouterr().err


def test_serve_com_arquivo_de_token_interno_inexistente_nao_sobe(
    ctx: Ctx, capsys: pytest.CaptureFixture[str]
) -> None:
    ctx.env["INTERNO_TOKEN_FILE"] = str(ctx.dados / "nao-existe")
    assert ctx.rodar("serve") != 0
    assert "INTERNO_TOKEN_FILE" in capsys.readouterr().err


def test_serve_com_politica_de_escrita_invalida_nao_sobe(
    ctx: Ctx, capsys: pytest.CaptureFixture[str]
) -> None:
    (ctx.dados / "politicas" / "b.yaml").write_text("agente: b\nferramentas: [wa_enviar]\n")
    assert ctx.rodar("serve") != 0
    assert "b.yaml" in capsys.readouterr().err


def _status(porta: int, metodo: str, caminho: str, token: str | None = None) -> int:
    conn = http.client.HTTPConnection("127.0.0.1", porta, timeout=10)
    conn.request(metodo, caminho, headers={"Authorization": f"Bearer {token}"} if token else {})
    r = conn.getresponse()
    r.read()
    conn.close()
    return r.status


def _esperar_porta(porta: int, fim: float) -> None:
    while time.monotonic() < fim:
        with closing(socket.socket()) as s:
            s.settimeout(0.2)
            if s.connect_ex(("127.0.0.1", porta)) == 0:
                return
        time.sleep(0.05)
    raise AssertionError(f"porta {porta} não abriu")


def _subir(
    cfg: Config, arm: FakeArmazem, interno: bool
) -> tuple[threading.Thread, Callable[[], None], list[int]]:
    tokens, aud = Tokens(cfg.dados / "tokens.db"), Auditoria(cfg.dados)
    politicas = {"a": politica_escrita("a")}
    pend = Pendentes(cfg.dados / "pendentes.db")
    ferr = FerramentasEscrita(pend, aud, politicas, arm, canonico=canonico)
    mcp_app = criar_app_mcp(arm, tokens, aud, politicas, canonico=canonico, escrita=ferr)
    ing_app = criar_app_ingest(arm, tokens, aud)
    int_app = (
        criar_app_interno(pend, aud, politicas, arm, {"wa_enviar": FakeExecutor()}, TOKEN_INTERNO)
        if interno
        else None
    )
    loop_box: list[asyncio.AbstractEventLoop] = []
    parar_box: list[asyncio.Event] = []
    rc: list[int] = []

    async def _main() -> None:
        parar = asyncio.Event()
        parar_box.append(parar)
        loop_box.append(asyncio.get_running_loop())
        rc.append(
            await servir(cfg, mcp_app, ing_app, interno_app=int_app, parar=parar, instalar_sinais=False)
        )

    t = threading.Thread(target=lambda: asyncio.run(_main()), daemon=True)
    t.start()

    def parar_tudo() -> None:
        while not parar_box:
            time.sleep(0.01)
        loop_box[0].call_soon_threadsafe(parar_box[0].set)
        t.join(30)

    return t, parar_tudo, rc


def test_servir_sobe_o_interno_na_sua_porta_com_bind_configuravel(tmp_path: Path) -> None:
    cfg = Config(
        tmp_path,
        "127.0.0.1",
        _porta(),
        "127.0.0.1",
        _porta(),
        None,
        interno_host="127.0.0.1",
        interno_port=_porta(),
    )
    t, parar, rc = _subir(cfg, armazem_exemplo(), interno=True)
    try:
        fim = time.monotonic() + 20
        for porta in (cfg.mcp_port, cfg.ingest_port, cfg.interno_port):
            _esperar_porta(porta, fim)
        tokens = Tokens(tmp_path / "tokens.db")
        ta, ti = tokens.emitir("a"), tokens.emitir("arquivador", tipo="ingest")
        assert _status(cfg.interno_port, "GET", "/interno/proxima") == 401
        assert _status(cfg.interno_port, "GET", "/interno/proxima", ta) == 401  # token de agente não vale
        assert _status(cfg.interno_port, "GET", "/interno/proxima", TOKEN_INTERNO) == 204
        assert _status(cfg.mcp_port, "GET", "/interno/proxima", TOKEN_INTERNO) == 401  # não existe nas outras
        assert _status(cfg.ingest_port, "GET", "/interno/proxima", TOKEN_INTERNO) == 401
        assert _status(cfg.interno_port, "GET", "/ingest/exclusoes", ti) == 401
    finally:
        parar()
    assert not t.is_alive() and rc == [0]


def test_servir_sem_interno_continua_subindo_os_dois(tmp_path: Path) -> None:
    cfg = Config(tmp_path, "127.0.0.1", _porta(), "127.0.0.1", _porta(), None, interno_port=_porta())
    t, parar, rc = _subir(cfg, armazem_exemplo(), interno=False)
    try:
        fim = time.monotonic() + 20
        _esperar_porta(cfg.mcp_port, fim)
        _esperar_porta(cfg.ingest_port, fim)
        with closing(socket.socket()) as s:
            s.settimeout(0.3)
            assert s.connect_ex(("127.0.0.1", cfg.interno_port)) != 0
    finally:
        parar()
    assert not t.is_alive() and rc == [0]


def test_servir_porta_do_interno_ocupada_sai_com_erro(tmp_path: Path) -> None:
    with closing(socket.socket()) as ocupada:
        ocupada.bind(("127.0.0.1", 0))
        ocupada.listen(1)
        cfg = Config(
            tmp_path,
            "127.0.0.1",
            _porta(),
            "127.0.0.1",
            _porta(),
            None,
            interno_host="127.0.0.1",
            interno_port=int(ocupada.getsockname()[1]),
        )
        t, parar, rc = _subir(cfg, armazem_exemplo(), interno=True)
        t.join(60)
        assert not t.is_alive() and rc and rc[0] != 0
