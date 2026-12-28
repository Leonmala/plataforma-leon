// Tipos do contrato de ingest (arquivador -> broker, porta 8701). Fonte: specs fase-2-3, seção 1.

export type Origem = "tempo_real" | "historico";

export type TipoMsg =
  | "texto"
  | "imagem"
  | "audio"
  | "video"
  | "documento"
  | "figurinha"
  | "contato"
  | "localizacao"
  | "enquete"
  | "outro";

export interface Remetente {
  jid: string | null;
  numero: string | null;
  lid: string | null;
  nome: string | null;
}

export interface EventoChat {
  tipo: "chat";
  chat_jid: string;
  nome: string | null;
  grupo: boolean;
}

export interface Membro {
  jid: string | null;
  numero: string | null;
  lid: string | null;
  admin: boolean;
}

export interface EventoMembros {
  tipo: "membros";
  chat_jid: string;
  membros: Membro[];
}

export interface EventoPessoa {
  tipo: "pessoa";
  numero: string | null;
  lid: string | null;
  nome: string | null;
}

export interface EventoMensagem {
  tipo: "mensagem";
  msg_id: string;
  chat_jid: string;
  de_mim: boolean;
  ts: number;
  remetente: Remetente;
  tipo_msg: TipoMsg;
  texto: string | null;
  citada_id: string | null;
  origem: Origem;
}

export interface EventoEdicao {
  tipo: "edicao";
  msg_id: string;
  chat_jid: string;
  texto: string | null;
  ts: number;
}

export interface EventoApagada {
  tipo: "apagada";
  msg_id: string;
  chat_jid: string;
}

export type EventoIngest =
  | EventoChat
  | EventoMembros
  | EventoPessoa
  | EventoMensagem
  | EventoEdicao
  | EventoApagada;

/** Quem recebe os eventos já filtrados (o cliente de ingest, ou um duplo nos testes). */
export interface Destino {
  enfileirar(evento: EventoIngest): void;
}

export interface ListaExclusao {
  jids: string[];
  nomes: string[];
}
