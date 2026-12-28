"""Transporte Google falso (nenhuma rede): OAuth (troca de código e refresh) e Gmail (list/get/threads).

Todos os "tokens" aqui são sentinelas inventadas. O falso não interpreta a consulta `q` do Gmail: o teste diz
quais ids a "busca" devolve (`lista`), inclusive ids de mensagens fora do domínio (simulando bug ou injeção).
"""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from plataforma_broker.google_http import RespostaHttp, TransporteFalhou

ESCOPO_LEITURA = "https://www.googleapis.com/auth/gmail.readonly"
ESCOPO_ENVIO = "https://www.googleapis.com/auth/gmail.send"
ESCOPOS = (ESCOPO_LEITURA, ESCOPO_ENVIO)
ESCOPOS_TEXTO = " ".join(ESCOPOS)
ACCESS_1 = "ya29.SENTINELA-ACESSO-UM"
ACCESS_2 = "ya29.SENTINELA-ACESSO-DOIS"
REFRESH = "1//SENTINELA-REFRESH"
CODIGO = "4/SENTINELA-CODIGO"
SEGREDO_CLIENTE = "SENTINELA-SEGREDO-DO-CLIENTE"
SEGREDOS = (ACCESS_1, ACCESS_2, REFRESH, CODIGO, SEGREDO_CLIENTE)
T0_MS = 1_798_050_504_000  # 2026-12-23 ~ 20:08 UTC

CLIENTE_JSON = {
    "installed": {
        "client_id": "id-do-cliente.apps.exemplo",
        "client_secret": SEGREDO_CLIENTE,
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "redirect_uris": ["http://localhost"],
    }
}


def b64(texto: str, *, charset: str = "utf-8") -> str:
    return base64.urlsafe_b64encode(texto.encode(charset)).decode("ascii")


def cabecalhos(**kv: str) -> list[dict[str, str]]:
    nomes = {"de": "From", "para": "To", "cc": "Cc", "assunto": "Subject", "data": "Date"}
    return [{"name": nomes[k], "value": v} for k, v in kv.items() if v]


def mensagem(
    id_: str,
    fio: str,
    *,
    de: str = "Fulano <fulano@powerdent.com.br>",
    para: str = "leon@exemplo.com",
    cc: str = "",
    assunto: str = "Orçamento",
    ms: int = T0_MS,
    snippet: str = "trecho da mensagem",
    texto: str | None = "corpo em texto",
    html: str | None = None,
    anexos: tuple[str, ...] = (),
    charset: str = "utf-8",
) -> dict[str, Any]:
    partes: list[dict[str, Any]] = []
    if texto is not None:
        partes.append(
            {
                "mimeType": "text/plain",
                "filename": "",
                "headers": [{"name": "Content-Type", "value": f'text/plain; charset="{charset}"'}],
                "body": {"size": len(texto), "data": b64(texto, charset=charset)},
            }
        )
    if html is not None:
        partes.append(
            {"mimeType": "text/html", "filename": "", "body": {"size": len(html), "data": b64(html)}}
        )
    for nome in anexos:
        partes.append(
            {
                "mimeType": "application/pdf",
                "filename": nome,
                "body": {"attachmentId": "ANEXO-ID", "size": 1234},
            }
        )
    return {
        "id": id_,
        "threadId": fio,
        "internalDate": str(ms),
        "snippet": snippet,
        "payload": {
            "mimeType": "multipart/mixed",
            "headers": cabecalhos(de=de, para=para, cc=cc, assunto=assunto),
            "body": {"size": 0},
            "parts": partes,
        },
    }


@dataclass
class FakeGoogle:
    mensagens: dict[str, dict[str, Any]] = field(default_factory=dict)
    lista: list[str] = field(default_factory=list)
    email: str = "dona@exemplo.com"
    access_valido: str = ACCESS_1
    refresh_ok: bool = True
    codigo_ok: str = CODIGO
    escopo_resposta: str = ESCOPOS_TEXTO
    refresh_na_troca: bool = True
    refresh_invalida_access: bool = False  # o refresh responde 200, mas o access novo nunca é aceito
    status_gmail: int | None = None  # força este status em toda chamada ao Gmail
    erro_rede: bool = False
    chamadas: list[dict[str, Any]] = field(default_factory=list)

    # --- utilidades dos testes ---------------------------------------------------------------------------
    def adicionar(self, *msgs: dict[str, Any]) -> None:
        for m in msgs:
            self.mensagens[m["id"]] = m

    def gmail(self) -> list[dict[str, Any]]:
        return [c for c in self.chamadas if "gmail.googleapis.com" in c["url"]]

    def consultas_q(self) -> list[str]:
        return [
            parse_qs(urlsplit(c["url"]).query)["q"][0]
            for c in self.gmail()
            if urlsplit(c["url"]).path.endswith("/messages")
        ]

    # --- Transporte --------------------------------------------------------------------------------------
    def requisitar(
        self,
        metodo: str,
        url: str,
        *,
        cabecalhos: Mapping[str, str] | None = None,
        formulario: Mapping[str, str] | None = None,
        json: Mapping[str, Any] | None = None,
    ) -> RespostaHttp:
        self.chamadas.append(
            {
                "metodo": metodo,
                "url": url,
                "cabecalhos": dict(cabecalhos or {}),
                "formulario": dict(formulario or {}),
                "json": dict(json) if json is not None else None,
            }
        )
        if self.erro_rede:
            raise TransporteFalhou("falha de rede simulada")
        partes = urlsplit(url)
        if partes.netloc == "oauth2.googleapis.com" and partes.path == "/token":
            return self._token(dict(formulario or {}))
        if partes.netloc == "gmail.googleapis.com":
            if metodo == "POST" and partes.path.endswith("/messages/send"):
                if dict(cabecalhos or {}).get("Authorization") != f"Bearer {self.access_valido}":
                    return RespostaHttp(401, {"error": {"code": 401}})
                if self.status_gmail is not None:
                    return RespostaHttp(
                        self.status_gmail, {"error": {"message": "SEGREDO-DO-ERRO-DO-GOOGLE"}}
                    )
                return RespostaHttp(200, {"id": "5e17d0005e17d000", "threadId": "5e17d0005e17d000"})
            return self._gmail(partes.path, parse_qs(partes.query), dict(cabecalhos or {}))
        return RespostaHttp(404, {})

    def _token(self, f: dict[str, str]) -> RespostaHttp:
        if f.get("client_secret") != SEGREDO_CLIENTE:
            return RespostaHttp(401, {"error": "invalid_client"})
        if f.get("grant_type") == "authorization_code":
            if f.get("code") != self.codigo_ok or not f.get("code_verifier"):
                return RespostaHttp(400, {"error": "invalid_grant"})
            corpo: dict[str, Any] = {
                "access_token": ACCESS_1,
                "expires_in": 3600,
                "scope": self.escopo_resposta,
                "token_type": "Bearer",
            }
            if self.refresh_na_troca:
                corpo["refresh_token"] = REFRESH
            return RespostaHttp(200, corpo)
        if f.get("grant_type") == "refresh_token":
            if not self.refresh_ok or f.get("refresh_token") != REFRESH:
                return RespostaHttp(400, {"error": "invalid_grant", "error_description": "Token revogado"})
            self.access_valido = "NUNCA-VALIDO" if self.refresh_invalida_access else ACCESS_2
            return RespostaHttp(
                200,
                {
                    "access_token": ACCESS_2,
                    "expires_in": 3600,
                    "scope": ESCOPOS_TEXTO,
                    "token_type": "Bearer",
                },
            )
        return RespostaHttp(400, {"error": "unsupported_grant_type"})

    def _gmail(self, caminho: str, qs: dict[str, list[str]], cab: dict[str, str]) -> RespostaHttp:
        if cab.get("Authorization") != f"Bearer {self.access_valido}":
            return RespostaHttp(401, {"error": {"code": 401, "message": "Invalid Credentials"}})
        if self.status_gmail is not None:
            return RespostaHttp(self.status_gmail, {"error": {"message": "SEGREDO-DO-ERRO-DO-GOOGLE"}})
        base = "/gmail/v1/users/me"
        if caminho == f"{base}/profile":
            return RespostaHttp(200, {"emailAddress": self.email, "messagesTotal": 1})
        if caminho == f"{base}/messages":
            limite = int(qs.get("maxResults", ["100"])[0])
            ids = self.lista[:limite]
            return RespostaHttp(200, {"messages": [{"id": i, "threadId": i} for i in ids]} if ids else {})
        if caminho.startswith(f"{base}/messages/"):
            m = self.mensagens.get(unquote(caminho.rsplit("/", 1)[1]))
            if m is None:
                return RespostaHttp(404, {"error": {"code": 404}})
            return RespostaHttp(200, json.loads(json.dumps(m)))
        if caminho.startswith(f"{base}/threads/"):
            fio = unquote(caminho.rsplit("/", 1)[1])
            msgs = [m for m in self.mensagens.values() if m["threadId"] == fio]
            if not msgs:
                return RespostaHttp(404, {"error": {"code": 404}})
            return RespostaHttp(200, {"id": fio, "messages": json.loads(json.dumps(msgs))})
        return RespostaHttp(404, {})
