"""Fakes e montagem de cenário para os testes do verificador (dados fictícios)."""

from __future__ import annotations

import itertools
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from plataforma_broker.verificador.clientes import Conflito, ErroCliente, Proxima, Resultado
from plataforma_broker.verificador.config import Config
from plataforma_broker.verificador.estado import Apresentacao, Estado
from plataforma_broker.verificador.nucleo import AuditoriaLike, Verificador

GRUPO = "120363000000000003@g.us"
LEON_NUMERO = "5500000000000"
LEON_LID = "100000000000001"
CHIP = "5511000000000@s.whatsapp.net"
CHIP_LID = "100000000000077@lid"
LEON_PN_JID = f"{LEON_NUMERO}@s.whatsapp.net"
LEON_LID_JID = f"{LEON_LID}@lid"
HASH_A = "ab12cd34" + "0" * 56
HASH_B = "ef56ab78" + "1" * 56
PID_A = "11111111-1111-4111-8111-111111111111"
PID_B = "22222222-2222-4222-8222-222222222222"


class Relogio:
    def __init__(self, inicio: float = 1_800_000_000.0) -> None:
        self.t = inicio

    def __call__(self) -> float:
        return self.t

    def avancar(self, segundos: float) -> None:
        self.t += segundos


def previa(texto: str = "Olá, confirmo a reunião de amanhã.", **extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "acao": "wa_enviar",
        "destinos": ["120363000000000009@g.us"],
        "risco": [],
        "texto": texto,
    }
    base.update(extra)
    return base


@dataclass
class Pendente:
    pending_id: str
    snapshot_hash: str
    previa: dict[str, Any]
    estado: str = "criada"


@dataclass
class FakeBroker:
    pendentes: list[Pendente] = field(default_factory=list)
    chamadas: list[tuple[str, tuple[Any, ...]]] = field(default_factory=list)
    resultado: Resultado = Resultado("executada", "enviado msg_id=ABC")
    falhar: set[str] = field(default_factory=set)  # nomes de métodos que levantam ErroCliente
    ao_buscar: Callable[[], None] | None = None  # roda depois de `proxima` escolher (simula corrida)

    def _registrar(self, nome: str, *args: Any) -> None:
        self.chamadas.append((nome, args))
        if nome in self.falhar:
            raise ErroCliente("rede_Falha")

    def chamou(self, nome: str) -> list[tuple[Any, ...]]:
        return [a for n, a in self.chamadas if n == nome]

    def adicionar(self, pid: str = PID_A, h: str = HASH_A, p: dict[str, Any] | None = None) -> Pendente:
        pend = Pendente(pid, h, p if p is not None else previa())
        self.pendentes.append(pend)
        return pend

    def _achar(self, pid: str) -> Pendente:
        for p in self.pendentes:
            if p.pending_id == pid:
                return p
        raise Conflito("conflito")

    def proxima(self) -> Proxima | None:
        self._registrar("proxima")
        for p in self.pendentes:
            if p.estado in ("criada", "apresentada"):
                escolhida = Proxima(p.pending_id, p.snapshot_hash, p.previa)
                if self.ao_buscar is not None:
                    self.ao_buscar()
                return escolhida
        return None

    def apresentada(self, pending_id: str, snapshot_hash: str) -> None:
        self._registrar("apresentada", pending_id, snapshot_hash)
        p = self._achar(pending_id)
        if p.estado != "criada" or p.snapshot_hash != snapshot_hash:
            raise Conflito("conflito")
        p.estado = "apresentada"

    def aprovar(self, pending_id: str, snapshot_hash: str) -> Resultado:
        self._registrar("aprovar", pending_id, snapshot_hash)
        p = self._achar(pending_id)
        if p.estado != "apresentada" or p.snapshot_hash != snapshot_hash:
            raise Conflito("conflito")
        p.estado = self.resultado.estado
        return self.resultado

    def cancelar(self, pending_id: str, motivo: str) -> None:
        self._registrar("cancelar", pending_id, motivo)
        p = self._achar(pending_id)
        if p.estado in ("criada", "apresentada"):
            p.estado = "cancelada"


@dataclass
class FakeMensageiro:
    postados: list[list[str]] = field(default_factory=list)
    falhar: bool = False
    _contador: Iterator[int] = field(default_factory=lambda: itertools.count(1))

    def postar(self, partes: list[str]) -> list[str]:
        if self.falhar:
            raise ErroCliente("rede_Falha")
        self.postados.append(list(partes))
        return [f"MSG{next(self._contador):04d}" for _ in partes]

    def avisos(self) -> list[str]:
        """Textos postados em chamadas de uma parte só (avisos), em ordem."""
        return [p[0] for p in self.postados if len(p) == 1]


@dataclass
class FakeAuditoria:
    registros: list[tuple[str, str, str, str, tuple[str, ...]]] = field(default_factory=list)

    def registrar(
        self,
        agente: str,
        ferramenta: str,
        decisao: str,
        motivo: str,
        recursos: Iterable[str] = (),
        args: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.registros.append((agente, ferramenta, decisao, motivo, tuple(recursos)))
        return {}

    def motivos(self) -> list[str]:
        return [r[3] for r in self.registros]


def config_teste(tmp: Path, **sobre: Any) -> Config:
    base: dict[str, Any] = {
        "grupo": GRUPO,
        "leon_numero": LEON_NUMERO,
        "leon_lid": LEON_LID,
        "broker_url": "http://broker:8702",
        "mensageiro_url": "http://mensageiro:8801",
        "token_broker": "t" * 24,
        "token_postar": "p" * 24,
        "token_eventos": "e" * 24,
        "dados": tmp,
        "chip_jids": frozenset({CHIP, CHIP_LID}),
    }
    base.update(sobre)
    return Config(**base)


class Cenario:
    """Verificador com fakes, relógio manual e estado em disco temporário."""

    def __init__(self, tmp: Path, *, auditoria: AuditoriaLike | None = None, **cfg: Any) -> None:
        self.cfg = config_teste(tmp, **cfg)
        self.relogio = Relogio()
        self.estado = Estado(tmp / "estado.db")
        self.broker = FakeBroker()
        self.msgr = FakeMensageiro()
        self.aud = FakeAuditoria()
        self.v = Verificador(
            self.cfg, self.estado, self.broker, self.msgr, auditoria or self.aud, self.relogio
        )
        self._n = itertools.count(1)

    def apresentar(self, pid: str = PID_A, h: str = HASH_A, p: dict[str, Any] | None = None) -> Apresentacao:
        self.broker.adicionar(pid, h, p)
        assert self.v.ciclo() == "apresentada"
        a = self.estado.apresentacao()
        assert a is not None
        return a

    def evento(self, texto: Any = "ok", **sobre: Any) -> dict[str, Any]:
        a = self.estado.apresentacao()
        ev: dict[str, Any] = {
            "tipo": "mensagem",
            "remoteJid": GRUPO,
            "participant": LEON_PN_JID,
            "fromMe": False,
            "isForwarded": False,
            "stanzaId_citada": a.ids[0] if a else None,
            "msg_id": f"EV{next(self._n):05d}",
            "texto": texto,
            "ts": 1_800_000_000,
        }
        ev.update(sobre)
        return ev

    def enviar(self, texto: Any = "ok", **sobre: Any) -> str:
        return self.v.tratar_evento(self.evento(texto, **sobre))
