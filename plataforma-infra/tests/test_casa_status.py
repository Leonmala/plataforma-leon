"""Testes do `GET /status`: campos fixos, Bearer, códigos enumerados e nada de conteúdo."""

import http.client
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from casa_falsos import CANARIO, SHA_A

from casa_agentes.status import ServidorStatus, montar_status
from casa_agentes.tipos import CODIGOS, codigo_seguro

TOKEN = "S" * 40
CAMPOS = {"commit_aplicado", "aplicado_em", "commit_remoto", "erro_validacao_curto", "agentes", "gateway"}


def _bruto() -> dict[str, Any]:
    return {
        "commit_aplicado": SHA_A,
        "aplicado_em": "2027-01-15T08:00:00Z",
        "commit_remoto": SHA_A,
        "erro_validacao_curto": None,
        "agentes": [
            {
                "nome": "mkt-powerdente",
                "ativo": True,
                "aplicado_ok": True,
                "fumaca": {"passou": 2, "falhou": 0, "quando": "2027-01-15T08:00:45Z"},
            }
        ],
        "gateway": {"rodando": True, "reinicios": 0},
    }


class Cliente:
    def __init__(self, porta: int) -> None:
        self.porta = porta

    def pedir(
        self, caminho: str = "/status", token: str | None = TOKEN, metodo: str = "GET"
    ) -> tuple[int, dict[str, Any], dict[str, str]]:
        con = http.client.HTTPConnection("127.0.0.1", self.porta, timeout=5)
        cab = {} if token is None else {"Authorization": f"Bearer {token}"}
        con.request(metodo, caminho, headers=cab)
        r = con.getresponse()
        corpo = json.loads(r.read())
        cabecalhos = {k.lower(): v for k, v in r.getheaders()}
        con.close()
        return r.status, corpo, cabecalhos


@pytest.fixture
def servidor(tmp_path: Path) -> Iterator[tuple[ServidorStatus, Cliente, dict[str, Any], Path]]:
    arq = tmp_path / "status-token"
    arq.write_text(TOKEN + "\n")
    estado = _bruto()
    srv = ServidorStatus("127.0.0.1", 0, arq, lambda: estado)
    srv.iniciar()
    try:
        yield srv, Cliente(srv.porta), estado, arq
    finally:
        srv.parar()


def test_status_devolve_so_os_campos_fixos(servidor: Any) -> None:
    _, cli, _, _ = servidor
    codigo, corpo, cab = cli.pedir()
    assert codigo == 200
    assert set(corpo) == CAMPOS
    assert corpo["agentes"][0]["nome"] == "mkt-powerdente"
    assert set(corpo["agentes"][0]) == {"nome", "ativo", "aplicado_ok", "avisos", "fumaca"}
    assert set(corpo["agentes"][0]["fumaca"]) == {"passou", "falhou", "quando"}
    assert cab["content-type"] == "application/json" and cab["cache-control"] == "no-store"


@pytest.mark.parametrize("token", [None, "errado", "", TOKEN + "x"])
def test_sem_bearer_certo_nao_entra(servidor: Any, token: str | None) -> None:
    _, cli, _, _ = servidor
    codigo, corpo, _ = cli.pedir(token=token)
    assert codigo == 401 and corpo == {"erro": "nao_autorizado"}


def test_so_get_status_existe(servidor: Any) -> None:
    _, cli, _, _ = servidor
    assert cli.pedir("/")[0] == 404
    assert cli.pedir("/status/x")[0] == 404
    assert cli.pedir("/status?x=1")[0] == 404
    for metodo in ("POST", "PUT", "DELETE", "PATCH"):
        assert cli.pedir(metodo=metodo)[0] == 405


def test_sem_arquivo_de_token_ou_vazio_recusa_tudo(servidor: Any) -> None:
    _, cli, _, arq = servidor
    arq.write_text("\n")
    assert cli.pedir()[0] == 503
    arq.unlink()
    assert cli.pedir()[0] == 503


def test_token_rodado_no_arquivo_vale_sem_reiniciar(servidor: Any) -> None:
    _, cli, _, arq = servidor
    arq.write_text("N" * 40)
    assert cli.pedir()[0] == 401
    assert cli.pedir(token="N" * 40)[0] == 200


def test_provedor_que_quebra_devolve_so_um_codigo(tmp_path: Path) -> None:
    arq = tmp_path / "t"
    arq.write_text(TOKEN)

    def quebra() -> dict[str, Any]:
        raise RuntimeError(CANARIO)

    srv = ServidorStatus("127.0.0.1", 0, arq, quebra)
    srv.iniciar()
    try:
        codigo, corpo, _ = Cliente(srv.porta).pedir()
    finally:
        srv.parar()
    assert codigo == 500 and corpo == {"erro": "erro_interno"} and CANARIO not in json.dumps(corpo)


def test_texto_livre_no_estado_nao_atravessa_o_filtro() -> None:
    sujo = _bruto()
    sujo["commit_aplicado"] = f"{CANARIO}"
    sujo["aplicado_em"] = CANARIO
    sujo["commit_remoto"] = CANARIO
    sujo["erro_validacao_curto"] = f"toolset_proibido: {CANARIO}"
    sujo["extra"] = CANARIO
    sujo["agentes"] = [
        {"nome": CANARIO, "ativo": True, "aplicado_ok": True, "fumaca": {}},
        {
            "nome": "ok-agente",
            "ativo": "sim",
            "aplicado_ok": 1,
            "avisos": ["telegram_sem_token", CANARIO, 7, "erro_interno"],
            "fumaca": {"passou": CANARIO, "falhou": True, "quando": CANARIO, "resposta": CANARIO},
            "resposta": CANARIO,
        },
        "texto",
    ]
    sujo["gateway"] = {"rodando": "sim", "reinicios": -4, "log": CANARIO}
    saida = montar_status(sujo)
    assert CANARIO not in json.dumps(saida)
    assert saida["commit_aplicado"] is None and saida["commit_remoto"] is None
    assert saida["erro_validacao_curto"] == "toolset_proibido"
    assert saida["agentes"] == [
        {
            "nome": "ok-agente",
            "ativo": False,
            "aplicado_ok": False,
            "avisos": ["telegram_sem_token"],
            "fumaca": {"passou": 0, "falhou": 0, "quando": None},
        }
    ]
    assert saida["gateway"] == {"rodando": False, "reinicios": 0}


def test_erro_fora_da_lista_vira_erro_interno() -> None:
    bruto = _bruto()
    bruto["erro_validacao_curto"] = f"qualquer coisa {CANARIO}"
    assert montar_status(bruto)["erro_validacao_curto"] == "erro_interno"


def test_estado_vazio_ou_lixo_nao_derruba() -> None:
    assert set(montar_status({})) == CAMPOS
    assert montar_status({"agentes": "x", "gateway": 3})["agentes"] == []


def test_lista_de_agentes_e_limitada() -> None:
    bruto = _bruto()
    bruto["agentes"] = [{"nome": f"agente-{i:03d}", "ativo": True} for i in range(500)]
    assert len(montar_status(bruto)["agentes"]) == 50


def test_codigos_enumerados_cobrem_os_da_spec_e_sao_so_identificadores() -> None:
    assert {"toolset_proibido", "politica_recusada"} <= CODIGOS
    assert all(c.replace("_", "").isalnum() and c == c.lower() for c in CODIGOS)
    assert codigo_seguro("nao_existe") == "erro_interno" and codigo_seguro(None) == "erro_interno"
    assert codigo_seguro("segredo:linha 3") == "segredo"
