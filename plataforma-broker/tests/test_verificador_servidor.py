from __future__ import annotations

import asyncio
import hmac
import json
from pathlib import Path
from typing import Any

import pytest

from plataforma_broker.verificador.servidor import criar_app, laco
from tests.asgi import chamar
from tests.fakes_verificador import Cenario

TOKEN = "e" * 24


def _auth(token: str = TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


class NucleoFalso:
    def __init__(self, falha_no_primeiro: bool = False) -> None:
        self.eventos: list[dict[str, Any]] = []
        self.heartbeats = 0
        self.ciclos = 0
        self.falha_no_primeiro = falha_no_primeiro

    def tratar_evento(self, evento: dict[str, Any]) -> str:
        if evento.get("explodir"):
            raise RuntimeError("CANARIO-no-erro")
        self.eventos.append(evento)
        return "ignorado:teste"

    def heartbeat(self) -> None:
        self.heartbeats += 1

    def ciclo(self) -> str:
        self.ciclos += 1
        if self.falha_no_primeiro and self.ciclos == 1:
            raise RuntimeError("quebrou")
        return "nada"


@pytest.fixture
def nucleo() -> NucleoFalso:
    return NucleoFalso()


@pytest.fixture
def app(nucleo: NucleoFalso) -> Any:
    return criar_app(nucleo, TOKEN, com_laco=False)


def _post(app: Any, caminho: str, corpo: bytes, headers: dict[str, str] | None = None) -> Any:
    cab = _auth() if headers is None else headers
    return asyncio.run(chamar(app, "POST", caminho, headers=cab, corpo=corpo))


@pytest.mark.parametrize("caminho", ["/eventos", "/heartbeat", "/qualquer"])
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer errado"},
        {"Authorization": f"Bearer {'e' * 23}"},
        {"Authorization": f"Bearer {TOKEN}x"},
        {"Authorization": f"Basic {TOKEN}"},
        {"Authorization": TOKEN},
        {"Authorization": "Bearer "},
    ],
)
def test_sem_token_valido_401_e_nada_executa(
    app: Any, nucleo: NucleoFalso, caminho: str, headers: dict[str, str]
) -> None:
    status, h, _ = _post(app, caminho, b'{"tipo": "mensagem"}', headers)
    assert status == 401 and h["www-authenticate"].startswith("Bearer")
    assert nucleo.eventos == [] and nucleo.heartbeats == 0


def test_token_e_comparado_em_tempo_constante(app: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    chamadas: list[tuple[bytes, bytes]] = []
    original = hmac.compare_digest

    def espiao(a: bytes, b: bytes) -> bool:
        chamadas.append((a, b))
        return bool(original(a, b))

    monkeypatch.setattr(hmac, "compare_digest", espiao)
    assert _post(app, "/eventos", b"{}", _auth("outro" * 6))[0] == 401
    assert _post(app, "/eventos", b"{}")[0] == 200
    assert len(chamadas) == 2


def test_evento_valido_chega_ao_nucleo(app: Any, nucleo: NucleoFalso) -> None:
    corpo = json.dumps({"tipo": "mensagem", "texto": "olá"}).encode()
    status, _, resp = _post(app, "/eventos", corpo)
    assert status == 200 and json.loads(resp) == {"resultado": "ignorado:teste"}
    assert nucleo.eventos == [{"tipo": "mensagem", "texto": "olá"}]


def test_heartbeat(app: Any, nucleo: NucleoFalso) -> None:
    status, _, resp = _post(app, "/heartbeat", b"")
    assert status == 200 and json.loads(resp) == {"ok": True} and nucleo.heartbeats == 1


@pytest.mark.parametrize("corpo", [b"nao json", b"[1, 2]", b'"texto"', b"\xff\xfe", b"[" * 100000])
def test_corpo_invalido_400(app: Any, nucleo: NucleoFalso, corpo: bytes) -> None:
    status, _, _ = _post(app, "/eventos", corpo)
    assert status == 400 and nucleo.eventos == []


def test_corpo_grande_demais_413(app: Any, nucleo: NucleoFalso) -> None:
    grande = json.dumps({"texto": "x" * (300 * 1024)}).encode()
    assert _post(app, "/eventos", grande)[0] == 413
    pedacos = [grande[:200000], grande[200000:]]
    status, _, _ = asyncio.run(
        chamar(app, "POST", "/eventos", headers=_auth(), corpo=pedacos, content_length=False)
    )
    assert status == 413 and nucleo.eventos == []


def test_metodo_e_rota_erradas(app: Any) -> None:
    assert asyncio.run(chamar(app, "GET", "/eventos", headers=_auth()))[0] == 405
    assert _post(app, "/nao-existe", b"{}")[0] == 404


def test_erro_interno_nao_vaza_detalhes(
    app: Any, nucleo: NucleoFalso, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    status, _, resp = _post(app, "/eventos", b'{"explodir": true}')
    assert status == 500 and b"CANARIO" not in resp
    assert "CANARIO" not in caplog.text and "RuntimeError" in caplog.text


def test_aprovacao_ponta_a_ponta_pelo_http(tmp_path: Path) -> None:
    c = Cenario(tmp_path)
    a = c.apresentar()
    app = criar_app(c.v, TOKEN, com_laco=False)
    ev = c.evento("ok", stanzaId_citada=a.ids[0])
    corpo = json.dumps(ev).encode()
    status, _, resp = _post(app, "/eventos", corpo)
    assert status == 200 and json.loads(resp) == {"resultado": "executada"}
    assert len(c.broker.chamou("aprovar")) == 1
    # a reentrega do mesmo evento (msg_id igual) não aprova de novo
    repetido = json.loads(_post(app, "/eventos", corpo)[2])
    assert repetido == {"resultado": "ignorado:msg_id_repetido"}
    assert len(c.broker.chamou("aprovar")) == 1


def test_laco_chama_ciclo_ate_parar_e_sobrevive_a_falha() -> None:
    nucleo = NucleoFalso(falha_no_primeiro=True)

    async def roda() -> None:
        parar = asyncio.Event()
        tarefa = asyncio.create_task(laco(nucleo, 0.01, parar))
        await asyncio.sleep(0.2)
        parar.set()
        await asyncio.wait_for(tarefa, 2)

    asyncio.run(roda())
    assert nucleo.ciclos >= 3


def test_lifespan_liga_e_desliga_o_laco() -> None:
    nucleo = NucleoFalso()
    app = criar_app(nucleo, TOKEN, intervalo=0.01)

    async def roda() -> tuple[int, int]:
        async with app.router.lifespan_context(app):
            await asyncio.sleep(0.2)
            durante = nucleo.ciclos
        final = nucleo.ciclos
        await asyncio.sleep(0.1)
        assert nucleo.ciclos == final  # o laço parou junto com o servidor
        return durante, final

    durante, _ = asyncio.run(roda())
    assert durante >= 2
