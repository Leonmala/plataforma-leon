from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from plataforma_broker.armazem import Armazem, EventoInvalido

GRUPO = "120363000000000001@g.us"
GRUPO2 = "120363000000000002@g.us"
PRIV = "5511900000001@s.whatsapp.net"
T0 = 1_798_050_000


def msg(
    msg_id: str,
    chat: str = GRUPO,
    texto: object = "oi",
    ts: object = T0,
    **extra: object,
) -> dict[str, object]:
    ev: dict[str, object] = {
        "tipo": "mensagem",
        "msg_id": msg_id,
        "chat_jid": chat,
        "de_mim": False,
        "ts": ts,
        "remetente": {"jid": PRIV, "numero": "5511900000001", "lid": None, "nome": "Fulano"},
        "tipo_msg": "texto",
        "texto": texto,
        "citada_id": None,
        "origem": "tempo_real",
    }
    ev.update(extra)
    return ev


def chat(jid: str = GRUPO, nome: str | None = "Power Communication", grupo: bool = True) -> dict[str, object]:
    return {"tipo": "chat", "chat_jid": jid, "nome": nome, "grupo": grupo}


def contar(a: Armazem, tabela: str) -> int:
    row: Any = a._con.execute(f"SELECT count(*) FROM {tabela}").fetchone()  # noqa: S608
    return int(row[0])


def integridade(a: Armazem) -> None:
    a._con.execute("INSERT INTO mensagens_fts(mensagens_fts) VALUES('integrity-check')")


@pytest.fixture
def a(tmp_path: Path) -> Armazem:
    return Armazem(str(tmp_path / "wa.db"))


def test_pragmas_e_schema(a: Armazem) -> None:
    con = a._con
    assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert con.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert con.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    assert con.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL
    nomes = {r[0] for r in con.execute("SELECT name FROM sqlite_master")}
    for esperado in (
        "chats",
        "pessoas",
        "mensagens",
        "mensagens_fts",
        "membros",
        "exclusoes",
        "exclusoes_nome",
    ):
        assert esperado in nomes
    assert a.exclusoes() == {"jids": [], "nomes": ["aprovacoes"]}


def test_arquivo_do_banco_so_para_o_dono(tmp_path: Path) -> None:
    caminho = tmp_path / "wa.db"
    Armazem(str(caminho)).fechar()
    assert (caminho.stat().st_mode & 0o777) == 0o600


def test_persiste_e_reabre(tmp_path: Path) -> None:
    caminho = str(tmp_path / "wa.db")
    a1 = Armazem(caminho)
    a1.aplicar_eventos([chat(), msg("m1", texto="orçamento aprovado")])
    a1.fechar()
    a2 = Armazem(caminho)
    assert [r["msg_id"] for r in a2.buscar("orcamento", {GRUPO})] == ["m1"]


def test_idempotencia(a: Armazem) -> None:
    lote = [chat(), msg("m1"), msg("m2", texto="outra")]
    assert a.aplicar_eventos(lote) == (3, 0)
    assert a.aplicar_eventos(lote) == (
        1,
        2,
    )  # só o evento de chat é reaplicável; mensagens repetidas ignoradas
    assert contar(a, "mensagens") == 2
    assert contar(a, "chats") == 1


def test_reenvio_nao_sobrescreve_texto(a: Armazem) -> None:
    a.aplicar_eventos([chat(), msg("m1", texto="original")])
    a.aplicar_eventos([msg("m1", texto="adulterado")])
    assert [r["trecho"] for r in a.buscar("original", {GRUPO})] == ["original"]
    assert a.buscar("adulterado", {GRUPO}) == []


MALFORMADOS: list[dict[str, object]] = [
    {"tipo": "desconhecido"},
    {},
    {"tipo": "mensagem"},
    msg("", texto="x"),
    msg("m", chat="lixo"),
    msg("m", ts="123"),
    msg("m", ts=True),
    msg("m", ts=-1),
    msg("m", ts=1_798_050_000_000),  # milissegundos
    msg("m", texto=5),
    msg("m", tipo_msg="video-gigante"),
    msg("m", origem="sei-la"),
    msg("m", de_mim="sim"),
    msg("m", remetente="Fulano"),
    {"tipo": "edicao", "msg_id": "m", "chat_jid": GRUPO},
    {"tipo": "apagada", "chat_jid": GRUPO},
    {"tipo": "chat", "chat_jid": GRUPO, "nome": 3},
    {"tipo": "membros", "chat_jid": GRUPO, "membros": "todos"},
    {"tipo": "membros", "chat_jid": GRUPO, "membros": [{"admin": False}]},
    {"tipo": "membros", "chat_jid": PRIV, "membros": []},
    {"tipo": "pessoa", "nome": "Sem identidade"},
    {"tipo": "pessoa", "numero": "abc"},
    {"tipo": "pessoa", "lid": "123@s.whatsapp.net"},
]


@pytest.mark.parametrize("ruim", MALFORMADOS)
def test_lote_com_evento_ruim_nao_grava_nada(a: Armazem, ruim: object) -> None:
    lote: list[Any] = [chat(), msg("ok1"), ruim, msg("ok2")]
    with pytest.raises(EventoInvalido) as exc:
        a.aplicar_eventos(lote)
    assert exc.value.indice == 2
    assert isinstance(exc.value, ValueError)
    for tabela in ("chats", "mensagens", "pessoas", "membros"):
        assert contar(a, tabela) == 0


def test_evento_nao_dict(a: Armazem) -> None:
    with pytest.raises(EventoInvalido) as exc:
        lote: list[Any] = [chat(), "texto"]
        a.aplicar_eventos(lote)
    assert exc.value.indice == 1


def test_lote_vazio(a: Armazem) -> None:
    assert a.aplicar_eventos([]) == (0, 0)


def test_guarda_so_texto_ou_legenda(a: Armazem) -> None:
    a.aplicar_eventos(
        [
            chat(),
            msg("img", tipo_msg="imagem", texto="legenda da foto"),
            msg("img2", tipo_msg="imagem", texto=None),
            msg("aud", tipo_msg="audio", texto=None, midia="BASE64", url="https://x"),
        ]
    )
    cols = {r[1] for r in a._con.execute("PRAGMA table_info(mensagens)")}
    assert not {"midia", "url", "midia_sha", "media_key"} & cols
    textos = dict(a._con.execute("SELECT msg_id, texto FROM mensagens").fetchall())
    assert textos == {"img": "legenda da foto", "img2": "", "aud": ""}
    assert [r["msg_id"] for r in a.buscar("legenda", {GRUPO})] == ["img"]


def test_exclusao_por_jid(a: Armazem) -> None:
    a.adicionar_exclusao(GRUPO)
    assert a.exclusoes()["jids"] == [GRUPO]
    lote: list[dict[str, object]] = [
        chat(),
        msg("m1"),
        {"tipo": "membros", "chat_jid": GRUPO, "membros": [{"jid": PRIV}]},
    ]
    assert a.aplicar_eventos(lote) == (0, 3)
    for tabela in ("chats", "mensagens", "membros", "pessoas"):
        assert contar(a, tabela) == 0


def test_exclusao_por_jid_normaliza_entrada(a: Armazem) -> None:
    a.adicionar_exclusao("5511900000001:4@c.us")
    assert a.exclusoes()["jids"] == [PRIV]
    assert a.aplicar_eventos([msg("m1", chat=PRIV)]) == (0, 1)
    with pytest.raises(ValueError, match="JID"):
        a.adicionar_exclusao("lixo")


@pytest.mark.parametrize("nome", ["Aprovações", "APROVACOES", "  aprovacoes ", "aprovaçÕes", "APROVAÇÕES"])
def test_exclusao_por_nome_aprovacoes(a: Armazem, nome: str) -> None:
    lote = [chat(GRUPO2, nome), msg("m1", chat=GRUPO2), msg("m2", chat=GRUPO2, texto="x")]
    assert a.aplicar_eventos(lote) == (0, 3)
    assert contar(a, "mensagens") == 0
    assert contar(a, "chats") == 0
    assert a.buscar("oi", {GRUPO2}) == []


def test_mensagem_antes_do_nome_e_depois_renomeado_para_excluido(a: Armazem) -> None:
    a.aplicar_eventos([msg("m1", chat=GRUPO2, texto="segredo")])
    assert contar(a, "mensagens") == 1
    assert a.aplicar_eventos([chat(GRUPO2, "Aprovações")]) == (0, 1)
    assert contar(a, "mensagens") == 0
    assert contar(a, "chats") == 0
    assert GRUPO2 in a.exclusoes()["jids"]
    assert a.aplicar_eventos([msg("m2", chat=GRUPO2)]) == (0, 1)
    integridade(a)


def test_grupo_renomeado_para_nome_nao_excluido_continua_gravando(a: Armazem) -> None:
    a.aplicar_eventos([chat(GRUPO, "Antigo"), msg("m1")])
    a.aplicar_eventos([chat(GRUPO, "Novo")])
    row: Any = a._con.execute("SELECT nome FROM chats WHERE jid=?", (GRUPO,)).fetchone()
    assert row[0] == "Novo"
    # nome nulo no evento não apaga o nome conhecido
    a.aplicar_eventos([chat(GRUPO, None)])
    row = a._con.execute("SELECT nome FROM chats WHERE jid=?", (GRUPO,)).fetchone()
    assert row[0] == "Novo"


def test_edicao_atualiza_fts_e_marca_editada(a: Armazem) -> None:
    a.aplicar_eventos([chat(), msg("m1", texto="valor antigo combinado")])
    assert a.aplicar_eventos(
        [{"tipo": "edicao", "msg_id": "m1", "chat_jid": GRUPO, "texto": "valor novo", "ts": T0 + 60}]
    ) == (1, 0)
    integridade(a)
    assert a.buscar("antigo", {GRUPO}) == []
    assert [r["msg_id"] for r in a.buscar("novo", {GRUPO})] == ["m1"]
    row: Any = a._con.execute("SELECT editada, texto FROM mensagens").fetchone()
    assert (row[0], row[1]) == (1, "valor novo")


def test_apagada_zera_texto_e_sai_do_fts(a: Armazem) -> None:
    a.aplicar_eventos([chat(), msg("m1", texto="confidencial xpto"), msg("m2", texto="xpto publico")])
    assert a.aplicar_eventos([{"tipo": "apagada", "msg_id": "m1", "chat_jid": GRUPO}]) == (1, 0)
    integridade(a)
    assert [r["msg_id"] for r in a.buscar("xpto", {GRUPO})] == ["m2"]
    assert a.buscar("confidencial", {GRUPO}) == []
    row: Any = a._con.execute("SELECT apagada, texto FROM mensagens WHERE msg_id='m1'").fetchone()
    assert (row[0], row[1]) == (1, "")
    assert [r["msg_id"] for r in a.thread(GRUPO, {GRUPO})] == ["m2"]
    # reenvio da apagada e edição posterior não ressuscitam o texto
    assert a.aplicar_eventos([{"tipo": "apagada", "msg_id": "m1", "chat_jid": GRUPO}]) == (0, 1)
    assert a.aplicar_eventos(
        [{"tipo": "edicao", "msg_id": "m1", "chat_jid": GRUPO, "texto": "ressuscitou", "ts": T0}]
    ) == (0, 1)
    assert a.buscar("ressuscitou", {GRUPO}) == []
    integridade(a)


def test_edicao_e_apagada_de_desconhecida_sao_ignoradas(a: Armazem) -> None:
    lote: list[dict[str, object]] = [
        chat(),
        {"tipo": "edicao", "msg_id": "nao-existe", "chat_jid": GRUPO, "texto": "x", "ts": T0},
        {"tipo": "apagada", "msg_id": "nao-existe", "chat_jid": GRUPO},
    ]
    assert a.aplicar_eventos(lote) == (1, 2)
    assert contar(a, "mensagens") == 0


def test_buscar_filtros_e_limites(a: Armazem) -> None:
    a.aplicar_eventos(
        [chat(), chat(GRUPO2, "Outro")]
        + [msg(f"m{i}", texto=f"pauta numero {i}", ts=T0 + i * 100) for i in range(5)]
        + [msg("o1", chat=GRUPO2, texto="pauta de outro", ts=T0)]
    )
    permitidos = {GRUPO, GRUPO2}
    tudo = a.buscar("pauta", permitidos)
    assert len(tudo) == 6
    item = next(r for r in tudo if r["msg_id"] == "m0")
    assert set(item) == {"msg_id", "chat", "chat_nome", "remetente", "de_mim", "ts", "trecho"}
    assert item["chat"] == GRUPO
    assert item["chat_nome"] == "Power Communication"
    assert item["remetente"] == "Fulano"
    assert item["de_mim"] is False
    assert item["ts"] == T0
    assert {r["chat"] for r in a.buscar("pauta", permitidos, chat=GRUPO2)} == {GRUPO2}
    assert {r["msg_id"] for r in a.buscar("pauta", permitidos, chat=GRUPO, desde=T0 + 200, ate=T0 + 300)} == {
        "m2",
        "m3",
    }
    assert len(a.buscar("pauta", permitidos, limite=2)) == 2
    assert a.buscar("pauta", set()) == []
    assert a.buscar("   ", permitidos) == []
    for ruim in (0, 51, -1):
        with pytest.raises(ValueError, match="limite"):
            a.buscar("pauta", permitidos, limite=ruim)
    with pytest.raises(ValueError, match="termos"):
        a.buscar(" ".join(f"t{i}" for i in range(21)), permitidos)


def test_buscar_chat_fora_de_permitidos_devolve_vazio(a: Armazem) -> None:
    a.aplicar_eventos([chat(), chat(GRUPO2, "Outro"), msg("m1", texto="pauta"), msg("o1", GRUPO2, "pauta")])
    assert a.buscar("pauta", {GRUPO}, chat=GRUPO2) == []
    assert [r["chat"] for r in a.buscar("pauta", {GRUPO})] == [GRUPO]


def test_buscar_de_mim(a: Armazem) -> None:
    a.aplicar_eventos([chat(), msg("m1", texto="eu falei", de_mim=True, remetente=None)])
    [r] = a.buscar("falei", {GRUPO})
    assert r["de_mim"] is True


def test_thread_ordem_limite_e_ate(a: Armazem) -> None:
    a.aplicar_eventos([chat()] + [msg(f"m{i}", texto=f"texto {i}", ts=T0 + i) for i in range(10)])
    ultimas = a.thread(GRUPO, {GRUPO}, limite=3)
    assert [r["msg_id"] for r in ultimas] == ["m7", "m8", "m9"]
    ate = a.thread(GRUPO, {GRUPO}, ate=T0 + 4, limite=3)
    assert [r["msg_id"] for r in ate] == ["m2", "m3", "m4"]
    assert ate[0]["texto"] == "texto 2"
    assert len(a.thread(GRUPO, {GRUPO})) == 10
    assert a.thread(GRUPO, set()) == []
    assert a.thread(GRUPO, {GRUPO2}) == []
    for ruim in (0, 101):
        with pytest.raises(ValueError, match="limite"):
            a.thread(GRUPO, {GRUPO}, limite=ruim)


def test_esquecer_conversa_grupo(a: Armazem) -> None:
    a.aplicar_eventos(
        [
            chat(),
            {"tipo": "membros", "chat_jid": GRUPO, "membros": [{"jid": PRIV, "numero": "5511900000001"}]},
            msg("m1", texto="apagar isto"),
            msg("m2", texto="e isto"),
            chat(GRUPO2, "Fica"),
            msg("o1", GRUPO2, "fica aqui"),
        ]
    )
    cont = a.esquecer_conversa(GRUPO)
    assert cont["mensagens"] == 2
    assert cont["conversas"] == 1
    integridade(a)
    assert a.buscar("apagar", {GRUPO, GRUPO2}) == []
    assert [r["msg_id"] for r in a.buscar("fica", {GRUPO, GRUPO2})] == ["o1"]
    assert contar(a, "membros") == 0
    assert GRUPO in a.exclusoes()["jids"]
    assert a.aplicar_eventos([msg("m3")]) == (0, 1)


def test_esquecer_conversa_privada_apaga_as_duas_formas(a: Armazem) -> None:
    lid = "99887766@lid"
    a.aplicar_eventos(
        [
            {"tipo": "pessoa", "numero": "5511900000001", "lid": lid, "nome": "Fulano"},
            msg("p1", chat=PRIV, texto="por numero"),
            msg("p2", chat=lid, texto="por lid"),
        ]
    )
    cont = a.esquecer_conversa(lid)
    assert cont["mensagens"] == 2
    assert contar(a, "mensagens") == 0
    assert {PRIV, lid} <= set(a.exclusoes()["jids"])
    integridade(a)


def test_esquecer_conversa_invalido(a: Armazem) -> None:
    with pytest.raises(ValueError, match="JID"):
        a.esquecer_conversa("lixo")


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    st.sets(st.sampled_from(["g1", "g2", "g3", "priv_num", "priv_lid", "inexistente"])), st.text(max_size=30)
)
def test_propriedade_buscar_nunca_devolve_fora_de_permitidos(
    a: Armazem, escolhidos: set[str], q: str
) -> None:
    jids = {
        "g1": "120363000000000011@g.us",
        "g2": "120363000000000012@g.us",
        "g3": "120363000000000013@g.us",
        "priv_num": PRIV,
        "priv_lid": "55501@lid",
        "inexistente": "120363000000000099@g.us",
    }
    if contar(a, "mensagens") == 0:
        eventos: list[dict[str, object]] = [{"tipo": "pessoa", "numero": "5511900000001", "lid": "55501@lid"}]
        for nome, jid in jids.items():
            if nome != "inexistente":
                eventos.append(msg(f"a-{nome}", chat=jid, texto="alfa beta gamma"))
                eventos.append(msg(f"b-{nome}", chat=jid, texto="alfa delta"))
        a.aplicar_eventos(eventos)
    permitidos = {jids[n] for n in escolhidos}
    for consulta in ("alfa", q):
        try:
            achados = a.buscar(consulta, permitidos)
        except ValueError:
            continue  # mais de 20 termos
        assert all(r["chat"] in permitidos for r in achados)
        for jid in jids.values():
            try:
                outros = a.buscar(consulta, permitidos, chat=jid)
                thread = a.thread(jid, permitidos)
            except ValueError:
                continue
            assert all(r["chat"] in permitidos for r in outros)
            assert all(r["chat"] in permitidos for r in thread)
            if jid not in permitidos and not (
                jid in (PRIV, "55501@lid") and permitidos & {PRIV, "55501@lid"}
            ):
                assert outros == []
                assert thread == []
