# Servidores do broker (MVP WhatsApp: leitura)

`python -m plataforma_broker <comando>` (só via `docker compose exec broker ...` no host).

## Variáveis

| Variável | Padrão | Uso |
|---|---|---|
| `DADOS_DIR` | `/dados` | `politicas/`, `tokens.db`, `audit/`, `chave-hmac`, `wa.db` |
| `MCP_HOST` / `MCP_PORT` | `127.0.0.1` / `8700` | MCP (`/mcp`), só no IP da rede `net-mcp` |
| `INGEST_HOST` / `INGEST_PORT` | `127.0.0.1` / `8701` | ingest, só no IP da rede `net-ingest` |
| `DONO_NUMERO` | vazio | número do Leon (nunca conta como "membro" para abrir privados) |

## Comandos

`serve` · `token emitir <agente> [--tipo ingest]` (stdout = só o token) · `token revogar <agente>` · `conversas` ·
`exclusoes listar|adicionar <jid>` · `esquecer conversa <jid>` · `esquecer pessoa <id>` · `audit verify` ·
`politica testar <agente>`.

`serve` lê todas as políticas na partida; qualquer uma inválida faz o processo sair com código 2 (nada sobe).
Mudou uma política: reinicie o serviço (a partida é auditada com o hash de cada arquivo).

## Política (`<DADOS_DIR>/politicas/<agente>.yaml`, o nome do arquivo = `agente`)

```yaml
agente: mkt-powerdente
ferramentas: [wa_conversas, wa_search, wa_thread]
whatsapp:
  conversas: []
  grupos_com_privados: []
  grupos_com_privados_por_nome: ["Power Communication"]
```

Chaves desconhecidas, ferramentas fora de `wa_conversas|wa_search|wa_thread` e chaves duplicadas são erro.

## Configuração do cliente (Hermes)

```yaml
mcp_servers:
  broker:
    url: http://broker:8700/mcp
    headers:
      Authorization: "Bearer ${BROKER_TOKEN}"
platform_toolsets:
  whatsapp: [mcp-broker]
```

`BROKER_TOKEN` fica no `.env` do perfil (nunca no YAML). O servidor é stateless (sem `Mcp-Session-Id`).

## Respostas HTTP

- Porta 8700: sem token/inválido/revogado/expirado → 401; token de ingest → 403; agente sem política → 403.
- Porta 8701: sem token → 401; token de agente → 403; token de ingest fora de `POST /ingest/wa` e
  `GET /ingest/exclusoes` → 403 (inclusive em rotas inexistentes).

## Auditoria

`audit/AAAA-MM.jsonl`, cadeia de HMAC-SHA256 (chave em `chave-hmac`, 0600). `audit verify` aponta o 1º registro
adulterado. Limite conhecido: apagar registros do FIM do último arquivo não é detectável sem âncora externa.
