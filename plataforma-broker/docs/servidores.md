# Servidores do broker (MVP WhatsApp + Gmail: leitura)

`python -m plataforma_broker <comando>` (só via `docker compose exec broker ...` no host).

## Variáveis

| Variável | Padrão | Uso |
|---|---|---|
| `DADOS_DIR` | `/dados` | `politicas/`, `tokens.db`, `audit/`, `chave-hmac`, `wa.db` |
| `MCP_HOST` / `MCP_PORT` | `127.0.0.1` / `8700` | MCP (`/mcp`), só no IP da rede `net-mcp` |
| `INGEST_HOST` / `INGEST_PORT` | `127.0.0.1` / `8701` | ingest, só no IP da rede `net-ingest` |
| `DONO_NUMERO` | vazio | número do Leon (nunca conta como "membro" para abrir privados) |
| `HTTPS_PROXY` | (compose) | proxy de saída; TODA chamada ao Google passa por ele (o broker não tem internet direta) |

## Comandos

`serve` · `token emitir <agente> [--tipo ingest]` (stdout = só o token) · `token revogar <agente>` · `conversas` ·
`exclusoes listar|adicionar <jid>` · `esquecer conversa <jid>` · `esquecer pessoa <id>` · `audit verify` ·
`politica testar <agente>` · `google url` · `google codigo <endereço|code|->` · `google status`.

`serve` lê todas as políticas na partida; qualquer uma inválida faz o processo sair com código 2 (nada sobe).
Mudou uma política: reinicie o serviço (a partida é auditada com o hash de cada arquivo).

## Política (`<DADOS_DIR>/politicas/<agente>.yaml`, o nome do arquivo = `agente`)

```yaml
agente: mkt-powerdente
ferramentas: [wa_conversas, wa_search, wa_thread, mail_search, mail_thread]
whatsapp:
  conversas: []
  grupos_com_privados: []
  grupos_com_privados_por_nome: ["Power Communication"]
gmail:
  dominios: ["powerdent.com.br", "auaha.com.br"]   # PROVISÓRIO; domínio exato, sem subdomínio nem curinga
```

Chaves desconhecidas, ferramentas fora de `wa_conversas|wa_search|wa_thread|mail_search|mail_thread` e chaves
duplicadas são erro. `mail_search`/`mail_thread` sem `gmail.dominios` (lista não vazia, até 20 domínios em
minúsculas, sem `@` nem curinga) também é erro: o e-mail nega por padrão.

## Gmail (somente leitura) e login no Google

Ferramentas: `mail_search(termos="", limite=20 [1..50], desde=None)` e `mail_thread(id_fio)`. "Ida e volta" = o
domínio da política aparece em From, To ou Cc. Duas travas: a consulta ao Gmail é montada SÓ da política
(`{from:@d1 to:@d1 cc:@d1 ...}` + termos sanitizados) e cada mensagem devolvida é conferida de novo pelos
cabeçalhos (o que sobrar de fora é descartado e auditado). O conteúdo sai no mesmo envelope de conteúdo externo
do WhatsApp (`origem: externa`, `confianca: nao_confiavel`). Erro do Google vira `google_indisponivel` ou
`google_nao_autorizado`, sem corpo de erro, e fica auditado. Anexos: só o nome.

Login (uma vez, pelo host): `plataforma-infra/deploy/google-autorizar.sh <cliente.json>` e depois
`... --codigo '<endereço de retorno>'`. O OAuth pede DOIS escopos de uma vez (`gmail.readonly` e `gmail.send`),
definidos na constante `ESCOPOS` de `google_auth.py`; `google codigo` recusa se o Google não conceder
exatamente os dois e `google status` lista os escopos concedidos. **Nenhuma ferramenta envia e-mail neste MVP**:
o `gmail.send` só existe no token para o futuro executor de envio, que deve usar `google_api.ApiGoogle`
(`post_json`/`requisitar`: Bearer + refresh automático + só hosts do Google, sempre pelo proxy).

Arquivos em `<DADOS_DIR>/google/` (pasta 0700; arquivos 0600): `cliente.json`, `pendente.json`, `token.json`.
**Desvio aceito do MVP:** o token fica em claro nesse volume (sem criptografia em repouso; só o broker o monta).
Cofre/criptografia e monitor de renovação ficam para uma fase posterior.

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
