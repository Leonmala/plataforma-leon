"""Fakes de teste: armazém em memória com o mesmo contrato do armazem.Armazem real."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from plataforma_broker.armazem import EventoInvalido
from plataforma_broker.politica import Politica


def canonico(jid: str) -> str:
    """Canonicalização mínima (réplica do contrato de jid.canonico) para os testes."""
    if not isinstance(jid, str):
        raise ValueError("jid inválido")
    s = jid.strip().lower()
    if not s or "@" not in s or re.search(r"\s", s):
        raise ValueError("jid inválido")
    usuario, _, dominio = s.partition("@")
    usuario = usuario.split(":")[0]
    if dominio == "c.us":
        dominio = "s.whatsapp.net"
    if not usuario or dominio not in ("s.whatsapp.net", "lid", "g.us"):
        raise ValueError("jid inválido")
    return f"{usuario}@{dominio}"


def fts_literal(q: str) -> str:
    termos = [t.replace('"', "") for t in q.split()]
    termos = [t for t in termos if t]
    if len(termos) > 20:
        raise ValueError("termos demais")
    return " ".join(f'"{t}"' for t in termos)


@dataclass
class Msg:
    msg_id: str
    chat: str
    remetente: str
    ts: int
    texto: str
    de_mim: bool = False
    editada: bool = False


@dataclass
class FakeArmazem:
    """Conversas: jid -> {nome, grupo, membros}. Mensagens em `mensagens`."""

    chats: dict[str, dict[str, Any]] = field(default_factory=dict)
    mensagens: list[Msg] = field(default_factory=list)
    ultimos_avisos: list[str] = field(default_factory=list)
    eventos_recebidos: list[list[dict[str, Any]]] = field(default_factory=list)
    exclusoes_lista: list[str] = field(default_factory=list)
    nomes_excluidos: list[str] = field(default_factory=lambda: ["Aprovações"])
    chamadas: list[str] = field(default_factory=list)
    esquecidos: list[tuple[str, str]] = field(default_factory=list)
    fechado: bool = False

    # --- ingest -----------------------------------------------------------------
    def aplicar_eventos(self, eventos: Sequence[dict[str, Any]]) -> tuple[int, int]:
        self.chamadas.append("aplicar_eventos")
        for i, e in enumerate(eventos):
            if e.get("tipo") not in {"chat", "membros", "pessoa", "mensagem", "edicao", "apagada"}:
                raise EventoInvalido(i, "tipo desconhecido")
        self.eventos_recebidos.append(list(eventos))
        return len(eventos), 0

    def exclusoes(self) -> dict[str, list[str]]:
        return {"jids": list(self.exclusoes_lista), "nomes": list(self.nomes_excluidos)}

    def adicionar_exclusao(self, jid: str) -> None:
        self.exclusoes_lista.append(jid)

    # --- política / leitura -------------------------------------------------------
    def resolver_conversas(
        self,
        conversas: Sequence[str],
        grupos_com_privados: Sequence[str],
        grupos_com_privados_por_nome: Sequence[str],
    ) -> set[str]:
        self.chamadas.append("resolver_conversas")
        self.ultimos_avisos = []
        saida: set[str] = {canonico(c) for c in conversas}
        grupos = {canonico(g) for g in grupos_com_privados}
        for nome in grupos_com_privados_por_nome:
            achados = [j for j, c in self.chats.items() if c.get("grupo") and c.get("nome") == nome]
            if len(achados) == 1:
                grupos.add(achados[0])
            elif len(achados) > 1:
                self.ultimos_avisos.append(f"nome ambíguo: {nome}")
        for g in grupos:
            saida.add(g)
            for membro in self.chats.get(g, {}).get("membros", []):
                saida.add(canonico(membro))
        return saida

    def conversas(self, permitidos: set[str] | None) -> list[dict[str, Any]]:
        self.chamadas.append("conversas")
        saida: list[dict[str, Any]] = []
        for jid, c in sorted(self.chats.items()):
            if permitidos is not None and jid not in permitidos:
                continue
            msgs = [m for m in self.mensagens if m.chat == jid]
            saida.append(
                {
                    "chat": jid,
                    "nome": c.get("nome"),
                    "grupo": bool(c.get("grupo")),
                    "ultima_ts": max((m.ts for m in msgs), default=None),
                    "total_msgs": len(msgs),
                }
            )
        return saida

    def buscar(
        self,
        q: str,
        permitidos: set[str] | None,
        chat: str | None = None,
        desde: int | None = None,
        ate: int | None = None,
        limite: int = 20,
    ) -> list[dict[str, Any]]:
        self.chamadas.append("buscar")
        fts_literal(q)
        termos = [t.lower() for t in q.split() if t.replace('"', "")]
        saida: list[dict[str, Any]] = []
        for m in sorted(self.mensagens, key=lambda x: -x.ts):
            if permitidos is not None and m.chat not in permitidos:
                continue
            if chat is not None and m.chat != chat:
                continue
            if desde is not None and m.ts < desde:
                continue
            if ate is not None and m.ts > ate:
                continue
            if termos and not all(t in m.texto.lower() for t in termos):
                continue
            saida.append(
                {
                    "msg_id": m.msg_id,
                    "chat": m.chat,
                    "chat_nome": self.chats.get(m.chat, {}).get("nome"),
                    "remetente": m.remetente,
                    "de_mim": m.de_mim,
                    "ts": m.ts,
                    "trecho": m.texto[:200],
                }
            )
        return saida[:limite]

    def thread(
        self,
        chat: str,
        permitidos: set[str] | None,
        ate: int | None = None,
        limite: int = 50,
    ) -> list[dict[str, Any]]:
        self.chamadas.append("thread")
        sel = [
            m
            for m in self.mensagens
            if m.chat == chat
            and (permitidos is None or m.chat in permitidos)
            and (ate is None or m.ts <= ate)
        ]
        sel.sort(key=lambda m: m.ts)
        return [
            {
                "msg_id": m.msg_id,
                "chat": m.chat,
                "remetente": m.remetente,
                "de_mim": m.de_mim,
                "ts": m.ts,
                "texto": m.texto,
                "editada": m.editada,
            }
            for m in sel[-limite:]
        ]

    def esquecer_conversa(self, jid: str) -> dict[str, Any]:
        self.esquecidos.append(("conversa", jid))
        return {"conversa": jid, "mensagens_apagadas": 0}

    def esquecer_pessoa(self, numero_ou_lid: str) -> dict[str, Any]:
        self.esquecidos.append(("pessoa", numero_ou_lid))
        return {"pessoa": numero_ou_lid, "mensagens_apagadas": 0}

    def fechar(self) -> None:
        self.fechado = True


GRUPO = "120363000000000001@g.us"
GRUPO_OUTRO = "120363000000000002@g.us"
PRIV_MEMBRO = "5511999990001@s.whatsapp.net"
PRIV_FORA = "5511999990002@s.whatsapp.net"
PRIV_SEGREDO = "5511999990003@s.whatsapp.net"
T0 = 1_798_050_504  # 2026-12-23 ~ 20:08 UTC


def armazem_exemplo() -> FakeArmazem:
    """Dois grupos e três privados; só GRUPO + PRIV_MEMBRO entram na política do agente A."""
    a = FakeArmazem()
    a.chats = {
        GRUPO: {"nome": "Power Communication", "grupo": True, "membros": [PRIV_MEMBRO]},
        GRUPO_OUTRO: {"nome": "Família", "grupo": True, "membros": [PRIV_FORA]},
        PRIV_MEMBRO: {"nome": "Fulano", "grupo": False},
        PRIV_FORA: {"nome": "Beltrano", "grupo": False},
        PRIV_SEGREDO: {"nome": "Segredo", "grupo": False},
    }
    a.mensagens = [
        Msg("m1", GRUPO, "Fulano", T0, "Reunião de marketing amanhã"),
        Msg("m2", GRUPO, "Leon", T0 + 60, "Combinado, fechamos o orçamento", de_mim=True),
        Msg("m3", PRIV_MEMBRO, "Fulano", T0 + 120, "Mandei o orçamento por aqui"),
        Msg("m4", GRUPO_OUTRO, "Beltrano", T0 + 180, "Almoço de domingo e orçamento da casa"),
        Msg("m5", PRIV_FORA, "Beltrano", T0 + 240, "Senha do cofre: 1234 orçamento"),
        Msg("m6", PRIV_SEGREDO, "Segredo", T0 + 300, "orçamento ultra secreto"),
    ]
    return a


TODAS = ("wa_conversas", "wa_search", "wa_thread")


def politicas_exemplo() -> dict[str, Politica]:
    return {
        # A: grupo "Power Communication" (por nome) + privados dos membros atuais
        "a": Politica("a", TODAS, (), (), ("Power Communication",)),
        # B: só o grupo "Família" por JID exato (sem privados)
        "b": Politica("b", TODAS, (GRUPO_OUTRO,), (), ()),
        # C: só wa_conversas
        "c": Politica("c", ("wa_conversas",), (GRUPO,), (), ()),
        # D: grupo + privados por JID do grupo
        "d": Politica("d", TODAS, (), (GRUPO_OUTRO,), ()),
    }
