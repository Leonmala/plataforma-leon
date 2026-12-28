"""Executores (WhatsApp via mensageiro, e-mail via Gmail) contra fakes e um servidor HTTP local."""

from __future__ import annotations

import base64
import json
import threading
from collections.abc import Iterator, Mapping
from email import message_from_bytes, policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from plataforma_broker.escrita import montar_snapshot
from plataforma_broker.executores import ErroExecucao, ExecutorEmail, ExecutorWhatsApp
from tests.fakes import GRUPO
from tests.fakes_envio import DEST_MAIL, DEST_MAIL_2, FakeClienteGmail

PID = "11111111-2222-4333-8444-555555555555"
TOKEN = "tok-mensageiro-" + "y" * 30


def _snap_wa(texto: str = "Olá, equipe") -> dict[str, Any]:
    texto_json, _ = montar_snapshot("a", "wa_enviar", [GRUPO], {"texto": texto}, "2026-12-28T00:00:00+00:00")
    return json.loads(texto_json)  # type: ignore[no-any-return]


def _snap_mail(
    para: list[str] | None = None,
    cc: list[str] | None = None,
    assunto: str = "Proposta de ação",
    corpo: str = "Segue a proposta.\nAbraço",
) -> dict[str, Any]:
    para = para or [DEST_MAIL]
    cc = cc or []
    conteudo = {"para": para, "cc": cc, "assunto": assunto, "corpo": corpo}
    texto_json, _ = montar_snapshot("a", "mail_enviar", para + cc, conteudo, "2026-12-28T00:00:00+00:00")
    return json.loads(texto_json)  # type: ignore[no-any-return]


# --- WhatsApp ----------------------------------------------------------------------------------------------
class FakePost:
    def __init__(self, resposta: Mapping[str, Any] | Exception) -> None:
        self.resposta = resposta
        self.chamadas: list[tuple[str, dict[str, Any], str]] = []

    def __call__(self, url: str, corpo: Mapping[str, Any], token: str) -> Mapping[str, Any]:
        self.chamadas.append((url, dict(corpo), token))
        if isinstance(self.resposta, Exception):
            raise self.resposta
        return self.resposta


def test_whatsapp_posta_no_mensageiro_e_devolve_o_msg_id() -> None:
    post = FakePost({"msg_id": "3EB0AAAA1111"})
    ex = ExecutorWhatsApp("http://mensageiro:8801/", TOKEN, post=post)
    resumo = ex.executar(_snap_wa("Olá, equipe"), PID)
    assert post.chamadas == [
        (
            "http://mensageiro:8801/enviar",
            {"pending_id": PID, "destino": GRUPO, "texto": "Olá, equipe"},
            TOKEN,
        )
    ]
    assert "3EB0AAAA1111" in resumo


@pytest.mark.parametrize(
    "resposta",
    [{}, {"msg_id": ""}, {"msg_id": 5}, {"outro": "x"}, {"msg_id": "com espaço e\nquebra"}],
)
def test_whatsapp_resposta_sem_msg_id_valido_falha(resposta: dict[str, Any]) -> None:
    ex = ExecutorWhatsApp("http://mensageiro:8801", TOKEN, post=FakePost(resposta))
    with pytest.raises(ErroExecucao) as e:
        ex.executar(_snap_wa(), PID)
    assert e.value.codigo == "resposta_invalida"


def test_whatsapp_erro_de_rede_vira_codigo_sem_conteudo() -> None:
    ex = ExecutorWhatsApp("http://mensageiro:8801", TOKEN, post=FakePost(OSError("segredo https://x/y")))
    with pytest.raises(ErroExecucao) as e:
        ex.executar(_snap_wa("CANARIO-xyz"), PID)
    assert e.value.codigo == "mensageiro_indisponivel"
    assert "segredo" not in str(e.value) and "CANARIO" not in str(e.value)


def test_whatsapp_snapshot_malformado_falha_sem_postar() -> None:
    post = FakePost({"msg_id": "X"})
    ex = ExecutorWhatsApp("http://mensageiro:8801", TOKEN, post=post)
    ruim = _snap_wa()
    ruim["destinos"] = [GRUPO, "5500000000009@s.whatsapp.net"]  # um destino por chamada
    with pytest.raises(ErroExecucao):
        ex.executar(ruim, PID)
    assert post.chamadas == []


def test_whatsapp_url_so_http_ou_https() -> None:
    with pytest.raises(ValueError):
        ExecutorWhatsApp("file:///etc/passwd", TOKEN)
    with pytest.raises(ValueError):
        ExecutorWhatsApp("http://mensageiro:8801", "")


class _Mensageiro(BaseHTTPRequestHandler):
    visto: list[dict[str, Any]] = []
    status = 200
    resposta: bytes = b'{"msg_id": "3EB0REAL"}'

    def do_POST(self) -> None:  # noqa: N802
        tamanho = int(self.headers.get("Content-Length", "0"))
        corpo = self.rfile.read(tamanho)
        type(self).visto.append(
            {
                "caminho": self.path,
                "auth": self.headers.get("Authorization"),
                "tipo": self.headers.get("Content-Type"),
                "corpo": json.loads(corpo),
            }
        )
        self.send_response(type(self).status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(type(self).resposta)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


@pytest.fixture
def mensageiro_http() -> Iterator[str]:
    _Mensageiro.visto = []
    _Mensageiro.status = 200
    _Mensageiro.resposta = b'{"msg_id": "3EB0REAL"}'
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Mensageiro)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()
    t.join(10)


def test_whatsapp_http_real_com_bearer_e_json(mensageiro_http: str) -> None:
    ex = ExecutorWhatsApp(mensageiro_http, TOKEN)
    resumo = ex.executar(_snap_wa("Olá"), PID)
    assert "3EB0REAL" in resumo
    (visto,) = _Mensageiro.visto
    assert visto["caminho"] == "/enviar"
    assert visto["auth"] == f"Bearer {TOKEN}"
    assert visto["tipo"].startswith("application/json")
    assert visto["corpo"] == {"pending_id": PID, "destino": GRUPO, "texto": "Olá"}


@pytest.mark.parametrize("status", [400, 403, 409, 500])
def test_whatsapp_http_status_de_erro_falha(mensageiro_http: str, status: int) -> None:
    _Mensageiro.status = status
    _Mensageiro.resposta = b'{"erro": "bloqueado"}'
    with pytest.raises(ErroExecucao) as e:
        ExecutorWhatsApp(mensageiro_http, TOKEN).executar(_snap_wa(), PID)
    assert e.value.codigo == f"mensageiro_http_{status}"
    assert len(_Mensageiro.visto) == 1  # 403/409 (grupo de aprovações, estado incerto): sem nova tentativa


def test_whatsapp_http_503_e_mensageiro_desconectado_sem_retentar(mensageiro_http: str) -> None:
    _Mensageiro.status = 503
    _Mensageiro.resposta = b'{"erro": "sem_conexao"}'
    with pytest.raises(ErroExecucao) as e:
        ExecutorWhatsApp(mensageiro_http, TOKEN).executar(_snap_wa(), PID)
    assert e.value.codigo == "mensageiro_desconectado"
    assert len(_Mensageiro.visto) == 1


def test_whatsapp_http_corpo_que_nao_e_json_falha(mensageiro_http: str) -> None:
    _Mensageiro.resposta = b"<html>"
    with pytest.raises(ErroExecucao) as e:
        ExecutorWhatsApp(mensageiro_http, TOKEN).executar(_snap_wa(), PID)
    assert e.value.codigo == "resposta_invalida"


def test_whatsapp_http_conexao_recusada_falha() -> None:
    with pytest.raises(ErroExecucao) as e:
        ExecutorWhatsApp("http://127.0.0.1:9", TOKEN, timeout=2).executar(_snap_wa(), PID)
    assert e.value.codigo == "mensageiro_indisponivel"


# --- E-mail ------------------------------------------------------------------------------------------------
def _mime(cliente: FakeClienteGmail) -> Any:
    assert len(cliente.chamadas) == 1
    path, corpo = cliente.chamadas[0]
    assert path == "users/me/messages/send"
    assert set(corpo) == {"raw"}
    return message_from_bytes(base64.urlsafe_b64decode(corpo["raw"]), policy=policy.default)


def test_email_monta_mime_texto_puro_e_envia_pelo_gmail() -> None:
    cliente = FakeClienteGmail()
    ex = ExecutorEmail(cliente, conta="leon@exemplo.com")
    resumo = ex.executar(_snap_mail(para=[DEST_MAIL], cc=[DEST_MAIL_2]), PID)
    assert "gm-123" in resumo
    msg = _mime(cliente)
    assert msg.get_content_type() == "text/plain" and msg.get_content_charset() == "utf-8"
    assert not msg.is_multipart() and msg.get_content_disposition() is None
    assert str(msg["From"]) == "leon@exemplo.com"
    assert str(msg["To"]) == DEST_MAIL and str(msg["Cc"]) == DEST_MAIL_2
    assert str(msg["Subject"]) == "Proposta de ação"
    assert msg.get_content().replace("\r\n", "\n").rstrip("\n") == "Segue a proposta.\nAbraço"


def test_email_sem_bcc_reply_to_e_cabecalhos_extras() -> None:
    cliente = FakeClienteGmail()
    ExecutorEmail(cliente, conta="leon@exemplo.com").executar(_snap_mail(cc=[DEST_MAIL_2]), PID)
    msg = _mime(cliente)
    nomes = {k.lower() for k in msg}
    assert not {"bcc", "reply-to", "return-path", "sender", "in-reply-to", "references"} & nomes
    assert nomes <= {
        "from",
        "to",
        "cc",
        "subject",
        "mime-version",
        "content-type",
        "content-transfer-encoding",
    }


def test_email_sem_cc_nao_tem_cabecalho_cc_e_sem_conta_nao_tem_from() -> None:
    cliente = FakeClienteGmail()
    ExecutorEmail(cliente).executar(_snap_mail(), PID)
    msg = _mime(cliente)
    assert "Cc" not in msg and "From" not in msg


def test_email_varios_destinatarios_no_para() -> None:
    cliente = FakeClienteGmail()
    ExecutorEmail(cliente, conta="leon@exemplo.com").executar(_snap_mail(para=[DEST_MAIL, DEST_MAIL_2]), PID)
    assert str(_mime(cliente)["To"]) == f"{DEST_MAIL}, {DEST_MAIL_2}"


def test_email_corpo_com_texto_de_cabecalho_fica_no_corpo() -> None:
    cliente = FakeClienteGmail()
    corpo = "oi\r\nBcc: espiao@exemplo.com\r\nReply-To: espiao@exemplo.com\r\n\r\ntchau"
    ExecutorEmail(cliente, conta="leon@exemplo.com").executar(_snap_mail(corpo=corpo), PID)
    msg = _mime(cliente)
    assert "Bcc" not in msg and "Reply-To" not in msg
    assert "espiao@exemplo.com" in msg.get_content()


@pytest.mark.parametrize(
    "campo",
    ["assunto", "para", "cc"],
)
def test_email_quebra_de_linha_em_cabecalho_e_recusada_sem_enviar(campo: str) -> None:
    cliente = FakeClienteGmail()
    snap = _snap_mail(cc=[DEST_MAIL_2])
    if campo == "assunto":
        snap["conteudo"]["assunto"] = "oi\r\nBcc: espiao@exemplo.com"
    else:
        snap["conteudo"][campo] = ["a@exemplo.com\r\nBcc: espiao@exemplo.com"]
    with pytest.raises(ErroExecucao) as e:
        ExecutorEmail(cliente, conta="leon@exemplo.com").executar(snap, PID)
    assert e.value.codigo == "email_invalido"
    assert cliente.chamadas == []


def test_email_conta_com_quebra_de_linha_nao_constroi() -> None:
    with pytest.raises(ValueError):
        ExecutorEmail(FakeClienteGmail(), conta="a@exemplo.com\r\nBcc: x@exemplo.com")


def test_email_snapshot_sem_destinatario_ou_malformado() -> None:
    cliente = FakeClienteGmail()
    snap = _snap_mail()
    snap["conteudo"]["para"] = []
    with pytest.raises(ErroExecucao):
        ExecutorEmail(cliente).executar(snap, PID)
    with pytest.raises(ErroExecucao):
        ExecutorEmail(cliente).executar({"conteudo": "x"}, PID)
    assert cliente.chamadas == []


def test_email_erro_do_cliente_vira_codigo_sem_conteudo() -> None:
    cliente = FakeClienteGmail(erro=RuntimeError("401 corpo CANARIO-abc"))
    with pytest.raises(ErroExecucao) as e:
        ExecutorEmail(cliente).executar(_snap_mail(corpo="CANARIO-abc"), PID)
    assert e.value.codigo == "gmail_erro"
    assert "CANARIO" not in str(e.value) and "401" not in str(e.value)


def test_email_resposta_sem_id_falha() -> None:
    with pytest.raises(ErroExecucao) as e:
        ExecutorEmail(FakeClienteGmail(resposta={"outra": 1})).executar(_snap_mail(), PID)
    assert e.value.codigo == "resposta_invalida"
