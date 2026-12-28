"""Núcleo do verificador: apresenta prévias no grupo e só aprova com resposta válida do Leon.

Tudo que decide é determinístico e testável com fakes (broker, mensageiro, relógio, auditoria). Regras de
aprovação (todas): grupo certo, remetente = Leon (sem sufixo de aparelho), não é do próprio chip, não é
encaminhada, cita uma prévia da apresentação ATUAL, em até 3 min, msg_id inédito, texto em {ok, sim, aprovo}.

Nenhum log, auditoria ou estado contém texto de mensagem ou de prévia: só ids, hash, tipo e decisão.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Protocol

from plataforma_broker.jid import canonico
from plataforma_broker.verificador.clientes import (
    BrokerCliente,
    Conflito,
    ErroCliente,
    MensageiroCliente,
    Proxima,
)
from plataforma_broker.verificador.config import Config
from plataforma_broker.verificador.estado import ATIVA, EXPIRADA, Apresentacao, Estado
from plataforma_broker.verificador.sanear import montar_partes, normalizar_resposta, resumo_curto

logger = logging.getLogger(__name__)

JANELA_SEGUNDOS = 180.0  # 3 min entre a apresentação e a resposta
LIMITE_INVALIDAS = 3
SEM_HEARTBEAT_SEGUNDOS = 300.0  # 5 min
MAX_CANCELAMENTOS_EM_LOTE = 50
RESPOSTAS_APROVAR = frozenset({"ok", "sim", "aprovo"})
RESPOSTAS_CANCELAR = frozenset({"nao", "não", "cancela"})
TIPOS_CONHECIDOS = frozenset({"mensagem", "edicao", "apagada", "participantes"})
PEDIDO_MOSTRAR = "mostrar"
PAUSA_HEARTBEAT = "heartbeat"
PAUSA_PARTICIPANTES = "participantes"
_PENDING_ID = re.compile(r"^[0-9A-Fa-f-]{8,64}$")
_HASH = re.compile(r"^[0-9a-f]{64}$")
_MAX_ID_EVENTO = 256


class AuditoriaLike(Protocol):
    def registrar(
        self,
        agente: str,
        ferramenta: str,
        decisao: str,
        motivo: str,
        recursos: Iterable[str] = (),
        args: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]: ...


class Verificador:
    def __init__(
        self,
        cfg: Config,
        estado: Estado,
        broker: BrokerCliente,
        mensageiro: MensageiroCliente,
        auditoria: AuditoriaLike,
        relogio: Callable[[], float] = time.time,
    ) -> None:
        self._cfg = cfg
        self._estado = estado
        self._broker = broker
        self._mensageiro = mensageiro
        self._auditoria = auditoria
        self._relogio = relogio
        self._trava = threading.RLock()
        self._ultimo_heartbeat = relogio()  # carência de 5 min a partir da partida

    # --- registro (sem conteúdo) --------------------------------------------------------------------------
    def _auditar(self, ferramenta: str, decisao: str, motivo: str, pending_id: str | None = None) -> None:
        try:
            self._auditoria.registrar(
                "verificador", ferramenta, decisao, motivo, [pending_id] if pending_id else []
            )
        except Exception as e:
            logger.error("falha ao auditar %s: %s", ferramenta, type(e).__name__)

    def _ignorar(self, motivo: str, tipo: str = "mensagem") -> str:
        logger.info("evento ignorado tipo=%s motivo=%s", tipo, motivo)
        return f"ignorado:{motivo}"

    def _avisar_grupo(self, texto: str) -> None:
        """Aviso curto no grupo (melhor esforço: falha não desfaz a decisão já tomada)."""
        try:
            self._mensageiro.postar([texto])
        except ErroCliente as e:
            logger.warning("aviso ao grupo não enviado: %s", e)

    # --- pausa e heartbeat --------------------------------------------------------------------------------
    def heartbeat(self) -> None:
        with self._trava:
            self._ultimo_heartbeat = self._relogio()
            if self._estado.pausa() == PAUSA_HEARTBEAT:
                self._estado.retomar()
                logger.info("heartbeat voltou: pausa por heartbeat encerrada")
                self._auditar("verificador.pausa", "permitido", "heartbeat_voltou")

    def _pausar(self, motivo: str) -> None:
        self._estado.pausar(motivo)
        logger.error("verificador pausado motivo=%s", motivo)
        self._auditar("verificador.pausa", "negado", f"pausa_{motivo}")

    def _conferir_heartbeat(self) -> None:
        if self._estado.pausa() is None and self._relogio() - self._ultimo_heartbeat > SEM_HEARTBEAT_SEGUNDOS:
            self._pausar(PAUSA_HEARTBEAT)

    # --- laço periódico -----------------------------------------------------------------------------------
    def ciclo(self) -> str:
        """Um passo do laço: confere heartbeat/expiração e, sem apresentação atual, apresenta a próxima."""
        with self._trava:
            self._conferir_heartbeat()
            if self._estado.pausa() is not None:
                return "pausado"
            a = self._estado.apresentacao()
            if a is None:
                return self._apresentar_proxima()
            if a.status == EXPIRADA:
                return "expirada"
            if self._relogio() - a.apresentada_em > JANELA_SEGUNDOS:
                self._expirar(a)
                return "expirada"
            if not a.notificada:
                self._notificar(a)
            return "aguardando"

    def _expirar(self, a: Apresentacao) -> None:
        self._estado.marcar_expirada(a.pending_id)
        logger.info("prévia expirada pending=%s ref=%s", a.pending_id, a.hash8)
        self._auditar("verificador.previa", "negado", "expirada", a.pending_id)
        self._avisar_grupo(f"prévia expirada. Mande 'mostrar' para ver de novo. ref:{a.hash8}")

    def _apresentar_proxima(self) -> str:
        try:
            proxima = self._broker.proxima()
        except ErroCliente as e:
            logger.warning("broker indisponível ao buscar a próxima: %s", e)
            return "broker_indisponivel"
        if proxima is None:
            return "nada"
        return self._apresentar(proxima)

    def _apresentar(self, p: Proxima) -> str:
        if not _PENDING_ID.fullmatch(p.pending_id) or not _HASH.fullmatch(p.snapshot_hash):
            logger.error("resposta do broker com id/hash fora do formato; ignorada")
            return "proxima_invalida"
        partes = montar_partes(p.previa, p.snapshot_hash[:8])
        if partes is None:
            logger.warning("prévia grande demais ou malformada pending=%s", p.pending_id)
            self._cancelar_no_broker(p.pending_id, "previa_grande_demais")
            self._auditar("verificador.previa", "negado", "previa_grande_demais", p.pending_id)
            return "previa_grande_demais"
        try:
            ids = self._mensageiro.postar(partes)
        except ErroCliente as e:
            logger.warning("mensageiro indisponível ao postar pending=%s: %s", p.pending_id, e)
            return "mensageiro_indisponivel"
        a = Apresentacao(
            pending_id=p.pending_id,
            snapshot_hash=p.snapshot_hash,
            ids=tuple(ids),
            apresentada_em=self._relogio(),
        )
        self._estado.salvar_apresentacao(a)
        logger.info("prévia apresentada pending=%s ref=%s partes=%d", p.pending_id, a.hash8, len(ids))
        self._notificar(a)
        return "apresentada"

    def _notificar(self, a: Apresentacao) -> bool:
        """Avisa o broker (criada→apresentada). Repetição da mesma pendente (mostrar) não precisa repetir."""
        if self._estado.ultimo_notificado() == a.pending_id:
            self._estado.marcar_notificada(a.pending_id)
            return True
        try:
            self._broker.apresentada(a.pending_id, a.snapshot_hash)
        except Conflito:
            logger.warning("broker recusou apresentada pending=%s (estado mudou); descartando", a.pending_id)
            self._estado.limpar_apresentacao()
            self._auditar("verificador.previa", "negado", "apresentada_conflito", a.pending_id)
            return False
        except ErroCliente as e:
            logger.warning("broker indisponível em apresentada pending=%s: %s", a.pending_id, e)
            return False
        self._estado.marcar_notificada(a.pending_id)
        self._auditar("verificador.previa", "permitido", "apresentada", a.pending_id)
        return True

    def _cancelar_no_broker(self, pending_id: str, motivo: str) -> bool:
        try:
            self._broker.cancelar(pending_id, motivo)
        except ErroCliente as e:
            logger.warning("cancelamento não confirmado pending=%s motivo=%s: %s", pending_id, motivo, e)
            return False
        return True

    # --- entrada de eventos -------------------------------------------------------------------------------
    def tratar_evento(self, evento: Mapping[str, Any]) -> str:
        """Decide sobre um evento do mensageiro. Devolve um código curto (nunca texto da mensagem)."""
        with self._trava:
            tipo = evento.get("tipo")
            nome_tipo = tipo if isinstance(tipo, str) and tipo in TIPOS_CONHECIDOS else "outro"
            if evento.get("remoteJid") != self._cfg.grupo:
                return self._ignorar("grupo_errado", nome_tipo)
            if tipo == "mensagem":
                return self._mensagem(evento)
            if tipo in ("edicao", "apagada"):
                return self._alterada(evento, str(tipo))
            if tipo == "participantes":
                return self._participantes(evento)
            return self._ignorar("tipo_desconhecido", "outro")

    def _jid_de(self, valor: object) -> str | None:
        """JID canônico (sem sufixo de aparelho) ou None se não for um JID de pessoa válido."""
        if not isinstance(valor, str) or valor != valor.strip() or not valor:
            return None
        try:
            jid = canonico(valor)
        except ValueError:
            return None
        return None if jid.endswith("@g.us") else jid

    def _mensagem(self, ev: Mapping[str, Any]) -> str:
        if ev.get("fromMe") is not False:
            return self._ignorar("from_me")
        msg_id = ev.get("msg_id")
        if not isinstance(msg_id, str) or not msg_id or len(msg_id) > _MAX_ID_EVENTO:
            return self._ignorar("sem_msg_id")
        if self._estado.pausa() is not None:
            return self._ignorar("pausado")
        agora = self._relogio()
        if not self._estado.usar_msg_id(msg_id, agora):
            return self._ignorar("msg_id_repetido")
        a = self._estado.apresentacao()
        citada = ev.get("stanzaId_citada")
        cita_atual = a is not None and isinstance(citada, str) and citada in a.ids
        remetente_ok = self._jid_de(ev.get("participant")) in self._cfg.leon_jids
        encaminhada_ok = ev.get("isForwarded") is False
        texto = normalizar_resposta(ev.get("texto"))

        if remetente_ok and encaminhada_ok and texto == PEDIDO_MOSTRAR:
            return self._mostrar(a)
        if a is None or not cita_atual:
            return self._ignorar("sem_citacao_da_previa_atual")
        if a.status != ATIVA:
            return self._ignorar("expirada")
        if agora - a.apresentada_em > JANELA_SEGUNDOS:
            self._expirar(a)
            return self._ignorar("expirada")
        if not remetente_ok:
            return self._invalida(a, "remetente_invalido")
        if not encaminhada_ok:
            return self._invalida(a, "encaminhada")
        if texto in RESPOSTAS_APROVAR:
            return self._aprovar(a)
        if texto in RESPOSTAS_CANCELAR:
            return self._recusar(a)
        return self._invalida(a, "texto_invalido")

    def _invalida(self, a: Apresentacao, motivo: str) -> str:
        total = self._estado.contar_invalida(a.pending_id)
        logger.info("resposta inválida pending=%s motivo=%s total=%d", a.pending_id, motivo, total)
        self._auditar("verificador.resposta", "negado", motivo, a.pending_id)
        if total >= LIMITE_INVALIDAS:
            self._encerrar(a, "respostas_invalidas", "cancelado: respostas inválidas demais")
            return "cancelado:respostas_invalidas"
        return f"invalida:{motivo}"

    def _aprovar(self, a: Apresentacao) -> str:
        if not a.notificada and not self._notificar(a):
            return self._ignorar("broker_indisponivel")
        self._estado.limpar_apresentacao()  # uma aprovação por apresentação, aconteça o que acontecer depois
        self._auditar("verificador.aprovacao", "permitido", "resposta_valida", a.pending_id)
        try:
            r = self._broker.aprovar(a.pending_id, a.snapshot_hash)
        except Conflito:
            self._avisar_grupo(f"falhou: o broker recusou (conteúdo ou estado mudou) ref:{a.hash8}")
            return "falhou:conflito"
        except ErroCliente as e:
            logger.error("aprovar sem resposta pending=%s: %s", a.pending_id, e)
            self._avisar_grupo(f"falhou: sem resposta do broker; confira antes de repetir ref:{a.hash8}")
            return "falhou:broker"
        resumo = resumo_curto(r.resumo)
        if r.estado == "executada":
            self._avisar_grupo(f"executado: {resumo} ref:{a.hash8}")
            return "executada"
        self._avisar_grupo(f"falhou: {resumo} ref:{a.hash8}")
        return "falhou"

    def _recusar(self, a: Apresentacao) -> str:
        self._encerrar(a, "recusado_pelo_leon", "cancelado")
        return "cancelada"

    def _encerrar(self, a: Apresentacao, motivo: str, aviso: str) -> None:
        """Cancela no broker, esquece a apresentação e avisa o grupo."""
        self._estado.limpar_apresentacao()
        self._cancelar_no_broker(a.pending_id, motivo)
        self._auditar("verificador.cancelamento", "permitido", motivo, a.pending_id)
        self._avisar_grupo(f"{aviso} ref:{a.hash8}")

    def _mostrar(self, a: Apresentacao | None) -> str:
        if a is not None and a.status == ATIVA and self._relogio() - a.apresentada_em <= JANELA_SEGUNDOS:
            return self._ignorar("previa_ainda_valida")
        if a is not None:
            self._estado.limpar_apresentacao()  # as prévias antigas deixam de valer como citação
        resultado = self._apresentar_proxima()
        if resultado == "nada":
            self._avisar_grupo("nada pendente para aprovar")
        return f"mostrar:{resultado}"

    def _alterada(self, ev: Mapping[str, Any], tipo: str) -> str:
        a = self._estado.apresentacao()
        if a is None:
            return self._ignorar("sem_apresentacao", tipo)
        alvos = [ev.get("msg_id"), ev.get("stanzaId_citada")]
        if not any(isinstance(x, str) and x in a.ids for x in alvos):
            return self._ignorar("outra_mensagem", tipo)
        motivo = "previa_editada" if tipo == "edicao" else "previa_apagada"
        self._encerrar(a, motivo, "cancelado: a prévia foi alterada")
        return f"cancelada:{motivo}"

    # --- integridade do grupo -----------------------------------------------------------------------------
    def _participantes_ok(self, ev: Mapping[str, Any]) -> bool:
        # `parcial` (consulta ao grupo falhou; a lista só traz o que o evento citou) não prova nada: violação.
        # Só `parcial` ausente ou exatamente false passa (falha fechada para qualquer outro valor).
        if "parcial" in ev and ev["parcial"] is not False:
            return False
        lista = ev.get("participantes")
        if not isinstance(lista, list):
            return False
        jids: set[str] = set()
        for item in lista:
            jid = self._jid_de(item)
            if jid is None:
                return False
            jids.add(jid)
        # além do Leon só o chip (CHIP_JIDS: número E LID dele; o mensageiro manda os dois). Vazio: ninguém
        return (jids - self._cfg.leon_jids) <= self._cfg.chip_jids

    def _participantes(self, ev: Mapping[str, Any]) -> str:
        if self._participantes_ok(ev):
            logger.info("participantes do grupo conferem")
            return "participantes_ok"
        self._cancelar_tudo("participantes_inesperados")
        self._pausar(PAUSA_PARTICIPANTES)
        return "pausado:participantes"

    def _cancelar_tudo(self, motivo: str) -> None:
        a = self._estado.apresentacao()
        if a is not None:
            self._estado.limpar_apresentacao()
            self._cancelar_no_broker(a.pending_id, motivo)
        for _ in range(MAX_CANCELAMENTOS_EM_LOTE):
            try:
                p = self._broker.proxima()
            except ErroCliente as e:
                logger.warning("não foi possível listar pendentes para cancelar: %s", e)
                return
            if p is None or not self._cancelar_no_broker(p.pending_id, motivo):
                return
            self._auditar("verificador.cancelamento", "permitido", motivo, p.pending_id)
