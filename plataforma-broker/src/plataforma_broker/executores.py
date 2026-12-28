"""Executores: o que de fato envia, depois da aprovação (chamados só pelo /interno).

- `ExecutorWhatsApp`: POST no mensageiro (`/enviar {pending_id, destino, texto}`, Bearer do broker)
  -> `{msg_id}`. O mensageiro é idempotente por `pending_id`.
- `ExecutorEmail`: Gmail `users.messages.send` com MIME `text/plain; charset=utf-8` montado aqui (sem
  Reply-To, Bcc, anexos nem cabeçalhos extras), via interface `ClienteGmail` (a integração liga ao
  cliente real do módulo Gmail).

Erros viram `ErroExecucao(codigo)`: o código (curto, sem conteúdo) é o que aparece no resumo e na
auditoria.
"""

from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from email.message import EmailMessage
from email.policy import SMTP
from typing import Any, Protocol

CAMINHO_ENVIO_GMAIL = "users/me/messages/send"  # relativo a https://gmail.googleapis.com/gmail/v1/
_ID_SEGURO = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_QUEBRA = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029]")


class ErroExecucao(Exception):
    """Falha ao executar. `codigo` é curto e sem conteúdo de mensagem."""

    def __init__(self, codigo: str) -> None:
        super().__init__(codigo)
        self.codigo = codigo


class Executor(Protocol):
    def executar(self, snapshot: Mapping[str, Any], pending_id: str) -> str:
        """Executa a ação do snapshot e devolve o resumo (sem conteúdo). Levanta ErroExecucao."""
        ...


class ClienteGmail(Protocol):
    def post(self, path: str, json: dict[str, Any]) -> dict[str, Any]:
        """POST autenticado na API do Gmail (`path` relativo a /gmail/v1/); devolve o JSON da resposta."""
        ...


PostHttp = Callable[[str, Mapping[str, Any], str], Mapping[str, Any]]


# --- WhatsApp ------------------------------------------------------------------------------------------
def _post_urllib(url: str, corpo: Mapping[str, Any], token: str, timeout: float) -> Mapping[str, Any]:
    pedido = urllib.request.Request(  # noqa: S310 (esquema http/https validado no construtor)
        url,
        data=json.dumps(corpo, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(pedido, timeout=timeout) as resp:  # noqa: S310
            bruto = resp.read(1_000_000)
    except urllib.error.HTTPError as e:
        if e.code == 503:  # o mensageiro está sem conexão com o WhatsApp: nada foi enviado
            raise ErroExecucao("mensageiro_desconectado") from None
        raise ErroExecucao(f"mensageiro_http_{e.code}") from None
    except (urllib.error.URLError, OSError, TimeoutError):
        raise ErroExecucao("mensageiro_indisponivel") from None
    try:
        dados = json.loads(bruto)
    except ValueError:
        raise ErroExecucao("resposta_invalida") from None
    if not isinstance(dados, dict):
        raise ErroExecucao("resposta_invalida")
    return dados


class ExecutorWhatsApp:
    def __init__(self, url: str, token: str, *, post: PostHttp | None = None, timeout: float = 20.0) -> None:
        if not url.startswith(("http://", "https://")):
            raise ValueError("url do mensageiro deve ser http(s)")
        if not token:
            raise ValueError("token do mensageiro vazio")
        self._url = url.rstrip("/") + "/enviar"
        self._token = token
        self._post: PostHttp = post or (lambda u, c, t: _post_urllib(u, c, t, timeout))

    def executar(self, snapshot: Mapping[str, Any], pending_id: str) -> str:
        destinos = snapshot.get("destinos")
        conteudo = snapshot.get("conteudo")
        texto = conteudo.get("texto") if isinstance(conteudo, dict) else None
        if (
            not isinstance(destinos, list)
            or len(destinos) != 1  # um destino por chamada
            or not isinstance(destinos[0], str)
            or not isinstance(texto, str)
            or not texto
        ):
            raise ErroExecucao("snapshot_invalido")
        corpo = {"pending_id": pending_id, "destino": destinos[0], "texto": texto}
        try:
            resposta = self._post(self._url, corpo, self._token)
        except ErroExecucao:
            raise
        except Exception:
            raise ErroExecucao("mensageiro_indisponivel") from None
        msg_id = resposta.get("msg_id")
        if not isinstance(msg_id, str) or not _ID_SEGURO.fullmatch(msg_id):
            raise ErroExecucao("resposta_invalida")
        return f"whatsapp msg_id={msg_id}"


# --- E-mail --------------------------------------------------------------------------------------------
def _sem_quebra(valor: str) -> str:
    if _QUEBRA.search(valor):
        raise ErroExecucao("email_invalido")
    return valor


def _lista_de_enderecos(valor: Any) -> list[str]:
    if not isinstance(valor, list) or not all(isinstance(x, str) and x for x in valor):
        raise ErroExecucao("email_invalido")
    return [_sem_quebra(x) for x in valor]


class ExecutorEmail:
    def __init__(self, cliente: ClienteGmail, conta: str | None = None) -> None:
        if conta is not None and _QUEBRA.search(conta):
            raise ValueError("conta inválida")
        self._cliente = cliente
        self._conta = conta

    def _montar(self, conteudo: Mapping[str, Any]) -> bytes:
        para = _lista_de_enderecos(conteudo.get("para"))
        cc = _lista_de_enderecos(conteudo.get("cc", []))
        assunto, corpo = conteudo.get("assunto"), conteudo.get("corpo")
        if not para or not isinstance(assunto, str) or not isinstance(corpo, str):
            raise ErroExecucao("email_invalido")
        msg = EmailMessage(policy=SMTP)
        try:
            if self._conta:
                msg["From"] = self._conta
            msg["To"] = ", ".join(para)
            if cc:
                msg["Cc"] = ", ".join(cc)
            msg["Subject"] = _sem_quebra(assunto)
            msg.set_content(corpo, subtype="plain", charset="utf-8", cte="quoted-printable")
            return msg.as_bytes()
        except (ValueError, TypeError, LookupError):
            raise ErroExecucao("email_invalido") from None

    def executar(self, snapshot: Mapping[str, Any], pending_id: str) -> str:
        conteudo = snapshot.get("conteudo")
        if not isinstance(conteudo, dict):
            raise ErroExecucao("snapshot_invalido")
        raw = base64.urlsafe_b64encode(self._montar(conteudo)).decode("ascii")
        try:
            resposta = self._cliente.post(CAMINHO_ENVIO_GMAIL, {"raw": raw})
        except Exception:
            raise ErroExecucao("gmail_erro") from None
        gmail_id = resposta.get("id") if isinstance(resposta, dict) else None
        if not isinstance(gmail_id, str) or not _ID_SEGURO.fullmatch(gmail_id):
            raise ErroExecucao("resposta_invalida")
        return f"gmail id={gmail_id}"
