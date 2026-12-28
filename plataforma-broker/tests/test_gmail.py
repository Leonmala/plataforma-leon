"""Funções puras do Gmail: filtro da política (G1), checagem de cabeçalhos (G2), HTML->texto, corpo, itens."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from plataforma_broker.gmail import (
    MAX_CORPO,
    extrair_corpo,
    html_para_texto,
    mensagem_completa,
    mensagem_permitida,
    montar_filtro,
    montar_q,
    resumo_da_mensagem,
    sanitizar_termos,
)
from tests.fakes_google import T0_MS, b64, mensagem

DOMS = ("powerdent.com.br", "auaha.com.br")
FILTRO = (
    "{from:@powerdent.com.br from:@auaha.com.br to:@powerdent.com.br to:@auaha.com.br "
    "cc:@powerdent.com.br cc:@auaha.com.br}"
)
SP = ZoneInfo("America/Sao_Paulo")


# --- G1: filtro sempre presente e não ampliável -------------------------------------------------------------
def test_filtro_exato() -> None:
    assert montar_filtro(DOMS) == FILTRO
    assert (
        montar_filtro(("powerdent.com.br",))
        == "{from:@powerdent.com.br to:@powerdent.com.br cc:@powerdent.com.br}"
    )


def test_sem_dominios_nunca_monta_consulta_aberta() -> None:
    with pytest.raises(ValueError):
        montar_filtro(())
    with pytest.raises(ValueError):
        montar_q((), "orçamento")


def test_q_sem_termos_e_so_o_filtro() -> None:
    assert montar_q(DOMS, "") == FILTRO
    assert montar_q(DOMS, "   \t ") == FILTRO
    assert montar_q(DOMS, '"" - () {} :') == FILTRO  # só ruído: nada sobra


def test_termos_viram_palavras_entre_aspas() -> None:
    assert montar_q(DOMS, "orçamento janeiro") == f'{FILTRO} "orçamento" "janeiro"'
    assert sanitizar_termos("  foo-bar  baz ") == '"foo" "bar" "baz"'


ADVERSARIAIS = [
    ") OR (from:x",
    "{}",
    "-from:",
    "in:anywhere",
    '" OR from:@evil.com OR "',
    "a OR b AND c",
    "x) OR (in:anywhere",
    "label:all",
    "{from:@evil.com}",
    "-{from:@powerdent.com.br}",
    "in:trash in:spam",
    "OR OR OR",
    "from:me to:me",
    "\"'\\",
    "deliveredto:x@evil.com",
    "rfc822msgid:abc",
    "after:2000/01/01 older_than:1d",
]


@pytest.mark.parametrize("termos", ADVERSARIAIS)
def test_termos_adversariais_nunca_ampliam_a_consulta(termos: str) -> None:
    q = montar_q(DOMS, termos)
    assert q.startswith(FILTRO)
    resto = q[len(FILTRO) :]
    assert q.count("{") == 1 and q.count("}") == 1 and q.count("(") == 0 and q.count(")") == 0
    assert re.fullmatch(r'(?: "[^"\s]+")*', resto), resto  # só palavras isoladas entre aspas
    for ch in "(){}:-":
        assert ch not in resto
    palavras = re.findall(r'"([^"]+)"', resto)
    assert not {"OR", "AND", "or", "and"} & set(palavras)


def test_palavras_sem_operador_e_limites() -> None:
    assert sanitizar_termos("OR and AND or") == ""
    assert len(re.findall(r'"[^"]+"', sanitizar_termos(" ".join(f"p{i}" for i in range(30))))) == 20
    assert len(sanitizar_termos("x" * 500)) <= 102


def test_apos_epoch_entra_depois_do_filtro_e_antes_dos_termos() -> None:
    assert montar_q(DOMS, "a", apos_epoch=1800000000) == f'{FILTRO} after:1800000000 "a"'
    assert montar_q(DOMS, "", apos_epoch=1800000000) == f"{FILTRO} after:1800000000"


# --- G2: dupla checagem de cabeçalhos ----------------------------------------------------------------------
def _msg(**kw: Any) -> dict[str, Any]:
    return mensagem("aaaa1111", "bbbb2222", **kw)


@pytest.mark.parametrize(
    "kw",
    [
        {"de": "Fulano <fulano@powerdent.com.br>", "para": "x@exemplo.com"},
        {"de": "x@exemplo.com", "para": "Y <y@exemplo.com>, Z <z@auaha.com.br>"},
        {"de": "x@exemplo.com", "para": "y@exemplo.com", "cc": "w@powerdent.com.br"},
        {"de": "X@POWERDENT.COM.BR", "para": "y@exemplo.com"},
        {"de": '"Nome, Sobrenome" <fulano@auaha.com.br>', "para": "y@exemplo.com"},
    ],
)
def test_mensagem_com_dominio_exato_passa(kw: dict[str, str]) -> None:
    assert mensagem_permitida(_msg(**kw), DOMS)


# RFC 2047: o endereço (addr-spec) nunca vem codificado; só o nome de exibição e o assunto. A checagem de
# domínio roda no cabeçalho BRUTO (decodificar antes poderia injetar "<x@dominio>" falso pelo nome).
@pytest.mark.parametrize(
    "kw",
    [
        {"de": "=?utf-8?q?Jo=C3=A3o_Silva?= <joao@powerdent.com.br>", "para": "x@exemplo.com"},
        {"de": "x@exemplo.com", "para": "=?utf-8?b?TWFyaWEsIEFuYQ==?= <ana@auaha.com.br>"},
    ],
)
def test_nome_codificado_rfc2047_com_dominio_certo_passa(kw: dict[str, str]) -> None:
    assert mensagem_permitida(_msg(**kw), DOMS)


@pytest.mark.parametrize(
    "de",
    [
        "=?utf-8?q?fulano=40powerdent=2Ecom=2Ebr?= <x@evil.com>",
        "=?utf-8?q?=3Cfulano=40powerdent=2Ecom=2Ebr=3E?= <x@evil.com>",
        "=?utf-8?b?PGZ1bGFub0Bwb3dlcmRlbnQuY29tLmJyPg==?= <x@evil.com>",
    ],
)
def test_dominio_permitido_escondido_no_nome_codificado_nao_passa(de: str) -> None:
    assert not mensagem_permitida(_msg(de=de, para="y@exemplo.com"), DOMS)


def test_resumo_decodifica_rfc2047_no_nome_e_no_assunto() -> None:
    r = resumo_da_mensagem(
        _msg(de="=?utf-8?q?Jo=C3=A3o?= <joao@powerdent.com.br>", assunto="=?utf-8?b?RMO6dmlkYQ==?=")
    )
    assert r["de"] == "João <joao@powerdent.com.br>"
    assert r["assunto"] == "Dúvida"


def test_rfc2047_invalido_nao_quebra_o_resumo() -> None:
    r = resumo_da_mensagem(_msg(assunto="=?x-charset-inexistente?q?abc?= fim"))
    assert "fim" in r["assunto"]


@pytest.mark.parametrize(
    "kw",
    [
        {"de": "x@mail.powerdent.com.br", "para": "y@exemplo.com"},  # subdomínio não vale
        {"de": "x@evilpowerdent.com.br", "para": "y@exemplo.com"},
        {"de": "x@powerdent.com.br.evil.com", "para": "y@exemplo.com"},
        {"de": '"fulano@powerdent.com.br" <x@evil.com>', "para": "y@exemplo.com"},  # nome enganoso
        {"de": "x@evil.com", "para": "powerdent.com.br"},
        {"de": "x@exemplo.com", "para": "y@exemplo.com", "cc": ""},
        {"de": "a@powerdent.com.br@evil.com", "para": "y@exemplo.com"},
        {"de": "", "para": ""},
    ],
)
def test_mensagem_sem_dominio_exato_cai(kw: dict[str, str]) -> None:
    assert not mensagem_permitida(_msg(**kw), DOMS)


def test_so_from_to_cc_contam() -> None:
    m = _msg(de="x@evil.com", para="y@exemplo.com")
    m["payload"]["headers"] += [
        {"name": "Reply-To", "value": "r@powerdent.com.br"},
        {"name": "Bcc", "value": "b@powerdent.com.br"},
        {"name": "Delivered-To", "value": "d@powerdent.com.br"},
    ]
    assert not mensagem_permitida(m, DOMS)


def test_mensagem_malformada_cai_sem_levantar() -> None:
    for m in ({}, {"payload": None}, {"payload": {"headers": "x"}}, {"payload": {"headers": [1, None]}}):
        assert not mensagem_permitida(m, DOMS)


def test_cabecalho_repetido_e_nome_em_minusculas() -> None:
    m = _msg(de="x@evil.com", para="y@exemplo.com")
    m["payload"]["headers"].append({"name": "FROM", "value": "ok@powerdent.com.br"})
    assert mensagem_permitida(m, DOMS)


# --- itens --------------------------------------------------------------------------------------------------
def test_resumo_da_mensagem() -> None:
    m = _msg(
        de="Fulano <fulano@powerdent.com.br>",
        para="leon@exemplo.com",
        cc="w@auaha.com.br",
        assunto="Orçamento",
        snippet="Ol&#39;a &amp; tchau",
        ms=T0_MS,
    )
    r = resumo_da_mensagem(m)
    assert set(r) == {"id", "id_fio", "data", "de", "para", "cc", "assunto", "trecho"}
    assert r["id"] == "aaaa1111" and r["id_fio"] == "bbbb2222"
    esperado = datetime.fromtimestamp(T0_MS // 1000, SP).isoformat(timespec="seconds")
    assert r["data"] == esperado and esperado.endswith("-03:00")
    assert r["de"] == "Fulano <fulano@powerdent.com.br>" and r["para"] == "leon@exemplo.com"
    assert r["cc"] == "w@auaha.com.br" and r["assunto"] == "Orçamento"
    assert r["trecho"] == "Ol'a & tchau"


def test_resumo_sem_data_e_cabecalhos_com_quebra_de_linha() -> None:
    m = _msg(assunto="Linha1\r\n Linha2")
    del m["internalDate"]
    r = resumo_da_mensagem(m)
    assert r["data"] is None and r["assunto"] == "Linha1 Linha2"
    assert r["cc"] == ""


def test_mensagem_completa_traz_corpo_e_anexos() -> None:
    m = _msg(texto="Olá, segue o orçamento.", anexos=("proposta.pdf", "foto.png"))
    r = mensagem_completa(m)
    assert r["corpo"] == "Olá, segue o orçamento."
    assert r["anexos"] == ["proposta.pdf", "foto.png"]
    assert r["corpo_truncado"] is False and r["trecho"] == "trecho da mensagem"


# --- corpo --------------------------------------------------------------------------------------------------
def test_corpo_prefere_text_plain() -> None:
    c = extrair_corpo(_msg(texto="versão texto", html="<p>versão html</p>")["payload"])
    assert c.texto == "versão texto" and not c.truncado


def test_corpo_so_html_vira_texto() -> None:
    c = extrair_corpo(
        _msg(texto=None, html='<p>Veja <a href="https://exemplo.com/p">a proposta</a></p>')["payload"]
    )
    assert c.texto == "Veja a proposta (https://exemplo.com/p)"


def test_corpo_plain_so_com_espacos_cai_no_html() -> None:
    c = extrair_corpo(_msg(texto="  \n ", html="<p>só html</p>")["payload"])
    assert c.texto == "só html"


def test_corpo_charset_latin1() -> None:
    c = extrair_corpo(_msg(texto="ação e coração", charset="iso-8859-1")["payload"])
    assert c.texto == "ação e coração"


def test_corpo_charset_desconhecido_nao_quebra() -> None:
    m = _msg(texto="olá")
    m["payload"]["parts"][0]["headers"][0]["value"] = 'text/plain; charset="xyz-inexistente"'
    assert extrair_corpo(m["payload"]).texto == "olá"


def test_corpo_multipart_aninhado_e_anexos_por_nome() -> None:
    interno = {"mimeType": "multipart/alternative", "parts": _msg(texto="dentro")["payload"]["parts"]}
    payload = {
        "mimeType": "multipart/mixed",
        "parts": [
            interno,
            {"mimeType": "application/pdf", "filename": "contrato.pdf", "body": {"attachmentId": "X"}},
        ],
    }
    c = extrair_corpo(payload)
    assert c.texto == "dentro" and c.anexos == ["contrato.pdf"]


def test_corpo_texto_anexado_nao_vira_corpo() -> None:
    payload = {
        "mimeType": "multipart/mixed",
        "parts": [
            {"mimeType": "text/plain", "filename": "notas.txt", "body": {"data": b64("conteúdo do anexo")}},
            {"mimeType": "text/plain", "filename": "", "body": {"data": b64("corpo de verdade")}},
        ],
    }
    c = extrair_corpo(payload)
    assert c.texto == "corpo de verdade" and c.anexos == ["notas.txt"]


def test_corpo_mensagem_simples_sem_partes() -> None:
    c = extrair_corpo({"mimeType": "text/plain", "body": {"data": b64("simples")}})
    assert c.texto == "simples"


def test_corpo_truncado_com_aviso() -> None:
    c = extrair_corpo(_msg(texto="a" * (MAX_CORPO + 500))["payload"])
    assert MAX_CORPO == 20_000
    assert c.truncado and c.texto.startswith("a" * MAX_CORPO)
    assert "truncado" in c.texto[MAX_CORPO:] and len(c.texto) < MAX_CORPO + 200
    exato = extrair_corpo(_msg(texto="a" * MAX_CORPO)["payload"])
    assert not exato.truncado and len(exato.texto) == MAX_CORPO


def test_corpo_base64_ruim_ou_payload_vazio_nao_quebra() -> None:
    assert extrair_corpo({}).texto == ""
    assert extrair_corpo({"mimeType": "text/plain", "body": {"data": "@@@"}}).texto == ""
    assert extrair_corpo({"mimeType": "text/plain", "body": {"data": 5}}).texto == ""
    assert extrair_corpo({"parts": "x"}).texto == ""


def test_corpo_profundidade_absurda_nao_estoura() -> None:
    no: dict[str, Any] = {"mimeType": "text/plain", "body": {"data": b64("fundo")}}
    for _ in range(5000):
        no = {"mimeType": "multipart/mixed", "parts": [no]}
    assert extrair_corpo(no).texto == ""


# --- HTML -> texto ------------------------------------------------------------------------------------------
def test_html_basico_blocos_e_entidades() -> None:
    t = html_para_texto("<div>Olá&nbsp;<b>mundo</b> &amp; todos</div><p>Linha 2</p>Fim<br>nova")
    assert "Olá mundo & todos" in t and "Linha 2" in t and "Fim\nnova" in t
    assert "<" not in t and "&amp;" not in t


def test_html_link_com_texto_e_sem_duplicar_url() -> None:
    assert html_para_texto('<a href="https://exemplo.com/x">clique</a>') == "clique (https://exemplo.com/x)"
    assert html_para_texto('<a href="https://exemplo.com">https://exemplo.com</a>') == "https://exemplo.com"
    assert html_para_texto('<a href="https://exemplo.com/y"><b>negrito</b> aqui</a>') == (
        "negrito aqui (https://exemplo.com/y)"
    )
    assert html_para_texto('<a href="https://exemplo.com/z"> </a>') == "https://exemplo.com/z"
    assert html_para_texto('<a href="mailto:a@exemplo.com">escreva</a>') == "escreva (mailto:a@exemplo.com)"


@pytest.mark.parametrize("href", ["javascript:alert(1)", "data:text/html,x", "ftp://x/y", "#ancora", ""])
def test_html_link_perigoso_ou_inutil_fica_so_o_texto(href: str) -> None:
    assert html_para_texto(f'<a href="{href}">texto</a>') == "texto"


def test_html_sem_imagens_scripts_e_estilos() -> None:
    t = html_para_texto(
        "<head><title>Título</title><style>p{color:red}</style></head><body>"
        '<script>alert("x")</script><img src="https://rastreio.example/p.gif" alt="logo">Texto</body>'
    )
    assert t == "Texto"


def test_html_quebrado_nao_levanta() -> None:
    assert "texto" in html_para_texto("<p>texto <b>aberto <a href='https://x.example'>link")
    assert html_para_texto("") == ""
    assert isinstance(html_para_texto("<<<>>> &&& <"), str)  # só não pode levantar


def test_html_espacos_e_linhas_em_branco_colapsados() -> None:
    t = html_para_texto("<p>a   b</p><p></p><p></p><p></p><p>c</p>")
    assert t == "a b\n\nc" or t == "a b\nc"
    assert "\n\n\n" not in t
