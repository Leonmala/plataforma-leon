// Mensageiro (chip dos agentes): Baileys + servidor HTTP interno. Ponto de entrada de produção
// (node dist/mensageiro/main.js). Só envia por /postar (grupo de aprovações) e /enviar (destino do broker);
// só escuta o grupo de aprovações e repassa ao verificador. Sem marcar lido, sem presença online.
import { mkdirSync, readFileSync, rmSync } from "node:fs";
import { join } from "node:path";

import { Browsers, makeWASocket, useMultiFileAuthState } from "@whiskeysockets/baileys";
import { HttpsProxyAgent } from "https-proxy-agent";
import { pino } from "pino";

import { AllowlistEnvio, blindar } from "../arquivador/blindagem.js";
import {
  atrasoReconexaoMs,
  classificarDesconexao,
  codigoDeDesconexao,
  deveIgnorarJid,
  formatarCodigoPareamento,
} from "../arquivador/conexao.js";
import { mascarar, nomeErro } from "../arquivador/log.js";
import type { GrupoWA } from "../arquivador/normalizar.js";
import { decidirAposFechamento, sessaoIncompleta } from "../arquivador/pareamento.js";
import { versaoRecente, type WAVersion } from "../arquivador/versao.js";
import { lerToken } from "./autenticacao.js";
import { ConfigInvalida, lerConfigMensageiro, type ConfigMensageiro } from "./config.js";
import { Enviador, type SocketEnvio } from "./envio.js";
import { ArquivoEnvios } from "./idempotencia.js";
import { RoteadorEventos } from "./roteador.js";
import { criarServidor } from "./servidor.js";
import { ClienteVerificador } from "./verificador.js";

/** Mensagens recentes enviadas (só em memória): o Baileys pede de volta para reenviar quando o destino não decifra. */
const MAX_RECENTES = 200;

async function main(): Promise<void> {
  let cfg: ConfigMensageiro;
  try {
    cfg = lerConfigMensageiro(process.env);
    const tokens = [cfg.tokenBrokerFile, cfg.tokenVerificadorFile, cfg.tokenMensageiroFile].map(lerToken);
    if (tokens.some((t) => t === null)) {
      throw new ConfigInvalida("token ausente, vazio ou curto demais em algum dos arquivos *_TOKEN_FILE");
    }
    if (new Set(tokens).size !== tokens.length) throw new ConfigInvalida("os três tokens precisam ser diferentes entre si");
  } catch (e) {
    if (e instanceof ConfigInvalida) {
      console.error(`CONFIGURACAO INVALIDA: ${e.message}`);
      process.exit(1);
    }
    throw e;
  }
  const log = pino({ level: cfg.nivelLog });
  const logBaileys = pino({ level: "error" }); // warn pode logar JIDs/números
  mkdirSync(cfg.sessaoDir, { recursive: true, mode: 0o700 });

  const controle = new AllowlistEnvio();
  const registro = new ArquivoEnvios(cfg.enviadosFile);
  const agent = cfg.proxy ? new HttpsProxyAgent(cfg.proxy) : undefined;
  // O verificador está na rede interna: fetch direto, sem proxy (como o ingest do arquivador).
  const verificador = new ClienteVerificador({ baseUrl: cfg.verificadorUrl, tokenFile: cfg.tokenMensageiroFile, log });

  const recentes = new Map<string, unknown>();
  const guardarRecente = (resposta: unknown): void => {
    const id = (resposta as { key?: { id?: unknown } } | null | undefined)?.key?.id;
    if (typeof id !== "string") return;
    recentes.set(id, (resposta as { message?: unknown }).message);
    if (recentes.size > MAX_RECENTES) {
      const mais_antigo = recentes.keys().next().value;
      if (mais_antigo !== undefined) recentes.delete(mais_antigo);
    }
  };

  function criarSocket(state: Awaited<ReturnType<typeof useMultiFileAuthState>>["state"], version: WAVersion | undefined) {
    const bruto = makeWASocket({
      ...(version ? { version } : {}),
      auth: state,
      logger: logBaileys as unknown as NonNullable<Parameters<typeof makeWASocket>[0]["logger"]>,
      browser: Browsers.ubuntu("Chrome"),
      markOnlineOnConnect: false,
      syncFullHistory: false,
      shouldIgnoreJid: deveIgnorarJid,
      getMessage: (chave) => Promise.resolve(recentes.get(chave.id ?? "") as never),
      ...(agent ? { agent } : {}),
    });
    return blindar(bruto, { log, envio: controle });
  }

  type SocketBlindado = ReturnType<typeof criarSocket>["socket"];
  let atual: SocketBlindado | null = null;
  let conectado = false;

  const socketEnvio: SocketEnvio = {
    sendMessage: async (jid, conteudo) => {
      const s = atual;
      if (!s) throw new Error("sem conexão");
      const resposta: unknown = await s.sendMessage(jid, conteudo);
      guardarRecente(resposta);
      return resposta;
    },
  };
  const enviador = new Enviador({ socket: () => (conectado && atual ? socketEnvio : null), controle, grupoAprovacoes: cfg.grupoAprovacoes, registro, log });

  const roteador = new RoteadorEventos({
    grupo: cfg.grupoAprovacoes,
    destino: verificador,
    log,
    eu: () => {
      const u = atual?.user;
      return u ? { jid: u.id, lid: u.lid ?? null } : undefined;
    },
    resolverGrupo: async (jid) => (atual ? ((await atual.groupMetadata(jid)) as GrupoWA) : null),
  });

  const servidor = criarServidor({
    enviador,
    tokenBrokerFile: cfg.tokenBrokerFile,
    tokenVerificadorFile: cfg.tokenVerificadorFile,
    conectado: () => conectado,
    log,
  });
  await new Promise<void>((resolve, reject) => {
    servidor.once("error", reject);
    servidor.listen(cfg.porta, cfg.escuta, () => resolve());
  });
  log.info({ porta: cfg.porta }, "servidor interno do mensageiro no ar");

  // Heartbeat só enquanto o WhatsApp está conectado: sem conexão, o verificador deve notar a falta e pausar.
  const timers = [
    setInterval(() => {
      if (conectado) void verificador.heartbeat();
    }, cfg.heartbeatMs),
  ];

  // ---- conexão com reconexão automática (mesma lógica do arquivador)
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
    const version = await versaoRecente(cfg.waVersion, log, agent);
    const { socket: sock, contagem } = criarSocket(state, version);
    atual = sock;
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
        conectado = true;
        log.info({ conta: mascarar(sock.user?.id) }, "conectado ao WhatsApp (mensageiro)");
        void roteador.sincronizarParticipantes();
        void verificador.heartbeat();
      }

      if (connection === "close") {
        conectado = false;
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

    // Só estes quatro eventos são ouvidos; o roteador descarta o que não é do grupo de aprovações.
    sock.ev.on("messages.upsert", ({ messages, type }) => roteador.mensagens(messages, type));
    sock.ev.on("messages.update", (updates) => roteador.atualizacoes(updates));
    sock.ev.on("group-participants.update", (ev) => void roteador.participantes(ev));
  }

  async function encerrar(codigo: number): Promise<void> {
    if (encerrando) return;
    encerrando = true;
    for (const t of timers) clearInterval(t);
    servidor.close();
    try {
      atual?.end(undefined);
    } catch {
      /* socket já fechado */
    }
    await Promise.race([verificador.ocioso(), new Promise((r) => setTimeout(r, 10_000))]);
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
