from __future__ import annotations

import asyncio
import http.client
import io
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

import plataforma_broker
from plataforma_broker import cli
from plataforma_broker.cli import Config, config_do_ambiente, servir
from plataforma_broker.ingest_api import criar_app_ingest
from plataforma_broker.mcp_server import criar_app_mcp
from plataforma_broker.tokens import Tokens
from tests.fakes import GRUPO, FakeArmazem, armazem_exemplo, canonico
from tests.fakes import politicas_exemplo as politicas
from tests.fakes_google import CLIENTE_JSON, CODIGO, ESCOPO_ENVIO, ESCOPO_LEITURA, SEGREDOS, FakeGoogle

POLITICA_A = """\
agente: a
ferramentas: [wa_conversas, wa_search, wa_thread]
whatsapp:
  grupos_com_privados_por_nome: ["Power Communication"]
"""


def _porta() -> int:
    with closing(socket.socket()) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class Ctx:
    def __init__(self, dados: Path) -> None:
        self.dados = dados
        self.armazem = armazem_exemplo()
        self.google = FakeGoogle()
        self.env = {"DADOS_DIR": str(dados), "DONO_NUMERO": "5511900000000"}

    def rodar(self, *argv: str) -> int:
        return cli.main(
            list(argv),
            env=self.env,
            abrir_armazem=lambda cfg: self.armazem,
            canonico=canonico,
            transporte=self.google,
        )


@pytest.fixture
def ctx(tmp_path: Path) -> Ctx:
    c = Ctx(tmp_path)
    (tmp_path / "politicas").mkdir()
    (tmp_path / "politicas" / "a.yaml").write_text(POLITICA_A)
    return c


def test_config_padroes_e_variaveis(tmp_path: Path) -> None:
    c = config_do_ambiente({})
    assert (c.mcp_host, c.mcp_port, c.ingest_host, c.ingest_port) == ("127.0.0.1", 8700, "127.0.0.1", 8701)
    assert c.dados == Path("/dados") and c.dono_numero is None
    c = config_do_ambiente(
        {"DADOS_DIR": str(tmp_path), "MCP_HOST": "10.0.1.2", "MCP_PORT": "9000", "INGEST_HOST": "10.0.2.2",
         "INGEST_PORT": "9001", "DONO_NUMERO": "5511"}
    )  # fmt: skip
    assert c == Config(tmp_path, "10.0.1.2", 9000, "10.0.2.2", 9001, "5511")
    with pytest.raises(ValueError):
        config_do_ambiente({"MCP_PORT": "abc"})
    with pytest.raises(ValueError):
        config_do_ambiente({"MCP_PORT": "70000"})


def test_token_emitir_imprime_so_o_token(ctx: Ctx, capsys: pytest.CaptureFixture[str]) -> None:
    assert ctx.rodar("token", "emitir", "a") == 0
    cap = capsys.readouterr()
    token = cap.out.strip()
    assert cap.out == token + "\n" and len(token) == 43 and " " not in token
    assert token not in cap.err
    assert Tokens(ctx.dados / "tokens.db").validar(token) == ("a", "agente")


def test_token_emitir_ingest_e_revogar(ctx: Ctx, capsys: pytest.CaptureFixture[str]) -> None:
    assert ctx.rodar("token", "emitir", "arquivador", "--tipo", "ingest") == 0
    token = capsys.readouterr().out.strip()
    tokens = Tokens(ctx.dados / "tokens.db")
    assert tokens.validar(token) == ("arquivador", "ingest")
    assert ctx.rodar("token", "revogar", "arquivador") == 0
    assert tokens.validar(token) is None
    assert "1" in capsys.readouterr().out


def test_token_emitir_agente_invalido(ctx: Ctx, capsys: pytest.CaptureFixture[str]) -> None:
    assert ctx.rodar("token", "emitir", "Nome Ruim") != 0
    assert capsys.readouterr().out == ""


def test_conversas_lista_todas(ctx: Ctx, capsys: pytest.CaptureFixture[str]) -> None:
    assert ctx.rodar("conversas") == 0
    saida = capsys.readouterr().out
    assert GRUPO in saida and "Power Communication" in saida and "5511999990003@s.whatsapp.net" in saida


def test_exclusoes(ctx: Ctx, capsys: pytest.CaptureFixture[str]) -> None:
    assert ctx.rodar("exclusoes", "adicionar", "5511999990003@C.US") == 0
    assert ctx.armazem.exclusoes_lista == ["5511999990003@s.whatsapp.net"]
    capsys.readouterr()
    assert ctx.rodar("exclusoes", "listar") == 0
    saida = capsys.readouterr().out
    assert "5511999990003@s.whatsapp.net" in saida and "Aprovações" in saida
    assert ctx.rodar("exclusoes", "adicionar", "lixo") != 0


def test_esquecer(ctx: Ctx, capsys: pytest.CaptureFixture[str]) -> None:
    assert ctx.rodar("esquecer", "conversa", GRUPO) == 0
    assert ctx.rodar("esquecer", "pessoa", "5511999990001") == 0
    assert ctx.armazem.esquecidos == [("conversa", GRUPO), ("pessoa", "5511999990001")]
    out = capsys.readouterr().out
    assert json.loads(out.splitlines()[0])["conversa"] == GRUPO


def test_audit_verify_ok_e_adulterada(ctx: Ctx, capsys: pytest.CaptureFixture[str]) -> None:
    ctx.rodar("token", "emitir", "a")
    ctx.rodar("exclusoes", "adicionar", GRUPO)
    capsys.readouterr()
    assert ctx.rodar("audit", "verify") == 0
    assert "ok" in capsys.readouterr().out.lower()
    arq = next((ctx.dados / "audit").glob("*.jsonl"))
    linhas = arq.read_text().splitlines()
    reg = json.loads(linhas[0])
    reg["agente"] = "invasor"
    linhas[0] = json.dumps(reg)
    arq.write_text("\n".join(linhas) + "\n")
    assert ctx.rodar("audit", "verify") == 1
    saida = capsys.readouterr().out
    assert "seq=1" in saida and arq.name in saida


def test_politica_testar(ctx: Ctx, capsys: pytest.CaptureFixture[str]) -> None:
    assert ctx.rodar("politica", "testar", "a") == 0
    saida = capsys.readouterr().out
    assert GRUPO in saida and "5511999990001@s.whatsapp.net" in saida
    assert "5511999990003@s.whatsapp.net" not in saida and "Beltrano" not in saida
    assert ctx.rodar("politica", "testar", "inexistente") != 0


def test_serve_com_politica_invalida_sai_com_erro(ctx: Ctx, capsys: pytest.CaptureFixture[str]) -> None:
    (ctx.dados / "politicas" / "ruim.yaml").write_text("agente: ruim\nferramentas: [mail_send]\n")
    rc = ctx.rodar("serve")
    assert rc != 0
    assert "ruim.yaml" in capsys.readouterr().err


def test_serve_sem_dono_numero_nao_sobe(ctx: Ctx, capsys: pytest.CaptureFixture[str]) -> None:
    del ctx.env["DONO_NUMERO"]
    assert ctx.rodar("serve") != 0
    assert "DONO_NUMERO" in capsys.readouterr().err


def test_python_dash_m_serve_com_politica_invalida(tmp_path: Path) -> None:
    (tmp_path / "politicas").mkdir()
    (tmp_path / "politicas" / "x.yaml").write_text("agente: x\nferramentas: [xpto]\nsurpresa: 1\n")
    src = str(Path(plataforma_broker.__file__).resolve().parent.parent)
    env = {**os.environ, "PYTHONPATH": src, "DADOS_DIR": str(tmp_path)}
    r = subprocess.run(
        [sys.executable, "-m", "plataforma_broker", "serve"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert r.returncode != 0
    assert "x.yaml" in r.stderr


def _status(porta: int, metodo: str, caminho: str, token: str | None = None) -> int:
    conn = http.client.HTTPConnection("127.0.0.1", porta, timeout=10)
    cab = {"Authorization": f"Bearer {token}"} if token else {}
    conn.request(metodo, caminho, headers=cab)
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


def _subir_servir(cfg: Config, arm: FakeArmazem) -> tuple[threading.Thread, Callable[[], None], list[int]]:
    from plataforma_broker.auditoria import Auditoria

    tokens = Tokens(cfg.dados / "tokens.db")
    aud = Auditoria(cfg.dados)
    mcp_app = criar_app_mcp(arm, tokens, aud, politicas(), canonico=canonico)
    ing_app = criar_app_ingest(arm, tokens, aud)
    loop_box: list[asyncio.AbstractEventLoop] = []
    parar_box: list[asyncio.Event] = []
    rc: list[int] = []

    async def _main() -> None:
        parar = asyncio.Event()
        parar_box.append(parar)
        loop_box.append(asyncio.get_running_loop())
        rc.append(await servir(cfg, mcp_app, ing_app, parar=parar, instalar_sinais=False))

    t = threading.Thread(target=lambda: asyncio.run(_main()), daemon=True)
    t.start()

    def parar_tudo() -> None:
        while not parar_box:
            time.sleep(0.01)
        loop_box[0].call_soon_threadsafe(parar_box[0].set)
        t.join(30)

    return t, parar_tudo, rc


def test_serve_sobe_os_dois_servidores_em_hosts_e_portas_proprios(tmp_path: Path) -> None:
    cfg = Config(tmp_path, "127.0.0.1", _porta(), "127.0.0.1", _porta(), None)
    t, parar, rc = _subir_servir(cfg, armazem_exemplo())
    try:
        fim = time.monotonic() + 20
        _esperar_porta(cfg.mcp_port, fim)
        _esperar_porta(cfg.ingest_port, fim)
        tokens = Tokens(tmp_path / "tokens.db")
        ti, ta = tokens.emitir("arquivador", tipo="ingest"), tokens.emitir("a")
        # cada porta só serve a sua API
        assert _status(cfg.ingest_port, "GET", "/ingest/exclusoes") == 401
        assert _status(cfg.ingest_port, "GET", "/ingest/exclusoes", ti) == 200
        assert _status(cfg.ingest_port, "GET", "/ingest/exclusoes", ta) == 403
        assert _status(cfg.mcp_port, "POST", "/mcp") == 401
        assert _status(cfg.mcp_port, "POST", "/mcp", ti) == 403
        assert _status(cfg.mcp_port, "GET", "/ingest/exclusoes", ta) == 404
    finally:
        parar()
    assert not t.is_alive() and rc == [0]


def test_serve_porta_ocupada_sai_com_erro(tmp_path: Path) -> None:
    with closing(socket.socket()) as ocupada:
        ocupada.bind(("127.0.0.1", 0))
        ocupada.listen(1)
        porta_ocupada = int(ocupada.getsockname()[1])
        cfg = Config(tmp_path, "127.0.0.1", porta_ocupada, "127.0.0.1", _porta(), None)
        from plataforma_broker.auditoria import Auditoria

        arm = armazem_exemplo()
        tokens, aud = Tokens(tmp_path / "tokens.db"), Auditoria(tmp_path)
        rc = asyncio.run(
            asyncio.wait_for(
                servir(
                    cfg,
                    criar_app_mcp(arm, tokens, aud, politicas(), canonico=canonico),
                    criar_app_ingest(arm, tokens, aud),
                    instalar_sinais=False,
                ),
                60,
            )
        )
    assert rc != 0


# --- google (OAuth somente leitura) -----------------------------------------------------------------------
def _cliente(ctx: Ctx) -> Path:
    pasta = ctx.dados / "google"
    pasta.mkdir(mode=0o700, exist_ok=True)
    (pasta / "cliente.json").write_text(json.dumps(CLIENTE_JSON))
    return pasta


def _url(ctx: Ctx, capsys: pytest.CaptureFixture[str]) -> str:
    assert ctx.rodar("google", "url") == 0
    return capsys.readouterr().out.strip().splitlines()[-1]


def test_google_url_imprime_so_a_url_com_os_dois_escopos(
    ctx: Ctx, capsys: pytest.CaptureFixture[str]
) -> None:
    _cliente(ctx)
    assert ctx.rodar("google", "url") == 0
    out = capsys.readouterr().out
    assert out.startswith("https://accounts.google.com/o/oauth2/v2/auth?") and out.count("\n") == 1
    escopos = parse_qs(urlsplit(out.strip()).query)["scope"][0].split()
    assert escopos == [ESCOPO_LEITURA, ESCOPO_ENVIO] and "gmail.modify" not in out
    assert (ctx.dados / "google" / "pendente.json").exists()


def test_google_url_sem_cliente_json_explica(ctx: Ctx, capsys: pytest.CaptureFixture[str]) -> None:
    assert ctx.rodar("google", "url") != 0
    assert "cliente.json" in capsys.readouterr().err


def test_google_fluxo_completo_nunca_imprime_segredo_g5(
    ctx: Ctx, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    pasta = _cliente(ctx)
    url = _url(ctx, capsys)
    state = parse_qs(urlsplit(url).query)["state"][0]
    verifier = json.loads((pasta / "pendente.json").read_text())["verifier"]
    assert (
        ctx.rodar("google", "codigo", f"http://localhost/?state={state}&code={CODIGO.replace('/', '%2F')}")
        == 0
    )
    cap = capsys.readouterr()
    assert (
        cap.out.strip()
        == "OK: Gmail autorizado (leitura e envio; hoje só leitura é usada) para dona@exemplo.com"
    )
    assert ctx.rodar("google", "status") == 0
    cap2 = capsys.readouterr()
    assert "autorizado: sim" in cap2.out and "dona@exemplo.com" in cap2.out
    assert f"escopos: {ESCOPO_LEITURA} {ESCOPO_ENVIO}" in cap2.out
    tudo = url + cap.out + cap.err + cap2.out + cap2.err + caplog.text
    for arq in (ctx.dados / "audit").glob("*.jsonl"):
        tudo += arq.read_text()
    for segredo in (*SEGREDOS, verifier):
        assert segredo not in tudo
    assert (pasta / "token.json").exists() and not (pasta / "pendente.json").exists()


def test_google_codigo_com_state_errado_recusa_g6(ctx: Ctx, capsys: pytest.CaptureFixture[str]) -> None:
    pasta = _cliente(ctx)
    _url(ctx, capsys)
    rc = ctx.rodar("google", "codigo", f"http://localhost/?state=FORJADO&code={CODIGO.replace('/', '%2F')}")
    assert rc != 0
    cap = capsys.readouterr()
    assert "state" in cap.err and cap.out == ""
    assert not (pasta / "token.json").exists()
    assert ctx.google.chamadas == []


def test_google_codigo_le_stdin_quando_o_argumento_e_hifen(
    ctx: Ctx, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _cliente(ctx)
    url = _url(ctx, capsys)
    state = parse_qs(urlsplit(url).query)["state"][0]
    monkeypatch.setattr("sys.stdin", io.StringIO(f"http://localhost/?state={state}&code={CODIGO}\n"))
    assert ctx.rodar("google", "codigo", "-") == 0
    assert "OK: Gmail autorizado" in capsys.readouterr().out


def test_google_codigo_sem_url_previa_recusa(ctx: Ctx, capsys: pytest.CaptureFixture[str]) -> None:
    _cliente(ctx)
    assert ctx.rodar("google", "codigo", CODIGO) != 0
    assert "url" in capsys.readouterr().err


def test_google_codigo_com_rede_fora_da_rc_1(ctx: Ctx, capsys: pytest.CaptureFixture[str]) -> None:
    _cliente(ctx)
    _url(ctx, capsys)
    ctx.google.erro_rede = True
    assert ctx.rodar("google", "codigo", CODIGO) == 1
    assert "indisponível" in capsys.readouterr().err


def test_google_status_sem_autorizacao(ctx: Ctx, capsys: pytest.CaptureFixture[str]) -> None:
    assert ctx.rodar("google", "status") == 0
    assert "autorizado: não" in capsys.readouterr().out


def test_google_comandos_sao_auditados_sem_segredo(ctx: Ctx, capsys: pytest.CaptureFixture[str]) -> None:
    _cliente(ctx)
    url = _url(ctx, capsys)
    state = parse_qs(urlsplit(url).query)["state"][0]
    ctx.rodar("google", "codigo", f"http://localhost/?state={state}&code={CODIGO}")
    ctx.rodar("google", "status")
    regs = [json.loads(x) for f in (ctx.dados / "audit").glob("*.jsonl") for x in f.read_text().splitlines()]
    assert [r["ferramenta"] for r in regs] == ["cli.google_url", "cli.google_codigo", "cli.google_status"]
    assert ctx.rodar("audit", "verify") == 0


def test_serve_monta_as_ferramentas_de_email(ctx: Ctx) -> None:
    from plataforma_broker.auditoria import Auditoria
    from plataforma_broker.ferramentas_mail import FerramentasMail

    c = cli._Contexto(config_do_ambiente(ctx.env), lambda cfg: ctx.armazem, canonico, transporte=ctx.google)
    assert isinstance(cli._criar_mail(c, Auditoria(ctx.dados), politicas()), FerramentasMail)
