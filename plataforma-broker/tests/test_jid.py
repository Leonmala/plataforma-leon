import pytest
from hypothesis import given
from hypothesis import strategies as st

from plataforma_broker.jid import canonico, eh_grupo, eh_lid, numero_de

NUM = "5511900000001"


@pytest.mark.parametrize(
    ("entrada", "esperado"),
    [
        (f"{NUM}@s.whatsapp.net", f"{NUM}@s.whatsapp.net"),
        (f"{NUM}:12@s.whatsapp.net", f"{NUM}@s.whatsapp.net"),
        (f"{NUM}@c.us", f"{NUM}@s.whatsapp.net"),
        (f"{NUM}:3@c.us", f"{NUM}@s.whatsapp.net"),
        (f"{NUM}@S.WhatsApp.NET", f"{NUM}@s.whatsapp.net"),
        ("123456789@lid", "123456789@lid"),
        ("123456789:7@LID", "123456789@lid"),
        ("120363000000000001@g.us", "120363000000000001@g.us"),
        ("  120363000000000001@G.US  ", "120363000000000001@g.us"),
        ("5511900000001-1600000000@g.us", "5511900000001-1600000000@g.us"),
    ],
)
def test_canonico(entrada: str, esperado: str) -> None:
    assert canonico(entrada) == esperado


@pytest.mark.parametrize(
    "ruim",
    [
        "",
        "   ",
        "semarroba",
        "@s.whatsapp.net",
        ":3@s.whatsapp.net",
        "a@b@c",
        f"{NUM}@outro.dominio",
        "x y@lid",
    ],
)
def test_canonico_invalido(ruim: str) -> None:
    with pytest.raises(ValueError, match="JID"):
        canonico(ruim)


def test_predicados_e_numero() -> None:
    assert eh_grupo("120363000000000001@g.us")
    assert not eh_grupo(f"{NUM}@s.whatsapp.net")
    assert eh_lid("123@lid")
    assert eh_lid("123:4@lid")
    assert not eh_lid(f"{NUM}@c.us")
    assert numero_de(f"{NUM}:9@c.us") == NUM
    assert numero_de("123@lid") is None
    assert numero_de("120363000000000001@g.us") is None


@pytest.mark.parametrize("ruim", ["", "lixo", "a@b"])
def test_predicados_nao_levantam_com_jid_invalido(ruim: str) -> None:
    assert eh_grupo(ruim) is False
    assert eh_lid(ruim) is False
    assert numero_de(ruim) is None


@given(st.text(max_size=40))
def test_canonico_idempotente_ou_erro(texto: str) -> None:
    try:
        c = canonico(texto)
    except ValueError:
        return
    assert canonico(c) == c
    assert ":" not in c
