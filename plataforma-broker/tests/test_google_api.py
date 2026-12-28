"""ApiGoogle: chamada autenticada reutilizável (GET/POST) com refresh automático; base do envio futuro."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from plataforma_broker.google_api import ApiGoogle
from plataforma_broker.google_auth import ContaGoogle, GoogleIndisponivel, GoogleNaoAutorizado
from tests.fakes_google import ACCESS_1, ACCESS_2, CLIENTE_JSON, ESCOPOS_TEXTO, REFRESH, FakeGoogle

ENVIO = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
PERFIL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
RELOGIO = 1_800_000_000.0


def _montar(tmp_path: Path, fake: FakeGoogle, *, expira_em: float = 3600.0) -> ApiGoogle:
    pasta = tmp_path / "google"
    pasta.mkdir(mode=0o700)
    (pasta / "cliente.json").write_text(json.dumps(CLIENTE_JSON))
    (pasta / "token.json").write_text(
        json.dumps(
            {
                "access_token": ACCESS_1,
                "refresh_token": REFRESH,
                "expires_at": RELOGIO + expira_em,
                "scope": ESCOPOS_TEXTO,
                "conta": "dona@exemplo.com",
            }
        )
    )
    return ApiGoogle(ContaGoogle(pasta, fake, lambda: RELOGIO), fake)


@pytest.fixture
def fake() -> FakeGoogle:
    return FakeGoogle()


def test_post_json_envia_bearer_e_corpo_json(tmp_path: Path, fake: FakeGoogle) -> None:
    api = _montar(tmp_path, fake)
    dados = api.post_json(ENVIO, {"raw": "QUJD"})
    assert dados["id"]
    chamada = fake.chamadas[-1]
    assert chamada["metodo"] == "POST" and chamada["url"] == ENVIO
    assert chamada["cabecalhos"] == {"Authorization": f"Bearer {ACCESS_1}"}
    assert chamada["json"] == {"raw": "QUJD"} and chamada["formulario"] == {}


def test_get_json_com_parametros_e_404_vira_none(tmp_path: Path, fake: FakeGoogle) -> None:
    api = _montar(tmp_path, fake)
    perfil = api.get_json(PERFIL)
    assert perfil is not None and perfil["emailAddress"] == "dona@exemplo.com"
    assert api.get_json("https://gmail.googleapis.com/gmail/v1/users/me/messages/c0ffee00c0ffee99") is None
    api.get_json(PERFIL, [("a", "b c")])
    assert fake.chamadas[-1]["url"] == f"{PERFIL}?a=b+c"


def test_token_vencido_renova_antes_de_chamar(tmp_path: Path, fake: FakeGoogle) -> None:
    api = _montar(tmp_path, fake, expira_em=10.0)  # menos de 60 s de folga
    api.post_json(ENVIO, {"raw": "x"})
    assert fake.chamadas[0]["formulario"]["grant_type"] == "refresh_token"
    assert fake.chamadas[-1]["cabecalhos"]["Authorization"] == f"Bearer {ACCESS_2}"


def test_401_renova_uma_vez_e_repete(tmp_path: Path, fake: FakeGoogle) -> None:
    api = _montar(tmp_path, fake)
    fake.access_valido = ACCESS_2  # o Google invalidou o ACCESS_1 por fora
    assert api.post_json(ENVIO, {"raw": "x"})["id"]
    refrescos = [c for c in fake.chamadas if c["formulario"].get("grant_type") == "refresh_token"]
    assert len(refrescos) == 1
    assert [
        c["cabecalhos"]["Authorization"] for c in fake.chamadas if c["metodo"] == "POST" and c["json"]
    ] == [
        f"Bearer {ACCESS_1}",
        f"Bearer {ACCESS_2}",
    ]


def test_401_persistente_vira_nao_autorizado_sem_laco(tmp_path: Path, fake: FakeGoogle) -> None:
    api = _montar(tmp_path, fake)
    fake.access_valido = "OUTRO"
    fake.refresh_invalida_access = True
    with pytest.raises(GoogleNaoAutorizado):
        api.post_json(ENVIO, {"raw": "x"})
    assert len([c for c in fake.chamadas if c["formulario"].get("grant_type") == "refresh_token"]) == 1
    assert len([c for c in fake.chamadas if c["json"] is not None]) == 2


def test_requisitar_devolve_o_status_para_quem_chamou_decidir(tmp_path: Path, fake: FakeGoogle) -> None:
    api = _montar(tmp_path, fake)
    fake.status_gmail = 403
    r = api.requisitar("GET", PERFIL)
    assert r.status == 403


@pytest.mark.parametrize("status", [400, 403, 429, 500])
def test_post_json_com_erro_do_google_nao_vaza_o_corpo(tmp_path: Path, fake: FakeGoogle, status: int) -> None:
    api = _montar(tmp_path, fake)
    fake.status_gmail = status
    with pytest.raises(GoogleIndisponivel) as e:
        api.get_json(PERFIL)
    assert "SEGREDO-DO-ERRO-DO-GOOGLE" not in str(e.value) and ACCESS_1 not in str(e.value)


def test_rede_fora_vira_indisponivel_sem_detalhe(tmp_path: Path, fake: FakeGoogle) -> None:
    api = _montar(tmp_path, fake)
    fake.erro_rede = True
    with pytest.raises(GoogleIndisponivel) as e:
        api.post_json(ENVIO, {"raw": "x"})
    assert ACCESS_1 not in str(e.value) and "simulada" not in str(e.value)


def test_sem_token_vira_nao_autorizado(tmp_path: Path, fake: FakeGoogle) -> None:
    pasta = tmp_path / "google"
    pasta.mkdir()
    api = ApiGoogle(ContaGoogle(pasta, fake, lambda: RELOGIO), fake)
    with pytest.raises(GoogleNaoAutorizado):
        api.post_json(ENVIO, {"raw": "x"})
    assert fake.chamadas == []
