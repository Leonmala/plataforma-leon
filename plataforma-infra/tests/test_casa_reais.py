"""Testes das implementações reais do gestor: subprocess, git (de verdade, local), broker HTTP, sonda."""

import importlib
import json
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from casa_falsos import CANARIO, SHA_A, ExecutorFalso

from casa_agentes.reais import (
    AplicadorEmbutido,
    BrokerHttp,
    ExecutorReal,
    GitReal,
    RelogioReal,
    SondaGatewayArquivo,
    ValidadorEmbutido,
    origem_fora_do_clone,
)
from casa_agentes.tipos import (
    BrokerIndisponivel,
    BrokerNegado,
    BrokerRecusou,
    ErroGestor,
    ErroGit,
    Resultado,
)

TOKEN = "A" * 40
modulo_validar = importlib.import_module("casa_agentes.validar")


# --- ExecutorReal
def test_executor_captura_saida_e_rc() -> None:
    r = ExecutorReal().executar([sys.executable, "-c", "import sys; print('ola'); sys.exit(3)"], 20)
    assert r.rc == 3 and "ola" in r.saida


def test_executor_estouro_de_tempo_e_124_e_comando_ausente_127() -> None:
    assert ExecutorReal().executar([sys.executable, "-c", "import time; time.sleep(30)"], 0.5).rc == 124
    assert ExecutorReal().executar(["/nao/existe/comando"], 5).rc == 127


def test_executor_trunca_a_saida_e_nao_herda_stdin() -> None:
    r = ExecutorReal().executar(
        [sys.executable, "-c", "import sys; print('x' * 500000); print(sys.stdin.read() == '')"], 20
    )
    assert len(r.saida) < 140_000 and r.rc == 0


def test_executor_usa_o_ambiente_dado() -> None:
    exe = ExecutorReal({"SO_ESTA": "valor-1", "PATH": os.environ["PATH"]})
    r = exe.executar(
        [sys.executable, "-c", "import os; print(os.environ.get('SO_ESTA'), 'HOME' in os.environ)"], 20
    )
    assert r.saida.split() == ["valor-1", "False"]


def test_relogio_real_anda() -> None:
    rel = RelogioReal()
    a = rel.monotonico()
    rel.dormir(0.01)
    assert rel.monotonico() > a and rel.agora() > 1_700_000_000


# --- GitReal com executor falso (comandos montados)
def test_git_recusa_url_que_nao_e_https(tmp_path: Path) -> None:
    for url in ("http://x/y.git", "file:///tmp/x", "git@github.com:a/b.git", "ssh://x/y"):
        with pytest.raises(ErroGit):
            GitReal(url, tmp_path, "main", ExecutorFalso())


def test_git_comandos_fixos_com_protocolos_e_hooks_travados(tmp_path: Path) -> None:
    exe = ExecutorFalso()
    exe.resposta = lambda cmd: Resultado(0, SHA_A + "\n" if "rev-parse" in cmd else "")
    git = GitReal("https://github.com/Leonmala/plataforma-leon.git", tmp_path / "c", "main", exe)
    assert git.buscar() == SHA_A
    git.trazer(SHA_A)
    cmds = [c for c, _ in exe.chamadas]
    for cmd in cmds:
        assert cmd[0] == "git" and "protocol.allow=never" in cmd and "core.hooksPath=/dev/null" in cmd
        assert "core.symlinks=false" in cmd and not any(a.startswith("--upload-pack") for a in cmd)
    fetch = next(c for c in cmds if "fetch" in c)
    assert fetch[-3:] == ["--", "https://github.com/Leonmala/plataforma-leon.git", "main"]
    assert "--no-recurse-submodules" in fetch and "--depth" in fetch
    assert any("checkout" in c and "--detach" in c and SHA_A in c for c in cmds)
    assert any("clean" in c and "-ffdxq" in c for c in cmds)


@pytest.mark.parametrize("saida", ["", "lixo", "a" * 39, "A" * 40, f"x{SHA_A}"])
def test_git_rev_parse_malformado_e_erro(tmp_path: Path, saida: str) -> None:
    exe = ExecutorFalso()
    exe.resposta = lambda cmd: Resultado(0, saida if "rev-parse" in cmd else "")
    with pytest.raises(ErroGit):
        GitReal("https://h/r.git", tmp_path, "main", exe).buscar()


def test_git_fetch_que_falha_e_erro_sem_texto(tmp_path: Path) -> None:
    exe = ExecutorFalso()
    exe.resposta = lambda cmd: Resultado(128 if "fetch" in cmd else 0, CANARIO)
    with pytest.raises(ErroGit) as e:
        GitReal("https://h/r.git", tmp_path, "main", exe).buscar()
    assert CANARIO not in str(e.value)


@pytest.mark.parametrize("commit", ["", "main", "--upload-pack=x", SHA_A[:-1], SHA_A + "0"])
def test_git_trazer_so_aceita_sha_completo(tmp_path: Path, commit: str) -> None:
    exe = ExecutorFalso()
    with pytest.raises(ErroGit):
        GitReal("https://h/r.git", tmp_path, "main", exe).trazer(commit)
    assert exe.chamadas == []


# --- GitReal com git de verdade (repositório local; a URL https é trocada por file:// só no teste)
class ExecutorGitLocal:
    """Roda o git real, trocando a URL https pelo repositório local e liberando só o protocolo file."""

    def __init__(self, origem: Path) -> None:
        self.origem = origem
        self.real = ExecutorReal(
            {
                "PATH": os.environ["PATH"],
                "GIT_CONFIG_GLOBAL": "/dev/null",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_TERMINAL_PROMPT": "0",
            }
        )

    def executar(self, cmd: Sequence[str], timeout: float, /) -> Resultado:
        novo: list[str] = []
        pular = False
        for i, parte in enumerate(cmd):
            if pular:
                pular = False
                continue
            if parte == "-c" and cmd[i + 1].startswith("protocol."):
                pular = True
                continue
            novo.append("file://" + str(self.origem) if parte.startswith("https://") else parte)
        novo[1:1] = ["-c", "protocol.file.allow=always"]
        return self.real.executar(novo, timeout)


def _git(pasta: Path, *args: str) -> str:
    env = {
        "PATH": os.environ["PATH"],
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
    }
    r = subprocess.run(["git", "-C", str(pasta), *args], capture_output=True, text=True, env=env, check=True)
    return r.stdout.strip()


@pytest.fixture
def origem(tmp_path: Path) -> Path:
    assert shutil.which("git"), "o teste do git real precisa do git instalado"
    pasta = tmp_path / "origem"
    pasta.mkdir()
    _git(pasta, "init", "-q", "-b", "main")
    (pasta / "a.txt").write_text("um\n")
    _git(pasta, "add", "-A")
    _git(pasta, "commit", "-q", "-m", "1")
    return pasta


def test_git_real_busca_traz_e_acompanha_o_main(tmp_path: Path, origem: Path) -> None:
    clone = tmp_path / "clone"
    git = GitReal("https://github.com/x/y.git", clone, "main", ExecutorGitLocal(origem))
    c1 = git.buscar()
    assert c1 == _git(origem, "rev-parse", "HEAD")
    git.trazer(c1)
    assert (clone / "a.txt").read_text() == "um\n"
    (origem / "a.txt").write_text("dois\n")
    _git(origem, "commit", "-q", "-am", "2")
    c2 = git.buscar()
    assert c2 != c1 and c2 == _git(origem, "rev-parse", "HEAD")
    git.trazer(c2)
    assert (clone / "a.txt").read_text() == "dois\n"


def test_git_real_limpa_lixo_e_nao_cria_link_simbolico(tmp_path: Path, origem: Path) -> None:
    (origem / "link").symlink_to("/etc/passwd")
    _git(origem, "add", "-A")
    _git(origem, "commit", "-q", "-m", "link")
    clone = tmp_path / "clone"
    git = GitReal("https://github.com/x/y.git", clone, "main", ExecutorGitLocal(origem))
    commit = git.buscar()
    git.trazer(commit)
    assert (clone / "link").is_file() and not (clone / "link").is_symlink()
    (clone / "sobra.txt").write_text("lixo")
    (clone / "a.txt").write_text("alterado")
    git.trazer(commit)
    assert not (clone / "sobra.txt").exists() and (clone / "a.txt").read_text() == "um\n"


def test_git_real_commit_inexistente_e_erro(tmp_path: Path, origem: Path) -> None:
    git = GitReal("https://github.com/x/y.git", tmp_path / "clone", "main", ExecutorGitLocal(origem))
    git.buscar()
    with pytest.raises(ErroGit):
        git.trazer("f" * 40)


# --- BrokerHttp
class Servidor:
    def __init__(self, tratador: type[BaseHTTPRequestHandler]) -> None:
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), tratador)
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.srv.server_address[1]}"

    def parar(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


def _servidor(
    codigo: int = 200, corpo: bytes = b"", cabecalhos: dict[str, str] | None = None
) -> tuple[Servidor, list[dict[str, Any]]]:
    vistos: list[dict[str, Any]] = []

    class T(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            n = int(self.headers.get("Content-Length", "0"))
            vistos.append(
                {
                    "path": self.path,
                    "auth": self.headers.get("Authorization"),
                    "tipo": self.headers.get("Content-Type"),
                    "corpo": json.loads(self.rfile.read(n)),
                }
            )
            self.send_response(codigo)
            for k, v in (cabecalhos or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    return Servidor(T), vistos


@pytest.fixture
def token_arq(tmp_path: Path) -> Path:
    arq = tmp_path / "admin-token"
    arq.write_text(TOKEN + "\n")
    return arq


@pytest.fixture
def servidores() -> Iterator[list[Servidor]]:
    lista: list[Servidor] = []
    yield lista
    for s in lista:
        s.parar()


def test_broker_envia_politicas_com_bearer_e_le_a_resposta(
    token_arq: Path, servidores: list[Servidor]
) -> None:
    corpo = json.dumps(
        {"aplicadas": ["mkt-powerdente"], "tokens_novos": {"mkt-powerdente": "T" * 43}}
    ).encode()
    srv, vistos = _servidor(200, corpo)
    servidores.append(srv)
    r = BrokerHttp(srv.url, token_arq).aplicar({"mkt-powerdente": "agente: x\n"})
    assert r.aplicadas == ["mkt-powerdente"] and r.tokens_novos == {"mkt-powerdente": "T" * 43}
    assert vistos == [
        {
            "path": "/admin/aplicar",
            "auth": f"Bearer {TOKEN}",
            "tipo": "application/json",
            "corpo": {"politicas": {"mkt-powerdente": "agente: x\n"}},
        }
    ]
    assert "T" * 43 not in repr(r), "token novo não aparece no repr"


@pytest.mark.parametrize(
    ("codigo", "esperado"),
    [
        (400, BrokerRecusou),
        (409, BrokerRecusou),
        (422, BrokerRecusou),
        (401, BrokerNegado),
        (403, BrokerNegado),
        (500, BrokerIndisponivel),
        (503, BrokerIndisponivel),
        (404, BrokerIndisponivel),
    ],
)
def test_broker_codigos_http_viram_erros_do_gestor(
    token_arq: Path, servidores: list[Servidor], codigo: int, esperado: type[ErroGestor]
) -> None:
    srv, _ = _servidor(codigo, json.dumps({"erro": CANARIO}).encode())
    servidores.append(srv)
    with pytest.raises(esperado) as e:
        BrokerHttp(srv.url, token_arq).aplicar({"a-b": "x"})
    assert CANARIO not in str(e.value) and CANARIO not in repr(e.value)


def test_broker_recusa_e_definitiva_e_indisponivel_e_transitorio() -> None:
    assert BrokerRecusou().transitorio is False and BrokerIndisponivel().transitorio is True


@pytest.mark.parametrize(
    "corpo",
    [
        b"nao e json",
        b"[]",
        b'{"aplicadas": 3}',
        b'{"aplicadas": [], "tokens_novos": []}',
        b'{"aplicadas": [1]}',
        b'{"aplicadas": [], "tokens_novos": {"a": 1}}',
        b"x" * (1024 * 1024 + 10),
    ],
)
def test_broker_resposta_malformada_e_indisponivel(
    token_arq: Path, servidores: list[Servidor], corpo: bytes
) -> None:
    srv, _ = _servidor(200, corpo)
    servidores.append(srv)
    with pytest.raises(BrokerIndisponivel):
        BrokerHttp(srv.url, token_arq).aplicar({"a-b": "x"})


def test_broker_nao_segue_redirecionamento(token_arq: Path, servidores: list[Servidor]) -> None:
    alvo, vistos_alvo = _servidor(200, b'{"aplicadas": []}')
    servidores.append(alvo)
    srv, _ = _servidor(307, b"", {"Location": alvo.url + "/roubo"})
    servidores.append(srv)
    with pytest.raises(ErroGestor):
        BrokerHttp(srv.url, token_arq).aplicar({"a-b": "x"})
    assert vistos_alvo == [], "o token de admin não pode ir para outro destino"


def test_broker_ignora_proxy_do_ambiente(
    token_arq: Path, servidores: list[Servidor], monkeypatch: pytest.MonkeyPatch
) -> None:
    srv, vistos = _servidor(200, b'{"aplicadas": []}')
    servidores.append(srv)
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    BrokerHttp(srv.url, token_arq).aplicar({"a-b": "x"})
    assert len(vistos) == 1


def test_broker_fora_do_ar_e_indisponivel(token_arq: Path) -> None:
    with pytest.raises(BrokerIndisponivel):
        BrokerHttp("http://127.0.0.1:9", token_arq, timeout=2).aplicar({"a-b": "x"})


def test_broker_sem_token_ou_url_nao_http(tmp_path: Path, token_arq: Path) -> None:
    with pytest.raises(BrokerNegado):
        BrokerHttp("http://127.0.0.1:9", tmp_path / "nao-existe").aplicar({})
    vazio = tmp_path / "vazio"
    vazio.write_text("\n")
    with pytest.raises(BrokerNegado):
        BrokerHttp("http://127.0.0.1:9", vazio).aplicar({})
    with pytest.raises(BrokerIndisponivel):
        BrokerHttp("https://broker:8703", token_arq)


# --- embutidos: o validador e o aplicador nunca vêm do clone
def test_origem_fora_do_clone(tmp_path: Path) -> None:
    arquivo = Path(modulo_validar.__file__ or "")
    assert origem_fora_do_clone(modulo_validar, tmp_path / "clone") is True
    assert origem_fora_do_clone(modulo_validar, arquivo.parent) is False
    assert origem_fora_do_clone(modulo_validar, arquivo.parent.parent) is False


def test_validador_embutido_chama_o_modulo_instalado(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    chamados: list[Path] = []

    def falso(raiz: Path) -> list[str]:
        chamados.append(raiz)
        return ["soul_grande"]

    monkeypatch.setattr(modulo_validar, "validar", falso)
    assert ValidadorEmbutido(tmp_path / "clone").validar(tmp_path / "clone") == ["soul_grande"]
    assert chamados == [tmp_path / "clone"]


def test_validador_embutido_aceita_erros_como_objetos_com_codigo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    @dataclass(frozen=True)
    class Erro:
        codigo: str
        onde: str

    monkeypatch.setattr(modulo_validar, "validar", lambda _raiz: [Erro("toolset_proibido", f"x {CANARIO}")])
    assert ValidadorEmbutido(tmp_path / "clone").validar(tmp_path) == ["toolset_proibido"]


def test_aplicador_embutido_converte_o_resultado_da_peca_1_em_dict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    @dataclass(frozen=True)
    class ResAgente:
        nome: str
        ok: bool
        erro_curto: str
        ativo: bool
        avisos: tuple[str, ...] = ()

    @dataclass(frozen=True)
    class Res:
        commit: str
        quando: str
        agentes: tuple[ResAgente, ...]

    modulo_aplicar = importlib.import_module("casa_agentes.aplicar")
    chamadas: list[tuple[Path, ...]] = []

    def falso(*args: Path) -> Res:
        chamadas.append(args)
        return Res("c", "q", (ResAgente("mkt-powerdente", True, "", True, ("telegram_sem_token",)),))

    monkeypatch.setattr(modulo_aplicar, "aplicar", falso)
    r = AplicadorEmbutido(tmp_path / "clone").aplicar(
        tmp_path / "r", tmp_path / "c", tmp_path / "e", tmp_path / "s"
    )
    assert r["agentes"] == [
        {
            "nome": "mkt-powerdente",
            "ok": True,
            "erro_curto": "",
            "ativo": True,
            "avisos": ["telegram_sem_token"],
        }
    ]
    assert chamadas == [(tmp_path / "r", tmp_path / "c", tmp_path / "e", tmp_path / "s")]


def test_aplicador_embutido_aceita_dict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    modulo_aplicar = importlib.import_module("casa_agentes.aplicar")
    monkeypatch.setattr(modulo_aplicar, "aplicar", lambda *_a: {"agentes": []})
    assert AplicadorEmbutido(tmp_path / "clone").aplicar(tmp_path, tmp_path, tmp_path, tmp_path) == {
        "agentes": []
    }


def test_validador_embutido_recusa_modulo_que_veio_do_clone() -> None:
    clone = Path(modulo_validar.__file__ or "").parent  # simula: o pacote estar DENTRO do clone
    with pytest.raises(ErroGestor) as e:
        ValidadorEmbutido(clone).validar(clone)
    assert e.value.codigo == "validador_indisponivel"


def test_aplicador_embutido_recusa_modulo_que_veio_do_clone(tmp_path: Path) -> None:
    clone = Path(modulo_validar.__file__ or "").parent
    with pytest.raises(ErroGestor) as e:
        AplicadorEmbutido(clone).aplicar(clone, tmp_path, tmp_path, tmp_path)
    assert e.value.codigo == "aplicar_falhou"


# --- sonda do gateway
@pytest.mark.parametrize(
    ("conteudo", "esperado"),
    [
        ('{"gateway_state": "running"}', True),
        ('{"gateway_state": "degraded"}', True),
        ('{"gateway_state": "startup_failed"}', False),
        ('{"gateway_state": "stopped"}', False),
        ("[]", False),
        ("nao e json", False),
        ("{}", False),
    ],
)
def test_sonda_le_so_o_campo_de_estado(tmp_path: Path, conteudo: str, esperado: bool) -> None:
    (tmp_path / "gateway_state.json").write_text(conteudo)
    assert SondaGatewayArquivo(tmp_path).rodando() is esperado


def test_sonda_sem_arquivo_e_falso(tmp_path: Path) -> None:
    assert SondaGatewayArquivo(tmp_path).rodando() is False
