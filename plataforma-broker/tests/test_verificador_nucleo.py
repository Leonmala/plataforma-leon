from __future__ import annotations

from pathlib import Path

import pytest

from plataforma_broker.verificador.clientes import Resultado
from tests.fakes_verificador import (
    CHIP,
    CHIP_LID,
    GRUPO,
    HASH_A,
    HASH_B,
    LEON_LID_JID,
    LEON_PN_JID,
    PID_A,
    PID_B,
    Cenario,
    previa,
)


@pytest.fixture
def c(tmp_path: Path) -> Cenario:
    return Cenario(tmp_path)


# --- laço: apresentar uma por vez -----------------------------------------------------------------
def test_ciclo_apresenta_marca_no_broker_e_guarda_estado(c: Cenario) -> None:
    a = c.apresentar()
    assert a.ids == ("MSG0001",) and a.notificada and a.invalidas == 0
    assert "ref:ab12cd34" in c.msgr.postados[0][0]
    assert c.broker.chamou("apresentada") == [(PID_A, HASH_A)]
    assert c.broker.pendentes[0].estado == "apresentada"


def test_uma_pendente_apresentada_por_vez(c: Cenario) -> None:
    c.broker.adicionar(PID_A, HASH_A)
    c.broker.adicionar(PID_B, HASH_B)
    assert c.v.ciclo() == "apresentada"
    assert c.v.ciclo() == "aguardando"
    assert len(c.msgr.postados) == 1
    assert len(c.broker.chamou("proxima")) == 1


def test_ciclo_sem_pendentes(c: Cenario) -> None:
    assert c.v.ciclo() == "nada"
    assert c.msgr.postados == []


def test_previa_grande_demais_cancela_sem_postar(c: Cenario) -> None:
    c.broker.adicionar(PID_A, HASH_A, previa("x" * 9500))
    assert c.v.ciclo() == "previa_grande_demais"
    assert c.broker.chamou("cancelar") == [(PID_A, "previa_grande_demais")]
    assert c.msgr.postados == [] and c.estado.apresentacao() is None
    assert c.v.ciclo() == "nada"


def test_mensageiro_fora_nao_apresenta_e_tenta_de_novo(c: Cenario) -> None:
    c.broker.adicionar()
    c.msgr.falhar = True
    assert c.v.ciclo() == "mensageiro_indisponivel"
    assert c.estado.apresentacao() is None and c.broker.chamou("apresentada") == []
    c.msgr.falhar = False
    assert c.v.ciclo() == "apresentada"


def test_broker_fora_ao_buscar(c: Cenario) -> None:
    c.broker.falhar = {"proxima"}
    assert c.v.ciclo() == "broker_indisponivel"


def test_id_ou_hash_fora_do_formato_e_ignorado(c: Cenario) -> None:
    c.broker.adicionar("../../x", HASH_A)
    assert c.v.ciclo() == "proxima_invalida"
    assert c.msgr.postados == []


def test_apresentada_que_falha_e_repetida_no_ciclo_seguinte(c: Cenario) -> None:
    c.broker.adicionar()
    c.broker.falhar = {"apresentada"}
    assert c.v.ciclo() == "apresentada"
    a = c.estado.apresentacao()
    assert a is not None and not a.notificada
    c.broker.falhar = set()
    assert c.v.ciclo() == "aguardando"
    a = c.estado.apresentacao()
    assert a is not None and a.notificada
    assert c.broker.pendentes[0].estado == "apresentada"


def test_apresentada_recusada_com_409_descarta(c: Cenario) -> None:
    c.broker.adicionar()
    # o broker muda a pendente entre o `proxima` e o `apresentada` (ex.: cancelada por outra via)
    c.broker.ao_buscar = lambda: setattr(c.broker.pendentes[0], "estado", "cancelada")
    assert c.v.ciclo() == "apresentada"
    assert c.estado.apresentacao() is None


# --- aprovação válida -----------------------------------------------------------------------------
@pytest.mark.parametrize("texto", ["ok", "sim", "aprovo", "OK", "  Ok \n", "Aprovo"])
def test_respostas_que_aprovam(c: Cenario, texto: str) -> None:
    c.apresentar()
    assert c.enviar(texto) == "executada"
    assert c.broker.chamou("aprovar") == [(PID_A, HASH_A)]
    aviso = c.msgr.avisos()[-1]
    assert aviso.startswith("executado: enviado msg\\_id=ABC") and aviso.endswith("ref:ab12cd34")
    assert c.estado.apresentacao() is None
    assert "resposta_valida" in c.aud.motivos()


def test_remetente_lid_vale(c: Cenario) -> None:
    c.apresentar()
    assert c.enviar("ok", participant=LEON_LID_JID) == "executada"


@pytest.mark.parametrize("participante", ["5500000000000:12@s.whatsapp.net", "100000000000001:3@lid"])
def test_sufixo_de_aparelho_e_ignorado_na_comparacao(c: Cenario, participante: str) -> None:
    c.apresentar()
    assert c.enviar("ok", participant=participante) == "executada"


@pytest.mark.parametrize(
    "participante",
    [
        "5599999999999@s.whatsapp.net",
        "5500000000000@lid",  # número do Leon no domínio errado
        "100000000000001@s.whatsapp.net",
        " 5500000000000@s.whatsapp.net",
        "5500000000000@s.whatsapp.net.evil",
        "x5500000000000@s.whatsapp.net",
        "",
        None,
        {"a": 1},
        ["5500000000000@s.whatsapp.net"],
    ],
)
def test_remetente_errado_nao_aprova(c: Cenario, participante: object) -> None:
    c.apresentar()
    assert c.enviar("ok", participant=participante) == "invalida:remetente_invalido"
    assert c.broker.chamou("aprovar") == []
    a = c.estado.apresentacao()
    assert a is not None and a.invalidas == 1


def test_from_me_nao_aprova_nem_conta(c: Cenario) -> None:
    c.apresentar()
    assert c.enviar("ok", fromMe=True) == "ignorado:from_me"
    ev = c.evento("ok")
    del ev["fromMe"]
    assert c.v.tratar_evento(ev) == "ignorado:from_me"
    assert c.broker.chamou("aprovar") == []
    a = c.estado.apresentacao()
    assert a is not None and a.invalidas == 0


def test_encaminhada_nao_aprova(c: Cenario) -> None:
    c.apresentar()
    assert c.enviar("ok", isForwarded=True) == "invalida:encaminhada"
    ev = c.evento("ok")
    del ev["isForwarded"]
    assert c.v.tratar_evento(ev) == "invalida:encaminhada"
    assert c.broker.chamou("aprovar") == []


def test_grupo_errado_e_ignorado(c: Cenario) -> None:
    c.apresentar()
    assert c.enviar("ok", remoteJid="120363000000000004@g.us") == "ignorado:grupo_errado"
    assert c.enviar("ok", remoteJid=None) == "ignorado:grupo_errado"
    assert c.enviar("ok", remoteJid=LEON_PN_JID) == "ignorado:grupo_errado"
    assert c.broker.chamou("aprovar") == []


def test_citacao_de_previa_antiga_nao_aprova(c: Cenario) -> None:
    c.apresentar()
    c.relogio.avancar(181)
    assert c.v.ciclo() == "expirada"
    assert c.enviar("mostrar") == "mostrar:apresentada"
    novo = c.estado.apresentacao()
    assert novo is not None and novo.ids != ("MSG0001",)
    assert c.enviar("ok", stanzaId_citada="MSG0001") == "ignorado:sem_citacao_da_previa_atual"
    assert c.broker.chamou("aprovar") == []
    assert c.enviar("ok", stanzaId_citada=novo.ids[0]) == "executada"


@pytest.mark.parametrize("citada", [None, "", "MSG9999", ["MSG0001"], {"a": 1}, 7])
def test_sem_citacao_da_previa_nao_aprova_nem_conta(c: Cenario, citada: object) -> None:
    c.apresentar()
    assert c.enviar("ok", stanzaId_citada=citada) == "ignorado:sem_citacao_da_previa_atual"
    a = c.estado.apresentacao()
    assert a is not None and a.invalidas == 0 and c.broker.chamou("aprovar") == []


def test_citar_qualquer_parte_da_previa_vale(c: Cenario) -> None:
    a = c.apresentar(p=previa("palavra " * 500))
    assert len(a.ids) == 2
    assert c.enviar("ok", stanzaId_citada=a.ids[1]) == "executada"


def test_tres_minutos_inclusive_e_depois_expira(c: Cenario) -> None:
    c.apresentar()
    c.relogio.avancar(180)
    assert c.enviar("ok") == "executada"


@pytest.mark.parametrize("passou", [180.5, 181, 3600])
def test_depois_de_tres_minutos_nao_aprova(c: Cenario, passou: float) -> None:
    c.apresentar()
    c.relogio.avancar(passou)
    assert c.enviar("ok") == "ignorado:expirada"
    assert c.broker.chamou("aprovar") == []
    a = c.estado.apresentacao()
    assert a is not None and a.status == "expirada"
    assert c.enviar("ok") == "ignorado:expirada"


def test_msg_id_repetido_nao_aprova_de_novo(c: Cenario) -> None:
    c.apresentar()
    ev = c.evento("ok")
    assert c.v.tratar_evento(ev) == "executada"
    c.broker.adicionar(PID_B, HASH_B)
    assert c.v.ciclo() == "apresentada"
    novo = c.estado.apresentacao()
    assert novo is not None
    repetido = dict(ev, stanzaId_citada=novo.ids[0])
    assert c.v.tratar_evento(repetido) == "ignorado:msg_id_repetido"
    assert c.broker.chamou("aprovar") == [(PID_A, HASH_A)]


def test_msg_id_repetido_nao_conta_invalida_duas_vezes(c: Cenario) -> None:
    c.apresentar()
    ev = c.evento("talvez")
    assert c.v.tratar_evento(ev) == "invalida:texto_invalido"
    assert c.v.tratar_evento(ev) == "ignorado:msg_id_repetido"
    a = c.estado.apresentacao()
    assert a is not None and a.invalidas == 1


@pytest.mark.parametrize("msg_id", [None, "", 5, "x" * 300])
def test_msg_id_ausente_ou_estranho_e_ignorado(c: Cenario, msg_id: object) -> None:
    c.apresentar()
    assert c.enviar("ok", msg_id=msg_id) == "ignorado:sem_msg_id"


# --- texto da resposta ----------------------------------------------------------------------------
@pytest.mark.parametrize("texto", ["o\u200bk", "\u200fok", "ok\u202e", "ＯＫ", "s\u2060im"])
def test_invisiveis_sao_removidos_antes_de_comparar(c: Cenario, texto: str) -> None:
    c.apresentar()
    assert c.enviar(texto) == "executada"


@pytest.mark.parametrize("texto", ["\u202eko", "okk", "talvez", "", "o k", "ok ok", "👍", None, 3, ["ok"]])
def test_texto_que_nao_e_resposta_nao_aprova(c: Cenario, texto: object) -> None:
    c.apresentar()
    assert c.enviar(texto) == "invalida:texto_invalido"
    assert c.broker.chamou("aprovar") == []


@pytest.mark.parametrize("texto", ["não", "nao", "Cancela", "NÃO", "na\u0303o", "n\u200bao"])
def test_respostas_que_cancelam(c: Cenario, texto: str) -> None:
    c.apresentar()
    assert c.enviar(texto) == "cancelada"
    assert c.broker.chamou("cancelar") == [(PID_A, "recusado_pelo_leon")]
    assert c.broker.chamou("aprovar") == []
    assert c.msgr.avisos()[-1] == "cancelado ref:ab12cd34"
    assert c.estado.apresentacao() is None


def test_tres_invalidas_cancelam(c: Cenario) -> None:
    c.apresentar()
    assert c.enviar("talvez") == "invalida:texto_invalido"
    assert c.enviar("quem sabe", isForwarded=True) == "invalida:encaminhada"
    assert c.enviar("ok", participant="5599999999999@s.whatsapp.net") == "cancelado:respostas_invalidas"
    assert c.broker.chamou("cancelar") == [(PID_A, "respostas_invalidas")]
    assert c.msgr.avisos()[-1].endswith("ref:ab12cd34")
    assert c.estado.apresentacao() is None


def test_duas_invalidas_e_depois_ok_aprova(c: Cenario) -> None:
    c.apresentar()
    c.enviar("talvez")
    c.enviar("hum")
    assert c.enviar("ok") == "executada"


def test_invalidas_voltam_a_zero_em_nova_apresentacao(c: Cenario) -> None:
    c.apresentar()
    c.enviar("a")
    c.enviar("b")
    c.relogio.avancar(200)
    c.v.ciclo()
    c.enviar("mostrar")
    novo = c.estado.apresentacao()
    assert novo is not None and novo.invalidas == 0


# --- resultado da aprovação -----------------------------------------------------------------------
def test_execucao_que_falha_e_avisada(c: Cenario) -> None:
    c.apresentar()
    c.broker.resultado = Resultado("falhou", "destino fora da política")
    assert c.enviar("ok") == "falhou"
    assert c.msgr.avisos()[-1] == "falhou: destino fora da política ref:ab12cd34"


def test_hash_diferente_no_broker_nao_executa(c: Cenario) -> None:
    c.apresentar()
    c.broker.pendentes[0].snapshot_hash = HASH_B
    assert c.enviar("ok") == "falhou:conflito"
    assert "recusou" in c.msgr.avisos()[-1]
    assert c.estado.apresentacao() is None


def test_broker_sem_resposta_na_aprovacao_nao_repete(c: Cenario) -> None:
    c.apresentar()
    c.broker.falhar = {"aprovar"}
    assert c.enviar("ok") == "falhou:broker"
    assert "confira" in c.msgr.avisos()[-1]
    assert len(c.broker.chamou("aprovar")) == 1
    assert c.estado.apresentacao() is None


def test_resposta_antes_do_broker_saber_da_apresentacao(c: Cenario) -> None:
    c.broker.adicionar()
    c.broker.falhar = {"apresentada"}
    c.v.ciclo()
    assert c.enviar("ok") == "ignorado:broker_indisponivel"
    assert c.broker.chamou("aprovar") == []
    c.broker.falhar = set()
    assert c.enviar("ok") == "executada"
    assert c.broker.chamou("apresentada")[-1] == (PID_A, HASH_A)


def test_aprovada_a_proxima_pendente_e_apresentada(c: Cenario) -> None:
    c.apresentar()
    c.broker.adicionar(PID_B, HASH_B)
    assert c.enviar("ok") == "executada"
    assert c.v.ciclo() == "apresentada"
    atual = c.estado.apresentacao()
    assert atual is not None and atual.pending_id == PID_B


# --- expirar e "mostrar" --------------------------------------------------------------------------
def test_expirada_nao_reapresenta_sozinha(c: Cenario) -> None:
    c.apresentar()
    c.relogio.avancar(181)
    assert c.v.ciclo() == "expirada"
    assert c.v.ciclo() == "expirada"
    assert len(c.msgr.postados) == 2  # a prévia e o aviso de expiração
    assert c.msgr.avisos()[-1].startswith("prévia expirada")


def test_mostrar_reapresenta_a_mesma_pendente_com_novos_ids(c: Cenario) -> None:
    antes = c.apresentar()
    c.relogio.avancar(181)
    c.v.ciclo()
    assert c.enviar("mostrar") == "mostrar:apresentada"
    depois = c.estado.apresentacao()
    assert depois is not None and depois.pending_id == PID_A and depois.ids != antes.ids
    assert depois.status == "ativa" and depois.apresentada_em == c.relogio.t
    assert len(c.broker.chamou("apresentada")) == 1  # o broker já sabia
    assert c.enviar("OK") == "executada"


def test_mostrar_com_previa_valida_nao_faz_nada(c: Cenario) -> None:
    c.apresentar()
    assert c.enviar("mostrar") == "ignorado:previa_ainda_valida"
    assert len(c.msgr.postados) == 1


@pytest.mark.parametrize(
    "sobre",
    [
        {"participant": "5599999999999@s.whatsapp.net"},
        {"isForwarded": True},
        {"fromMe": True},
        {"remoteJid": "120363000000000004@g.us"},
    ],
)
def test_mostrar_tem_as_mesmas_regras_de_remetente(c: Cenario, sobre: dict[str, object]) -> None:
    c.apresentar()
    c.relogio.avancar(181)
    c.v.ciclo()
    assert not c.enviar("mostrar", **sobre).startswith("mostrar")
    a = c.estado.apresentacao()
    assert a is not None and a.status == "expirada"


def test_mostrar_sem_apresentacao_apresenta(c: Cenario) -> None:
    c.broker.adicionar()
    c.msgr.falhar = True
    c.v.ciclo()
    c.msgr.falhar = False
    assert c.enviar("mostrar") == "mostrar:apresentada"


def test_mostrar_sem_nada_pendente_avisa(c: Cenario) -> None:
    assert c.enviar("mostrar") == "mostrar:nada"
    assert c.msgr.avisos() == ["nada pendente para aprovar"]


# --- integridade: edição, apagada, participantes, heartbeat ---------------------------------------
@pytest.mark.parametrize(("tipo", "motivo"), [("edicao", "previa_editada"), ("apagada", "previa_apagada")])
def test_edicao_ou_apagada_da_previa_cancela(c: Cenario, tipo: str, motivo: str) -> None:
    a = c.apresentar()
    ev = {"tipo": tipo, "remoteJid": GRUPO, "msg_id": a.ids[0], "participant": CHIP, "fromMe": True}
    assert c.v.tratar_evento(ev) == f"cancelada:{motivo}"
    assert c.broker.chamou("cancelar") == [(PID_A, motivo)]
    assert c.estado.apresentacao() is None
    assert c.enviar("ok", stanzaId_citada=a.ids[0]) == "ignorado:sem_citacao_da_previa_atual"


def test_apagada_identificada_pela_citacao(c: Cenario) -> None:
    a = c.apresentar()
    ev = {"tipo": "apagada", "remoteJid": GRUPO, "msg_id": "OUTRO", "stanzaId_citada": a.ids[0]}
    assert c.v.tratar_evento(ev) == "cancelada:previa_apagada"


def test_edicao_de_outra_mensagem_ou_outro_grupo_nao_cancela(c: Cenario) -> None:
    a = c.apresentar()
    assert (
        c.v.tratar_evento({"tipo": "edicao", "remoteJid": GRUPO, "msg_id": "X"}) == "ignorado:outra_mensagem"
    )
    outro = {"tipo": "edicao", "remoteJid": "120363000000000004@g.us", "msg_id": a.ids[0]}
    assert c.v.tratar_evento(outro) == "ignorado:grupo_errado"
    assert c.broker.chamou("cancelar") == []


def test_edicao_de_previa_expirada_tambem_cancela(c: Cenario) -> None:
    a = c.apresentar()
    c.relogio.avancar(181)
    c.v.ciclo()
    ev = {"tipo": "edicao", "remoteJid": GRUPO, "msg_id": a.ids[0]}
    assert c.v.tratar_evento(ev) == "cancelada:previa_editada"


def _participantes(*jids: object) -> dict[str, object]:
    return {"tipo": "participantes", "remoteJid": GRUPO, "participantes": list(jids)}


def test_grupo_so_com_leon_e_chip_segue(c: Cenario) -> None:
    c.apresentar()
    assert c.v.tratar_evento(_participantes(LEON_PN_JID, CHIP)) == "participantes_ok"
    assert c.estado.pausa() is None


def test_participante_estranho_cancela_tudo_e_pausa(c: Cenario) -> None:
    c.apresentar()
    c.broker.adicionar(PID_B, HASH_B)
    ev = _participantes(LEON_PN_JID, CHIP, "5599999999999@s.whatsapp.net")
    assert c.v.tratar_evento(ev) == "pausado:participantes"
    assert c.estado.pausa() == "participantes"
    assert {p.estado for p in c.broker.pendentes} == {"cancelada"}
    assert c.estado.apresentacao() is None
    assert c.v.ciclo() == "pausado"
    assert c.enviar("ok") == "ignorado:pausado"


def test_pausa_por_participante_sobrevive_ao_heartbeat_e_so_sai_com_retomar(c: Cenario) -> None:
    c.v.tratar_evento(_participantes(LEON_PN_JID, CHIP, "5599999999999@s.whatsapp.net"))
    c.v.heartbeat()
    assert c.estado.pausa() == "participantes"
    c.broker.adicionar()
    assert c.v.ciclo() == "pausado"
    assert c.estado.retomar() == "participantes"
    assert c.v.ciclo() == "apresentada"


def test_com_chip_configurado_so_ele_e_tolerado(tmp_path: Path) -> None:
    c = Cenario(tmp_path, chip_jids=frozenset({CHIP}))
    assert c.v.tratar_evento(_participantes(LEON_PN_JID, LEON_LID_JID, CHIP)) == "participantes_ok"
    assert c.v.tratar_evento(_participantes(LEON_PN_JID, "5588888888888@s.whatsapp.net")) == (
        "pausado:participantes"
    )


def test_lista_real_do_mensageiro_com_numero_e_lid_do_leon_e_do_chip_passa(c: Cenario) -> None:
    # o mensageiro manda TODOS os identificadores (número e LID) de cada membro, sem sufixo de aparelho
    lista = [CHIP, CHIP_LID, LEON_LID_JID, LEON_PN_JID]
    assert c.v.tratar_evento(_participantes(*lista)) == "participantes_ok"
    assert c.estado.pausa() is None


def test_chip_configurado_so_com_o_numero_deixa_o_lid_do_chip_como_estranho(tmp_path: Path) -> None:
    c = Cenario(tmp_path, chip_jids=frozenset({CHIP}))
    ev = _participantes(LEON_PN_JID, LEON_LID_JID, CHIP, CHIP_LID)
    assert c.v.tratar_evento(ev) == "pausado:participantes"  # CHIP_JIDS precisa listar número E LID do chip


def test_sem_chip_configurado_qualquer_extra_pausa(tmp_path: Path) -> None:
    c = Cenario(tmp_path, chip_jids=frozenset())
    assert c.v.tratar_evento(_participantes(LEON_PN_JID, LEON_LID_JID)) == "participantes_ok"
    assert c.v.tratar_evento(_participantes(LEON_PN_JID, CHIP)) == "pausado:participantes"


def test_participantes_parcial_e_violacao_cancela_e_pausa(c: Cenario) -> None:
    c.apresentar()
    ev = {
        **_participantes(LEON_PN_JID, LEON_LID_JID, CHIP),
        "parcial": True,
    }  # lista incompleta: não prova nada
    assert c.v.tratar_evento(ev) == "pausado:participantes"
    assert c.estado.pausa() == "participantes"
    assert c.broker.chamou("cancelar") == [(PID_A, "participantes_inesperados")]
    assert c.estado.apresentacao() is None


@pytest.mark.parametrize("parcial", [1, "true", "false", [], {}])
def test_parcial_com_valor_estranho_tambem_pausa(c: Cenario, parcial: object) -> None:
    ev = {**_participantes(LEON_PN_JID, CHIP), "parcial": parcial}
    assert c.v.tratar_evento(ev) == "pausado:participantes"


def test_parcial_false_explicito_e_aceito(c: Cenario) -> None:
    ev = {**_participantes(LEON_PN_JID, CHIP), "parcial": False}
    assert c.v.tratar_evento(ev) == "participantes_ok"


@pytest.mark.parametrize("tipo", ["edicao", "apagada"])
def test_edicao_e_apagada_no_formato_do_mensageiro_sem_texto(c: Cenario, tipo: str) -> None:
    a = c.apresentar()
    ev = {
        "tipo": tipo,
        "remoteJid": GRUPO,
        "participant": CHIP,
        "participant_alt": None,
        "fromMe": True,
        "isForwarded": False,
        "stanzaId_citada": None,
        "msg_id": a.ids[0],
        "texto": None,
        "ts": 1_800_000_000,
    }
    assert c.v.tratar_evento(ev).startswith("cancelada:")
    sem_campo = {k: v for k, v in ev.items() if k != "texto"}
    a2 = c.apresentar(PID_B, HASH_B)
    sem_campo["msg_id"] = a2.ids[0]
    assert c.v.tratar_evento(sem_campo).startswith("cancelada:")


def test_participante_com_sufixo_de_aparelho_conta_como_o_mesmo(c: Cenario) -> None:
    ev = _participantes("5500000000000:7@s.whatsapp.net", "100000000000001:2@lid", CHIP)
    assert c.v.tratar_evento(ev) == "participantes_ok"


@pytest.mark.parametrize(
    "lista", [None, "5500000000000@s.whatsapp.net", [LEON_PN_JID, 5], [LEON_PN_JID, "lixo"]]
)
def test_lista_de_participantes_ilegivel_pausa(c: Cenario, lista: object) -> None:
    ev = {"tipo": "participantes", "remoteJid": GRUPO, "participantes": lista}
    assert c.v.tratar_evento(ev) == "pausado:participantes"


def test_participantes_de_outro_grupo_nao_pausa(c: Cenario) -> None:
    ev = {"tipo": "participantes", "remoteJid": "120363000000000004@g.us", "participantes": []}
    assert c.v.tratar_evento(ev) == "ignorado:grupo_errado"
    assert c.estado.pausa() is None


def test_sem_heartbeat_por_cinco_minutos_pausa(c: Cenario) -> None:
    c.relogio.avancar(299)
    c.broker.adicionar()
    assert c.v.ciclo() == "apresentada"
    c.relogio.avancar(2)
    assert c.v.ciclo() == "pausado"
    assert c.estado.pausa() == "heartbeat"


def test_heartbeat_adia_a_pausa_e_levanta_a_de_heartbeat(c: Cenario) -> None:
    c.relogio.avancar(250)
    c.v.heartbeat()
    c.relogio.avancar(250)
    assert c.v.ciclo() == "nada"
    c.relogio.avancar(400)
    assert c.v.ciclo() == "pausado"
    c.v.heartbeat()
    assert c.estado.pausa() is None
    assert c.v.ciclo() == "nada"


def test_tipo_desconhecido_ou_malformado_nao_quebra(c: Cenario) -> None:
    assert c.v.tratar_evento({"tipo": "presenca", "remoteJid": GRUPO}) == "ignorado:tipo_desconhecido"
    assert c.v.tratar_evento({"tipo": ["x"], "remoteJid": GRUPO}) == "ignorado:tipo_desconhecido"
    assert c.v.tratar_evento({}) == "ignorado:grupo_errado"
