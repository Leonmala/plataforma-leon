from __future__ import annotations

import stat
from pathlib import Path

import pytest

from plataforma_broker.verificador.config import (
    ConfigInvalida,
    config_broker,
    config_do_ambiente,
)
from plataforma_broker.verificador.estado import ATIVA, Apresentacao, Estado


def _ap(pid: str = "p1", ids: tuple[str, ...] = ("M1", "M2")) -> Apresentacao:
    return Apresentacao(pending_id=pid, snapshot_hash="a" * 64, ids=ids, apresentada_em=100.0)


# --- estado ---------------------------------------------------------------------------------------
def test_estado_cria_arquivo_0600_e_persiste(tmp_path: Path) -> None:
    caminho = tmp_path / "sub" / "v.db"
    e = Estado(caminho)
    assert stat.S_IMODE(caminho.stat().st_mode) == 0o600
    assert e.apresentacao() is None
    e.salvar_apresentacao(_ap())
    reaberto = Estado(caminho).apresentacao()
    assert reaberto == _ap()
    assert reaberto is not None and reaberto.hash8 == "aaaaaaaa" and reaberto.status == ATIVA


def test_contador_de_invalidas_e_expiracao(tmp_path: Path) -> None:
    e = Estado(tmp_path / "v.db")
    e.salvar_apresentacao(_ap())
    assert [e.contar_invalida("p1") for _ in range(3)] == [1, 2, 3]
    assert e.contar_invalida("outro") == 3  # pendente que não é a atual não altera o contador
    e.marcar_expirada("p1")
    a = e.apresentacao()
    assert a is not None and a.status == "expirada" and a.invalidas == 3


def test_nova_apresentacao_substitui_a_anterior(tmp_path: Path) -> None:
    e = Estado(tmp_path / "v.db")
    e.salvar_apresentacao(_ap("p1"))
    e.salvar_apresentacao(_ap("p2", ids=("N1",)))
    a = e.apresentacao()
    assert a is not None and a.pending_id == "p2" and a.ids == ("N1",)
    e.limpar_apresentacao()
    assert e.apresentacao() is None


def test_notificada_registra_ultimo(tmp_path: Path) -> None:
    e = Estado(tmp_path / "v.db")
    e.salvar_apresentacao(_ap())
    assert e.ultimo_notificado() is None
    e.marcar_notificada("p1")
    a = e.apresentacao()
    assert a is not None and a.notificada and e.ultimo_notificado() == "p1"


def test_msg_id_so_usa_uma_vez_e_expira(tmp_path: Path) -> None:
    e = Estado(tmp_path / "v.db")
    assert e.usar_msg_id("X", 1000.0) is True
    assert e.usar_msg_id("X", 1001.0) is False
    assert e.usar_msg_id("Y", 1001.0) is True
    assert e.usar_msg_id("X", 1000.0 + 86400 + 1) is True  # passou da retenção


def test_pausa_persiste_e_retomar_devolve_o_motivo(tmp_path: Path) -> None:
    caminho = tmp_path / "v.db"
    e = Estado(caminho)
    assert e.pausa() is None and e.retomar() is None
    e.pausar("participantes")
    assert Estado(caminho).pausa() == "participantes"
    assert Estado(caminho).retomar() == "participantes"
    assert e.pausa() is None


# --- config ---------------------------------------------------------------------------------------
def _env(tmp_path: Path, **sobre: str) -> dict[str, str]:
    for nome in ("broker", "postar", "eventos"):
        (tmp_path / f"{nome}.tok").write_text(f"token-{nome}-" + "z" * 20 + "\n")
    env = {
        "CHIP_JIDS": "5511000000000, 100000000000077@lid",
        "GRUPO_APROVACOES": "120363000000000003@g.us",
        "LEON_NUMERO": "5500000000000",
        "LEON_LID": "100000000000001",
        "BROKER_URL": "http://broker:8702/",
        "MENSAGEIRO_URL": "http://mensageiro:8801",
        "VERIFICADOR_BROKER_TOKEN_FILE": str(tmp_path / "broker.tok"),
        "VERIFICADOR_POSTAR_TOKEN_FILE": str(tmp_path / "postar.tok"),
        "MENSAGEIRO_EVENTOS_TOKEN_FILE": str(tmp_path / "eventos.tok"),
        "VERIFICADOR_DADOS_DIR": str(tmp_path / "dados"),
    }
    env.update(sobre)
    return env


def test_config_completa(tmp_path: Path) -> None:
    cfg = config_do_ambiente(_env(tmp_path, CHIP_JIDS="5511000000000, 7@lid"))
    assert cfg.grupo == "120363000000000003@g.us"
    assert cfg.leon_jids == {"5500000000000@s.whatsapp.net", "100000000000001@lid"}
    assert cfg.broker_url == "http://broker:8702"
    assert cfg.token_broker == "token-broker-" + "z" * 20
    assert cfg.porta == 8800 and cfg.host == "127.0.0.1" and cfg.intervalo == 3.0
    assert cfg.caminho_estado == tmp_path / "dados" / "verificador.db"
    assert cfg.chip_jids == frozenset({"5511000000000@s.whatsapp.net", "7@lid"})


def test_config_aceita_jid_completo_no_numero_e_lid(tmp_path: Path) -> None:
    cfg = config_do_ambiente(
        _env(tmp_path, LEON_NUMERO="5500000000000@s.whatsapp.net", LEON_LID="100000000000001:3@lid")
    )
    assert cfg.leon_numero == "5500000000000" and cfg.leon_lid == "100000000000001"


def test_config_nao_vaza_token_no_repr(tmp_path: Path) -> None:
    assert "token-broker" not in repr(config_do_ambiente(_env(tmp_path)))


@pytest.mark.parametrize(
    "nome",
    [
        "GRUPO_APROVACOES",
        "LEON_NUMERO",
        "LEON_LID",
        "BROKER_URL",
        "MENSAGEIRO_URL",
        "VERIFICADOR_BROKER_TOKEN_FILE",
        "VERIFICADOR_POSTAR_TOKEN_FILE",
        "MENSAGEIRO_EVENTOS_TOKEN_FILE",
        "CHIP_JIDS",
    ],
)
def test_config_exige_cada_variavel(tmp_path: Path, nome: str) -> None:
    env = _env(tmp_path)
    del env[nome]
    with pytest.raises(ConfigInvalida, match=nome):
        config_do_ambiente(env)


@pytest.mark.parametrize(
    "sobre",
    [
        {"GRUPO_APROVACOES": "5500000000000@s.whatsapp.net"},
        {"GRUPO_APROVACOES": "lixo"},
        {"LEON_NUMERO": "abc"},
        {"LEON_LID": "12"},
        {"BROKER_URL": "ftp://x"},
        {"MENSAGEIRO_URL": "http://x?a=1"},
        {"VERIFICADOR_PORT": "0"},
        {"VERIFICADOR_PORT": "x"},
        {"VERIFICADOR_INTERVALO": "-1"},
        {"VERIFICADOR_INTERVALO": "abc"},
        {"CHIP_JIDS": "lixo@@"},
    ],
)
def test_config_valores_invalidos(tmp_path: Path, sobre: dict[str, str]) -> None:
    with pytest.raises(ConfigInvalida):
        config_do_ambiente(_env(tmp_path, **sobre))


def test_token_ausente_curto_ou_com_espaco(tmp_path: Path) -> None:
    env = _env(tmp_path)
    Path(env["VERIFICADOR_BROKER_TOKEN_FILE"]).write_text("curto")
    with pytest.raises(ConfigInvalida, match="VERIFICADOR_BROKER_TOKEN_FILE"):
        config_do_ambiente(env)
    Path(env["VERIFICADOR_BROKER_TOKEN_FILE"]).write_text("com espaco no meio " + "a" * 20)
    with pytest.raises(ConfigInvalida):
        config_do_ambiente(env)
    env["VERIFICADOR_BROKER_TOKEN_FILE"] = str(tmp_path / "nao-existe")
    with pytest.raises(ConfigInvalida, match="ilegível"):
        config_do_ambiente(env)


def test_config_broker_so_precisa_de_url_e_token(tmp_path: Path) -> None:
    env = _env(tmp_path)
    minimo = {k: env[k] for k in ("BROKER_URL", "VERIFICADOR_BROKER_TOKEN_FILE")}
    assert config_broker(minimo) == ("http://broker:8702", "token-broker-" + "z" * 20)
