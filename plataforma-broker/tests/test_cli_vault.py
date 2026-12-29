"""CLI: config do /admin, montagem no `serve`, `servir` com a porta admin e `vault exportar`."""

from __future__ import annotations

import asyncio
import http.client
import io
import json
import socket
import tarfile
import threading
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from plataforma_broker import cli
from plataforma_broker.admin_api import AplicadorDePoliticas, criar_app_admin
from plataforma_broker.auditoria import Auditoria
from plataforma_broker.cli import Config, config_do_ambiente, servir
from plataforma_broker.ingest_api import criar_app_ingest
from plataforma_broker.mcp_server import criar_app_mcp
from plataforma_broker.politica import PoliticasVigentes
from plataforma_broker.tokens import Tokens
from plataforma_broker.vault import Vault
from tests.asgi import chamar
from tests.fakes import FakeArmazem, armazem_exemplo, canonico
from tests.fakes import politicas_exemplo as politicas

TOKEN_ADMIN = "adm-" + "x" * 36
POLITICA_A = """\
agente: a
ferramentas: [vault_ler]
vault:
  limite_mb: 5
"""
CANARIO = "CANARIO-CLI-VAULT-2e8a"


def _porta() -> int:
    with closing(socket.socket()) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class Ctx:
    def __init__(self, dados: Path) -> None:
        self.dados = dados
        self.armazem = armazem_exemplo()
        self.env = {"DADOS_DIR": str(dados), "DONO_NUMERO": "5500000000000"}
        self.binaria = io.BytesIO()

    def rodar(self, *argv: str) -> int:
        return cli.main(
            list(argv),
            env=self.env,
            abrir_armazem=lambda cfg: self.armazem,
            canonico=canonico,
            saida_binaria=self.binaria,
        )


@pytest.fixture
def ctx(tmp_path: Path) -> Ctx:
    c = Ctx(tmp_path)
    (tmp_path / "politicas").mkdir()
    (tmp_path / "politicas" / "a.yaml").write_text(POLITICA_A)
    return c


# --- config -------------------------------------------------------------------------------------------------
def test_config_padroes_do_admin() -> None:
    c = config_do_ambiente({})
    assert (c.admin_host, c.admin_port) == ("127.0.0.1", 8703) and c.admin_token_file is None


def test_config_do_admin_por_variaveis(tmp_path: Path) -> None:
    c = config_do_ambiente(
        {"ADMIN_HOST": "10.9.0.2", "ADMIN_PORT": "9103", "ADMIN_TOKEN_FILE": str(tmp_path / "t")}
    )
    assert (c.admin_host, c.admin_port, c.admin_token_file) == ("10.9.0.2", 9103, tmp_path / "t")
    for ruim in ("abc", "0", "70000"):
        with pytest.raises(ValueError, match="ADMIN_PORT"):
            config_do_ambiente({"ADMIN_PORT": ruim})
    assert config_do_ambiente({"ADMIN_HOST": "  "}).admin_host == "127.0.0.1"


# --- serve monta (ou não) o /admin ---------------------------------------------------------------------
def _capturar_servir(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    visto: dict[str, Any] = {}

    async def falso(cfg: Config, mcp_app: Any, ing_app: Any, **kw: Any) -> int:
        visto.update(cfg=cfg, mcp=mcp_app, ing=ing_app, **kw)
        return 0

    monkeypatch.setattr(cli, "servir", falso)
    return visto


def test_serve_sem_arquivo_do_token_admin_nao_sobe_o_admin(ctx: Ctx, monkeypatch: pytest.MonkeyPatch) -> None:
    visto = _capturar_servir(monkeypatch)
    assert ctx.rodar("serve") == 0 and visto["admin_app"] is None  # variável ausente
    ctx.env["ADMIN_TOKEN_FILE"] = str(ctx.dados / "nao-existe")
    visto.clear()
    assert ctx.rodar("serve") == 0 and visto["admin_app"] is None  # arquivo inexistente: só não sobe


def test_serve_com_token_admin_curto_nao_sobe(ctx: Ctx, capsys: pytest.CaptureFixture[str]) -> None:
    arq = ctx.dados / "admin.token"
    arq.write_text("curto\n")
    ctx.env["ADMIN_TOKEN_FILE"] = str(arq)
    assert ctx.rodar("serve") != 0
    assert "ADMIN_TOKEN_FILE" in capsys.readouterr().err


def test_serve_com_token_admin_sobe_o_admin_ligado_as_mesmas_politicas_do_mcp(
    ctx: Ctx, monkeypatch: pytest.MonkeyPatch
) -> None:
    arq = ctx.dados / "admin.token"
    arq.write_text(TOKEN_ADMIN + "\n")
    ctx.env["ADMIN_TOKEN_FILE"] = str(arq)
    visto = _capturar_servir(monkeypatch)
    assert ctx.rodar("serve") == 0 and visto["admin_app"] is not None
    assert visto["interno_app"] is None  # sem INTERNO_TOKEN_FILE o /interno segue desligado

    def post(corpo: dict[str, Any], token: str = TOKEN_ADMIN) -> tuple[int, Any]:
        status, _, dados = asyncio.run(
            chamar(
                visto["admin_app"],
                "POST",
                "/admin/aplicar",
                headers={"Authorization": f"Bearer {token}"},
                corpo=json.dumps(corpo).encode(),
            )
        )
        return status, json.loads(dados)

    assert post({"politicas": {}}, token="errado" * 5)[0] == 401
    novo = "agente: novo\nferramentas: [vault_ler]\nvault:\n  limite_mb: 1\n"
    status, corpo = post({"politicas": {"novo": novo}})
    assert status == 200 and corpo["aplicadas"] == ["novo"] and list(corpo["tokens_novos"]) == ["novo"]
    assert sorted(p.name for p in (ctx.dados / "politicas").iterdir()) == [
        "novo.yaml"
    ]  # "a" saiu do conjunto
    # o MCP enxerga a MESMA política viva: "a" (carregada na partida) agora é negado, "novo" passa da porta
    tokens = Tokens(ctx.dados / "tokens.db")
    ta = tokens.emitir("a")
    status_a, _, _ = asyncio.run(
        chamar(visto["mcp"], "POST", "/mcp", headers={"Authorization": f"Bearer {ta}"}, corpo=b"{}")
    )
    assert status_a == 403
    regs = [
        json.loads(x)
        for f in sorted((ctx.dados / "audit").glob("*.jsonl"))
        for x in f.read_text().splitlines()
    ]
    assert regs[-1]["motivo"] == "sem_politica" and TOKEN_ADMIN not in json.dumps(regs)


# --- servir com a porta admin ------------------------------------------------------------------------
def _status(
    porta: int, metodo: str, caminho: str, token: str | None = None, corpo: bytes | None = None
) -> int:
    conn = http.client.HTTPConnection("127.0.0.1", porta, timeout=10)
    cab = {"Authorization": f"Bearer {token}"} if token else {}
    conn.request(metodo, caminho, body=corpo, headers=cab)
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
    cfg: Config, arm: FakeArmazem, admin: bool
) -> tuple[threading.Thread, Callable[[], None], list[int]]:
    tokens, aud = Tokens(cfg.dados / "tokens.db"), Auditoria(cfg.dados)
    vigentes = PoliticasVigentes(politicas())
    mcp_app = criar_app_mcp(arm, tokens, aud, vigentes, canonico=canonico)
    ing_app = criar_app_ingest(arm, tokens, aud)
    adm = (
        criar_app_admin(AplicadorDePoliticas(cfg.dados, vigentes, tokens, aud), aud, TOKEN_ADMIN)
        if admin
        else None
    )
    loop_box: list[asyncio.AbstractEventLoop] = []
    parar_box: list[asyncio.Event] = []
    rc: list[int] = []

    async def _main() -> None:
        parar = asyncio.Event()
        parar_box.append(parar)
        loop_box.append(asyncio.get_running_loop())
        rc.append(await servir(cfg, mcp_app, ing_app, admin_app=adm, parar=parar, instalar_sinais=False))

    t = threading.Thread(target=lambda: asyncio.run(_main()), daemon=True)
    t.start()

    def parar_tudo() -> None:
        while not parar_box:
            time.sleep(0.01)
        loop_box[0].call_soon_threadsafe(parar_box[0].set)
        t.join(30)

    return t, parar_tudo, rc


def test_servir_sobe_o_admin_na_sua_porta_e_so_la(tmp_path: Path) -> None:
    cfg = Config(tmp_path, "127.0.0.1", _porta(), "127.0.0.1", _porta(), None, admin_port=_porta())
    t, parar, rc = _subir(cfg, armazem_exemplo(), admin=True)
    try:
        fim = time.monotonic() + 20
        for porta in (cfg.mcp_port, cfg.ingest_port, cfg.admin_port):
            _esperar_porta(porta, fim)
        corpo = b'{"politicas": {}}'
        assert _status(cfg.admin_port, "POST", "/admin/aplicar", corpo=corpo) == 401
        assert _status(cfg.admin_port, "POST", "/admin/aplicar", "x" * 30, corpo=corpo) == 401
        assert _status(cfg.admin_port, "GET", "/admin/aplicar", TOKEN_ADMIN) == 403
        assert _status(cfg.admin_port, "POST", "/mcp", TOKEN_ADMIN, corpo=corpo) == 403  # só a rota do admin
        # o token do admin não abre as outras portas, e as outras rotas não existem na porta do admin
        assert _status(cfg.mcp_port, "POST", "/admin/aplicar", TOKEN_ADMIN, corpo=corpo) == 401
        assert _status(cfg.ingest_port, "POST", "/admin/aplicar", TOKEN_ADMIN, corpo=corpo) == 401
        assert _status(cfg.admin_port, "POST", "/admin/aplicar", TOKEN_ADMIN, corpo=corpo) == 200
    finally:
        parar()
    assert not t.is_alive() and rc == [0]


def test_servir_sem_admin_nao_abre_a_porta(tmp_path: Path) -> None:
    cfg = Config(tmp_path, "127.0.0.1", _porta(), "127.0.0.1", _porta(), None, admin_port=_porta())
    t, parar, rc = _subir(cfg, armazem_exemplo(), admin=False)
    try:
        fim = time.monotonic() + 20
        _esperar_porta(cfg.mcp_port, fim)
        _esperar_porta(cfg.ingest_port, fim)
        with closing(socket.socket()) as s:
            assert s.connect_ex(("127.0.0.1", cfg.admin_port)) != 0
    finally:
        parar()
    assert not t.is_alive() and rc == [0]


def test_servir_porta_do_admin_ocupada_sai_com_erro(tmp_path: Path) -> None:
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
            admin_port=int(ocupada.getsockname()[1]),
        )
        tokens, aud = Tokens(tmp_path / "tokens.db"), Auditoria(tmp_path)
        vigentes = PoliticasVigentes()
        arm = armazem_exemplo()
        rc = asyncio.run(
            asyncio.wait_for(
                servir(
                    cfg,
                    criar_app_mcp(arm, tokens, aud, vigentes, canonico=canonico),
                    criar_app_ingest(arm, tokens, aud),
                    admin_app=criar_app_admin(
                        AplicadorDePoliticas(tmp_path, vigentes, tokens, aud), aud, TOKEN_ADMIN
                    ),
                    instalar_sinais=False,
                ),
                60,
            )
        )
    assert rc != 0


# --- vault exportar ----------------------------------------------------------------------------------
def _tar(bruto: bytes) -> dict[str, bytes]:
    saida: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(bruto), mode="r:") as tar:
        for membro in tar.getmembers():
            arquivo = tar.extractfile(membro)
            assert arquivo is not None
            saida[membro.name] = arquivo.read()
    return saida


def test_vault_exportar_escreve_o_tar_do_agente_no_stdout_e_audita(
    ctx: Ctx, capsys: pytest.CaptureFixture[str]
) -> None:
    v = Vault(ctx.dados / "vault")
    v.escrever("a", "notas/ideias.md", f"dado {CANARIO}".encode(), "substituir", 10**6)
    v.escrever("b", "alheio.md", b"de outro agente", "substituir", 10**6)
    assert ctx.rodar("vault", "exportar", "a") == 0
    assert _tar(ctx.binaria.getvalue()) == {"a/notas/ideias.md": f"dado {CANARIO}".encode()}
    saida = capsys.readouterr()
    assert saida.out == "" and "1 arquivo" in saida.err  # nada de texto no stdout: ele é o tar
    bruto = "".join(f.read_text() for f in (ctx.dados / "audit").glob("*.jsonl"))
    assert "cli.vault_exportar:a" in bruto and CANARIO not in bruto and "ideias" not in bruto
    assert Auditoria(ctx.dados).verify().ok


def test_vault_exportar_agente_sem_vault_ou_nome_ruim(ctx: Ctx, capsys: pytest.CaptureFixture[str]) -> None:
    assert ctx.rodar("vault", "exportar", "fantasma") == 1
    assert "sem vault" in capsys.readouterr().err and ctx.binaria.getvalue() == b""
    for ruim in ("../a", "A", "a/b", "a b"):
        assert ctx.rodar("vault", "exportar", ruim) == cli.RC_USO
    assert ctx.binaria.getvalue() == b""
    assert ctx.rodar("vault") != 0 and ctx.rodar("vault", "exportar") != 0


def test_vault_exportar_nao_segue_link_simbolico_plantado(ctx: Ctx, tmp_path: Path) -> None:
    v = Vault(ctx.dados / "vault")
    v.escrever("a", "ok.md", b"1", "substituir", 10**6)
    fora = tmp_path / "fora"
    fora.mkdir()
    (fora / "segredo.md").write_bytes(b"SEGREDO-FORA")
    (ctx.dados / "vault" / "a" / "link.md").symlink_to(fora / "segredo.md")
    (ctx.dados / "vault" / "a" / "pasta").symlink_to(fora)
    assert ctx.rodar("vault", "exportar", "a") == 0
    assert _tar(ctx.binaria.getvalue()) == {"a/ok.md": b"1"}
