# Servidores do broker (MVP WhatsApp + Gmail: leitura)

`python -m plataforma_broker <comando>` (só via `docker compose exec broker ...` no host).

## Variáveis

| Variável | Padrão | Uso |
|---|---|---|
| `DADOS_DIR` | `/dados` | `politicas/`, `tokens.db`, `audit/`, `chave-hmac`, `wa.db` |
| `MCP_HOST` / `MCP_PORT` | `127.0.0.1` / `8700` | MCP (`/mcp`), só no IP da rede `net-mcp` |
| `INGEST_HOST` / `INGEST_PORT` | `127.0.0.1` / `8701` | ingest, só no IP da rede `net-ingest` |
| `DONO_NUMERO` | vazio | número do Leon (nunca conta como "membro" para abrir privados) |
| `ADMIN_HOST` / `ADMIN_PORT` | `127.0.0.1` / `8703` | `/admin` (gestor da casa), só no IP da rede `net-casa` |
| `ADMIN_TOKEN_FILE` | vazio | arquivo com o token do admin (mín. 20 caracteres). Sem o arquivo, o `/admin` não sobe |
| `HTTPS_PROXY` | (compose) | proxy de saída; TODA chamada ao Google passa por ele (o broker não tem internet direta) |

## Comandos

`serve` · `token emitir <agente> [--tipo ingest]` (stdout = só o token) · `token revogar <agente>` · `conversas` ·
`exclusoes listar|adicionar <jid>` · `esquecer conversa <jid>` · `esquecer pessoa <id>` · `audit verify` ·
`politica testar <agente>` · `google url` · `google codigo <endereço|code|->` · `google status` ·
`vault exportar <agente>` (tar do vault no stdout: backup pelo host, nunca para o agente nem para a Marina).

`serve` lê todas as políticas na partida; qualquer uma inválida faz o processo sair com código 2 (nada sobe).
A partida é auditada com o hash de cada arquivo. Para trocar políticas SEM reiniciar, use o `/admin` (abaixo);
trocar o arquivo à mão continua exigindo reiniciar.

## Política (`<DADOS_DIR>/politicas/<agente>.yaml`, o nome do arquivo = `agente`)

```yaml
agente: mkt-powerdente
ferramentas: [wa_conversas, wa_search, wa_thread, mail_search, mail_thread, vault_listar, vault_ler, vault_buscar, vault_escrever]
whatsapp:
  conversas: []
  grupos_com_privados: []
  grupos_com_privados_por_nome: ["Power Communication"]
gmail:
  dominios: ["pdhb.com.br", "auaha.com.br"]   # domínio exato, sem subdomínio nem curinga
vault:
  escrita: true      # libera vault_escrever (padrão false)
  limite_mb: 20      # obrigatório quando há `vault`; inteiro de 1 a 200
```

Chaves desconhecidas, ferramentas fora das listadas (`wa_*`, `mail_*`, `vault_*`, `wa_enviar`, `mail_enviar`,
`minhas_pendentes`) e chaves duplicadas são erro. `mail_search`/`mail_thread` sem `gmail.dominios` (lista não
vazia, até 20 domínios em minúsculas, sem `@` nem curinga) também é erro: o e-mail nega por padrão. Qualquer
`vault_*` exige a chave `vault`, e `vault_escrever` exige `vault.escrita: true`.

## Vault por agente

Anotações em Markdown em `<DADOS_DIR>/vault/<agente>/`. A pasta vem da identidade autenticada, nunca de
parâmetro: um agente não enxerga o vault de outro. Ferramentas: `vault_listar(prefixo=None)`, `vault_ler(caminho)`,
`vault_buscar(q)` (texto literal, sem diferenciar maiúsculas, até 20 resultados com caminho, linha e trecho) e
`vault_escrever(caminho, texto, modo="substituir"|"anexar")`.

- Caminho relativo e canônico, `[a-z0-9_-]` e `/`, até 3 pastas, terminando em `.md`, até 200 caracteres. Qualquer
  outra forma (`..`, barra inicial, maiúscula, barra Unicode, `.md` duplicado...) é `parametro_invalido`; o
  broker não "conserta" o caminho.
- Sem link simbólico: cada componente é aberto com `O_NOFOLLOW` a partir do descritor da pasta anterior; link
  simbólico, link duro, FIFO ou pasta com nome de nota dão `negado` e nunca são lidos nem exportados.
- Arquivo até 256 KB, no máximo 2000 arquivos e o total da pasta até `vault.limite_mb`; passar disso é
  `limite_excedido` e nada é gravado. `substituir` é atômico (temporário + rename).
- `vault_ler`, `vault_buscar` e `vault_listar` saem no envelope de conteúdo externo (`origem: externa`,
  `confianca: nao_confiavel`), como `wa_*` e `mail_*`: o vault pode conter texto nascido de terceiros.
  `vault_escrever` devolve só metadados (caminho, bytes, total).
- Auditoria: só o pseudônimo do caminho, o tamanho e o SHA-256 do conteúdo (dentro do `args_hash`); nunca texto,
  caminho em claro nem a consulta da busca. Erros inesperados viram `erro_interno` e o log leva só o tipo.

## `/admin` (gestor da casa → broker, porta 8703)

Listener separado, na rede `net-casa`, com token PRÓPRIO lido de `ADMIN_TOKEN_FILE` (comparado em tempo
constante; token de agente ou de ingest não abre). Só a rota `POST /admin/aplicar`; outras rotas com o token
certo dão 403, sem token 401.

```
POST /admin/aplicar   {"politicas": {"<agente>": "<texto do yaml>", ...}}
200  {"aplicadas": ["a", "b"], "tokens_novos": {"b": "<token>"}}
400  {"erro": "politicas_invalidas", "invalidas": [{"agente": "c", "codigo": "ferramenta_desconhecida"}]}
```

O corpo é o conjunto COMPLETO. O broker valida TODAS com o carregador da partida; se qualquer uma for inválida
responde 400 só com códigos (`yaml_invalido`, `chave_desconhecida`, `ferramenta_desconhecida`, `vault_ausente`,
`vault_limite_invalido`, `escrita_exigida`, `nome_invalido`...; nunca o YAML nem a mensagem) e nada muda. Se todas
valem, grava em `<DADOS_DIR>/politicas` (rename atômico por arquivo, com reversão se algo falhar), troca a
política em memória (as ferramentas e a porta 8700 consultam a política vigente a cada requisição) e remove as
de agentes ausentes (agente sem política = negado; o vault e o token dele continuam no disco). Só agente SEM
token ativo recebe um token novo, e ele aparece uma única vez nessa resposta (`Cache-Control: no-store`).
Falha ao gravar ou emitir token = 500 com código (`erro_gravacao`, `erro_tokens`). Limites: corpo 1 MB, YAML
64 KB, 200 políticas. A auditoria guarda nomes, hash de cada política e códigos.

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
