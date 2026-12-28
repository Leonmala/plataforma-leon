// Arquivador do WhatsApp: só escuta. Ponto de entrada de produção (node dist/arquivador/main.js).
import { mkdirSync, readFileSync, rmSync } from "node:fs";
import type { Agent } from "node:http";
import { join } from "node:path";

import { Browsers, makeWASocket, useMultiFileAuthState } from "@whiskeysockets/baileys";
import { HttpsProxyAgent } from "https-proxy-agent";
import { pino } from "pino";

import { blindar } from "./blindagem.js";
import {
  atrasoReconexaoMs,
  classificarDesconexao,
  codigoDeDesconexao,
  deveIgnorarJid,
  formatarCodigoPareamento,
} from "./conexao.js";
import { ConfigInvalida, lerConfig, type Config } from "./config.js";
import { FiltroExclusao, carregarExclusoes, salvarExclusoes } from "./exclusao.js";
import { SincronizadorGrupos } from "./grupos.js";
import { ClienteIngest } from "./ingest.js";
import { type Logger, mascarar } from "./log.js";
import type { GrupoWA } from "./normalizar.js";
import { Processador } from "./processador.js";
import { buscarVersaoWa, type WAVersion } from "./versao.js";
import { decidirAposFechamento, sessaoIncompleta } from "./pareamento.js";

function nomeErro(e: unknown): string {
  return typeof e === "object" && e !== null && typeof (e as { name?: unknown }).name === "string"
    ? (e as { name: string }).name
    : "Erro";
}

async function versaoRecente(cfg: Config, log: Logger, agent: Agent | undefined): Promise<WAVersion | undefined> {
  if (cfg.waVersion) return cfg.waVersion;
  try {
    const v = await buscarVersaoWa(agent);
    if (v) {
      log.info({ versao: v.join(".") }, "versão do WhatsApp Web obtida pelo proxy");
      return v;
    }
    log.warn({}, "sw.js sem client_revision; usando a versão embutida do Baileys (pode dar 405)");
  } catch (e) {
    log.warn(
      { erro: nomeErro(e), motivo: e instanceof Error ? e.message.slice(0, 80) : "" },
      "não foi possível consultar a versão do WhatsApp Web pelo proxy; usando a do Baileys (pode dar 405)",
    );
  }
  return undefined;
}

async function main(): Promise<void> {
  let cfg: Config;
  try {
    cfg = lerConfig(process.env);
  } catch (e) {
    if (e instanceof ConfigInvalida) {
      console.error(`CONFIGURACAO INVALIDA: ${e.message}`);
      process.exit(1);
    }
    throw e;
  }
  const log = pino({ level: cfg.nivelLog });
  const logBaileys = pino({ level: "error" }); // warn pode logar JIDs/números
  for (const d of [cfg.sessaoDir, cfg.filaDir]) mkdirSync(d, { recursive: true, mode: 0o700 });

  // ---- exclusões: última lista conhecida em disco; depois, broker na partida e a cada 5 min
  const arquivoExclusoes = join(cfg.filaDir, "exclusoes.json");
  const filtro = new FiltroExclusao();
  const salva = carregarExclusoes(arquivoExclusoes);
  if (salva) filtro.atualizar(salva);

  const ingest = new ClienteIngest({ baseUrl: cfg.brokerUrl, tokenFile: cfg.tokenFile, filaDir: cfg.filaDir, log });

  type SocketBlindado = ReturnType<typeof criarSocket>["socket"];
  let atual: SocketBlindado | null = null;

  const proc = new Processador({
    filtro,
    destino: ingest,
    log,
    eu: () => {
      const u = atual?.user;
      return u ? { jid: u.id, lid: u.lid ?? null } : undefined;
    },
    resolverGrupo: async (jid) => (atual ? ((await atual.groupMetadata(jid)) as GrupoWA) : null),
    resolverPN: async (lid) => (atual ? ((await atual.signalRepository.lidMapping.getPNForLID(lid)) ?? null) : null),
  });

  const atualizarExclusoes = async (): Promise<void> => {
    const lista = await ingest.buscarExclusoes();
    if (!lista) {
      log.warn({ pronto: filtro.pronto }, "lista de exclusões não atualizada; mantendo a anterior");
      return;
    }
    filtro.atualizar(lista);
    try {
      salvarExclusoes(arquivoExclusoes, lista);
    } catch (e) {
      log.warn({ erro: nomeErro(e) }, "não foi possível salvar a lista de exclusões em disco");
    }
    await proc.liberarPendentes();
  };
  await atualizarExclusoes();
  const timers = [
    setInterval(() => void atualizarExclusoes(), cfg.intervaloExclusoesMs),
    setInterval(() => void proc.liberarPendentes(), 30_000),
  ];

  const agent = cfg.proxy ? new HttpsProxyAgent(cfg.proxy) : undefined;

  function criarSocket(
    state: Awaited<ReturnType<typeof useMultiFileAuthState>>["state"],
    version: WAVersion | undefined,
  ) {
    const bruto = makeWASocket({
      ...(version ? { version } : {}),
      auth: state,
      logger: logBaileys as unknown as NonNullable<Parameters<typeof makeWASocket>[0]["logger"]>,
      browser: Browsers.ubuntu("Chrome"),
      markOnlineOnConnect: false,
      syncFullHistory: false,
      shouldIgnoreJid: deveIgnorarJid,
      ...(agent ? { agent } : {}),
    });
    return blindar(bruto, { log });
  }

  // ---- conexão com reconexão automática
  let tentativas = 0;
  let encerrando = false;
  let codigosPedidos = 0;

  function limparSessao(motivo: string): void {
    rmSync(cfg.sessaoDir, { recursive: true, force: true });
    mkdirSync(cfg.sessaoDir, { recursive: true, mode: 0o700 });
    log.warn({ motivo }, "sessão não registrada descartada; o pareamento recomeça");
  }

  function credsRegistrado(): { existe: boolean; registrado: boolean } {
    try {
      const c = JSON.parse(readFileSync(join(cfg.sessaoDir, "creds.json"), "utf8")) as { registered?: unknown };
      return { existe: true, registrado: c.registered === true };
    } catch {
      return { existe: false, registrado: false };
    }
  }

  async function iniciarSocket(): Promise<void> {
    const antes = credsRegistrado();
    if (sessaoIncompleta(antes.existe, antes.registrado)) limparSessao("pareamento incompleto anterior");
    const { state, saveCreds } = await useMultiFileAuthState(cfg.sessaoDir);
    const version = await versaoRecente(cfg, log, agent);
    const { socket: sock, contagem } = criarSocket(state, version);
    atual = sock;
    const grupos = new SincronizadorGrupos({ sock, proc, log });
    let codigoPedido = false;

    sock.ev.on("creds.update", () => void saveCreds());

    sock.ev.on("connection.update", (u) => {
      if (atual !== sock) return;
      const { connection, lastDisconnect, qr } = u;

      if (qr && !state.creds.registered && !codigoPedido) {
        codigoPedido = true;
        if (cfg.parearNumero) {
          codigosPedidos += 1;
          sock
            .requestPairingCode(cfg.parearNumero)
            .then((codigo) => {
              console.log(`CODIGO DE PAREAMENTO: ${formatarCodigoPareamento(codigo)}`);
            })
            .catch((e: unknown) => log.error({ erro: nomeErro(e) }, "falha ao pedir o código de pareamento"));
        } else {
          log.error({}, "sessão não pareada e PAREAR_NUMERO não definido: defina a variável e reinicie");
        }
      }

      if (connection === "open") {
        tentativas = 0;
        log.info({ conta: mascarar(sock.user?.id) }, "conectado ao WhatsApp (modo só escuta)");
        void grupos.sincronizarTodos();
      }

      if (connection === "close") {
        const codigo = codigoDeDesconexao(lastDisconnect);
        const tipo = classificarDesconexao(codigo);
        log.warn({ codigo, bloqueios: contagem().total }, "conexão fechada");
        if (encerrando) return;
        const acao = decidirAposFechamento(tipo, state.creds.registered === true, codigosPedidos);
        if (acao === "parar_aguardando") {
          atual = null;
          console.error(
            state.creds.registered
              ? "SESSAO DESLOGADA: o aparelho foi desvinculado no WhatsApp. Parado, sem tentar de novo; " +
                  "rode o deploy para parear outra vez."
              : `PAREAMENTO NAO CONCLUIDO apos ${String(codigosPedidos)} codigo(s). Parado, sem tentar de novo; ` +
                  "rode o deploy para pedir um codigo novo.",
          );
          return; // não sai do processo: sair faria o Docker reiniciar e bater no WhatsApp em loop
        }
        if (acao === "limpar_e_parear") limparSessao(`401 durante o pareamento (código ${String(codigosPedidos)})`);
        atual = null;
        const espera = tipo === "reiniciar" ? 500 : atrasoReconexaoMs(++tentativas);
        log.info({ esperaMs: espera }, "reconectando");
        setTimeout(() => {
          iniciarSocket().catch((e: unknown) => {
            log.error({ erro: nomeErro(e) }, "falha ao reconectar");
            setTimeout(() => void iniciarSocket(), atrasoReconexaoMs(++tentativas));
          });
        }, espera);
      }
    });

    sock.ev.on("messages.upsert", ({ messages }) => {
      void proc.mensagens(messages, "tempo_real");
    });
    sock.ev.on("messaging-history.set", ({ chats, contacts, messages, lidPnMappings }) => {
      void proc.historico({ chats, contacts, messages, lidPnMappings: lidPnMappings ?? [] });
    });
    sock.ev.on("messages.update", (updates) => {
      void proc.atualizacoes(updates);
    });
    sock.ev.on("contacts.upsert", (cs) => void proc.contatos(cs));
    sock.ev.on("contacts.update", (cs) => {
      void proc.contatos(cs.filter((c): c is typeof c & { id: string } => typeof c.id === "string"));
    });
    sock.ev.on("lid-mapping.update", (m) => {
      void proc.historico({ lidPnMappings: [m] });
    });
    sock.ev.on("groups.upsert", (gs) => {
      for (const g of gs) void proc.grupo(g);
    });
    sock.ev.on("groups.update", (gs) => void grupos.aoAtualizarGrupos(gs));
    sock.ev.on("group-participants.update", (ev) => void grupos.aoMudarParticipantes(ev));
  }

  async function encerrar(codigo: number): Promise<void> {
    if (encerrando) return;
    encerrando = true;
    for (const t of timers) clearInterval(t);
    try {
      atual?.end(undefined);
    } catch {
      /* socket já fechado */
    }
    await Promise.race([ingest.parar(), new Promise((r) => setTimeout(r, 20_000))]);
    process.exit(codigo);
  }

  process.on("SIGTERM", () => void encerrar(0));
  process.on("SIGINT", () => void encerrar(0));
  process.on("unhandledRejection", (e) => log.error({ erro: nomeErro(e) }, "promessa rejeitada sem tratamento"));
  process.on("uncaughtException", (e) => log.error({ erro: nomeErro(e) }, "exceção não tratada"));

  await iniciarSocket();
}

main().catch((e: unknown) => {
  console.error(`FALHA FATAL NA PARTIDA: ${nomeErro(e)}`);
  process.exit(1);
});
