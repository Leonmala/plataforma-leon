from pathlib import Path
from typing import Any

import pytest

from plataforma_broker.armazem import Armazem

G = "120363000000000001@g.us"
G2 = "120363000000000002@g.us"
NOME = "Power Communication"

NUM_A, LID_A = "5511900000001", "1001@lid"  # membro conhecido pelas duas formas
NUM_B, LID_B = "5511900000002", "1002@lid"  # membro que chega só por LID
NUM_C, LID_C = "5511900000003", "1003@lid"  # membro que chega só por número
NUM_D = "5511900000009"  # dono (Leon)
NUM_X, LID_X = "5511900000007", "1007@lid"  # fora do grupo
T0 = 1_798_050_000


def jn(n: str) -> str:
    return f"{n}@s.whatsapp.net"


def membro(numero: str | None = None, lid: str | None = None, admin: bool = False) -> dict[str, object]:
    return {"jid": jn(numero) if numero else lid, "numero": numero, "lid": lid, "admin": admin}


def membros(grupo: str, *lista: dict[str, object]) -> dict[str, object]:
    return {"tipo": "membros", "chat_jid": grupo, "membros": list(lista)}


def chat(jid: str, nome: str, grupo: bool = True) -> dict[str, object]:
    return {"tipo": "chat", "chat_jid": jid, "nome": nome, "grupo": grupo}


def pessoa(numero: str | None, lid: str | None, nome: str | None = None) -> dict[str, object]:
    return {"tipo": "pessoa", "numero": numero, "lid": lid, "nome": nome}


def msg(
    msg_id: str, chat_jid: str, texto: str, ts: int = T0, remetente: dict[str, object] | None = None
) -> dict[str, object]:
    return {
        "tipo": "mensagem",
        "msg_id": msg_id,
        "chat_jid": chat_jid,
        "de_mim": False,
        "ts": ts,
        "remetente": remetente,
        "tipo_msg": "texto",
        "texto": texto,
        "origem": "historico",
    }


def integridade(a: Armazem) -> None:
    a._con.execute("INSERT INTO mensagens_fts(mensagens_fts) VALUES('integrity-check')")


def contar(a: Armazem, tabela: str) -> int:
    row: Any = a._con.execute(f"SELECT count(*) FROM {tabela}").fetchone()  # noqa: S608
    return int(row[0])


@pytest.fixture
def a(tmp_path: Path) -> Armazem:
    arm = Armazem(str(tmp_path / "wa.db"), dono_numero=NUM_D)
    arm.aplicar_eventos(
        [
            chat(G, NOME),
            membros(G, membro(NUM_A, LID_A), membro(lid=LID_B), membro(NUM_C), membro(NUM_D, admin=True)),
            pessoa(NUM_A, LID_A, "Ana"),
        ]
    )
    return arm


def resolver_por_nome(a: Armazem) -> set[str]:
    return a.resolver_conversas([], [], [NOME])


def test_grupo_por_nome_mais_privados_dos_membros(a: Armazem) -> None:
    perm = resolver_por_nome(a)
    assert G in perm
    assert {jn(NUM_A), LID_A} <= perm  # as duas formas
    assert LID_B in perm  # só conhecemos o LID
    assert jn(NUM_C) in perm
    assert jn(NUM_D) not in perm  # dono nunca abre privado
    assert jn(NUM_X) not in perm and LID_X not in perm
    assert a.ultimos_avisos == []


def test_grupo_por_jid_equivale_ao_por_nome(a: Armazem) -> None:
    assert a.resolver_conversas([], [G], []) == resolver_por_nome(a)


def test_so_conversas_exatas_nao_abre_privados(a: Armazem) -> None:
    assert a.resolver_conversas([G], [], []) == {G}
    assert a.resolver_conversas([jn(NUM_A)], [], []) == {jn(NUM_A), LID_A}
    assert a.resolver_conversas([LID_A], [], []) == {jn(NUM_A), LID_A}
    assert a.resolver_conversas([f"{NUM_A}:7@c.us"], [], []) == {jn(NUM_A), LID_A}
    assert a.resolver_conversas([], [], []) == set()


def test_membro_por_lid_e_privado_chega_por_numero(a: Armazem) -> None:
    antes = resolver_por_nome(a)
    assert jn(NUM_B) not in antes  # sem mapeamento ainda: não adivinha
    a.aplicar_eventos([msg("b1", jn(NUM_B), "oi, sou o B")])
    assert a.buscar("sou", antes) == []
    a.aplicar_eventos([pessoa(NUM_B, LID_B, "Beto")])  # mapeamento chega depois
    depois = resolver_por_nome(a)
    assert {jn(NUM_B), LID_B} <= depois
    assert [r["msg_id"] for r in a.buscar("sou", depois)] == ["b1"]
    assert [r["chat"] for r in a.buscar("sou", depois)] == [jn(NUM_B)]


def test_membro_por_numero_e_privado_chega_por_lid(a: Armazem) -> None:
    a.aplicar_eventos([pessoa(NUM_C, LID_C), msg("c1", LID_C, "mensagem do C por lid")])
    perm = resolver_por_nome(a)
    assert {jn(NUM_C), LID_C} <= perm
    assert [r["msg_id"] for r in a.buscar("mensagem", perm)] == ["c1"]


def test_mapeamento_pelo_evento_membros_e_pela_mensagem(a: Armazem) -> None:
    # membros traz número e LID do mesmo membro -> liga
    a.aplicar_eventos([membros(G, membro(NUM_B, LID_B), membro(NUM_A, LID_A))])
    assert {jn(NUM_B), LID_B} <= resolver_por_nome(a)
    # remetente de mensagem de grupo com número e LID também liga
    a.aplicar_eventos(
        [
            membros(G, membro(NUM_B, LID_B), membro(lid="1004@lid")),
            msg(
                "g1",
                G,
                "do novo",
                remetente={"jid": "1004@lid", "numero": "5511900000004", "lid": "1004@lid"},
            ),
        ]
    )
    perm = resolver_por_nome(a)
    assert {jn("5511900000004"), "1004@lid"} <= perm


def test_privado_chegando_por_lid_com_remetente_numero_liga_as_formas(a: Armazem) -> None:
    a.aplicar_eventos(
        [
            msg(
                "b1",
                LID_B,
                "privado novo",
                remetente={"jid": None, "numero": NUM_B, "lid": None, "nome": "Beto"},
            )
        ]
    )
    assert {jn(NUM_B), LID_B} <= resolver_por_nome(a)


def test_nome_ambiguo_nega_e_avisa(a: Armazem) -> None:
    a.aplicar_eventos([chat(G2, "power communication"), membros(G2, membro(NUM_X, LID_X))])
    perm = a.resolver_conversas([jn(NUM_D)], [], [NOME])
    assert G not in perm and G2 not in perm
    assert jn(NUM_A) not in perm and jn(NUM_X) not in perm
    assert perm == {jn(NUM_D)}  # conversas exatas continuam valendo
    assert len(a.ultimos_avisos) == 1
    assert NOME in a.ultimos_avisos[0]
    # por JID continua funcionando; avisos zeram a cada chamada
    assert G in a.resolver_conversas([], [G], [])
    assert a.ultimos_avisos == []


def test_nome_inexistente_gera_aviso_e_nao_permite_nada(a: Armazem) -> None:
    assert a.resolver_conversas([], [], ["Grupo Que Nao Existe"]) == set()
    assert len(a.ultimos_avisos) == 1


def test_nome_comparado_sem_acento_e_caixa(a: Armazem) -> None:
    a.aplicar_eventos([chat(G2, "Reunião Geral"), membros(G2, membro(NUM_X, LID_X))])
    perm = a.resolver_conversas([], [], ["REUNIAO geral"])
    assert G2 in perm and jn(NUM_X) in perm and LID_X in perm


def test_dono_nao_abre_privado_nem_pelo_lid(a: Armazem) -> None:
    a.aplicar_eventos(
        [pessoa(NUM_D, "1009@lid", "Leon"), membros(G, membro(lid="1009@lid"), membro(NUM_A, LID_A))]
    )
    perm = resolver_por_nome(a)
    assert jn(NUM_D) not in perm
    assert "1009@lid" not in perm
    assert {jn(NUM_A), LID_A} <= perm


def test_dono_aceita_formato_jid(tmp_path: Path) -> None:
    arm = Armazem(str(tmp_path / "x.db"), dono_numero=f"{NUM_D}:3@c.us")
    arm.aplicar_eventos([chat(G, NOME), membros(G, membro(NUM_D), membro(NUM_A))])
    perm = arm.resolver_conversas([], [G], [])
    assert jn(NUM_D) not in perm
    assert jn(NUM_A) in perm


def test_sem_dono_configurado_o_dono_conta_como_membro(tmp_path: Path) -> None:
    arm = Armazem(str(tmp_path / "x.db"))
    arm.aplicar_eventos([chat(G, NOME), membros(G, membro(NUM_D))])
    assert jn(NUM_D) in arm.resolver_conversas([], [G], [])


def test_membro_removido_perde_o_privado(a: Armazem) -> None:
    assert jn(NUM_C) in resolver_por_nome(a)
    a.aplicar_eventos([membros(G, membro(NUM_A, LID_A), membro(lid=LID_B), membro(NUM_D))])
    perm = resolver_por_nome(a)
    assert jn(NUM_C) not in perm
    assert {jn(NUM_A), LID_A} <= perm


def test_membros_substitui_lista_inteira_e_entrada_vazia(a: Armazem) -> None:
    a.aplicar_eventos([membros(G)])
    assert resolver_por_nome(a) == {G}


def test_exclusoes_sempre_removidas(a: Armazem) -> None:
    a.adicionar_exclusao(jn(NUM_A))
    perm = resolver_por_nome(a)
    assert jn(NUM_A) not in perm and LID_A not in perm  # as duas formas
    assert jn(NUM_C) in perm
    assert a.resolver_conversas([jn(NUM_A)], [], []) == set()
    a.adicionar_exclusao(G)
    assert a.resolver_conversas([G], [G], [NOME]) == set()  # grupo excluído não abre privados
    assert a.resolver_conversas([jn(NUM_C)], [], []) == {jn(NUM_C)}


def test_exclusao_por_lid_remove_tambem_a_forma_numero(a: Armazem) -> None:
    a.adicionar_exclusao(LID_A)
    assert a.resolver_conversas([jn(NUM_A)], [], []) == set()


def test_resolver_ignora_jid_invalido_com_aviso(a: Armazem) -> None:
    assert a.resolver_conversas(["lixo", G], [], []) == {G}
    assert any("lixo" in av for av in a.ultimos_avisos)


def test_conversas_unifica_privado_numero_e_lid(a: Armazem) -> None:
    a.aplicar_eventos(
        [
            msg("p1", jn(NUM_A), "por numero", ts=T0 + 1),
            msg("p2", LID_A, "por lid", ts=T0 + 5),
            msg("g1", G, "no grupo", ts=T0 + 3),
        ]
    )
    perm = resolver_por_nome(a)
    todas = a.conversas(perm)
    por_chat = {c["chat"]: c for c in todas}
    assert set(por_chat) == {G, jn(NUM_A)}  # uma entrada só para a Ana
    ana = por_chat[jn(NUM_A)]
    assert set(ana) == {"chat", "nome", "grupo", "ultima_ts", "total_msgs"}
    assert (ana["total_msgs"], ana["ultima_ts"], ana["grupo"], ana["nome"]) == (2, T0 + 5, False, "Ana")
    assert (por_chat[G]["total_msgs"], por_chat[G]["grupo"], por_chat[G]["nome"]) == (1, True, NOME)
    assert [c["chat"] for c in todas] == [jn(NUM_A), G]  # mais recente primeiro
    assert len(a.conversas(None)) == 2
    assert a.conversas(set()) == []


def test_conversas_so_mostra_forma_permitida(a: Armazem) -> None:
    a.aplicar_eventos([msg("p1", jn(NUM_A), "x"), msg("p2", LID_A, "y")])
    [c] = a.conversas({LID_A})
    assert c["chat"] == LID_A  # nunca revela a forma que não está em permitidos
    assert c["total_msgs"] == 1


def test_thread_privado_junta_as_duas_formas(a: Armazem) -> None:
    a.aplicar_eventos(
        [
            msg("p1", jn(NUM_A), "um", ts=T0 + 1),
            msg("p2", LID_A, "dois", ts=T0 + 2),
            msg("p3", jn(NUM_A), "tres", ts=T0 + 3),
        ]
    )
    perm = resolver_por_nome(a)
    for forma in (jn(NUM_A), LID_A):
        t = a.thread(forma, perm)
        assert [r["texto"] for r in t] == ["um", "dois", "tres"]
        assert {r["chat"] for r in t} == {jn(NUM_A)}
    # só a forma LID permitida: não vaza o número
    t = a.thread(jn(NUM_A), {LID_A})
    assert [r["texto"] for r in t] == ["dois"]
    assert {r["chat"] for r in t} == {LID_A}


def test_buscar_privado_nao_vaza_para_quem_nao_tem_permissao(a: Armazem) -> None:
    a.aplicar_eventos([msg("p1", jn(NUM_A), "segredo do privado"), msg("g1", G, "segredo do grupo")])
    assert [r["msg_id"] for r in a.buscar("segredo", {G})] == ["g1"]
    assert a.thread(jn(NUM_A), {G}) == []
    assert a.buscar("segredo", {G}, chat=jn(NUM_A)) == []


def test_esquecer_pessoa(a: Armazem) -> None:
    a.aplicar_eventos(
        [
            msg("p1", jn(NUM_A), "privado numero zeta", ts=T0 + 1),
            msg("p2", LID_A, "privado lid zeta", ts=T0 + 2),
            msg("g1", G, "grupo da ana zeta", remetente={"jid": jn(NUM_A), "numero": NUM_A, "lid": LID_A}),
            msg("g2", G, "grupo do c zeta", remetente={"jid": jn(NUM_C), "numero": NUM_C}),
        ]
    )
    perm = resolver_por_nome(a)
    assert len(a.buscar("zeta", perm)) == 4
    cont = a.esquecer_pessoa(NUM_A)
    assert cont["mensagens"] == 3  # 2 no privado + 1 no grupo
    assert cont["conversas"] == 2
    assert cont["pessoas"] == 1
    assert cont["membros"] == 1
    integridade(a)
    assert [r["msg_id"] for r in a.buscar("zeta", perm)] == ["g2"]
    assert {jn(NUM_A), LID_A} <= set(a.exclusoes()["jids"])
    row: Any = a._con.execute(
        "SELECT count(*) FROM pessoas WHERE numero=? OR lid=?", (NUM_A, LID_A)
    ).fetchone()
    assert row[0] == 0
    perm2 = resolver_por_nome(a)
    assert jn(NUM_A) not in perm2 and LID_A not in perm2
    assert jn(NUM_C) in perm2
    # não volta a ser gravada: privado, grupo, pessoa e membros
    novos = [
        msg("n1", jn(NUM_A), "volta zeta"),
        msg("n2", LID_A, "volta zeta"),
        msg("n3", G, "volta zeta", remetente={"jid": LID_A, "numero": None, "lid": LID_A}),
        pessoa(NUM_A, LID_A, "Ana"),
        membros(G, membro(NUM_A, LID_A), membro(NUM_C)),
    ]
    assert a.aplicar_eventos(novos) == (1, 4)  # só o evento de membros é aceito (sem a Ana)
    assert contar(a, "pessoas") >= 1
    assert a._con.execute("SELECT 1 FROM pessoas WHERE numero=? OR lid=?", (NUM_A, LID_A)).fetchone() is None
    assert [r["msg_id"] for r in a.buscar("zeta", resolver_por_nome(a))] == ["g2"]
    integridade(a)


def test_esquecer_pessoa_por_lid_e_desconhecida(a: Armazem) -> None:
    cont = a.esquecer_pessoa(LID_A)
    assert cont["pessoas"] == 1
    assert {jn(NUM_A), LID_A} <= set(a.exclusoes()["jids"])
    desconhecida = a.esquecer_pessoa("5511900000055")
    assert desconhecida == {"mensagens": 0, "conversas": 0, "membros": 0, "pessoas": 0}
    assert jn("5511900000055") in a.exclusoes()["jids"]
    assert a.aplicar_eventos([msg("z", jn("5511900000055"), "x")]) == (0, 1)
    with pytest.raises(ValueError, match="JID|número"):
        a.esquecer_pessoa("lixo")


def test_esquecer_pessoa_so_por_lid_sem_mapeamento(a: Armazem) -> None:
    a.aplicar_eventos([msg("l1", "5555@lid", "so lid")])
    cont = a.esquecer_pessoa("5555@lid")
    assert cont["mensagens"] == 1
    assert "5555@lid" in a.exclusoes()["jids"]
    integridade(a)


def test_mesclar_pessoas_quando_o_mapeamento_chega_depois(a: Armazem) -> None:
    a.aplicar_eventos([msg("p1", jn("5511900000050"), "ola"), msg("p2", "1050@lid", "ola de novo")])
    assert resolver_por_nome(a).isdisjoint({jn("5511900000050"), "1050@lid"})
    a.aplicar_eventos([pessoa("5511900000050", "1050@lid", "Zé")])
    [c] = [c for c in a.conversas(None) if not c["grupo"] and c["nome"] == "Zé"]
    assert c["total_msgs"] == 2


def test_membros_unifica_pessoa_duplicada_sem_violar_chaves(a: Armazem) -> None:
    # B existe como membro só por LID; depois aparece número+LID no mesmo evento
    a.aplicar_eventos([membros(G, membro(lid=LID_B), membro(NUM_B)), pessoa(NUM_B, LID_B)])
    assert {jn(NUM_B), LID_B} <= resolver_por_nome(a)
    row: Any = a._con.execute(
        "SELECT count(*) FROM pessoas WHERE numero=? OR lid=?", (NUM_B, LID_B)
    ).fetchone()
    assert row[0] == 1
    row = a._con.execute("SELECT count(*) FROM membros WHERE grupo_jid=?", (G,)).fetchone()
    assert row[0] == 1  # o evento substituiu a lista; as duas entradas de B viraram uma só após a mescla
