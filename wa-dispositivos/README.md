# wa-dispositivos: arquivador do WhatsApp

Arquivador **somente leitura** do número do Leon (Node 20, Baileys `@whiskeysockets/baileys` 7.0.0-rc13 fixado).
Escuta mensagens, normaliza e envia ao broker (`POST /ingest/wa`). Nunca envia mensagem, recibo de leitura nem presença.

## Build e execução

```
npm ci && npm run build
node dist/arquivador/main.js
```

## Variáveis de ambiente

| Variável | Padrão | Uso |
|---|---|---|
| `BROKER_INGEST_URL` | `http://broker:8701` | base do ingest do broker |
| `INGEST_TOKEN_FILE` | `/dados/ingest-token` | token Bearer de ingest (relido a cada envio) |
| `SESSAO_DIR` | `/dados/sessao` | credenciais Baileys (`useMultiFileAuthState`) |
| `FILA_DIR` | `/dados/fila` | fila em disco (JSONL) e última lista de exclusões |
| `PAREAR_NUMERO` | vazio | número com DDI; se a sessão não está registrada, imprime `CODIGO DE PAREAMENTO: XXXX-XXXX` |
| `HTTPS_PROXY` | vazio | proxy CONNECT usado pelo websocket do WhatsApp |
| `WA_VERSION` | vazio | força a versão do WhatsApp Web (`2,3000,N`); sem ela tenta a mais recente e cai no padrão do Baileys |
| `LOG_LEVEL` | `info` | nível do log do arquivador (o do Baileys é `warn`) |

## Módulos (`src/arquivador/`)

- `blindagem.ts`: proxy do socket; tudo que escreve lança `EnvioBloqueado` (nega por padrão). Listas PERMITIDAS / CONDICIONAIS / BLOQUEADAS conferidas por teste contra o socket real da versão fixada.
- `normalizar.ts`: mensagem/edição/apagada/pessoa/chat/membros do contrato de ingest.
- `exclusao.ts`: filtro (JID, nome sem acento/caixa, "Aprovações" sempre).
- `processador.ts`: filtro antes de enfileirar; retém o que não dá para decidir ainda.
- `ingest.ts`: lotes (≤200 eventos ou 2 s), fila em disco, backoff, descarte >24 h.
- `grupos.ts`: `groupFetchAllParticipating` / `groupMetadata` (só consultas).
- `main.ts`, `config.ts`, `conexao.ts`: partida, pareamento, reconexão (`loggedOut` sai com código 2).

## Mensageiro (`src/mensageiro/`, entrada `dist/mensageiro/main.js`)

Chip dos agentes (peça C de `envio-spec`). Reaproveita blindagem, pareamento, versão do WA, conexão e log do arquivador.
Só envia por dois caminhos, ambos conferidos na blindagem (`AllowlistEnvio`: destino aberto só durante a chamada, e só
`sendMessage(jid, { text, linkPreview: null })`, sem opções):

- `POST :8801/postar {partes}` (token do verificador): 1 a 3 partes só para `GRUPO_APROVACOES` → `{ids}`.
- `POST :8801/enviar {pending_id, destino, texto}` (token do broker): texto a um JID (`@s.whatsapp.net`, `@lid`, `@g.us`),
  nunca ao grupo de aprovações; idempotente por `pending_id` (arquivo `ENVIADOS_FILE`; 2ª chamada devolve o mesmo
  `msg_id`; envio interrompido no meio fica "incerto" e é recusado com 409, nunca duplica) → `{msg_id}`.
- `GET /saude` sem token: `{ok, conectado}`.

Eventos: só do grupo de aprovações (mensagem de texto, edição, apagada, `participantes`) vão ao verificador
(`POST /eventos`, campos `tipo, remoteJid, participant, participant_alt, fromMe, isForwarded, stanzaId_citada, msg_id, texto, ts`;
`participantes` traz também `participantes: [ids]` e, se a consulta ao grupo falhou, `parcial: true`).
O resto é descartado antes de qualquer processamento. `POST /heartbeat` a cada 60 s enquanto conectado. Sem marcar lido, sem
presença. Logs nunca têm texto de mensagem.

| Variável | Padrão | Uso |
|---|---|---|
| `GRUPO_APROVACOES` | obrigatória | JID `…@g.us` do grupo de aprovações |
| `BROKER_TOKEN_FILE` / `VERIFICADOR_TOKEN_FILE` | obrigatórias | tokens aceitos em `/enviar` / `/postar` (relidos a cada requisição) |
| `MENSAGEIRO_TOKEN_FILE` | obrigatória | token que o mensageiro apresenta ao verificador (os três precisam ser diferentes) |
| `VERIFICADOR_URL` | `http://verificador:8800` | rede interna, sem proxy (`NO_PROXY`) |
| `PORTA` / `ESCUTA` | `8801` / `0.0.0.0` | servidor HTTP |
| `SESSAO_DIR` / `ENVIADOS_FILE` | `/dados/sessao` / `/dados/enviados.json` | sessão Baileys e registro de idempotência |
| `PAREAR_NUMERO`, `HTTPS_PROXY`, `WA_VERSION`, `LOG_LEVEL` | como no arquivador | pareamento por código, proxy do WhatsApp, versão, log |

## Atualizar o Baileys

O teste `tests/blindagem.test.ts` falha se o socket expuser função nova sem classificação em `blindagem.ts`.
Classifique cada função nova (PERMITIDAS só para consulta que não transmite nada) antes de subir a versão.
