"""Canário: texto de mensagem/prévia nunca aparece em log, auditoria, estado nem saída do processo."""

from __future__ import annotations

import asyncio
import json
import secrets
from pathlib import Path

import pytest

from plataforma_broker.auditoria import Auditoria
from plataforma_broker.verificador.clientes import Resultado
from plataforma_broker.verificador.servidor import criar_app
from tests.asgi import chamar
from tests.fakes_verificador import (
    CHIP,
    GRUPO,
    HASH_B,
    LEON_PN_JID,
    PID_B,
    Cenario,
    previa,
)


def _varrer(raiz: Path, canario: str) -> list[str]:
    achados = []
    for arq in raiz.rglob("*"):
        if arq.is_file() and canario.encode() in arq.read_bytes():
            achados.append(arq.name)
    return achados


def test_canario_fora_de_logs_auditoria_estado_e_saida(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    canario = f"CANARIO-{secrets.token_hex(8)}"
    caplog.set_level("DEBUG")
    c = Cenario(tmp_path, auditoria=Auditoria(tmp_path / "auditoria"))  # auditoria real (encadeada)
    c.broker.resultado = Resultado("executada", f"enviado {canario}")

    # 1. prévia com o canário no texto (e no destino, que vem do agente) chega ao grupo
    a = c.apresentar(p=previa(f"oi {canario}", destinos=[f"x-{canario}@g.us"]))
    assert canario in c.msgr.postados[0][0]  # prova que o fluxo andou: o canário foi ao grupo, só não ao log

    # 2. respostas inválidas, encaminhada, remetente errado, expirada, edição de outra mensagem
    c.enviar(f"ok {canario}")
    c.enviar(canario, participant=f"{canario}@s.whatsapp.net")  # 2 inválidas: ainda não cancela
    c.enviar(canario, remoteJid=f"{canario}@g.us")
    c.enviar(canario, tipo=canario)
    c.enviar(canario, fromMe=True)
    c.v.tratar_evento({"tipo": "edicao", "remoteJid": GRUPO, "msg_id": canario, "texto": canario})
    c.v.tratar_evento({"tipo": canario, "remoteJid": GRUPO, "texto": canario})
    c.v.tratar_evento({"tipo": "participantes", "remoteJid": GRUPO, "participantes": [LEON_PN_JID, CHIP]})

    # 3. aprovação, resultado, cancelamento, mostrar, edição, participante estranho
    assert c.enviar("ok", stanzaId_citada=a.ids[0]) == "executada"
    c.broker.adicionar(PID_B, HASH_B, previa(f"segunda {canario}"))
    assert c.v.ciclo() == "apresentada"
    c.relogio.avancar(200)
    c.v.ciclo()
    c.enviar("mostrar", texto_extra=canario)
    atual = c.estado.apresentacao()
    assert atual is not None
    c.v.tratar_evento({"tipo": "apagada", "remoteJid": GRUPO, "msg_id": atual.ids[0], "texto": canario})
    c.broker.adicionar("33333333-3333-4333-8333-333333333333", "d" * 64, previa(canario))
    c.v.ciclo()
    c.v.tratar_evento(
        {
            "tipo": "participantes",
            "remoteJid": GRUPO,
            "participantes": [LEON_PN_JID, CHIP, f"{canario}@s.whatsapp.net"],
            "texto": canario,
        }
    )

    # 4. falhas de infraestrutura
    c.broker.falhar = {"proxima", "aprovar", "cancelar", "apresentada"}
    c.msgr.falhar = True
    c.v.ciclo()
    c.estado.retomar()
    c.v.ciclo()

    saida = capsys.readouterr()
    assert canario not in caplog.text
    assert canario not in saida.out and canario not in saida.err
    assert _varrer(tmp_path, canario) == []
    assert (tmp_path / "auditoria" / "audit").is_dir()  # a auditoria real foi mesmo escrita
    assert caplog.text  # e houve log (o teste não passa por estar vazio)


def test_canario_pelo_http_fora_dos_logs(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    canario = f"CANARIO-{secrets.token_hex(8)}"
    caplog.set_level("DEBUG")
    c = Cenario(tmp_path)
    c.apresentar()
    app = criar_app(c.v, "e" * 24, com_laco=False)
    cab = {"Authorization": "Bearer " + "e" * 24}
    for ev in (
        c.evento(canario),
        c.evento(f"ok {canario}"),
        {"tipo": "mensagem", "remoteJid": GRUPO, "texto": canario},
        {"tipo": "mensagem", "texto": [canario]},
    ):
        corpo = json.dumps(ev).encode()
        status, _, resp = asyncio.run(chamar(app, "POST", "/eventos", headers=cab, corpo=corpo))
        assert status == 200 and canario.encode() not in resp
    ruim = f"{canario} nao json".encode()
    asyncio.run(chamar(app, "POST", "/eventos", headers=cab, corpo=ruim))
    sem_token = {"Authorization": f"Bearer {canario}"}
    asyncio.run(chamar(app, "POST", "/eventos", headers=sem_token, corpo=b"{}"))
    assert canario not in caplog.text
    assert _varrer(tmp_path, canario) == []
