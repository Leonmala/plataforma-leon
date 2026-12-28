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

## Atualizar o Baileys

O teste `tests/blindagem.test.ts` falha se o socket expuser função nova sem classificação em `blindagem.ts`.
Classifique cada função nova (PERMITIDAS só para consulta que não transmite nada) antes de subir a versão.
