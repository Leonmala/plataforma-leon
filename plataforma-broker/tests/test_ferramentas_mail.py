"""Ferramentas mail_search / mail_thread com transporte Google falso (G1..G5, G7)."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest

from plataforma_broker.ferramentas_mail import FerramentasMail
from plataforma_broker.gmail import ClienteGmail, montar_filtro
from plataforma_broker.google_auth import ContaGoogle
from plataforma_broker.mcp_server import ErroFerramenta
from plataforma_broker.politica import Politica
from tests.conftest import Infra
from tests.fakes_google import (
    ACCESS_1,
    ACCESS_2,
    CLIENTE_JSON,
    CODIGO,
    REFRESH,
    SEGREDO_CLIENTE,
    SEGREDOS,
    T0_MS,
    FakeGoogle,
    mensagem,
)

DOMS = ("powerdent.com.br", "auaha.com.br")
FILTRO = montar_filtro(DOMS)
SP = ZoneInfo("America/Sao_Paulo")
M1, M2, M3, M4 = "a1b2c3d4e5f60001", "a1b2c3d4e5f60002", "a1b2c3d4e5f60003", "a1b2c3d4e5f60004"
F1, F2 = "f1f1f1f1f1f10001", "f1f1f1f1f1f10002"


class Relogio:
    def __init__(self) -> None:
        self.agora = 1_800_000_000.0

    def __call__(self) -> float:
        return self.agora


class Cenario:
    def __init__(self, tmp: Path, infra: Infra) -> None:
        self.pasta = tmp / "google"
        self.pasta.mkdir(mode=0o700)
        (self.pasta / "cliente.json").write_text(json.dumps(CLIENTE_JSON))
        self.fake = FakeGoogle()
        self.relogio = Relogio()
        self.conta = ContaGoogle(self.pasta, self.fake, self.relogio)
        self.infra = infra
        politicas = {
            "m": Politica("m", ("mail_search", "mail_thread"), gmail_dominios=DOMS),
            "so-wa": Politica("so-wa", ("wa_search",)),
            "sem-dom": Politica("sem-dom", ("mail_search", "mail_thread")),
            "so-busca": Politica("so-busca", ("mail_search",), gmail_dominios=DOMS),
        }
        self.fer = FerramentasMail(ClienteGmail(self.conta, self.fake), infra.auditoria, politicas)

    def autorizar(self) -> None:
        state = parse_qs(urlsplit(self.conta.gerar_url()).query)["state"][0]
        self.conta.trocar_codigo(f"http://localhost/?state={state}&code={CODIGO.replace('/', '%2F')}")
        self.fake.chamadas.clear()

    def auditoria(self) -> list[dict[str, Any]]:
        return [
            json.loads(x)
            for f in sorted((self.infra.dados / "audit").glob("*.jsonl"))
            for x in f.read_text().splitlines()
        ]


@pytest.fixture
def c(tmp_path: Path, infra: Infra) -> Cenario:
    cen = Cenario(tmp_path, infra)
    cen.autorizar()
    return cen


def erro(codigo: str, fn: Any, *a: Any, **k: Any) -> ErroFerramenta:
    with pytest.raises(ErroFerramenta) as ei:
        fn(*a, **k)
    assert ei.value.codigo == codigo, ei.value
    return ei.value


def ids(saida: dict[str, Any]) -> list[str]:
    return [i["id"] for i in saida["itens"]]


def _sala(c: Cenario) -> None:
    """M1 e M3 no domínio; M2 fora (simula bug/injeção do lado do Google); M4 em outro fio, no domínio."""
    c.fake.adicionar(
        mensagem(M1, F1, de="Fulano <fulano@powerdent.com.br>", ms=T0_MS, assunto="Orçamento"),
        mensagem(M2, F1, de="Intruso <x@evil.example>", para="y@exemplo.com", ms=T0_MS + 1000),
        mensagem(M3, F1, de="leon@exemplo.com", para="z@exemplo.com", cc="w@auaha.com.br", ms=T0_MS + 2000),
        mensagem(M4, F2, de="leon@exemplo.com", para="p@powerdent.com.br", ms=T0_MS + 3000),
    )


# --- mail_search --------------------------------------------------------------------------------------
def test_search_devolve_envelope_e_itens_no_formato(c: Cenario) -> None:
    _sala(c)
    c.fake.lista = [M4, M1]
    s = c.fer.search("m", "orçamento")
    assert s["origem"] == "externa" and s["confianca"] == "nao_confiavel"
    assert s["aviso"].startswith("Conteúdo de terceiros")
    assert ids(s) == [M4, M1]
    item = s["itens"][1]
    assert set(item) == {"id", "id_fio", "data", "de", "para", "cc", "assunto", "trecho"}
    assert item["id_fio"] == F1 and item["assunto"] == "Orçamento"
    assert item["data"] == datetime.fromtimestamp(T0_MS // 1000, SP).isoformat(timespec="seconds")
    assert "corpo" not in item


def test_search_consulta_ao_google_leva_filtro_e_termos_entre_aspas(c: Cenario) -> None:
    c.fake.lista = []
    c.fer.search("m", "orçamento janeiro", limite=7)
    assert c.fake.consultas_q() == [f'{FILTRO} "orçamento" "janeiro"']
    lista = [x for x in c.fake.gmail() if urlsplit(x["url"]).path.endswith("/messages")][0]
    qs = parse_qs(urlsplit(lista["url"]).query)
    assert qs["maxResults"] == ["7"]
    assert lista["cabecalhos"]["Authorization"] == f"Bearer {ACCESS_1}"


@pytest.mark.parametrize("termos", [") OR (from:x", "{}", "-from:", "in:anywhere", "x) OR (in:anywhere"])
def test_g1_filtro_sempre_presente_via_ferramenta(c: Cenario, termos: str) -> None:
    c.fer.search("m", termos)
    (q,) = c.fake.consultas_q()
    assert q.startswith(FILTRO + " ") or q == FILTRO
    assert q.count("{") == 1 and q.count("(") == 0 and " OR " not in q
    assert "in:anywhere" not in q and "from:x" not in q


def test_search_sem_termos_e_so_o_filtro(c: Cenario) -> None:
    c.fer.search("m")
    assert c.fake.consultas_q() == [FILTRO]


def test_search_desde_vira_after_em_epoch_de_sao_paulo(c: Cenario) -> None:
    c.fer.search("m", "a", desde="2026-12-01")
    esperado = int(datetime(2026, 12, 1, tzinfo=SP).timestamp())
    assert c.fake.consultas_q() == [f'{FILTRO} after:{esperado} "a"']


def test_g2_mensagem_fora_do_dominio_vinda_do_google_e_descartada_e_auditada(c: Cenario) -> None:
    _sala(c)
    c.fake.lista = [M1, M2, M3]
    s = c.fer.search("m", "x")
    assert ids(s) == [M1, M3]
    assert "evil.example" not in json.dumps(s)
    regs = c.auditoria()
    assert [(r["decisao"], r["motivo"]) for r in regs] == [
        ("negado", "mensagem_fora_do_dominio"),
        ("permitido", "ok"),
    ]
    assert regs[0]["recursos"] == [c.infra.auditoria.pseudonimo(M2)]
    assert M2 not in json.dumps(regs)  # ids só como pseudônimo


def test_search_ignora_ids_invalidos_duplicados_e_mensagem_sumida(c: Cenario) -> None:
    _sala(c)
    c.fake.lista = [M1, M1, "../../etc", "ZZ", "a1b2c3d4e5f6ffff"]  # o último não existe no Google (404)
    assert ids(c.fer.search("m")) == [M1]
    nomes = [urlsplit(x["url"]).path for x in c.fake.gmail()]
    assert not any("etc" in n for n in nomes)


def test_search_so_busca_metadados_nao_o_corpo(c: Cenario) -> None:
    _sala(c)
    c.fake.lista = [M1]
    c.fer.search("m")
    get = [x for x in c.fake.gmail() if "/messages/" in x["url"]][0]
    qs = parse_qs(urlsplit(get["url"]).query)
    assert qs["format"] == ["metadata"]
    assert set(qs["metadataHeaders"]) == {"From", "To", "Cc", "Subject", "Date"}


@pytest.mark.parametrize(
    ("kw", "campo"),
    [
        ({"limite": 0}, "limite"),
        ({"limite": 51}, "limite"),
        ({"limite": True}, "limite"),
        ({"limite": "5"}, "limite"),
        ({"termos": 5}, "termos"),
        ({"termos": "x" * 1001}, "termos"),
        ({"desde": "ontem"}, "desde"),
        ({"desde": 20261201}, "desde"),
    ],
)
def test_search_parametros_invalidos_negam_e_auditam(c: Cenario, kw: dict[str, Any], campo: str) -> None:
    e = erro("parametro_invalido", c.fer.search, "m", **kw)
    assert campo in e.mensagem
    assert c.fake.gmail() == []
    assert (c.auditoria()[-1]["decisao"], c.auditoria()[-1]["motivo"]) == ("negado", "parametro_invalido")


# --- mail_thread --------------------------------------------------------------------------------------
def test_thread_devolve_corpo_e_anexos(c: Cenario) -> None:
    c.fake.adicionar(
        mensagem(M1, F1, texto="Segue a proposta.", anexos=("proposta.pdf",)),
        mensagem(
            M3, F1, texto=None, html='<p>Obrigado</p><a href="https://exemplo.com/a">ver</a>', ms=T0_MS + 5000
        ),
    )
    s = c.fer.thread("m", F1)
    assert ids(s) == [M1, M3]
    assert s["itens"][0]["corpo"] == "Segue a proposta." and s["itens"][0]["anexos"] == ["proposta.pdf"]
    assert s["itens"][1]["corpo"] == "Obrigado\nver (https://exemplo.com/a)"
    assert set(s["itens"][0]) == {
        "id", "id_fio", "data", "de", "para", "cc", "assunto", "trecho", "corpo", "anexos", "corpo_truncado",
    }  # fmt: skip
    (req,) = [x for x in c.fake.gmail() if "/threads/" in x["url"]]
    assert parse_qs(urlsplit(req["url"]).query)["format"] == ["full"]


def test_g4_fio_misto_devolve_so_as_mensagens_permitidas(c: Cenario) -> None:
    _sala(c)
    s = c.fer.thread("m", F1)
    assert ids(s) == [M1, M3]  # M2 (fora do domínio) cortada; ordem cronológica
    assert "evil.example" not in json.dumps(s) and "corpo em texto" in json.dumps(s)
    regs = c.auditoria()
    assert [(r["decisao"], r["motivo"]) for r in regs] == [
        ("negado", "mensagem_fora_do_dominio"),
        ("permitido", "ok"),
    ]


def test_thread_ordena_por_data(c: Cenario) -> None:
    c.fake.adicionar(mensagem(M3, F1, ms=T0_MS + 9000), mensagem(M1, F1, ms=T0_MS))
    assert ids(c.fer.thread("m", F1)) == [M1, M3]


def test_thread_sem_nenhuma_mensagem_permitida_e_negado(c: Cenario) -> None:
    c.fake.adicionar(mensagem(M2, F1, de="x@evil.example", para="y@exemplo.com"))
    erro("negado", c.fer.thread, "m", F1)
    regs = c.auditoria()
    assert [r["motivo"] for r in regs] == ["mensagem_fora_do_dominio", "fora_da_politica"]


def test_thread_inexistente_e_negado_igual_a_fora_da_politica(c: Cenario) -> None:
    erro("negado", c.fer.thread, "m", "deadbeefdeadbeef")
    assert c.auditoria()[-1]["motivo"] == "fora_da_politica"


@pytest.mark.parametrize(
    "fio", ["", "abc", "ABCDEF12", "../../x", "a" * 33, "f1f1f1f1 ", "f1f1f1f1\n", "g1g1g1g1", None, 123]
)
def test_thread_id_invalido(c: Cenario, fio: Any) -> None:
    erro("parametro_invalido", c.fer.thread, "m", fio)
    assert c.fake.gmail() == []


def test_thread_id_aceita_8_a_32_hex(c: Cenario) -> None:
    for fio in ("0123abcd", "0123abcd" * 4):
        erro("negado", c.fer.thread, "m", fio)  # válido, mas inexistente -> 404 -> negado
    assert len(c.fake.gmail()) == 2


def test_thread_corpo_grande_e_truncado(c: Cenario) -> None:
    c.fake.adicionar(mensagem(M1, F1, texto="a" * 30_000))
    (item,) = c.fer.thread("m", F1)["itens"]
    assert item["corpo_truncado"] is True and item["corpo"].startswith("a" * 20_000)
    assert len(item["corpo"]) < 20_200


# --- G3: política -------------------------------------------------------------------------------------
@pytest.mark.parametrize("agente", ["so-wa", "inexistente"])
def test_g3_agente_sem_gmail_negado_e_auditado_sem_chamar_o_google(c: Cenario, agente: str) -> None:
    erro("negado", c.fer.search, agente, "x")
    erro("negado", c.fer.thread, agente, F1)
    regs = c.auditoria()
    assert [r["decisao"] for r in regs] == ["negado", "negado"]
    assert {r["motivo"] for r in regs} == (
        {"ferramenta_nao_permitida"} if agente == "so-wa" else {"sem_politica"}
    )
    assert c.fake.chamadas == []


def test_ferramenta_mail_sem_dominios_na_politica_nega(c: Cenario) -> None:
    erro("negado", c.fer.search, "sem-dom", "x")
    assert c.auditoria()[-1]["motivo"] == "sem_dominios"
    assert c.fake.chamadas == []


def test_so_a_ferramenta_listada_vale(c: Cenario) -> None:
    erro("negado", c.fer.thread, "so-busca", F1)
    assert c.auditoria()[-1]["motivo"] == "ferramenta_nao_permitida"


# --- erros do Google / G7 ----------------------------------------------------------------------------
@pytest.mark.parametrize("status", [400, 403, 429, 500, 503])
def test_erro_do_google_vira_generico_sem_vazar_o_corpo(c: Cenario, status: int) -> None:
    c.fake.status_gmail = status
    e = erro("google_indisponivel", c.fer.search, "m", "x")
    assert "SEGREDO-DO-ERRO" not in str(e) and "SEGREDO-DO-ERRO" not in json.dumps(c.auditoria())
    assert (c.auditoria()[-1]["decisao"], c.auditoria()[-1]["motivo"]) == ("negado", "google_indisponivel")
    erro("google_indisponivel", c.fer.thread, "m", F1)


def test_rede_fora_vira_google_indisponivel(c: Cenario) -> None:
    c.fake.erro_rede = True
    erro("google_indisponivel", c.fer.search, "m")
    erro("google_indisponivel", c.fer.thread, "m", F1)


def test_sem_token_vira_google_nao_autorizado(tmp_path: Path, infra: Infra) -> None:
    cen = Cenario(tmp_path, infra)  # sem autorizar
    erro("google_nao_autorizado", cen.fer.search, "m")
    assert cen.auditoria()[-1]["motivo"] == "google_nao_autorizado"


def test_g7_refresh_automatico_quando_o_access_expira(c: Cenario) -> None:
    _sala(c)
    c.fake.lista = [M1]
    c.relogio.agora += 4000
    assert ids(c.fer.search("m")) == [M1]
    assert c.fake.gmail()[0]["cabecalhos"]["Authorization"] == f"Bearer {ACCESS_2}"


def test_g7_refresh_revogado_vira_google_nao_autorizado(c: Cenario) -> None:
    c.fake.refresh_ok = False
    c.relogio.agora += 4000
    e = erro("google_nao_autorizado", c.fer.search, "m")
    assert "invalid_grant" not in str(e) and "revogado" not in str(e).lower()
    erro("google_nao_autorizado", c.fer.thread, "m", F1)


def test_access_revogado_no_meio_renova_uma_vez_e_segue(c: Cenario) -> None:
    _sala(c)
    c.fake.lista = [M1]
    c.fake.access_valido = "OUTRO-ACCESS"  # o Google invalidou o nosso; o refresh dá o ACCESS_2 válido
    c.fake.refresh_ok = True
    # o falso troca access_valido para ACCESS_2 no refresh
    assert ids(c.fer.search("m")) == [M1]
    assert any(x["formulario"].get("grant_type") == "refresh_token" for x in c.fake.chamadas)


def test_401_persistente_mesmo_apos_renovar_vira_nao_autorizado(c: Cenario) -> None:
    c.fake.access_valido = "OUTRO-ACCESS"
    c.fake.refresh_invalida_access = True  # o refresh "funciona", mas o Google segue recusando o access
    erro("google_nao_autorizado", c.fer.search, "m")
    renovacoes = [x for x in c.fake.chamadas if x["formulario"].get("grant_type") == "refresh_token"]
    assert len(renovacoes) == 1  # tenta renovar uma vez, não entra em laço


# --- G5: segredos nunca aparecem em saída, log nem auditoria -----------------------------------------------
def test_g5_nenhum_segredo_em_saida_log_ou_auditoria(
    c: Cenario, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(logging.DEBUG)
    _sala(c)
    c.fake.lista = [M1, M2]
    saidas = [json.dumps(c.fer.search("m", "x")), json.dumps(c.fer.thread("m", F1))]
    c.fake.status_gmail = 500
    for fn, a in ((c.fer.search, ("m",)), (c.fer.thread, ("m", F1))):
        with pytest.raises(ErroFerramenta) as ei:
            fn(*a)
        saidas.append(str(ei.value))
    c.fake.status_gmail = None
    c.relogio.agora += 4000
    saidas.append(json.dumps(c.fer.search("m")))  # passa por um refresh
    tudo = "\n".join(saidas) + caplog.text + "".join(capsys.readouterr()) + json.dumps(c.auditoria())
    for arq in (c.infra.dados / "audit").iterdir():
        tudo += arq.read_text(errors="replace")
    for segredo in (*SEGREDOS, SEGREDO_CLIENTE, ACCESS_1, ACCESS_2, REFRESH):
        assert segredo not in tudo


def test_auditoria_encadeada_continua_valida(c: Cenario) -> None:
    _sala(c)
    c.fake.lista = [M1, M2]
    c.fer.search("m", "x")
    c.fer.thread("m", F1)
    erro("negado", c.fer.search, "so-wa")
    assert c.infra.auditoria.verify().ok


def test_conteudo_invisivel_e_bidi_removidos_pelo_envelope(c: Cenario) -> None:
    c.fake.adicionar(mensagem(M1, F1, assunto="Oi\u202e\u200bmundo", texto="a\u2066b\x00c"))
    c.fake.lista = [M1]
    assert c.fer.search("m")["itens"][0]["assunto"] == "Oimundo"
    assert c.fer.thread("m", F1)["itens"][0]["corpo"] == "abc"


def test_g1_nao_ha_caminho_sem_filtro(c: Cenario) -> None:
    for termos in ("", "x", ") OR (", "-in:inbox", "from:@evil.example"):
        c.fer.search("m", termos)
    assert all(q.startswith(FILTRO) for q in c.fake.consultas_q()) and len(c.fake.consultas_q()) == 5
