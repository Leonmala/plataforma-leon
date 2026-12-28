from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

import plataforma_broker
from plataforma_broker.verificador.cli import main
from plataforma_broker.verificador.clientes import Resultado
from plataforma_broker.verificador.config import Config
from plataforma_broker.verificador.estado import Estado
from tests.asgi import chamar
from tests.fakes_verificador import HASH_A, PID_A, PID_B, FakeBroker, previa

TOKEN_EVENTOS = "token-eventos-" + "e" * 16


def _env(tmp_path: Path) -> dict[str, str]:
    for nome in ("broker", "postar", "eventos"):
        conteudo = TOKEN_EVENTOS if nome == "eventos" else f"token-{nome}-" + "z" * 20
        (tmp_path / f"{nome}.tok").write_text(conteudo + "\n")
    return {
        "CHIP_JIDS": "5511000000000",
        "GRUPO_APROVACOES": "120363000000000003@g.us",
        "LEON_NUMERO": "5500000000000",
        "LEON_LID": "100000000000001",
        "BROKER_URL": "http://broker:8702",
        "MENSAGEIRO_URL": "http://mensageiro:8801",
        "VERIFICADOR_BROKER_TOKEN_FILE": str(tmp_path / "broker.tok"),
        "VERIFICADOR_POSTAR_TOKEN_FILE": str(tmp_path / "postar.tok"),
        "MENSAGEIRO_EVENTOS_TOKEN_FILE": str(tmp_path / "eventos.tok"),
        "VERIFICADOR_DADOS_DIR": str(tmp_path / "dados"),
    }


# --- serve ----------------------------------------------------------------------------------------
def test_serve_monta_o_app_com_o_token_do_mensageiro(tmp_path: Path) -> None:
    recebido: dict[str, Any] = {}

    def servir_falso(cfg: Config, app: Any) -> int:
        recebido["cfg"], recebido["app"] = cfg, app
        return 0

    assert main(["serve"], env=_env(tmp_path), servir=servir_falso) == 0
    cfg: Config = recebido["cfg"]
    assert cfg.porta == 8800 and cfg.caminho_estado.exists()
    assert (cfg.dados / "audit").is_dir()
    app = recebido["app"]
    sem = asyncio.run(chamar(app, "POST", "/heartbeat", corpo=b"{}"))
    assert sem[0] == 401
    cab = {"Authorization": f"Bearer {TOKEN_EVENTOS}"}
    com = asyncio.run(chamar(app, "POST", "/heartbeat", headers=cab, corpo=b"{}"))
    assert com[0] == 200
    outro = {"Authorization": "Bearer token-broker-" + "z" * 20}
    assert asyncio.run(chamar(app, "POST", "/heartbeat", headers=outro, corpo=b"{}"))[0] == 401


def test_serve_devolve_o_codigo_do_servidor(tmp_path: Path) -> None:
    assert main(["serve"], env=_env(tmp_path), servir=lambda cfg, app: 7) == 7


def test_serve_sem_config_nao_sobe(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env = _env(tmp_path)
    del env["LEON_LID"]

    def nao_chamar(cfg: Config, app: Any) -> int:
        raise AssertionError("não deveria subir")

    assert main(["serve"], env=env, servir=nao_chamar) == 2
    assert "LEON_LID" in capsys.readouterr().err


def test_uso_invalido(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([], env={}) == 2
    assert main(["aprovar"], env={}) == 2
    assert main(["inexistente"], env={}) == 2
    capsys.readouterr()


# --- retomar --------------------------------------------------------------------------------------
def test_retomar_tira_a_pausa(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env = _env(tmp_path)
    dados = Path(env["VERIFICADOR_DADOS_DIR"])
    estado = Estado(dados / "verificador.db")
    estado.pausar("participantes")
    assert main(["retomar"], env=env) == 0
    assert estado.pausa() is None
    assert "participantes" in capsys.readouterr().out
    registros = "".join(p.read_text() for p in (dados / "audit").glob("*.jsonl"))
    assert "verificador.retomar" in registros
    assert main(["retomar"], env=env) == 0
    assert "não estava pausado" in capsys.readouterr().out


def test_retomar_sem_estado(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["retomar"], env={"VERIFICADOR_DADOS_DIR": str(tmp_path / "vazio")}) == 2
    assert "estado não encontrado" in capsys.readouterr().err


# --- aprovar (emergência no host) -----------------------------------------------------------------
class Terminal:
    def __init__(self, respostas: list[str]) -> None:
        self.respostas = respostas
        self.saida: list[str] = []
        self.perguntas: list[str] = []

    def entrada(self, pergunta: str) -> str:
        self.perguntas.append(pergunta)
        return self.respostas.pop(0)

    def mostrar(self, texto: str) -> None:
        self.saida.append(texto)

    @property
    def tudo(self) -> str:
        return "\n".join(self.saida)


def _aprovar(tmp_path: Path, broker: FakeBroker, term: Terminal, pid: str = PID_A, tty: bool = True) -> int:
    return main(
        ["aprovar", pid],
        env={"VERIFICADOR_DADOS_DIR": str(tmp_path)},
        broker=broker,
        entrada=term.entrada,
        saida=term.mostrar,
        tem_tty=lambda: tty,
    )


def test_aprovar_mostra_a_previa_e_executa_com_ok(tmp_path: Path) -> None:
    broker = FakeBroker()
    broker.adicionar(PID_A, HASH_A, previa("pagar *tudo*\x1b[2J"))
    term = Terminal(["ok"])
    assert _aprovar(tmp_path, broker, term) == 0
    assert "pagar *tudo*" in term.tudo and "ref:ab12cd34" in term.tudo and "\x1b" not in term.tudo
    assert "RISCO:" in term.tudo and "PARA:" in term.tudo
    assert [n for n, _ in broker.chamadas] == ["proxima", "apresentada", "aprovar"]
    assert term.tudo.endswith("executada: enviado msg\\_id=ABC")
    assert (tmp_path / "audit").is_dir()


def test_aprovar_funciona_se_ja_estava_apresentada(tmp_path: Path) -> None:
    broker = FakeBroker()
    broker.adicionar(PID_A, HASH_A).estado = "apresentada"
    assert _aprovar(tmp_path, broker, Terminal(["ok"])) == 0
    assert len(broker.chamou("aprovar")) == 1


@pytest.mark.parametrize("resposta", ["", "sim", "talvez", "nao", "ok ok"])
def test_aprovar_so_com_ok_exato(tmp_path: Path, resposta: str) -> None:
    broker = FakeBroker()
    broker.adicionar()
    term = Terminal([resposta])
    assert _aprovar(tmp_path, broker, term) == 1
    assert broker.chamou("aprovar") == [] and broker.chamou("cancelar") == []
    assert "nada foi alterado" in term.tudo


def test_aprovar_sem_tty_nao_faz_nada(tmp_path: Path) -> None:
    broker = FakeBroker()
    broker.adicionar()
    term = Terminal(["ok"])
    assert _aprovar(tmp_path, broker, term, tty=False) == 2
    assert broker.chamadas == [] and term.perguntas == []
    assert "TTY" in term.tudo


def test_aprovar_so_a_proxima_da_fila(tmp_path: Path) -> None:
    broker = FakeBroker()
    broker.adicionar(PID_A, HASH_A)
    broker.adicionar(PID_B, "c" * 64)
    term = Terminal(["ok"])
    assert _aprovar(tmp_path, broker, term, pid=PID_B) == 1
    assert broker.chamou("aprovar") == [] and term.perguntas == []


def test_aprovar_sem_pendentes_ou_broker_fora(tmp_path: Path) -> None:
    broker = FakeBroker()
    term = Terminal([])
    assert _aprovar(tmp_path, broker, term) == 1 and "nada pendente" in term.tudo
    broker.falhar = {"proxima"}
    term = Terminal([])
    assert _aprovar(tmp_path, broker, term) == 1 and "indisponível" in term.tudo


def test_aprovar_previa_malformada(tmp_path: Path) -> None:
    broker = FakeBroker()
    broker.adicionar(p={"texto": 3})
    term = Terminal(["ok"])
    assert _aprovar(tmp_path, broker, term) == 1 and term.perguntas == []


def test_aprovar_execucao_que_falha_devolve_1(tmp_path: Path) -> None:
    broker = FakeBroker(resultado=Resultado("falhou", "destino fora da política"))
    broker.adicionar()
    term = Terminal(["ok"])
    assert _aprovar(tmp_path, broker, term) == 1
    assert "falhou: destino fora da política" in term.tudo


def test_aprovar_erro_do_broker_na_aprovacao(tmp_path: Path) -> None:
    broker = FakeBroker(falhar={"aprovar"})
    broker.adicionar()
    term = Terminal(["ok"])
    assert _aprovar(tmp_path, broker, term) == 1 and "falhou" in term.tudo


def test_aprovar_sem_broker_configurado(tmp_path: Path) -> None:
    term = Terminal(["ok"])
    rc = main(["aprovar", PID_A], env={}, entrada=term.entrada, saida=term.mostrar, tem_tty=lambda: True)
    assert rc == 2 and "BROKER_URL" in term.tudo


def test_modulo_roda_como_python_m_e_aprovar_exige_tty(tmp_path: Path) -> None:
    src = Path(plataforma_broker.__file__).resolve().parent.parent
    ambiente = {**os.environ, "PYTHONPATH": str(src), "VERIFICADOR_DADOS_DIR": str(tmp_path)}
    r = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "plataforma_broker.verificador", "aprovar", PID_A],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=ambiente,
        timeout=60,
        check=False,
    )
    assert r.returncode == 2 and "TTY" in r.stdout
    ajuda = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "plataforma_broker.verificador", "--help"],
        capture_output=True,
        text=True,
        env=ambiente,
        timeout=60,
        check=False,
    )
    assert ajuda.returncode == 0 and "serve" in ajuda.stdout and "retomar" in ajuda.stdout
