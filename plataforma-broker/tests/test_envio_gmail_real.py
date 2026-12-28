"""Integração: o executor de e-mail do /interno usa o cliente Gmail real (ApiGoogle + token), sem rede."""

from __future__ import annotations

import asyncio
import base64
import json
from email import message_from_bytes
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from plataforma_broker import cli
from plataforma_broker.cli import config_do_ambiente
from plataforma_broker.escrita import FerramentasEscrita
from plataforma_broker.gmail_envio import PostGmail
from plataforma_broker.interno_api import criar_app_interno
from plataforma_broker.pendentes import Pendentes
from tests.asgi import chamar
from tests.conftest import Infra
from tests.fakes import armazem_exemplo, canonico
from tests.fakes_envio import DEST_MAIL, DEST_MAIL_2, TOKEN_INTERNO, politica_escrita
from tests.fakes_google import (
    ACCESS_1,
    CLIENTE_JSON,
    ESCOPO_LEITURA,
    ESCOPOS_TEXTO,
    REFRESH,
    FakeGoogle,
)

RELOGIO = 1_800_000_000.0
ENVIO = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
AUTH = {"Authorization": f"Bearer {TOKEN_INTERNO}"}


def _gravar_token(dados: Path, *, escopo: str = ESCOPOS_TEXTO) -> None:
    pasta = dados / "google"
    pasta.mkdir(mode=0o700, exist_ok=True)
    (pasta / "cliente.json").write_text(json.dumps(CLIENTE_JSON))
    (pasta / "token.json").write_text(
        json.dumps(
            {
                "access_token": ACCESS_1,
                "refresh_token": REFRESH,
                "expires_at": RELOGIO + 3600,
                "scope": escopo,
                "conta": "dona@exemplo.com",
            }
        )
    )


def _contexto(dados: Path, google: FakeGoogle) -> cli._Contexto:
    cfg = config_do_ambiente({"DADOS_DIR": str(dados), "DONO_NUMERO": "5500000000000"})
    return cli._Contexto(cfg, lambda c: armazem_exemplo(), canonico, google, lambda: RELOGIO)


def test_sem_token_o_cliente_gmail_e_none_e_nao_chama_o_google(infra: Infra) -> None:
    google = FakeGoogle()
    ctx = _contexto(infra.dados, google)
    assert cli._cliente_gmail(ctx) is None
    assert "mail_enviar" not in cli._montar_executores(ctx, None)
    assert google.chamadas == []


def test_token_sem_escopo_de_envio_nao_liga_o_executor(infra: Infra) -> None:
    _gravar_token(infra.dados, escopo=ESCOPO_LEITURA)
    ctx = _contexto(infra.dados, FakeGoogle())
    assert cli._cliente_gmail(ctx) is None


def test_post_gmail_so_aceita_o_caminho_do_envio(infra: Infra) -> None:
    _gravar_token(infra.dados)
    google = FakeGoogle()
    cliente = cli._cliente_gmail(_contexto(infra.dados, google))
    assert isinstance(cliente, PostGmail)
    with pytest.raises(ValueError):
        cliente.post("users/me/messages/trash", {})
    with pytest.raises(ValueError):
        cliente.post("users/me/messages/send/../../drafts", {})
    assert google.gmail() == []


def _texto(msg: Message) -> str:
    carga = msg.get_payload(decode=True)
    assert isinstance(carga, bytes)
    return carga.decode(msg.get_content_charset() or "utf-8")


def test_mail_enviar_aprovado_chama_o_gmail_com_mime_text_plain(infra: Infra) -> None:
    _gravar_token(infra.dados)
    google = FakeGoogle()
    ctx = _contexto(infra.dados, google)
    executores = cli._montar_executores(ctx, None)
    assert set(executores) == {"mail_enviar"}

    pend = Pendentes(infra.dados / "pendentes.db")
    politicas = {"a": politica_escrita("a")}
    arm = armazem_exemplo()
    ferr = FerramentasEscrita(pend, infra.auditoria, politicas, arm, canonico=canonico)
    pid = str(
        ferr.mail_enviar("a", [DEST_MAIL], "Proposta ççã", "Segue o corpo\nlinha 2", cc=[DEST_MAIL_2])[
            "pending_id"
        ]
    )
    app = criar_app_interno(pend, infra.auditoria, politicas, arm, executores, TOKEN_INTERNO)

    async def _req(caminho: str, corpo: dict[str, Any]) -> tuple[int, Any]:
        status, _, dados = await chamar(app, "POST", caminho, headers=AUTH, corpo=json.dumps(corpo).encode())
        return status, json.loads(dados)

    async def _fluxo() -> tuple[int, Any]:
        obtido = pend.obter(pid)
        assert obtido is not None
        corpo = {"pending_id": pid, "snapshot_hash": obtido.snapshot_hash}
        assert (await _req("/interno/apresentada", corpo))[0] == 200
        return await _req("/interno/aprovar", corpo)

    status, resposta = asyncio.run(_fluxo())
    assert status == 200 and resposta["estado"] == "executada"

    envios = [c for c in google.chamadas if c["url"] == ENVIO]
    assert len(envios) == 1 and envios[0]["metodo"] == "POST"
    assert envios[0]["cabecalhos"] == {"Authorization": f"Bearer {ACCESS_1}"}
    assert set(envios[0]["json"]) == {"raw"}
    msg = message_from_bytes(base64.urlsafe_b64decode(envios[0]["json"]["raw"]))
    assert msg.get_content_type() == "text/plain" and msg.get_content_charset() == "utf-8"
    assert not msg.is_multipart()
    assert msg["From"] == "dona@exemplo.com"
    assert msg["To"] == DEST_MAIL and msg["Cc"] == DEST_MAIL_2
    assert msg["Bcc"] is None and msg["Reply-To"] is None
    assert _texto(msg).replace("\r\n", "\n").rstrip("\n") == "Segue o corpo\nlinha 2"


def test_erro_do_google_no_envio_nao_vaza_o_corpo_da_resposta(infra: Infra) -> None:
    _gravar_token(infra.dados)
    google = FakeGoogle(status_gmail=500)
    ctx = _contexto(infra.dados, google)
    cliente = cli._cliente_gmail(ctx)
    assert cliente is not None
    with pytest.raises(Exception) as e:
        cliente.post("users/me/messages/send", {"raw": "x"})
    assert "SEGREDO-DO-ERRO-DO-GOOGLE" not in str(e.value)
