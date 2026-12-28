"""OAuth do Google (installed-app com PKCE) para o broker: escopos `gmail.readonly` e `gmail.send`.

Os dois escopos são pedidos num login só (o Leon autoriza uma vez). O broker AINDA SÓ LÊ: nenhuma
ferramenta usa o `gmail.send` neste MVP; ele existe no token para o executor de envio (com aprovação)
reaproveitar via google_api.py.

Arquivos em `<dados>/google/` (pasta 0700, arquivos 0600, dono = uid do broker):
- `cliente.json`: JSON "installed" baixado do console do projeto (copiado pelo deploy/google-autorizar.sh);
- `pendente.json`: state + PKCE verifier da autorização em andamento (apagado ao concluir; vale 1 hora);
- `token.json`: access + refresh token, validade, escopos e conta.

DESVIO REGISTRADO (MVP): o token fica em claro no volume do broker (0600), sem criptografia em repouso.
O volume só é montado pelo broker e o acesso ao host é do dono; a criptografia (cofre) entra depois.

Nunca imprime nem loga access/refresh token, code ou verifier: as exceções daqui levam só mensagens fixas.
Os endereços do Google são constantes (o `cliente.json` não escolhe para onde o segredo do cliente é enviado).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from plataforma_broker.google_http import Transporte, TransporteFalhou

ESCOPO_LEITURA = "https://www.googleapis.com/auth/gmail.readonly"
ESCOPO_ENVIO = "https://www.googleapis.com/auth/gmail.send"
ESCOPOS = (ESCOPO_LEITURA, ESCOPO_ENVIO)  # ÚNICA fonte dos escopos: URL, conferência da resposta e token
ESCOPOS_TEXTO = " ".join(ESCOPOS)
REDIRECT = "http://localhost"
URL_AUTORIZACAO = "https://accounts.google.com/o/oauth2/v2/auth"
URL_TROCA = "https://oauth2.googleapis.com/token"
URL_PERFIL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
VALIDADE_PENDENTE = 3600.0
MARGEM_EXPIRACAO = 60.0
_CODIGO = re.compile(r"^[A-Za-z0-9_./~+-]{8,2048}$")
_ERRO_GOOGLE = re.compile(r"^[a-z_]{1,40}$")


class ErroGoogle(Exception):
    """Base: a mensagem é fixa e segura para mostrar (nunca carrega corpo de resposta nem segredo)."""


class GoogleNaoAutorizado(ErroGoogle):
    """Sem token, refresh revogado/inválido ou cliente.json ausente: precisa autorizar de novo."""


class GoogleIndisponivel(ErroGoogle):
    """Rede, tempo esgotado ou erro do Google (5xx/4xx inesperado)."""


class AutorizacaoInvalida(ErroGoogle):
    """O fluxo de autorização foi recusado (state, código, escopo...) ou falta configuração."""


@dataclass(frozen=True)
class StatusGoogle:
    autorizado: bool
    escopos: tuple[str, ...]
    conta: str | None


def _b64(dados: bytes) -> str:
    return base64.urlsafe_b64encode(dados).rstrip(b"=").decode("ascii")


class ContaGoogle:
    def __init__(self, pasta: Path, transporte: Transporte, relogio: Callable[[], float] = time.time) -> None:
        self._pasta = Path(pasta)
        self._transporte = transporte
        self._relogio = relogio
        self._trava = threading.Lock()

    # --- arquivos ---------------------------------------------------------------------------------------
    def _garantir_pasta(self) -> None:
        self._pasta.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self._pasta, 0o700)

    def _gravar(self, nome: str, dados: Mapping[str, Any]) -> None:
        self._garantir_pasta()
        destino = self._pasta / nome
        tmp = self._pasta / f".{nome}.novo"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(dados, f)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, destino)

    def _ler(self, nome: str) -> dict[str, Any] | None:
        try:
            dados = json.loads((self._pasta / nome).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return dados if isinstance(dados, dict) else None

    def _apagar(self, nome: str) -> None:
        (self._pasta / nome).unlink(missing_ok=True)

    def _cliente(self) -> tuple[str, str]:
        dados = self._ler("cliente.json")
        instalado = dados.get("installed") if dados else None
        if isinstance(instalado, dict):
            cid, segredo = instalado.get("client_id"), instalado.get("client_secret")
            if isinstance(cid, str) and cid and isinstance(segredo, str) and segredo:
                return cid, segredo
        raise AutorizacaoInvalida(
            "cliente.json ausente ou inválido em /dados/google (use o JSON 'installed' do console Google)"
        )

    # --- passo 1: URL -----------------------------------------------------------------------------------
    def gerar_url(self) -> str:
        client_id, _ = self._cliente()
        verifier = secrets.token_urlsafe(64)
        state = secrets.token_urlsafe(24)
        desafio = _b64(hashlib.sha256(verifier.encode("ascii")).digest())
        self._gravar("pendente.json", {"state": state, "verifier": verifier, "criado": self._relogio()})
        params = {
            "client_id": client_id,
            "redirect_uri": REDIRECT,
            "response_type": "code",
            "scope": ESCOPOS_TEXTO,
            "state": state,
            "code_challenge": desafio,
            "code_challenge_method": "S256",
            "access_type": "offline",
            "prompt": "consent",
        }
        return f"{URL_AUTORIZACAO}?{urlencode(params)}"

    # --- passo 2: código --------------------------------------------------------------------------------
    @staticmethod
    def _extrair(entrada: str) -> tuple[str | None, str]:
        """(state recebido ou None, code). Aceita a URL de retorno, `code=...&state=...` ou só o code."""
        texto = entrada.strip()
        if not texto:
            raise AutorizacaoInvalida("nada foi informado: cole o endereço de retorno ou o code")
        if texto.lower().startswith(("http://", "https://")) or "code=" in texto:
            consulta = urlsplit(texto).query if "://" in texto else texto.lstrip("?")
            params = parse_qs(consulta)
            erro = params.get("error", [""])[0]
            if erro:
                motivo = erro if _ERRO_GOOGLE.fullmatch(erro) else "desconhecido"
                raise AutorizacaoInvalida(
                    f"o Google devolveu erro na autorização ({motivo}); rode `google url` de novo"
                )
            state = params.get("state", [None])[0]
            if state is None:
                raise AutorizacaoInvalida("o endereço não traz o state; cole o endereço COMPLETO de retorno")
            code = params.get("code", [""])[0]
            return state, code
        return None, unquote(texto) if "%" in texto else texto

    def trocar_codigo(self, entrada: str) -> str:
        """Troca o code por tokens, grava `token.json` e devolve o e-mail da conta autorizada."""
        pend = self._ler("pendente.json")
        if (
            pend is None
            or not isinstance(pend.get("state"), str)
            or not isinstance(pend.get("verifier"), str)
        ):
            raise AutorizacaoInvalida("nenhuma autorização em andamento: rode `google url` primeiro")
        criado = pend.get("criado")
        if not isinstance(criado, (int, float)) or self._relogio() - criado > VALIDADE_PENDENTE:
            self._apagar("pendente.json")
            raise AutorizacaoInvalida("a autorização expirou (mais de 1 hora): rode `google url` de novo")
        state, code = self._extrair(entrada)
        if state is not None and not hmac.compare_digest(state.encode(), str(pend["state"]).encode()):
            raise AutorizacaoInvalida("o state não confere com o da URL gerada: rode `google url` de novo")
        if not _CODIGO.fullmatch(code):
            raise AutorizacaoInvalida("o code não foi encontrado ou tem formato inválido")
        client_id, segredo = self._cliente()
        try:
            r = self._transporte.requisitar(
                "POST",
                URL_TROCA,
                formulario={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": REDIRECT,
                    "client_id": client_id,
                    "client_secret": segredo,
                    "code_verifier": str(pend["verifier"]),
                },
            )
        except TransporteFalhou:
            raise GoogleIndisponivel("não consegui falar com o Google; tente de novo") from None
        self._apagar("pendente.json")  # o code só vale uma vez, deu certo ou não
        if r.status >= 500:
            raise GoogleIndisponivel("o Google está indisponível; rode `google url` de novo")
        if r.status != 200:
            raise AutorizacaoInvalida(
                f"o Google recusou o código (HTTP {r.status}); rode `google url` de novo"
            )
        dados = r.dados
        access, refresh, escopo = dados.get("access_token"), dados.get("refresh_token"), dados.get("scope")
        validade = dados.get("expires_in")
        if not isinstance(escopo, str) or set(escopo.split()) != set(ESCOPOS):
            raise AutorizacaoInvalida(
                "escopos concedidos diferentes dos pedidos (gmail.readonly e gmail.send, nenhum a mais ou a "
                "menos): autorize de novo marcando os dois; nada foi gravado"
            )
        if not isinstance(refresh, str) or not refresh:
            raise AutorizacaoInvalida(
                "o Google não enviou refresh token: remova o acesso do app em myaccount.google.com e refaça"
            )
        if (
            not isinstance(access, str)
            or not access
            or isinstance(validade, bool)
            or not isinstance(validade, int)
        ):
            raise AutorizacaoInvalida("resposta do Google incompleta; rode `google url` de novo")
        conta = self._email_da_conta(access)
        agora = self._relogio()
        self._gravar(
            "token.json",
            {
                "access_token": access,
                "refresh_token": refresh,
                "expires_at": agora + validade,
                "scope": ESCOPOS_TEXTO,
                "conta": conta,
                "atualizado": agora,
            },
        )
        return conta

    def _email_da_conta(self, access: str) -> str:
        try:
            r = self._transporte.requisitar(
                "GET", URL_PERFIL, cabecalhos={"Authorization": f"Bearer {access}"}
            )
        except TransporteFalhou:
            raise GoogleIndisponivel("não consegui confirmar a conta no Google; tente de novo") from None
        email = r.dados.get("emailAddress")
        if r.status != 200 or not isinstance(email, str) or not email:
            raise GoogleIndisponivel("não consegui confirmar a conta no Google; rode `google url` de novo")
        return email

    # --- estado e token ---------------------------------------------------------------------------------
    def _token(self) -> dict[str, Any] | None:
        t = self._ler("token.json")
        if (
            t is None
            or not isinstance(t.get("access_token"), str)
            or not isinstance(t.get("refresh_token"), str)
            or isinstance(t.get("expires_at"), bool)
            or not isinstance(t.get("expires_at"), (int, float))
        ):
            return None
        return t

    def status(self) -> StatusGoogle:
        t = self._token()
        if t is None:
            return StatusGoogle(False, (), None)
        escopo, conta = t.get("scope"), t.get("conta")
        return StatusGoogle(
            True,
            tuple(escopo.split()) if isinstance(escopo, str) else (),
            conta if isinstance(conta, str) else None,
        )

    def access_token(self, *, renovar: bool = False) -> str:
        """Access token válido (renova com o refresh token quando faltar menos de 60 s ou se `renovar`)."""
        with self._trava:
            t = self._token()
            if t is None:
                raise GoogleNaoAutorizado("Google não autorizado: rode `google url` e `google codigo`")
            if not renovar and float(t["expires_at"]) - MARGEM_EXPIRACAO > self._relogio():
                return str(t["access_token"])
            return self._renovar(t)

    def _renovar(self, t: dict[str, Any]) -> str:
        try:
            client_id, segredo = self._cliente()
        except AutorizacaoInvalida:
            raise GoogleNaoAutorizado("Google não autorizado: cliente.json ausente") from None
        try:
            r = self._transporte.requisitar(
                "POST",
                URL_TROCA,
                formulario={
                    "grant_type": "refresh_token",
                    "refresh_token": str(t["refresh_token"]),
                    "client_id": client_id,
                    "client_secret": segredo,
                },
            )
        except TransporteFalhou:
            raise GoogleIndisponivel("não consegui renovar o acesso: Google inacessível") from None
        if r.status in (400, 401):  # invalid_grant (revogado/expirado) ou cliente inválido
            raise GoogleNaoAutorizado("o acesso ao Google foi revogado ou expirou: autorize de novo")
        novo, validade = r.dados.get("access_token"), r.dados.get("expires_in")
        if (
            r.status != 200
            or not isinstance(novo, str)
            or not novo
            or isinstance(validade, bool)
            or not isinstance(validade, int)
        ):
            raise GoogleIndisponivel("não consegui renovar o acesso: resposta inesperada do Google")
        agora = self._relogio()
        self._gravar(
            "token.json", {**t, "access_token": novo, "expires_at": agora + validade, "atualizado": agora}
        )
        return novo
