"""Ferramentas MCP de escrita (`wa_enviar`, `mail_enviar`, `minhas_pendentes`) e montagem do snapshot.

As ferramentas NUNCA executam nada: validam, conferem a política e criam uma pendente na fila
(pendentes.py), devolvendo só `{"pending_id": ...}`. Quem executa é o /interno (interno_api.py), depois da
aprovação humana, com nova conferência da política. Regras de destino:
  - WhatsApp: exatamente as conversas que a política deixa o agente LER (chave `whatsapp`) e
    `escrita.whatsapp`;
  - e-mail: domínio exato em `gmail.dominios` para cada destinatário (para e cc) e `escrita.email`.
Nada de conteúdo vai para auditoria ou log: só ids, destinos pseudonimizados e o hash do snapshot.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from plataforma_broker.auditoria import Auditoria
from plataforma_broker.mcp_server import MAX_CHAT, ErroFerramenta, canonico_padrao
from plataforma_broker.pendentes import (
    LimiteHora,
    LimitePendentes,
    Pendente,
    Pendentes,
    TravaAtiva,
    hash_do_snapshot,
)
from plataforma_broker.politica import Politica
from plataforma_broker.protocolos import ArmazemLike

logger = logging.getLogger(__name__)

MAX_TEXTO_WA = 4000
MAX_ASSUNTO = 200
MAX_CORPO = 20000
MAX_DESTINATARIOS = 10
MAX_LISTA_PENDENTES = 20

_CONTROLE_TEXTO = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # \t \n \r são permitidos no corpo
_CONTROLE_LINHA = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029]")  # assunto: nenhuma quebra de linha
_LINK = re.compile(r"(https?://|www\.)", re.IGNORECASE)
_NOME_E_ENDERECO = re.compile(r"[^<>]*<([^<>\s]+)>")
_LOCAL = re.compile(r"[a-z0-9._%+'-]{1,64}")
_DOMINIO = re.compile(
    r"(?=.{3,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+"
)


class _ParametroInvalido(ValueError):
    pass


# --- snapshot -----------------------------------------------------------------------------------------------
def montar_snapshot(
    agente: str, acao: str, destinos: Sequence[str], conteudo: Mapping[str, Any], criado_em: str
) -> tuple[str, str]:
    """(JSON canônico, sha256 hex). Chaves ordenadas, sem espaços, UTF-8: mesmo dado, mesmo hash."""
    dados = {
        "agente": agente,
        "acao": acao,
        "destinos": list(destinos),
        "conteudo": dict(conteudo),
        "criado_em": criado_em,
    }
    texto = json.dumps(dados, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return texto, hash_do_snapshot(texto)


# --- validação de parâmetros ---------------------------------------------------------------------------
def _texto_wa(texto: Any) -> str:
    if not isinstance(texto, str) or not texto.strip() or len(texto) > MAX_TEXTO_WA:
        raise _ParametroInvalido(f"texto: de 1 a {MAX_TEXTO_WA} caracteres")
    if _CONTROLE_TEXTO.search(texto):
        raise _ParametroInvalido("texto: caracteres de controle não são aceitos")
    return texto


def _assunto(assunto: Any) -> str:
    if not isinstance(assunto, str) or not assunto.strip() or len(assunto) > MAX_ASSUNTO:
        raise _ParametroInvalido(f"assunto: de 1 a {MAX_ASSUNTO} caracteres")
    if _CONTROLE_LINHA.search(assunto):
        raise _ParametroInvalido("assunto: sem quebra de linha nem caracteres de controle")
    return assunto.strip()


def _corpo(corpo: Any) -> str:
    if not isinstance(corpo, str) or not corpo.strip() or len(corpo) > MAX_CORPO:
        raise _ParametroInvalido(f"corpo: de 1 a {MAX_CORPO} caracteres")
    if _CONTROLE_TEXTO.search(corpo):
        raise _ParametroInvalido("corpo: caracteres de controle não são aceitos")
    return corpo


def endereco_canonico(valor: Any) -> str:
    """`Nome <A@Dom.com>` ou `a@dom.com` -> `a@dom.com` (minúsculo, sem nome). Levanta _ParametroInvalido."""
    if not isinstance(valor, str) or not valor.strip() or len(valor) > 320 or _CONTROLE_LINHA.search(valor):
        raise _ParametroInvalido("destinatário inválido")
    s = valor.strip()
    com_nome = _NOME_E_ENDERECO.fullmatch(s)
    if com_nome:
        s = com_nome.group(1)
    s = s.lower()
    local, arroba, dominio = s.partition("@")
    if (
        not arroba
        or not _LOCAL.fullmatch(local)
        or local.startswith(".")
        or local.endswith(".")
        or ".." in local
        or not _DOMINIO.fullmatch(dominio)
    ):
        raise _ParametroInvalido("destinatário inválido")
    return s


def dominio_do_email(endereco: str) -> str:
    return endereco.rpartition("@")[2].lower()


def _destinatarios(para: Any, cc: Any) -> tuple[list[str], list[str]]:
    if not isinstance(para, list) or (cc is not None and not isinstance(cc, list)):
        raise _ParametroInvalido("para/cc: devem ser listas de endereços")
    cc_lista: list[Any] = cc or []
    if not para or not 1 <= len(para) + len(cc_lista) <= MAX_DESTINATARIOS:
        raise _ParametroInvalido(f"destinatários: de 1 a {MAX_DESTINATARIOS} no total, ao menos um em `para`")
    saida_para: list[str] = []
    for item in para:
        endereco = endereco_canonico(item)
        if endereco not in saida_para:
            saida_para.append(endereco)
    saida_cc: list[str] = []
    for item in cc_lista:
        endereco = endereco_canonico(item)
        if endereco not in saida_para and endereco not in saida_cc:
            saida_cc.append(endereco)
    return saida_para, saida_cc


# --- política ------------------------------------------------------------------------------------------
def conversas_legiveis(armazem: ArmazemLike, politica: Politica) -> tuple[set[str], list[str]]:
    """Conversas que a política deixa LER agora (recalculado: membros de grupo mudam) e os avisos."""
    permitidos = set(
        armazem.resolver_conversas(
            list(politica.conversas),
            list(politica.grupos_com_privados),
            list(politica.grupos_com_privados_por_nome),
        )
    )
    return permitidos, list(armazem.ultimos_avisos)


def revalidar(
    dados: Mapping[str, Any], politicas: Mapping[str, Politica], armazem: ArmazemLike
) -> str | None:
    """Confere o snapshot contra a política VIGENTE. None = pode executar; senão o código do motivo."""
    agente, acao, destinos = dados.get("agente"), dados.get("acao"), dados.get("destinos")
    if not isinstance(agente, str) or not isinstance(destinos, list) or not destinos:
        return "politica_mudou"
    politica = politicas.get(agente)
    if politica is None or acao not in politica.ferramentas:
        return "politica_mudou"
    if not all(isinstance(d, str) for d in destinos):
        return "politica_mudou"
    if acao == "wa_enviar":
        if not politica.escrita_whatsapp:
            return "politica_mudou"
        try:
            permitidos, _ = conversas_legiveis(armazem, politica)
        except Exception as e:
            logger.error("falha ao revalidar a política: %s", type(e).__name__)
            return "revalidacao_falhou"
        return None if all(d in permitidos for d in destinos) else "politica_mudou"
    if acao == "mail_enviar":
        if not politica.escrita_email:
            return "politica_mudou"
        dominios = set(politica.gmail_dominios)
        return None if all(dominio_do_email(d) in dominios for d in destinos) else "politica_mudou"
    return "politica_mudou"


def previa_de(pendente: Pendente) -> dict[str, Any]:
    """O que o verificador mostra ao Leon (sanear e fatiar é com ele)."""
    dados = pendente.dados()
    conteudo = dados.get("conteudo", {})
    if pendente.acao == "mail_enviar":
        linhas = [f"Para: {', '.join(conteudo.get('para', []))}"]
        if conteudo.get("cc"):
            linhas.append(f"Cc: {', '.join(conteudo['cc'])}")
        linhas.append(f"Assunto: {conteudo.get('assunto', '')}")
        texto = "\n".join(linhas) + f"\n\n{conteudo.get('corpo', '')}"
    else:
        texto = str(conteudo.get("texto", ""))
    return {
        "acao": pendente.acao,
        "destinos": list(dados.get("destinos", [])),
        "risco": list(pendente.risco),
        "texto": texto,
    }


# --- ferramentas ---------------------------------------------------------------------------------------
class FerramentasEscrita:
    """Lógica das três ferramentas, sem MCP no meio (o agente chega por parâmetro)."""

    def __init__(
        self,
        pendentes: Pendentes,
        auditoria: Auditoria,
        politicas: Mapping[str, Politica],
        armazem: ArmazemLike,
        canonico: Callable[[str], str] | None = None,
        relogio: Callable[[], float] = time.time,
    ) -> None:
        self._pendentes = pendentes
        self._auditoria = auditoria
        self._politicas = politicas  # instância viva (PoliticasVigentes): lida a cada chamada
        self._armazem = armazem
        self._canonico = canonico or canonico_padrao
        self._relogio = relogio

    # --- auxiliares ------------------------------------------------------------------------------------
    def _negar(
        self,
        agente: str,
        ferramenta: str,
        motivo: str,
        mensagem: str,
        *,
        codigo: str = "negado",
        recursos: Sequence[str] = (),
    ) -> ErroFerramenta:
        self._auditoria.registrar(agente, ferramenta, "negado", motivo, recursos, None)
        return ErroFerramenta(codigo, mensagem)

    def _autorizar(self, agente: str, ferramenta: str, flag: str | None = None) -> Politica:
        politica = self._politicas.get(agente)
        if politica is None:
            raise self._negar(agente, ferramenta, "sem_politica", "agente sem política")
        if ferramenta not in politica.ferramentas:
            raise self._negar(agente, ferramenta, "ferramenta_nao_permitida", "ferramenta fora da política")
        if flag is not None and not getattr(politica, flag):
            raise self._negar(agente, ferramenta, "escrita_nao_permitida", "escrita não liberada na política")
        return politica

    def _checar_trava(self, agente: str, ferramenta: str) -> None:
        if self._pendentes.trava_ativa():
            raise self._negar(agente, ferramenta, "trava_ativa", "escrita suspensa", codigo="trava_ativa")

    def _invalido(self, agente: str, ferramenta: str, e: _ParametroInvalido) -> ErroFerramenta:
        return self._negar(agente, ferramenta, "parametro_invalido", str(e), codigo="parametro_invalido")

    def _fora(self, agente: str, ferramenta: str, destinos: Sequence[str]) -> ErroFerramenta:
        return self._negar(
            agente,
            ferramenta,
            "fora_da_politica",
            "destino fora da política deste agente",
            recursos=destinos,
        )

    def _criar(
        self,
        agente: str,
        ferramenta: str,
        destinos: list[str],
        conteudo: Mapping[str, Any],
        textos: Sequence[str],
    ) -> dict[str, Any]:
        criado_em = datetime.fromtimestamp(self._relogio(), UTC).isoformat(timespec="seconds")
        try:
            snapshot, hash_ = montar_snapshot(agente, ferramenta, destinos, conteudo, criado_em)
            risco: list[str] = []
            if self._pendentes.destinos_novos(agente, destinos):
                risco.append("externo_novo")
            if any(_LINK.search(t) for t in textos):
                risco.append("link")
            pendente = self._pendentes.criar(
                agente=agente, acao=ferramenta, snapshot=snapshot, snapshot_hash=hash_, risco=risco
            )
        except TravaAtiva:
            raise self._negar(
                agente, ferramenta, "trava_ativa", "escrita suspensa", codigo="trava_ativa"
            ) from None
        except LimitePendentes:
            raise self._negar(
                agente,
                ferramenta,
                "limite_pendentes",
                "você já tem o máximo de pendentes abertas; aguarde a decisão",
                codigo="limite_pendentes",
            ) from None
        except LimiteHora:
            raise self._negar(
                agente, ferramenta, "limite_hora", "limite de envios por hora atingido", codigo="limite_hora"
            ) from None
        except Exception as e:
            logger.error("falha ao criar pendente em %s: %s", ferramenta, type(e).__name__)
            raise self._negar(
                agente, ferramenta, "erro_interno", "falha interna", codigo="erro_interno"
            ) from None
        self._auditoria.registrar(
            agente,
            ferramenta,
            "permitido",
            "pendente_criada",
            destinos,
            {"pending_id": pendente.id, "snapshot_hash": hash_},
        )
        return {"pending_id": pendente.id}

    # --- ferramentas -----------------------------------------------------------------------------------
    def wa_enviar(self, agente: str, conversa: str, texto: str) -> dict[str, Any]:
        ferramenta = "wa_enviar"
        politica = self._autorizar(agente, ferramenta, "escrita_whatsapp")
        self._checar_trava(agente, ferramenta)
        try:
            if not isinstance(conversa, str) or not conversa.strip() or len(conversa) > MAX_CHAT:
                raise _ParametroInvalido("conversa: JID inválido")
            try:
                destino = self._canonico(conversa)
            except ValueError:
                raise _ParametroInvalido("conversa: JID inválido") from None
            texto_ok = _texto_wa(texto)
        except _ParametroInvalido as e:
            raise self._invalido(agente, ferramenta, e) from None
        try:
            permitidos, avisos = conversas_legiveis(self._armazem, politica)
        except Exception as e:
            logger.error("falha ao resolver conversas em wa_enviar: %s", type(e).__name__)
            raise self._negar(
                agente, ferramenta, "erro_interno", "falha interna", codigo="erro_interno"
            ) from None
        for aviso in avisos:  # p.ex. nome de grupo ambíguo: nega esse item e audita
            self._auditoria.registrar(agente, ferramenta, "negado", "nome_ambiguo", [aviso], None)
        if destino not in permitidos:
            raise self._fora(agente, ferramenta, [destino])
        return self._criar(agente, ferramenta, [destino], {"texto": texto_ok}, [texto_ok])

    def mail_enviar(
        self, agente: str, para: list[str], assunto: str, corpo: str, cc: list[str] | None = None
    ) -> dict[str, Any]:
        ferramenta = "mail_enviar"
        politica = self._autorizar(agente, ferramenta, "escrita_email")
        self._checar_trava(agente, ferramenta)
        try:
            para_ok, cc_ok = _destinatarios(para, cc)
            assunto_ok = _assunto(assunto)
            corpo_ok = _corpo(corpo)
        except _ParametroInvalido as e:
            raise self._invalido(agente, ferramenta, e) from None
        destinos = para_ok + cc_ok
        dominios = set(politica.gmail_dominios)
        fora = [d for d in destinos if dominio_do_email(d) not in dominios]
        if fora:
            raise self._fora(agente, ferramenta, fora)
        conteudo = {"para": para_ok, "cc": cc_ok, "assunto": assunto_ok, "corpo": corpo_ok}
        return self._criar(agente, ferramenta, destinos, conteudo, [assunto_ok, corpo_ok])

    def minhas_pendentes(self, agente: str) -> dict[str, Any]:
        """Estado das pendentes do próprio agente: nunca o conteúdo, nunca as de outros."""
        ferramenta = "minhas_pendentes"
        self._autorizar(agente, ferramenta)
        try:
            lista = self._pendentes.listar_do_agente(agente, MAX_LISTA_PENDENTES)
            itens = [
                {
                    "pending_id": p.id,
                    "acao": p.acao,
                    "estado": p.estado,
                    "destinos": list(p.dados().get("destinos", [])),
                    "criada_em": datetime.fromtimestamp(p.criado_em, UTC).isoformat(timespec="seconds"),
                    "resumo": p.resumo,
                    "motivo": p.motivo,
                }
                for p in lista
            ]
        except Exception as e:
            logger.error("falha em minhas_pendentes: %s", type(e).__name__)
            raise self._negar(
                agente, ferramenta, "erro_interno", "falha interna", codigo="erro_interno"
            ) from None
        self._auditoria.registrar(agente, ferramenta, "permitido", "ok", [], None)
        return {"pendentes": itens}
