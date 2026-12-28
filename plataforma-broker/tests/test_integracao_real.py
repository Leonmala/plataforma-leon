"""Integração real: ingest HTTP -> Armazem SQLite/FTS5 -> ferramentas MCP com a política do mkt-powerdente.

Sem fakes do armazém. Prova o fluxo do agente de teste 1: grupo "Power Communication" + privados com
os membros atuais (chegando por número OU por LID), e nada de fora (outro grupo, privado de não membro,
"Aprovações").
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from plataforma_broker.armazem import Armazem
from plataforma_broker.ingest_api import criar_app_ingest
from plataforma_broker.mcp_server import ErroFerramenta, FerramentasWa
from plataforma_broker.politica import carregar_politicas
from tests.asgi import chamar
from tests.conftest import Infra

DONO = "5500000000000"
G = "120363000000000001@g.us"
G_OUTRO = "120363000000000002@g.us"
G_APROV = "120363000000000003@g.us"
A_PN = "5500000000001@s.whatsapp.net"
A_LID = "111111111111111@lid"
B_PN = "5500000000002@s.whatsapp.net"
B_LID = "222222222222222@lid"
C_PN = "5500000000003@s.whatsapp.net"
T0 = 1798000000

POLITICA = """agente: mkt-powerdente
ferramentas: [wa_conversas, wa_search, wa_thread]
whatsapp:
  conversas: []
  grupos_com_privados: []
  grupos_com_privados_por_nome: ["Power Communication"]
"""


def _msg(
    msg_id: str, chat: str, texto: str, ts: int, rem_pn: str | None, rem_lid: str | None
) -> dict[str, Any]:
    numero = rem_pn.split("@")[0] if rem_pn else None
    return {
        "tipo": "mensagem",
        "msg_id": msg_id,
        "chat_jid": chat,
        "de_mim": False,
        "ts": ts,
        "remetente": {"jid": rem_pn or rem_lid, "numero": numero, "lid": rem_lid, "nome": None},
        "tipo_msg": "texto",
        "texto": texto,
        "citada_id": None,
        "origem": "tempo_real",
    }


EVENTOS: list[dict[str, Any]] = [
    {"tipo": "chat", "chat_jid": G, "nome": "Power Communication", "grupo": True},
    {"tipo": "chat", "chat_jid": G_OUTRO, "nome": "Outro Cliente", "grupo": True},
    {"tipo": "chat", "chat_jid": G_APROV, "nome": "Aprovações", "grupo": True},
    {
        "tipo": "membros",
        "chat_jid": G,
        "membros": [
            {"jid": f"{DONO}@s.whatsapp.net", "numero": DONO, "lid": None, "admin": True},
            {"jid": A_LID, "numero": "5500000000001", "lid": A_LID, "admin": False},
            {"jid": B_LID, "numero": None, "lid": B_LID, "admin": False},
        ],
    },
    {"tipo": "pessoa", "numero": "5500000000002", "lid": B_LID, "nome": "Bia"},
    _msg("m1", G, "orçamento da campanha de janeiro", T0, None, A_LID),
    _msg("m2", A_PN, "proposta para o Paulo amanhã", T0 + 10, A_PN, None),
    _msg("m3", B_LID, "briefing do lançamento", T0 + 20, None, B_LID),
    _msg("m4", C_PN, "segredo do outro cliente", T0 + 30, C_PN, None),
    _msg("m5", G_OUTRO, "segredo do grupo vizinho", T0 + 40, C_PN, None),
    _msg("m6", G_APROV, "codigo 123456 aprovar", T0 + 50, None, A_LID),
]


@pytest.fixture
def sistema(tmp_path: Path, infra: Infra) -> tuple[Armazem, FerramentasWa]:
    arm = Armazem(str(tmp_path / "wa.db"), dono_numero=DONO)
    app = criar_app_ingest(arm, infra.tokens, infra.auditoria)
    token = infra.tokens.emitir("arquivador", tipo="ingest")
    corpo = json.dumps({"eventos": EVENTOS}).encode()
    status, _, resp = asyncio.run(
        chamar(app, "POST", "/ingest/wa", headers={"authorization": f"Bearer {token}"}, corpo=corpo)
    )
    assert status == 200, resp
    pol_dir = tmp_path / "politicas"
    pol_dir.mkdir()
    (pol_dir / "mkt-powerdente.yaml").write_text(POLITICA)
    fer = FerramentasWa(arm, infra.auditoria, carregar_politicas(pol_dir))
    return arm, fer


def _chats(saida: dict[str, Any]) -> set[str]:
    return {i["chat"] for i in saida["itens"]}


def test_agente_ve_grupo_e_privados_dos_membros(sistema: tuple[Armazem, FerramentasWa]) -> None:
    _, fer = sistema
    nomes = {i["nome"] for i in fer.conversas("mkt-powerdente")["itens"]}
    assert "Power Communication" in nomes
    assert "Outro Cliente" not in nomes and "Aprovações" not in nomes
    assert len(fer.conversas("mkt-powerdente")["itens"]) == 3  # grupo + privado A (número) + privado B (LID)


def test_busca_real_acha_permitido_e_nunca_o_de_fora(sistema: tuple[Armazem, FerramentasWa]) -> None:
    _, fer = sistema
    assert len(fer.search("mkt-powerdente", "orçamento")["itens"]) == 1
    assert len(fer.search("mkt-powerdente", "Paulo")["itens"]) == 1
    assert len(fer.search("mkt-powerdente", "briefing")["itens"]) == 1
    assert fer.search("mkt-powerdente", "segredo")["itens"] == []
    assert fer.search("mkt-powerdente", "codigo")["itens"] == []


def test_privado_por_lid_e_por_numero_e_a_mesma_conversa(sistema: tuple[Armazem, FerramentasWa]) -> None:
    _, fer = sistema
    por_lid = fer.thread("mkt-powerdente", A_LID)["itens"]
    por_num = fer.thread("mkt-powerdente", A_PN)["itens"]
    assert [m["msg_id"] for m in por_lid] == [m["msg_id"] for m in por_num] == ["m2"]


@pytest.mark.parametrize("chat", [C_PN, G_OUTRO, G_APROV])
def test_thread_fora_da_politica_e_negado(sistema: tuple[Armazem, FerramentasWa], chat: str) -> None:
    _, fer = sistema
    with pytest.raises(ErroFerramenta) as ei:
        fer.thread("mkt-powerdente", chat)
    assert ei.value.codigo == "negado"


def test_aprovacoes_nunca_gravado(sistema: tuple[Armazem, FerramentasWa]) -> None:
    arm, _ = sistema
    assert all(c["nome"] != "Aprovações" for c in arm.conversas(None))
    assert arm.buscar("codigo", {G_APROV}) == []


def test_edicao_sem_texto_do_arquivador_e_aceita(sistema: tuple[Armazem, FerramentasWa]) -> None:
    arm, fer = sistema
    aceitos, _ = arm.aplicar_eventos([{"tipo": "edicao", "msg_id": "m1", "chat_jid": G, "texto": None}])
    assert aceitos == 1
    assert fer.search("mkt-powerdente", "orçamento")["itens"] == []
