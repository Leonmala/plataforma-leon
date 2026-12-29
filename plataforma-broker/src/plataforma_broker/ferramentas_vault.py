"""Ferramentas `vault_listar`, `vault_ler`, `vault_buscar` e `vault_escrever` (anotações do próprio agente).

Cada chamada confere a política VIGENTE (ferramenta listada, vault configurado, `vault.escrita` para
escrever), usa só a pasta do agente autenticado e devolve o que o vault tem num envelope de conteúdo externo:
o vault guarda texto que o próprio agente escreveu, mas esse texto pode ter nascido de e-mails e conversas de
terceiros, então volta sempre como DADO (marcacao.envelope). A auditoria registra só o pseudônimo do caminho,
o tamanho e o SHA-256 do conteúdo (a cadeia guarda o HMAC deles em `args_hash`): nunca o conteúdo.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from plataforma_broker.auditoria import Auditoria
from plataforma_broker.marcacao import envelope
from plataforma_broker.mcp_server import FUSO, ErroFerramenta
from plataforma_broker.politica import Politica
from plataforma_broker.vault import MODOS, ErroVault, Vault

logger = logging.getLogger(__name__)

MAX_LISTA = 200
MAX_RESULTADOS = 20
MAX_Q = 200
CONTEXTO_TRECHO = 80
_CONTROLE_TEXTO = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # \t \n \r são permitidos no texto
_CONTROLE_Q = re.compile(r"[\x00-\x1f\x7f]")
_MOTIVOS = {
    "parametro_invalido": "parametro_invalido",
    "nao_encontrado": "nao_encontrado",
    "limite_excedido": "limite_excedido",
    "negado": "caminho_negado",
    "erro_interno": "erro_interno",
}


def _sha256(dados: bytes) -> str:
    return hashlib.sha256(dados).hexdigest()


def _trecho(linha: str, achado: re.Match[str]) -> str:
    inicio = max(0, achado.start() - CONTEXTO_TRECHO)
    fim = min(len(linha), achado.end() + CONTEXTO_TRECHO)
    return ("…" if inicio > 0 else "") + linha[inicio:fim] + ("…" if fim < len(linha) else "")


class FerramentasVault:
    def __init__(self, vault: Vault, auditoria: Auditoria, politicas: Mapping[str, Politica]) -> None:
        self._vault = vault
        self._auditoria = auditoria
        self._politicas = politicas  # a mesma instância viva: lida a cada chamada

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
        if politica.vault_limite_mb <= 0:
            raise self._negar(agente, ferramenta, "sem_vault", "política sem vault", args=args)
        if ferramenta == "vault_escrever" and not politica.vault_escrita:
            raise self._negar(
                agente,
                ferramenta,
                "escrita_nao_permitida",
                "escrita no vault não liberada na política",
                args=args,
            )
        return politica

    def _erro_vault(
        self, agente: str, ferramenta: str, e: ErroVault, args: Mapping[str, Any]
    ) -> ErroFerramenta:
        motivo = _MOTIVOS.get(e.codigo, "erro_interno")
        codigo = e.codigo if e.codigo in _MOTIVOS else "erro_interno"
        return self._negar(agente, ferramenta, motivo, e.mensagem, codigo=codigo, args=args)

    def _falha_interna(
        self, agente: str, ferramenta: str, e: Exception, args: Mapping[str, Any]
    ) -> ErroFerramenta:
        logger.error("falha interna em %s: %s", ferramenta, type(e).__name__)
        return self._negar(
            agente, ferramenta, "erro_interno", "falha interna", codigo="erro_interno", args=args
        )

    # --- ferramentas ------------------------------------------------------------------------------------
    def listar(self, agente: str, prefixo: str | None = None) -> dict[str, Any]:
        ferramenta = "vault_listar"
        args = {"prefixo": prefixo}
        self._autorizar(agente, ferramenta, args)
        try:
            entradas = self._vault.listar(agente, prefixo)
        except ErroVault as e:
            raise self._erro_vault(agente, ferramenta, e, args) from None
        except Exception as e:
            raise self._falha_interna(agente, ferramenta, e, args) from None
        itens = [
            {
                "caminho": e.caminho,
                "bytes": e.bytes,
                "modificado": datetime.fromtimestamp(e.modificado, FUSO).isoformat(timespec="seconds"),
            }
            for e in entradas[:MAX_LISTA]
        ]
        self._auditoria.registrar(
            agente, ferramenta, "permitido", "ok", [], {"prefixo": prefixo, "n": len(entradas)}
        )
        saida = envelope(itens)
        saida["total"] = len(entradas)
        return saida

    def ler(self, agente: str, caminho: str) -> dict[str, Any]:
        ferramenta = "vault_ler"
        args = {"caminho": caminho}
        self._autorizar(agente, ferramenta, args)
        try:
            dados = self._vault.ler(agente, caminho)
        except ErroVault as e:
            raise self._erro_vault(agente, ferramenta, e, args) from None
        except Exception as e:
            raise self._falha_interna(agente, ferramenta, e, args) from None
        self._auditoria.registrar(
            agente,
            ferramenta,
            "permitido",
            "ok",
            [caminho],
            {"bytes": len(dados), "sha256": _sha256(dados)},
        )
        item = {"caminho": caminho, "bytes": len(dados), "texto": dados.decode("utf-8", errors="replace")}
        return envelope([item])

    def buscar(self, agente: str, q: str) -> dict[str, Any]:
        ferramenta = "vault_buscar"
        args = {"q": q}
        self._autorizar(agente, ferramenta, args)
        if not isinstance(q, str) or not q.strip() or len(q) > MAX_Q or _CONTROLE_Q.search(q):
            raise self._negar(
                agente,
                ferramenta,
                "parametro_invalido",
                f"q: texto de 1 a {MAX_Q} caracteres, em uma linha",
                codigo="parametro_invalido",
                args=args,
            )
        padrao = re.compile(re.escape(q), re.IGNORECASE)
        itens: list[dict[str, Any]] = []
        try:
            for entrada in self._vault.listar(agente):
                try:
                    texto = self._vault.ler(agente, entrada.caminho).decode("utf-8", errors="replace")
                except ErroVault:
                    continue  # sumiu ou virou algo estranho entre a listagem e a leitura: ignora
                for numero, linha in enumerate(texto.splitlines(), start=1):
                    achado = padrao.search(linha)
                    if achado is not None:
                        itens.append(
                            {"caminho": entrada.caminho, "linha": numero, "trecho": _trecho(linha, achado)}
                        )
                        if len(itens) >= MAX_RESULTADOS:
                            break
                if len(itens) >= MAX_RESULTADOS:
                    break
        except ErroVault as e:
            raise self._erro_vault(agente, ferramenta, e, args) from None
        except Exception as e:
            raise self._falha_interna(agente, ferramenta, e, args) from None
        self._auditoria.registrar(
            agente, ferramenta, "permitido", "ok", [], {"q": q, "resultados": len(itens)}
        )
        return envelope(itens)

    def escrever(self, agente: str, caminho: str, texto: str, modo: str = "substituir") -> dict[str, Any]:
        ferramenta = "vault_escrever"
        dados_audit = {"caminho": caminho, "modo": modo}
        politica = self._autorizar(agente, ferramenta, dados_audit)
        problema: str | None = None
        dados = b""
        if modo not in MODOS:
            problema = "modo: substituir ou anexar"
        elif not isinstance(texto, str) or not texto:
            problema = "texto: não pode ser vazio"
        elif _CONTROLE_TEXTO.search(texto):
            problema = "texto: caracteres de controle não são aceitos"
        else:
            try:
                dados = texto.encode("utf-8")
            except UnicodeEncodeError:
                problema = "texto: não é UTF-8 válido"
        if problema is not None:
            raise self._negar(
                agente,
                ferramenta,
                "parametro_invalido",
                problema,
                codigo="parametro_invalido",
                args=dados_audit,
            )
        limite = politica.vault_limite_mb * 1024 * 1024
        try:
            tamanho, total = self._vault.escrever(agente, caminho, dados, modo, limite)
        except ErroVault as e:
            raise self._erro_vault(agente, ferramenta, e, dados_audit) from None
        except Exception as e:
            raise self._falha_interna(agente, ferramenta, e, dados_audit) from None
        self._auditoria.registrar(
            agente,
            ferramenta,
            "permitido",
            "ok",
            [caminho],
            {"modo": modo, "bytes": len(dados), "sha256": _sha256(dados)},
        )
        return {
            "caminho": caminho,
            "modo": modo,
            "bytes": tamanho,
            "total_bytes": total,
            "limite_bytes": limite,
        }
