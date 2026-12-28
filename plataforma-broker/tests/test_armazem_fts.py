from pathlib import Path
from typing import Any

import pytest

from plataforma_broker.armazem import Armazem, fts_literal

GRUPO = "120363000000000001@g.us"
T0 = 1_798_050_000


@pytest.mark.parametrize(
    ("entrada", "esperado"),
    [
        ("foo", '"foo"'),
        ("foo*", '"foo*"'),
        ("a OR b", '"a" "OR" "b"'),
        ("NEAR(a b)", '"NEAR(a" "b)"'),
        ("col:x", '"col:x"'),
        ('"', ""),
        ('""', ""),
        ('"a"', '"a"'),
        ('a"b c', '"ab" "c"'),
        ("'; DROP TABLE mensagens; --", '"\';" "DROP" "TABLE" "mensagens;" "--"'),
        ("", ""),
        ("   \t\n ", ""),
        ("  dois   espacos  ", '"dois" "espacos"'),
        ("a\x00b", '"ab"'),
    ],
)
def test_fts_literal(entrada: str, esperado: str) -> None:
    assert fts_literal(entrada) == esperado


def test_fts_literal_limite_de_termos() -> None:
    assert len(fts_literal(" ".join(f"t{i}" for i in range(20))).split()) == 20
    with pytest.raises(ValueError, match="termos"):
        fts_literal(" ".join(f"t{i}" for i in range(21)))
    with pytest.raises(ValueError, match="termos"):
        fts_literal(" ".join(f"t{i}" for i in range(1000)))


@pytest.fixture
def a(tmp_path: Path) -> Armazem:
    arm = Armazem(str(tmp_path / "wa.db"))
    textos = ["foo", "foobar", "a", "b", "x", "a OR b", "um dois tres", "tabela mensagens", "col"]
    eventos: list[dict[str, object]] = [{"tipo": "chat", "chat_jid": GRUPO, "nome": "G", "grupo": True}]
    for i, t in enumerate(textos):
        eventos.append(
            {
                "tipo": "mensagem",
                "msg_id": f"m{i}",
                "chat_jid": GRUPO,
                "de_mim": True,
                "ts": T0 + i,
                "texto": t,
            }
        )
    arm.aplicar_eventos(eventos)
    return arm


def achados(a: Armazem, q: str) -> set[str]:
    return {str(r["trecho"]) for r in a.buscar(q, {GRUPO})}


def test_prefixo_nao_expande(a: Armazem) -> None:
    assert achados(a, "foo*") == {"foo"}  # não casa "foobar"
    assert achados(a, "foo") == {"foo"}


def test_operadores_viram_literais(a: Armazem) -> None:
    assert achados(a, "a OR b") == {"a OR b"}  # E implícito com o termo "OR": só quem tem os três
    assert achados(a, "a AND b") == set()
    assert achados(a, "NOT foo") == set()
    assert achados(a, "NEAR(um dois)") == set()
    assert achados(a, "col:x") == set()
    assert achados(a, "^foo") == {"foo"}
    assert achados(a, "(foo)") == {"foo"}
    assert achados(a, "texto: foo") == set()


@pytest.mark.parametrize(
    "q", ['"', "'; DROP TABLE mensagens; --", "", "   ", '")', "\\", "*", "a b c d e f g", "--"]
)
def test_payloads_hostis_nao_quebram_nem_apagam(a: Armazem, q: str) -> None:
    a.buscar(q, {GRUPO})
    row: Any = a._con.execute("SELECT count(*) FROM mensagens").fetchone()
    assert row[0] == 9
    a._con.execute("INSERT INTO mensagens_fts(mensagens_fts) VALUES('integrity-check')")


def test_acentos_e_caixa(a: Armazem) -> None:
    a.aplicar_eventos(
        [
            {
                "tipo": "mensagem",
                "msg_id": "ac",
                "chat_jid": GRUPO,
                "de_mim": True,
                "ts": T0,
                "texto": "Reunião Aprovações",
            }
        ]
    )
    assert achados(a, "reuniao") == {"Reunião Aprovações"}
    assert achados(a, "APROVACOES") == {"Reunião Aprovações"}
