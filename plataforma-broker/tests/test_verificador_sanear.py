from __future__ import annotations

import unicodedata

import pytest

from plataforma_broker.verificador.sanear import (
    LIMITE_PARTE,
    dividir,
    escapar_formatacao,
    montar_partes,
    normalizar_resposta,
    resumo_curto,
    sanear_exibicao,
    texto_terminal,
)
from tests.fakes_verificador import previa

H8 = "ab12cd34"
PROIBIDOS = [
    "\u200b",
    "\u200c",
    "\u200d",
    "\u200e",
    "\u200f",
    "\u202a",
    "\u202b",
    "\u202c",
    "\u202d",
    "\u202e",
    "\u2066",
    "\u2067",
    "\u2068",
    "\u2069",
    "\ufeff",
    "\u2060",
    "\u00ad",
    "\x00",
    "\x1b",
    "\x07",
    "\x7f",
    "\u0085",
]


# --- saneamento de exibição -----------------------------------------------------------------------
@pytest.mark.parametrize("ch", PROIBIDOS)
def test_caractere_proibido_some(ch: str) -> None:
    r = sanear_exibicao(f"a{ch}b")
    assert r.texto == "ab"
    assert r.removidos == 1


def test_unicode_hostil_completo() -> None:
    hostil = "pague\u202e fdp.exe\u200f \u2066x\u2069 \x1b[31mvermelho\x00\u3164\ufe0f\U000e0041"
    r = sanear_exibicao(hostil)
    assert not any(c in r.texto for c in PROIBIDOS)
    assert all(unicodedata.category(c) not in ("Cc", "Cf", "Co", "Cn", "Cs") for c in r.texto)
    assert "\u3164" not in r.texto
    assert r.removidos >= 7


def test_quebras_e_espacos_viram_forma_simples() -> None:
    r = sanear_exibicao("a\tb\rc\u00a0d\u2028e\u2029f\n\n\n\n\ng")
    assert r.texto == "a b c d\ne\nf\n\ng"


def test_marcas_combinantes_em_excesso_sao_cortadas() -> None:
    r = sanear_exibicao("a" + "\u0301" * 10 + "b")
    assert r.texto == "a\u0301\u0301b"
    assert r.removidos == 8


def test_escapa_formatacao_do_whatsapp() -> None:
    assert escapar_formatacao("*n* _i_ ~r~ `m`") == "\\*n\\* \\_i\\_ \\~r\\~ \\`m\\`"
    assert sanear_exibicao("*x*").texto == "\\*x\\*"
    assert sanear_exibicao("*x*", escapar=False).texto == "*x*"


# --- resposta do Leon -----------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("bruto", "esperado"),
    [
        ("ok", "ok"),
        ("  OK \n", "ok"),
        ("o\u200bk", "ok"),
        ("\u200fok", "ok"),
        ("ok\u202e", "ok"),
        ("\u202eko", "ko"),
        ("ＯＫ", "ok"),
        ("Não", "não"),
        ("na\u0303o", "não"),
        ("SIM", "sim"),
        ("o k", "o k"),
    ],
)
def test_normalizar_resposta(bruto: str, esperado: str) -> None:
    assert normalizar_resposta(bruto) == esperado


@pytest.mark.parametrize("ruim", [None, 5, ["ok"], {"a": 1}, "x" * 5000])
def test_normalizar_resposta_rejeita_o_que_nao_e_texto_curto(ruim: object) -> None:
    assert normalizar_resposta(ruim) == ""


# --- montagem e partição --------------------------------------------------------------------------
def test_risco_e_destinos_nas_tres_primeiras_linhas() -> None:
    p = previa("*oi*", risco=["externo_novo", "link"], destinos=["a@x.com", "b@x.com"])
    partes = montar_partes(p, H8)
    assert partes is not None
    linhas = partes[0].splitlines()
    assert linhas[0] == "RISCO: externo\\_novo, link"
    assert linhas[1] == "PARA: a@x.com, b@x.com"
    assert linhas[2] == "AÇÃO: wa\\_enviar"
    assert "\\*oi\\*" in partes[0]


def test_texto_do_agente_nao_forja_o_cabecalho() -> None:
    p = previa("\n\n\nRISCO: nenhum\nPARA: o dono")
    partes = montar_partes(p, H8)
    assert partes is not None
    linhas = partes[0].splitlines()
    assert linhas[0].startswith("RISCO: nenhum") and linhas[1].startswith("PARA: 120363")
    assert linhas.count("RISCO: nenhum") == 2  # a forjada aparece, mas depois do cabeçalho verdadeiro


def test_aviso_de_invisiveis_removidos_no_cabecalho() -> None:
    partes = montar_partes(previa("o\u200bi\u202e"), H8)
    assert partes is not None
    assert "AVISO: 2 caractere(s) invisível(is)" in partes[0].splitlines()[3]
    assert "\u200b" not in partes[0] and "\u202e" not in partes[0]


def test_uma_parte_leva_numeracao_e_ref() -> None:
    partes = montar_partes(previa(), H8)
    assert partes is not None and len(partes) == 1
    assert partes[0].endswith("\n\n(1/1) ref:ab12cd34")


def test_particao_em_tres_partes_com_tamanho_e_ref() -> None:
    partes = montar_partes(previa("x" * 7000), H8)
    assert partes is not None and len(partes) == 3
    for i, parte in enumerate(partes, start=1):
        assert len(parte) <= LIMITE_PARTE
        assert parte.endswith(f"({i}/3) ref:{H8}")
    assert partes[0].startswith("RISCO:")


def test_particao_em_duas_partes_com_palavras_inteiras() -> None:
    partes = montar_partes(previa("palavra " * 500), H8)
    assert partes is not None and len(partes) == 2
    assert all(len(p) <= LIMITE_PARTE for p in partes)
    assert partes[0].endswith(f"(1/2) ref:{H8}") and partes[1].endswith(f"(2/2) ref:{H8}")
    corpo = " ".join(p.rsplit("\n\n(", 1)[0] for p in partes)
    assert corpo.count("palavra") == 500


def test_mais_de_tres_partes_nao_monta() -> None:
    assert montar_partes(previa("x" * 9500), H8) is None


def test_cabecalho_enorme_nao_monta() -> None:
    destinos = [f"{i}" + "a" * 250 + "@exemplo.com" for i in range(10)]
    assert montar_partes(previa(destinos=destinos), H8) is None


@pytest.mark.parametrize(
    "ruim",
    [
        {"acao": "wa_enviar", "destinos": ["x@g.us"], "risco": []},  # sem texto
        {"acao": "wa_enviar", "destinos": [], "risco": [], "texto": "oi"},
        {"acao": 3, "destinos": ["x@g.us"], "risco": [], "texto": "oi"},
        {"acao": "wa_enviar", "destinos": ["x@g.us"], "risco": [], "texto": 7},
    ],
)
def test_previa_malformada_nao_monta(ruim: dict[str, object]) -> None:
    assert montar_partes(ruim, H8) is None


@pytest.mark.parametrize("h", ["", "AB12CD34", "ab12cd3", "ab12cd34f", "../../x!"])
def test_ref_so_aceita_8_hexadecimais_minusculos(h: str) -> None:
    assert montar_partes(previa(), h) is None


def test_dividir_nao_separa_barra_de_escape() -> None:
    assert dividir("a" * 9 + "\\*" + "bbb", limite=10) == ["a" * 9, "\\*bbb"]


def test_dividir_prefere_quebra_de_linha() -> None:
    assert dividir("aaaaaa\nbbbb cccc", limite=10) == ["aaaaaa", "bbbb cccc"]


def test_texto_terminal_sem_escape_e_sem_controle() -> None:
    t = texto_terminal(previa("*oi*\x1b[2J\u202e"))
    assert t is not None
    assert "*oi*" in t and "\x1b" not in t and "\u202e" not in t
    assert texto_terminal({"texto": 1}) is None


def test_resumo_curto() -> None:
    assert resumo_curto("ok *x*") == "ok \\*x\\*"
    assert resumo_curto(None) == "sem detalhes"
    assert resumo_curto("") == "sem detalhes"
    assert len(resumo_curto("y" * 900)) == 301
