from __future__ import annotations

import sqlite3
import stat
from pathlib import Path

import pytest

from plataforma_broker.tokens import Tokens


class Relogio:
    def __init__(self) -> None:
        self.agora = 1_800_000_000.0

    def __call__(self) -> float:
        return self.agora


@pytest.fixture
def relogio() -> Relogio:
    return Relogio()


@pytest.fixture
def tokens(tmp_path: Path, relogio: Relogio) -> Tokens:
    return Tokens(tmp_path / "tokens.db", relogio=relogio)


def test_emitir_e_validar(tokens: Tokens) -> None:
    t = tokens.emitir("mkt-powerdente")
    assert len(t) == 43  # 32 bytes em base64url sem padding
    assert tokens.validar(t) == ("mkt-powerdente", "agente")


def test_tipo_ingest(tokens: Tokens) -> None:
    t = tokens.emitir("arquivador", tipo="ingest")
    assert tokens.validar(t) == ("arquivador", "ingest")


def test_tokens_distintos(tokens: Tokens) -> None:
    assert len({tokens.emitir("a") for _ in range(20)}) == 20


@pytest.mark.parametrize("ruim", ["", "x", "a" * 43, "a" * 5000, " ", "Bearer x", "../../etc", "é" * 43])
def test_token_invalido_devolve_none(tokens: Tokens, ruim: str) -> None:
    tokens.emitir("a")
    assert tokens.validar(ruim) is None


def test_revogar_tem_efeito_imediato(tokens: Tokens) -> None:
    t1 = tokens.emitir("a")
    t2 = tokens.emitir("a")
    outro = tokens.emitir("b")
    assert tokens.validar(t1) == ("a", "agente")
    assert tokens.revogar("a") == 2
    assert tokens.validar(t1) is None
    assert tokens.validar(t2) is None
    assert tokens.validar(outro) == ("b", "agente")
    assert tokens.revogar("a") == 0


def test_expira_em_90_dias(tokens: Tokens, relogio: Relogio) -> None:
    t = tokens.emitir("a")
    relogio.agora += 90 * 86400 - 1
    assert tokens.validar(t) == ("a", "agente")
    relogio.agora += 2
    assert tokens.validar(t) is None


def test_banco_guarda_so_hash_e_tem_modo_0600(tmp_path: Path, tokens: Tokens) -> None:
    t = tokens.emitir("a")
    caminho = tmp_path / "tokens.db"
    assert stat.S_IMODE(caminho.stat().st_mode) == 0o600
    assert t.encode() not in caminho.read_bytes()
    with sqlite3.connect(caminho) as con:
        linhas = con.execute("SELECT * FROM tokens").fetchall()
    assert len(linhas) == 1
    assert t not in repr(linhas)


@pytest.mark.parametrize("agente", ["", "A B", "a/b", "x" * 100, "Maiúscula"])
def test_nome_de_agente_invalido(tokens: Tokens, agente: str) -> None:
    with pytest.raises(ValueError):
        tokens.emitir(agente)


def test_tipo_invalido(tokens: Tokens) -> None:
    with pytest.raises(ValueError):
        tokens.emitir("a", tipo="root")


def test_persiste_entre_instancias(tmp_path: Path, relogio: Relogio) -> None:
    t = Tokens(tmp_path / "t.db", relogio=relogio).emitir("a")
    assert Tokens(tmp_path / "t.db", relogio=relogio).validar(t) == ("a", "agente")


def test_tem_token_ativo_considera_tipo_revogacao_e_validade(tokens: Tokens, relogio: Relogio) -> None:
    assert not tokens.tem_token_ativo("a")
    tokens.emitir("a", tipo="ingest")
    assert not tokens.tem_token_ativo("a") and tokens.tem_token_ativo("a", "ingest")
    t = tokens.emitir("a")
    assert tokens.tem_token_ativo("a") and not tokens.tem_token_ativo("b")
    tokens.revogar("a")
    assert not tokens.tem_token_ativo("a")
    tokens.emitir("a")
    relogio.agora += 91 * 86400
    assert not tokens.tem_token_ativo("a") and tokens.validar(t) is None


def test_revogar_valor_mexe_so_no_token_apresentado(tokens: Tokens) -> None:
    um, dois = tokens.emitir("a"), tokens.emitir("a")
    assert tokens.revogar_valor(um) is True and tokens.revogar_valor(um) is False
    assert tokens.validar(um) is None and tokens.validar(dois) == ("a", "agente")
    assert tokens.revogar_valor("nunca-emitido") is False
