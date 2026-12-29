"""Fila de pendentes (pendentes.db): estados, transições atômicas, limites, expiração e trava."""

from __future__ import annotations

import hashlib
import itertools
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path

import pytest

from plataforma_broker.escrita import montar_snapshot
from plataforma_broker.pendentes import (
    ESTADOS,
    TRANSICOES,
    LimiteHora,
    LimitePendentes,
    NaoEncontrada,
    Pendente,
    Pendentes,
    TransicaoProibida,
    TravaAtiva,
    hash_do_snapshot,
)
from tests.fakes import GRUPO, PRIV_MEMBRO
from tests.fakes_envio import RelogioFake

DIA = 86400


def _criar(
    p: Pendentes, agente: str = "a", destino: str = GRUPO, texto: str = "oi", risco: tuple[str, ...] = ()
) -> Pendente:
    snap, h = montar_snapshot(agente, "wa_enviar", [destino], {"texto": texto}, "2026-12-28T00:00:00+00:00")
    return p.criar(agente=agente, acao="wa_enviar", snapshot=snap, snapshot_hash=h, risco=risco)


@pytest.fixture
def relogio() -> RelogioFake:
    return RelogioFake()


@pytest.fixture
def p(tmp_path: Path, relogio: RelogioFake) -> Pendentes:
    return Pendentes(tmp_path / "pendentes.db", relogio=relogio)


def _levar_a(p: Pendentes, pend: Pendente, estado: str) -> Pendente:
    caminho = {
        "criada": [],
        "apresentada": ["apresentada"],
        "aprovada": ["apresentada", "aprovada"],
        "executando": ["apresentada", "aprovada", "executando"],
        "executada": ["apresentada", "aprovada", "executando", "executada"],
        "falhou": ["apresentada", "aprovada", "executando", "falhou"],
        "cancelada": ["cancelada"],
        "expirada": ["expirada"],
    }[estado]
    atual = pend
    for destino in caminho:
        atual = p.transitar(atual.id, atual.estado, destino)
    return atual


def test_hash_do_snapshot_e_sha256_do_json_canonico() -> None:
    snap, h = montar_snapshot("a", "wa_enviar", [GRUPO], {"texto": "olá"}, "2026-12-28T00:00:00+00:00")
    assert h == hash_do_snapshot(snap) == hashlib.sha256(snap.encode("utf-8")).hexdigest()


def test_criar_devolve_pendente_criada_com_uuid4(p: Pendentes) -> None:
    pend = _criar(p)
    assert pend.estado == "criada" and pend.agente == "a" and pend.acao == "wa_enviar"
    assert uuid.UUID(pend.id).version == 4 and str(uuid.UUID(pend.id)) == pend.id
    assert hash_do_snapshot(pend.snapshot) == pend.snapshot_hash
    assert p.obter(pend.id) == pend
    assert p.obter(str(uuid.uuid4())) is None


def test_arquivo_do_banco_e_0600(tmp_path: Path, relogio: RelogioFake) -> None:
    Pendentes(tmp_path / "pendentes.db", relogio=relogio)
    assert (tmp_path / "pendentes.db").stat().st_mode & 0o777 == 0o600


def test_estado_persiste_entre_instancias(tmp_path: Path, relogio: RelogioFake) -> None:
    a = Pendentes(tmp_path / "pendentes.db", relogio=relogio)
    pend = _criar(a, risco=("externo_novo", "link"))
    b = Pendentes(tmp_path / "pendentes.db", relogio=relogio)
    lido = b.obter(pend.id)
    assert lido is not None and lido.risco == ("externo_novo", "link") and lido.estado == "criada"


def test_limite_de_3_pendentes_abertas_por_agente(p: Pendentes) -> None:
    abertas = [_criar(p, texto=f"m{i}") for i in range(3)]
    with pytest.raises(LimitePendentes):
        _criar(p, texto="m4")
    _criar(p, agente="b")  # o limite é por agente
    p.transitar(abertas[0].id, "criada", "cancelada")
    _criar(p, texto="m5")  # liberou uma vaga
    with pytest.raises(LimitePendentes):
        _criar(p, texto="m6")


@pytest.mark.parametrize("estado", ["executada", "falhou", "cancelada", "expirada"])
def test_pendente_terminal_nao_ocupa_vaga(p: Pendentes, estado: str) -> None:
    for i in range(3):
        _levar_a(p, _criar(p, texto=f"m{i}"), estado)
    _criar(p, texto="nova")


@pytest.mark.parametrize("estado", ["criada", "apresentada", "aprovada", "executando"])
def test_pendente_aberta_ocupa_vaga(p: Pendentes, estado: str) -> None:
    for i in range(3):
        _levar_a(p, _criar(p, texto=f"m{i}"), estado)
    with pytest.raises(LimitePendentes):
        _criar(p, texto="nova")


def test_limite_por_hora(tmp_path: Path, relogio: RelogioFake) -> None:
    p = Pendentes(tmp_path / "pendentes.db", relogio=relogio, limite_pendentes=50, limite_hora=20)
    for i in range(20):
        _levar_a(p, _criar(p, texto=f"m{i}"), "executada")
    with pytest.raises(LimiteHora):
        _criar(p, texto="21")
    _criar(p, agente="b")  # por agente
    relogio.agora += 3601
    _criar(p, texto="depois de uma hora")


def test_cancelada_e_expirada_nao_contam_no_limite_por_hora(tmp_path: Path, relogio: RelogioFake) -> None:
    p = Pendentes(tmp_path / "pendentes.db", relogio=relogio, limite_pendentes=50, limite_hora=3)
    for i in range(10):
        _levar_a(p, _criar(p, texto=f"m{i}"), "cancelada")
    _criar(p, texto="ok")


def test_limites_padrao_do_contrato(p: Pendentes) -> None:
    assert (p.limite_pendentes, p.limite_hora) == (3, 20)


# --- transições ------------------------------------------------------------------------------------------
def test_caminho_feliz_registra_resumo(p: Pendentes, relogio: RelogioFake) -> None:
    pend = _criar(p)
    a = p.transitar(pend.id, "criada", "apresentada")
    assert a.estado == "apresentada" and a.apresentada_em == relogio.agora
    assert p.transitar(pend.id, "apresentada", "aprovada").estado == "aprovada"
    assert p.transitar(pend.id, "aprovada", "executando").estado == "executando"
    fim = p.transitar(pend.id, "executando", "executada", resumo="msg_id=XYZ")
    assert fim.estado == "executada" and fim.resumo == "msg_id=XYZ"


def test_cancelar_guarda_motivo(p: Pendentes) -> None:
    pend = _criar(p)
    assert p.transitar(pend.id, "criada", "cancelada", motivo="previa_grande_demais").motivo == (
        "previa_grande_demais"
    )


_PERMITIDAS = {(de, para) for de, destinos in TRANSICOES.items() for para in destinos}
_PROIBIDAS = [par for par in itertools.product(ESTADOS, ESTADOS) if par not in _PERMITIDAS]


def test_tabela_de_transicoes_segue_o_contrato() -> None:
    assert set(ESTADOS) == {
        "criada",
        "apresentada",
        "aprovada",
        "executando",
        "executada",
        "falhou",
        "cancelada",
        "expirada",
    }
    assert {("criada", "apresentada"), ("apresentada", "aprovada"), ("aprovada", "executando")} <= _PERMITIDAS
    assert {("executando", "executada"), ("executando", "falhou")} <= _PERMITIDAS
    assert {("criada", "cancelada"), ("criada", "expirada")} <= _PERMITIDAS
    assert {("apresentada", "cancelada"), ("apresentada", "expirada")} <= _PERMITIDAS
    # nunca se pula a apresentação e nada sai de um estado final
    assert ("criada", "aprovada") not in _PERMITIDAS and ("criada", "executando") not in _PERMITIDAS
    for final in ("executada", "falhou", "cancelada", "expirada"):
        assert not TRANSICOES.get(final)


@pytest.mark.parametrize(("de", "para"), _PROIBIDAS)
def test_transicao_proibida_levanta_e_nao_muda_nada(p: Pendentes, de: str, para: str) -> None:
    pend = _levar_a(p, _criar(p), de)
    with pytest.raises(TransicaoProibida):
        p.transitar(pend.id, de, para)
    assert p.obter(pend.id) == pend


def test_transicao_com_estado_atual_diferente_do_esperado(p: Pendentes) -> None:
    pend = _criar(p)
    p.transitar(pend.id, "criada", "apresentada")
    with pytest.raises(TransicaoProibida):  # alguém já moveu: UPDATE ... WHERE estado=? não casa
        p.transitar(pend.id, "criada", "cancelada")
    assert p.obter(pend.id) is not None


def test_transicao_de_id_inexistente(p: Pendentes) -> None:
    with pytest.raises(NaoEncontrada):
        p.transitar(str(uuid.uuid4()), "criada", "apresentada")


def test_duas_aprovacoes_so_uma_vence(p: Pendentes) -> None:
    pend = _levar_a(p, _criar(p), "apresentada")
    p.transitar(pend.id, "apresentada", "aprovada")
    with pytest.raises(TransicaoProibida):
        p.transitar(pend.id, "apresentada", "aprovada")


def test_transicao_usa_update_condicional_atomico(tmp_path: Path, relogio: RelogioFake) -> None:
    """Se outro processo mudar o estado entre a leitura e o UPDATE, o UPDATE não casa e nada é sobrescrito."""
    p = Pendentes(tmp_path / "pendentes.db", relogio=relogio)
    pend = _criar(p)
    with closing(sqlite3.connect(tmp_path / "pendentes.db")) as con, con:
        con.execute("UPDATE pendentes SET estado = 'cancelada' WHERE id = ?", (pend.id,))
    with pytest.raises(TransicaoProibida):
        p.transitar(pend.id, "criada", "apresentada")
    final = p.obter(pend.id)
    assert final is not None and final.estado == "cancelada"


def test_reapresentar_atualiza_o_horario(p: Pendentes, relogio: RelogioFake) -> None:
    pend = _levar_a(p, _criar(p), "apresentada")
    relogio.agora += 200
    de_novo = p.transitar(pend.id, "apresentada", "apresentada")
    assert de_novo.apresentada_em == relogio.agora


# --- fila, expiração, trava -------------------------------------------------------------------------------
def test_proxima_devolve_a_mais_antiga_criada(p: Pendentes, relogio: RelogioFake) -> None:
    assert p.proxima() is None
    primeira = _criar(p, texto="1")
    relogio.agora += 1
    segunda = _criar(p, texto="2")
    achada = p.proxima()
    assert achada is not None and achada.id == primeira.id
    p.transitar(primeira.id, "criada", "apresentada")
    achada = p.proxima()
    assert achada is not None and achada.id == segunda.id  # apresentadas não voltam por padrão
    reapresentar = p.proxima(incluir_apresentadas=True)
    assert reapresentar is not None and reapresentar.id == primeira.id


def test_proxima_reapresentar_prefere_a_apresentada_atual_sobre_a_criada_mais_antiga(
    p: Pendentes, relogio: RelogioFake
) -> None:
    antiga = _criar(p, texto="1")
    relogio.agora += 1
    atual = _levar_a(p, _criar(p, texto="2"), "apresentada")
    achada = p.proxima(incluir_apresentadas=True)
    assert achada is not None and achada.id == atual.id  # a apresentada atual vem primeiro
    sem_reapresentar = p.proxima()
    assert sem_reapresentar is not None and sem_reapresentar.id == antiga.id
    p.transitar(atual.id, "apresentada", "cancelada")
    achada = p.proxima(incluir_apresentadas=True)
    assert achada is not None and achada.id == antiga.id  # sem apresentada: a criada mais antiga


def test_nao_apresentada_em_24h_expira(p: Pendentes, relogio: RelogioFake) -> None:
    pend = _criar(p)
    relogio.agora += DIA - 1
    assert p.expirar() == 0 and p.obter(pend.id) is not None
    relogio.agora += 2
    assert p.expirar() == 1
    final = p.obter(pend.id)
    assert final is not None and final.estado == "expirada"
    assert p.proxima() is None


def test_apresentada_sem_resposta_tambem_expira_em_24h(p: Pendentes, relogio: RelogioFake) -> None:
    pend = _levar_a(p, _criar(p), "apresentada")
    relogio.agora += DIA + 1
    assert p.expirar() == 1
    final = p.obter(pend.id)
    assert final is not None and final.estado == "expirada"


def test_expirar_nao_mexe_em_aprovada_ou_executando(p: Pendentes, relogio: RelogioFake) -> None:
    a = _levar_a(p, _criar(p, texto="a"), "aprovada")
    b = _levar_a(p, _criar(p, texto="b"), "executando")
    relogio.agora += 10 * DIA
    assert p.expirar() == 0
    assert p.obter(a.id) == a and p.obter(b.id) == b


def test_expirada_libera_vaga_no_limite(p: Pendentes, relogio: RelogioFake) -> None:
    for i in range(3):
        _criar(p, texto=f"m{i}")
    relogio.agora += DIA + 1
    _criar(p, texto="nova")  # criar já varre as vencidas


def test_trava_bloqueia_novas_e_persiste(tmp_path: Path, relogio: RelogioFake) -> None:
    a = Pendentes(tmp_path / "pendentes.db", relogio=relogio)
    assert a.trava_ativa() is False
    a.definir_trava(True)
    b = Pendentes(tmp_path / "pendentes.db", relogio=relogio)  # outro processo (o CLI)
    assert b.trava_ativa() is True
    with pytest.raises(TravaAtiva):
        _criar(a)
    assert a.proxima() is None
    b.definir_trava(False)
    assert a.trava_ativa() is False
    _criar(a)


def test_destinos_usados_so_apos_executada(p: Pendentes) -> None:
    assert p.destinos_novos("a", [GRUPO, PRIV_MEMBRO]) == [GRUPO, PRIV_MEMBRO]
    pend = _levar_a(p, _criar(p), "executando")
    assert p.destinos_novos("a", [GRUPO]) == [GRUPO]
    p.transitar(pend.id, "executando", "executada")
    assert p.destinos_novos("a", [GRUPO, PRIV_MEMBRO]) == [PRIV_MEMBRO]
    assert p.destinos_novos("b", [GRUPO]) == [GRUPO]  # por agente


def test_destino_de_pendente_que_falhou_continua_novo(p: Pendentes) -> None:
    _levar_a(p, _criar(p), "falhou")
    assert p.destinos_novos("a", [GRUPO]) == [GRUPO]


def test_recuperar_interrompidas_marca_falhou_sem_reexecutar(p: Pendentes) -> None:
    a = _levar_a(p, _criar(p, texto="a"), "aprovada")
    b = _levar_a(p, _criar(p, texto="b"), "executando")
    c = _levar_a(p, _criar(p, texto="c"), "apresentada")
    assert p.recuperar_interrompidas() == 2
    for pend in (a, b):
        lido = p.obter(pend.id)
        assert lido is not None and lido.estado == "falhou" and lido.resumo == "interrompida"
    assert p.obter(c.id) == c


def test_listar_do_agente(p: Pendentes, relogio: RelogioFake) -> None:
    a1 = _criar(p, texto="1")
    relogio.agora += 1
    a2 = _criar(p, texto="2")
    _criar(p, agente="b")
    ids = [x.id for x in p.listar_do_agente("a")]
    assert ids == [a2.id, a1.id]  # mais recentes primeiro
    assert len(p.listar_do_agente("a", limite=1)) == 1
