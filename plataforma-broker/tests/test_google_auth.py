"""OAuth installed-app com PKCE (gmail.readonly + gmail.send), token em arquivo 0600 e refresh automático."""

from __future__ import annotations

import base64
import hashlib
import json
import stat
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

import pytest

from plataforma_broker.google_auth import (
    ESCOPOS,
    AutorizacaoInvalida,
    ContaGoogle,
    GoogleIndisponivel,
    GoogleNaoAutorizado,
)
from tests.fakes_google import (
    ACCESS_1,
    ACCESS_2,
    CLIENTE_JSON,
    CODIGO,
    ESCOPO_ENVIO,
    ESCOPO_LEITURA,
    REFRESH,
    SEGREDO_CLIENTE,
    FakeGoogle,
)


class Relogio:
    def __init__(self) -> None:
        self.agora = 1_800_000_000.0

    def __call__(self) -> float:
        return self.agora


def modo(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


@pytest.fixture
def pasta(tmp_path: Path) -> Path:
    p = tmp_path / "google"
    p.mkdir(mode=0o700)
    (p / "cliente.json").write_text(json.dumps(CLIENTE_JSON))
    (p / "cliente.json").chmod(0o600)
    return p


@pytest.fixture
def fake() -> FakeGoogle:
    return FakeGoogle()


@pytest.fixture
def relogio() -> Relogio:
    return Relogio()


@pytest.fixture
def conta(pasta: Path, fake: FakeGoogle, relogio: Relogio) -> ContaGoogle:
    return ContaGoogle(pasta, fake, relogio)


def _parametros(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


def _autorizar(conta: ContaGoogle, pasta: Path) -> str:
    url = conta.gerar_url()
    state = _parametros(url)["state"]
    return conta.trocar_codigo(f"http://localhost/?state={state}&code={quote(CODIGO, safe='')}&scope=x")


# --- url -----------------------------------------------------------------------------------------------
def test_url_pede_os_dois_escopos_pkce_e_offline(conta: ContaGoogle, pasta: Path) -> None:
    url = conta.gerar_url()
    partes = urlsplit(url)
    assert f"{partes.scheme}://{partes.netloc}{partes.path}" == "https://accounts.google.com/o/oauth2/v2/auth"
    p = _parametros(url)
    assert ESCOPOS == (ESCOPO_LEITURA, ESCOPO_ENVIO)
    assert ESCOPO_LEITURA == "https://www.googleapis.com/auth/gmail.readonly"
    assert ESCOPO_ENVIO == "https://www.googleapis.com/auth/gmail.send"
    assert p["scope"].split() == list(ESCOPOS)  # exatamente estes dois, nada a mais
    assert p["client_id"] == CLIENTE_JSON["installed"]["client_id"]
    assert p["redirect_uri"] == "http://localhost"
    assert p["response_type"] == "code"
    assert p["access_type"] == "offline" and p["prompt"] == "consent"
    assert p["code_challenge_method"] == "S256"
    assert len(p["state"]) >= 20
    pendente = json.loads((pasta / "pendente.json").read_text())
    verifier = pendente["verifier"]
    assert 43 <= len(verifier) <= 128
    esperado = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert p["code_challenge"] == esperado
    assert pendente["state"] == p["state"]


def test_url_nao_vaza_verifier_nem_segredo_do_cliente(conta: ContaGoogle, pasta: Path) -> None:
    url = conta.gerar_url()
    assert json.loads((pasta / "pendente.json").read_text())["verifier"] not in url
    assert SEGREDO_CLIENTE not in url


def test_pendente_0600_e_pasta_0700(conta: ContaGoogle, pasta: Path) -> None:
    pasta.chmod(0o755)
    conta.gerar_url()
    assert modo(pasta / "pendente.json") == 0o600
    assert modo(pasta) == 0o700


def test_cada_url_tem_state_e_verifier_novos(conta: ContaGoogle) -> None:
    a, b = _parametros(conta.gerar_url()), _parametros(conta.gerar_url())
    assert a["state"] != b["state"] and a["code_challenge"] != b["code_challenge"]


def test_url_sem_cliente_json_recusa(tmp_path: Path, fake: FakeGoogle) -> None:
    with pytest.raises(AutorizacaoInvalida, match="cliente.json"):
        ContaGoogle(tmp_path / "vazia", fake).gerar_url()


@pytest.mark.parametrize("texto", ["nao e json", "[]", '{"web": {}}', '{"installed": {"client_id": "x"}}'])
def test_url_com_cliente_json_ruim_recusa(pasta: Path, fake: FakeGoogle, texto: str) -> None:
    (pasta / "cliente.json").write_text(texto)
    with pytest.raises(AutorizacaoInvalida, match="cliente.json"):
        ContaGoogle(pasta, fake).gerar_url()


# --- código --------------------------------------------------------------------------------------------
def test_codigo_por_url_de_retorno_grava_token_e_devolve_conta(
    conta: ContaGoogle, pasta: Path, fake: FakeGoogle, relogio: Relogio
) -> None:
    assert _autorizar(conta, pasta) == "dona@exemplo.com"
    token = json.loads((pasta / "token.json").read_text())
    assert token["access_token"] == ACCESS_1 and token["refresh_token"] == REFRESH
    assert token["scope"] == " ".join(ESCOPOS) and token["conta"] == "dona@exemplo.com"
    assert token["expires_at"] == relogio.agora + 3600
    assert modo(pasta / "token.json") == 0o600 and modo(pasta) == 0o700
    assert not (pasta / "pendente.json").exists()
    troca = fake.chamadas[0]
    assert troca["url"] == "https://oauth2.googleapis.com/token"
    f = troca["formulario"]
    assert f["grant_type"] == "authorization_code" and f["code"] == CODIGO
    assert f["redirect_uri"] == "http://localhost" and f["client_secret"] == SEGREDO_CLIENTE
    assert len(f["code_verifier"]) >= 43
    assert fake.chamadas[1]["url"].endswith("/gmail/v1/users/me/profile")


def test_codigo_so_o_code_tambem_vale(conta: ContaGoogle) -> None:
    conta.gerar_url()
    assert conta.trocar_codigo(CODIGO) == "dona@exemplo.com"


def test_code_com_percent_na_url_e_decodificado(conta: ContaGoogle) -> None:
    conta.gerar_url()
    assert conta.trocar_codigo(CODIGO.replace("/", "%2F")) == "dona@exemplo.com"


def test_state_errado_recusa_sem_chamar_o_google(conta: ContaGoogle, pasta: Path, fake: FakeGoogle) -> None:
    conta.gerar_url()
    with pytest.raises(AutorizacaoInvalida, match="state"):
        conta.trocar_codigo(f"http://localhost/?state=ERRADO&code={quote(CODIGO, safe='')}")
    assert fake.chamadas == []
    assert not (pasta / "token.json").exists()


def test_url_sem_state_recusa(conta: ContaGoogle, fake: FakeGoogle) -> None:
    conta.gerar_url()
    with pytest.raises(AutorizacaoInvalida, match="state"):
        conta.trocar_codigo(f"http://localhost/?code={quote(CODIGO, safe='')}")
    assert fake.chamadas == []


def test_retorno_com_erro_do_google_recusa(conta: ContaGoogle, fake: FakeGoogle) -> None:
    state = _parametros(conta.gerar_url())["state"]
    with pytest.raises(AutorizacaoInvalida):
        conta.trocar_codigo(f"http://localhost/?state={state}&error=access_denied")
    assert fake.chamadas == []


def test_url_sem_code_recusa(conta: ContaGoogle) -> None:
    state = _parametros(conta.gerar_url())["state"]
    with pytest.raises(AutorizacaoInvalida):
        conta.trocar_codigo(f"http://localhost/?state={state}")


def test_sem_pendente_recusa(conta: ContaGoogle, fake: FakeGoogle) -> None:
    with pytest.raises(AutorizacaoInvalida, match="url"):
        conta.trocar_codigo(CODIGO)
    assert fake.chamadas == []


def test_pendente_expira_em_uma_hora(conta: ContaGoogle, relogio: Relogio, fake: FakeGoogle) -> None:
    conta.gerar_url()
    relogio.agora += 3601
    with pytest.raises(AutorizacaoInvalida, match="expirou"):
        conta.trocar_codigo(CODIGO)
    assert fake.chamadas == []


def test_codigo_recusado_pelo_google_nao_vaza_corpo(
    conta: ContaGoogle, pasta: Path, fake: FakeGoogle
) -> None:
    conta.gerar_url()
    with pytest.raises(AutorizacaoInvalida) as ei:
        conta.trocar_codigo("4/OUTRO-CODIGO")
    assert "invalid_grant" not in str(ei.value) and "OUTRO-CODIGO" not in str(ei.value)
    assert not (pasta / "token.json").exists()


@pytest.mark.parametrize(
    "escopo",
    [
        ESCOPO_LEITURA,  # o Google não concedeu o envio (o Leon desmarcou)
        ESCOPO_ENVIO,  # não concedeu a leitura
        f"{ESCOPO_LEITURA} {ESCOPO_ENVIO} https://www.googleapis.com/auth/gmail.modify",  # a mais
        "https://www.googleapis.com/auth/gmail.modify",
        "",
    ],
)
def test_escopos_diferentes_dos_dois_pedidos_nao_gravam_token(
    conta: ContaGoogle, pasta: Path, fake: FakeGoogle, escopo: str
) -> None:
    fake.escopo_resposta = escopo
    conta.gerar_url()
    with pytest.raises(AutorizacaoInvalida, match="escopos"):
        conta.trocar_codigo(CODIGO)
    assert not (pasta / "token.json").exists()


def test_os_dois_escopos_em_qualquer_ordem_valem(conta: ContaGoogle, pasta: Path, fake: FakeGoogle) -> None:
    fake.escopo_resposta = f"{ESCOPO_ENVIO} {ESCOPO_LEITURA}"
    conta.gerar_url()
    assert conta.trocar_codigo(CODIGO) == "dona@exemplo.com"
    assert (pasta / "token.json").exists()


def test_sem_refresh_token_nao_grava(conta: ContaGoogle, pasta: Path, fake: FakeGoogle) -> None:
    fake.refresh_na_troca = False
    conta.gerar_url()
    with pytest.raises(AutorizacaoInvalida, match="refresh"):
        conta.trocar_codigo(CODIGO)
    assert not (pasta / "token.json").exists()


def test_rede_fora_na_troca_vira_indisponivel(conta: ContaGoogle, fake: FakeGoogle) -> None:
    conta.gerar_url()
    fake.erro_rede = True
    with pytest.raises(GoogleIndisponivel):
        conta.trocar_codigo(CODIGO)


# --- status --------------------------------------------------------------------------------------------
def test_status_sem_e_com_token(conta: ContaGoogle, pasta: Path) -> None:
    s = conta.status()
    assert s.autorizado is False and s.conta is None and s.escopos == ()
    _autorizar(conta, pasta)
    s = conta.status()
    assert (s.autorizado, s.escopos, s.conta) == (True, ESCOPOS, "dona@exemplo.com")
    for segredo in (ACCESS_1, REFRESH):
        assert segredo not in repr(s)


def test_status_com_token_corrompido_diz_nao(conta: ContaGoogle, pasta: Path) -> None:
    (pasta / "token.json").write_text("{lixo")
    assert conta.status().autorizado is False


# --- access token e refresh ----------------------------------------------------------------------------
def test_sem_token_nao_autorizado(conta: ContaGoogle) -> None:
    with pytest.raises(GoogleNaoAutorizado):
        conta.access_token()


def test_access_token_valido_nao_chama_o_google(conta: ContaGoogle, pasta: Path, fake: FakeGoogle) -> None:
    _autorizar(conta, pasta)
    n = len(fake.chamadas)
    assert conta.access_token() == ACCESS_1
    assert len(fake.chamadas) == n


def test_refresh_automatico_ao_expirar_e_persiste(
    conta: ContaGoogle, pasta: Path, fake: FakeGoogle, relogio: Relogio
) -> None:
    _autorizar(conta, pasta)
    relogio.agora += 3600 - 30  # dentro da margem de 60 s: já conta como expirado
    assert conta.access_token() == ACCESS_2
    ultima = fake.chamadas[-1]["formulario"]
    assert ultima["grant_type"] == "refresh_token" and ultima["refresh_token"] == REFRESH
    token = json.loads((pasta / "token.json").read_text())
    assert token["access_token"] == ACCESS_2 and token["refresh_token"] == REFRESH
    assert token["expires_at"] == relogio.agora + 3600 and token["conta"] == "dona@exemplo.com"
    assert modo(pasta / "token.json") == 0o600
    n = len(fake.chamadas)
    assert conta.access_token() == ACCESS_2 and len(fake.chamadas) == n  # não renova de novo


def test_renovar_forcado(conta: ContaGoogle, pasta: Path) -> None:
    _autorizar(conta, pasta)
    assert conta.access_token(renovar=True) == ACCESS_2


def test_refresh_revogado_vira_nao_autorizado(
    conta: ContaGoogle, pasta: Path, fake: FakeGoogle, relogio: Relogio
) -> None:
    _autorizar(conta, pasta)
    fake.refresh_ok = False
    relogio.agora += 4000
    with pytest.raises(GoogleNaoAutorizado) as ei:
        conta.access_token()
    assert "Token revogado" not in str(ei.value) and "invalid_grant" not in str(ei.value)


def test_refresh_com_rede_fora_vira_indisponivel_e_mantem_o_token(
    conta: ContaGoogle, pasta: Path, fake: FakeGoogle, relogio: Relogio
) -> None:
    _autorizar(conta, pasta)
    fake.erro_rede = True
    relogio.agora += 4000
    with pytest.raises(GoogleIndisponivel):
        conta.access_token()
    assert json.loads((pasta / "token.json").read_text())["refresh_token"] == REFRESH


def test_cliente_json_some_no_refresh_vira_nao_autorizado(
    conta: ContaGoogle, pasta: Path, relogio: Relogio
) -> None:
    _autorizar(conta, pasta)
    (pasta / "cliente.json").unlink()
    relogio.agora += 4000
    with pytest.raises(GoogleNaoAutorizado):
        conta.access_token()
