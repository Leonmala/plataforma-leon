"""CLI do broker: `python -m plataforma_broker <comando>` (só via `docker compose exec broker ...` no host).

Config por variáveis de ambiente: DADOS_DIR (/dados), MCP_HOST, MCP_PORT (8700), INGEST_HOST,
INGEST_PORT (8701), DONO_NUMERO (e HTTPS_PROXY, para falar com o Google). A saída de `token emitir` é só o
token (uma vez, em stdout). `google url|codigo|status` autoriza o Google (gmail.readonly + gmail.send; hoje só
se LÊ). Nunca imprime token.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import signal
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

import uvicorn
from starlette.applications import Starlette

from plataforma_broker.admin_api import AplicadorDePoliticas, criar_app_admin
from plataforma_broker.auditoria import Auditoria
from plataforma_broker.escrita import FerramentasEscrita
from plataforma_broker.executores import ClienteGmail as ClienteEnvioGmail
from plataforma_broker.executores import Executor, ExecutorEmail, ExecutorWhatsApp
from plataforma_broker.ferramentas_mail import FerramentasMail
from plataforma_broker.ferramentas_vault import FerramentasVault
from plataforma_broker.gmail import ClienteGmail
from plataforma_broker.gmail_envio import PostGmail
from plataforma_broker.google_api import ApiGoogle
from plataforma_broker.google_auth import ESCOPO_ENVIO, ContaGoogle, ErroGoogle, GoogleIndisponivel
from plataforma_broker.google_http import Transporte, TransporteUrllib
from plataforma_broker.ingest_api import criar_app_ingest
from plataforma_broker.interno_api import TOKEN_TAMANHO_MINIMO, criar_app_interno
from plataforma_broker.mcp_server import canonico_padrao, criar_app_mcp
from plataforma_broker.pendentes import Pendentes
from plataforma_broker.politica import (
    Politica,
    PoliticaInvalida,
    PoliticasVigentes,
    carregar_politicas,
)
from plataforma_broker.protocolos import ArmazemLike
from plataforma_broker.tokens import TIPOS, Tokens, nome_de_agente_valido
from plataforma_broker.vault import ErroVault, Vault

logger = logging.getLogger("plataforma_broker")

RC_USO = 2
ESPERA_ENCERRAMENTO = 20.0
FERRAMENTAS_DE_ESCRITA = frozenset({"wa_enviar", "mail_enviar", "minhas_pendentes"})


@dataclass(frozen=True)
class Config:
    dados: Path
    mcp_host: str
    mcp_port: int
    ingest_host: str
    ingest_port: int
    dono_numero: str | None
    # /interno (verificador -> broker): porta própria, só na rede de aprovação; o token vem de arquivo
    interno_host: str = "127.0.0.1"
    interno_port: int = 8702
    interno_token_file: Path | None = None
    mensageiro_url: str = "http://mensageiro:8801"
    mensageiro_token_file: Path | None = None
    # /admin (gestor da casa -> broker): porta própria, só na rede net-casa; só sobe se o arquivo existir
    admin_host: str = "127.0.0.1"
    admin_port: int = 8703
    admin_token_file: Path | None = None


def _porta(env: Mapping[str, str], nome: str, padrao: int) -> int:
    bruto = env.get(nome, "").strip()
    if not bruto:
        return padrao
    try:
        valor = int(bruto)
    except ValueError:
        raise ValueError(f"{nome} deve ser um número de porta") from None
    if not 1 <= valor <= 65535:
        raise ValueError(f"{nome} fora do intervalo 1-65535")
    return valor


def _arquivo(env: Mapping[str, str], nome: str) -> Path | None:
    bruto = env.get(nome, "").strip()
    return Path(bruto) if bruto else None


def config_do_ambiente(env: Mapping[str, str]) -> Config:
    return Config(
        dados=Path(env.get("DADOS_DIR", "").strip() or "/dados"),
        mcp_host=env.get("MCP_HOST", "").strip() or "127.0.0.1",
        mcp_port=_porta(env, "MCP_PORT", 8700),
        ingest_host=env.get("INGEST_HOST", "").strip() or "127.0.0.1",
        ingest_port=_porta(env, "INGEST_PORT", 8701),
        dono_numero=env.get("DONO_NUMERO", "").strip() or None,
        interno_host=env.get("INTERNO_HOST", "").strip() or "127.0.0.1",
        interno_port=_porta(env, "INTERNO_PORT", 8702),
        interno_token_file=_arquivo(env, "INTERNO_TOKEN_FILE"),
        mensageiro_url=env.get("MENSAGEIRO_URL", "").strip() or "http://mensageiro:8801",
        mensageiro_token_file=_arquivo(env, "MENSAGEIRO_TOKEN_FILE"),
        admin_host=env.get("ADMIN_HOST", "").strip() or "127.0.0.1",
        admin_port=_porta(env, "ADMIN_PORT", 8703),
        admin_token_file=_arquivo(env, "ADMIN_TOKEN_FILE"),
    )


def _abrir_armazem_real(cfg: Config) -> ArmazemLike:
    from plataforma_broker.armazem import Armazem  # tardio: só os comandos que precisam do banco o abrem

    return Armazem(str(cfg.dados / "wa.db"), dono_numero=cfg.dono_numero)


# --- servir os dois servidores no mesmo processo asyncio ---------------------------------------------------
class _Servidor(uvicorn.Server):
    """uvicorn.Server sem captura própria de sinais (com dois servidores, quem trata sinais é `servir`)."""

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


async def _rodar(servidor: _Servidor, nome: str) -> int:
    try:
        await servidor.serve()
    except SystemExit as e:  # uvicorn encerra assim quando não consegue subir (porta ocupada, lifespan)
        logger.error("servidor %s não subiu (código %s)", nome, e.code)
        return e.code if isinstance(e.code, int) and e.code != 0 else 1
    return 0


async def servir(
    cfg: Config,
    mcp_app: Starlette,
    ingest_app: Starlette,
    *,
    interno_app: Starlette | None = None,
    admin_app: Starlette | None = None,
    parar: asyncio.Event | None = None,
    instalar_sinais: bool = True,
) -> int:
    """Sobe MCP, ingest e, se houver, /interno e /admin. 0 = encerrou a pedido; 1 = falha."""
    parar = parar if parar is not None else asyncio.Event()

    def servidor(app: Starlette, host: str, porta: int) -> _Servidor:
        config = uvicorn.Config(
            app, host=host, port=porta, access_log=False, server_header=False, timeout_graceful_shutdown=5
        )
        return _Servidor(config)

    servidores = [
        ("mcp", servidor(mcp_app, cfg.mcp_host, cfg.mcp_port)),
        ("ingest", servidor(ingest_app, cfg.ingest_host, cfg.ingest_port)),
    ]
    if interno_app is not None:
        servidores.append(("interno", servidor(interno_app, cfg.interno_host, cfg.interno_port)))
    if admin_app is not None:
        servidores.append(("admin", servidor(admin_app, cfg.admin_host, cfg.admin_port)))
    loop = asyncio.get_running_loop()
    sinais = (signal.SIGINT, signal.SIGTERM) if instalar_sinais else ()
    for s in sinais:
        loop.add_signal_handler(s, parar.set)
    tarefas = [asyncio.create_task(_rodar(srv, nome)) for nome, srv in servidores]
    espera = asyncio.create_task(parar.wait())
    try:
        await asyncio.wait([*tarefas, espera], return_when=asyncio.FIRST_COMPLETED)
        pedido = parar.is_set()
        for _, srv in servidores:
            srv.should_exit = True
        try:
            codigos = await asyncio.wait_for(asyncio.gather(*tarefas), ESPERA_ENCERRAMENTO)
        except TimeoutError:
            logger.error("encerramento demorou mais de %.0fs", ESPERA_ENCERRAMENTO)
            return 1
        return 0 if pedido and not any(codigos) else 1
    finally:
        espera.cancel()
        for t in tarefas:
            if not t.done():
                t.cancel()
        for s in sinais:
            loop.remove_signal_handler(s)


# --- comandos -----------------------------------------------------------------------------------------------
class _Contexto:
    def __init__(
        self,
        cfg: Config,
        abrir_armazem: Callable[[Config], ArmazemLike],
        canonico: Callable[[str], str],
        transporte: Transporte | None = None,
        relogio: Callable[[], float] | None = None,
        saida_binaria: BinaryIO | None = None,
    ) -> None:
        self.cfg = cfg
        self.canonico = canonico
        self._transporte = transporte
        self._relogio = relogio
        self._saida_binaria = saida_binaria
        self._conta: ContaGoogle | None = None
        self._abrir = abrir_armazem
        self._armazem: ArmazemLike | None = None
        self._tokens: Tokens | None = None
        self._auditoria: Auditoria | None = None
        self._pendentes: Pendentes | None = None

    @property
    def saida_binaria(self) -> BinaryIO:
        """Destino de dados binários (tar do vault): o stdout cru, a menos que o teste injete outro."""
        return self._saida_binaria if self._saida_binaria is not None else sys.stdout.buffer

    @property
    def tokens(self) -> Tokens:
        if self._tokens is None:
            self._tokens = Tokens(self.cfg.dados / "tokens.db")
        return self._tokens

    @property
    def auditoria(self) -> Auditoria:
        if self._auditoria is None:
            self._auditoria = Auditoria(self.cfg.dados)
        return self._auditoria

    @property
    def pendentes(self) -> Pendentes:
        if self._pendentes is None:
            self._pendentes = Pendentes(self.cfg.dados / "pendentes.db")
        return self._pendentes

    @property
    def armazem(self) -> ArmazemLike:
        if self._armazem is None:
            self._armazem = self._abrir(self.cfg)
        return self._armazem

    @property
    def transporte(self) -> Transporte:
        if self._transporte is None:
            self._transporte = TransporteUrllib()  # opener com o proxy do ambiente (HTTPS_PROXY)
        return self._transporte

    @property
    def conta(self) -> ContaGoogle:
        if self._conta is None:
            if self._relogio is None:
                self._conta = ContaGoogle(self.cfg.dados / "google", self.transporte)
            else:
                self._conta = ContaGoogle(self.cfg.dados / "google", self.transporte, self._relogio)
        return self._conta

    def fechar(self) -> None:
        if self._armazem is not None:
            self._armazem.fechar()

    def auditar(
        self, comando: str, recursos: Sequence[str] = (), args: Mapping[str, Any] | None = None
    ) -> None:
        self.auditoria.registrar("cli", f"cli.{comando}", "permitido", "ok", recursos, args)


def _erro(mensagem: str) -> int:
    print(f"erro: {mensagem}", file=sys.stderr)
    return RC_USO


def _json(valor: Any) -> str:
    return json.dumps(valor, ensure_ascii=False, default=str)


def _cmd_token_emitir(ctx: _Contexto, args: argparse.Namespace) -> int:
    try:
        token = ctx.tokens.emitir(args.agente, tipo=args.tipo)
    except ValueError as e:
        return _erro(str(e))
    ctx.auditar(f"token_emitir:{args.agente}", args={"tipo": args.tipo})
    print(token)
    return 0


def _cmd_token_revogar(ctx: _Contexto, args: argparse.Namespace) -> int:
    n = ctx.tokens.revogar(args.agente)
    ctx.auditar(f"token_revogar:{args.agente}", args={"revogados": n})
    print(f"{n} token(s) revogado(s)")
    return 0 if n else 1


def _cmd_conversas(ctx: _Contexto, args: argparse.Namespace) -> int:
    for c in ctx.armazem.conversas(None):
        tipo = "grupo" if c.get("grupo") else "privada"
        print(f"{c['chat']}\t{c.get('nome') or '-'}\t{tipo}\t{c.get('total_msgs', 0)}")
    return 0


def _cmd_exclusoes_listar(ctx: _Contexto, args: argparse.Namespace) -> int:
    ex = ctx.armazem.exclusoes()
    for jid in ex.get("jids", []):
        print(f"jid\t{jid}")
    for nome in ex.get("nomes", []):
        print(f"nome\t{nome}")
    return 0


def _cmd_exclusoes_adicionar(ctx: _Contexto, args: argparse.Namespace) -> int:
    try:
        jid = ctx.canonico(args.jid)
    except ValueError:
        return _erro("JID inválido")
    ctx.armazem.adicionar_exclusao(jid)
    ctx.auditar("exclusoes_adicionar", [jid])
    print(f"exclusão adicionada: {jid}")
    return 0


def _cmd_esquecer_conversa(ctx: _Contexto, args: argparse.Namespace) -> int:
    try:
        jid = ctx.canonico(args.jid)
    except ValueError:
        return _erro("JID inválido")
    resultado = ctx.armazem.esquecer_conversa(jid)
    ctx.auditar("esquecer_conversa", [jid])
    print(_json(resultado))
    return 0


def _cmd_esquecer_pessoa(ctx: _Contexto, args: argparse.Namespace) -> int:
    ident = str(args.id).strip()
    if not ident:
        return _erro("identificador vazio")
    resultado = ctx.armazem.esquecer_pessoa(ident)
    ctx.auditar("esquecer_pessoa", [ident])
    print(_json(resultado))
    return 0


def _cmd_audit_verify(ctx: _Contexto, args: argparse.Namespace) -> int:
    v = ctx.auditoria.verify()
    if v.ok:
        print(f"ok: {v.registros} registro(s) verificados")
        return 0
    print(f"ADULTERADO: arquivo={v.arquivo} linha={v.linha} seq={v.seq} motivo={v.motivo}")
    return 1


def _cmd_google_url(ctx: _Contexto, args: argparse.Namespace) -> int:
    try:
        url = ctx.conta.gerar_url()
    except ErroGoogle as e:
        return _erro(str(e))
    ctx.auditar("google_url")
    print(url)
    return 0


def _cmd_google_codigo(ctx: _Contexto, args: argparse.Namespace) -> int:
    entrada = sys.stdin.read() if args.entrada == "-" else str(args.entrada)  # `-`: não passa pelo `ps`
    try:
        email = ctx.conta.trocar_codigo(entrada)
    except GoogleIndisponivel as e:
        print(f"erro: Google indisponível: {e}", file=sys.stderr)
        return 1
    except ErroGoogle as e:
        return _erro(str(e))
    ctx.auditar("google_codigo")
    print(f"OK: Gmail autorizado (leitura e envio; hoje só leitura é usada) para {email}")
    return 0


def _cmd_google_status(ctx: _Contexto, args: argparse.Namespace) -> int:
    st = ctx.conta.status()
    ctx.auditar("google_status")
    print(f"autorizado: {'sim' if st.autorizado else 'não'}")
    print(f"escopos: {' '.join(st.escopos) or '-'}")
    print(f"conta: {st.conta or '-'}")
    return 0


def _criar_mail(ctx: _Contexto, auditoria: Auditoria, politicas: Mapping[str, Politica]) -> FerramentasMail:
    return FerramentasMail(ClienteGmail(ctx.conta, ctx.transporte), auditoria, politicas)


def _carregar_politicas(cfg: Config) -> dict[str, Politica] | None:
    try:
        return carregar_politicas(cfg.dados / "politicas")
    except PoliticaInvalida as e:
        print(f"erro: política inválida: {e}", file=sys.stderr)
        return None


def _cmd_politica_testar(ctx: _Contexto, args: argparse.Namespace) -> int:
    politicas = _carregar_politicas(ctx.cfg)
    if politicas is None:
        return RC_USO
    politica = politicas.get(args.agente)
    if politica is None:
        return _erro(f"agente sem política: {args.agente}")
    armazem = ctx.armazem
    permitidos = set(
        armazem.resolver_conversas(
            list(politica.conversas),
            list(politica.grupos_com_privados),
            list(politica.grupos_com_privados_por_nome),
        )
    )
    for aviso in armazem.ultimos_avisos:
        print(f"aviso (negado): {aviso}", file=sys.stderr)
    for c in armazem.conversas(permitidos) if permitidos else []:
        tipo = "grupo" if c.get("grupo") else "privada"
        print(f"{c['chat']}\t{c.get('nome') or '-'}\t{tipo}\t{c.get('total_msgs', 0)}")
    return 0


def _cmd_trava(ctx: _Contexto, args: argparse.Namespace) -> int:
    """Trava de emergência da escrita: `on` recusa toda escrita nova e toda aprovação pendente."""
    if args.estado == "status":
        print(f"trava: {'on' if ctx.pendentes.trava_ativa() else 'off'}")
        return 0
    ctx.pendentes.definir_trava(args.estado == "on")
    ctx.auditar(f"trava_{args.estado}")
    print(f"trava: {args.estado}")
    return 0


def _ler_token_de_arquivo(caminho: Path, nome: str) -> str:
    try:
        token = caminho.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        raise ValueError(f"{nome}: arquivo ilegível") from None
    if len(token) < TOKEN_TAMANHO_MINIMO:
        raise ValueError(f"{nome}: token curto demais (mínimo {TOKEN_TAMANHO_MINIMO} caracteres)")
    return token


def _cliente_gmail(ctx: _Contexto) -> ClienteEnvioGmail | None:
    """Cliente real de envio do Gmail (ApiGoogle: token com refresh, só hosts do Google, via proxy).

    Sem token autorizado, ou sem o escopo de envio, devolve None: e-mail aprovado falha com
    `executor_indisponivel` e nada é enviado. Lido na partida: depois de `google codigo`, reinicie o broker.
    """
    estado = ctx.conta.status()
    if not estado.autorizado or ESCOPO_ENVIO not in estado.escopos:
        return None
    return PostGmail(ApiGoogle(ctx.conta, ctx.transporte))


def _montar_executores(ctx: _Contexto, token_mensageiro: str | None) -> dict[str, Executor]:
    """Executores do /interno: WhatsApp (token do mensageiro) e e-mail (token Google autorizado)."""
    executores: dict[str, Executor] = {}
    if token_mensageiro:
        executores["wa_enviar"] = ExecutorWhatsApp(ctx.cfg.mensageiro_url, token_mensageiro)
    cliente_gmail = _cliente_gmail(ctx)
    if cliente_gmail is not None:
        executores["mail_enviar"] = ExecutorEmail(cliente_gmail, conta=ctx.conta.status().conta)
    return executores


def _cmd_serve(ctx: _Contexto, args: argparse.Namespace) -> int:
    cfg = ctx.cfg
    (cfg.dados / "politicas").mkdir(parents=True, exist_ok=True)
    politicas = _carregar_politicas(
        cfg
    )  # política inválida: o serviço não sobe (antes de abrir qualquer coisa)
    if politicas is None:
        return RC_USO
    if not cfg.dono_numero:
        # sem o número do dono, ele contaria como "membro" e poderia abrir o privado consigo mesmo
        print("erro: DONO_NUMERO não definido; o broker não sobe sem ele", file=sys.stderr)
        return RC_USO
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stderr
    )
    try:  # segredos do envio vêm de arquivo (nunca de variável de ambiente nem de argumento)
        token_interno = (
            _ler_token_de_arquivo(cfg.interno_token_file, "INTERNO_TOKEN_FILE")
            if cfg.interno_token_file
            else None
        )
        token_mensageiro = (
            _ler_token_de_arquivo(cfg.mensageiro_token_file, "MENSAGEIRO_TOKEN_FILE")
            if cfg.mensageiro_token_file
            else None
        )
        executores = _montar_executores(ctx, token_mensageiro)
        # /admin só sobe se o arquivo do token existir (sem ele, ninguém aplica política por HTTP)
        token_admin = (
            _ler_token_de_arquivo(cfg.admin_token_file, "ADMIN_TOKEN_FILE")
            if cfg.admin_token_file is not None and cfg.admin_token_file.is_file()
            else None
        )
    except ValueError as e:
        print(f"erro: {e}", file=sys.stderr)
        return RC_USO
    tokens, auditoria, armazem = ctx.tokens, ctx.auditoria, ctx.armazem
    auditoria.registrar(
        "broker",
        "serve",
        "permitido",
        "partida",
        args={"politicas": {n: p.hash for n, p in politicas.items()}},
    )
    logger.info("politicas carregadas: %s", ", ".join(sorted(politicas)) or "(nenhuma)")
    # Uma só instância viva: o /admin a troca e todas as ferramentas (e o middleware) a leem por requisição.
    vigentes = PoliticasVigentes(politicas)
    mail = _criar_mail(ctx, auditoria, vigentes)
    interrompidas = ctx.pendentes.recuperar_interrompidas()  # nunca reexecuta: só marca como falhou
    if interrompidas:
        auditoria.registrar("broker", "serve", "negado", "pendentes_interrompidas", args={"n": interrompidas})
        logger.warning("%d pendente(s) interrompida(s) na partida marcadas como falhou", interrompidas)
    # As ferramentas de escrita e do vault ficam sempre registradas: uma política aplicada depois (sem
    # reiniciar) pode liberá-las, e cada chamada é conferida na política vigente.
    escrita = FerramentasEscrita(ctx.pendentes, auditoria, vigentes, armazem, canonico=ctx.canonico)
    vault = FerramentasVault(Vault(cfg.dados / "vault"), auditoria, vigentes)
    mcp_app = criar_app_mcp(
        armazem,
        tokens,
        auditoria,
        vigentes,
        canonico=ctx.canonico,
        mail=mail,
        escrita=escrita,
        vault=vault,
    )
    ingest_app = criar_app_ingest(armazem, tokens, auditoria)
    interno_app: Starlette | None = None
    if token_interno:
        interno_app = criar_app_interno(
            ctx.pendentes, auditoria, vigentes, armazem, executores, token_interno
        )
    elif any(set(p.ferramentas) & FERRAMENTAS_DE_ESCRITA for p in politicas.values()):
        logger.warning("INTERNO_TOKEN_FILE ausente: /interno desligado, pendentes não serão aprovadas")
    admin_app: Starlette | None = None
    if token_admin:
        aplicador = AplicadorDePoliticas(cfg.dados, vigentes, tokens, auditoria)
        admin_app = criar_app_admin(aplicador, auditoria, token_admin)
    else:
        logger.info("ADMIN_TOKEN_FILE ausente ou inexistente: /admin desligado")
    return asyncio.run(servir(cfg, mcp_app, ingest_app, interno_app=interno_app, admin_app=admin_app))


def _cmd_vault_exportar(ctx: _Contexto, args: argparse.Namespace) -> int:
    """Tar do vault de UM agente no stdout (backup pelo host; nunca para a Marina). Só os arquivos .md."""
    if not nome_de_agente_valido(args.agente):
        return _erro("nome de agente inválido")
    vault = Vault(ctx.cfg.dados / "vault")
    try:
        if not vault.existe(args.agente):
            print(f"erro: agente sem vault: {args.agente}", file=sys.stderr)
            return 1
        saida = ctx.saida_binaria
        n = vault.exportar(args.agente, saida)
        saida.flush()
    except ErroVault as e:
        return _erro(e.mensagem)
    ctx.auditar(f"vault_exportar:{args.agente}", args={"arquivos": n})
    print(f"{n} arquivo(s) exportado(s)", file=sys.stderr)
    return 0


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="plataforma_broker", description="Broker de acesso (WhatsApp e Gmail, leitura)."
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    def comando(grupo: Any, nome: str, funcao: Callable[[_Contexto, argparse.Namespace], int]) -> Any:
        sp = grupo.add_parser(nome)
        sp.set_defaults(funcao=funcao)
        return sp

    comando(sub, "serve", _cmd_serve)

    token = sub.add_parser("token").add_subparsers(dest="sub", required=True)
    emitir = comando(token, "emitir", _cmd_token_emitir)
    emitir.add_argument("agente")
    emitir.add_argument("--tipo", choices=TIPOS, default="agente")
    revogar = comando(token, "revogar", _cmd_token_revogar)
    revogar.add_argument("agente")

    comando(sub, "conversas", _cmd_conversas)

    trava = comando(sub, "trava", _cmd_trava)
    trava.add_argument("estado", choices=("on", "off", "status"))
    exclusoes = sub.add_parser("exclusoes").add_subparsers(dest="sub", required=True)
    comando(exclusoes, "listar", _cmd_exclusoes_listar)
    comando(exclusoes, "adicionar", _cmd_exclusoes_adicionar).add_argument("jid")

    esquecer = sub.add_parser("esquecer").add_subparsers(dest="sub", required=True)
    comando(esquecer, "conversa", _cmd_esquecer_conversa).add_argument("jid")
    comando(esquecer, "pessoa", _cmd_esquecer_pessoa).add_argument("id")

    audit = sub.add_parser("audit").add_subparsers(dest="sub", required=True)
    comando(audit, "verify", _cmd_audit_verify)

    politica = sub.add_parser("politica").add_subparsers(dest="sub", required=True)
    comando(politica, "testar", _cmd_politica_testar).add_argument("agente")

    google = sub.add_parser("google").add_subparsers(dest="sub", required=True)
    comando(google, "url", _cmd_google_url)
    comando(google, "codigo", _cmd_google_codigo).add_argument(
        "entrada", help="endereço de retorno completo, ou só o code (`-` lê do stdin)"
    )
    comando(google, "status", _cmd_google_status)

    vault = sub.add_parser("vault").add_subparsers(dest="sub", required=True)
    comando(vault, "exportar", _cmd_vault_exportar).add_argument("agente")
    return p


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    abrir_armazem: Callable[[Config], ArmazemLike] | None = None,
    canonico: Callable[[str], str] | None = None,
    transporte: Transporte | None = None,
    relogio: Callable[[], float] | None = None,
    saida_binaria: BinaryIO | None = None,
) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as e:  # argparse: 0 em --help, 2 em uso inválido
        return e.code if isinstance(e.code, int) else RC_USO
    try:
        cfg = config_do_ambiente(os.environ if env is None else env)
    except ValueError as e:
        return _erro(str(e))
    ctx = _Contexto(
        cfg,
        abrir_armazem or _abrir_armazem_real,
        canonico or canonico_padrao,
        transporte,
        relogio,
        saida_binaria,
    )
    try:
        return int(args.funcao(ctx, args))
    finally:
        ctx.fechar()
