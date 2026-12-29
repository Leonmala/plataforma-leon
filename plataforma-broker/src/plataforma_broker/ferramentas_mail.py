"""Ferramentas `mail_search` e `mail_thread` (Gmail SOMENTE LEITURA), no mesmo molde das do WhatsApp.

Cada chamada: confere ferramenta e domínios na política (nega e audita o que não estiver lá), monta a consulta
SÓ da política, busca no Gmail, descarta toda mensagem cujo From/To/Cc não tenha um domínio da política (e
audita) e devolve tudo no envelope de conteúdo externo. Erro do Google vira `google_indisponivel` ou
`google_nao_autorizado` (sem corpo de erro, sem token) e fica auditado.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from typing import Any

from plataforma_broker.auditoria import Auditoria
from plataforma_broker.gmail import (
    ID_GOOGLE,
    ClienteGmail,
    data_ms,
    mensagem_completa,
    mensagem_permitida,
    montar_q,
    resumo_da_mensagem,
)
from plataforma_broker.google_auth import ErroGoogle, GoogleNaoAutorizado
from plataforma_broker.marcacao import envelope
from plataforma_broker.mcp_server import ErroFerramenta, _limite, _ParametroInvalido, _parse_data
from plataforma_broker.politica import Politica

logger = logging.getLogger(__name__)

MAX_LIMITE_SEARCH = 50
MAX_TERMOS = 1000


class FerramentasMail:
    def __init__(
        self, cliente: ClienteGmail, auditoria: Auditoria, politicas: Mapping[str, Politica]
    ) -> None:
        self._cliente = cliente
        self._auditoria = auditoria
        self._politicas = politicas  # instância viva (PoliticasVigentes): lida a cada chamada

    # --- auxiliares -------------------------------------------------------------------------------------
    def _negar(
        self,
        agente: str,
        ferramenta: str,
        motivo: str,
        mensagem: str,
        *,
        codigo: str = "negado",
        recursos: Iterable[str] = (),
        args: Mapping[str, Any] | None = None,
    ) -> ErroFerramenta:
        self._auditoria.registrar(agente, ferramenta, "negado", motivo, recursos, args)
        return ErroFerramenta(codigo, mensagem)

    def _autorizar(self, agente: str, ferramenta: str, args: Mapping[str, Any]) -> Politica:
        politica = self._politicas.get(agente)
        if politica is None:
            raise self._negar(agente, ferramenta, "sem_politica", "agente sem política", args=args)
        if ferramenta not in politica.ferramentas:
            raise self._negar(
                agente, ferramenta, "ferramenta_nao_permitida", "ferramenta fora da política", args=args
            )
        if not politica.gmail_dominios:
            raise self._negar(
                agente, ferramenta, "sem_dominios", "política sem domínios de e-mail", args=args
            )
        return politica

    def _erro_google(
        self, agente: str, ferramenta: str, e: Exception, args: Mapping[str, Any]
    ) -> ErroFerramenta:
        if isinstance(e, GoogleNaoAutorizado):
            return self._negar(
                agente,
                ferramenta,
                "google_nao_autorizado",
                "Google não autorizado: o Leon precisa autorizar de novo",
                codigo="google_nao_autorizado",
                args=args,
            )
        return self._negar(
            agente,
            ferramenta,
            "google_indisponivel",
            "Google indisponível no momento",
            codigo="google_indisponivel",
            args=args,
        )

    def _descartar(self, agente: str, ferramenta: str, id_msg: Any, args: Mapping[str, Any]) -> None:
        recursos = [id_msg] if isinstance(id_msg, str) else []
        self._auditoria.registrar(agente, ferramenta, "negado", "mensagem_fora_do_dominio", recursos, args)

    def _concluir(
        self, agente: str, ferramenta: str, args: Mapping[str, Any], itens: list[dict[str, Any]]
    ) -> dict[str, Any]:
        ids = {str(i["id"]) for i in itens if i.get("id")}
        self._auditoria.registrar(agente, ferramenta, "permitido", "ok", ids, args)
        return envelope(itens)

    # --- ferramentas ------------------------------------------------------------------------------------
    def search(
        self, agente: str, termos: str = "", limite: int = 20, desde: str | None = None
    ) -> dict[str, Any]:
        ferramenta = "mail_search"
        args = {"termos": termos, "limite": limite, "desde": desde}
        politica = self._autorizar(agente, ferramenta, args)
        try:
            if not isinstance(termos, str) or len(termos) > MAX_TERMOS:
                raise _ParametroInvalido(f"termos: texto de até {MAX_TERMOS} caracteres")
            lim = _limite(limite, MAX_LIMITE_SEARCH)
            apos = _parse_data(desde, "desde", fim_do_dia=False)
        except _ParametroInvalido as e:
            raise self._negar(
                agente, ferramenta, "parametro_invalido", str(e), codigo="parametro_invalido", args=args
            ) from None
        q = montar_q(politica.gmail_dominios, termos, apos)
        itens: list[dict[str, Any]] = []
        try:
            for id_msg in self._cliente.listar_ids(q, lim):
                msg = self._cliente.metadados(id_msg)
                if msg is None or msg.get("id") != id_msg:
                    continue
                if not mensagem_permitida(msg, politica.gmail_dominios):  # 2ª trava: o Google pode errar
                    self._descartar(agente, ferramenta, id_msg, args)
                    continue
                itens.append(resumo_da_mensagem(msg))
        except ErroGoogle as e:
            raise self._erro_google(agente, ferramenta, e, args) from None
        except Exception as e:
            raise self._falha_interna(agente, ferramenta, e, args) from None
        return self._concluir(agente, ferramenta, args, itens)

    def thread(self, agente: str, id_fio: str) -> dict[str, Any]:
        ferramenta = "mail_thread"
        args = {"id_fio": id_fio}
        politica = self._autorizar(agente, ferramenta, args)
        if not isinstance(id_fio, str) or not ID_GOOGLE.fullmatch(id_fio):
            raise self._negar(
                agente,
                ferramenta,
                "parametro_invalido",
                "id_fio: 8 a 32 caracteres hexadecimais minúsculos",
                codigo="parametro_invalido",
                args=args,
            )
        itens: list[dict[str, Any]] = []
        try:
            fio = self._cliente.fio(id_fio)
            brutas = fio.get("messages") if fio else None
            mensagens = [m for m in brutas if isinstance(m, dict)] if isinstance(brutas, list) else []
            validas: list[dict[str, Any]] = []
            for msg in mensagens:
                if mensagem_permitida(msg, politica.gmail_dominios):  # fio misto: só o que a política cobre
                    validas.append(msg)
                else:
                    self._descartar(agente, ferramenta, msg.get("id"), args)
            for msg in sorted(validas, key=data_ms):
                itens.append(mensagem_completa(msg))
        except ErroGoogle as e:
            raise self._erro_google(agente, ferramenta, e, args) from None
        except Exception as e:
            raise self._falha_interna(agente, ferramenta, e, args) from None
        if not itens:  # fio inexistente e fio sem nenhuma mensagem permitida são indistinguíveis de propósito
            raise self._negar(
                agente,
                ferramenta,
                "fora_da_politica",
                "fio fora da política deste agente",
                recursos=[id_fio],
                args=args,
            )
        return self._concluir(agente, ferramenta, args, itens)

    def _falha_interna(
        self, agente: str, ferramenta: str, e: Exception, args: Mapping[str, Any]
    ) -> ErroFerramenta:
        logger.error("falha interna em %s: %s", ferramenta, type(e).__name__)
        return self._negar(
            agente, ferramenta, "erro_interno", "falha interna", codigo="erro_interno", args=args
        )
