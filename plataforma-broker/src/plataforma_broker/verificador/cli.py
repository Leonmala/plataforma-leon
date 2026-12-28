"""Linha de comando do verificador: `python -m plataforma_broker.verificador serve|retomar|aprovar <id>`.

- `serve`: sobe o servidor (8800) e o laço que apresenta pendentes no grupo de aprovações.
- `retomar`: tira a pausa (grupo com participante estranho) depois de o Leon conferir o grupo. Roda no host.
- `aprovar <pending_id>`: emergência com o chip fora; mostra a prévia e pede "ok" no terminal (exige TTY).
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Callable, Mapping, Sequence

from starlette.applications import Starlette

from plataforma_broker.auditoria import Auditoria
from plataforma_broker.verificador.clientes import (
    BrokerCliente,
    BrokerHttp,
    Conflito,
    ErroCliente,
    MensageiroHttp,
)
from plataforma_broker.verificador.config import (
    Config,
    ConfigInvalida,
    config_broker,
    config_do_ambiente,
    dados_do_ambiente,
)
from plataforma_broker.verificador.estado import Estado
from plataforma_broker.verificador.nucleo import Verificador
from plataforma_broker.verificador.sanear import normalizar_resposta, resumo_curto, texto_terminal
from plataforma_broker.verificador.servidor import criar_app
from plataforma_broker.verificador.servidor import servir as servir_uvicorn

RC_OK = 0
RC_FALHA = 1
RC_USO = 2

logger = logging.getLogger(__name__)


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m plataforma_broker.verificador")
    sub = p.add_subparsers(dest="comando", required=True)
    sub.add_parser("serve", help="sobe o verificador (eventos + laço de apresentação)")
    sub.add_parser("retomar", help="tira a pausa (rode no host, depois de conferir o grupo)")
    ap = sub.add_parser("aprovar", help="emergência: aprova uma pendente pelo terminal (exige TTY)")
    ap.add_argument("pending_id")
    return p


def _auditoria_ou_none(env: Mapping[str, str]) -> Auditoria | None:
    try:
        return Auditoria(dados_do_ambiente(env))
    except (OSError, ValueError) as e:
        print(f"aviso: auditoria indisponível ({type(e).__name__})", file=sys.stderr)
        return None


def _cmd_serve(
    env: Mapping[str, str], servir: Callable[[Config, Starlette], int], broker: BrokerCliente | None
) -> int:
    try:
        cfg = config_do_ambiente(env)
    except ConfigInvalida as e:
        print(f"erro: {e}", file=sys.stderr)
        return RC_USO
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stderr
    )
    estado = Estado(cfg.caminho_estado)
    auditoria = Auditoria(cfg.dados)
    nucleo = Verificador(
        cfg,
        estado,
        broker or BrokerHttp(cfg.broker_url, cfg.token_broker),
        MensageiroHttp(cfg.mensageiro_url, cfg.token_postar),
        auditoria,
    )
    auditoria.registrar("verificador", "verificador.serve", "permitido", "iniciado")
    return servir(cfg, criar_app(nucleo, cfg.token_eventos, cfg.intervalo))


def _cmd_retomar(env: Mapping[str, str]) -> int:
    dados = dados_do_ambiente(env)
    caminho = dados / "verificador.db"
    if not caminho.exists():
        print(f"erro: estado não encontrado em {caminho}", file=sys.stderr)
        return RC_USO
    anterior = Estado(caminho).retomar()
    if anterior is None:
        print("não estava pausado")
        return RC_OK
    auditoria = _auditoria_ou_none(env)
    if auditoria is not None:
        auditoria.registrar("verificador", "verificador.retomar", "permitido", f"retomado_de_{anterior}")
    print(f"retomado (motivo anterior da pausa: {anterior})")
    return RC_OK


def _cmd_aprovar(
    pending_id: str,
    env: Mapping[str, str],
    broker: BrokerCliente | None,
    entrada: Callable[[str], str],
    saida: Callable[[str], None],
    tem_tty: Callable[[], bool],
) -> int:
    if not tem_tty():
        saida("erro: `aprovar` só funciona em terminal interativo (TTY)")
        return RC_USO
    if broker is None:
        try:
            url, token = config_broker(env)
        except ConfigInvalida as e:
            saida(f"erro: {e}")
            return RC_USO
        broker = BrokerHttp(url, token)
    try:
        proxima = broker.proxima()
    except ErroCliente as e:
        saida(f"erro: broker indisponível ({e})")
        return RC_FALHA
    if proxima is None:
        saida("nada pendente")
        return RC_FALHA
    if proxima.pending_id != pending_id:
        saida("erro: a próxima pendente da fila não é a informada; nada foi feito")
        return RC_FALHA
    previa = texto_terminal(proxima.previa)
    if previa is None:
        saida("erro: prévia malformada; nada foi feito")
        return RC_FALHA
    saida(f"--- pendente {proxima.pending_id} ref:{proxima.snapshot_hash[:8]} ---")
    saida(previa)
    saida("---")
    if normalizar_resposta(entrada('Digite "ok" para aprovar (outra coisa não faz nada): ')) != "ok":
        saida("não aprovado; nada foi alterado")
        return RC_FALHA
    auditoria = _auditoria_ou_none(env)
    if auditoria is not None:
        auditoria.registrar(
            "verificador", "verificador.aprovacao", "permitido", "terminal_host", [proxima.pending_id]
        )
    try:
        try:
            broker.apresentada(proxima.pending_id, proxima.snapshot_hash)
        except Conflito:
            pass  # já estava apresentada (ex.: prévia no grupo); segue para a aprovação
        r = broker.aprovar(proxima.pending_id, proxima.snapshot_hash)
    except ErroCliente as e:
        saida(f"falhou: {e}")
        return RC_FALHA
    saida(f"{r.estado}: {resumo_curto(r.resumo)}")
    return RC_OK if r.estado == "executada" else RC_FALHA


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    servir: Callable[[Config, Starlette], int] = servir_uvicorn,
    broker: BrokerCliente | None = None,
    entrada: Callable[[str], str] = input,
    saida: Callable[[str], None] = print,
    tem_tty: Callable[[], bool] = lambda: sys.stdin.isatty() and sys.stdout.isatty(),
) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else RC_USO
    ambiente = os.environ if env is None else env
    if args.comando == "serve":
        return _cmd_serve(ambiente, servir, broker)
    if args.comando == "retomar":
        return _cmd_retomar(ambiente)
    return _cmd_aprovar(args.pending_id, ambiente, broker, entrada, saida, tem_tty)
