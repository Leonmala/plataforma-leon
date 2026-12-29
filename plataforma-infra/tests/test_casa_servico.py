"""Testes do ambiente da casa, do estado persistido, da config do gestor e do `python -m casa_agentes`."""

import json
import os
import socket
import stat
from pathlib import Path
from typing import Any

import pytest
import yaml

from casa_agentes import __main__ as entrada
from casa_agentes import ambiente, saude, servico
from casa_agentes.estado import RepositorioEstado, escrever_atomico
from casa_agentes.gestor import Gestor

BASE_ENV = {
    "CASA_STATUS_HOST": "10.231.10.9",
    "BROKER_ADMIN_URL": "http://10.231.13.2:8703",
    "CASA_STATUS_TOKEN_FILE": "/seg/status-token",
}


# --- ambiente da casa
def test_ambiente_aponta_o_hermes_para_a_casa_sem_alterar_o_resto(tmp_path: Path) -> None:
    base = {"PATH": "/bin", "OUTRA": "x", ambiente.NOME_VAR_HOME: "/volume/da/marina"}
    env = ambiente.ambiente_hermes(tmp_path, base)
    assert env[ambiente.NOME_VAR_HOME] == str(tmp_path)
    assert env[ambiente.NOME_VAR_RAIZ_SEGURA] == str(tmp_path)
    assert env["PATH"] == "/bin" and env["OUTRA"] == "x"
    assert base[ambiente.NOME_VAR_HOME] == "/volume/da/marina", "não altera o dicionário de entrada"


def test_casa_dir_padrao_e_do_ambiente() -> None:
    assert ambiente.casa_dir({}) == Path("/casa")
    assert ambiente.casa_dir({"CASA_DIR": "/outra"}) == Path("/outra")


def test_config_raiz_liga_o_multiplex_preservando_o_resto(tmp_path: Path) -> None:
    (tmp_path / "config.yaml").write_text("model:\n  default: x\ngateway:\n  porta: 1\n")
    assert ambiente.garantir_config_raiz(tmp_path) is True
    dados = yaml.safe_load((tmp_path / "config.yaml").read_text())
    assert dados == {"model": {"default": "x"}, "gateway": {"porta": 1, "multiplex_profiles": True}}


def test_config_raiz_e_criada_e_idempotente(tmp_path: Path) -> None:
    casa = tmp_path / "casa-nova"
    assert ambiente.garantir_config_raiz(casa) is True
    antes = (casa / "config.yaml").read_text()
    assert ambiente.garantir_config_raiz(casa) is False
    assert (casa / "config.yaml").read_text() == antes
    assert yaml.safe_load(antes) == {"gateway": {"multiplex_profiles": True}}
    assert not list(casa.glob("*.novo"))


@pytest.mark.parametrize("lixo", ["- a\n- b\n", "gateway: texto\n", "", "gateway: [1]\n"])
def test_config_raiz_com_conteudo_estranho_e_corrigida(tmp_path: Path, lixo: str) -> None:
    (tmp_path / "config.yaml").write_text(lixo)
    ambiente.garantir_config_raiz(tmp_path)
    dados = yaml.safe_load((tmp_path / "config.yaml").read_text())
    assert dados["gateway"]["multiplex_profiles"] is True


def test_lancar_gateway_substitui_o_processo_por_hermes_gateway_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chamadas: list[tuple[str, list[str], dict[str, str]]] = []

    def falso(arquivo: str, args: list[str], env: dict[str, str]) -> None:
        chamadas.append((arquivo, args, env))

    monkeypatch.setattr(os, "execvpe", falso)
    ambiente.lancar_gateway({"CASA_DIR": str(tmp_path), "PATH": "/bin"})
    assert len(chamadas) == 1
    arquivo, args, env = chamadas[0]
    assert (arquivo, args) == ("hermes", ["hermes", "gateway", "run"])
    assert env[ambiente.NOME_VAR_HOME] == str(tmp_path)
    assert yaml.safe_load((tmp_path / "config.yaml").read_text())["gateway"]["multiplex_profiles"] is True


# --- estado
def test_estado_inicial_e_roundtrip(tmp_path: Path) -> None:
    repo = RepositorioEstado(tmp_path / "estado")
    est = repo.carregar()
    assert est["commit_aplicado"] is None and est["agentes"] == []
    est["commit_aplicado"] = "a" * 40
    repo.salvar(est)
    assert repo.carregar()["commit_aplicado"] == "a" * 40
    assert stat.S_IMODE(repo.arquivo.stat().st_mode) == 0o600


@pytest.mark.parametrize("conteudo", ["", "nao e json", "[1,2]", '"texto"'])
def test_estado_corrompido_volta_ao_inicial(tmp_path: Path, conteudo: str) -> None:
    repo = RepositorioEstado(tmp_path)
    repo.arquivo.write_text(conteudo)
    assert repo.carregar()["commit_aplicado"] is None


def test_estado_ignora_chaves_desconhecidas(tmp_path: Path) -> None:
    repo = RepositorioEstado(tmp_path)
    repo.arquivo.write_text(json.dumps({"commit_aplicado": "b" * 40, "intruso": "x"}))
    est = repo.carregar()
    assert est["commit_aplicado"] == "b" * 40 and "intruso" not in est


def test_escrita_atomica_nao_segue_link_simbolico_nem_deixa_temporario(tmp_path: Path) -> None:
    alvo = tmp_path / "alvo-sensivel"
    alvo.write_text("original")
    (tmp_path / "x.novo").symlink_to(alvo)
    escrever_atomico(tmp_path / "x", "novo", 0o600)
    assert alvo.read_text() == "original"
    assert (tmp_path / "x").read_text() == "novo" and not (tmp_path / "x.novo").exists()


def test_escrita_atomica_cria_pastas_e_respeita_o_modo(tmp_path: Path) -> None:
    arq = tmp_path / "a" / "b" / "token"
    escrever_atomico(arq, "t", 0o600)
    assert stat.S_IMODE(arq.stat().st_mode) == 0o600


# --- configuração do gestor
def test_config_do_ambiente_com_padroes() -> None:
    cfg = servico.ler_config(BASE_ENV)
    assert cfg.repo_url == "https://github.com/Leonmala/plataforma-leon.git" and cfg.branch == "main"
    assert cfg.status_porta == 8710 and cfg.intervalo_s == 300 and cfg.espera_reconcile_s == 45
    assert cfg.caminhos.casa == Path("/casa") and cfg.caminhos.segredos == Path("/dados/segredos")
    assert cfg.broker_token_arquivo == Path("/dados/segredos/admin-token")


def test_config_aceita_sobrescritas() -> None:
    env = {**BASE_ENV, "CASA_INTERVALO_S": "60", "CASA_STATUS_PORT": "9000", "CASA_BRANCH": "dev"}
    cfg = servico.ler_config(env)
    assert (cfg.intervalo_s, cfg.status_porta, cfg.branch) == (60, 9000, "dev")


@pytest.mark.parametrize(
    ("chave", "valor", "variavel"),
    [
        ("CASA_STATUS_HOST", "", "CASA_STATUS_HOST"),
        ("CASA_STATUS_HOST", "0.0.0.0", "CASA_STATUS_HOST"),  # noqa: S104
        ("BROKER_ADMIN_URL", "", "BROKER_ADMIN_URL"),
        ("CASA_STATUS_TOKEN_FILE", "", "CASA_STATUS_TOKEN_FILE"),
        ("CASA_INTERVALO_S", "abc", "CASA_INTERVALO_S"),
        ("CASA_INTERVALO_S", "0", "CASA_INTERVALO_S"),
        ("CASA_STATUS_PORT", "70000", "CASA_STATUS_PORT"),
    ],
)
def test_config_invalida_diz_so_o_nome_da_variavel(chave: str, valor: str, variavel: str) -> None:
    with pytest.raises(servico.ConfigInvalida) as e:
        servico.ler_config({**BASE_ENV, chave: valor})
    assert str(e.value) == variavel


def test_principal_com_config_ruim_sai_com_2_sem_mostrar_valores(capsys: pytest.CaptureFixture[str]) -> None:
    rc = servico.principal([], {"CASA_STATUS_HOST": "0.0.0.0"})  # noqa: S104
    err = capsys.readouterr().err
    assert rc == 2 and "CASA_STATUS_HOST" in err and "0.0.0.0" not in err  # noqa: S104


def test_principal_recusa_argumentos(capsys: pytest.CaptureFixture[str]) -> None:
    assert servico.principal(["extra"], BASE_ENV) == 2
    assert "uso:" in capsys.readouterr().err


def test_montar_liga_tudo_e_a_fumaca_nao_recebe_proxy(tmp_path: Path) -> None:
    env = {
        **BASE_ENV,
        "CASA_DIR": str(tmp_path / "casa"),
        "CASA_SEGREDOS_DIR": str(tmp_path / "seg"),
        "CASA_CLONE_DIR": str(tmp_path / "clone"),
        "CASA_ESTADO_DIR": str(tmp_path / "estado"),
        "HTTPS_PROXY": "http://egress-proxy:3128",
        "PATH": "/bin",
    }
    cfg = servico.ler_config(env)
    gestor = servico.montar(cfg, env)
    assert isinstance(gestor, Gestor)
    deps: Any = gestor.d
    assert "HTTPS_PROXY" in deps.git._executor._env, "o git sai pelo proxy"
    assert not {k for k in deps.executor._env if k.lower().endswith("_proxy")}, "a fumaça não tem proxy"
    assert deps.executor._env[ambiente.NOME_VAR_HOME] == str(tmp_path / "casa")


# --- python -m casa_agentes
def test_main_sem_comando_ou_comando_desconhecido(capsys: pytest.CaptureFixture[str]) -> None:
    assert entrada.main([]) == 2 and entrada.main(["apagar-tudo"]) == 2
    assert entrada.main(["gateway", "extra"]) == 2
    assert "uso:" in capsys.readouterr().err


def test_main_saude_usa_o_codigo_de_saida(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CASA_DIR", str(tmp_path))
    assert entrada.main(["saude", "gateway"]) == 1, "sem estado do gateway: não saudável"
    (tmp_path / "gateway_state.json").write_text('{"gateway_state": "running"}')
    assert entrada.main(["saude", "gateway"]) == 0
    assert entrada.main(["saude", "outro"]) == 1
    assert entrada.main(["saude"]) == 2


def test_saude_do_gestor_depende_da_porta_do_status() -> None:
    servidor = socket.socket()
    servidor.bind(("127.0.0.1", 0))
    servidor.listen(1)
    porta = servidor.getsockname()[1]
    try:
        assert saude.saudavel("gestor", {"CASA_STATUS_HOST": "127.0.0.1", "CASA_STATUS_PORT": str(porta)})
    finally:
        servidor.close()
    assert not saude.saudavel("gestor", {"CASA_STATUS_HOST": "127.0.0.1", "CASA_STATUS_PORT": str(porta)})
    assert not saude.saudavel("gestor", {"CASA_STATUS_PORT": "abc", "CASA_STATUS_HOST": "127.0.0.1"})
    assert not saude.saudavel("gestor", {})


def test_main_despacha_gestor_e_gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    vistos: list[Any] = []

    def falso_gestor(argv: list[str]) -> int:
        vistos.append(("gestor", argv))
        return 0

    def falso_gateway() -> int:
        vistos.append("gateway")
        return 0

    monkeypatch.setattr(servico, "principal", falso_gestor)
    monkeypatch.setattr(ambiente, "lancar_gateway", falso_gateway)
    assert entrada.main(["gestor"]) == 0 and entrada.main(["gateway"]) == 0
    assert vistos == [("gestor", []), "gateway"]
