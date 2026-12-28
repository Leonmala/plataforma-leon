// Blindagem em tempo de execução: o arquivador só ESCUTA. Tudo que pode transmitir algo ao WhatsApp
// (mensagem, recibo de leitura, presença, perfil, grupos, bloqueio, etc.) lança EnvioBloqueado.
//
// Funciona como lista de permissão: o que não está explicitamente em PERMITIDAS (ou liberado por regra em
// CONDICIONAIS) é bloqueado, inclusive funções que uma atualização futura do Baileys venha a expor.
// O teste tests/blindagem.test.ts cria o socket real da versão fixada (sem rede) e FALHA se aparecer função
// não classificada aqui, ou se uma entrada desta lista deixar de existir no socket.
//
// Limite conhecido: a blindagem cobre o que o NOSSO código chama. Chamadas internas do Baileys (por
// exemplo, o recibo de entrega automático ao receber mensagem) usam funções internas e não passam por aqui.
import type { Logger } from "./log.js";
import { logSilencioso } from "./log.js";

export class EnvioBloqueado extends Error {
  readonly funcao: string;
  readonly motivo: string;
  constructor(funcao: string, motivo: string) {
    super(`EnvioBloqueado: ${funcao} (${motivo})`);
    this.name = "EnvioBloqueado";
    this.funcao = funcao;
    this.motivo = motivo;
  }
}

/** Consultas e ciclo de vida: não transmitem mensagem, recibo, presença nem alteram conta/grupo. */
export const PERMITIDAS = [
  "end",
  "requestPairingCode",
  "groupMetadata",
  "groupFetchAllParticipating",
  "waitForConnectionUpdate",
  "waitForSocketOpen",
  "waitForMessage",
  "generateMessageTag",
  "registerSocketEndHandler",
  "onUnexpectedError",
  "getMediaHost",
  "updateServerTimeOffset",
] as const;

/** Liberadas só para certos argumentos (ver regras em `condicional`). */
export const CONDICIONAIS = ["sendPresenceUpdate", "sendReceipt", "sendReceipts"] as const;

/** Tipos de recibo que revelam leitura/reprodução ao remetente: sempre bloqueados. */
export const TIPOS_RECIBO_LEITURA = ["read", "read-self", "played"] as const;

/** Tipos de recibo de entrega/protocolo aceitos (além de `undefined`, que é a entrega simples). */
const TIPOS_RECIBO_ENTREGA = ["inactive", "sender", "peer_msg", "hist_sync", "retry", "server-error"];

/** Escrita, consulta não necessária ou funções de baixo nível que enviam nós ao servidor. */
export const BLOQUEADAS = [
  "query",
  "sendRawMessage",
  "sendNode",
  "logout",
  "uploadPreKeys",
  "uploadPreKeysToServerIfRequired",
  "digestKeyBundle",
  "rotateSignedPreKey",
  "sendUnifiedSession",
  "sendWAMBuffer",
  "executeUSyncQuery",
  "onWhatsApp",
  "fetchAccountReachoutTimelock",
  "fetchNewChatMessageCap",
  "createCallLink",
  "getBotListV2",
  "fetchPrivacySettings",
  "upsertMessage",
  "appPatch",
  "presenceSubscribe",
  "profilePictureUrl",
  "fetchBlocklist",
  "fetchStatus",
  "fetchDisappearingDuration",
  "updateProfilePicture",
  "removeProfilePicture",
  "updateProfileStatus",
  "updateProfileName",
  "updateBlockStatus",
  "updateDisableLinkPreviewsPrivacy",
  "updateCallPrivacy",
  "updateMessagesPrivacy",
  "updateLastSeenPrivacy",
  "updateOnlinePrivacy",
  "updateProfilePicturePrivacy",
  "updateStatusPrivacy",
  "updateReadReceiptsPrivacy",
  "updateGroupsAddPrivacy",
  "updateDefaultDisappearingMode",
  "getBusinessProfile",
  "resyncAppState",
  "chatModify",
  "cleanDirtyBits",
  "addOrEditContact",
  "removeContact",
  "addLabel",
  "addChatLabel",
  "removeChatLabel",
  "addMessageLabel",
  "removeMessageLabel",
  "star",
  "addOrEditQuickReply",
  "removeQuickReply",
  "groupCreate",
  "groupLeave",
  "groupUpdateSubject",
  "groupRequestParticipantsList",
  "groupRequestParticipantsUpdate",
  "groupParticipantsUpdate",
  "groupUpdateDescription",
  "groupInviteCode",
  "groupRevokeInvite",
  "groupAcceptInvite",
  "groupRevokeInviteV4",
  "groupAcceptInviteV4",
  "groupGetInviteInfo",
  "groupToggleEphemeral",
  "groupSettingUpdate",
  "groupMemberAddMode",
  "groupJoinApprovalMode",
  "newsletterCreate",
  "newsletterUpdate",
  "newsletterSubscribers",
  "newsletterMetadata",
  "newsletterFollow",
  "newsletterUnfollow",
  "newsletterMute",
  "newsletterUnmute",
  "newsletterUpdateName",
  "newsletterUpdateDescription",
  "newsletterUpdatePicture",
  "newsletterRemovePicture",
  "newsletterReactMessage",
  "newsletterFetchMessages",
  "subscribeNewsletterUpdates",
  "newsletterAdminCount",
  "newsletterChangeOwner",
  "newsletterDemote",
  "newsletterDelete",
  "issuePrivacyTokens",
  "assertSessions",
  "relayMessage",
  "readMessages",
  "refreshMediaConn",
  "waUploadToServer",
  "sendPeerDataOperationMessage",
  "createParticipantNodes",
  "getUSyncDevices",
  "updateMemberLabel",
  "updateMediaMessage",
  "sendMessage",
  "sendMessageAck",
  "sendRetryRequest",
  "rejectCall",
  "fetchMessageHistory",
  "requestPlaceholderResend",
  "getOrderDetails",
  "getCatalog",
  "getCollections",
  "productCreate",
  "productDelete",
  "productUpdate",
  "updateBussinesProfile",
  "updateCoverPhoto",
  "removeCoverPhoto",
  "communityMetadata",
  "communityCreate",
  "communityCreateGroup",
  "communityLeave",
  "communityUpdateSubject",
  "communityLinkGroup",
  "communityUnlinkGroup",
  "communityFetchLinkedGroups",
  "communityRequestParticipantsList",
  "communityRequestParticipantsUpdate",
  "communityParticipantsUpdate",
  "communityUpdateDescription",
  "communityInviteCode",
  "communityRevokeInvite",
  "communityAcceptInvite",
  "communityRevokeInviteV4",
  "communityAcceptInviteV4",
  "communityGetInviteInfo",
  "communityToggleEphemeral",
  "communitySettingUpdate",
  "communityMemberAddMode",
  "communityJoinApprovalMode",
  "communityFetchAllParticipating",
] as const;

/** Propriedades de dados do socket que podem ser lidas livremente. */
export const OBJETOS_LIVRES = [
  "type",
  "ev",
  "authState",
  "signalRepository",
  "user",
  "wamBuffer",
  "serverProps",
  "messageMutex",
  "receiptMutex",
  "appStatePatchMutex",
  "notificationMutex",
  "placeholderResendCache",
  "userDevicesCache",
  "devicesMutex",
  "messageRetryManager",
  "logger",
] as const;

/** O WebSocket cru permite enviar qualquer coisa: acessá-lo já é bloqueado. */
export const OBJETOS_BLOQUEADOS = ["ws"] as const;

const SET_PERMITIDAS = new Set<string>(PERMITIDAS);
const SET_CONDICIONAIS = new Set<string>(CONDICIONAIS);
const SET_BLOQUEADAS = new Set<string>(BLOQUEADAS);
const SET_OBJ_BLOQUEADOS = new Set<string>(OBJETOS_BLOQUEADOS);

type Fn = (...args: unknown[]) => unknown;

export interface InfoBloqueio {
  funcao: string;
  motivo: string;
}

export interface Contagem {
  total: number;
  porFuncao: Record<string, number>;
}

export interface OpcoesBlindagem {
  aoBloquear?: (info: InfoBloqueio) => void;
  log?: Logger;
}

/** Devolve o motivo do bloqueio ou null se a chamada condicional pode seguir. */
function condicional(nome: string, args: unknown[]): string | null {
  if (nome === "sendPresenceUpdate") {
    return args[0] === "unavailable" ? null : "presença diferente de 'unavailable' revela que o dono está online/digitando";
  }
  const tipo = nome === "sendReceipt" ? args[3] : args[1];
  if (tipo === undefined || (typeof tipo === "string" && TIPOS_RECIBO_ENTREGA.includes(tipo))) return null;
  if (typeof tipo === "string" && (TIPOS_RECIBO_LEITURA as readonly string[]).includes(tipo)) {
    return `recibo de leitura (${tipo})`;
  }
  return "tipo de recibo desconhecido";
}

/**
 * Envolve o socket. A chamada bloqueada lança SINCRONAMENTE (nunca devolve promessa que alguém possa
 * esquecer de aguardar). O argumento da chamada nunca é registrado: só o nome da função.
 */
export function blindar<S extends object>(
  sock: S,
  opcoes: OpcoesBlindagem = {},
): { socket: S; contagem: () => Contagem } {
  const log = opcoes.log ?? logSilencioso;
  const porFuncao: Record<string, number> = {};
  let total = 0;

  const bloquear = (funcao: string, motivo: string): EnvioBloqueado => {
    total += 1;
    porFuncao[funcao] = (porFuncao[funcao] ?? 0) + 1;
    log.error({ funcao, motivo, total }, "EnvioBloqueado: tentativa de escrita bloqueada");
    opcoes.aoBloquear?.({ funcao, motivo });
    return new EnvioBloqueado(funcao, motivo);
  };

  const resolver = (alvo: object, nome: string): unknown => {
    const valor: unknown = Reflect.get(alvo, nome, alvo);
    if (SET_OBJ_BLOQUEADOS.has(nome)) throw bloquear(nome, "acesso ao WebSocket cru");
    if (typeof valor !== "function") return valor;
    const original = valor as Fn;
    if (SET_PERMITIDAS.has(nome)) return original;
    if (SET_CONDICIONAIS.has(nome)) {
      return (...args: unknown[]): unknown => {
        const motivo = condicional(nome, args);
        if (motivo !== null) throw bloquear(nome, motivo);
        return original(...args);
      };
    }
    const motivo = SET_BLOQUEADAS.has(nome) ? "função de escrita/consulta bloqueada" : "função não classificada";
    return (): never => {
      throw bloquear(nome, motivo);
    };
  };

  const proxy = new Proxy(sock, {
    get(alvo, prop) {
      if (typeof prop === "symbol") return Reflect.get(alvo, prop, alvo);
      return resolver(alvo, prop);
    },
    set(_alvo, prop) {
      throw bloquear(String(prop), "alteração do socket");
    },
    defineProperty(_alvo, prop) {
      throw bloquear(String(prop), "alteração do socket");
    },
    deleteProperty(_alvo, prop) {
      throw bloquear(String(prop), "alteração do socket");
    },
    getOwnPropertyDescriptor(alvo, prop) {
      const d = Reflect.getOwnPropertyDescriptor(alvo, prop);
      if (!d || typeof prop === "symbol") return d;
      if ("value" in d) return { ...d, value: resolver(alvo, prop) };
      return d;
    },
  });

  return {
    socket: proxy,
    contagem: () => ({ total, porFuncao: { ...porFuncao } }),
  };
}
