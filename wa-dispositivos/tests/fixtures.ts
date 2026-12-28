// Fixtures com números e identificadores FICTÍCIOS (prefixo 5500000000 / 10000000000).
import type { MensagemWA } from "../src/arquivador/normalizar.js";

export const EU = { jid: "5500000000001@s.whatsapp.net", lid: "100000000000001@lid" };
export const ANA = { jid: "5500000000002@s.whatsapp.net", lid: "100000000000002@lid", numero: "5500000000002" };
export const BIA = { jid: "5500000000003@s.whatsapp.net", lid: "100000000000003@lid", numero: "5500000000003" };
export const GRUPO = "120363000000000001@g.us";
export const GRUPO_APROVACOES = "120363000000000002@g.us";
export const TS = 1798050504;

export function privada(message: object | null, extra: Partial<MensagemWA> = {}, id = "3EB0AAAA0001"): MensagemWA {
  return {
    key: { remoteJid: ANA.jid, fromMe: false, id },
    message,
    messageTimestamp: TS,
    pushName: "Ana",
    ...extra,
  };
}

export function grupo(message: object | null, extra: Partial<MensagemWA> = {}, id = "3EB0BBBB0001"): MensagemWA {
  return {
    key: { remoteJid: GRUPO, fromMe: false, id, participant: ANA.lid, participantAlt: ANA.jid },
    message,
    messageTimestamp: TS,
    pushName: "Ana",
    ...extra,
  };
}
